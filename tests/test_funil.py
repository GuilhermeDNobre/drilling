"""Testes do funil (exame sequencial I6/I7): decisao, caminhos seguros e exportacao sem nomes reservados."""
import csv
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mineracao import funil as F  # noqa: E402


def _res(build="maven", n=3, i6=True, i7=True):
    return {"build": build, "n_servicos": n, "i6": i6, "i7": i7}


def test_decidir_ordem_i6_depois_i7():
    assert F.decidir(_res(), {"maven"}) == ("maven", "aprovado", "")
    b, r, m = F.decidir(_res(n=2, i6=False, i7=True), {"maven"})
    assert (r, m.startswith("I6: menos de 3")) == ("reprovado", True)
    b, r, m = F.decidir(_res(i7=False), {"maven"})
    assert (r, m.startswith("I7")) == ("reprovado", True)


def test_decidir_sem_build_e_rotulo_pelos_arquivos_de_build():
    assert F.decidir(_res(build="nenhum", n=0, i6=False, i7=False), set()) == (
        "nenhum", "reprovado", "I6: sem build Maven/Gradle")
    # sem modulos reconhecidos mas com build file: build identificado, reprova por n de servicos
    b, r, m = F.decidir(_res(build="nenhum", n=0, i6=False, i7=False), {"gradle"})
    assert b == "gradle" and r == "reprovado" and "menos de 3" in m
    assert F.decidir(_res(build="nenhum", n=0, i6=False, i7=False), {"maven", "gradle"})[0] == "misto"


def test_deve_manter_aprovado_e_reprovado_i7_com_i6():
    assert F.deve_manter({"resultado": "aprovado", "i6": True, "i7": True})
    assert F.deve_manter({"resultado": "reprovado", "i6": True, "i7": False})
    assert not F.deve_manter({"resultado": "reprovado", "i6": False, "i7": False})
    assert not F.deve_manter({"resultado": "erro", "i6": "", "i7": ""})


def test_caminho_seguro():
    seguros = ["src/main/App.java", "a/b/c.txt", "pom.xml", "auxiliar/x.txt", "console.log"]
    inseguros = ["a/aux/b.txt", "CON", "x/nul.txt", "x/com1/y", "../x", "a/../b", ".git/config", "a/.GIT/x",
                 "a/b:c", "a/b.", "a/b ", "lpt9.txt", "a\\b"]
    assert all(F._caminho_seguro(c) for c in seguros)
    assert not any(F._caminho_seguro(c) for c in inseguros)


def _git(cwd, *args, entrada=None):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, input=entrada, check=True)


def test_exportar_sem_reservados_ignora_aux_e_mantem_o_resto(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "t")
    arquivos = {"pom.xml": b"<project/>", "svc/src/Main.java": b"class M {}",
                "web/pages/aux/footer.jsp": b"x", "web/pages/ok.jsp": b"y"}
    def arvore_de(d: dict) -> str:  # `git mktree` nao valida nomes (update-index recusaria "aux" no Windows)
        linhas = []
        for nome, v in sorted(d.items()):
            if isinstance(v, dict):
                linhas.append(f"040000 tree {arvore_de(v)}\t{nome}")
            else:
                sha = _git(repo, "hash-object", "-w", "--stdin", entrada=v).stdout.decode().strip()
                linhas.append(f"100644 blob {sha}\t{nome}")
        return _git(repo, "mktree", entrada=("\n".join(linhas) + "\n").encode()).stdout.decode().strip()

    raiz: dict = {}
    for caminho, dados in arquivos.items():
        *dirs, nome = caminho.split("/")
        no = raiz
        for d in dirs:
            no = no.setdefault(d, {})
        no[nome] = dados
    arvore = arvore_de(raiz)
    commit = _git(repo, "commit-tree", arvore, "-m", "x").stdout.decode().strip()
    _git(repo, "update-ref", "HEAD", commit)
    dest = tmp_path / "saida"
    subprocess.run(["git", "clone", "-q", "--no-checkout", str(repo), str(dest)], check=True)
    assert F.exportar_sem_reservados(dest)
    assert (dest / "pom.xml").read_bytes() == b"<project/>"
    assert (dest / "svc/src/Main.java").read_bytes() == b"class M {}"
    assert (dest / "web/pages/ok.jsp").read_bytes() == b"y"
    assert not (dest / "web" / "pages" / "aux").exists()


def test_executar_com_analise_injetada(tmp_path, monkeypatch):
    """Percorre a lista em ordem, grava funil.csv, mescla observacoes manuais e para no alvo."""
    emb = tmp_path / "emb.csv"
    emb.write_text("ordem,repo\n1,o/a\n2,o/b\n3,o/c\n4,o/d\n", encoding="utf-8")
    obs = tmp_path / "obs.csv"
    obs.write_text("repo,observacao\no/b,conferido manualmente\n", encoding="utf-8")
    resultados = {"o/a": _res(n=1, i6=False, i7=False), "o/b": _res(), "o/c": _res(i7=False), "o/d": _res()}
    resultados["o/a"].update(componentes=[], avisos=[])
    for k, v in resultados.items():
        v.setdefault("componentes", [{"nome": "x"}] if v["i7"] else [])
        v.setdefault("avisos", [])

    def falso_clone(repo, destino, profundidade=1):
        (destino / ".git").mkdir(parents=True, exist_ok=True)
        return True, 0.0, ""

    monkeypatch.setattr(F, "clonar", falso_clone)
    monkeypatch.setattr(F, "analisar", lambda d, repo: resultados[repo])
    monkeypatch.setattr(F, "tem_arquivos_de_build", lambda d: {"maven"})
    linhas = F.executar(2, emb, tmp_path / "repos", tmp_path / "mod", tmp_path / "funil.csv", obs)
    assert [l["repo"] for l in linhas] == ["o/a", "o/b", "o/c", "o/d"]  # 2 aprovados so em o/d
    assert [l["resultado"] for l in linhas] == ["reprovado", "aprovado", "reprovado", "aprovado"]
    assert (tmp_path / "mod" / "o__b.json").exists()
    lido = list(csv.DictReader(open(tmp_path / "funil.csv", encoding="utf-8")))
    assert list(lido[0]) == F.COLUNAS and lido[1]["observacao"].startswith("conferido manualmente")
    # reprovado em I6 foi removido; aprovado e reprovado em I7 (com I6) permanecem
    assert not (tmp_path / "repos" / "o__a").exists()
    assert (tmp_path / "repos" / "o__b").exists() and (tmp_path / "repos" / "o__c").exists()
