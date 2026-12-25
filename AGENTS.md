# AGENTS.md — Instrucoes Obrigatorias para IAs que Editarem o `style-guard`

> **Aviso critico:** este repositorio alimenta em producao o **GitHub App `style-guard-sraverage`** (`projeto-3-518721`, Cloud Run `us-east1`), instalado em **todos os repositorios atuais e futuros** da conta `sraverage`.

## Como o servico acompanha suas mudancas

1. **Fonte unica das regras:** `scripts/github_app/analisador_pr.py` reutiliza diretamente `scripts/modelos.py`, `scripts/regras_python.py`, `scripts/regras_genericas.py` e `scripts/git_diff.py`. **Nunca duplique** regras dentro de `scripts/github_app/`.
2. **Auto-fix deterministico:** ao adicionar ou alterar uma regra que tenha correcao mecanica 100% segura (sem LLM), atualize `scripts/corretor_deterministico.py` mantendo obrigatoriamente a validacao `ast.parse` antes de aceitar qualquer alteracao.
3. **Configuracao por repositorio (`.style-guard.toml`):** lida em tempo real direto do commit do PR (incluindo `[style-guard.renomeacoes_sg006]` para renomeacoes deterministicas de variaveis locais).
4. **Testes obrigatorios:** antes de concluir qualquer mudanca, execute `pytest -v` (incluindo `test_auto_auditoria_style_guard_sem_violacoes` — zero violacoes `SG001`-`SG006` em todo o repositorio).
5. **Deploy automatico na nuvem:** todo push ou merge na branch `main` dispara `.github/workflows/deploy-cloud-run.yml`, que executa `pytest -v` e publica automaticamente a nova imagem no Artifact Registry + Cloud Run via OIDC (sem chaves estaticas).

## Convencoes obrigatorias neste repositorio

- Zero dependencias externas em Python (apenas biblioteca padrao + `openssl` do sistema para JWT RS256).
- Assinaturas `def` / `async def` em uma unica linha continua (`SG005`).
- Nomes explicitos e descritivos, sem letras isoladas ou abreviacoes opacas (`SG006`).
- Nunca capturar `except:` / `except Exception:` / `except BaseException:` (`SG002`) nem usar comentarios de supressao (`SG003`).
