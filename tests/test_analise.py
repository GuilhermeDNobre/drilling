"""Testes de analise.py: delta de Cliff, Holm, MWU, RQ2/RQ3, amostra e geração de saídas."""
import json
import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd
import pytest

from mineracao import analise as A
from mineracao import metricas as M
from test_metricas import commits_sinteticos, modulos_sinteticos


# ------------------------------------------------------------- Cliff / Holm / MWU

def test_cliff_grupos_identicos_zero():
    assert A.cliffs_delta([1, 2, 3], [1, 2, 3]) == 0
    assert A.cliffs_delta([5, 5], [5, 5, 5]) == 0


def test_cliff_totalmente_separados():
    assert A.cliffs_delta([4, 5, 6], [1, 2, 3]) == 1
    assert A.cliffs_delta([1, 2, 3], [4, 5, 6]) == -1


def test_cliff_casos_a_mao():
    # x=[1,3], y=[2]: (1,2) menor, (3,2) maior -> 0
    assert A.cliffs_delta([1, 3], [2]) == 0
    # x=[4,4], y=[1,3,5]: maiores (4>1,4>3)x2 = 4; menores (4<5)x2 = 2 -> (4-2)/6
    assert A.cliffs_delta([4, 4], [1, 3, 5]) == pytest.approx(2 / 6)
    # empates não contam: x=[3], y=[3,3,1] -> maior 1, menor 0 -> 1/3
    assert A.cliffs_delta([3], [3, 3, 1]) == pytest.approx(1 / 3)
    assert math.isnan(A.cliffs_delta([], [1]))


def test_cliff_bate_com_forca_bruta():
    rng = random.Random(1)
    x = [rng.randint(0, 5) for _ in range(30)]
    y = [rng.randint(0, 5) for _ in range(25)]
    bruto = sum((a > b) - (a < b) for a in x for b in y) / (len(x) * len(y))
    assert A.cliffs_delta(x, y) == pytest.approx(bruto)


def test_holm():
    assert A.holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert A.holm([0.5]) == [0.5]
    assert A.holm([0.3, 0.4]) == pytest.approx([0.6, 0.6])  # monotonia
    assert A.holm([0.9, 0.8]) == [1.0, 1.0]  # limitado a 1
    r = A.holm([0.01, float("nan"), 0.02])  # NaN preservado e fora de m
    assert r[0] == pytest.approx(0.02) and math.isnan(r[1]) and r[2] == pytest.approx(0.02)
    assert A.holm([0.4, 0.6, 0.9, 1.0])[-1] == 1.0


def test_mann_whitney_amostra_pequena_so_descritivo():
    r = A.mann_whitney([0.5], [0.1, 0.2, 0.3])
    assert r["so_descritivo"] and math.isnan(r["p"]) and r["cliff_delta"] == 1
    r = A.mann_whitney([], [0.1, 0.2])
    assert math.isnan(r["p"]) and math.isnan(r["cliff_delta"])


def test_mann_whitney_igual_ao_scipy():
    from scipy import stats
    com, sem = [0.9, 0.8, 0.7, 0.85], [0.1, 0.2, 0.15, 0.3, 0.05]
    r = A.mann_whitney(com, sem)
    ref = stats.mannwhitneyu(com, sem, alternative="two-sided")
    assert r["U"] == ref.statistic and r["p"] == pytest.approx(ref.pvalue) and not r["so_descritivo"]
    assert r["cliff_delta"] == 1


# ------------------------------------------------------------- RQ2 / RQ3

def test_analisar_rq2_sintetico():
    r = A.analisar_rq2(commits_sinteticos(), modulos_sinteticos()).set_index("variante")
    o, s = r.loc["original"], r.loc["sensibilidade_p95"]
    assert (o.n_com, o.n_sem) == (2, 7) and o.n_pares_excluidos_nan == 1
    assert o.cliff_delta == 1  # todo par com componente > todo par sem
    assert 0 < o.p < 1 and o.p_holm >= o.p
    assert s.n_commits == 11 and s.limite_p95 == pytest.approx(6.7)
    # família de Holm = {original, sensibilidade}, m = 2
    menor, maior = sorted([o.p, s.p])
    esperado = sorted([min(1.0, 2 * menor), min(1.0, max(2 * menor, maior))])
    assert sorted([o.p_holm, s.p_holm]) == pytest.approx(esperado)


def test_analisar_rq2_sem_grupo_comparavel():
    mod = modulos_sinteticos()
    mod["componentes"] = []  # nenhum par compartilha -> grupo "com" vazio
    r = A.analisar_rq2(commits_sinteticos(), mod)
    assert r["p"].isna().all() and r["so_descritivo"].all() and not r["significativo"].any()
    assert r["n_com"].tolist() == [0, 0]


def test_analisar_rq3_poucos_componentes_so_descritivo():
    prop, sp, kw = A.analisar_rq3(commits_sinteticos(), modulos_sinteticos(), None)
    assert len(prop) == 2 and sp["so_descritivo"] and math.isnan(sp["p"]) and kw is None


def test_analisar_rq3_spearman_e_kruskal():
    serv = list("abcd")
    mod = {"modulos": [{"nome": n, "dir": n, "tipo": "servico"} for n in serv],
           "componentes": [
               {"nome": f"k{i}", "dir": f"k{i}", "dependentes_diretos": serv[:i],
                "dependentes_total": serv[:i], "abrangencia": i, "abrangencia_direta": i}
               for i in range(1, 5)]}
    # k_i é alterado em 4 commits; em (i-1) deles junto do serviço 'a' (dependente) -> taxa (i-1)/4
    linhas = [("a" if j < i - 1 else "", f"k{i}") for i in range(1, 5) for j in range(4)]
    df = M.preparar_commits(pd.DataFrame({
        "sha": [f"s{n}" for n in range(len(linhas))], "data": "", "autor_email": "",
        "n_arquivos": 1, "servicos": [l[0] for l in linhas], "componentes": [l[1] for l in linhas],
        "outros_modulos": ""}))
    classes = {"k1": "tecnico", "k2": "tecnico", "k3": "dominio", "k4": "dominio"}
    prop, sp, kw = A.analisar_rq3(df, mod, classes)
    assert prop["taxa_propagacao"].tolist() == [0.0, 0.25, 0.5, 0.75]
    assert sp["rho"] == pytest.approx(1.0) and not sp["so_descritivo"]
    assert set(kw["classe"]) == {"tecnico", "dominio"} and kw["n"].tolist() == [2, 2]
    assert not kw["so_descritivo"].any() and (kw["p"] < 0.2).all()  # grupos totalmente separados


def test_kruskal_classe_com_n1_so_descritivo():
    prop, sp, kw = A.analisar_rq3(commits_sinteticos(), modulos_sinteticos(),
                                  {"lib": "tecnico", "core": "dominio"})
    assert kw["so_descritivo"].all() and kw["p"].isna().all()
    assert sorted(kw["n"]) == [1, 1]


# ------------------------------------------------------------- amostra

def test_amostra_deterministica_e_so_multisservico():
    c = commits_sinteticos()
    am = A.amostra_inspecao(c, "o/r")
    multi = sorted(c[c.set_servicos.map(len) >= 2].sha)
    assert len(am) == 5  # menos de 20 multisserviço: todos
    assert am.sha.tolist() == random.Random(865681335).sample(multi, 5)
    assert am.url.iloc[0] == f"https://github.com/o/r/commit/{am.sha.iloc[0]}"


def test_amostra_limite_20():
    grande = M.preparar_commits(pd.DataFrame({
        "sha": [f"{i:040x}" for i in range(50)], "n_arquivos": 1, "data": "", "autor_email": "",
        "servicos": "a;b", "componentes": "", "outros_modulos": ""}))
    a1, a2 = A.amostra_inspecao(grande, "o/r"), A.amostra_inspecao(grande, "o/r")
    assert len(a1) == 20 and a1.sha.tolist() == a2.sha.tolist()
    assert a1.sha.tolist() == random.Random(865681335).sample(sorted(grande.sha), 20)


# ------------------------------------------------------------- orquestração

def _monta(tmp_path):
    md, cd = tmp_path / "modulos", tmp_path / "commits"
    md.mkdir()
    cd.mkdir()
    (md / "o__r.json").write_text(json.dumps(modulos_sinteticos()), encoding="utf-8")
    c = commits_sinteticos()
    c = c.drop(columns=[x for x in c.columns if x.startswith("set_")])
    c.to_csv(cd / "o__r.csv", index=False)
    return md, cd


def test_executar_gera_saidas(tmp_path):
    md, cd = _monta(tmp_path)
    out = tmp_path / "results"
    r = A.executar(md, cd, out, tmp_path / "nao_existe.csv", [])  # sem classes: Kruskal pulado
    for f in ["resumo_sistemas.csv", "rq2_mannwhitney.csv", "rq3_propagacao.csv", "pares_o__r.csv",
              "amostra_inspecao_o__r.csv", "agregado_descritivo.csv", "tab_rq1.tex",
              "tab_rq2_resumo.tex", "tab_rq2_testes.tex", "tab_rq3.tex"]:
        assert (out / f).exists(), f
    assert not (out / "rq3_kruskal.csv").exists()
    tex = (out / "tab_rq2_testes.tex").read_text(encoding="utf-8")
    assert "\\toprule" in tex and "\\bottomrule" in tex and "o/r" in tex
    res = r["resumo"].iloc[0]
    assert res.prop_multisservico == pytest.approx(5 / 12) and res.n_commits == 12


def test_executar_com_classes_e_provisorio_ignorado(tmp_path):
    md, cd = _monta(tmp_path)
    (md / "provisorio__x.json").write_text(json.dumps(modulos_sinteticos()), encoding="utf-8")
    (cd / "provisorio__x.csv").write_text((cd / "o__r.csv").read_text())
    cls = tmp_path / "classes.csv"
    cls.write_text("repo,componente,classe\no/r,lib,tecnico\no/r,core,dominio\n")
    out = tmp_path / "res"
    r = A.executar(md, cd, out, cls, [])
    assert len(r["resumo"]) == 1  # provisório fora, a menos que nomeado
    assert (out / "rq3_kruskal.csv").exists()
    r2 = A.executar(md, cd, tmp_path / "res2", cls, ["provisorio__x"])
    assert len(r2["resumo"]) == 1


# ------------------------------------------------------------- D-EQ-2

def test_deq2_mwu_usa_flag_nova_e_literal_fica_descritiva():
    from test_metricas import modulos_com_universal
    r = A.analisar_rq2(commits_sinteticos(), modulos_com_universal()).set_index("variante")
    o = r.loc["original"]
    # igual ao caso sem componente universal: a flag nova nao muda o teste
    base = A.analisar_rq2(commits_sinteticos(), modulos_sinteticos()).set_index("variante").loc["original"]
    assert (o.n_com, o.n_sem) == (2, 7) and o.p == pytest.approx(base.p)
    # regra literal: todos os pares compartilham -> grupo 'sem' vazio, so descritivo (sem p-valor)
    assert (o.n_com_literal, o.n_sem_literal) == (9, 0)
    assert math.isnan(o.cliff_delta_literal) and math.isnan(o.mediana_sem_literal)
    assert o.n_componentes_universais == 1


def test_deq2_universal_deixa_grupo_com_n_menor_que_2_descritivo():
    from test_metricas import modulos_com_universal
    m = modulos_com_universal()
    m["componentes"] = [c for c in m["componentes"] if c["nome"] == "util"]  # so o universal
    r = A.analisar_rq2(commits_sinteticos(), m)
    assert (r["n_com"] == 0).all() and r["p"].isna().all() and r["so_descritivo"].all()


def test_deq2_resumo_sistemas_traz_contagem_de_universais(tmp_path):
    from test_metricas import modulos_com_universal
    md, cd = _monta(tmp_path)
    (md / "o__r.json").write_text(json.dumps(modulos_com_universal()), encoding="utf-8")
    r = A.executar(md, cd, tmp_path / "res", tmp_path / "nao.csv", [])
    row = r["resumo"].iloc[0]
    assert row.n_componentes_universais == 1 and row.n_pares_com_literal == 9
