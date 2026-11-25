"""Testes de historico.py com repositórios git sintéticos criados em tmp_path."""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pandas as pd
import pytest

from mineracao import historico as H

MODULOS = {
    "repo": "o/r", "commit": "x", "build": "gradle",
    "modulos": [
        {"nome": "a", "dir": "a", "tipo": "servico"},
        {"nome": "b", "dir": "b", "tipo": "servico"},
        {"nome": "c", "dir": "c", "tipo": "servico"},
        {"nome": "order-service", "dir": "order-service", "tipo": "servico"},
        {"nome": "order", "dir": "order", "tipo": "componente"},
        {"nome": "lib", "dir": "libs/lib", "tipo": "componente"},
        {"nome": "gw", "dir": "gw", "tipo": "infra"},
    ],
    "componentes": [],
}


def git(repo: Path, *args: str) -> str:
    r = subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false",
         "-c", "commit.gpgsign=false", *args],
        cwd=repo, capture_output=True, text=True, check=True)
    return r.stdout.strip()


def escreve(repo: Path, caminho: str, conteudo: str):
    p = repo / caminho
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(conteudo, encoding="utf-8")


def commit(repo: Path, msg: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo_sintetico(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    shas = {}
    conteudo = "".join(f"linha {i} do arquivo renomeado\n" for i in range(30))
    for f in ("a/f1.txt", "b/f1.txt", "libs/lib/x.txt", "README.md"):
        escreve(repo, f, conteudo if f == "a/f1.txt" else f"conteudo de {f}\n")
    shas["c1"] = commit(repo, "c1")            # a, b, lib (+ arquivo fora de módulo)
    escreve(repo, "order/o.txt", "o\n")
    escreve(repo, "order-service/s.txt", "s\n")
    shas["c2"] = commit(repo, "c2")            # order-service e order (prefixo por componentes)
    (repo / "c").mkdir()
    git(repo, "mv", "a/f1.txt", "c/f1.txt")
    shas["c3"] = commit(repo, "c3 renomeia a -> c")
    git(repo, "rm", "-q", "b/f1.txt")
    shas["c4"] = commit(repo, "c4 remove em b")
    # ramo não mesclado: não deve aparecer
    git(repo, "checkout", "-q", "-b", "outro")
    escreve(repo, "gw/g.txt", "g\n")
    shas["outro"] = commit(repo, "so em outro")
    git(repo, "checkout", "-q", "main")
    # feature + mesclagem verdadeira (merge commit)
    git(repo, "checkout", "-q", "-b", "feature")
    escreve(repo, "a/f2.txt", "f2\n")
    shas["feat"] = commit(repo, "feature em a")
    git(repo, "checkout", "-q", "main")
    escreve(repo, "libs/lib/y.txt", "y\n")
    shas["main2"] = commit(repo, "main em lib")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge feature", "feature")
    shas["merge"] = git(repo, "rev-parse", "HEAD")
    return repo, shas


def test_prefixo_por_componentes_de_caminho():
    m = H.MapaModulos(MODULOS["modulos"])
    assert m.modulo_de("order/o.txt") == "order"
    assert m.modulo_de("order-service/s.txt") == "order-service"
    assert m.modulo_de("orders/x.txt") is None
    assert m.modulo_de("libs/lib/src/Y.java") == "lib"
    assert m.modulo_de("libs/other/Y.java") is None
    assert m.modulo_de("README.md") is None
    assert m.modulo_de("a" + chr(92) + "f1.txt") == "a"   # separador do Windows
    assert m.modulo_de("./a/f1.txt") == "a"
    assert m.modulo_de(None) is None


def test_prefixo_mais_longo_vence_e_empate_prefere_servico():
    m = H.MapaModulos([
        {"nome": "pai", "dir": "x", "tipo": "componente"},
        {"nome": "filho", "dir": "x/y", "tipo": "servico"},
        {"nome": "irmao-comp", "dir": "z", "tipo": "componente"},
        {"nome": "irmao-svc", "dir": "z", "tipo": "servico"},
    ])
    assert m.modulo_de("x/y/f") == "filho"
    assert m.modulo_de("x/f") == "pai"
    assert m.modulo_de("z/f") == "irmao-svc"


def test_dir_raiz_so_vale_se_nao_houver_outro():
    com_outros = H.MapaModulos([{"nome": "root", "dir": ".", "tipo": "componente"},
                                {"nome": "a", "dir": "a", "tipo": "servico"}])
    assert com_outros.modulo_de("a/f") == "a"
    assert com_outros.modulo_de("README.md") is None  # raiz não engole tudo
    so_raiz = H.MapaModulos([{"nome": "root", "dir": ".", "tipo": "servico"}])
    assert so_raiz.modulo_de("qualquer/coisa.txt") == "root"


def test_ramo_padrao(repo_sintetico):
    repo, _ = repo_sintetico
    assert H.ramo_padrao(repo) == "main"


def test_extrair_end_to_end(repo_sintetico, tmp_path):
    repo, shas = repo_sintetico
    mj = tmp_path / "modulos.json"
    mj.write_text(json.dumps(MODULOS), encoding="utf-8")
    saida = tmp_path / "out" / "commits.csv"
    n = H.extrair(repo, mj, saida)
    df = pd.read_csv(saida, dtype=str, keep_default_na=False)
    assert list(df.columns) == H.COLUNAS
    assert n == len(df) == 6  # c1..c4, feat, main2; merge e ramo 'outro' fora
    assert shas["merge"] not in set(df.sha) and shas["outro"] not in set(df.sha)
    por_sha = df.set_index("sha")

    c1 = por_sha.loc[shas["c1"]]
    assert (c1.servicos, c1.componentes, c1.outros_modulos, c1.n_arquivos) == ("a;b", "lib", "", "4")
    c2 = por_sha.loc[shas["c2"]]
    assert (c2.servicos, c2.componentes) == ("order-service", "order")  # 'order' não casa com 'order-service'
    c3 = por_sha.loc[shas["c3"]]  # renomeação a -> c: usa new_path
    assert (c3.servicos, c3.n_arquivos) == ("c", "1")
    c4 = por_sha.loc[shas["c4"]]  # remoção: usa old_path
    assert (c4.servicos, c4.n_arquivos) == ("b", "1")
    assert por_sha.loc[shas["feat"]].servicos == "a"
    assert por_sha.loc[shas["main2"]].componentes == "lib"
    assert por_sha.loc[shas["main2"]].servicos == ""
    assert "@" in c1.autor_email and c1.data.startswith("20")


def test_cli(repo_sintetico, tmp_path):
    repo, _ = repo_sintetico
    mj = tmp_path / "m.json"
    mj.write_text(json.dumps(MODULOS), encoding="utf-8")
    saida = tmp_path / "c.csv"
    assert H.main([str(repo), str(mj), str(saida)]) == 0
    assert len(pd.read_csv(saida)) == 6


def test_commit_so_fora_de_modulos_gera_linha_vazia(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    escreve(repo, "README.md", "x\n")
    escreve(repo, "docs/d.md", "x\n")
    commit(repo, "so docs")
    mj = tmp_path / "m.json"
    mj.write_text(json.dumps(MODULOS), encoding="utf-8")
    H.extrair(repo, mj, tmp_path / "c.csv")
    df = pd.read_csv(tmp_path / "c.csv", keep_default_na=False)
    assert len(df) == 1 and df.loc[0, "servicos"] == "" and df.loc[0, "n_arquivos"] == 2


def test_caminhos_do_commit_equivale_a_modified_files(repo_sintetico):
    """O caminho rapido (sem patch) usa os mesmos arquivos que `modified_files` (caminho efetivo =
    new_path, ou old_path se removido), inclusive no primeiro commit, em renomeacoes e remocoes."""
    from pydriller import Repository

    repo = repo_sintetico[0]

    def efetivo(pares):
        return sorted(str(n or o).replace("\\", "/") for o, n in pares)

    n = renomeacoes = 0
    for c in Repository(str(repo), only_no_merge=True).traverse_commits():
        esperado = [(mf.old_path, mf.new_path) for mf in c.modified_files]
        obtido = H.caminhos_do_commit(c)
        assert efetivo(obtido) == efetivo(esperado), c.hash
        renomeacoes += sum(1 for o, nw in obtido if o and nw and o != nw)
        n += 1
    assert n >= 3 and renomeacoes >= 1


def test_ramo_padrao_e_origin_head_mesmo_com_outro_ramo_em_checkout(tmp_path):
    """Clone com origin/HEAD = main, mas com o checkout em 'dev': a extração segue o ramo padrão (main),
    ignora o commit exclusivo de 'dev' e classifica módulo de infraestrutura em outros_modulos."""
    origem = tmp_path / "origem"
    origem.mkdir()
    git(origem, "init", "-q", "-b", "main")
    escreve(origem, "a/x.txt", "x\n")
    escreve(origem, "b/x.txt", "x\n")
    c_main = commit(origem, "main 1")
    escreve(origem, "gw/g.txt", "g\n")
    c_gw = commit(origem, "main 2 so infra")
    git(origem, "checkout", "-q", "-b", "dev")
    escreve(origem, "a/dev.txt", "d\n")
    c_dev = commit(origem, "so em dev")
    git(origem, "checkout", "-q", "main")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origem), str(clone)], check=True, capture_output=True)
    git(clone, "checkout", "-q", "-b", "dev", "origin/dev")  # checkout fora do ramo padrao
    assert git(clone, "rev-parse", "--abbrev-ref", "HEAD") == "dev"
    assert H.ramo_padrao(clone) == "main"
    mj = tmp_path / "m.json"
    mj.write_text(json.dumps(MODULOS), encoding="utf-8")
    H.extrair(clone, mj, tmp_path / "c.csv")
    df = pd.read_csv(tmp_path / "c.csv", dtype=str, keep_default_na=False).set_index("sha")
    assert set(df.index) == {c_main, c_gw} and c_dev not in df.index
    assert (df.loc[c_gw, "servicos"], df.loc[c_gw, "componentes"], df.loc[c_gw, "outros_modulos"]) == ("", "", "gw")


def test_n_arquivos_conta_caminhos_distintos_incluindo_fora_de_modulo_e_renomeacao_entre_modulos(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    conteudo = "".join(f"linha {i}\n" for i in range(40))
    escreve(repo, "a/mover.txt", conteudo)
    escreve(repo, "b/outro.txt", "o\n")
    commit(repo, "base")
    git(repo, "mv", "a/mover.txt", "b/mover.txt")
    escreve(repo, "docs/leia.md", "d\n")  # fora de modulo: conta em n_arquivos, nao em modulo
    sha = commit(repo, "renomeia a -> b e toca docs")
    mj = tmp_path / "m.json"
    mj.write_text(json.dumps(MODULOS), encoding="utf-8")
    H.extrair(repo, mj, tmp_path / "c.csv")
    df = pd.read_csv(tmp_path / "c.csv", dtype=str, keep_default_na=False).set_index("sha")
    # renomeacao entre modulos conta so no destino (b); a saida de 'a' nao e creditada (DECISOES D-MIN-3)
    assert (df.loc[sha, "servicos"], df.loc[sha, "n_arquivos"]) == ("b", "2")
