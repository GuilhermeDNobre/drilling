# Procedência dos dados brutos

## Amoroso d'Aragona et al. (2024) — 378 projetos

- Artigo: "A Dataset of Microservices-based Open-Source Projects", Amoroso d'Aragona, D.; Bakhtin, A.; Li, X.; Su, R.; Adams, L.; Aponte, E.; Boyle, F.; Boyle, P.; Koerner, R.; Lee, J.; Tian, F.; Wang, Y.; Nyyssölä, J.; Quevedo, E.; Rahaman, S. M.; Abdelfattah, A. S.; Mäntylä, M.; Cerny, T.; Taibi, D.
  MSR '24 (21st International Conference on Mining Software Repositories), Data and Tool Showcase Track, Lisboa, 15-16/04/2024, pp. 504-509. DOI: https://doi.org/10.1145/3643991.3644890 (metadados conferidos no Crossref e no resolvedor doi.org; BibTeX em `aragona2024dataset.bib`).
- Apêndice online: https://github.com/darioamorosodaragona-tuni/Microservices-Dataset (README descreve duas versões: completa e filtrada).
- Arquivo usado (versão filtrada: `Is a Microservices? = Yes`, não arquivados): `aragona2024_filtered_v4.csv`
  - Figshare "Microservices Dataset - Filtered version", versão 4 (09/02/2024), licença CC BY 4.0, DOI 10.6084/m9.figshare.24722232.v4
  - URL da página: https://figshare.com/articles/dataset/Microservices_Dataset_-_Filtered_version/24722232
  - Download: https://ndownloader.figshare.com/files/44488199 (arquivo original "P.U_merged_filtered - Final_merged_only_not_excluded_yes_ms_unarchived_commit_hash v2.0.csv")
  - Baixado em: 2026-11-24
  - md5 (confere com o Figshare): 1d8806ee64742101aa54b56f782159fd
  - sha256: e751b51861616db2f33655310cc44df2eed41a1c7b5c4bef786a4e1b669d09c7
  - Conteúdo: CSV com separador `;`, 378 linhas de dados, 49 colunas (coluna `URL` = URL GitHub; `NumCommits` = commits no World of Code). 378 URLs distintas, todas github.com. Confirma o número de 378 da metodologia.
- Arquivo de referência (versão completa, 1948 linhas: 400 "Yes" + 1536 "Unknow" + outros; inclui arquivados): `aragona2024_complete_v4.csv`
  - Figshare DOI 10.6084/m9.figshare.24722163.v4; download https://ndownloader.figshare.com/files/44488310
  - Baixado em: 2026-11-24
  - md5 (confere): 9953a9fb768fbcbf25d11965fd5fc130
  - sha256: 048c860ae80866be24e834477ea5f634b86f9fa3179ae6f4c0b9058ffa3c7677
  - NÃO é usado na seleção; guardado apenas para auditoria.

## Rahman, Panichella e Taibi (2019) — 20 projetos

- `resultados.csv`, `prescreen.json`, `semente.txt`: copiados de `../microservice_anti_pattern_research/replicacao/pre-triagem` (pré-triagem de 13/11/2026). A coluna `repositorio` de `resultados.csv` é a lista dos 20 repositórios.
- Artigo de origem: "A curated Dataset of Microservices-Based Systems" (arXiv:1909.03249).

## Respostas da API do GitHub

- `api_cache/`: respostas brutas (JSON comprimido com gzip) de todas as chamadas feitas por `src/mineracao/selecao.py`, com data/hora de cada coleta. Permite reexecutar a triagem sem rede (`--so-cache`).
