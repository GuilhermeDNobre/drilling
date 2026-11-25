"""Testes da analise estatica com projetos sinteticos criados em tmp_path."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mineracao.estatica import analisar, main  # noqa: E402

MAIN = "public class App { public static void main(String[] a) {} }\n"
LIB = "public class Lib {}\n"


def w(base: Path, rel: str, txt: str = "") -> None:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(txt, encoding="utf-8")


def pom(aid, gid=None, parent=None, packaging=None, modules=(), deps=(), props=None):
    s = '<project xmlns="http://maven.apache.org/POM/4.0.0">\n<modelVersion>4.0.0</modelVersion>\n'
    if parent:
        s += f"<parent><groupId>{parent[0]}</groupId><artifactId>{parent[1]}</artifactId><version>1</version></parent>\n"
    if gid:
        s += f"<groupId>{gid}</groupId>\n"
    s += f"<artifactId>{aid}</artifactId>\n<version>1</version>\n"
    if packaging:
        s += f"<packaging>{packaging}</packaging>\n"
    if props:
        s += "<properties>" + "".join(f"<{k}>{v}</{k}>" for k, v in props.items()) + "</properties>\n"
    if modules:
        s += "<modules>" + "".join(f"<module>{m}</module>" for m in modules) + "</modules>\n"
    if deps:
        s += "<dependencies>\n"
        for d in deps:
            g, a = d[0], d[1]
            sc = f"<scope>{d[2]}</scope>" if len(d) > 2 else ""
            s += f"<dependency><groupId>{g}</groupId><artifactId>{a}</artifactId>{sc}</dependency>\n"
        s += "</dependencies>\n"
    return s + "</project>\n"


def tipos(res):
    return {m["nome"]: m["tipo"] for m in res["modulos"]}


def comp(res, nome):
    return next(c for c in res["componentes"] if c["nome"] == nome)


# ------------------------------------------------------------------ Maven
def test_maven_reactor_multinivel_groupid_herdado_transitivo(tmp_path):
    G = "com.x"
    w(tmp_path, "pom.xml", pom("root", G, packaging="pom", modules=["libs", "svc-a", "svc-b", "svc-c"]))
    w(tmp_path, "libs/pom.xml", pom("libs", parent=(G, "root"), packaging="pom", modules=["core", "util"]))
    # groupId herdado do parent (nao declarado); ${project.groupId} resolvido
    w(tmp_path, "libs/core/pom.xml", pom("core", parent=(G, "libs")))
    w(tmp_path, "libs/core/src/main/java/Lib.java", LIB)
    w(tmp_path, "libs/util/pom.xml", pom("util", parent=(G, "libs"), deps=[("${project.groupId}", "core")]))
    w(tmp_path, "libs/util/src/main/java/Lib.java", LIB)
    for n in "abc":
        # a,b dependem de util (core transitivo); c depende so de core... mas a e b tambem de core
        deps = [(G, "util")] if n in "ab" else []
        if n == "c":
            deps = [("${project.groupId}", "core")]
        w(tmp_path, f"svc-{n}/pom.xml", pom(f"svc-{n}", parent=(G, "root"), deps=deps))
        w(tmp_path, f"svc-{n}/src/main/java/App.java", MAIN)
    r = analisar(tmp_path, "o/r")
    assert r["build"] == "maven"
    assert tipos(r)["root"] == "outro" and tipos(r)["libs"] == "outro"
    assert r["n_servicos"] == 3 and r["i6"] and r["i7"]
    # util: direto de a,b -> componente; core: direto so de c (1) -> transitivo para a,b,c
    assert comp(r, "util")["dependentes_diretos"] == ["svc-a", "svc-b"]
    assert comp(r, "util")["abrangencia"] == 2
    assert [c["nome"] for c in r["componentes"]] == ["util"]
    t = r["componentes_transitivos"]
    assert [c["nome"] for c in t] == ["core"]
    assert t[0]["abrangencia"] == 3 and t[0]["abrangencia_direta"] == 1
    assert tipos(r)["core"] == "outro"
    assert r["proporcao_servicos_dependentes"] == round(2 / 3, 4)


def test_maven_pom_solto_e_escopo_test_ignorado(tmp_path):
    G = "g"
    w(tmp_path, "pom.xml", pom("root", G, packaging="pom", modules=["a"]))
    w(tmp_path, "a/pom.xml", pom("a", G, deps=[(G, "lib", "test")]))
    w(tmp_path, "a/src/main/java/App.java", MAIN)
    # poms fora do <modules> do reactor
    w(tmp_path, "tools/b/pom.xml", pom("b", G, deps=[(G, "lib", "test")]))
    w(tmp_path, "tools/b/src/main/java/App.java", MAIN)
    w(tmp_path, "tools/c/pom.xml", pom("c", G, deps=[(G, "lib", "test")]))
    w(tmp_path, "tools/c/src/main/java/App.java", MAIN)
    w(tmp_path, "tools/lib/pom.xml", pom("lib", G))
    w(tmp_path, "tools/lib/src/main/java/L.java", LIB)
    r = analisar(tmp_path, "o/r")
    assert {"a", "b", "c", "lib"} <= set(tipos(r))
    assert r["n_servicos"] == 3 and r["i6"]
    assert not r["i7"] and r["componentes"] == []
    a = next(m for m in r["modulos"] if m["nome"] == "a")
    assert a["deps_internas"] == [] and a["deps_teste_ignoradas"] == ["lib"]


def test_maven_componente_com_escopo_compile_e_dep_externa_ignorada(tmp_path):
    G = "g"
    w(tmp_path, "pom.xml", pom("root", G, packaging="pom", modules=["a", "b", "common"]))
    ext = ("org.springframework", "spring-core")
    w(tmp_path, "common/pom.xml", pom("common", G, deps=[ext]))
    w(tmp_path, "common/src/main/java/L.java", LIB)
    w(tmp_path, "a/pom.xml", pom("a", G, deps=[(G, "common"), ext]))
    w(tmp_path, "b/pom.xml", pom("b", G, deps=[(G, "common", "runtime")]))
    for n in "ab":
        w(tmp_path, f"{n}/src/main/java/App.java", MAIN)
    r = analisar(tmp_path, "o/r")
    assert r["n_servicos"] == 2 and not r["i6"] and r["i7"]
    assert comp(r, "common")["abrangencia"] == 2


def test_maven_pai_interno_herda_dependencias(tmp_path):
    G = "g"
    w(tmp_path, "pom.xml", pom("root", G, packaging="pom", modules=["a", "b", "common"],
                                deps=[(G, "common")]))
    w(tmp_path, "common/pom.xml", pom("common", G, parent=(G, "root")))
    w(tmp_path, "common/src/main/java/L.java", LIB)
    for n in "ab":
        w(tmp_path, f"{n}/pom.xml", pom(n, G, parent=(G, "root")))
        w(tmp_path, f"{n}/src/main/java/App.java", MAIN)
    r = analisar(tmp_path, "o/r")
    assert comp(r, "common")["dependentes_diretos"] == ["a", "b"]


# ------------------------------------------------------------------ Gradle
def test_gradle_groovy_project_path_e_aninhado(tmp_path):
    w(tmp_path, "settings.gradle", "rootProject.name = 'demo'\ninclude ':core', ':apps:a',\n   \"apps:b\"\n// include 'x'\n")
    w(tmp_path, "build.gradle", "subprojects { apply plugin: 'java' }\n")
    w(tmp_path, "core/build.gradle", "")
    w(tmp_path, "core/src/main/java/L.java", LIB)
    w(tmp_path, "apps/a/build.gradle",
      "dependencies {\n  compile project(':core')\n  testCompile project(path: ':core')\n}\n")
    w(tmp_path, "apps/b/build.gradle",
      "dependencies {\n  implementation(project(path: ':core', configuration: 'x'))\n}\n")
    for n in "ab":
        w(tmp_path, f"apps/{n}/src/main/java/App.java", MAIN)
    w(tmp_path, "apps/c/build.gradle", "dependencies {\n  testImplementation project(':core')\n}\n")
    w(tmp_path, "apps/c/src/main/java/App.java", MAIN)
    w(tmp_path, "settings.gradle", (tmp_path / "settings.gradle").read_text() + "include ':apps:c'\n")
    r = analisar(tmp_path, "o/r")
    assert r["build"] == "gradle"
    assert r["n_servicos"] == 3
    assert comp(r, "core")["dependentes_diretos"] == ["a", "b"]  # c so por testImplementation
    assert tipos(r)["demo"] == "outro"


def test_gradle_kts_accessors_e_projectdir(tmp_path):
    w(tmp_path, "settings.gradle.kts",
      'rootProject.name = "k"\ninclude("shared-lib", "svc-one", "svc-two")\n'
      'project(":shared-lib").projectDir = file("libs/shared")\n')
    w(tmp_path, "libs/shared/build.gradle.kts", "")
    w(tmp_path, "libs/shared/src/main/kotlin/L.kt", "class L\n")
    w(tmp_path, "svc-one/build.gradle.kts", "dependencies {\n implementation(projects.sharedLib)\n}\n")
    w(tmp_path, "svc-two/build.gradle.kts",
      'dependencies {\n api(project(":shared-lib"))\n testImplementation(projects.sharedLib)\n}\n')
    w(tmp_path, "svc-one/src/main/kotlin/Main.kt", "fun main(args: Array<String>) {}\n")
    w(tmp_path, "svc-two/src/main/kotlin/Main.kt", "fun main() {}\n")
    r = analisar(tmp_path, "o/r")
    shared = next(m for m in r["modulos"] if m["nome"] == "shared-lib")
    assert shared["dir"] == "libs/shared"
    assert comp(r, "shared-lib")["dependentes_diretos"] == ["svc-one", "svc-two"]
    assert not r["i6"] and r["i7"]


def test_gradle_buildscript_dependencies_ignoradas(tmp_path):
    w(tmp_path, "settings.gradle", "include 'a', 'plug'\n")
    w(tmp_path, "a/build.gradle",
      "buildscript { dependencies { classpath project(':plug') } }\ndependencies { }\n")
    w(tmp_path, "a/src/main/java/App.java", MAIN)
    w(tmp_path, "plug/build.gradle", "")
    w(tmp_path, "plug/src/main/java/L.java", LIB)
    r = analisar(tmp_path, "o/r")
    assert next(m for m in r["modulos"] if m["nome"] == "a")["deps_internas"] == []


# ------------------------------------------------------------------ servico / infra
def test_servico_por_main_dockerfile_compose_e_spring(tmp_path):
    w(tmp_path, "settings.gradle", "include 'lib','s-main','s-spring','s-docker','s-compose','nao-servico'\n")
    w(tmp_path, "lib/build.gradle", "")
    w(tmp_path, "lib/src/main/java/L.java", LIB)
    for n in ("s-main", "s-spring", "s-docker", "s-compose", "nao-servico"):
        w(tmp_path, f"{n}/build.gradle", "dependencies { compile project(':lib') }\n")
    w(tmp_path, "s-main/src/main/java/A.java", MAIN)
    w(tmp_path, "s-spring/src/main/java/A.java", "@SpringBootApplication\nclass A {}\n")
    w(tmp_path, "s-docker/Dockerfile", "FROM x\n")
    w(tmp_path, "s-compose/src/main/java/B.java", LIB)
    w(tmp_path, "nao-servico/src/main/java/B.java", LIB)
    w(tmp_path, "docker-compose.yml",
      "services:\n  one:\n    build: ./s-compose\n  two:\n    image: redis\n")
    r = analisar(tmp_path, "o/r")
    t = tipos(r)
    assert [n for n, x in t.items() if x == "servico"] == ["s-compose", "s-docker", "s-main", "s-spring"] or \
        sorted(n for n, x in t.items() if x == "servico") == ["s-compose", "s-docker", "s-main", "s-spring"]
    assert t["nao-servico"] == "outro"
    ev = {m["nome"]: m["evidencia_servico"] for m in r["modulos"]}
    assert ev["s-main"] == ["main"] and ev["s-spring"] == ["@SpringBootApplication"]
    assert ev["s-docker"] == ["Dockerfile"] and ev["s-compose"] == ["docker-compose"]
    assert comp(r, "lib")["abrangencia_direta"] == 4  # nao-servico nao conta


def test_compose_com_dockerfile_e_contexto_na_raiz(tmp_path):
    w(tmp_path, "settings.gradle", "include 'lib','a','b'\n")
    w(tmp_path, "lib/src/main/java/L.java", LIB)
    for n in "ab":
        w(tmp_path, f"{n}/build.gradle", "dependencies { implementation project(':lib') }\n")
        w(tmp_path, f"{n}/src/main/java/L.java", LIB)
    w(tmp_path, "compose.yaml",
      "services:\n  a:\n    build:\n      context: .\n      dockerfile: a/Dockerfile\n  b:\n    image: acme/b:1.0\n")
    r = analisar(tmp_path, "o/r")
    assert tipos(r)["a"] == "servico" and tipos(r)["b"] == "servico"


def test_infra_excluida_da_contagem(tmp_path):
    G = "g"
    names = ["order-service", "user-service", "pay-service", "eureka-server", "config-server",
             "api-gateway", "hystrix-dashboard"]
    w(tmp_path, "pom.xml", pom("root", G, packaging="pom", modules=names + ["common"]))
    w(tmp_path, "common/pom.xml", pom("common", G))
    w(tmp_path, "common/src/main/java/L.java", LIB)
    for n in names:
        w(tmp_path, f"{n}/pom.xml", pom(n, G, deps=[(G, "common")]))
        w(tmp_path, f"{n}/src/main/java/A.java", "@SpringBootApplication class A {}")
    r = analisar(tmp_path, "o/r")
    t = tipos(r)
    for n in ("eureka-server", "config-server", "api-gateway", "hystrix-dashboard"):
        assert t[n] == "infra"
    assert r["n_servicos"] == 3
    c = comp(r, "common")
    assert c["abrangencia"] == 3 and c["abrangencia_direta"] == 3  # infra nao conta


def test_componente_usado_por_um_unico_servico_nao_conta(tmp_path):
    G = "g"
    w(tmp_path, "pom.xml", pom("root", G, packaging="pom", modules=["a", "b", "c", "own"]))
    w(tmp_path, "own/pom.xml", pom("own", G))
    w(tmp_path, "own/src/main/java/L.java", LIB)
    w(tmp_path, "a/pom.xml", pom("a", G, deps=[(G, "own")]))
    for n in "abc":
        if n != "a":
            w(tmp_path, f"{n}/pom.xml", pom(n, G))
        w(tmp_path, f"{n}/src/main/java/A.java", MAIN)
    r = analisar(tmp_path, "o/r")
    assert r["n_servicos"] == 3 and r["i6"] and not r["i7"]
    assert r["componentes"] == [] and r["componentes_transitivos"] == []
    assert r["proporcao_servicos_dependentes"] == 0.0


def test_cli_grava_json(tmp_path):
    G = "g"
    w(tmp_path / "repo", "pom.xml", pom("solo", G))
    w(tmp_path / "repo", "src/main/java/A.java", MAIN)
    saida = tmp_path / "out" / "x.json"
    assert main([str(tmp_path / "repo"), "o/r", str(saida)]) == 0
    d = json.loads(saida.read_text(encoding="utf-8"))
    assert d["repo"] == "o/r" and d["n_servicos"] == 1 and d["i6"] is False


# ------------------------------------------------------------------ D-EQ-1 (modulo sem codigo)
def _sistema_com_spec(tmp_path, spec_files, lib=True):
    """Servicos a,b,c dependem de 'spec' (arquivos dados) e, opcionalmente, de 'lib' (com codigo)."""
    G = "g"
    w(tmp_path, "pom.xml", pom("root", G, packaging="pom", modules=["a", "b", "c", "spec", "lib"]))
    w(tmp_path, "spec/pom.xml", pom("spec", G))
    for rel, txt in spec_files.items():
        w(tmp_path, f"spec/{rel}", txt)
    w(tmp_path, "lib/pom.xml", pom("lib", G))
    if lib:
        w(tmp_path, "lib/src/main/java/L.java", LIB)
    for n in "abc":
        deps = [(G, "spec")] + ([(G, "lib")] if lib else [])
        w(tmp_path, f"{n}/pom.xml", pom(n, G, deps=deps))
        w(tmp_path, f"{n}/src/main/java/A.java", MAIN)
    return analisar(tmp_path, "o/r")


def test_deq1_modulo_sem_codigo_nao_e_componente(tmp_path):
    r = _sistema_com_spec(tmp_path, {"src/main/resources/api.yaml": "openapi: 3.0.0\n"})
    assert [c["nome"] for c in r["componentes"]] == ["lib"]
    assert [c["nome"] for c in r["modulos_sem_codigo_compartilhados"]] == ["spec"]
    sem = r["modulos_sem_codigo_compartilhados"][0]
    assert sem["abrangencia"] == 3 and sem["dependentes_diretos"] == ["a", "b", "c"]
    assert tipos(r)["spec"] == "outro" and tipos(r)["lib"] == "componente"
    assert r["i7"] and r["proporcao_servicos_dependentes"] == 1.0


def test_deq1_so_modulo_sem_codigo_reprova_i7(tmp_path):
    r = _sistema_com_spec(tmp_path, {"api.yaml": "x: 1\n"}, lib=False)
    # 'lib' sem codigo e sem dependentes diretos; 'spec' sem codigo compartilhado por 3 servicos
    assert r["n_servicos"] == 3 and r["i6"]
    assert r["componentes"] == [] and not r["i7"]
    assert [c["nome"] for c in r["modulos_sem_codigo_compartilhados"]] == ["spec"]
    assert r["proporcao_servicos_dependentes"] == 0.0


def test_deq1_codigo_apenas_em_testes_conta_como_sem_codigo(tmp_path):
    r = _sistema_com_spec(tmp_path, {"src/test/java/T.java": LIB,
                                     "src/integrationTest/java/I.java": LIB}, lib=False)
    assert not r["i7"] and [c["nome"] for c in r["modulos_sem_codigo_compartilhados"]] == ["spec"]


def test_deq1_kotlin_groovy_scala_contam_como_codigo(tmp_path):
    for i, (ext, rel) in enumerate([("kt", "src/main/kotlin/K.kt"), ("groovy", "src/main/groovy/G.groovy"),
                                    ("scala", "src/main/scala/S.scala")]):
        base = tmp_path / ext
        r = _sistema_com_spec(base, {rel: "// codigo\n"}, lib=False)
        assert [c["nome"] for c in r["componentes"]] == ["spec"], ext
        assert r["modulos_sem_codigo_compartilhados"] == [] and r["i7"]


def test_deq1_gradle_modulo_sem_codigo(tmp_path):
    w(tmp_path, "settings.gradle", "include 'a', 'b', 'c', 'spec', 'core'\n")
    w(tmp_path, "spec/build.gradle", "")
    w(tmp_path, "core/build.gradle", "")
    w(tmp_path, "core/src/main/java/C.java", LIB)
    for n in "abc":
        w(tmp_path, f"{n}/build.gradle",
          "dependencies {\n  implementation project(':spec')\n  implementation project(':core')\n}\n")
        w(tmp_path, f"{n}/src/main/java/A.java", MAIN)
    r = analisar(tmp_path, "o/r")
    assert [c["nome"] for c in r["componentes"]] == ["core"]
    assert [c["nome"] for c in r["modulos_sem_codigo_compartilhados"]] == ["spec"]


# ------------------------------------------------------------------ regressao: project('x') { dependencies {} }
def test_gradle_dependencias_em_bloco_project_no_build_raiz(tmp_path):
    """Pravega: tudo no build.gradle da raiz, dependencias dentro de `project('x') { ... }`."""
    w(tmp_path, "settings.gradle", "include 'common', 'shared:util', 'svc-a', 'svc-b', 'svc-c'\n")
    w(tmp_path, "build.gradle", """
allprojects {
    repositories { mavenCentral() }
}
project('common') {
    dependencies { compile group: 'x', name: 'y', version: '1' }
}
project ('shared:util') {
    dependencies {
        compile project(':common')
    }
}
project('svc-a') {
    dependencies {
        compile project(':shared:util')
        compile project(':common')
        testCompile project(path:':common', configuration:'testRuntime')
    }
}
configure(project(':svc-b')) {
    dependencies { implementation project(':common') }
}
project("svc-c") {
    apply plugin: 'application'
    dependencies {
        compile project(':shared:util')
    }
}
""")
    w(tmp_path, "common/src/main/java/C.java", LIB)
    w(tmp_path, "shared/util/src/main/java/U.java", LIB)
    for n in ("svc-a", "svc-b", "svc-c"):
        w(tmp_path, f"{n}/src/main/java/A.java", MAIN)
    r = analisar(tmp_path, "o/r")
    assert r["n_servicos"] == 3 and r["i6"] and r["i7"]
    mods = {m["nome"]: m for m in r["modulos"]}
    assert mods["svc-a"]["deps_internas"] == ["common", "util"]
    assert mods["svc-b"]["deps_internas"] == ["common"]
    assert mods["svc-c"]["deps_internas"] == ["util"]
    assert mods["util"]["deps_internas"] == ["common"]
    assert mods["common"]["deps_internas"] == []
    assert not any(m["deps_internas"] for n, m in mods.items() if m["dir"] == ".")
    c = comp(r, "common")
    assert c["dependentes_diretos"] == ["svc-a", "svc-b"] and c["abrangencia"] == 3
    u = next(x for x in r["componentes"] + r["componentes_transitivos"] if x["nome"] == "util")
    assert u["dependentes_diretos"] == ["svc-a", "svc-c"]


# ------------------------------------------------------------------ regressao: settings aninhado (projecteka)
def test_gradle_settings_aninhado_em_projeto_incluido_nao_duplica_modulos(tmp_path):
    """Cada subprojeto tem um settings.gradle proprio (so rootProject.name): nao e outro build."""
    w(tmp_path, "settings.gradle", "include 'commons'\ninclude 'a'\ninclude 'b'\ninclude 'c'\n")
    w(tmp_path, "build.gradle", "project(':a') {\n  dependencies { implementation project(':commons') }\n}\n")
    w(tmp_path, "commons/build.gradle", "")
    w(tmp_path, "commons/settings.gradle", "rootProject.name = 'commons'")
    w(tmp_path, "commons/src/main/java/C.java", LIB)
    for n in "abc":
        w(tmp_path, f"{n}/settings.gradle", f"rootProject.name = '{n}x'")
        w(tmp_path, f"{n}/build.gradle", "dependencies { implementation project(\":commons\") }\n" if n != "a" else "")
        w(tmp_path, f"{n}/src/main/java/A.java", MAIN)
    r = analisar(tmp_path, "o/r")
    dirs = [m["dir"] for m in r["modulos"]]
    assert len(dirs) == len(set(dirs)), dirs  # nenhum diretorio duplicado
    assert sorted(m["nome"] for m in r["modulos"] if m["tipo"] == "servico") == ["a", "b", "c"]
    assert r["n_servicos"] == 3 and r["i7"]
    assert [c["nome"] for c in r["componentes"]] == ["commons"] and r["componentes"][0]["abrangencia"] == 3
    assert any("settings aninhado" in a for a in r["avisos"])


def test_gradle_builds_independentes_aninhados_continuam_separados(tmp_path):
    """settings.gradle em diretorio NAO incluido por um settings ancestral e outro build (monorepo)."""
    w(tmp_path, "settings.gradle", "include 'a'\n")
    w(tmp_path, "build.gradle", "")
    w(tmp_path, "a/build.gradle", "")
    w(tmp_path, "a/src/main/java/A.java", MAIN)
    w(tmp_path, "outro/settings.gradle", "include 'x', 'y'\n")
    for n in "xy":
        w(tmp_path, f"outro/{n}/build.gradle", "")
        w(tmp_path, f"outro/{n}/src/main/java/A.java", MAIN)
    r = analisar(tmp_path, "o/r")
    assert sorted(m["dir"] for m in r["modulos"] if m["tipo"] == "servico") == ["a", "outro/x", "outro/y"]


# ------------------------------------------------------------------ regressao: modulos de teste (sflpro, baragon, pravega)
def test_modulos_de_teste_nao_sao_servico_nem_componente(tmp_path):
    G = "g"
    nomes = ["order-service", "user-service", "pay-service"]
    teste = ["order-integration-tests", "core-test-toolkit", "SmokeIntegrationTests"]
    w(tmp_path, "pom.xml", pom("root", G, packaging="pom", modules=nomes + teste + ["lib"]))
    w(tmp_path, "lib/pom.xml", pom("lib", G))
    w(tmp_path, "lib/src/main/java/L.java", LIB)
    for n in nomes:
        w(tmp_path, f"{n}/pom.xml", pom(n, G, deps=[(G, "lib"), (G, "core-test-toolkit")]))
        w(tmp_path, f"{n}/src/main/java/A.java", MAIN)
    for n in teste:  # tem main / @SpringBootApplication em src/main, mas e modulo de teste
        w(tmp_path, f"{n}/pom.xml", pom(n, G, deps=[(G, "lib")]))
        w(tmp_path, f"{n}/src/main/java/A.java", MAIN + "@SpringBootApplication class B {}")
    r = analisar(tmp_path, "o/r")
    t = tipos(r)
    assert all(t[n] == "outro" for n in teste)
    assert r["n_servicos"] == 3
    assert [c["nome"] for c in r["componentes"]] == ["lib"]  # core-test-toolkit (3 dependentes) nao conta
    assert next(m for m in r["modulos"] if m["nome"] == "core-test-toolkit")["papel"] == "teste"


def test_modulo_de_teste_por_diretorio_e_servico_normal_com_nome_parecido(tmp_path):
    w(tmp_path, "settings.gradle", "include 'test:integration', 'latest-service', 'contest-service', 'x'\n")
    for d in ("test/integration", "latest-service", "contest-service", "x"):
        w(tmp_path, f"{d}/build.gradle", "")
        w(tmp_path, f"{d}/src/main/java/A.java", MAIN)
    r = analisar(tmp_path, "o/r")
    assert tipos(r)["integration"] == "outro"
    assert tipos(r)["latest-service"] == "servico" and tipos(r)["contest-service"] == "servico"
    assert r["n_servicos"] == 3


# ------------------------------------------------------------------ regressao: Spinnaker (composite build)
def _spinnaker_sintetico(tmp_path):
    """Dois builds incluidos (includeBuild): `lib` (grupo io.x.lib) e `apps`, cujos modulos usam
    `<nome>.gradle` como arquivo de build e dependem de lib por coordenadas; mains em Groovy."""
    w(tmp_path, "settings.gradle", "includeBuild 'lib'\nincludeBuild 'apps'\n")
    w(tmp_path, "lib/settings.gradle", """
rootProject.name = 'lib'
include 'lib-core', 'lib-web', 'lib-bom'
def setBuildFile(project) { project.buildFileName = "${project.name}.gradle" }
rootProject.children.each { setBuildFile(it) }
""")
    w(tmp_path, "lib/build.gradle", 'allprojects {\n  group = "io.x.lib"\n}\n')
    w(tmp_path, "lib/lib-core/lib-core.gradle", "")
    w(tmp_path, "lib/lib-core/src/main/java/C.java", LIB)
    w(tmp_path, "lib/lib-web/lib-web.gradle", 'dependencies {\n  api project(":lib-core")\n}\n')
    w(tmp_path, "lib/lib-web/src/main/java/W.java", LIB)
    w(tmp_path, "lib/lib-bom/lib-bom.gradle", "")  # sem codigo (plataforma)
    w(tmp_path, "apps/settings.gradle", """
rootProject.name = 'apps'
include 'a-web', 'b-web', 'c-web'
def setBuildFile(project) { project.buildFileName = "${project.name}.gradle" }
rootProject.children.each { setBuildFile(it) }
""")
    w(tmp_path, "apps/build.gradle", "")
    for n in ("a", "b", "c"):
        w(tmp_path, f"apps/{n}-web/{n}-web.gradle", """
dependencies {
  implementation platform("io.x.lib:lib-bom")
  implementation "io.x.lib:lib-web"
  implementation("io.x.lib:lib-core:1.0")
  implementation "org.other:lib-core"
  testImplementation "io.x.lib:lib-test"
}
""")
        w(tmp_path, f"apps/{n}-web/src/main/groovy/Main.groovy", "class Main { static void main(String[] args) {} }\n")


def test_gradle_buildfilename_coordenadas_internas_e_main_groovy(tmp_path):
    _spinnaker_sintetico(tmp_path)
    r = analisar(tmp_path, "o/r")
    assert sorted(m["nome"] for m in r["modulos"] if m["tipo"] == "servico") == ["a-web", "b-web", "c-web"]
    assert r["n_servicos"] == 3 and r["i6"] and r["i7"]
    c = {x["nome"]: x for x in r["componentes"]}
    # lib-web e lib-core via coordenadas do grupo declarado (io.x.lib); org.other:lib-core e externo
    assert c["lib-web"]["dependentes_diretos"] == ["a-web", "b-web", "c-web"]
    assert c["lib-core"]["dependentes_diretos"] == ["a-web", "b-web", "c-web"]
    assert c["lib-core"]["abrangencia"] == 3
    # lib-bom: modulo sem codigo compartilhado (D-EQ-1), nao e componente
    assert "lib-bom" not in c
    assert [x["nome"] for x in r["modulos_sem_codigo_compartilhados"]] == ["lib-bom"]
    assert any("includeBuild" in a for a in r["avisos"])


def test_gradle_coordenadas_de_grupo_nao_declarado_sao_externas(tmp_path):
    w(tmp_path, "settings.gradle", "include 'core', 'a', 'b'\n")
    w(tmp_path, "core/build.gradle", "")
    w(tmp_path, "core/src/main/java/C.java", LIB)
    for n in "ab":
        w(tmp_path, f"{n}/build.gradle", 'dependencies { implementation "org.ext:core:1.0" }\n')
        w(tmp_path, f"{n}/src/main/java/A.java", MAIN)
    r = analisar(tmp_path, "o/r")
    assert r["componentes"] == [] and not r["i7"]  # grupo org.ext nao e declarado no repositorio


def test_gradle_include_dinamico_descobre_subprojetos_com_build_file(tmp_path):
    w(tmp_path, "settings.gradle", "include 'a'\ninclude(*gradle.ext.provedores)\n")
    w(tmp_path, "build.gradle", "")
    for n in ("a", "prov-x", "prov-y"):
        w(tmp_path, f"{n}/build.gradle", "")
        w(tmp_path, f"{n}/src/main/java/A.java", LIB)
    w(tmp_path, "svc/build.gradle", "dependencies { implementation project(':prov-x') }\n")
    w(tmp_path, "svc/src/main/java/S.java", MAIN)
    r = analisar(tmp_path, "o/r")
    assert sorted(m["dir"] for m in r["modulos"]) == [".", "a", "prov-x", "prov-y", "svc"]
    assert next(m for m in r["modulos"] if m["nome"] == "svc")["deps_internas"] == ["prov-x"]
    assert any("includes dinamicos" in a for a in r["avisos"])
