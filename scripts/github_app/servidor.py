"""Servidor HTTP webhook do GitHub App style-guard para execucao no Cloud Run."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import time
import urllib.error

from corretor_deterministico import aplicar_correcoes_deterministicas
from git_diff import extrair_linhas_alteradas_de_patch
from github_app.analisador_pr import ArquivoPullRequest, analisar_arquivos_pull_request
from github_app.assinatura import validar_assinatura_webhook
from github_app.cliente_github import ClienteGitHubApp
from github_app.metricas_bigquery import RegistroExecucaoPullRequest, registrar_execucao_bigquery
from modelos import ConfiguracaoStyleGuard, NOME_ARQUIVO_CONFIGURACAO, carregar_configuracao_de_toml
from style_guard import arquivo_suportado

ACOES_PR_SUPORTADAS: frozenset[str] = frozenset({"opened", "synchronize", "reopened"})
MAXIMO_BYTES_PAYLOAD = 2 * 1024 * 1024
PORTA_PADRAO = 8080
MARCADOR_COMMIT_AUTOFIX = "[style-guard-autofix]"


@dataclass(frozen=True)
class ConfiguracaoServidor:
    """Configuracao de runtime carregada das variaveis de ambiente do Cloud Run."""

    identificador_app: str
    chave_privada_pem: str
    segredo_webhook: str
    projeto_gcp: str
    dataset_bigquery: str
    tabela_bigquery: str
    porta: int = PORTA_PADRAO
    auto_fix_habilitado: bool = False

    @classmethod
    def carregar_de_ambiente(cls) -> "ConfiguracaoServidor":
        """Carrega configuracao do servidor a partir de os.environ."""
        porta_texto = os.environ.get("PORT", str(PORTA_PADRAO))
        auto_fix_texto = os.environ.get("AUTO_FIX_ENABLED", "false").strip().lower()
        return cls(
            identificador_app=os.environ.get("GITHUB_APP_ID", "").strip(),
            chave_privada_pem=os.environ.get("GITHUB_PRIVATE_KEY", ""),
            segredo_webhook=os.environ.get("GITHUB_WEBHOOK_SECRET", ""),
            projeto_gcp=os.environ.get("GCP_PROJECT_ID", "").strip(),
            dataset_bigquery=os.environ.get("BIGQUERY_DATASET", "").strip(),
            tabela_bigquery=os.environ.get("BIGQUERY_TABLE", "").strip(),
            porta=int(porta_texto),
            auto_fix_habilitado=auto_fix_texto in ("1", "true", "yes", "sim"),
        )


def _carregar_configuracao_do_repositorio(cliente_github: ClienteGitHubApp, repositorio_completo: str, commit_sha: str, token_instalacao: str) -> ConfiguracaoStyleGuard:
    """Carrega .style-guard.toml do commit do PR quando existir."""
    conteudo_toml = cliente_github.baixar_conteudo_arquivo(
        repositorio_completo=repositorio_completo,
        caminho_arquivo=NOME_ARQUIVO_CONFIGURACAO,
        referencia_git=commit_sha,
        token_instalacao=token_instalacao,
    )
    if conteudo_toml is None:
        return ConfiguracaoStyleGuard()
    return carregar_configuracao_de_toml(conteudo_toml, origem_descricao=NOME_ARQUIVO_CONFIGURACAO)


@dataclass(frozen=True)
class _ContextoPullRequest:
    """Metadados normalizados extraidos de um evento pull_request do GitHub."""

    repositorio_completo: str
    numero_pr: int
    commit_sha: str
    identificador_instalacao: int
    acao_pr: str
    nome_branch: str
    mesmo_repositorio: bool


def _extrair_contexto_pull_request(carga_json: dict[str, object]) -> _ContextoPullRequest:
    """Extrai metadados essenciais do pull_request incluindo branch e flag de mesmo repositorio."""
    acao_pr = carga_json.get("action")
    repositorio = carga_json.get("repository")
    pull_request = carga_json.get("pull_request")
    instalacao = carga_json.get("installation")

    if not isinstance(acao_pr, str) or not isinstance(repositorio, dict) or not isinstance(pull_request, dict) or not isinstance(instalacao, dict):
        raise ValueError("Payload pull_request incompleto: faltam campos obrigatorios.")

    repositorio_completo = repositorio.get("full_name")
    numero_pr = pull_request.get("number")
    cabeca_pr = pull_request.get("head")
    identificador_instalacao = instalacao.get("id")
    commit_sha = cabeca_pr.get("sha") if isinstance(cabeca_pr, dict) else None
    nome_branch = cabeca_pr.get("ref") if isinstance(cabeca_pr, dict) else ""
    repo_cabeca = cabeca_pr.get("repo") if isinstance(cabeca_pr, dict) else None
    nome_repo_cabeca = repo_cabeca.get("full_name") if isinstance(repo_cabeca, dict) else None
    mesmo_repositorio = nome_repo_cabeca is None or nome_repo_cabeca == repositorio_completo

    if (
        not isinstance(repositorio_completo, str)
        or not isinstance(numero_pr, int)
        or not isinstance(commit_sha, str)
        or not isinstance(identificador_instalacao, int)
    ):
        raise ValueError("Tipos invalidos nos metadados do Pull Request.")

    return _ContextoPullRequest(
        repositorio_completo=repositorio_completo,
        numero_pr=numero_pr,
        commit_sha=commit_sha,
        identificador_instalacao=identificador_instalacao,
        acao_pr=acao_pr,
        nome_branch=nome_branch if isinstance(nome_branch, str) else "",
        mesmo_repositorio=mesmo_repositorio,
    )


def _tentar_aplicar_autofix(cliente_ativo: ClienteGitHubApp, repositorio_completo: str, commit_sha: str, nome_branch: str, arquivos_para_analise: list[ArquivoPullRequest], shas_blobs: dict[str, str], configuracao_repo: ConfiguracaoStyleGuard, token_instalacao: str) -> tuple[list[ArquivoPullRequest], str, list[str]]:
    """Aplica correcoes deterministicas seguras e commita diretamente na branch do PR."""
    if not nome_branch:
        return arquivos_para_analise, commit_sha, []

    mensagem_head = cliente_ativo.obter_mensagem_commit(repositorio_completo, commit_sha, token_instalacao)
    if MARCADOR_COMMIT_AUTOFIX in mensagem_head:
        return arquivos_para_analise, commit_sha, []

    arquivos_atualizados: list[ArquivoPullRequest] = []
    alteracoes_totais: list[str] = []
    commit_final = commit_sha

    for arquivo_pr in arquivos_para_analise:
        sha_blob = shas_blobs.get(arquivo_pr.caminho_relativo)
        if sha_blob is None:
            arquivos_atualizados.append(arquivo_pr)
            continue

        linhas_alteradas = (
            extrair_linhas_alteradas_de_patch(arquivo_pr.texto_patch)
            if arquivo_pr.texto_patch is not None
            else None
        )
        correcao = aplicar_correcoes_deterministicas(
            caminho_arquivo=Path(arquivo_pr.caminho_relativo),
            conteudo_fonte=arquivo_pr.conteudo_fonte,
            linhas_alteradas=linhas_alteradas,
            configuracao=configuracao_repo,
        )
        if not correcao.alteracoes_aplicadas:
            arquivos_atualizados.append(arquivo_pr)
            continue

        resumo_mudancas = "; ".join(correcao.alteracoes_aplicadas)
        mensagem_commit = f"style: corrige violacoes deterministicas {MARCADOR_COMMIT_AUTOFIX}\n\n{resumo_mudancas}"
        try:
            commit_final = cliente_ativo.atualizar_arquivo_branch(
                repositorio_completo=repositorio_completo,
                caminho_arquivo=arquivo_pr.caminho_relativo,
                conteudo_novo=correcao.codigo_corrigido,
                sha_blob_atual=sha_blob,
                nome_branch=nome_branch,
                mensagem_commit=mensagem_commit,
                token_instalacao=token_instalacao,
            )
        except urllib.error.HTTPError as erro_http:
            if erro_http.code in (403, 409, 422):
                print(f"style-guard-app aviso: auto-fix nao commitado em {arquivo_pr.caminho_relativo} (HTTP {erro_http.code})", file=sys.stderr)
                arquivos_atualizados.append(arquivo_pr)
                continue
            raise

        alteracoes_totais.extend(f"{arquivo_pr.caminho_relativo}: {descricao}" for descricao in correcao.alteracoes_aplicadas)
        arquivos_atualizados.append(
            ArquivoPullRequest(
                caminho_relativo=arquivo_pr.caminho_relativo,
                conteudo_fonte=correcao.codigo_corrigido,
                texto_patch=None,
            )
        )

    return arquivos_atualizados, commit_final, alteracoes_totais


def processar_evento_webhook(evento_github: str, carga_json: dict[str, object], configuracao_servidor: ConfiguracaoServidor, cliente_github: ClienteGitHubApp | None = None, registrador_metricas: Callable[[RegistroExecucaoPullRequest], bool] | None = None) -> tuple[int, dict[str, object]]:
    """Orquestra validacao, analise do PR, auto-fix deterministico, Check Run e metrica no BigQuery."""
    if evento_github == "ping":
        return 200, {"status": "pong"}

    acao_bruta = carga_json.get("action")
    if evento_github != "pull_request" or acao_bruta not in ACOES_PR_SUPORTADAS:
        return 202, {"status": "ignorado", "evento": evento_github, "acao": acao_bruta}

    contexto = _extrair_contexto_pull_request(carga_json)
    repositorio_completo = contexto.repositorio_completo
    numero_pr = contexto.numero_pr
    commit_sha = contexto.commit_sha
    identificador_instalacao = contexto.identificador_instalacao
    acao_pr = contexto.acao_pr
    nome_branch = contexto.nome_branch
    mesmo_repositorio = contexto.mesmo_repositorio
    instante_inicio = time.monotonic()

    cliente_ativo = cliente_github or ClienteGitHubApp(
        identificador_app=configuracao_servidor.identificador_app,
        chave_privada_pem=configuracao_servidor.chave_privada_pem,
    )
    token_instalacao = cliente_ativo.obter_token_instalacao(identificador_instalacao)
    configuracao_repo = _carregar_configuracao_do_repositorio(
        cliente_github=cliente_ativo,
        repositorio_completo=repositorio_completo,
        commit_sha=commit_sha,
        token_instalacao=token_instalacao,
    )

    arquivos_listados = cliente_ativo.listar_arquivos_pull_request(
        repositorio_completo=repositorio_completo,
        numero_pr=numero_pr,
        token_instalacao=token_instalacao,
    )
    arquivos_para_analise: list[ArquivoPullRequest] = []
    shas_blobs: dict[str, str] = {}
    for item_arquivo in arquivos_listados:
        caminho_arquivo = item_arquivo.get("filename")
        if not isinstance(caminho_arquivo, str):
            continue
        if not arquivo_suportado(Path(caminho_arquivo), configuracao_repo):
            continue
        par_arquivo = cliente_ativo.baixar_arquivo_com_sha(
            repositorio_completo=repositorio_completo,
            caminho_arquivo=caminho_arquivo,
            referencia_git=commit_sha,
            token_instalacao=token_instalacao,
        )
        if par_arquivo is None:
            continue
        conteudo_fonte, sha_blob = par_arquivo
        shas_blobs[caminho_arquivo] = sha_blob
        texto_patch = item_arquivo.get("patch")
        arquivos_para_analise.append(
            ArquivoPullRequest(
                caminho_relativo=caminho_arquivo,
                conteudo_fonte=conteudo_fonte,
                texto_patch=texto_patch if isinstance(texto_patch, str) else None,
            )
        )

    resultado_analise = analisar_arquivos_pull_request(arquivos_para_analise, configuracao_repo)
    correcoes_aplicadas: list[str] = []
    commit_final = commit_sha

    if configuracao_servidor.auto_fix_habilitado and mesmo_repositorio and resultado_analise.violacoes:
        arquivos_corrigidos, commit_final, correcoes_aplicadas = _tentar_aplicar_autofix(
            cliente_ativo=cliente_ativo,
            repositorio_completo=repositorio_completo,
            commit_sha=commit_sha,
            nome_branch=nome_branch,
            arquivos_para_analise=arquivos_para_analise,
            shas_blobs=shas_blobs,
            configuracao_repo=configuracao_repo,
            token_instalacao=token_instalacao,
        )
        if correcoes_aplicadas:
            resultado_analise = analisar_arquivos_pull_request(arquivos_corrigidos, configuracao_repo)

    identificador_check_run = cliente_ativo.publicar_check_run(
        repositorio_completo=repositorio_completo,
        commit_sha=commit_final,
        resultado=resultado_analise,
        token_instalacao=token_instalacao,
    )
    duracao_ms = int((time.monotonic() - instante_inicio) * 1000)
    conclusao = "success" if not resultado_analise.violacoes else "failure"

    registro_metrica = RegistroExecucaoPullRequest(
        timestamp_utc=datetime.now(timezone.utc).isoformat(),
        repositorio=repositorio_completo,
        numero_pr=numero_pr,
        commit_sha=commit_final,
        acao_pr=acao_pr,
        arquivos_analisados=resultado_analise.arquivos_analisados,
        total_violacoes=len(resultado_analise.violacoes),
        contagem_por_regra_json=json.dumps(resultado_analise.contagem_por_regra, sort_keys=True),
        duracao_ms=duracao_ms,
        conclusao=conclusao,
    )
    if registrador_metricas is not None:
        registrador_metricas(registro_metrica)
    else:
        registrar_execucao_bigquery(
            projeto_gcp=configuracao_servidor.projeto_gcp,
            dataset_bigquery=configuracao_servidor.dataset_bigquery,
            tabela_bigquery=configuracao_servidor.tabela_bigquery,
            registro=registro_metrica,
        )

    return 200, {
        "status": "analisado",
        "repositorio": repositorio_completo,
        "numero_pr": numero_pr,
        "check_run_id": identificador_check_run,
        "arquivos_analisados": resultado_analise.arquivos_analisados,
        "total_violacoes": len(resultado_analise.violacoes),
        "correcoes_aplicadas": correcoes_aplicadas,
        "conclusao": conclusao,
        "duracao_ms": duracao_ms,
    }


def _enviar_resposta_json(manipulador: BaseHTTPRequestHandler, codigo_status: int, carga: dict[str, object]) -> None:
    """Serializa e envia resposta HTTP JSON UTF-8."""
    corpo_bytes = json.dumps(carga, ensure_ascii=False).encode("utf-8")
    manipulador.send_response(codigo_status)
    manipulador.send_header("Content-Type", "application/json; charset=utf-8")
    manipulador.send_header("Content-Length", str(len(corpo_bytes)))
    manipulador.end_headers()
    manipulador.wfile.write(corpo_bytes)


def criar_classe_manipulador(configuracao_servidor: ConfiguracaoServidor) -> type[BaseHTTPRequestHandler]:
    """Cria a classe de handler HTTP vinculada a uma configuracao imutavel."""

    class ManipuladorWebhookStyleGuard(BaseHTTPRequestHandler):
        """Atende endpoints /healthz e /webhook do GitHub App."""

        def do_GET(self) -> None:
            """Responde ao health check (/health no Cloud Run ou /healthz local)."""
            if self.path in ("/health", "/healthz"):
                _enviar_resposta_json(self, 200, {"status": "ok", "servico": "style-guard-github-app"})
                return
            _enviar_resposta_json(self, 404, {"erro": "rota nao encontrada"})

        def do_POST(self) -> None:
            """Recebe, autentica via HMAC e processa webhooks do GitHub."""
            if self.path != "/webhook":
                _enviar_resposta_json(self, 404, {"erro": "rota nao encontrada"})
                return

            tamanho_texto = self.headers.get("Content-Length", "0")
            try:
                tamanho_corpo = int(tamanho_texto)
            except ValueError:
                _enviar_resposta_json(self, 400, {"erro": "cabecalho Content-Length invalido"})
                return

            if tamanho_corpo < 0 or tamanho_corpo > MAXIMO_BYTES_PAYLOAD:
                _enviar_resposta_json(self, 413, {"erro": "payload excede o limite permitido"})
                return

            corpo_bytes = self.rfile.read(tamanho_corpo)
            assinatura_recebida = self.headers.get("X-Hub-Signature-256", "")
            if not validar_assinatura_webhook(corpo_bytes, assinatura_recebida, configuracao_servidor.segredo_webhook):
                _enviar_resposta_json(self, 401, {"erro": "assinatura webhook invalida"})
                return

            try:
                carga_json = json.loads(corpo_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                _enviar_resposta_json(self, 400, {"erro": "corpo JSON invalido"})
                return

            if not isinstance(carga_json, dict):
                _enviar_resposta_json(self, 400, {"erro": "payload JSON deve ser um objeto"})
                return

            evento_github = self.headers.get("X-GitHub-Event", "")
            try:
                codigo_status, resposta = processar_evento_webhook(
                    evento_github=evento_github,
                    carga_json=carga_json,
                    configuracao_servidor=configuracao_servidor,
                )
            except ValueError as erro_validacao:
                _enviar_resposta_json(self, 400, {"erro": str(erro_validacao)})
                return
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, RuntimeError, OSError) as erro_integracao:
                print(f"style-guard-app erro: {erro_integracao}", file=sys.stderr)
                _enviar_resposta_json(self, 502, {"erro": "falha ao processar integracao com o GitHub"})
                return

            _enviar_resposta_json(self, codigo_status, resposta)

        def log_message(self, formato: str, *argumentos: object) -> None:
            """Emite logs concisos em stderr sem vazar dados sensiveis."""
            print(f"http: {formato % argumentos}", file=sys.stderr)

    return ManipuladorWebhookStyleGuard


def executar_servidor() -> None:
    """Inicializa e mantem o servidor HTTP em execucao."""
    configuracao_servidor = ConfiguracaoServidor.carregar_de_ambiente()
    servidor = ThreadingHTTPServer(("0.0.0.0", configuracao_servidor.porta), criar_classe_manipulador(configuracao_servidor))
    print(f"style-guard-github-app escutando em 0.0.0.0:{configuracao_servidor.porta}", file=sys.stderr)
    servidor.serve_forever()


if __name__ == "__main__":
    executar_servidor()
