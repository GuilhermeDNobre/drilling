"""Análise estatística por sistema, tabelas CSV/.tex e amostra de inspeção manual.

Uso:
    python -m mineracao.analise [--modulos-dir data/modulos] [--commits-dir data/commits]
        [--out results] [--classes data/classes_componentes.csv] [sistemas ...]

Sem argumentos de sistema, analisa todo ``<stem>.json`` de ``modulos-dir`` que tenha
``<stem>.csv`` em ``commits-dir``, exceto stems iniciados por ``provisorio__`` (só se nomeados).

Decisões estatísticas (ver DECISOES.md):
- RQ2: Mann-Whitney U bilateral, pares com x sem componente em comum, alfa = 0,05. A flag
  ``compartilha_componente`` ignora componentes universais (D-EQ-2); a regra literal é só descritiva.
  Família de Holm POR SISTEMA = {análise original, análise de sensibilidade (sem commits > P95)}.
  A sensibilidade remove commits com n_arquivos > P95, com o P95 calculado sobre os commits MAPEADOS
  (tocam algum módulo; D-EQ-3). Testes sem p-valor (grupo com n < 2) ficam fora da família; ficam só descritivos.
- Delta de Cliff positivo = pares COM componente tendem a ter Jaccard maior.
- RQ3: Spearman(abrangência, taxa) por sistema: p-valor só com n >= 5 componentes com taxa definida
  e ambas as variáveis não constantes (``SPEARMAN_N_MIN``); abaixo disso (n = 3 ou 4) reporta-se só
  o rho descritivo, sem p. Kruskal-Wallis por classe só se houver >= 2 classes e TODAS com n >= 3
  (``KRUSKAL_N_CLASSE_MIN``); caso contrário só n e mediana por classe (D-EST-6 em DECISOES.md).
  Spearman e Kruskal-Wallis não entram na família de Holm (a metodologia restringe o Holm à RQ2).
- Agregado entre sistemas: apenas descritivo.
"""
from __future__ import annotations

import argparse
import math
import random
import sys
import unicodedata
import warnings
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
from scipy import stats

from . import metricas as M

SEMENTE = 865681335
ALFA = 0.05
N_AMOSTRA = 20
# Amostra mínima para reportar p-valor na RQ3 (D-EST-6). Abaixo disso, só estatística descritiva.
SPEARMAN_N_MIN = 5          # componentes com taxa de propagação definida
KRUSKAL_CLASSES_MIN = 2     # classes distintas presentes
KRUSKAL_N_CLASSE_MIN = 3    # componentes por classe (todas as classes presentes)


# ---------------------------------------------------------------- estatística

def cliffs_delta(x, y) -> float:
    """Delta de Cliff = (#(x>y) - #(x<y)) / (n_x * n_y), em [-1, 1]. NaN se algum grupo vazio.
    Positivo: valores de x tendem a ser maiores que os de y."""
    x = np.asarray(list(x), dtype=float)
    y = np.sort(np.asarray(list(y), dtype=float))
    if len(x) == 0 or len(y) == 0:
        return float("nan")
    menores = np.searchsorted(y, x, side="left")           # y < x
    n_maior = int(menores.sum())
    n_menor = int((len(y) - np.searchsorted(y, x, side="right")).sum())  # y > x
    return (n_maior - n_menor) / (len(x) * len(y))


def holm(pvalores) -> list[float]:
    """P-valores ajustados de Holm-Bonferroni (monótonos, limitados a 1). NaN é preservado e
    não conta para m."""
    p = np.asarray(list(pvalores), dtype=float)
    ajust = np.full(len(p), np.nan)
    idx = [i for i in range(len(p)) if not np.isnan(p[i])]
    m = len(idx)
    ordem = sorted(idx, key=lambda i: p[i])
    maximo = 0.0
    for k, i in enumerate(ordem):
        maximo = max(maximo, (m - k) * p[i])
        ajust[i] = min(1.0, maximo)
    return [float(v) for v in ajust]


def _descr(v) -> dict:
    v = pd.Series(list(v), dtype=float).dropna()
    if len(v) == 0:
        return {"n": 0, "mediana": np.nan, "q1": np.nan, "q3": np.nan, "max": np.nan}
    return {"n": len(v), "mediana": float(v.median()), "q1": float(v.quantile(.25)),
            "q3": float(v.quantile(.75)), "max": float(v.max())}


def mann_whitney(com, sem) -> dict:
    """MWU bilateral com/sem. p = NaN se algum grupo tem n < 2 (só descritivo)."""
    com = [v for v in com if not np.isnan(v)]
    sem = [v for v in sem if not np.isnan(v)]
    r = {"n_com": len(com), "n_sem": len(sem),
         "mediana_com": float(np.median(com)) if com else np.nan,
         "mediana_sem": float(np.median(sem)) if sem else np.nan,
         "U": np.nan, "p": np.nan, "cliff_delta": cliffs_delta(com, sem),
         "so_descritivo": True}
    if len(com) >= 2 and len(sem) >= 2:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            res = stats.mannwhitneyu(com, sem, alternative="two-sided")
        # todos os valores idênticos: o SciPy devolve p = NaN (variância nula); isso é "sem teste"
        r["U"], r["p"] = float(res.statistic), float(res.pvalue)
        r["so_descritivo"] = bool(np.isnan(res.pvalue))
    return r


# ---------------------------------------------------------------- por sistema

def analisar_rq2(commits: pd.DataFrame, modulos: dict) -> pd.DataFrame:
    """Linhas ``variante`` in {original, sensibilidade_p95} com MWU, Cliff e p ajustado (Holm). O P95
    da sensibilidade é calculado sobre os commits mapeados (D-EQ-3)."""
    filtrado, limite = M.filtrar_p95(commits)
    linhas = []
    for nome, df in (("original", commits), ("sensibilidade_p95", filtrado)):
        pares = M.jaccard_pares(df, modulos)
        validos, n_excl = M.pares_validos(pares)
        com = validos.loc[validos["compartilha_componente"], "jaccard"]
        sem = validos.loc[~validos["compartilha_componente"], "jaccard"]
        r = mann_whitney(com, sem)
        # D-EQ-2: regra literal (todos os componentes) reportada só descritivamente, sem p-valor.
        com_l = validos.loc[validos["compartilha_componente_literal"], "jaccard"]
        sem_l = validos.loc[~validos["compartilha_componente_literal"], "jaccard"]
        r.update({"n_com_literal": len(com_l), "n_sem_literal": len(sem_l),
                  "mediana_com_literal": float(com_l.median()) if len(com_l) else np.nan,
                  "mediana_sem_literal": float(sem_l.median()) if len(sem_l) else np.nan,
                  "cliff_delta_literal": cliffs_delta(com_l, sem_l),
                  "n_componentes_universais": len(M.componentes_universais(modulos))})
        r.update({"variante": nome, "n_commits": len(df), "limite_p95": limite if nome != "original" else np.nan,
                  "n_pares_excluidos_nan": n_excl})
        linhas.append(r)
    out = pd.DataFrame(linhas)
    out["p_holm"] = holm(out["p"])
    out["significativo"] = out["p_holm"] < ALFA
    return out


def spearman_abrangencia(valido: pd.DataFrame) -> dict:
    """Spearman(abrangência, taxa de propagação) sobre componentes com taxa definida. rho é sempre
    reportado quando calculável (n >= 3, variáveis não constantes); o p-valor só com
    n >= ``SPEARMAN_N_MIN`` (senão ``so_descritivo = True`` e p = NaN)."""
    sp = {"n": len(valido), "rho": np.nan, "p": np.nan, "so_descritivo": True}
    if (len(valido) >= 3 and valido["abrangencia"].nunique() > 1
            and valido["taxa_propagacao"].nunique() > 1):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            res = stats.spearmanr(valido["abrangencia"], valido["taxa_propagacao"])
        sp["rho"] = float(res.statistic)  # sempre reportado como descritivo
        if len(valido) >= SPEARMAN_N_MIN and not np.isnan(res.pvalue):  # D-EST-6
            sp.update(p=float(res.pvalue), so_descritivo=False)
    return sp


def kruskal_por_classe(valido: pd.DataFrame) -> pd.DataFrame:
    """Taxas de propagação por classe (coluna ``classe``). Componentes sem classe ficam de fora.
    Kruskal-Wallis só com >= ``KRUSKAL_CLASSES_MIN`` classes e TODAS com n >= ``KRUSKAL_N_CLASSE_MIN``."""
    v = valido.dropna(subset=["classe"])
    grupos = {c: g["taxa_propagacao"].tolist() for c, g in v.groupby("classe")}
    linhas = [{"classe": c, "n": len(g), "mediana": float(np.median(g))} for c, g in sorted(grupos.items())]
    kw = pd.DataFrame(linhas, columns=["classe", "n", "mediana"])
    kw["H"], kw["p"], kw["so_descritivo"] = np.nan, np.nan, True
    if (len(grupos) >= KRUSKAL_CLASSES_MIN
            and all(len(g) >= KRUSKAL_N_CLASSE_MIN for g in grupos.values())):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                res = stats.kruskal(*grupos.values())
            if not np.isnan(res.pvalue):  # versões novas do SciPy devolvem NaN (sem erro) se tudo é idêntico
                kw["H"], kw["p"], kw["so_descritivo"] = float(res.statistic), float(res.pvalue), False
        except ValueError:  # versões antigas: todos os valores idênticos
            pass
    return kw


def analisar_rq3(commits: pd.DataFrame, modulos: dict, classes: Optional[dict[str, str]] = None):
    """Devolve (tabela de propagação por componente, dict Spearman, DataFrame Kruskal por classe)."""
    prop = M.taxa_propagacao(commits, modulos)
    if classes:
        prop["classe"] = prop["componente"].map(classes)
    valido = prop.dropna(subset=["taxa_propagacao"])
    sp = spearman_abrangencia(valido)
    kw = kruskal_por_classe(valido) if classes else None
    return prop, sp, kw


def agregado_rq3(prop: pd.DataFrame) -> pd.DataFrame:
    """Spearman e Kruskal-Wallis com os componentes de TODOS os sistemas juntos (exploratório: não há
    independência entre componentes do mesmo sistema). Uma linha por teste; ``prop`` pode ter ``classe``."""
    valido = prop.dropna(subset=["taxa_propagacao"])
    sp = spearman_abrangencia(valido)
    linhas = [{"teste": "spearman_abrangencia_x_taxa", "n": sp["n"], "estatistica": sp["rho"], "p": sp["p"],
               "so_descritivo": sp["so_descritivo"]}]
    if "classe" in valido and valido["classe"].notna().any():
        kw = kruskal_por_classe(valido)
        linhas.append({"teste": "kruskal_taxa_por_classe", "n": int(kw["n"].sum()),
                       "estatistica": kw["H"].iloc[0], "p": kw["p"].iloc[0],
                       "so_descritivo": bool(kw["so_descritivo"].iloc[0])})
        for r in kw.itertuples():
            linhas.append({"teste": f"classe_{r.classe}_mediana", "n": r.n, "estatistica": r.mediana,
                           "p": np.nan, "so_descritivo": True})
    return pd.DataFrame(linhas, columns=["teste", "n", "estatistica", "p", "so_descritivo"])


def amostra_inspecao(commits: pd.DataFrame, repo: str, n: int = N_AMOSTRA,
                     semente: int = SEMENTE) -> pd.DataFrame:
    """Até ``n`` commits multisserviço: ``random.Random(semente).sample`` sobre a lista ordenada por sha."""
    if "set_servicos" not in commits:
        commits = M.preparar_commits(commits)
    multi = commits[commits["set_servicos"].map(len) >= 2].sort_values("sha")
    shas = multi["sha"].tolist()
    escolhidos = random.Random(semente).sample(shas, min(n, len(shas)))
    sel = multi.set_index("sha").loc[escolhidos].reset_index()
    sel["url"] = [f"https://github.com/{repo}/commit/{s}" for s in sel["sha"]]
    sel["reflete_dependencia_real"] = ""
    sel["observacao"] = ""
    cols = ["sha", "data", "n_arquivos", "servicos", "componentes", "url",
            "reflete_dependencia_real", "observacao"]
    return sel[[c for c in cols if c in sel.columns]]


# ---------------------------------------------------------------- LaTeX

def _tex_escape(s) -> str:
    return (str(s).replace("\\", r"\textbackslash{}").replace("_", r"\_").replace("&", r"\&")
            .replace("%", r"\%").replace("#", r"\#")
            .replace("~", r"\textasciitilde{}").replace("^", r"\textasciicircum{}"))


def _num(v, casas=2) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "--"
    if isinstance(v, (int, np.integer)):
        return str(int(v))
    return f"{v:.{casas}f}".replace(".", "{,}")


def _p(v) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "--"
    return "$<$0{,}001" if v < 0.001 else f"{v:.3f}".replace(".", "{,}")


def tabela_tex(df: pd.DataFrame, colunas: list[tuple[str, str, str]]) -> str:
    """Tabular booktabs. ``colunas`` = [(coluna, cabeçalho, tipo)], tipo em {t, n, i, p, b}
    (texto, decimal, inteiro, p-valor, booleano sim/não)."""
    alinh = "".join("l" if t == "t" else "r" for _, _, t in colunas)
    linhas = [r"\begin{tabular}{" + alinh + "}", r"\toprule",
              " & ".join(r"\textbf{" + h + "}" for _, h, _ in colunas) + r" \\", r"\midrule"]
    for _, row in df.iterrows():
        cel = []
        for c, _, t in colunas:
            v = row[c]
            cel.append(_tex_escape(v) if t == "t" else _p(v) if t == "p" else
                       ("sim" if v else "n\\~ao") if t == "b" else
                       _num(v, 0) if t == "i" else _num(v, 2))
        linhas.append(" & ".join(cel) + r" \\")
    linhas += [r"\bottomrule", r"\end{tabular}", ""]
    return "\n".join(linhas)


# ---------------------------------------------------------------- orquestração

CLASSES_VALIDAS = ("tecnico", "dominio", "misto")


def _norm_classe(v) -> str:
    s = unicodedata.normalize("NFKD", str(v)).encode("ascii", "ignore").decode().strip().lower()
    return s


def carregar_classes(caminho) -> Optional[pd.DataFrame]:
    """Lê ``classes_componentes.csv`` (repo, componente, classe). Rótulos são normalizados (sem acento,
    minúsculos) e devem ser ``tecnico|dominio|misto``; rótulo desconhecido, vazio ou (repo, componente)
    duplicado interrompe a análise (um erro de digitação criaria uma classe espúria no Kruskal)."""
    caminho = Path(caminho)
    if not caminho.exists():
        return None
    df = pd.read_csv(caminho, dtype=str)
    df["classe"] = df["classe"].map(_norm_classe)
    invalidas = sorted(set(df["classe"]) - set(CLASSES_VALIDAS))
    if invalidas:
        raise ValueError(f"{caminho}: rótulos de classe inválidos {invalidas}; use {CLASSES_VALIDAS}")
    dup = df[df.duplicated(["repo", "componente"], keep=False)]
    if len(dup):
        raise ValueError(f"{caminho}: (repo, componente) duplicados: {dup[['repo', 'componente']].values.tolist()}")
    return df


def analisar_sistema(stem: str, modulos_dir: Path, commits_dir: Path, out: Path,
                     classes_df: Optional[pd.DataFrame]) -> dict:
    import json
    modulos = json.loads((modulos_dir / f"{stem}.json").read_text(encoding="utf-8"))
    repo = modulos.get("repo", stem.replace("__", "/", 1))
    commits = M.ler_commits(commits_dir / f"{stem}.csv")
    classes = None
    if classes_df is not None:
        sub = classes_df[classes_df["repo"] == repo]
        classes = dict(zip(sub["componente"], sub["classe"])) or None

    pares = M.jaccard_pares(commits, modulos)
    pares.to_csv(out / f"pares_{stem}.csv", index=False)
    rq2 = analisar_rq2(commits, modulos)
    rq2.insert(0, "repo", repo)
    prop, sp, kw = analisar_rq3(commits, modulos, classes)
    if classes:  # classificação parcial ou com nome errado não pode passar despercebida
        sem_classe = sorted(set(prop["componente"]) - set(classes))
        desconhecidos = sorted(set(classes) - set(prop["componente"]))
        if sem_classe or desconhecidos:
            print(f"AVISO {repo}: componentes sem classe {sem_classe}; classes de componentes inexistentes "
                  f"{desconhecidos}", file=sys.stderr)
    prop.insert(0, "repo", repo)
    amostra = amostra_inspecao(commits, repo)
    amostra.to_csv(out / f"amostra_inspecao_{repo.replace('/', '__')}.csv", index=False)

    filtrado, limite = M.filtrar_p95(commits)
    resumo = {"repo": repo, **M.resumo(commits, modulos)}
    res_s = M.resumo(filtrado, modulos)
    resumo.update({"limite_p95": limite,
                   "sens_prop_multisservico": res_s["prop_multisservico"],
                   "sens_prop_multisservico_mapeados": res_s["prop_multisservico_mapeados"],
                   "sens_parcela_multi_toca_componente": res_s["parcela_multi_toca_componente"],
                   "sens_jaccard_mediana_com": res_s["jaccard_mediana_com"],
                   "sens_jaccard_mediana_sem": res_s["jaccard_mediana_sem"]})
    resumo["spearman_n"], resumo["spearman_rho"], resumo["spearman_p"] = sp["n"], sp["rho"], sp["p"]
    resumo["spearman_so_descritivo"] = sp["so_descritivo"]
    abr = M.abrangencia_componentes(modulos)["abrangencia"]
    resumo.update({"n_componentes": len(abr),
                   "abrangencia_mediana": float(abr.median()) if len(abr) else np.nan,
                   "abrangencia_q1": float(abr.quantile(.25)) if len(abr) else np.nan,
                   "abrangencia_q3": float(abr.quantile(.75)) if len(abr) else np.nan,
                   "abrangencia_max": float(abr.max()) if len(abr) else np.nan})
    kw_out = None
    if kw is not None:
        kw_out = kw.copy()
        kw_out.insert(0, "repo", repo)
    return {"resumo": resumo, "rq2": rq2, "prop": prop, "kw": kw_out, "pares": pares}


def descobrir_sistemas(modulos_dir: Path, commits_dir: Path, nomeados: list[str]) -> list[str]:
    if nomeados:
        return nomeados
    stems = []
    for j in sorted(modulos_dir.glob("*.json")):
        if j.stem.startswith("provisorio__"):
            continue
        if (commits_dir / f"{j.stem}.csv").exists():
            stems.append(j.stem)
    return stems


def executar(modulos_dir, commits_dir, out, classes_csv, sistemas: list[str]) -> dict:
    modulos_dir, commits_dir, out = Path(modulos_dir), Path(commits_dir), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    classes_df = carregar_classes(classes_csv) if classes_csv else None
    stems = descobrir_sistemas(modulos_dir, commits_dir, sistemas)
    res = [analisar_sistema(s, modulos_dir, commits_dir, out, classes_df) for s in stems]
    if not res:
        print("Nenhum sistema com modulos + commits encontrado.", file=sys.stderr)
        return {}
    resumo = pd.DataFrame([r["resumo"] for r in res])
    rq2 = pd.concat([r["rq2"] for r in res], ignore_index=True)
    prop = pd.concat([r["prop"] for r in res], ignore_index=True)
    kws = [r["kw"] for r in res if r["kw"] is not None]
    resumo.to_csv(out / "resumo_sistemas.csv", index=False)
    rq2.to_csv(out / "rq2_mannwhitney.csv", index=False)
    prop.to_csv(out / "rq3_propagacao.csv", index=False)
    if kws:
        pd.concat(kws, ignore_index=True).to_csv(out / "rq3_kruskal.csv", index=False)

    # RQ3 agregado EXPLORATÓRIO (D-EST-6): componentes de todos os sistemas juntos. Não é independente
    # (componentes do mesmo sistema compartilham o histórico); serve para a equipe decidir se vale o relato.
    agregado_rq3(prop).to_csv(out / "rq3_agregado_exploratorio.csv", index=False)

    # Agregado (apenas descritivo): mediana/IQR/máx entre todos os componentes e medianas dos sistemas.
    abr_all = prop["abrangencia"].astype(float)
    agregado = pd.DataFrame([{
        "n_sistemas": len(resumo), "n_componentes": len(prop),
        "abrangencia_mediana": abr_all.median(), "abrangencia_q1": abr_all.quantile(.25),
        "abrangencia_q3": abr_all.quantile(.75), "abrangencia_max": abr_all.max(),
        "prop_multisservico_mediana": resumo["prop_multisservico"].median(),
        "prop_servicos_dependentes_mediana": resumo["prop_servicos_dependentes"].median(),
    }])
    agregado.to_csv(out / "agregado_descritivo.csv", index=False)

    # Tabelas .tex
    (out / "tab_rq1.tex").write_text(tabela_tex(resumo, [
        ("repo", "Sistema", "t"), ("n_servicos", "Servi\\c{c}os", "i"), ("n_componentes", "Componentes", "i"),
        ("abrangencia_mediana", "Abr. med.", "n"), ("abrangencia_q1", "Q1", "n"),
        ("abrangencia_q3", "Q3", "n"), ("abrangencia_max", "M\\'ax.", "n"),
        ("prop_servicos_dependentes", "Prop. dep.", "n")]), encoding="utf-8")
    (out / "tab_rq2_resumo.tex").write_text(tabela_tex(resumo, [
        ("repo", "Sistema", "t"), ("n_commits", "Commits", "i"),
        ("cobertura_mapeamento", "Cobertura", "n"),
        ("prop_multisservico", "Prop. multiserv.", "n"),
        ("prop_multisservico_mapeados", "Prop. multiserv. (mapeados)", "n"),
        ("parcela_multi_toca_componente", "Multi com comp.", "n"),
        ("jaccard_mediana_com", "Jaccard med. com", "n"),
        ("jaccard_mediana_sem", "Jaccard med. sem", "n"),
        ("jaccard_mediana_com_literal", "com (lit.)", "n"),
        ("jaccard_mediana_sem_literal", "sem (lit.)", "n"),
        ("n_componentes_universais", "Univ.", "i")]), encoding="utf-8")
    (out / "tab_rq2_testes.tex").write_text(tabela_tex(rq2, [
        ("repo", "Sistema", "t"), ("variante", "Variante", "t"), ("n_com", "$n_{com}$", "i"),
        ("n_sem", "$n_{sem}$", "i"), ("U", "$U$", "n"), ("p", "$p$", "p"),
        ("p_holm", "$p_{Holm}$", "p"), ("cliff_delta", "$\\delta$", "n")]), encoding="utf-8")
    (out / "tab_rq3.tex").write_text(tabela_tex(prop, [
        ("repo", "Sistema", "t"), ("componente", "Componente", "t"), ("abrangencia", "Abr.", "i"),
        ("abrangencia_direta", "Abr. dir.", "i"), ("n_commits", "Commits", "i"),
        ("taxa_propagacao", "Propaga\\c{c}\\~ao", "n")]), encoding="utf-8")
    return {"resumo": resumo, "rq2": rq2, "prop": prop}


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Métricas, testes e tabelas por sistema.")
    ap.add_argument("sistemas", nargs="*", help="stems (ex.: owner__repo); padrão: todos")
    ap.add_argument("--modulos-dir", default="data/modulos")
    ap.add_argument("--commits-dir", default="data/commits")
    ap.add_argument("--out", default="results")
    ap.add_argument("--classes", default="data/classes_componentes.csv")
    a = ap.parse_args(argv)
    r = executar(a.modulos_dir, a.commits_dir, a.out, a.classes, a.sistemas)
    if r:
        print(r["resumo"].T.to_string())
        print(r["rq2"].to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())
