"""Extração do histórico Git e mapeamento de arquivos a módulos de build.

Uso:
    python -m mineracao.historico <repo_dir> <modulos.json> <saida.csv>

Regras (metodologia, "Coleta de Dados e Métricas"):
- PyDriller no ramo padrão, ``only_no_merge=True``.
- Cada arquivo modificado é mapeado ao módulo cujo ``dir`` é o prefixo de
  diretório MAIS LONGO do caminho (comparação por componentes de caminho, não por
  string: ``order`` não casa com ``order-service/...``).
- Caminho usado: ``new_path``; se o arquivo foi removido, ``old_path``.
  (Renomeação entre módulos conta apenas no módulo de destino, ver DECISOES.md.)
- Arquivos fora de qualquer módulo são ignorados.
- Módulo com ``dir`` igual a "." (raiz): só é usado se NÃO existir nenhum módulo
  com diretório não-raiz. Caso contrário, é ignorado no mapeamento (senão engoliria
  todos os arquivos do repositório, inclusive os que a metodologia manda descartar).
- Mapeamento de HEAD aplicado a todo o histórico.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path, PurePosixPath
from typing import Iterable, Optional

COLUNAS = [
    "sha", "data", "autor_email", "n_arquivos",
    "servicos", "componentes", "outros_modulos",
]

# Em empate de diretório (dois módulos com o mesmo dir), prefere-se serviço > componente > resto.
_PRIORIDADE_TIPO = {"servico": 0, "componente": 1}


def _componentes_caminho(caminho: str) -> tuple[str, ...]:
    """Normaliza separadores e devolve os componentes do caminho ('.' e vazios removidos)."""
    p = str(caminho).replace("\\", "/")
    return tuple(c for c in p.split("/") if c not in ("", "."))


class MapaModulos:
    """Mapeia caminhos de arquivo ao módulo de prefixo de diretório mais longo."""

    def __init__(self, modulos: list[dict], componentes: Optional[list[dict]] = None):
        self.tipo_por_nome: dict[str, str] = {}
        candidatos: list[tuple[tuple[str, ...], str]] = []
        for m in modulos:
            self.tipo_por_nome[m["nome"]] = m.get("tipo", "outro")
        # Componentes listados em "componentes" mas ausentes de "modulos" também entram.
        for c in componentes or []:
            if c["nome"] not in self.tipo_por_nome:
                self.tipo_por_nome[c["nome"]] = "componente"
                modulos = modulos + [{"nome": c["nome"], "dir": c.get("dir", c["nome"]),
                                      "tipo": "componente"}]
        for m in modulos:
            candidatos.append((_componentes_caminho(m.get("dir", m["nome"])), m["nome"]))
        nao_raiz = [c for c in candidatos if c[0]]
        usados = nao_raiz if nao_raiz else candidatos  # dir "." só se não houver outro
        self._dirs: dict[tuple[str, ...], str] = {}
        for comps, nome in sorted(
            usados,
            key=lambda x: (_PRIORIDADE_TIPO.get(self.tipo_por_nome[x[1]], 2), x[1]),
            reverse=True,
        ):
            self._dirs[comps] = nome  # o de maior prioridade (menor número) sobrescreve por último
        self._profundidades = sorted({len(c) for c in self._dirs}, reverse=True)

    def modulo_de(self, caminho: Optional[str]) -> Optional[str]:
        if not caminho:
            return None
        comps = _componentes_caminho(caminho)
        for n in self._profundidades:
            if n > len(comps):
                continue
            nome = self._dirs.get(comps[:n])
            if nome is not None:
                # n == len(comps) significaria que o próprio caminho é o diretório do
                # módulo (arquivo com o mesmo nome do dir): improvável; aceito.
                return nome
        return None

    def tipo(self, nome: str) -> str:
        return self.tipo_por_nome.get(nome, "outro")


def carregar_modulos(modulos_json: str | Path) -> dict:
    with open(modulos_json, encoding="utf-8") as f:
        return json.load(f)


def ramo_padrao(repo_dir: str | Path) -> Optional[str]:
    """Ramo padrão do clone: alvo de origin/HEAD se existir localmente; senão o ramo atual."""
    import git  # GitPython (dependência do PyDriller)

    repo = git.Repo(str(repo_dir))
    try:
        ref = repo.git.symbolic_ref("refs/remotes/origin/HEAD").strip()  # refs/remotes/origin/master
        nome = ref.split("refs/remotes/origin/", 1)[1]
        if nome in [h.name for h in repo.heads]:
            return nome
    except git.GitCommandError:
        pass
    try:
        return repo.active_branch.name
    except TypeError:  # HEAD destacado
        pass
    if repo.heads:
        for cand in ("main", "master"):
            if cand in [h.name for h in repo.heads]:
                return cand
        return repo.heads[0].name
    return None


def caminhos_do_commit(commit) -> list[tuple[Optional[str], Optional[str]]]:
    """Pares (old_path, new_path) dos arquivos alterados pelo commit, como em ``commit.modified_files``
    (mesmo ``git diff`` com detecção de renomeação), mas SEM gerar os patches: o ``create_patch=True`` do
    PyDriller custa ordens de grandeza em commits grandes e aqui só os caminhos são usados."""
    from git import NULL_TREE

    c = commit._c_object
    if len(c.parents) == 1:
        diffs = c.parents[0].diff(other=c, paths=None, create_patch=False)
    elif not c.parents:  # primeiro commit: contra a árvore nula, igual ao PyDriller
        diffs = c.diff(NULL_TREE, paths=None, create_patch=False)
    else:  # merge: PyDriller devolve lista vazia
        diffs = []
    return [(d.a_path or None, d.b_path or None) for d in diffs]


def _fmt(itens: Iterable[str]) -> str:
    return ";".join(sorted(set(itens)))


def extrair(repo_dir: str | Path, modulos_json: str | Path, saida_csv: str | Path,
            ramo: Optional[str] = None) -> int:
    """Extrai commits (sem merges) do ramo padrão e grava o CSV. Retorna o nº de linhas."""
    from pydriller import Repository

    dados = carregar_modulos(modulos_json)
    mapa = MapaModulos(dados.get("modulos", []), dados.get("componentes", []))
    ramo = ramo or ramo_padrao(repo_dir)
    kwargs = dict(only_no_merge=True)
    if ramo:
        kwargs["only_in_branch"] = ramo

    saida_csv = Path(saida_csv)
    saida_csv.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(saida_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(COLUNAS)
        for commit in Repository(str(repo_dir), **kwargs).traverse_commits():
            servicos, componentes, outros = set(), set(), set()
            caminhos = set()
            for old_path, new_path in caminhos_do_commit(commit):  # só caminhos; sem patches
                caminho = new_path if new_path else old_path
                caminhos.add(caminho)
                mod = mapa.modulo_de(caminho)
                if mod is None:
                    continue
                t = mapa.tipo(mod)
                (servicos if t == "servico" else componentes if t == "componente" else outros).add(mod)
            w.writerow([
                commit.hash,
                commit.committer_date.isoformat(),
                commit.author.email,
                len(caminhos),
                _fmt(servicos), _fmt(componentes), _fmt(outros),
            ])
            n += 1
    return n


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Extrai commits e mapeia arquivos a módulos.")
    ap.add_argument("repo_dir")
    ap.add_argument("modulos_json")
    ap.add_argument("saida_csv")
    ap.add_argument("--ramo", default=None, help="ramo (padrão: ramo padrão do clone)")
    a = ap.parse_args(argv)
    n = extrair(a.repo_dir, a.modulos_json, a.saida_csv, ramo=a.ramo)
    print(f"{n} commits gravados em {a.saida_csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
