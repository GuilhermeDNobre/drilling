import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mineracao import selecao as s
from mineracao.selecao import Resposta


# --- normalização -----------------------------------------------------------

@pytest.mark.parametrize("url,esperado", [
    ("https://github.com/Owner/Repo", "owner/repo"),
    ("http://github.com/Owner/Repo.git", "owner/repo"),
    ("https://www.github.com/Owner/Repo/", "owner/repo"),
    ("https://github.com/Owner/Repo.git/", "owner/repo"),
    ("github.com/Owner/Repo", "owner/repo"),
    ("git@github.com:Owner/Repo.git", "owner/repo"),
    ("https://github.com/Owner/Repo/tree/master/sub", "owner/repo"),
    ("Owner/Repo", "owner/repo"),
    ("  https://GitHub.com/Owner/Repo  ", "owner/repo"),
])
def test_normalizar_github(url, esperado):
    assert s.normalizar_url(url) == esperado


@pytest.mark.parametrize("url", [
    "https://gitlab.com/owner/repo", "https://bitbucket.org/owner/repo.git", "https://git.example.org/a/b/",
])
def test_normalizar_nao_github(url):
    assert s.normalizar_url(url) is None
    chave, gh = s.analisar_url(url)
    assert gh is False and chave.startswith(url.split("//")[1].split("/")[0])


def test_nao_github_chave_sem_git_e_minuscula():
    assert s.analisar_url("https://GitLab.com/Own/Repo.git/") == ("gitlab.com/own/repo", False)


# --- união e dedup ----------------------------------------------------------

def test_unir_origens_e_dedup():
    rahman = [{"url": "https://github.com/A/x", "commits": None}, {"url": "B/y", "commits": None}]
    aragona = [
        {"url": "https://github.com/a/X.git", "commits": 500},
        {"url": "https://github.com/c/z", "commits": 10},
        {"url": "https://gitlab.com/d/w", "commits": 7},
    ]
    r = {c["repo"]: c for c in s.unir(rahman, aragona)}
    assert set(r) == {"a/x", "b/y", "c/z", "gitlab.com/d/w"}
    assert r["a/x"]["origem"] == "ambos" and r["a/x"]["commits_woc"] == 500
    assert r["b/y"]["origem"] == "rahman"
    assert r["c/z"]["origem"] == "aragona"
    assert r["gitlab.com/d/w"]["github"] is False


def test_unir_mantem_maior_historico_na_duplicata():
    aragona = [{"url": "https://github.com/a/x", "commits": 100},
               {"url": "https://github.com/A/X.git", "commits": 900}]
    (c,) = s.unir([], aragona)
    assert c["commits_woc"] == 900 and c["origem"] == "aragona"


def test_unir_saida_ordenada():
    cs = s.unir([{"url": "z/z", "commits": None}, {"url": "a/a", "commits": None}], [])
    assert [c["repo"] for c in cs] == ["a/a", "z/z"]


# --- contagem por paginação -------------------------------------------------

def test_contar_paginacao():
    link = '<https://api.github.com/repositories/1/commits?per_page=1&sha=m&page=2>; rel="next", ' \
           '<https://api.github.com/repositories/1/commits?per_page=1&sha=m&page=295>; rel="last"'
    assert s.contar_paginacao(Resposta(200, [{}], link)) == 295
    assert s.contar_paginacao(Resposta(200, [{}], "")) == 1
    assert s.contar_paginacao(Resposta(200, [], "")) == 0
    assert s.contar_paginacao(Resposta(204, None, "")) == 0


# --- critérios com cliente falso --------------------------------------------

def _pag(n):
    return f'<https://api.github.com/x?per_page=1&page={n}>; rel="last"'


class Falso:
    """Cliente falso: dicionário caminho -> Resposta. Registra as chamadas."""

    def __init__(self, respostas):
        self.respostas, self.chamadas = respostas, []

    def get(self, caminho, params=None):
        self.chamadas.append(caminho)
        return self.respostas.get(caminho, Resposta(404, {"message": "Not Found"}))


def _repo(nome="o/r", language="Java", fork=False, branch="main", archived=False):
    return Resposta(200, {"full_name": nome, "language": language, "fork": fork,
                          "default_branch": branch, "archived": archived})


def _cenario(nome="o/r", contrib=5, commits=150, tree=("pom.xml", "src/A.java"), **kw):
    r = {
        f"/repos/{nome}": _repo(nome, **kw),
        f"/repos/{nome}/contributors": Resposta(200, [{}], _pag(contrib) if contrib > 1 else ""),
        f"/repos/{nome}/commits": Resposta(200, [{}], _pag(commits)),
        f"/repos/{nome}/languages": Resposta(200, {"Java": 10, "Shell": 90}),
        f"/repos/{nome}/git/trees/main": Resposta(200, {"tree": [{"path": p} for p in tree], "truncated": False}),
    }
    return r


CAND = {"repo": "o/r", "origem": "rahman", "github": True}


def _triar(resps, cand=CAND):
    c = Falso(resps)
    return s.triar(cand, c), c


def test_aprovado_todos_os_criterios():
    l, c = _triar(_cenario())
    assert (l["resultado"], l["motivo"]) == ("aprovado", "")
    assert l["contribuidores"] == 5 and l["commits"] == 150 and l["default_branch"] == "main"
    assert any("git/trees" in x for x in c.chamadas)


def test_i2_404():
    l, c = _triar({})
    assert l["resultado"] == "excluido" and l["motivo"] == "I2 (HTTP 404)" and l["status_http"] == 404
    assert c.chamadas == ["/repos/o/r"]


def test_nao_github_e_i2():
    l, c = _triar({}, {"repo": "gitlab.com/a/b", "origem": "aragona", "github": False})
    assert l["motivo"] == "I2 (URL nao GitHub)" and c.chamadas == []


def test_i3_vem_antes_de_i4_e_i5():
    l, _ = _triar(_cenario(contrib=2, commits=5, language="C#"))
    assert l["motivo"] == "I3 (<3 contribuidores)"


def test_i4_vem_antes_de_i5():
    l, _ = _triar(_cenario(commits=5, language="TypeScript"))
    assert l["motivo"] == "I4 (linguagem nao Java)"
    assert l["java_pct"] == 10.0


def test_i4_sem_linguagem():
    l, _ = _triar(_cenario(language=None))
    assert l["motivo"] == "I4 (linguagem nao Java)"


def test_i5_limite_99_vs_100():
    assert _triar(_cenario(commits=99))[0]["motivo"] == "I5 (<100 commits)"
    assert _triar(_cenario(commits=100))[0]["resultado"] == "aprovado"


def test_i3_limite_2_vs_3():
    assert _triar(_cenario(contrib=2))[0]["motivo"] == "I3 (<3 contribuidores)"
    assert _triar(_cenario(contrib=3))[0]["resultado"] == "aprovado"


def test_repositorio_vazio_falha_i5():
    r = _cenario()
    r["/repos/o/r/commits"] = Resposta(409, {"message": "Git Repository is empty."})
    l, _ = _triar(r)
    assert l["motivo"] == "I5 (<100 commits)" and l["commits"] == 0


def test_e1_fork_vem_antes_de_e2_e_sem_arvore():
    l, c = _triar(_cenario(fork=True, tree=("README.md",)))
    assert l["motivo"] == "E1 (fork)"
    assert not any("git/trees" in x for x in c.chamadas)


def test_e2_sem_codigo_fonte():
    l, _ = _triar(_cenario(tree=("README.md", "docs/a.md"), archived=True))
    assert l["resultado"] == "excluido" and l["motivo"] == "E2 (ramo padrao sem codigo-fonte)"
    assert l["archived"] is True


def test_arvore_so_consultada_apos_i2_i5():
    _, c = _triar(_cenario(commits=10))
    assert not any("git/trees" in x for x in c.chamadas)


def test_e2_aceita_gradle_e_java():
    assert s.tem_codigo_fonte(["a/build.gradle"]) and s.tem_codigo_fonte(["x/Y.java"])
    assert s.tem_codigo_fonte(["a/build.gradle.kts"])
    assert not s.tem_codigo_fonte(["README.md", "src/app.ts", "pomxml"])


def test_renomeado_registra_nome_atual():
    r = _cenario(nome="Novo/Nome")
    r["/repos/o/r"] = _repo("Novo/Nome")  # a API redireciona; full_name traz o nome atual
    l, _ = _triar(r)
    assert l["repo_atual"] == "novo/nome" and l["renomeado"] is True and l["resultado"] == "aprovado"


def test_e3_pos_redirecionamento_mantem_maior_historico():
    linhas = [
        {"repo": "a/old", "repo_atual": "a/new", "commits": 120, "resultado": "aprovado", "motivo": ""},
        {"repo": "a/new", "repo_atual": "a/new", "commits": 300, "resultado": "aprovado", "motivo": ""},
        {"repo": "b/x", "repo_atual": "b/x", "commits": 5, "resultado": "aprovado", "motivo": ""},
    ]
    s.aplicar_e3(linhas, [])
    assert linhas[0]["resultado"] == "excluido" and linhas[0]["motivo"].startswith("E3")
    assert linhas[1]["resultado"] == "aprovado" and linhas[2]["resultado"] == "aprovado"


def test_aplicar_criterios_ordem_completa():
    base = dict(status=200, contribuidores=5, language="Java", commits=200, fork=False, tem_fonte=True)
    assert s.aplicar_criterios(base) == ("aprovado", "")
    tudo_ruim = dict(status=200, contribuidores=1, language="Go", commits=1, fork=True, tem_fonte=False)
    ordem = []
    m = dict(tudo_ruim)
    for campo, bom in [("contribuidores", 5), ("language", "Java"), ("commits", 200), ("fork", False), ("tem_fonte", True)]:
        ordem.append(s.aplicar_criterios(m)[1].split(" ")[0])
        m[campo] = bom
    assert ordem == ["I3", "I4", "I5", "E1", "E2"]


# --- embaralhamento ---------------------------------------------------------

def test_embaralhar_deterministico_e_independe_da_ordem_de_entrada():
    repos = [f"Own{i}/Repo{i}" for i in range(30)]
    a = s.embaralhar(repos)
    b = s.embaralhar(list(reversed(repos)))
    assert a == b
    assert sorted(a) == sorted(r.lower() for r in repos)
    assert a != sorted(a)


def test_embaralhar_equivale_ao_protocolo():
    import random
    repos = ["z/a", "B/c", "a/b", "m/n"]
    esperado = sorted(r.lower() for r in repos)
    random.Random(865681335).shuffle(esperado)
    assert s.embaralhar(repos) == esperado
    assert s.SEMENTE == 865681335


def test_embaralhar_valor_fixo():
    # congela o resultado para detectar mudanças acidentais de semente/ordenação
    assert s.embaralhar(["a/a", "b/b", "c/c", "d/d", "e/e"]) == s.embaralhar(["e/e", "d/d", "c/c", "b/b", "a/a"])
    import random
    ref = ["a/a", "b/b", "c/c", "d/d", "e/e"]
    random.Random(865681335).shuffle(ref)
    assert s.embaralhar(["e/e", "a/a", "d/d", "c/c", "b/b"]) == ref
