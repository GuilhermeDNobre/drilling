"""Testes de metricas.py com valores calculados à mão (12 commits, 5 serviços)."""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pandas as pd
import pytest

from mineracao import metricas as M

# nome -> (servicos, componentes, n_arquivos)
_LINHAS = [
    ("a;b", "lib", 3),
    ("a", "", 1),
    ("a;b;c", "core;lib", 10),
    ("b", "core", 2),
    ("c", "", 1),
    ("", "", 1),
    ("b;c", "", 4),
    ("a", "lib", 2),
    ("a;b", "", 2),
    ("a", "core", 1),
    ("a;c", "lib", 2),
    ("", "lib", 1),
]


def commits_sinteticos() -> pd.DataFrame:
    df = pd.DataFrame({
        "sha": [f"{i:040x}" for i in range(1, len(_LINHAS) + 1)],
        "data": "2020-01-01T00:00:00+00:00", "autor_email": "x@y.z",
        "n_arquivos": [l[2] for l in _LINHAS],
        "servicos": [l[0] for l in _LINHAS], "componentes": [l[1] for l in _LINHAS],
        "outros_modulos": "",
    })
    return M.preparar_commits(df)


def modulos_sinteticos() -> dict:
    mods = [{"nome": n, "dir": n, "tipo": "servico"} for n in "abcde"]
    mods += [{"nome": "gw", "dir": "gw", "tipo": "infra"},
             {"nome": "lib", "dir": "lib", "tipo": "componente"},
             {"nome": "core", "dir": "core", "tipo": "componente"}]
    return {"repo": "o/r", "modulos": mods, "componentes": [
        {"nome": "lib", "dir": "lib", "dependentes_diretos": ["a", "b"], "dependentes_total": ["a", "b"],
         "abrangencia": 2, "abrangencia_direta": 2},
        {"nome": "core", "dir": "core", "dependentes_diretos": ["b"], "dependentes_total": ["b", "c"],
         "abrangencia": 2, "abrangencia_direta": 1},
    ]}


def _par(df, a, b):
    return df[(df.a == a) & (df.b == b)].iloc[0]


def test_preparar_e_ler_commits(tmp_path):
    c = commits_sinteticos()
    assert c.loc[2, "set_servicos"] == frozenset("abc")
    assert c.loc[5, "set_servicos"] == frozenset()
    p = tmp_path / "c.csv"
    c.drop(columns=[x for x in c.columns if x.startswith("set_")]).to_csv(p, index=False)
    assert M.ler_commits(p).loc[2, "set_componentes"] == frozenset({"core", "lib"})


def test_jaccard_todos_os_pares_e_nan():
    pares = M.jaccard_pares(commits_sinteticos(), modulos_sinteticos())
    assert len(pares) == 10  # C(5,2); 'gw' (infra) fora
    assert _par(pares, "a", "b").jaccard == pytest.approx(3 / 9)
    assert _par(pares, "a", "c").jaccard == pytest.approx(2 / 9)
    assert _par(pares, "b", "c").jaccard == pytest.approx(2 / 7)
    assert _par(pares, "a", "d").jaccard == 0  # par com 0 commits em comum permanece
    assert _par(pares, "a", "d").n_uniao == 7
    assert math.isnan(_par(pares, "d", "e").jaccard)
    validos, n_excl = M.pares_validos(pares)
    assert n_excl == 1 and len(validos) == 9


def test_flag_compartilha_componente():
    pares = M.jaccard_pares(commits_sinteticos(), modulos_sinteticos())
    comp = {(r.a, r.b) for r in pares.itertuples() if r.compartilha_componente}
    assert comp == {("a", "b"), ("b", "c")}  # lib: {a,b}; core: {b,c} (transitivo)


def test_proporcao_multisservico():
    assert M.proporcao_multisservico(commits_sinteticos()) == pytest.approx(5 / 12)


def test_parcela_multisservico_toca_componente():
    r = M.parcela_multisservico_toca_componente(commits_sinteticos(), modulos_sinteticos())
    # multis: 1 (lib: a,b dependem -> sim), 3 (sim), 7 (sem comp), 9 (sem comp),
    # 11 (lib toca, mas só 'a' dos serviços alterados depende -> não)
    assert (r["n_multi"], r["n_toca"]) == (5, 2)
    assert r["parcela"] == pytest.approx(2 / 5)


def test_parcela_sem_multisservico_e_nan():
    c = commits_sinteticos().iloc[[1]]
    assert math.isnan(M.parcela_multisservico_toca_componente(c, modulos_sinteticos())["parcela"])


def test_taxa_propagacao():
    t = M.taxa_propagacao(commits_sinteticos(), modulos_sinteticos()).set_index("componente")
    assert (t.loc["lib", "n_commits"], t.loc["lib", "n_propagou"]) == (5, 4)
    assert t.loc["lib", "taxa_propagacao"] == pytest.approx(0.8)
    assert (t.loc["core", "n_commits"], t.loc["core", "n_propagou"]) == (3, 2)
    assert t.loc["core", "taxa_propagacao"] == pytest.approx(2 / 3)
    assert t.loc["core", "abrangencia_direta"] == 1 and t.loc["core", "abrangencia"] == 2


def test_taxa_propagacao_componente_nunca_alterado_e_nan():
    t = M.taxa_propagacao(commits_sinteticos().iloc[[1, 4]], modulos_sinteticos())
    assert t["taxa_propagacao"].isna().all()


def test_abrangencia_e_proporcao_dependentes():
    m = modulos_sinteticos()
    assert M.abrangencia_componentes(m)["abrangencia"].tolist() == [2, 2]
    assert M.proporcao_servicos_dependentes(m) == pytest.approx(3 / 5)  # a,b,c de 5 serviços


def test_p95_e_filtro():
    c = commits_sinteticos()
    assert M.p95_arquivos(c) == pytest.approx(6.7)  # sobre todas as linhas: entre 4 e 10
    f, lim = M.filtrar_p95(c)
    # D-EQ-3: P95 só sobre os 11 commits mapeados (1,1,1,1,2,2,2,2,3,4,10): interpolação 4 -> 10
    assert lim == pytest.approx(7.0) and len(f) == 11 and (f.n_arquivos <= lim).all()
    assert "a;b;c" not in set(f.servicos)  # commit de 10 arquivos removido


def test_metricas_na_sensibilidade():
    f, _ = M.filtrar_p95(commits_sinteticos())
    pares = M.jaccard_pares(f, modulos_sinteticos())
    assert _par(pares, "a", "b").jaccard == pytest.approx(1 / 4)
    assert _par(pares, "a", "c").jaccard == pytest.approx(1 / 8)
    assert _par(pares, "b", "c").jaccard == pytest.approx(1 / 6)
    assert M.proporcao_multisservico(f) == pytest.approx(4 / 11)


def test_resumo():
    r = M.resumo(commits_sinteticos(), modulos_sinteticos())
    assert r["n_commits"] == 12 and r["n_pares_excluidos_nan"] == 1
    assert r["n_pares_com"] == 2 and r["n_pares_sem"] == 7
    assert r["jaccard_mediana_com"] == pytest.approx((1 / 3 + 2 / 7) / 2)
    assert r["jaccard_mediana_sem"] == 0


# ---------------------------------------------------------------- D-EQ-2 (componentes universais)

def modulos_com_universal() -> dict:
    """Como `modulos_sinteticos`, mais 'util' que abrange os 5 serviços (universal)."""
    m = modulos_sinteticos()
    m["componentes"] = m["componentes"] + [
        {"nome": "util", "dir": "util", "dependentes_diretos": list("abcde"),
         "dependentes_total": list("abcde"), "abrangencia": 5, "abrangencia_direta": 5}]
    m["modulos"] = m["modulos"] + [{"nome": "util", "dir": "util", "tipo": "componente"}]
    return m


def test_deq2_componentes_universais():
    assert M.componentes_universais(modulos_sinteticos()) == []
    assert M.componentes_universais(modulos_com_universal()) == ["util"]
    m = modulos_com_universal()
    m["componentes"][2]["dependentes_total"] = list("abcd")  # 'e' fora: deixa de ser universal
    assert M.componentes_universais(m) == []
    assert M.componentes_universais({"modulos": [], "componentes": []}) == []


def test_deq2_flag_ignora_universais_e_literal_considera_todos():
    pares = M.jaccard_pares(commits_sinteticos(), modulos_com_universal())
    nova = {(r.a, r.b) for r in pares.itertuples() if r.compartilha_componente}
    literal = {(r.a, r.b) for r in pares.itertuples() if r.compartilha_componente_literal}
    assert nova == {("a", "b"), ("b", "c")}     # igual ao caso sem 'util'
    assert len(literal) == 10                   # util cobre todos os pares
    assert nova < literal


def test_deq2_resumo_conta_universais_e_reporta_as_duas_regras():
    r = M.resumo(commits_sinteticos(), modulos_com_universal())
    assert r["n_componentes_universais"] == 1 and r["componentes_universais"] == "util"
    assert (r["n_pares_com"], r["n_pares_sem"]) == (2, 7)
    assert (r["n_pares_com_literal"], r["n_pares_sem_literal"]) == (9, 0)
    assert r["jaccard_mediana_com"] == pytest.approx((1 / 3 + 2 / 7) / 2)
    assert math.isnan(r["jaccard_mediana_sem_literal"])
    # sem universais, as duas regras coincidem
    r0 = M.resumo(commits_sinteticos(), modulos_sinteticos())
    assert r0["n_componentes_universais"] == 0 and r0["n_pares_com"] == r0["n_pares_com_literal"]


def test_preparar_commits_sem_colunas_obrigatorias_falha():
    """Coluna ausente não pode virar 'nenhum serviço' em silêncio."""
    with pytest.raises(ValueError, match="servicos"):
        M.preparar_commits(pd.DataFrame({"sha": ["a"], "componentes": [""], "n_arquivos": [1]}))
    with pytest.raises(ValueError, match="componentes"):
        M.preparar_commits(pd.DataFrame({"sha": ["a"], "servicos": [""], "n_arquivos": [1]}))


def test_p95_com_n_arquivos_vazio_falha_em_vez_de_descartar_tudo():
    df = commits_sinteticos()
    df.loc[3, "n_arquivos"] = float("nan")
    with pytest.raises(ValueError, match="n_arquivos"):
        M.filtrar_p95(df)


def test_commit_so_de_componente_conta_no_denominador_e_na_propagacao_sem_propagar():
    df = M.preparar_commits(pd.DataFrame({
        "sha": ["1", "2", "3"], "n_arquivos": [1, 1, 2], "servicos": ["", "", "a;b"],
        "componentes": ["k", "k", "k"], "outros_modulos": ""}))
    mod = {"modulos": [{"nome": n, "dir": n, "tipo": "servico"} for n in "abc"] +
                      [{"nome": "k", "dir": "k", "tipo": "componente"}],
           "componentes": [{"nome": "k", "dir": "k", "dependentes_diretos": ["a", "b"],
                            "dependentes_total": ["a", "b"], "abrangencia": 2, "abrangencia_direta": 2}]}
    assert M.proporcao_multisservico(df) == pytest.approx(1 / 3)
    t = M.taxa_propagacao(df, mod).iloc[0]
    assert (t.n_commits, t.n_propagou) == (3, 1) and t.taxa_propagacao == pytest.approx(1 / 3)
    tp = M.parcela_multisservico_toca_componente(df, mod)
    assert (tp["n_multi"], tp["n_toca"]) == (1, 1)


def test_sistema_sem_pares_validos_um_servico_e_sem_servico():
    df = M.preparar_commits(pd.DataFrame({
        "sha": ["1", "2"], "n_arquivos": [1, 2], "servicos": ["a", ""], "componentes": ["", ""],
        "outros_modulos": ""}))
    um = {"modulos": [{"nome": "a", "dir": "a", "tipo": "servico"}], "componentes": []}
    assert len(M.jaccard_pares(df, um)) == 0
    r = M.resumo(df, um)
    assert r["n_pares"] == 0 and r["n_servicos"] == 1 and math.isnan(r["jaccard_mediana_com"])
    zero = {"modulos": [], "componentes": []}
    assert math.isnan(M.proporcao_servicos_dependentes(zero)) and M.componentes_universais(zero) == []


def test_todos_os_pares_nan_sao_excluidos_e_contados():
    df = M.preparar_commits(pd.DataFrame({
        "sha": ["1"], "n_arquivos": [1], "servicos": [""], "componentes": ["k"], "outros_modulos": ""}))
    mod = {"modulos": [{"nome": n, "dir": n, "tipo": "servico"} for n in "abc"], "componentes": []}
    pares = M.jaccard_pares(df, mod)
    validos, n_excl = M.pares_validos(pares)
    assert len(pares) == 3 and len(validos) == 0 and n_excl == 3
    r = M.resumo(df, mod)
    assert r["n_pares_excluidos_nan"] == 3 and r["n_pares_com"] == r["n_pares_sem"] == 0


# ------------------------------------------------- D-EQ-3 (cobertura do mapeamento, P95 sobre mapeados)

def test_deq3_cobertura_e_mapeados_com_commit_sem_modulo():
    c = commits_sinteticos()  # 12 commits; só o 6o ("", "", "") não toca nenhum módulo
    assert M.mascara_mapeados(c).tolist() == [i != 5 for i in range(12)]
    assert M.cobertura_mapeamento(c) == pytest.approx(11 / 12)
    assert len(M.commits_mapeados(c)) == 11


def test_deq3_commit_so_de_outros_modulos_conta_como_mapeado():
    c = commits_sinteticos()
    c.loc[5, "set_outros_modulos"] = frozenset({"gw"})  # infra/outro também é módulo de build
    assert M.cobertura_mapeamento(c) == 1.0


def test_deq3_prop_multisservico_mapeados_vs_original():
    c = commits_sinteticos()
    assert M.proporcao_multisservico(c) == pytest.approx(5 / 12)       # original: sobre o total
    assert M.proporcao_multisservico_mapeados(c) == pytest.approx(5 / 11)


def test_deq3_data_primeiro_commit_mapeado_ignora_nao_mapeados_e_compara_instantes():
    c = commits_sinteticos()
    c["data"] = ["2021-01-01T00:00:00+00:00"] * 12
    c.loc[5, "data"] = "2015-01-01T00:00:00+00:00"      # commit antigo sem módulo: ignorado
    c.loc[3, "data"] = "2019-06-01T01:00:00+02:00"      # = 2019-05-31T23:00Z, o mais antigo mapeado
    c.loc[4, "data"] = "2019-06-01T00:30:00+00:00"
    assert M.data_primeiro_commit_mapeado(c) == "2019-05-31T23:00:00+00:00"
    assert M.data_primeiro_commit_mapeado(c.iloc[[5]]) == ""


def test_deq3_p95_sobre_mapeados_ignora_lote_fora_de_modulos():
    """Vários commits grandes fora de módulos não podem inflar o limite P95 da sensibilidade."""
    base = commits_sinteticos()
    ruido = pd.DataFrame({"sha": [f"f{i:039x}" for i in range(30)], "data": "2020-01-01T00:00:00+00:00",
                          "autor_email": "x@y.z", "n_arquivos": 500, "servicos": "", "componentes": "",
                          "outros_modulos": ""})
    c = M.preparar_commits(pd.concat([base.drop(columns=[x for x in base if x.startswith("set_")]), ruido],
                                     ignore_index=True))
    assert M.p95_arquivos(c) == 500                     # P95 sobre tudo (regra antiga) seria 500
    f, lim = M.filtrar_p95(c)
    assert lim == pytest.approx(7.0)                    # sobre os 11 mapeados
    assert len(f) == 11                                 # o commit de 10 arquivos e os 30 de 500 saem
    assert M.cobertura_mapeamento(c) == pytest.approx(11 / 42)


def test_deq3_sem_commit_mapeado_nada_e_removido_e_metricas_sao_nan():
    c = commits_sinteticos().iloc[[5]].reset_index(drop=True)
    f, lim = M.filtrar_p95(c)
    assert math.isnan(lim) and len(f) == 1
    assert M.cobertura_mapeamento(c) == 0.0
    assert math.isnan(M.proporcao_multisservico_mapeados(c))
    assert math.isnan(M.cobertura_mapeamento(c.iloc[0:0]))


def test_deq3_resumo_traz_novas_metricas():
    r = M.resumo(commits_sinteticos(), modulos_sinteticos())
    assert r["cobertura_mapeamento"] == pytest.approx(11 / 12) and r["n_commits_mapeados"] == 11
    assert r["prop_multisservico_mapeados"] == pytest.approx(5 / 11)
    assert r["prop_multisservico"] == pytest.approx(5 / 12)
    assert r["data_primeiro_commit_mapeado"] == "2020-01-01T00:00:00+00:00"
