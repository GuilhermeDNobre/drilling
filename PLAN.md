# Plano de execução da mineração

Fonte de verdade do protocolo: `../microservice_anti_pattern_research/2-textuais/metodologia.tex`
e o diagrama `../microservice_anti_pattern_research/figuras/diagrama-atividade-metodologia.png`.
Nada aqui pode contradizer a metodologia; se algo for ambíguo, registrar em `DECISOES.md`.

Ambiente: `.venv/Scripts/python` (Windows, Python 3.13; pydriller, pandas, scipy, pytest, requests).
API do GitHub: `gh api ...` (autenticado) ou token via `gh auth token`.

## Layout

```
data/raw/            listas de candidatos baixadas (não editar à mão)
data/candidatos.csv  base unificada (I1)
data/funil.csv       funil completo: uma linha por candidato examinado e motivo
data/repos/          clones (gitignored)
data/modulos/<repo>.json   resultado da análise estática
data/commits/<repo>.csv    commits mapeados a módulos
results/             métricas e tabelas finais (CSV + .tex)
src/mineracao/       código
tests/               pytest (repos sintéticos criados em tmp_path)
```

## Esquemas de dados (contratos entre etapas)

`data/modulos/<owner__repo>.json`
```json
{
  "repo": "owner/repo", "commit": "<sha analisado>", "build": "maven|gradle|misto",
  "modulos": [
    {"nome": "order-service", "dir": "order-service", "tipo": "servico|infra|componente|outro",
     "evidencia_servico": ["main", "@SpringBootApplication", "Dockerfile", "docker-compose"],
     "deps_internas": ["common"]}
  ],
  "componentes": [
    {"nome": "common", "dir": "common", "dependentes_diretos": ["a","b"],
     "dependentes_total": ["a","b","c"], "abrangencia": 3, "abrangencia_direta": 2}
  ]
}
```
Regras (metodologia, "Definições Operacionais"):
- Serviço = módulo de build executável (classe com `main`, `@SpringBootApplication`, ou Dockerfile/imagem em docker-compose).
  Infra genérica (config server, discovery/eureka, gateway, admin/dashboard) -> `tipo: infra`, registrada mas não contada como serviço de negócio.
- Componente compartilhado = módulo interno não-serviço declarado como dependência direta
  (`project(':x')` no Gradle; módulo do mesmo reactor no Maven, casando groupId:artifactId) por >= 2 serviços.
  Artefatos externos (Maven Central) ignorados.
- Abrangência = serviços dependentes diretos + transitivos; registrar diretos à parte.
- I6: >= 3 serviços de negócio. I7: >= 1 componente compartilhado.

`data/commits/<owner__repo>.csv`
colunas: `sha, data, autor_email, n_arquivos, servicos (;-sep), componentes (;-sep), outros_modulos (;-sep)`
- PyDriller no ramo padrão, `only_no_merge=True`.
- Cada arquivo -> módulo de build cujo `dir` é o prefixo mais longo do caminho; fora de módulo -> ignorado.
- Usar o mapeamento de módulos do commit analisado (HEAD) para todo o histórico; arquivos renomeados usam `new_path` (ou `old_path` se deletado).

## Métricas (Tabela tab:metricas)
- Abrangência (RQ1, RQ3); proporção de serviços dependentes (RQ1); proporção de sistemas com compartilhamento = aprovados em I7 / examinados na etapa estática (RQ1).
- Jaccard por par de serviços A,B = |commits A∩B| / |commits A∪B| (RQ2).
- Proporção de commits multisserviço = commits com >= 2 serviços / total de commits (RQ2).
- Parcela multisserviço que toca componente = commits multisserviço que alteram componente do qual os serviços envolvidos dependem / commits multisserviço (RQ2).
- Taxa de propagação do componente = commits que alteram o componente e >= 1 serviço dependente / commits que alteram o componente (RQ3).
- Sensibilidade: recalcular sem commits acima do P95 de `n_arquivos` por sistema.

## Análise (Estratégia de Análise)
RQ1 descritiva (mediana, IQR, máx). RQ2 Mann-Whitney U pares com x sem componente em comum, por sistema,
alfa 0,05, Holm por sistema, delta de Cliff; agregado só descritivo. RQ3 Spearman(abrangência, propagação)
e Kruskal-Wallis por classe (técnico/domínio/misto), descritivo se amostra pequena.

## Seleção (etapas)
1. Unir Rahman, Panichella e Taibi (2019) [20 projetos, já em ../microservice_anti_pattern_research/replicacao/pre-triagem]
   + Amoroso d'Aragona et al. (2024) [378 projetos rotulados do World of Code]; dedup por URL normalizada (minúsculas, sem .git).
2. Triagem automática I2–I5, E1–E2 via API (contribuidores com anon=true; commits no ramo padrão).
3. Ordenar por owner/repo em minúsculas, `random.Random(865681335).shuffle(lista)`.
4. Exame sequencial I6/I7 até 8 aprovados ou lista esgotada; registrar tudo em data/funil.csv.

## Semente
865681335 (sorteada em 2026-11-13T22:15:17, ver pre-triagem/semente.txt). Usar também na amostra de 20 commits multisserviço.
