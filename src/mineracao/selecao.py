"""Seleção do corpus (etapas 1 a 3 da metodologia, subseção "Base de Amostragem").

Etapas:
  1. ``candidatos``: une Rahman et al. (2019) e Amoroso d'Aragona et al. (2024), com
     deduplicação por URL normalizada (I1, E3) -> ``data/candidatos.csv``.
  2. ``triagem``: aplica I2, I3, I4, I5, E1, E2 (nesta ordem) via API do GitHub
     -> ``data/triagem.csv``. Respostas em cache em ``data/raw/api_cache/``.
  3. ``embaralhar``: ordena os aprovados por ``owner/repo`` em minúsculas e embaralha com
     ``random.Random(865681335)`` -> ``data/embaralhada.csv``.

As funções de decisão são puras: a triagem recebe um ``cliente`` com método
``get(caminho, params) -> Resposta``, o que permite testar com respostas falsas.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import random
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote

SEMENTE = 865681335
MIN_CONTRIBUIDORES = 3  # I3
MIN_COMMITS = 100  # I5
LINGUAGEM_ALVO = "Java"  # I4
ARQUIVOS_FONTE = {"pom.xml", "build.gradle", "build.gradle.kts"}  # E2 (além de *.java)

RAIZ = Path(__file__).resolve().parents[2]
DATA = RAIZ / "data"
RAW = DATA / "raw"

API = "https://api.github.com"

CAMPOS_CANDIDATOS = ["repo", "origem", "github", "commits_woc", "url_original"]
CAMPOS_TRIAGEM = [
    "repo", "origem", "status_http", "language", "contribuidores", "commits",
    "fork", "archived", "default_branch", "resultado", "motivo",
    "repo_atual", "renomeado", "java_pct", "obs",
]


# ---------------------------------------------------------------------------
# Normalização e união (I1, E3)
# ---------------------------------------------------------------------------

_SSH = re.compile(r"^git@([^:]+):(.+)$")


def analisar_url(url: str) -> tuple[str, bool]:
    """Devolve ``(chave, eh_github)``.

    Para GitHub, ``chave`` é ``owner/repo`` em minúsculas. Para outros hospedeiros,
    ``chave`` é ``host/caminho`` em minúsculas (sem ``.git`` nem barra final) e
    ``eh_github`` é falso. Aceita também a forma curta ``owner/repo``.
    """
    s = (url or "").strip()
    m = _SSH.match(s)
    if m:
        s = f"https://{m.group(1)}/{m.group(2)}"
    s = re.sub(r"^[a-z+]+://", "", s, flags=re.I)  # esquema (https, http, git, ssh, ...)
    s = re.sub(r"^[^@/]+@", "", s)  # credenciais user@
    s = s.split("#")[0].split("?")[0]
    partes = [p for p in s.split("/") if p]
    if not partes:
        return "", False
    primeiro = partes[0].lower()
    if "." in primeiro or ":" in primeiro:  # primeiro segmento é um host
        host = re.sub(r":\d+$", "", primeiro)
        host = re.sub(r"^www\.", "", host)
        resto = partes[1:]
    else:  # forma curta owner/repo
        host, resto = "github.com", partes
    resto = [p.lower() for p in resto]
    if host == "github.com":
        if len(resto) < 2:
            return "/".join(resto), False
        owner, repo = resto[0], resto[1]
        repo = re.sub(r"\.git$", "", repo)
        return f"{owner}/{repo}", True
    if resto:
        resto[-1] = re.sub(r"\.git$", "", resto[-1])
    return host + "/" + "/".join(resto), False


def normalizar_url(url: str) -> Optional[str]:
    """``owner/repo`` em minúsculas para URLs do GitHub; ``None`` se não for GitHub."""
    chave, eh_github = analisar_url(url)
    return chave if eh_github else None


def _historico(c: dict) -> int:
    v = c.get("commits_woc")
    return -1 if v in (None, "") else int(float(v))


def unir(rahman: list[dict], aragona: list[dict]) -> list[dict]:
    """União sem duplicatas (I1, E3). Cada entrada: ``{"url": ..., "commits": int|None}``.

    Em duplicatas mantém-se a entrada com maior histórico (``commits``); só o conjunto
    de Aragona traz histórico (commits no World of Code). Origem: rahman|aragona|ambos.
    """
    por_chave: dict[str, dict] = {}
    for origem, entradas in (("rahman", rahman), ("aragona", aragona)):
        for e in entradas:
            chave, gh = analisar_url(e["url"])
            if not chave:
                continue
            novo = {
                "repo": chave, "origem": origem, "github": gh,
                "commits_woc": e.get("commits"), "url_original": e["url"],
                "_origens": {origem}, "_urls": [e["url"]],
            }
            atual = por_chave.get(chave)
            if atual is None:
                por_chave[chave] = novo
                continue
            origens = atual["_origens"] | {origem}
            urls = atual["_urls"] + [e["url"]]
            if _historico(novo) > _historico(atual):
                atual = novo
            atual["_origens"], atual["_urls"] = origens, urls
            por_chave[chave] = atual
    saida = []
    for chave in sorted(por_chave):
        c = por_chave[chave]
        o = c["_origens"]
        c["origem"] = "ambos" if len(o) > 1 else next(iter(o))
        c["url_original"] = " | ".join(dict.fromkeys(c["_urls"]))
        saida.append({k: c[k] for k in CAMPOS_CANDIDATOS})
    return saida


# ---------------------------------------------------------------------------
# Cliente da API do GitHub (com cache e controle de limite de taxa)
# ---------------------------------------------------------------------------


@dataclass
class Resposta:
    status: int
    corpo: Any = None
    link: str = ""
    url_final: str = ""


def contar_paginacao(resp: Resposta) -> int:
    """Conta itens de uma listagem com ``per_page=1``: número da última página (Link rel=last)
    ou, sem paginação, o tamanho do corpo."""
    m = re.search(r'<[^>]*[?&]page=(\d+)[^>]*>;\s*rel="last"', resp.link or "")
    if m:
        return int(m.group(1))
    if resp.status == 200 and isinstance(resp.corpo, list):
        return len(resp.corpo)
    return 0


class ClienteGitHub:
    def __init__(self, token: str, cache_dir: Path, so_cache: bool = False):
        import requests  # importação tardia: os testes não precisam de rede

        self._requests = requests
        self.token = token
        self.cache_dir = cache_dir
        self.so_cache = so_cache
        self._sessao = requests.Session()
        self._sessao.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "mineracao-selecao",
        })
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.chamadas_rede = 0

    def _arquivo(self, caminho: str, params: dict) -> Path:
        chave = caminho + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))
        legivel = re.sub(r"[^A-Za-z0-9._-]+", "_", chave)[:100]
        h = hashlib.sha1(chave.encode()).hexdigest()[:10]
        return self.cache_dir / f"{legivel}__{h}.json.gz"

    def get(self, caminho: str, params: Optional[dict] = None) -> Resposta:
        params = params or {}
        arq = self._arquivo(caminho, params)
        if arq.exists():
            with gzip.open(arq, "rt", encoding="utf-8") as f:
                d = json.load(f)
            return Resposta(d["status"], d["corpo"], d.get("link", ""), d.get("url_final", ""))
        if self.so_cache:
            raise RuntimeError(f"cache ausente (--so-cache): {caminho} {params}")
        resp = self._baixar(caminho, params)
        with gzip.open(arq, "wt", encoding="utf-8") as f:
            json.dump({
                "caminho": caminho, "params": params, "status": resp.status,
                "corpo": resp.corpo, "link": resp.link, "url_final": resp.url_final,
                "coletado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }, f)
        return resp

    def _baixar(self, caminho: str, params: dict) -> Resposta:
        for tentativa in range(8):
            self.chamadas_rede += 1
            try:
                r = self._sessao.get(API + caminho, params=params, timeout=60)
            except self._requests.RequestException:
                time.sleep(2 ** min(tentativa, 5))
                continue
            restante = r.headers.get("X-RateLimit-Remaining")
            reset = r.headers.get("X-RateLimit-Reset")
            msg = ""
            if r.status_code in (403, 429):
                try:
                    msg = r.json().get("message", "")
                except ValueError:
                    msg = ""
            limite = r.status_code in (403, 429) and (
                "rate limit" in msg.lower() or "abuse" in msg.lower() or r.headers.get("Retry-After")
                or restante == "0"
            )
            if limite:
                espera = int(r.headers.get("Retry-After", 0))
                if not espera and reset:
                    espera = max(int(reset) - int(time.time()), 0) + 2
                time.sleep(min(max(espera, 5), 3700))
                continue
            if restante is not None and int(restante) <= 2 and reset:
                time.sleep(max(int(reset) - int(time.time()), 0) + 2)
            try:
                corpo = r.json() if r.content else None
            except ValueError:
                corpo = None
            return Resposta(r.status_code, corpo, r.headers.get("Link", ""), r.url.replace(API, ""))
        raise RuntimeError(f"falha persistente em {caminho}")


# ---------------------------------------------------------------------------
# Triagem I2-I5, E1-E2 (funções puras sobre um cliente)
# ---------------------------------------------------------------------------


def tem_codigo_fonte(caminhos: list[str]) -> bool:
    """Heurística de E2: algum ``*.java``, ``pom.xml``, ``build.gradle`` ou ``build.gradle.kts``."""
    for c in caminhos:
        nome = c.rsplit("/", 1)[-1]
        if nome.endswith(".java") or nome in ARQUIVOS_FONTE:
            return True
    return False


def _linha_vazia(cand: dict) -> dict:
    return {k: "" for k in CAMPOS_TRIAGEM} | {"repo": cand["repo"], "origem": cand["origem"]}


def aplicar_criterios(m: dict) -> tuple[str, str]:
    """Aplica I2, I3, I4, I5, E1, E2 em sequência sobre as medições ``m``.

    Chaves de ``m``: status, contribuidores (int|None), language, commits (int|None),
    fork (bool), tem_fonte (bool|None; só é consultado se I2-I5 e E1 passaram).
    Devolve ``(resultado, motivo)`` com o primeiro critério que falhou.
    """
    if m["status"] != 200:
        return "excluido", f"I2 (HTTP {m['status']})"
    if m["contribuidores"] is not None and m["contribuidores"] < MIN_CONTRIBUIDORES:
        return "excluido", f"I3 (<{MIN_CONTRIBUIDORES} contribuidores)"
    if m["language"] != LINGUAGEM_ALVO:
        return "excluido", "I4 (linguagem nao Java)"
    if m["commits"] is None or m["commits"] < MIN_COMMITS:
        return "excluido", f"I5 (<{MIN_COMMITS} commits)"
    if m["fork"]:
        return "excluido", "E1 (fork)"
    if not m["tem_fonte"]:
        return "excluido", "E2 (ramo padrao sem codigo-fonte)"
    return "aprovado", ""


def triar(cand: dict, cliente) -> dict:
    """Mede um candidato via API e aplica os critérios. Devolve uma linha de ``triagem.csv``."""
    linha = _linha_vazia(cand)
    obs: list[str] = []
    if not cand["github"] in (True, "True", "true", 1):
        linha["resultado"], linha["motivo"] = "excluido", "I2 (URL nao GitHub)"
        return linha

    r = cliente.get(f"/repos/{cand['repo']}")
    linha["status_http"] = r.status
    m: dict = {"status": r.status, "contribuidores": None, "language": None,
               "commits": None, "fork": False, "tem_fonte": None}
    if r.status != 200:
        linha["resultado"], linha["motivo"] = aplicar_criterios(m)
        return linha

    d = r.corpo
    atual = d["full_name"]
    branch = d.get("default_branch") or ""
    linha.update({
        "language": d.get("language") or "", "fork": bool(d.get("fork")),
        "archived": bool(d.get("archived")), "default_branch": branch,
        "repo_atual": atual.lower(), "renomeado": atual.lower() != cand["repo"],
    })
    m["language"], m["fork"] = d.get("language"), bool(d.get("fork"))

    rc = cliente.get(f"/repos/{atual}/contributors", {"per_page": 1, "anon": "true"})
    if rc.status in (200, 204):
        m["contribuidores"] = contar_paginacao(rc) if rc.status == 200 else 0
    elif rc.status == 403 and "too large" in str((rc.corpo or {}).get("message", "")).lower():
        obs.append("lista de contribuidores grande demais para a API (403); I3 assumido como atendido")
    else:
        obs.append(f"contribuidores: HTTP {rc.status}")
    linha["contribuidores"] = "" if m["contribuidores"] is None else m["contribuidores"]

    rm = cliente.get(f"/repos/{atual}/commits", {"sha": branch, "per_page": 1}) if branch else Resposta(409)
    if rm.status == 200:
        m["commits"] = contar_paginacao(rm)
    elif rm.status == 409:  # repositório vazio
        m["commits"] = 0
    else:
        obs.append(f"commits: HTTP {rm.status}")
    linha["commits"] = "" if m["commits"] is None else m["commits"]

    if m["language"] != LINGUAGEM_ALVO:  # apoio à conferência manual de I4 (casos limítrofes)
        rl = cliente.get(f"/repos/{atual}/languages")
        if rl.status == 200 and rl.corpo:
            total = sum(rl.corpo.values())
            linha["java_pct"] = round(100 * rl.corpo.get("Java", 0) / total, 1) if total else 0.0

    pre, _ = aplicar_criterios({**m, "tem_fonte": True})
    if pre == "aprovado":  # passou I2-I5 e E1: só agora consulta a árvore (E2)
        rt = cliente.get(f"/repos/{atual}/git/trees/{quote(branch, safe='')}", {"recursive": 1})
        if rt.status == 200 and rt.corpo:
            caminhos = [t["path"] for t in rt.corpo.get("tree", [])]
            m["tem_fonte"] = tem_codigo_fonte(caminhos)
            if rt.corpo.get("truncated") and not m["tem_fonte"]:
                m["tem_fonte"] = True
                obs.append("arvore truncada sem arquivo-fonte visivel; E2 assumido como atendido")
        elif rt.status in (404, 409):
            m["tem_fonte"] = False
        else:
            m["tem_fonte"] = False
            obs.append(f"arvore: HTTP {rt.status}")
    linha["resultado"], linha["motivo"] = aplicar_criterios(m)
    linha["obs"] = "; ".join(obs)
    return linha


def aplicar_e3(linhas: list[dict], candidatos: list[dict]) -> list[dict]:
    """E3 pós-redirecionamento: candidatos distintos que resolvem para o mesmo repositório atual
    são duplicatas; mantém-se o de maior histórico (commits da API; empate -> menor nome)."""
    grupos: dict[str, list[dict]] = {}
    for l in linhas:
        if l["repo_atual"]:
            grupos.setdefault(l["repo_atual"], []).append(l)
    for atual, g in grupos.items():
        if len(g) < 2:
            continue
        g.sort(key=lambda l: (-(int(l["commits"]) if l["commits"] != "" else -1), l["repo"]))
        for perdedor in g[1:]:
            perdedor["resultado"] = "excluido"
            perdedor["motivo"] = f"E3 (duplicata de {g[0]['repo']})"
    return linhas


# ---------------------------------------------------------------------------
# Embaralhamento (etapa 3)
# ---------------------------------------------------------------------------


def embaralhar(aprovados: list[str], semente: int = SEMENTE) -> list[str]:
    """Ordena por ``owner/repo`` em minúsculas e embaralha com ``random.Random(semente)``."""
    lista = sorted({a.lower() for a in aprovados})
    random.Random(semente).shuffle(lista)
    return lista


# ---------------------------------------------------------------------------
# E/S e CLI
# ---------------------------------------------------------------------------


def _ler_csv(caminho: Path, sep: str = ",") -> list[dict]:
    with open(caminho, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter=sep))


def _escrever_csv(caminho: Path, campos: list[str], linhas: list[dict]) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    with open(caminho, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=campos, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(linhas)


def carregar_rahman(caminho: Path = RAW / "resultados.csv") -> list[dict]:
    return [{"url": l["repositorio"], "commits": None} for l in _ler_csv(caminho)]


def carregar_aragona(caminho: Path = RAW / "aragona2024_filtered_v4.csv") -> list[dict]:
    saida = []
    for l in _ler_csv(caminho, sep=";"):
        n = l.get("NumCommits")
        saida.append({"url": l["URL"], "commits": int(float(n)) if n not in (None, "") else None})
    return saida


def etapa_candidatos() -> list[dict]:
    cands = unir(carregar_rahman(), carregar_aragona())
    _escrever_csv(DATA / "candidatos.csv", CAMPOS_CANDIDATOS, cands)
    return cands


def _token() -> str:
    return subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, check=True).stdout.strip()


def etapa_triagem(so_cache: bool = False, workers: int = 4) -> list[dict]:
    cands = _ler_csv(DATA / "candidatos.csv")
    cliente = ClienteGitHub("" if so_cache else _token(), RAW / "api_cache", so_cache)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        linhas = list(ex.map(lambda c: triar(c, cliente), cands))
    linhas = aplicar_e3(linhas, cands)
    _escrever_csv(DATA / "triagem.csv", CAMPOS_TRIAGEM, linhas)
    print(f"chamadas de rede: {cliente.chamadas_rede}", file=sys.stderr)
    return linhas


def etapa_embaralhar() -> list[str]:
    linhas = _ler_csv(DATA / "triagem.csv")
    aprovados = [l["repo_atual"] or l["repo"] for l in linhas if l["resultado"] == "aprovado"]
    ordem = embaralhar(aprovados)
    _escrever_csv(DATA / "embaralhada.csv", ["ordem", "repo"],
                  [{"ordem": i, "repo": r} for i, r in enumerate(ordem, 1)])
    return ordem


def main(argv: Optional[list[str]] = None) -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("etapa", choices=["candidatos", "triagem", "embaralhar", "tudo"])
    p.add_argument("--so-cache", action="store_true", help="não acessa a rede; falha se faltar cache")
    p.add_argument("--workers", type=int, default=4)
    a = p.parse_args(argv)
    if a.etapa in ("candidatos", "tudo"):
        print(f"candidatos: {len(etapa_candidatos())}")
    if a.etapa in ("triagem", "tudo"):
        linhas = etapa_triagem(a.so_cache, a.workers)
        from collections import Counter
        print(Counter((l["resultado"], l["motivo"]) for l in linhas))
    if a.etapa in ("embaralhar", "tudo"):
        print(f"embaralhada: {len(etapa_embaralhar())} aprovados")


if __name__ == "__main__":
    main()
