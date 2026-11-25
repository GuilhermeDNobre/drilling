"""Testes de corpus.py: resumo do funil, tabela do corpus e lista de componentes a classificar."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pandas as pd  # noqa: E402

from mineracao import corpus as C  # noqa: E402


def _triagem():
    return pd.DataFrame({
        "repo": list("abcdefg"),
        "resultado": ["excluido", "excluido", "excluido", "aprovado", "aprovado", "aprovado", "aprovado"],
        "motivo": ["I4 (linguagem nao Java)", "I4 (linguagem nao Java)", "I3 (<3 contribuidores)",
                   None, None, None, None]})


def _funil():
    return pd.DataFrame({
        "ordem": ["1", "2", "3"], "repo": ["d/d", "e/e", "f/f"],
        "resultado": ["reprovado", "reprovado", "aprovado"],
        "motivo": ["I6: menos de 3 servicos de negocio (1)", "I7: nenhum componente compartilhado", ""]})


def test_funil_resumo_conta_etapas_e_motivos():
    r = C.funil_resumo(_triagem(), _funil())
    d = {(x.etapa, x.criterio): x.n for x in r.itertuples()}
    assert d[("I1 base unificada", "candidatos")] == 7
    assert d[("Triagem I2-I5, E1-E2", "excluidos: I4 (linguagem nao Java)")] == 2
    assert d[("Triagem I2-I5, E1-E2", "aprovados (lista embaralhada)")] == 4
    assert d[("Exame I6/I7", "examinados (ordem sequencial)")] == 3
    assert d[("Exame I6/I7", "reprovados: I6: menos de 3 servicos de negocio")] == 1  # sem o "(n)" final
    assert d[("Exame I6/I7", "reprovados: I7: nenhum componente compartilhado")] == 1
    assert d[("Exame I6/I7", "aprovados (corpus)")] == 1
    assert d[("Exame I6/I7", "nao examinados (lista encerrada ao atingir o alvo)")] == 1
    tex = C.tab_funil_tex(r)
    assert "\\toprule" in tex and "$<$3 contribuidores" in tex


def test_linha_corpus_e_tabela():
    cm = pd.DataFrame({"data": ["2020-01-02T10:00:00+00:00", "2021-03-04T10:00:00-03:00"],
                       "autor_email": ["a@x", "b@x"]})
    linha = C.linha_corpus("o/r", {"build": "maven", "n_servicos": 4, "componentes": [{}, {}]}, cm)
    assert linha == {"repo": "o/r", "build": "maven", "servicos": 4, "componentes": 2,
                     "commits_sem_merge": 2, "autores": 2, "inicio": "2020-01-02", "fim": "2021-03-04"}
    tex = C.tab_corpus_tex(pd.DataFrame([linha]))
    assert "o/r" in tex and "2020-01-02 a 2021-03-04" in tex


def _fonte(base: Path, rel: str, txt: str):
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(txt, encoding="utf-8")


def test_pacotes_e_classes_ignora_testes(tmp_path):
    _fonte(tmp_path, "src/main/java/a/b/Grande.java", "package a.b;\nclass Grande { int x; int y; int z; }\n")
    _fonte(tmp_path, "src/main/java/a/b/Pequena.java", "package a.b;\nclass Pequena {}\n")
    _fonte(tmp_path, "src/main/java/a/c/Outra.java", "package a.c;\nclass Outra {}\n")
    _fonte(tmp_path, "src/main/kotlin/K.kt", "package a.k\nclass K\n")
    _fonte(tmp_path, "src/test/java/a/b/T.java", "package a.test;\nclass T {}\n")
    _fonte(tmp_path, "README.md", "x")
    r = C.pacotes_e_classes(tmp_path)
    assert r["n_arquivos_fonte"] == 4
    assert r["pacotes_principais"].startswith("a.b (2)")
    assert "a.test" not in r["pacotes_principais"]
    assert r["classes_principais"].split("; ")[0] == "Grande"


def test_componentes_para_classificar(tmp_path):
    modulos, repos = tmp_path / "modulos", tmp_path / "repos"
    modulos.mkdir()
    (modulos / "o__r.json").write_text(json.dumps({"componentes": [
        {"nome": "lib", "dir": "libs/lib", "abrangencia": 3, "abrangencia_direta": 2,
         "dependentes_diretos": ["a", "b"], "dependentes_total": ["a", "b", "c"]},
        {"nome": "sumiu", "dir": "nao/existe", "abrangencia": 2, "abrangencia_direta": 2,
         "dependentes_diretos": ["a", "b"], "dependentes_total": ["a", "b"]}]}), encoding="utf-8")
    _fonte(repos / "o__r", "libs/lib/src/main/java/p/Util.java", "package p;\nclass Util {}\n")
    funil = pd.DataFrame({"repo": ["o/r", "x/y"], "resultado": ["aprovado", "reprovado"]})
    df = C.componentes_para_classificar(funil, modulos, repos)
    assert list(df["componente"]) == ["lib", "sumiu"] and set(df["repo"]) == {"o/r"}
    lib = df.iloc[0]
    assert lib["abrangencia"] == 3 and lib["dependentes_diretos"] == "a;b"
    assert lib["pacotes_principais"] == "p (1)" and lib["classes_principais"] == "Util" and lib["classe"] == ""


def test_proporcao_compartilhamento_duas_leituras_do_denominador():
    f = pd.DataFrame({"i6": ["True", "True", "False", "False", "True"],
                      "i7": ["True", "False", "True", "False", "True"]})
    r = C.proporcao_compartilhamento(f).set_index("denominador")
    todos, so_i6 = r.loc["examinados (I6 e I7 avaliados)"], r.loc["examinados que atendem I6"]
    assert (todos.n_denominador, todos.n_i7, todos.proporcao) == (5, 3, 3 / 5)
    assert (so_i6.n_denominador, so_i6.n_i7, so_i6.proporcao) == (3, 2, 2 / 3)
    vazio = C.proporcao_compartilhamento(pd.DataFrame({"i6": [], "i7": []}))
    assert vazio["proporcao"].isna().all()
