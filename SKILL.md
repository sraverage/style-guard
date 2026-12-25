---
name: style-guard
description: Verificador estatico deterministico das diretrizes globais de engenharia (SG001-SG006). Use antes de concluir edicoes de codigo ou ao revisar diffs para economizar tokens e corrigir violacoes em lote.
---

# `style-guard` — Auditoria Deterministica de Diretrizes

**Repositorio (Source of Truth):** `/home/pedro/Repositorios/style-guard` (`https://github.com/sraverage/style-guard`).

Antes de revisar codigo manualmente para checar estilo, nomenclatura, assinaturas ou duplicacoes, execute o binario deterministico via `run_command` (gasta **0 tokens de leitura de arquivo**):

```bash
style-guard --diff
```

Para arquivos especificos ou auditoria de um diretorio inteiro:

```bash
style-guard caminho/arquivo.py src/
```

Para saida estruturada consumivel por scripts ou workflows:

```bash
style-guard --diff --format json
```

## Fluxo de Correcao Eficiente (Economia de Tokens)

1. Rode `style-guard --diff` (ou `style-guard <arquivos>`).
2. Se retornar codigo `0`, todas as regras estaticas passaram — nao gaste tokens lendo arquivos para conferir estilo.
3. Se retornar codigo `1`, corrija em lote usando exatamente as coordenadas retornadas:
   - **`SG001` (`bloco-duplicado`):** extrair helper ou parametrizar a funcao indicada na referencia `duplica <arquivo>:L<ini>-L<fim>`.
   - **`SG002` (`excecao-generica`):** substituir `except:` / `except Exception:` / `catch (...)` / `catch (...) {}` por excecoes especificas ou propagacao.
   - **`SG003` (`supressao-linter`):** remover `# type: ignore`, `# noqa`, `@ts-ignore`, `eslint-disable`, `NOLINT` corrigindo a causa na origem.
   - **`SG004` (`parametro-tolerancia`):** remover `tol`/`eps`/tolerancia da assinatura e usar constante global do modulo.
   - **`SG005` (`assinatura-multilinha`):** compactar o cabecalho `def ... -> ...:` na faixa `L<ini>-L<fim>` em uma unica linha continua.
   - **`SG006` (`nome-opaco`):** usar a lista `ocorrencias nas linhas [...]` no escopo informado para renomear **todas as ocorrencias de uma vez** via `edit_file` (sem precisar procurar manualmente pelo arquivo).
4. Re-execute `style-guard --diff` ate obter codigo de saida `0`.

## Codigos de Saida

- `0`: nenhuma violacao encontrada.
- `1`: uma ou mais violacoes detectadas.
- `2`: erro de argumento, caminho inexistente ou repositorio git invalido.

## Manutencao de Regras (Aviso para IAs)

Este repositorio tambem alimenta o GitHub App em producao no Cloud Run (auto-deploy a cada push na `main`). Ao alterar regras ou adicionar auto-correcoes deterministicas, consulte `AGENTS.md` na raiz do repositorio e garanta `pytest -v` verde antes do merge.
