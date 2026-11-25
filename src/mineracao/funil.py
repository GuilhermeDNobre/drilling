"""Exame sequencial I6/I7 (etapa 3 da seleção): percorre ``data/embaralhada.csv`` na ordem.

Uso:
    python -m mineracao.funil [--alvo 8] [--embaralhada data/embaralhada.csv] [--repos data/repos]
        [--modulos data/modulos] [--funil data/funil.csv] [--obs data/observacoes_funil.csv]
        [--manter-todos]

Para cada candidato: ``git clone --depth 1``, ``estatica.analisar``, ``data/modulos/<owner__repo>.json`` e
uma linha em ``data/funil.csv`` (ordem, repo, build, n_servicos, n_componentes, i6, i7, resultado,
motivo, observacao). Para ao atingir ``--alvo`` aprovados (I6 e I7) ou ao fim da lista.

Clones rasos de reprovados são removidos após a análise, EXCETO reprovados em I7 com >= 3 serviços
(precisam de conferência manual dos arquivos de build); esses ficam em ``data/repos`` até a conferência
(use ``--limpar-reprovados`` depois). Clones já existentes são reutilizados (a re-execução do funil não
reclona). A coluna ``observacao`` junta as anotações manuais de ``data/observacoes_funil.csv``
(colunas ``repo,observacao``) com notas automáticas (custo do clone/análise, avisos do parser).
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

from .estatica import IGNORAR_DIRS, analisar

COLUNAS = ["ordem", "repo", "build", "n_servicos", "n_componentes", "i6", "i7", "resultado", "motivo",
           "observacao"]
MOTIVO_SEM_BUILD = "sem build Maven/Gradle"


def stem(repo: str) -> str:
    return repo.replace("/", "__")


def _rm(func, path, exc):  # arquivos .git são somente leitura no Windows
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remover(d: Path) -> None:
    if d.exists():
        shutil.rmtree(d, onerror=_rm)


def clonar(repo: str, destino: Path, profundidade: int | None = 1) -> tuple[bool, float, str]:
    """Clone (raso por padrão). Devolve (ok, segundos, mensagem de erro). Reutiliza clone existente."""
    if (destino / ".git").is_dir():
        return True, 0.0, ""
    remover(destino)
    destino.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["git", "-c", "core.longpaths=true", "clone", "-q"]
    if profundidade:
        cmd += ["--depth", str(profundidade)]
    cmd += [f"https://github.com/{repo}.git", str(destino)]
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    t0 = time.time()
    for _ in range(2):
        r = subprocess.run(cmd, capture_output=True, text=True, env=env)
        if r.returncode == 0:
            return True, time.time() - t0, ""
        remover(destino)
        if "invalid path" in r.stderr:  # nome reservado do Windows (aux, con, nul...) na arvore
            r2 = subprocess.run(cmd[:-2] + ["--no-checkout"] + cmd[-2:], capture_output=True, text=True, env=env)
            if r2.returncode == 0 and exportar_sem_reservados(destino):
                return True, time.time() - t0, NOTA_RESERVADOS
            remover(destino)
            return False, time.time() - t0, r.stderr.strip()[:300]
    return False, time.time() - t0, r.stderr.strip()[:300]


NOTA_RESERVADOS = ("arvore exportada sem arquivos/diretorios com nome reservado do Windows (aux, con, nul...) "
                   "que o NTFS nao cria")
_RESERVADOS = {"aux", "con", "prn", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}


def _caminho_seguro(caminho: str) -> bool:
    """Caminho relativo gravavel no Windows: sem '..', '.git', nomes reservados, ':', '\\', ponto/espaco final."""
    for c in caminho.split("/"):
        if (c in ("", ".", "..") or c.lower() == ".git" or c.split(".")[0].lower() in _RESERVADOS
                or any(ch in c for ch in ':\\<>"|?*') or c.endswith((".", " "))):
            return False
    return True


def exportar_sem_reservados(destino: Path) -> bool:
    """Grava em `destino` os blobs de HEAD de um clone --no-checkout (exceto symlinks, submodulos e
    caminhos inseguros/reservados), sem usar o checkout do git nem afrouxar as protecoes do NTFS."""
    g = ["git", "-c", "core.longpaths=true", "-C", str(destino)]
    ls = subprocess.run(g + ["ls-tree", "-r", "-z", "HEAD"], capture_output=True)
    if ls.returncode:
        return False
    itens = []
    for reg in ls.stdout.split(b"\0"):
        if not reg:
            continue
        meta, caminho = reg.split(b"\t", 1)
        modo, tipo, sha = meta.decode().split()
        caminho = caminho.decode("utf-8", "replace")
        if tipo == "blob" and modo in ("100644", "100755") and _caminho_seguro(caminho):
            itens.append((sha, caminho))
    proc = subprocess.Popen(g + ["cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    for sha, caminho in itens:
        proc.stdin.write(sha.encode() + b"\n")
        proc.stdin.flush()
        cab = proc.stdout.readline().split()
        dados = proc.stdout.read(int(cab[2]))
        proc.stdout.read(1)  # \n final
        alvo = destino / caminho
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_bytes(dados)
    proc.stdin.close()
    proc.wait()
    return True


def tem_arquivos_de_build(repo_dir: Path) -> set[str]:
    achados: set[str] = set()
    for atual, dirs, files in os.walk(repo_dir):
        dirs[:] = [d for d in dirs if d not in IGNORAR_DIRS and d != "src"]
        for f in files:
            if f == "pom.xml":
                achados.add("maven")
            elif f in ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"):
                achados.add("gradle")
    return achados


def tamanho_mb(d: Path) -> float:
    total = 0
    for atual, _, files in os.walk(d):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(atual, f))
            except OSError:
                pass
    return total / 1e6


def decidir(res: dict, builds_achados: set[str]) -> tuple[str, str, str]:
    """(build, resultado, motivo) a partir do JSON da análise; I6 antes de I7."""
    build = res["build"]
    if build == "nenhum":
        build = "misto" if len(builds_achados) > 1 else (next(iter(builds_achados)) if builds_achados else "nenhum")
    if build == "nenhum":
        return build, "reprovado", f"I6: {MOTIVO_SEM_BUILD}"
    if not res["i6"]:
        return build, "reprovado", f"I6: menos de 3 servicos de negocio ({res['n_servicos']})"
    if not res["i7"]:
        return build, "reprovado", "I7: nenhum componente compartilhado"
    return build, "aprovado", ""


def ler_obs(caminho: Path) -> dict[str, str]:
    if not caminho.exists():
        return {}
    with open(caminho, newline="", encoding="utf-8") as f:
        return {r["repo"]: r["observacao"] for r in csv.DictReader(f)}


def ler_embaralhada(caminho: Path) -> list[tuple[int, str]]:
    with open(caminho, newline="", encoding="utf-8") as f:
        return [(int(r["ordem"]), r["repo"]) for r in csv.DictReader(f)]


def examinar(ordem: int, repo: str, repos_dir: Path, modulos_dir: Path, obs: dict[str, str]) -> tuple[dict, Path]:
    destino = repos_dir / stem(repo)
    ok, t_clone, msg = clonar(repo, destino)
    linha = {"ordem": ordem, "repo": repo, "build": "", "n_servicos": "", "n_componentes": "",
             "i6": "", "i7": "", "resultado": "erro", "motivo": "", "observacao": ""}
    auto: list[str] = []
    if not ok:
        linha["motivo"] = f"falha no clone: {msg}"
        return linha, destino
    t0 = time.time()
    res = analisar(destino, repo)
    t_an = time.time() - t0
    (modulos_dir).mkdir(parents=True, exist_ok=True)
    (modulos_dir / f"{stem(repo)}.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    build, resultado, motivo = decidir(res, tem_arquivos_de_build(destino))
    linha.update(build=build, n_servicos=res["n_servicos"], n_componentes=len(res["componentes"]),
                 i6=res["i6"], i7=res["i7"], resultado=resultado, motivo=motivo)
    if msg == NOTA_RESERVADOS:
        auto.append(msg)
    if t_clone:
        auto.append(f"clone raso {t_clone:.0f}s/{tamanho_mb(destino):.0f}MB; analise {t_an:.0f}s")
    else:
        auto.append(f"analise {t_an:.0f}s")
    if res.get("modulos_sem_codigo_compartilhados"):
        auto.append("sem codigo (D-EQ-1): " + ",".join(c["nome"] for c in res["modulos_sem_codigo_compartilhados"]))
    if res["avisos"]:
        auto.append(f"{len(res['avisos'])} aviso(s) do parser")
    manual = obs.get(repo, "")
    linha["observacao"] = " | ".join(x for x in [manual] + auto if x)
    return linha, destino


def deve_manter(linha: dict) -> bool:
    if linha["resultado"] == "aprovado":
        return True
    return linha["i6"] is True and linha["i7"] is False  # reprovado em I7 com >= 3 serviços


def executar(alvo: int, embaralhada: Path, repos_dir: Path, modulos_dir: Path, funil: Path, obs_csv: Path,
             manter_todos: bool = False) -> list[dict]:
    obs = ler_obs(obs_csv)
    linhas: list[dict] = []
    aprovados = 0
    funil.parent.mkdir(parents=True, exist_ok=True)
    for ordem, repo in ler_embaralhada(embaralhada):
        linha, destino = examinar(ordem, repo, repos_dir, modulos_dir, obs)
        linhas.append(linha)
        if linha["resultado"] == "aprovado":
            aprovados += 1
        print(f"[{ordem:3d}] {repo}: {linha['resultado']} build={linha['build']} servicos={linha['n_servicos']} "
              f"comp={linha['n_componentes']} {linha['motivo']}", flush=True)
        if not manter_todos and not deve_manter(linha):
            remover(destino)
        with open(funil, "w", newline="", encoding="utf-8") as f:  # regrava a cada passo (retomável à vista)
            w = csv.DictWriter(f, COLUNAS)
            w.writeheader()
            w.writerows(linhas)
        if aprovados >= alvo:
            break
    print(f"{len(linhas)} examinados, {aprovados} aprovados")
    return linhas


def limpar_reprovados(funil: Path, repos_dir: Path) -> None:
    with open(funil, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["resultado"] != "aprovado":
                remover(repos_dir / stem(r["repo"]))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Exame sequencial I6/I7.")
    ap.add_argument("--alvo", type=int, default=8)
    ap.add_argument("--embaralhada", default="data/embaralhada.csv")
    ap.add_argument("--repos", default="data/repos")
    ap.add_argument("--modulos", default="data/modulos")
    ap.add_argument("--funil", default="data/funil.csv")
    ap.add_argument("--obs", default="data/observacoes_funil.csv")
    ap.add_argument("--manter-todos", action="store_true")
    ap.add_argument("--limpar-reprovados", action="store_true",
                    help="só remove os clones de reprovados listados em --funil e sai")
    a = ap.parse_args(argv)
    if a.limpar_reprovados:
        limpar_reprovados(Path(a.funil), Path(a.repos))
        return 0
    executar(a.alvo, Path(a.embaralhada), Path(a.repos), Path(a.modulos), Path(a.funil), Path(a.obs),
             a.manter_todos)
    return 0


if __name__ == "__main__":
    sys.exit(main())
