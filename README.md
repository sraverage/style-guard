# style-guard

Verificador estatico deterministico em Python puro (zero dependencias externas) para validar diretrizes globais de engenharia e economizar tokens em fluxos com agentes de IA.

## Regras Verificadas

| Codigo | Regra | Escopo | Descricao |
| :--- | :--- | :--- | :--- |
| `SG001` | `bloco-duplicado` | Python, TS, JS, C, C++ | Blocos com >= 5 linhas consecutivas normalizadas duplicadas no mesmo arquivo ou entre arquivos. |
| `SG002` | `excecao-generica` | Python, TS, JS, C, C++ | `except:` nu, `except Exception:`, `except BaseException:`, `catch (...)` ou `catch (e) {}` vazio. |
| `SG003` | `supressao-linter` | Python, TS, JS, C, C++ | `# type: ignore`, `# noqa`, `# pylint: disable`, `# pyright: ignore`, `@ts-ignore`, `@ts-expect-error`, `eslint-disable`, `NOLINT` em comentarios. |
| `SG004` | `parametro-tolerancia` | Python | Parametros `tol`, `eps`, `epsilon`, `atol`, `rtol`, `tolerance`, `tolerancia`, `tolerancia_numerica` ou sufixos `_tol`/`_eps`/`_epsilon`. |
| `SG005` | `assinatura-multilinha` | Python | Cabecalhos `def` / `async def` quebrados em mais de uma linha. |
| `SG006` | `nome-opaco` | Python | Identificadores locais/parametros de 1 letra (exceto `_`) ou abreviacoes opacas (`pi`, `n_x`, `n_y`, `res`, `obj`, `lb`, `ub`, `tmp`, `val`, `idx`, `cnt`, `ret`, `arr`, `buf`), agrupados por escopo com todas as linhas de ocorrencia. |

## Instalacao (Symlinks)

```bash
chmod +x /home/pedro/Repositorios/style-guard/scripts/style_guard.py
ln -sfn /home/pedro/Repositorios/style-guard/scripts/style_guard.py ~/.local/bin/style-guard
ln -sfn /home/pedro/Repositorios/style-guard ~/.gemini/config/skills/style-guard
```

## Uso

```bash
# Verificar apenas linhas alteradas no working tree + untracked
style-guard --diff

# Verificar apenas staging area (ideal para pre-commit)
style-guard --staged

# Verificar arquivos ou diretorios especificos
style-guard src/ tests/

# Saida em JSON
style-guard --diff --format json

# Ignorar uma regra pontualmente
style-guard --ignorar-regra SG001 src/
```

## Configuracao Opcional (`.style-guard.toml`)

```toml
[style-guard]
linhas_minimas_duplicacao = 5
nomes_opacos_proibidos = ["aux", "cfg"]
nomes_permitidos = ["df"]
regras_desabilitadas = []
diretorios_ignorados = ["migrations"]
```

## Testes

```bash
pytest -v tests/test_style_guard.py
```

## GitHub App em Producao (Cloud Run) e Aviso para IAs

Este repositorio alimenta automaticamente o GitHub App `style-guard-sraverage` (instalado em todos os repositorios de `sraverage`), com **auto-fix deterministico** (`SG005` e `[style-guard.renomeacoes_sg006]`) e **deploy automatico** via `.github/workflows/deploy-cloud-run.yml` a cada push na `main`.

Antes de alterar regras ou contratos neste repositorio (humanos ou IAs), leia [AGENTS.md](AGENTS.md).
