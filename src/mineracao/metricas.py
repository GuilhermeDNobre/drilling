"""Métricas de co-mudança (Tabela tab:metricas). Funções puras sobre DataFrame de
commits (formato de ``data/commits/*.csv``) e o dict lido de ``data/modulos/*.json``.

Convenções:
- "Serviço" = módulo com ``tipo == "servico"`` em ``modulos["modulos"]`` (infra fica de fora).
- "Total de commits" = todas as linhas do CSV (inclusive as que não tocam nenhum módulo).
- "Commit mapeado" (D-EQ-3) = toca ao menos um módulo de build (serviço, componente ou outro).
- ``dependentes_total`` (direta + transitiva) é usado para decidir se um serviço depende de um
  componente (na flag ``compartilha_componente`` só para componentes NÃO universais, D-EQ-2; a
  regra literal fica em ``compartilha_componente_literal``), e também na propagação e na parcela
  multisserviço que toca componente (a abrangência, RQ1/RQ3, também é direta + transitiva).
"""
from __future__ import annotations

import itertools

import numpy as np
import pandas as pd

COLS_LISTA = ("servicos", "componentes", "outros_modulos")


def _para_conjunto(v) -> frozenset:
    if isinstance(v, (set, frozenset, list, tuple)):
        return frozenset(v)
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return frozenset()
    return frozenset(s for s in str(v).split(";") if s)


def preparar_commits(df: pd.DataFrame) -> pd.DataFrame:
    """Converte colunas ';'-separadas em frozensets (``set_servicos`` etc.). Não altera ``df``."""
    ausentes = [c for c in ("servicos", "componentes") if c not in df]
    if ausentes:  # coluna ausente não pode virar "nenhum serviço/componente" em silêncio
        raise ValueError(f"CSV de commits sem as colunas obrigatórias: {ausentes}")
    out = df.copy()
    for c in COLS_LISTA:
        out["set_" + c] = out[c].map(_para_conjunto) if c in out else [frozenset()] * len(out)
    return out


def ler_commits(caminho) -> pd.DataFrame:
    return preparar_commits(pd.read_csv(caminho, dtype={"servicos": str, "componentes": str,
                                                        "outros_modulos": str, "sha": str}))


def nomes_servicos(modulos: dict) -> list[str]:
    return sorted(m["nome"] for m in modulos.get("modulos", []) if m.get("tipo") == "servico")


def _dependentes_total(modulos: dict) -> dict[str, frozenset]:
    return {c["nome"]: frozenset(c.get("dependentes_total", [])) for c in modulos.get("componentes", [])}


# ---------------------------------------------------------------- RQ1 (JSON)

def abrangencia_componentes(modulos: dict) -> pd.DataFrame:
    """Abrangência (total) e abrangência direta por componente, lidas do JSON
    (com fallback para o tamanho das listas de dependentes)."""
    linhas = []
    for c in modulos.get("componentes", []):
        total = c.get("abrangencia", len(c.get("dependentes_total", [])))
        direta = c.get("abrangencia_direta", len(c.get("dependentes_diretos", [])))
        linhas.append({"componente": c["nome"], "abrangencia": total, "abrangencia_direta": direta})
    return pd.DataFrame(linhas, columns=["componente", "abrangencia", "abrangencia_direta"])


def proporcao_servicos_dependentes(modulos: dict) -> float:
    """Parcela dos serviços que depende (direta ou transitivamente) de >= 1 componente."""
    servicos = set(nomes_servicos(modulos))
    if not servicos:
        return float("nan")
    dep = set()
    for s in _dependentes_total(modulos).values():
        dep |= s
    return len(dep & servicos) / len(servicos)


# ---------------------------------------------------------------- RQ2

def componentes_universais(modulos: dict) -> list[str]:
    """D-EQ-2: componentes cuja abrangência total (``dependentes_total``) cobre TODOS os serviços de
    negócio do sistema; não discriminam pares de serviços."""
    servicos = frozenset(nomes_servicos(modulos))
    if not servicos:
        return []
    return sorted(n for n, s in _dependentes_total(modulos).items() if servicos <= s)


def _compartilha(a: str, b: str, dep: dict[str, frozenset]) -> bool:
    return any(a in s and b in s for s in dep.values())


def jaccard_pares(commits: pd.DataFrame, modulos: dict) -> pd.DataFrame:
    """Jaccard de co-mudança para TODOS os pares de serviços (a < b), inclusive os com 0 commits
    em comum. Pares com |A∪B| = 0 recebem ``jaccard = NaN`` (use ``pares_validos`` para excluí-los
    e obter a contagem). Colunas: a, b, n_a, n_b, n_ab, n_uniao, jaccard, compartilha_componente,
    compartilha_componente_literal. ``compartilha_componente`` (D-EQ-2, usada no teste) ignora
    componentes universais; ``..._literal`` considera todos. ``commits`` deve ter ``set_servicos``
    (ver ``preparar_commits``)."""
    if "set_servicos" not in commits:
        commits = preparar_commits(commits)
    servicos = nomes_servicos(modulos)
    dep = _dependentes_total(modulos)
    univ = set(componentes_universais(modulos))
    dep_nao_univ = {n: s for n, s in dep.items() if n not in univ}
    conj = list(commits["set_servicos"])
    cont = {s: sum(1 for c in conj if s in c) for s in servicos}
    linhas = []
    for a, b in itertools.combinations(servicos, 2):
        n_ab = sum(1 for c in conj if a in c and b in c)
        uniao = cont[a] + cont[b] - n_ab
        linhas.append({
            "a": a, "b": b, "n_a": cont[a], "n_b": cont[b], "n_ab": n_ab, "n_uniao": uniao,
            "jaccard": (n_ab / uniao) if uniao > 0 else float("nan"),
            "compartilha_componente": _compartilha(a, b, dep_nao_univ),
            "compartilha_componente_literal": _compartilha(a, b, dep),
        })
    return pd.DataFrame(linhas, columns=["a", "b", "n_a", "n_b", "n_ab", "n_uniao", "jaccard",
                                         "compartilha_componente", "compartilha_componente_literal"])


def pares_validos(pares: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Remove pares com Jaccard indefinido (nenhum commit em A∪B); devolve (df, n_excluidos)."""
    validos = pares[pares["jaccard"].notna()].reset_index(drop=True)
    return validos, int(len(pares) - len(validos))


def proporcao_multisservico(commits: pd.DataFrame) -> float:
    """Commits com >= 2 serviços / total de commits (todas as linhas)."""
    if "set_servicos" not in commits:
        commits = preparar_commits(commits)
    if len(commits) == 0:
        return float("nan")
    return float((commits["set_servicos"].map(len) >= 2).mean())


def _com_conjuntos(commits: pd.DataFrame) -> pd.DataFrame:
    return commits if "set_servicos" in commits else preparar_commits(commits)


def mascara_mapeados(commits: pd.DataFrame) -> pd.Series:
    """D-EQ-3: True para o commit que toca ao menos um módulo de build (serviço, componente ou
    outro módulo). Commit que só altera arquivos fora de qualquer módulo é "não mapeado"."""
    commits = _com_conjuntos(commits)
    return pd.Series([bool(s or c or o) for s, c, o in
                      zip(commits["set_servicos"], commits["set_componentes"], commits["set_outros_modulos"])],
                     index=commits.index, dtype=bool)


def commits_mapeados(commits: pd.DataFrame) -> pd.DataFrame:
    commits = _com_conjuntos(commits)
    return commits[mascara_mapeados(commits)]


def cobertura_mapeamento(commits: pd.DataFrame) -> float:
    """D-EQ-3: commits que tocam ao menos um módulo / total de commits (sem merge). NaN se vazio."""
    commits = _com_conjuntos(commits)
    if len(commits) == 0:
        return float("nan")
    return float(mascara_mapeados(commits).mean())


def proporcao_multisservico_mapeados(commits: pd.DataFrame) -> float:
    """D-EQ-3: commits com >= 2 serviços / commits mapeados. NaN se nenhum commit é mapeado.
    ``proporcao_multisservico`` (sobre o total) continua existindo."""
    mapeados = commits_mapeados(commits)
    if len(mapeados) == 0:
        return float("nan")
    return float((mapeados["set_servicos"].map(len) >= 2).mean())


def data_primeiro_commit_mapeado(commits: pd.DataFrame) -> str:
    """D-EQ-3: data (ISO 8601, UTC) do commit mapeado mais antigo; "" se não houver commit mapeado
    ou coluna ``data``. As datas são comparadas como instantes (fusos diferentes no CSV)."""
    mapeados = commits_mapeados(commits)
    if len(mapeados) == 0 or "data" not in mapeados:
        return ""
    datas = pd.to_datetime(mapeados["data"], utc=True, errors="coerce").dropna()
    return datas.min().isoformat() if len(datas) else ""


def parcela_multisservico_toca_componente(commits: pd.DataFrame, modulos: dict) -> dict:
    """Interpretação adotada: um commit multisserviço (>= 2 serviços) "toca componente" se altera
    ao menos um componente C tal que >= 2 dos serviços alterados no mesmo commit dependem de C
    (dependentes_total). Isto exige que o componente explique a co-mudança entre ao menos dois dos
    serviços envolvidos, em vez de bastar que o commit toque algum componente qualquer.
    Retorna n_multi, n_toca e parcela (NaN se n_multi == 0)."""
    if "set_servicos" not in commits:
        commits = preparar_commits(commits)
    dep = _dependentes_total(modulos)
    n_multi = n_toca = 0
    for servs, comps in zip(commits["set_servicos"], commits["set_componentes"]):
        if len(servs) < 2:
            continue
        n_multi += 1
        if any(len(servs & dep.get(c, frozenset())) >= 2 for c in comps):
            n_toca += 1
    return {"n_multi": n_multi, "n_toca": n_toca,
            "parcela": (n_toca / n_multi) if n_multi else float("nan")}


# ---------------------------------------------------------------- RQ3

def taxa_propagacao(commits: pd.DataFrame, modulos: dict) -> pd.DataFrame:
    """Por componente: commits que o alteram, quantos também alteram >= 1 serviço dependente
    (dependentes_total) e a taxa. Taxa = NaN se o componente nunca foi alterado. Inclui
    abrangência e abrangência direta (JSON)."""
    if "set_servicos" not in commits:
        commits = preparar_commits(commits)
    dep = _dependentes_total(modulos)
    abr = abrangencia_componentes(modulos).set_index("componente")
    linhas = []
    for c in sorted(dep):
        n = prop = 0
        for servs, comps in zip(commits["set_servicos"], commits["set_componentes"]):
            if c in comps:
                n += 1
                if servs & dep[c]:
                    prop += 1
        linhas.append({
            "componente": c, "n_commits": n, "n_propagou": prop,
            "taxa_propagacao": (prop / n) if n else float("nan"),
            "abrangencia": abr.loc[c, "abrangencia"], "abrangencia_direta": abr.loc[c, "abrangencia_direta"],
        })
    return pd.DataFrame(linhas, columns=["componente", "n_commits", "n_propagou", "taxa_propagacao",
                                         "abrangencia", "abrangencia_direta"])


# ---------------------------------------------------------------- sensibilidade

def p95_arquivos(commits: pd.DataFrame) -> float:
    """Percentil 95 de ``n_arquivos`` (interpolação linear, ``numpy.percentile`` padrão) sobre as
    linhas recebidas. Na sensibilidade usa-se só os commits MAPEADOS (``filtrar_p95``, D-EQ-3)."""
    n = pd.to_numeric(commits["n_arquivos"], errors="raise").astype(float)
    if n.isna().any():  # NaN faria "n_arquivos <= P95" descartar todos os commits em silêncio
        raise ValueError("n_arquivos com valores vazios: não é possível calcular o P95")
    return float(np.percentile(n, 95))


def filtrar_p95(commits: pd.DataFrame) -> tuple[pd.DataFrame, float]:
    """D-EQ-3: o limite P95 de ``n_arquivos`` é calculado sobre os commits MAPEADOS (os que tocam
    algum módulo); depois remove-se de TODOS os commits do sistema os com n_arquivos > limite.
    Devolve (df filtrado, limite). Sem commit mapeado: limite NaN e nada é removido."""
    commits = _com_conjuntos(commits)
    mapeados = commits_mapeados(commits)
    if len(mapeados) == 0:
        return commits.copy().reset_index(drop=True), float("nan")
    limite = p95_arquivos(mapeados)
    return commits[commits["n_arquivos"] <= limite].reset_index(drop=True), limite


# ---------------------------------------------------------------- resumo

def resumo(commits: pd.DataFrame, modulos: dict) -> dict:
    """Métricas agregadas de um sistema (para uma variante dos commits)."""
    if "set_servicos" not in commits:
        commits = preparar_commits(commits)
    pares = jaccard_pares(commits, modulos)
    validos, n_excl = pares_validos(pares)
    tp = parcela_multisservico_toca_componente(commits, modulos)
    com = validos.loc[validos["compartilha_componente"], "jaccard"]
    sem = validos.loc[~validos["compartilha_componente"], "jaccard"]
    com_l = validos.loc[validos["compartilha_componente_literal"], "jaccard"]
    sem_l = validos.loc[~validos["compartilha_componente_literal"], "jaccard"]
    univ = componentes_universais(modulos)
    return {
        "n_commits": len(commits),
        "n_servicos": len(nomes_servicos(modulos)),
        "n_pares": len(pares), "n_pares_excluidos_nan": n_excl,
        "prop_multisservico": proporcao_multisservico(commits),
        "cobertura_mapeamento": cobertura_mapeamento(commits),
        "n_commits_mapeados": int(mascara_mapeados(commits).sum()),
        "data_primeiro_commit_mapeado": data_primeiro_commit_mapeado(commits),
        "prop_multisservico_mapeados": proporcao_multisservico_mapeados(commits),
        "n_multisservico": tp["n_multi"],
        "parcela_multi_toca_componente": tp["parcela"],
        "jaccard_mediana_com": float(com.median()) if len(com) else float("nan"),
        "jaccard_mediana_sem": float(sem.median()) if len(sem) else float("nan"),
        "n_pares_com": int(len(com)), "n_pares_sem": int(len(sem)),
        "jaccard_mediana_com_literal": float(com_l.median()) if len(com_l) else float("nan"),
        "jaccard_mediana_sem_literal": float(sem_l.median()) if len(sem_l) else float("nan"),
        "n_pares_com_literal": int(len(com_l)), "n_pares_sem_literal": int(len(sem_l)),
        "n_componentes_universais": len(univ), "componentes_universais": ";".join(univ),
        "prop_servicos_dependentes": proporcao_servicos_dependentes(modulos),
    }
