"""Testes de analise.py: delta de Cliff, Holm, MWU, RQ2/RQ3, amostra e geração de saídas."""
import json
import math
import random
import shutil
import subprocess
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


def test_mann_whitney_valores_todos_identicos_so_descritivo():
    r = A.mann_whitney([0.0, 0.0, 0.0], [0.0, 0.0])  # SciPy devolve p = NaN: nao e "teste realizado"
    assert math.isnan(r["p"]) and r["so_descritivo"] and r["cliff_delta"] == 0


def test_mann_whitney_ignora_nan_e_sinal_do_cliff():
    # NaN fora da amostra; com > sem -> delta positivo
    r = A.mann_whitney([0.9, 0.8, float("nan")], [0.1, 0.2])
    assert (r["n_com"], r["n_sem"]) == (2, 2) and r["cliff_delta"] == 1
    # com < sem -> negativo
    assert A.mann_whitney([0.1, 0.2], [0.8, 0.9])["cliff_delta"] == -1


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
    assert s.n_commits == 11 and s.limite_p95 == pytest.approx(7.0)  # P95 sobre mapeados (D-EQ-3)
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


def _sistema_k(n_comp: int, n_commits: int = 5):
    """Sistema com serviços a..., componentes k1..k<n>: k_i tem abrangência i e é alterado em
    ``n_commits`` commits, em (i-1) deles junto do serviço 'a' (dependente) -> taxa (i-1)/n_commits."""
    serv = [chr(ord("a") + i) for i in range(n_comp)]
    mod = {"modulos": [{"nome": n, "dir": n, "tipo": "servico"} for n in serv],
           "componentes": [
               {"nome": f"k{i}", "dir": f"k{i}", "dependentes_diretos": serv[:i],
                "dependentes_total": serv[:i], "abrangencia": i, "abrangencia_direta": i}
               for i in range(1, n_comp + 1)]}
    linhas = [("a" if j < i - 1 else "", f"k{i}") for i in range(1, n_comp + 1) for j in range(n_commits)]
    df = M.preparar_commits(pd.DataFrame({
        "sha": [f"s{n}" for n in range(len(linhas))], "data": "", "autor_email": "",
        "n_arquivos": 1, "servicos": [l[0] for l in linhas], "componentes": [l[1] for l in linhas],
        "outros_modulos": ""}))
    return df, mod


def test_analisar_rq3_spearman_e_kruskal():
    df, mod = _sistema_k(6)
    classes = {"k1": "tecnico", "k2": "tecnico", "k3": "tecnico",
               "k4": "dominio", "k5": "dominio", "k6": "dominio"}
    prop, sp, kw = A.analisar_rq3(df, mod, classes)
    assert prop["taxa_propagacao"].tolist() == pytest.approx([0.0, 0.2, 0.4, 0.6, 0.8, 1.0])
    assert sp["n"] == 6 and sp["rho"] == pytest.approx(1.0) and not sp["so_descritivo"]
    assert sp["p"] < 0.05
    assert set(kw["classe"]) == {"tecnico", "dominio"} and kw["n"].tolist() == [3, 3]
    assert not kw["so_descritivo"].any() and (kw["p"] < 0.2).all()  # grupos totalmente separados


@pytest.mark.parametrize("n_comp", [3, 4])
def test_spearman_n_abaixo_de_5_so_descritivo_sem_p(n_comp):
    """Regressão asc-lab: n = 3 dava rho = -1, p = 0 (D-EST-6). Agora só rho descritivo."""
    df, mod = _sistema_k(n_comp)
    _, sp, _ = A.analisar_rq3(df, mod, None)
    assert sp["n"] == n_comp and sp["so_descritivo"] and math.isnan(sp["p"])
    assert sp["rho"] == pytest.approx(1.0)  # rho segue disponível como descritivo


def test_spearman_limiar_exato_n5_reporta_p():
    df, mod = _sistema_k(5)
    _, sp, _ = A.analisar_rq3(df, mod, None)
    assert sp["n"] == 5 and not sp["so_descritivo"] and 0 < sp["p"] < 0.05


def test_spearman_n2_sem_rho():
    df, mod = _sistema_k(2)
    _, sp, _ = A.analisar_rq3(df, mod, None)
    assert sp["so_descritivo"] and math.isnan(sp["rho"]) and math.isnan(sp["p"])


def test_spearman_ignora_componente_sem_commits_no_n():
    df, mod = _sistema_k(5)
    mod["componentes"].append({"nome": "morto", "dir": "morto", "dependentes_diretos": ["a"],
                               "dependentes_total": ["a"], "abrangencia": 1, "abrangencia_direta": 1})
    prop, sp, _ = A.analisar_rq3(df, mod, None)
    assert len(prop) == 6 and prop.set_index("componente").loc["morto", "n_commits"] == 0
    assert sp["n"] == 5  # 'morto' (taxa NaN) fora do n
    df, mod = _sistema_k(4)  # 4 + 1 sem commits: n = 4 < 5 -> descritivo
    mod["componentes"].append({"nome": "morto", "dir": "morto", "dependentes_diretos": ["a"],
                               "dependentes_total": ["a"], "abrangencia": 1, "abrangencia_direta": 1})
    _, sp, _ = A.analisar_rq3(df, mod, None)
    assert sp["n"] == 4 and sp["so_descritivo"] and math.isnan(sp["p"])


def test_spearman_taxa_constante_sem_rho():
    df, mod = _sistema_k(6)
    df["set_servicos"] = [frozenset("a")] * len(df)  # k_i sempre propaga: taxa 1 para todos
    _, sp, _ = A.analisar_rq3(df, mod, None)
    assert sp["so_descritivo"] and math.isnan(sp["rho"]) and math.isnan(sp["p"])


def test_kruskal_n_por_classe_minimo_3():
    df, mod = _sistema_k(6)
    # 3 + 3: roda; 4 + 2: classe com n = 2 -> so descritivo; 1 classe so (6): so descritivo
    ok = {f"k{i}": ("tecnico" if i <= 3 else "dominio") for i in range(1, 7)}
    assert not A.analisar_rq3(df, mod, ok)[2]["so_descritivo"].any()
    pequena = {f"k{i}": ("tecnico" if i <= 4 else "dominio") for i in range(1, 7)}
    kw = A.analisar_rq3(df, mod, pequena)[2]
    assert kw["so_descritivo"].all() and kw["p"].isna().all() and sorted(kw["n"]) == [2, 4]
    uma = {f"k{i}": "tecnico" for i in range(1, 7)}
    kw = A.analisar_rq3(df, mod, uma)[2]
    assert len(kw) == 1 and kw["so_descritivo"].all() and kw["p"].isna().all()


def test_kruskal_valores_identicos_nao_quebra():
    df, mod = _sistema_k(6)
    df["set_servicos"] = [frozenset("a")] * len(df)  # taxas todas 1
    classes = {f"k{i}": ("tecnico" if i <= 3 else "dominio") for i in range(1, 7)}
    kw = A.analisar_rq3(df, mod, classes)[2]
    assert kw["so_descritivo"].all() and kw["p"].isna().all()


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


def test_deq3_resumo_csv_e_tex_trazem_cobertura_e_prop_mapeados(tmp_path):
    md, cd = _monta(tmp_path)
    out = tmp_path / "res"
    r = A.executar(md, cd, out, tmp_path / "nao.csv", [])
    row = r["resumo"].iloc[0]
    assert row.cobertura_mapeamento == pytest.approx(11 / 12) and row.n_commits_mapeados == 11
    assert row.prop_multisservico_mapeados == pytest.approx(5 / 11)
    assert row.data_primeiro_commit_mapeado == "2020-01-01T00:00:00+00:00"
    assert row.limite_p95 == pytest.approx(7.0)           # P95 sobre mapeados
    assert row.sens_prop_multisservico_mapeados == pytest.approx(4 / 10)
    csv = pd.read_csv(out / "resumo_sistemas.csv")
    for c in ("cobertura_mapeamento", "n_commits_mapeados", "data_primeiro_commit_mapeado",
              "prop_multisservico_mapeados"):
        assert c in csv.columns
    tex = (out / "tab_rq2_resumo.tex").read_text(encoding="utf-8")
    assert "Cobertura" in tex and "Prop. multiserv. (mapeados)" in tex and "0{,}92" in tex


def test_deq3_lote_fora_de_modulos_nao_muda_o_limite_da_sensibilidade_rq2():
    """Commits fora de módulos com muitos arquivos não podem inflar o P95 (e, portanto, esconder o
    efeito do filtro nos commits mapeados)."""
    base = commits_sinteticos()
    ruido = pd.DataFrame({"sha": [f"f{i:039x}" for i in range(30)], "data": "2020-01-01T00:00:00+00:00",
                          "autor_email": "x", "n_arquivos": 500, "servicos": "", "componentes": "",
                          "outros_modulos": ""})
    c = M.preparar_commits(pd.concat([base.drop(columns=[x for x in base if x.startswith("set_")]), ruido],
                                     ignore_index=True))
    r = A.analisar_rq2(c, modulos_sinteticos()).set_index("variante")
    assert r.loc["sensibilidade_p95", "limite_p95"] == pytest.approx(7.0)
    # mesmos pares que a sensibilidade do sistema sem o ruído: o commit de 10 arquivos saiu
    ref = A.analisar_rq2(base, modulos_sinteticos()).set_index("variante")
    assert r.loc["sensibilidade_p95", "p"] == pytest.approx(ref.loc["sensibilidade_p95", "p"])


# ------------------------------------------------------------- D-EST-6 e casos de borda

def _mk(linhas):
    return M.preparar_commits(pd.DataFrame({
        "sha": [f"{i:040x}" for i in range(len(linhas))], "data": "2020-01-01T00:00:00+00:00",
        "autor_email": "x", "n_arquivos": [l[2] for l in linhas], "servicos": [l[0] for l in linhas],
        "componentes": [l[1] for l in linhas], "outros_modulos": ""},
        columns=["sha", "data", "autor_email", "n_arquivos", "servicos", "componentes", "outros_modulos"]))


def _mods(servicos, comps):
    return {"repo": "o/r",
            "modulos": [{"nome": n, "dir": n, "tipo": "servico"} for n in servicos] +
                       [{"nome": c, "dir": c, "tipo": "componente"} for c, _ in comps],
            "componentes": [{"nome": c, "dir": c, "dependentes_diretos": d, "dependentes_total": d,
                             "abrangencia": len(d), "abrangencia_direta": len(d)} for c, d in comps]}


CASOS_BORDA = {
    "sem commits": ([], _mods(["a", "b", "c"], [("k", ["a", "b"])])),
    "um servico": ([("a", "", 1), ("a", "k", 2)], _mods(["a"], [("k", ["a"])])),
    "zero servicos": ([("", "k", 1)], _mods([], [("k", [])])),
    "sem componentes": ([("a;b", "", 1), ("a", "", 2), ("b", "", 1)], _mods(["a", "b", "c"], [])),
    "todos os pares NaN": ([("", "", 1), ("", "", 2)], _mods(["a", "b", "c"], [("k", ["a", "b"])])),
    "componente sem commits": ([("a;b", "", 1), ("a", "", 2)], _mods(["a", "b", "c"], [("k", ["a", "b"])])),
    "commit so de componente": ([("", "k", 1), ("", "k", 2), ("a;b", "k", 3)],
                                 _mods(["a", "b", "c"], [("k", ["a", "b"])])),
}


@pytest.mark.parametrize("nome", list(CASOS_BORDA))
def test_casos_de_borda_nao_quebram_e_nunca_inventam_p(nome):
    linhas, mod = CASOS_BORDA[nome]
    df = _mk(linhas)
    r = A.analisar_rq2(df, mod)
    assert r["p"].isna().all() and r["so_descritivo"].all() and not r["significativo"].any()
    prop, sp, kw = A.analisar_rq3(df, mod, None)
    assert sp["so_descritivo"] and math.isnan(sp["p"]) and kw is None
    resumo = M.resumo(df, mod)
    assert resumo["n_commits"] == len(linhas)
    n_multi = sum(1 for l in linhas if l[0] and len(l[0].split(";")) >= 2)
    assert len(A.amostra_inspecao(df, "o/r")) == n_multi


def test_componente_sem_commits_tem_taxa_nan_e_fica_fora_de_spearman():
    linhas, mod = CASOS_BORDA["componente sem commits"]
    prop, sp, _ = A.analisar_rq3(_mk(linhas), mod, None)
    assert prop.iloc[0].n_commits == 0 and math.isnan(prop.iloc[0].taxa_propagacao) and sp["n"] == 0


def test_executar_com_sistemas_degenerados_gera_todas_as_saidas(tmp_path):
    md, cd = tmp_path / "m", tmp_path / "c"
    md.mkdir()
    cd.mkdir()
    for stem, (linhas, mod) in {"o__um": CASOS_BORDA["um servico"], "o__sem": CASOS_BORDA["sem componentes"]}.items():
        (md / f"{stem}.json").write_text(json.dumps(mod), encoding="utf-8")
        df = _mk(linhas)
        df.drop(columns=[c for c in df.columns if c.startswith("set_")]).to_csv(cd / f"{stem}.csv", index=False)
    r = A.executar(md, cd, tmp_path / "res", tmp_path / "nao.csv", [])
    assert len(r["resumo"]) == 2 and r["rq2"]["p"].isna().all()
    assert (tmp_path / "res" / "rq3_agregado_exploratorio.csv").exists()
    for f in ("tab_rq1.tex", "tab_rq2_resumo.tex", "tab_rq2_testes.tex", "tab_rq3.tex"):
        assert "\\bottomrule" in (tmp_path / "res" / f).read_text(encoding="utf-8")


def test_carregar_classes_normaliza_e_rejeita_rotulos_invalidos(tmp_path):
    f = tmp_path / "c.csv"
    f.write_text("repo,componente,classe\no/r,a,Técnico\no/r,b,DOMÍNIO\no/r,c, misto \n", encoding="utf-8")
    assert A.carregar_classes(f)["classe"].tolist() == ["tecnico", "dominio", "misto"]
    f.write_text("repo,componente,classe\no/r,a,tecnicco\n", encoding="utf-8")
    with pytest.raises(ValueError, match="inválidos"):
        A.carregar_classes(f)
    f.write_text("repo,componente,classe\no/r,a,\n", encoding="utf-8")  # vazio nao vira classe espuria
    with pytest.raises(ValueError):
        A.carregar_classes(f)
    f.write_text("repo,componente,classe\no/r,a,misto\no/r,a,tecnico\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicados"):
        A.carregar_classes(f)
    assert A.carregar_classes(tmp_path / "nao_existe.csv") is None


def test_classificacao_parcial_gera_aviso(tmp_path, capsys):
    md, cd = _monta(tmp_path)
    cls = tmp_path / "classes.csv"
    cls.write_text("repo,componente,classe\no/r,lib,tecnico\no/r,fantasma,misto\n", encoding="utf-8")
    A.executar(md, cd, tmp_path / "res", cls, [])
    err = capsys.readouterr().err
    assert "AVISO o/r" in err and "core" in err and "fantasma" in err


def test_agregado_rq3_exploratorio_junta_sistemas():
    classes = {f"k{i}": "tecnico" if i <= 3 else "dominio" for i in range(1, 7)}
    df1, m1 = _sistema_k(6)
    df2, m2 = _sistema_k(6)
    p1, _, _ = A.analisar_rq3(df1, m1, classes)
    p2, _, _ = A.analisar_rq3(df2, m2, classes)
    agg = A.agregado_rq3(pd.concat([p1, p2], ignore_index=True)).set_index("teste")
    sp = agg.loc["spearman_abrangencia_x_taxa"]
    assert sp["n"] == 12 and not sp["so_descritivo"]
    kw = agg.loc["kruskal_taxa_por_classe"]
    assert kw["p"] < 0.05 and not kw["so_descritivo"]
    assert agg.loc["classe_tecnico_mediana", "n"] == 6
    # sem classes: so Spearman
    sem = A.agregado_rq3(pd.concat([p1, p2]).drop(columns="classe"))
    assert sem["teste"].tolist() == ["spearman_abrangencia_x_taxa"]


def test_holm_com_um_teste_so_descritivo_nao_penaliza_o_outro():
    # familia {original, sensibilidade}: se um dos dois nao tem p, m = 1 e o outro fica inalterado
    r = A.holm([0.03, float("nan")])
    assert r[0] == pytest.approx(0.03) and math.isnan(r[1])


# ------------------------------------------------------------- LaTeX

def test_tex_escape_caracteres_especiais():
    assert A._tex_escape("a_b&c%d#e~f^g") == r"a\_b\&c\%d\#e\textasciitilde{}f\textasciicircum{}g"
    assert A._tex_escape("x\\y") == r"x\textbackslash{}y"


def test_tabela_tex_formatos_e_nan():
    df = pd.DataFrame({"t": ["a_b"], "n": [0.5], "i": [3], "p": [0.0004], "q": [float("nan")], "b": [True]})
    tex = A.tabela_tex(df, [("t", "T", "t"), ("n", "N", "n"), ("i", "I", "i"), ("p", "P", "p"),
                            ("q", "Q", "n"), ("b", "B", "b")])
    linha = [l for l in tex.splitlines() if l.startswith("a")][0]
    assert linha == r"a\_b & 0{,}50 & 3 & $<$0{,}001 & -- & sim \\"


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="pdflatex indisponivel")
def test_tabelas_tex_compilam_com_booktabs(tmp_path):
    md, cd = _monta(tmp_path)
    out = tmp_path / "res"
    A.executar(md, cd, out, tmp_path / "nao.csv", [])
    corpo = "\n".join(f"\\input{{{f.name}}}\\par" for f in sorted(out.glob("tab_*.tex")))
    (out / "t.tex").write_text(
        "\\documentclass{article}\\usepackage[utf8]{inputenc}\\usepackage[T1]{fontenc}"
        "\\usepackage{booktabs}\\begin{document}\\footnotesize\n" + corpo + "\n\\end{document}\n", encoding="utf-8")
    r = subprocess.run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "t.tex"], cwd=out,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-1500:]
