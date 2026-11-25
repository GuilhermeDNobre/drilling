"""Etapa C: tabelas do corpus e do funil e lista de componentes a classificar manualmente.

Uso:
    python -m mineracao.corpus [--funil data/funil.csv] [--triagem data/triagem.csv]
        [--modulos data/modulos] [--commits data/commits] [--repos data/repos] [--out results]

Saídas em `--out`:
    funil_resumo.csv, tab_funil.tex          contagem por etapa e motivo (triagem I1-I5 + exame I6/I7)
    corpus.csv, tab_corpus.tex               repo, build, serviços, componentes, commits sem merge, autores, período
    componentes_para_classificar.csv         repo, componente, dir, abrangência, pacotes e classes principais
                                             (coluna `classe` vazia: técnico | domínio | misto, preencher à mão)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

import pandas as pd

from .analise import tabela_tex
from .estatica import EXT_FONTE, IGNORAR_DIRS

RE_PACOTE = re.compile(r"^\s*package\s+([\w.]+)", re.M)


def stem(repo: str) -> str:
    return repo.replace("/", "__")


# ---------------------------------------------------------------- funil
def funil_resumo(triagem: pd.DataFrame, funil: pd.DataFrame) -> pd.DataFrame:
    """Contagens por etapa. Triagem: uma linha por motivo de exclusão (primeiro critério que falha)."""
    linhas = [{"etapa": "I1 base unificada", "criterio": "candidatos", "n": len(triagem)}]
    excl = triagem[triagem["resultado"] == "excluido"]
    for motivo, n in excl["motivo"].value_counts().items():
        linhas.append({"etapa": "Triagem I2-I5, E1-E2", "criterio": f"excluidos: {motivo}", "n": int(n)})
    n_apr_tri = int((triagem["resultado"] == "aprovado").sum())
    linhas.append({"etapa": "Triagem I2-I5, E1-E2", "criterio": "aprovados (lista embaralhada)", "n": n_apr_tri})
    linhas.append({"etapa": "Exame I6/I7", "criterio": "examinados (ordem sequencial)", "n": len(funil)})
    rep = funil[funil["resultado"] == "reprovado"]
    for motivo, n in rep["motivo"].map(lambda m: re.sub(r" \(\d+\)$", "", m)).value_counts().items():
        linhas.append({"etapa": "Exame I6/I7", "criterio": f"reprovados: {motivo}", "n": int(n)})
    erros = funil[funil["resultado"] == "erro"]
    if len(erros):
        linhas.append({"etapa": "Exame I6/I7", "criterio": "erro (nao analisado)", "n": len(erros)})
    linhas.append({"etapa": "Exame I6/I7", "criterio": "aprovados (corpus)", "n": int((funil["resultado"] == "aprovado").sum())})
    linhas.append({"etapa": "Exame I6/I7", "criterio": "nao examinados (lista encerrada ao atingir o alvo)",
                   "n": n_apr_tri - len(funil)})
    return pd.DataFrame(linhas)


def proporcao_compartilhamento(funil: pd.DataFrame) -> pd.DataFrame:
    """RQ1: proporção de sistemas com compartilhamento (I7) entre os examinados na etapa estática.
    A coluna ``i7`` do funil é gravada para todo examinado, também para os reprovados em I6. Duas
    leituras do denominador (decisão da equipe pendente, D-EST-6): todos os examinados, ou só os que
    atendem I6 (>= 3 serviços; um sistema com < 3 serviços nem entra no escopo do estudo)."""
    i6 = funil["i6"].astype(str).str.lower() == "true"
    i7 = funil["i7"].astype(str).str.lower() == "true"
    linhas = [("examinados (I6 e I7 avaliados)", len(funil), int(i7.sum())),
              ("examinados que atendem I6", int(i6.sum()), int((i6 & i7).sum()))]
    return pd.DataFrame([{"denominador": d, "n_denominador": n, "n_i7": k,
                          "proporcao": (k / n) if n else float("nan")} for d, n, k in linhas])


def tab_funil_tex(resumo: pd.DataFrame) -> str:
    resumo = resumo.assign(criterio=resumo["criterio"].str.replace("<", "$<$", regex=False))
    return tabela_tex(resumo, [("etapa", "Etapa", "t"), ("criterio", "Crit\\'erio / motivo", "t"), ("n", "n", "i")])


# ---------------------------------------------------------------- corpus
def linha_corpus(repo: str, modulos: dict, commits: pd.DataFrame) -> dict:
    datas = pd.to_datetime(commits["data"], utc=True, errors="coerce").dropna()
    return {
        "repo": repo, "build": modulos["build"], "servicos": modulos["n_servicos"],
        "componentes": len(modulos.get("componentes", [])),
        "commits_sem_merge": len(commits), "autores": int(commits["autor_email"].nunique()),
        "inicio": datas.min().strftime("%Y-%m-%d") if len(datas) else "",
        "fim": datas.max().strftime("%Y-%m-%d") if len(datas) else "",
    }


def corpus(funil: pd.DataFrame, modulos_dir: Path, commits_dir: Path) -> pd.DataFrame:
    linhas = []
    for repo in funil.loc[funil["resultado"] == "aprovado", "repo"]:
        s = stem(repo)
        mod = json.loads((modulos_dir / f"{s}.json").read_text(encoding="utf-8"))
        cm = pd.read_csv(commits_dir / f"{s}.csv", dtype=str)
        linhas.append(linha_corpus(repo, mod, cm))
    return pd.DataFrame(linhas)


def tab_corpus_tex(df: pd.DataFrame) -> str:
    d = df.copy()
    d["periodo"] = d["inicio"] + " a " + d["fim"]
    return tabela_tex(d, [("repo", "Sistema", "t"), ("build", "Build", "t"), ("servicos", "Servi\\c{c}os", "i"),
                          ("componentes", "Componentes", "i"), ("commits_sem_merge", "Commits", "i"),
                          ("autores", "Autores", "i"), ("periodo", "Per\\'iodo", "t")])


# ---------------------------------------------------------------- componentes a classificar
def pacotes_e_classes(raiz: Path, n_pacotes: int = 5, n_classes: int = 8) -> dict:
    """Pacotes (por nº de arquivos) e classes (maiores arquivos) do código-fonte de produção em `raiz`."""
    pacotes: Counter = Counter()
    tamanhos: list[tuple[int, str]] = []
    n = 0
    for atual, dirs, files in os.walk(raiz):
        rel = Path(atual).relative_to(raiz).parts
        if "src" in rel:
            i = rel.index("src")
            if i + 1 < len(rel) and "test" in rel[i + 1].lower():
                dirs[:] = []
                continue
        dirs[:] = sorted(d for d in dirs if d not in IGNORAR_DIRS)
        for f in sorted(files):
            if Path(f).suffix not in EXT_FONTE:
                continue
            n += 1
            caminho = Path(atual, f)
            try:
                txt = caminho.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            m = RE_PACOTE.search(txt)
            pacotes[m.group(1) if m else "(sem pacote)"] += 1
            tamanhos.append((len(txt), Path(f).stem))
    classes = [nome for _, nome in sorted(tamanhos, key=lambda t: (-t[0], t[1]))[:n_classes]]
    return {"n_arquivos_fonte": n,
            "pacotes_principais": "; ".join(f"{p} ({c})" for p, c in pacotes.most_common(n_pacotes)),
            "classes_principais": "; ".join(classes)}


def componentes_para_classificar(funil: pd.DataFrame, modulos_dir: Path, repos_dir: Path) -> pd.DataFrame:
    linhas = []
    for repo in funil.loc[funil["resultado"] == "aprovado", "repo"]:
        s = stem(repo)
        mod = json.loads((modulos_dir / f"{s}.json").read_text(encoding="utf-8"))
        for c in mod.get("componentes", []):
            info = pacotes_e_classes(repos_dir / s / c["dir"]) if (repos_dir / s / c["dir"]).is_dir() else {
                "n_arquivos_fonte": "", "pacotes_principais": "", "classes_principais": ""}
            linhas.append({"repo": repo, "componente": c["nome"], "dir": c["dir"],
                           "abrangencia": c["abrangencia"], "abrangencia_direta": c["abrangencia_direta"],
                           "dependentes_diretos": ";".join(c.get("dependentes_diretos", [])),
                           **info, "classe": ""})
    cols = ["repo", "componente", "dir", "abrangencia", "abrangencia_direta", "dependentes_diretos",
            "n_arquivos_fonte", "pacotes_principais", "classes_principais", "classe"]
    return pd.DataFrame(linhas, columns=cols)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Tabelas do corpus/funil e componentes a classificar.")
    ap.add_argument("--funil", default="data/funil.csv")
    ap.add_argument("--triagem", default="data/triagem.csv")
    ap.add_argument("--modulos", default="data/modulos")
    ap.add_argument("--commits", default="data/commits")
    ap.add_argument("--repos", default="data/repos")
    ap.add_argument("--out", default="results")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    funil = pd.read_csv(a.funil, dtype=str, keep_default_na=False)
    triagem = pd.read_csv(a.triagem, dtype=str)
    r = funil_resumo(triagem, funil)
    r.to_csv(out / "funil_resumo.csv", index=False)
    (out / "tab_funil.tex").write_text(tab_funil_tex(r), encoding="utf-8")
    proporcao_compartilhamento(funil).to_csv(out / "rq1_proporcao_sistemas_compartilhamento.csv", index=False)
    c = corpus(funil, Path(a.modulos), Path(a.commits))
    c.to_csv(out / "corpus.csv", index=False)
    (out / "tab_corpus.tex").write_text(tab_corpus_tex(c), encoding="utf-8")
    comp = componentes_para_classificar(funil, Path(a.modulos), Path(a.repos))
    comp.to_csv(out / "componentes_para_classificar.csv", index=False)
    print(r.to_string(index=False))
    print(c.to_string(index=False))
    print(f"{len(comp)} componentes a classificar")
    return 0


if __name__ == "__main__":
    sys.exit(main())
