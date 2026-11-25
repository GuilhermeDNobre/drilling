"""Análise exploratória post hoc da RQ3 (não prevista no protocolo).

Relaciona a taxa de propagação ao tamanho/atividade do componente e compara
contratos de API com os demais componentes. Componentes de um mesmo sistema não
são independentes: os p-valores são apenas indicativos.
Uso: .venv/Scripts/python scripts/rq3_posthoc.py
"""
import pandas as pd
from scipy.stats import spearmanr, mannwhitneyu

p = pd.read_csv("results/rq3_propagacao.csv").drop(columns=["classe"], errors="ignore")
c = pd.read_csv("data/classes_componentes.csv")
k = pd.read_csv("results/componentes_para_classificar.csv")[["repo", "componente", "n_arquivos_fonte"]]
m = p.merge(c, on=["repo", "componente"]).merge(k, on=["repo", "componente"])
m = m.dropna(subset=["taxa_propagacao"])
m["contrato_api"] = m.componente.str.contains(r"api|contracts|feign", regex=True)

linhas = []
for var in ["n_commits", "n_arquivos_fonte"]:
    r = spearmanr(m[var], m.taxa_propagacao)
    linhas.append({"teste": f"spearman_{var}_x_taxa", "n": len(m), "estatistica": r.statistic, "p": r.pvalue})
a, b = m[m.contrato_api].taxa_propagacao, m[~m.contrato_api].taxa_propagacao
u = mannwhitneyu(a, b, alternative="two-sided")
linhas.append({"teste": "mwu_contrato_vs_demais", "n": f"{len(a)}/{len(b)}", "estatistica": u.statistic, "p": u.pvalue,
               "mediana_contrato": a.median(), "mediana_demais": b.median()})
pd.DataFrame(linhas).to_csv("results/rq3_posthoc.csv", index=False)
m.to_csv("results/rq3_componentes_completo.csv", index=False)
print(pd.DataFrame(linhas).to_string())
