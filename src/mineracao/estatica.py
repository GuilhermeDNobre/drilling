"""Analise estatica de um repositorio Maven/Gradle (verificacao de I6/I7 e abrangencia, RQ1).

Uso:
    python -m mineracao.estatica <repo_dir> <owner/repo> [saida.json]

Saida: dicionario no formato de PLAN.md (`data/modulos/<owner__repo>.json`), com campos extras
(`n_servicos`, `i6`, `i7`, `proporcao_servicos_dependentes`, `componentes_transitivos`, `avisos`).

Decisoes de projeto (detalhes em DECISOES.md):
  * Dependencia interna = dependencia declarada de modulo do proprio repositorio, em escopo
    de producao (Maven: compile/runtime/provided/sem escopo; Gradle: qualquer configuracao cujo
    nome nao contenha "test"). Dependencias apenas de teste sao registradas em
    `deps_teste_ignoradas` mas nao entram no grafo.
  * Servico = modulo com evidencia de executavel (`main`, `@SpringBootApplication`, Dockerfile,
    docker-compose). Evidencia + nome de infraestrutura generica => `infra`.
  * Agregador (Maven packaging pom; Gradle sem codigo e com submodulos) => `outro`.
  * Componente compartilhado = modulo nao-servico/nao-infra/nao-agregador COM codigo-fonte
    (.java/.kt/.groovy/.scala, sem testes; D-EQ-1) com >= 2 servicos de negocio como dependentes DIRETOS.
    Sem codigo => campo `modulos_sem_codigo_compartilhados` (nao conta para I7). Abrangencia = servicos de negocio que alcancam o modulo
    direta ou transitivamente (por qualquer cadeia de modulos internos).

Limitacoes do parser: ver `LIMITACOES` no fim das constantes.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict, deque
from pathlib import Path, PurePosixPath

try:  # PyYAML e usado so para docker-compose; sem ele, usa-se apenas Dockerfile/main.
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

LIMITACOES = [
    "Maven: perfis (<profiles>), plugins e dependencyManagement nao geram dependencias; "
    "propriedades resolvidas apenas as simples (${project.*}, <properties> da cadeia de pais internos).",
    "Maven: dependencias herdadas so de pais que pertencem ao proprio repositorio.",
    "Gradle: parsing por regex em settings/build; nao executa o Gradle (sem scripts dinamicos, "
    "loops de include, includeFlat, includeBuild, convention plugins em buildSrc).",
    "Gradle: dependencias declaradas em blocos subprojects/allprojects sao atribuidas a todos os "
    "demais modulos do build (aproximacao, gera aviso).",
    "Servicos sao detectados por heuristica de texto (main, @SpringBootApplication, Dockerfile, "
    "docker-compose); funcoes serverless/lambda sem main nem Dockerfile nao contam como servico.",
]

IGNORAR_DIRS = {
    ".git", "node_modules", "target", "build", "out", ".gradle", ".idea", ".mvn", ".venv",
    "__pycache__", ".svn",
}
INFRA_TOKENS = {
    "eureka", "discovery", "registry", "gateway", "zuul", "admin", "dashboard", "turbine",
    "zipkin", "configserver", "hystrix",
}
RE_MAIN = re.compile(r"\bstatic\s+void\s+main\s*\(|\bfun\s+main\s*\(")
RE_SPRING = re.compile(r"@SpringBootApplication\b")
EXT_CODIGO = {".java", ".kt"}
# D-EQ-1: extensoes que caracterizam "codigo-fonte" para um modulo ser componente compartilhado.
EXT_FONTE = {".java", ".kt", ".groovy", ".scala"}


# --------------------------------------------------------------------------- utilidades
def _rel(repo: Path, p: Path) -> str:
    r = p.resolve().relative_to(repo.resolve()).as_posix()
    return r or "."


def _walk(raiz: Path, podar: set[str] | None = None):
    """os.walk podando diretorios irrelevantes (e, opcionalmente, outros caminhos absolutos)."""
    for atual, dirs, files in os.walk(raiz):
        dirs[:] = sorted(
            d for d in dirs
            if d not in IGNORAR_DIRS and (podar is None or str(Path(atual, d)) not in podar)
        )
        yield atual, dirs, sorted(files)


def _tokens_nome(texto: str) -> set[str]:
    """Quebra um nome em tokens minusculos (separadores e camelCase) e junta pares 'config server'."""
    texto = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", texto)
    toks = [t for t in re.split(r"[^A-Za-z0-9]+", texto.lower()) if t]
    out = set(toks)
    for a, b in zip(toks, toks[1:]):
        out.add(a + b)  # config + server -> configserver
    return out


def _infra_por_nome(*nomes: str) -> str | None:
    for n in nomes:
        if not n:
            continue
        achados = _tokens_nome(n) & INFRA_TOKENS
        if achados:
            return sorted(achados)[0]
    return None


# --------------------------------------------------------------------------- modelo
class Modulo:
    def __init__(self, build: str, nome: str, dir_: str):
        self.build = build            # "maven" | "gradle"
        self.nome = nome
        self.dir = dir_               # posix relativo a raiz do repo ("." = raiz)
        self.id = f"{build}:{dir_}"
        self.deps: dict[str, set[str]] = defaultdict(set)   # id -> configuracoes/escopos
        self.deps_teste: dict[str, set[str]] = defaultdict(set)
        self.agregador = False
        self.tipo = "outro"
        self.evidencias: list[str] = []
        self.n_codigo = 0
        self.n_fonte = 0              # D-EQ-1: arquivos-fonte (java/kt/groovy/scala), sem testes
        self.extra: dict = {}


# --------------------------------------------------------------------------- Maven
def _strip_ns(root: ET.Element) -> None:
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]


def _txt(el: ET.Element | None, tag: str) -> str | None:
    if el is None:
        return None
    c = el.find(tag)
    return c.text.strip() if c is not None and c.text and c.text.strip() else None


class _Pom:
    def __init__(self, path: Path, dir_: str, root: ET.Element):
        self.path, self.dir = path, dir_
        parent = root.find("parent")
        self.pgid, self.paid = _txt(parent, "groupId"), _txt(parent, "artifactId")
        self.pver = _txt(parent, "version")
        self.gid = _txt(root, "groupId") or self.pgid
        self.aid = _txt(root, "artifactId")
        self.ver = _txt(root, "version") or self.pver
        self.packaging = _txt(root, "packaging") or "jar"
        self.props: dict[str, str] = {}
        props = root.find("properties")
        if props is not None:
            for p in props:
                if isinstance(p.tag, str) and p.text:
                    self.props[p.tag] = p.text.strip()
        self.deps: list[tuple[str | None, str | None, str, str]] = []
        deps = root.find("dependencies")  # apenas filho direto de <project>
        if deps is not None:
            for d in deps.findall("dependency"):
                self.deps.append((_txt(d, "groupId"), _txt(d, "artifactId"),
                                  _txt(d, "scope") or "compile", _txt(d, "type") or "jar"))

    @property
    def chave(self) -> tuple[str | None, str | None]:
        return (self.gid, self.aid)


def _resolver(valor: str | None, props: dict[str, str]) -> str | None:
    if valor is None:
        return None
    for _ in range(10):
        novo = re.sub(r"\$\{([^}]+)\}", lambda m: props.get(m.group(1), m.group(0)), valor)
        if novo == valor:
            break
        valor = novo
    return valor


def _modulos_maven(repo: Path, avisos: list[str]) -> list[Modulo]:
    poms: list[_Pom] = []
    for atual, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in IGNORAR_DIRS and d != "src")
        if "pom.xml" in files:
            caminho = Path(atual, "pom.xml")
            try:
                root = ET.parse(caminho).getroot()
            except ET.ParseError as e:
                avisos.append(f"pom invalido ignorado: {_rel(repo, caminho)} ({e})")
                continue
            _strip_ns(root)
            if root.tag != "project":
                continue
            poms.append(_Pom(caminho, _rel(repo, Path(atual)), root))
    if not poms:
        return []

    por_chave = {p.chave: p for p in poms if p.aid}
    por_aid: dict[str, list[_Pom]] = defaultdict(list)
    for p in poms:
        if p.aid:
            por_aid[p.aid].append(p)

    def pai(p: _Pom) -> _Pom | None:
        return por_chave.get((p.pgid, p.paid)) if p.paid else None

    def cadeia(p: _Pom) -> list[_Pom]:
        out, vistos = [p], {id(p)}
        q = pai(p)
        while q is not None and id(q) not in vistos:
            out.append(q)
            vistos.add(id(q))
            q = pai(q)
        return out

    def propriedades(p: _Pom) -> dict[str, str]:
        props: dict[str, str] = {}
        for q in reversed(cadeia(p)):  # pai primeiro, filho sobrescreve
            props.update(q.props)
        base = {"project.groupId": p.gid, "project.artifactId": p.aid, "project.version": p.ver,
                "project.parent.groupId": p.pgid, "project.parent.version": p.pver,
                "pom.groupId": p.gid, "pom.artifactId": p.aid, "pom.version": p.ver,
                "groupId": p.gid, "artifactId": p.aid, "version": p.ver}
        props.update({k: v for k, v in base.items() if v})
        return props

    modulos: dict[tuple, Modulo] = {}
    for p in poms:
        if not p.aid:
            continue
        m = Modulo("maven", p.aid, p.dir)
        m.agregador = p.packaging == "pom"
        m.extra["groupId"] = p.gid
        modulos[id(p)] = m

    for p in poms:
        if id(p) not in modulos:
            continue
        m = modulos[id(p)]
        props = propriedades(p)
        for q in cadeia(p):  # dependencias proprias + herdadas de pais internos
            for gid, aid, escopo, tipo in q.deps:
                gid, aid = _resolver(gid, props), _resolver(aid, props)
                if not aid:
                    continue
                alvo = por_chave.get((gid, aid))
                if alvo is None and (not gid or "${" in gid):
                    cands = por_aid.get(aid, [])
                    if len(cands) == 1:
                        alvo = cands[0]
                        avisos.append(f"{p.aid}: groupId nao resolvido para {aid}; casado so por artifactId")
                if alvo is None or id(alvo) not in modulos or alvo is p:
                    continue
                destino = modulos[id(alvo)]
                if escopo == "test" or tipo == "test-jar":
                    m.deps_teste[destino.id].add(escopo if escopo == "test" else "test-jar")
                else:
                    m.deps[destino.id].add(escopo)
    return list(modulos.values())


# --------------------------------------------------------------------------- Gradle
_RE_STR = re.compile(r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|//[^\n]*|/\*.*?\*/""", re.S)


def _limpar(texto: str) -> tuple[str, str]:
    """Retorna (texto sem comentarios, idem com o conteudo das strings mascarado). Mesmo tamanho."""
    def sem_com(m: re.Match) -> str:
        if m.group(1):
            return m.group(1)
        return re.sub(r"[^\n]", " ", m.group(0))

    limpo = _RE_STR.sub(sem_com, texto)

    def mascara(m: re.Match) -> str:
        if m.group(1):
            s = m.group(1)
            return s[0] + "_" * (len(s) - 2) + s[-1]
        return m.group(0)

    return limpo, _RE_STR.sub(mascara, limpo)


def _blocos(masked: str, nome: str):
    """Gera (inicio_corpo, fim_corpo, pilha_de_rotulos_externos) de cada bloco `nome { ... }`."""
    pilha: list[tuple[str, int]] = []
    out = []
    i = 0
    rot = re.compile(r"([A-Za-z_][\w.]*)\s*(?:\([^(){}]*\))?\s*$")
    while i < len(masked):
        c = masked[i]
        if c == "{":
            m = rot.search(masked[max(0, i - 200):i])
            pilha.append((m.group(1) if m else "", i))
        elif c == "}" and pilha:
            rotulo, ini = pilha.pop()
            if rotulo == nome:
                out.append((ini + 1, i, [r for r, _ in pilha]))
        i += 1
    return out


_RE_INCLUDE = re.compile(r"""\binclude\b\s*\(?\s*((?:(?:"[^"\n]+"|'[^'\n]+')\s*,?\s*)+)""")
_RE_STRLIT = re.compile(r"""["']([^"'\n]+)["']""")
_RE_PROJDIR = re.compile(
    r"""(?:project|findProject)\(\s*["'](:?[^"']+)["']\s*\)\s*\??\.\s*projectDir\s*=\s*([^\n;]+)""")
_RE_ROOTNAME = re.compile(r"""rootProject\.name\s*=\s*["']([^"']+)["']""")
_RE_FILE_EXPR = re.compile(
    r"""(?:new\s+)?File\(\s*(?:settingsDir|rootDir|settings\.settingsDir|rootProject\.projectDir)\s*,\s*["']([^"']+)["']\s*\)"""
    r"""|\bfile\(\s*["']([^"']+)["']\s*\)|(?:new\s+)?File\(\s*["']([^"']+)["']\s*\)""")

_CFG_IGNORADAS = {
    "dependson", "mustrunafter", "shouldrunafter", "finalizedby", "from", "into", "with", "source",
    "srcdir", "srcdirs", "files", "inputs", "outputs", "classpath", "evaluationdependson", "delete",
    "extendsfrom", "implementationdependenciesmetadata", "exclude",
}
_RE_DEP_PROJECT = re.compile(
    r"""(?P<cfg>[A-Za-z_]\w*|"[^"\n]+"|'[^'\n]+')\s*\(?\s*\(?\s*(?:(?:platform|enforcedPlatform|testFixtures)\s*\(\s*)?"""
    r"""project\(\s*(?:path\s*[:=]\s*)?["'](?P<path>[^"'\n]+)["']""")
_RE_DEP_ACESSOR = re.compile(
    r"""(?P<cfg>[A-Za-z_]\w*|"[^"\n]+"|'[^'\n]+')\s*\(?\s*\(?\s*(?:(?:platform|enforcedPlatform|testFixtures)\s*\(\s*)?"""
    r"""projects\.(?P<acc>[A-Za-z_][\w.]*)""")


def _camel(seg: str) -> str:
    partes = [p for p in re.split(r"[-_.]", seg) if p]
    if not partes:
        return seg
    return partes[0][:1].lower() + partes[0][1:] + "".join(p[:1].upper() + p[1:] for p in partes[1:])


def _arquivo_build(d: Path) -> Path | None:
    for n in ("build.gradle", "build.gradle.kts"):
        if (d / n).is_file():
            return d / n
    return None


def _modulos_gradle(repo: Path, avisos: list[str]) -> list[Modulo]:
    settings: list[Path] = []
    for atual, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in IGNORAR_DIRS and d != "src" and d != "buildSrc")
        for n in ("settings.gradle", "settings.gradle.kts"):
            if n in files:
                settings.append(Path(atual, n))
                break
    resultado: list[Modulo] = []
    for sf in settings:
        resultado.extend(_um_build_gradle(repo, sf, avisos))
    return resultado


def _um_build_gradle(repo: Path, sf: Path, avisos: list[str]) -> list[Modulo]:
    sdir = sf.parent
    limpo, _ = _limpar(sf.read_text(encoding="utf-8", errors="replace"))
    if re.search(r"\b(eachDir|listFiles|includeFlat|includeBuild)\b", limpo):
        avisos.append(f"{_rel(repo, sf)}: includes dinamicos/includeFlat/includeBuild nao suportados")

    caminhos: list[str] = []
    for m in _RE_INCLUDE.finditer(limpo):
        for s in _RE_STRLIT.findall(m.group(1)):
            p = ":" + s.strip().lstrip(":")
            if p not in caminhos:
                caminhos.append(p)

    dirs_custom: dict[str, str] = {}
    for m in _RE_PROJDIR.finditer(limpo):
        p = ":" + m.group(1).lstrip(":")
        e = _RE_FILE_EXPR.search(m.group(2))
        if e:
            dirs_custom[p] = next(g for g in e.groups() if g)
        else:
            avisos.append(f"{_rel(repo, sf)}: projectDir de {p} nao resolvido ({m.group(2).strip()})")

    m = _RE_ROOTNAME.search(limpo)
    nome_raiz = m.group(1) if m else sdir.name

    # projetos: caminho gradle -> diretorio absoluto
    projetos: dict[str, Path] = {}
    if _arquivo_build(sdir) is not None or (sdir / "src").is_dir():
        projetos[":"] = sdir
    for p in caminhos:
        d = sdir / dirs_custom[p] if p in dirs_custom else sdir.joinpath(*p.strip(":").split(":"))
        if not d.is_dir():
            avisos.append(f"{_rel(repo, sf)}: diretorio de {p} inexistente ({_rel(repo, d) if d.exists() else d.name})")
            continue
        projetos[p] = d
        # pais implicitos: so se tiverem arquivo de build
        partes = p.strip(":").split(":")
        for i in range(1, len(partes)):
            pp = ":" + ":".join(partes[:i])
            dd = sdir.joinpath(*partes[:i])
            if pp not in projetos and dd.is_dir() and _arquivo_build(dd) is not None:
                projetos[pp] = dd

    mods: dict[str, Modulo] = {}
    for p, d in projetos.items():
        nome = nome_raiz if p == ":" else p.strip(":").split(":")[-1]
        mm = Modulo("gradle", nome, _rel(repo, d))
        mm.extra["gradle_path"] = p
        mods[p] = mm

    acessores: dict[str, str] = {}
    for p in mods:
        if p != ":":
            acessores[".".join(_camel(s) for s in p.strip(":").split(":"))] = p

    def alvo_path(path: str, atual: str) -> str | None:
        if path in (":", ""):
            return ":" if ":" in mods else None
        if path.startswith(":"):
            return path if path in mods else None
        rel = (atual.rstrip(":") + ":" + path) if atual != ":" else ":" + path
        if rel in mods:
            return rel
        return (":" + path) if (":" + path) in mods else None

    def alvo_acessor(acc: str) -> str | None:
        partes = acc.split(".")
        for n in range(len(partes), 0, -1):
            chave = ".".join(partes[:n])
            if chave in acessores:
                return acessores[chave]
        return None

    def registrar(origem: Modulo, cfg: str, destino: str | None):
        if destino is None or mods[destino] is origem:
            return
        cfg = cfg.strip("\"'")
        if cfg.lower() in _CFG_IGNORADAS:
            return
        if "test" in cfg.lower():
            origem.deps_teste[mods[destino].id].add(cfg)
        else:
            origem.deps[mods[destino].id].add(cfg)

    for p, d in projetos.items():
        bf = _arquivo_build(d)
        if bf is None:
            continue
        limpo, masked = _limpar(bf.read_text(encoding="utf-8", errors="replace"))
        for ini, fim, pilha in _blocos(masked, "dependencies"):
            if "buildscript" in pilha:
                continue
            corpo = limpo[ini:fim]
            globais = [r for r in pilha if r in ("subprojects", "allprojects", "configure")]
            alvos = [mods[p]]
            if globais:
                alvos = [mm for q, mm in mods.items() if q != ":"] if ":" in mods and p == ":" \
                    else [mm for q, mm in mods.items() if q != p]
            achados = list(_RE_DEP_PROJECT.finditer(corpo)) + list(_RE_DEP_ACESSOR.finditer(corpo))
            if globais and achados:
                avisos.append(f"{_rel(repo, bf)}: dependencias em {globais[0]} atribuidas a todos os modulos")
            for rm in _RE_DEP_PROJECT.finditer(corpo):
                for o in alvos:
                    o_path = o.extra["gradle_path"]
                    registrar(o, rm.group("cfg"), alvo_path(rm.group("path"), o_path))
            for rm in _RE_DEP_ACESSOR.finditer(corpo):
                for o in alvos:
                    registrar(o, rm.group("cfg"), alvo_acessor(rm.group("acc")))
    return list(mods.values())


# --------------------------------------------------------------------------- servico
def _evidencias_codigo(raiz: Path, podar: set[str]) -> tuple[list[str], int]:
    ev: set[str] = set()
    n = 0
    for atual, _, files in _walk(raiz, podar):
        partes = Path(atual).relative_to(raiz).parts
        if "src" in partes:
            i = partes.index("src")
            if i + 1 < len(partes) and partes[i + 1] != "main":
                continue
        for f in files:
            if Path(f).suffix not in EXT_CODIGO:
                continue
            n += 1
            if {"main", "@SpringBootApplication"} <= ev:
                continue
            try:
                with open(Path(atual, f), encoding="utf-8", errors="replace") as fh:
                    txt = fh.read(2_000_000)
            except OSError:
                continue
            if "main" not in ev and RE_MAIN.search(txt):
                ev.add("main")
            if "@SpringBootApplication" not in ev and RE_SPRING.search(txt):
                ev.add("@SpringBootApplication")
    return sorted(ev), n


def _contar_fonte(raiz: Path, podar: set[str]) -> int:
    """D-EQ-1: numero de arquivos .java/.kt/.groovy/.scala no diretorio do modulo (sem os submodulos),
    excluindo testes (`src/<x>` com "test" no nome, ex. test, integrationTest, testFixtures)."""
    n = 0
    for atual, dirs, files in _walk(raiz, podar):
        partes = Path(atual).relative_to(raiz).parts
        if "src" in partes:
            i = partes.index("src")
            if i + 1 < len(partes) and "test" in partes[i + 1].lower():
                dirs[:] = []
                continue
        n += sum(1 for f in files if Path(f).suffix in EXT_FONTE)
    return n


def _tem_dockerfile(d: Path) -> bool:
    cand = [d, d / "docker", d / "src" / "main" / "docker"]
    for c in cand:
        if c.is_dir():
            for f in c.iterdir():
                n = f.name.lower()
                if f.is_file() and (n == "dockerfile" or n.startswith("dockerfile.")
                                    or n.endswith(".dockerfile") or n == "containerfile"):
                    return True
    return False


def _contextos_compose(repo: Path, avisos: list[str]) -> tuple[set[str], set[str]]:
    """Retorna (diretorios referenciados como build/dockerfile, nomes-base de imagens)."""
    dirs: set[str] = set()
    imagens: set[str] = set()
    if yaml is None:
        avisos.append("PyYAML ausente: docker-compose ignorado")
        return dirs, imagens
    for atual, _, files in _walk(repo):
        for f in files:
            if not re.fullmatch(r"(docker-)?compose[\w.\-]*\.ya?ml", f, re.I):
                continue
            caminho = Path(atual, f)
            try:
                dados = yaml.safe_load(caminho.read_text(encoding="utf-8", errors="replace"))
            except yaml.YAMLError as e:
                avisos.append(f"compose invalido ignorado: {_rel(repo, caminho)} ({str(e)[:60]})")
                continue
            servicos = (dados or {}).get("services") if isinstance(dados, dict) else None
            if not isinstance(servicos, dict):
                continue
            for svc in servicos.values():
                if not isinstance(svc, dict):
                    continue
                b = svc.get("build")
                ctx, dockerfile = None, None
                if isinstance(b, str):
                    ctx = b
                elif isinstance(b, dict):
                    ctx, dockerfile = b.get("context", "."), b.get("dockerfile")
                if ctx is not None:
                    base = (Path(atual) / str(ctx)).resolve()
                    dirs.add(_rel(repo, base) if _dentro(repo, base) else "")
                    if dockerfile:
                        dd = (base / str(dockerfile)).resolve().parent
                        if _dentro(repo, dd):
                            dirs.add(_rel(repo, dd))
                img = svc.get("image")
                if isinstance(img, str):
                    nome = re.sub(r":[^/:]*$", "", img).rsplit("/", 1)[-1]
                    if nome and "$" not in nome:
                        imagens.add(nome)
    dirs.discard("")
    return dirs, imagens


def _dentro(repo: Path, p: Path) -> bool:
    try:
        p.resolve().relative_to(repo.resolve())
        return True
    except ValueError:
        return False


# --------------------------------------------------------------------------- analise
def _git_commit(repo: Path) -> str | None:
    try:
        r = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                           text=True, timeout=30)
        return r.stdout.strip() or None if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def analisar(repo_dir: Path, repo: str) -> dict:
    repo_dir = Path(repo_dir).resolve()
    avisos: list[str] = []
    mods = _modulos_maven(repo_dir, avisos) + _modulos_gradle(repo_dir, avisos)

    # nomes unicos
    cont: dict[str, int] = defaultdict(int)
    for m in mods:
        cont[m.nome] += 1
    for m in mods:
        if cont[m.nome] > 1:
            m.nome = m.dir
    cont = defaultdict(int)
    for m in mods:
        cont[m.nome] += 1
    for m in mods:
        if cont[m.nome] > 1:
            m.nome = f"{m.dir}[{m.build}]"

    por_id = {m.id: m for m in mods}
    dirs_abs = {str((repo_dir / m.dir).resolve()) for m in mods}
    compose_dirs, compose_imgs = _contextos_compose(repo_dir, avisos)

    for m in mods:
        d = (repo_dir / m.dir).resolve()
        podar = dirs_abs - {str(d)}
        ev, m.n_codigo = _evidencias_codigo(d, podar)
        m.n_fonte = _contar_fonte(d, podar)
        filhos = any(o is not m and o.build == m.build and o.dir != m.dir
                     and (m.dir == "." or o.dir.startswith(m.dir + "/")) for o in mods)
        if m.build == "gradle" and m.n_codigo == 0 and filhos:
            m.agregador = True
        if m.agregador:
            m.extra["papel"] = "agregador"
            continue
        if _tem_dockerfile(d):
            ev.append("Dockerfile")
        base = PurePosixPath(m.dir).name if m.dir != "." else m.nome
        if m.dir in compose_dirs:
            ev.append("docker-compose")
        elif m.nome in compose_imgs or base in compose_imgs:
            ev.append("docker-compose")
        m.evidencias = ev

    # tipos
    for m in mods:
        if m.agregador:
            m.tipo = "outro"
        elif m.evidencias:
            tok = _infra_por_nome(m.nome, PurePosixPath(m.dir).name if m.dir != "." else "")
            m.tipo = "infra" if tok else "servico"
            if tok:
                m.extra["infra_token"] = tok
        else:
            m.tipo = "candidato"

    # grafo e fechamento transitivo
    grafo = {m.id: sorted(m.deps) for m in mods}

    def alcance(origem: str) -> set[str]:
        vistos, fila = set(), deque(grafo[origem])
        while fila:
            x = fila.popleft()
            if x in vistos or x == origem:
                continue
            vistos.add(x)
            fila.extend(grafo[x])
        return vistos

    servicos = [m for m in mods if m.tipo == "servico"]
    alc = {s.id: alcance(s.id) for s in servicos}

    componentes, transitivos, sem_codigo = [], [], []
    for m in mods:
        if m.tipo != "candidato":
            continue
        diretos = sorted(s.nome for s in servicos if m.id in s.deps)
        total = sorted(s.nome for s in servicos if m.id in alc[s.id])
        reg = {"nome": m.nome, "dir": m.dir, "dependentes_diretos": diretos,
               "dependentes_total": total, "abrangencia": len(total),
               "abrangencia_direta": len(diretos)}
        if len(diretos) >= 2 and m.n_fonte == 0:
            # D-EQ-1: modulo sem codigo-fonte (ex.: *-api-spec) nao e componente compartilhado.
            m.extra["papel"] = "sem_codigo"
            sem_codigo.append(reg)
        elif len(diretos) >= 2:
            m.tipo = "componente"
            componentes.append(reg)
        elif len(total) >= 2:
            m.extra["papel"] = "componente_transitivo"
            transitivos.append(reg)
        else:
            m.extra["papel"] = "biblioteca_nao_compartilhada"
    for m in mods:
        if m.tipo == "candidato":
            m.tipo = "outro"
    componentes.sort(key=lambda c: (-c["abrangencia"], c["nome"]))
    transitivos.sort(key=lambda c: (-c["abrangencia"], c["nome"]))
    sem_codigo.sort(key=lambda c: (-c["abrangencia"], c["nome"]))

    dependentes_algum = set()
    for c in componentes:
        dependentes_algum |= set(c["dependentes_total"])
    n_serv = len(servicos)
    builds = {m.build for m in mods}
    build = "misto" if len(builds) > 1 else (next(iter(builds)) if builds else "nenhum")

    def nome_de(i: str) -> str:
        return por_id[i].nome

    modulos_json = []
    for m in sorted(mods, key=lambda x: (x.dir, x.nome)):
        item = {"nome": m.nome, "dir": m.dir, "tipo": m.tipo,
                "evidencia_servico": m.evidencias if m.tipo in ("servico", "infra") else [],
                "deps_internas": sorted(nome_de(i) for i in m.deps),
                "build": m.build,
                "deps_configuracoes": {nome_de(i): sorted(c) for i, c in sorted(m.deps.items(), key=lambda kv: nome_de(kv[0]))},
                "deps_teste_ignoradas": sorted(nome_de(i) for i in m.deps_teste if i not in m.deps)}
        if "papel" in m.extra:
            item["papel"] = m.extra["papel"]
        if "infra_token" in m.extra:
            item["infra_token"] = m.extra["infra_token"]
        modulos_json.append(item)

    return {
        "repo": repo,
        "commit": _git_commit(repo_dir),
        "build": build,
        "modulos": modulos_json,
        "componentes": componentes,
        "componentes_transitivos": transitivos,
        "modulos_sem_codigo_compartilhados": sem_codigo,
        "n_servicos": n_serv,
        "i6": n_serv >= 3,
        "i7": len(componentes) >= 1,
        "proporcao_servicos_dependentes": round(len(dependentes_algum) / n_serv, 4) if n_serv else 0.0,
        "avisos": sorted(set(avisos)),
    }


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (2, 3):
        print("uso: python -m mineracao.estatica <repo_dir> <owner/repo> [saida.json]", file=sys.stderr)
        return 2
    repo_dir, repo = Path(argv[0]), argv[1]
    saida = Path(argv[2]) if len(argv) == 3 else Path("data/modulos") / (repo.replace("/", "__") + ".json")
    res = analisar(repo_dir, repo)
    saida.parent.mkdir(parents=True, exist_ok=True)
    saida.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{repo}: build={res['build']} servicos={res['n_servicos']} I6={res['i6']} "
          f"I7={res['i7']} componentes={[c['nome'] for c in res['componentes']]} -> {saida}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
