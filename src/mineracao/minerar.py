"""Etapa C: mineração do histórico dos sistemas aprovados em `data/funil.csv`.

Uso:
    python -m mineracao.minerar [--funil data/funil.csv] [--repos data/repos] [--modulos data/modulos]
        [--commits data/commits] [--custo data/mineracao_custo.csv] [repo ...]

Para cada aprovado (ou os `repo` nomeados): clone completo (sem --depth; um clone raso existente é
convertido com `git fetch --unshallow`, o que não move o HEAD analisado em `modulos/*.json`),
`historico.extrair` com o `modulos.json` do HEAD e registro do custo (tempos, nº de commits) em
`data/mineracao_custo.csv`.
"""
from __future__ import annotations

import argparse
import csv
import subprocess
import sys
import time
from pathlib import Path

from . import historico
from .funil import clonar, stem


def completar_clone(repo: str, destino: Path) -> float:
    """Garante clone completo; devolve segundos gastos."""
    t0 = time.time()
    if not (destino / ".git").is_dir():
        ok, _, msg = clonar(repo, destino, profundidade=None)
        if not ok:
            raise RuntimeError(f"clone de {repo} falhou: {msg}")
    else:
        r = subprocess.run(["git", "-c", "core.longpaths=true", "-C", str(destino), "rev-parse",
                            "--is-shallow-repository"], capture_output=True, text=True)
        if r.stdout.strip() == "true":
            subprocess.run(["git", "-c", "core.longpaths=true", "-C", str(destino), "fetch", "-q", "--unshallow"],
                           check=True)
    return time.time() - t0


def aprovados(funil: Path) -> list[str]:
    with open(funil, newline="", encoding="utf-8") as f:
        return [r["repo"] for r in csv.DictReader(f) if r["resultado"] == "aprovado"]


def minerar(repo: str, repos: Path, modulos: Path, commits: Path) -> dict:
    s = stem(repo)
    t_clone = completar_clone(repo, repos / s)
    t0 = time.time()
    n = historico.extrair(repos / s, modulos / f"{s}.json", commits / f"{s}.csv")
    return {"repo": repo, "commits_sem_merge": n, "segundos_clone_completo": round(t_clone, 1),
            "segundos_extracao": round(time.time() - t0, 1)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Mineração do histórico dos aprovados.")
    ap.add_argument("repos_nomeados", nargs="*", help="owner/repo (padrão: todos os aprovados)")
    ap.add_argument("--funil", default="data/funil.csv")
    ap.add_argument("--repos", default="data/repos")
    ap.add_argument("--modulos", default="data/modulos")
    ap.add_argument("--commits", default="data/commits")
    ap.add_argument("--custo", default="data/mineracao_custo.csv")
    a = ap.parse_args(argv)
    alvos = a.repos_nomeados or aprovados(Path(a.funil))
    custo = Path(a.custo)
    existentes = {}
    if custo.exists():
        with open(custo, newline="", encoding="utf-8") as f:
            existentes = {r["repo"]: r for r in csv.DictReader(f)}
    for repo in alvos:
        r = minerar(repo, Path(a.repos), Path(a.modulos), Path(a.commits))
        print(r, flush=True)
        existentes[repo] = r
        with open(custo, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, ["repo", "commits_sem_merge", "segundos_clone_completo", "segundos_extracao"])
            w.writeheader()
            w.writerows(existentes.values())
    return 0


if __name__ == "__main__":
    sys.exit(main())
