"""Cliente HTTP em Python puro para a API REST do GitHub App."""

import base64
import json
import urllib.error
import urllib.parse
import urllib.request

from github_app.analisador_pr import (
    ResultadoAnalisePullRequest,
    construir_anotacoes_check_run,
    construir_resumo_check_run,
)
from github_app.assinatura import gerar_jwt_github_app

URL_BASE_API_GITHUB = "https://api.github.com"
TIMEOUT_HTTP_SEGUNDOS = 20
LIMITE_ANOTACOES_CHECK_RUN = 50
MAXIMO_ARQUIVOS_PR = 100
MAXIMO_BYTES_CONTEUDO = 512 * 1024
VERSAO_API_GITHUB = "2022-11-28"


class ClienteGitHubApp:
    """Encapsula chamadas autenticadas de um GitHub App via urllib."""

    def __init__(self, identificador_app: str, chave_privada_pem: str, url_base_api: str = URL_BASE_API_GITHUB) -> None:
        self.identificador_app = str(identificador_app)
        self.chave_privada_pem = chave_privada_pem
        self.url_base_api = url_base_api.rstrip("/")

    def _requisitar_json(self, metodo: str, caminho_url: str, token_bearer: str, corpo_json: dict[str, object] | None = None) -> object:
        """Executa requisicao JSON autenticada na API REST do GitHub."""
        url_completa = f"{self.url_base_api}{caminho_url}"
        dados_envio = None
        cabecalhos = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token_bearer}",
            "X-GitHub-Api-Version": VERSAO_API_GITHUB,
            "User-Agent": "style-guard-github-app",
        }
        if corpo_json is not None:
            dados_envio = json.dumps(corpo_json).encode("utf-8")
            cabecalhos["Content-Type"] = "application/json"

        requisicao = urllib.request.Request(url=url_completa, data=dados_envio, headers=cabecalhos, method=metodo)
        with urllib.request.urlopen(requisicao, timeout=TIMEOUT_HTTP_SEGUNDOS) as resposta:
            corpo_resposta = resposta.read().decode("utf-8")
            return json.loads(corpo_resposta) if corpo_resposta else {}

    def obter_token_instalacao(self, identificador_instalacao: int) -> str:
        """Troca o JWT do GitHub App por um token temporario de instalacao."""
        token_jwt = gerar_jwt_github_app(self.identificador_app, self.chave_privada_pem)
        carga = self._requisitar_json(
            metodo="POST",
            caminho_url=f"/app/installations/{identificador_instalacao}/access_tokens",
            token_bearer=token_jwt,
        )
        if not isinstance(carga, dict) or not isinstance(carga.get("token"), str):
            raise RuntimeError("Resposta invalida ao obter token de instalacao do GitHub.")
        return str(carga["token"])

    def listar_arquivos_pull_request(self, repositorio_completo: str, numero_pr: int, token_instalacao: str) -> list[dict[str, object]]:
        """Lista arquivos ativos (nao removidos) e respectivos patches de um PR."""
        arquivos_coletados: list[dict[str, object]] = []
        numero_pagina = 1

        while len(arquivos_coletados) < MAXIMO_ARQUIVOS_PR:
            carga = self._requisitar_json(
                metodo="GET",
                caminho_url=f"/repos/{repositorio_completo}/pulls/{numero_pr}/files?per_page=100&page={numero_pagina}",
                token_bearer=token_instalacao,
            )
            if not isinstance(carga, list) or not carga:
                break

            for item in carga:
                if not isinstance(item, dict):
                    continue
                if item.get("status") == "removed":
                    continue
                arquivos_coletados.append(item)
                if len(arquivos_coletados) >= MAXIMO_ARQUIVOS_PR:
                    break

            if len(carga) < 100:
                break
            numero_pagina += 1

        return arquivos_coletados

    def baixar_arquivo_com_sha(self, repositorio_completo: str, caminho_arquivo: str, referencia_git: str, token_instalacao: str) -> tuple[str, str] | None:
        """Baixa conteudo UTF-8 e SHA do blob de um arquivo em uma ref git especifica."""
        caminho_codificado = urllib.parse.quote(caminho_arquivo, safe="/")
        referencia_codificada = urllib.parse.quote(referencia_git, safe="")
        try:
            carga = self._requisitar_json(
                metodo="GET",
                caminho_url=f"/repos/{repositorio_completo}/contents/{caminho_codificado}?ref={referencia_codificada}",
                token_bearer=token_instalacao,
            )
        except urllib.error.HTTPError as erro_http:
            if erro_http.code == 404:
                return None
            raise

        if not isinstance(carga, dict):
            return None
        tamanho = carga.get("size")
        if isinstance(tamanho, int) and tamanho > MAXIMO_BYTES_CONTEUDO:
            return None
        conteudo_b64 = carga.get("content")
        sha_blob = carga.get("sha")
        if carga.get("encoding") != "base64" or not isinstance(conteudo_b64, str) or not isinstance(sha_blob, str):
            return None
        try:
            bytes_arquivo = base64.b64decode(conteudo_b64)
            return bytes_arquivo.decode("utf-8"), sha_blob
        except (ValueError, UnicodeDecodeError):
            return None

    def baixar_conteudo_arquivo(self, repositorio_completo: str, caminho_arquivo: str, referencia_git: str, token_instalacao: str) -> str | None:
        """Baixa conteudo UTF-8 de um arquivo em uma ref git especifica."""
        resultado = self.baixar_arquivo_com_sha(
            repositorio_completo=repositorio_completo,
            caminho_arquivo=caminho_arquivo,
            referencia_git=referencia_git,
            token_instalacao=token_instalacao,
        )
        return resultado[0] if resultado is not None else None

    def obter_mensagem_commit(self, repositorio_completo: str, commit_sha: str, token_instalacao: str) -> str:
        """Consulta a mensagem completa de um commit para evitar loops de auto-fix."""
        carga = self._requisitar_json(
            metodo="GET",
            caminho_url=f"/repos/{repositorio_completo}/git/commits/{commit_sha}",
            token_bearer=token_instalacao,
        )
        if not isinstance(carga, dict) or not isinstance(carga.get("message"), str):
            return ""
        return str(carga["message"])

    def atualizar_arquivo_branch(self, repositorio_completo: str, caminho_arquivo: str, conteudo_novo: str, sha_blob_atual: str, nome_branch: str, mensagem_commit: str, token_instalacao: str) -> str:
        """Faz commit de um arquivo corrigido diretamente na branch do PR."""
        caminho_codificado = urllib.parse.quote(caminho_arquivo, safe="/")
        conteudo_b64 = base64.b64encode(conteudo_novo.encode("utf-8")).decode("ascii")
        carga = self._requisitar_json(
            metodo="PUT",
            caminho_url=f"/repos/{repositorio_completo}/contents/{caminho_codificado}",
            token_bearer=token_instalacao,
            corpo_json={
                "message": mensagem_commit,
                "content": conteudo_b64,
                "sha": sha_blob_atual,
                "branch": nome_branch,
            },
        )
        commit_info = carga.get("commit") if isinstance(carga, dict) else None
        novo_sha = commit_info.get("sha") if isinstance(commit_info, dict) else None
        if not isinstance(novo_sha, str) or not novo_sha:
            raise RuntimeError("Resposta invalida ao atualizar arquivo na branch do PR.")
        return novo_sha

    def publicar_check_run(self, repositorio_completo: str, commit_sha: str, resultado: ResultadoAnalisePullRequest, token_instalacao: str) -> int:
        """Publica um GitHub Check Run com paginacao de ate 50 anotacoes por chamada."""
        todas_anotacoes = construir_anotacoes_check_run(resultado.violacoes)
        titulo_resumo, texto_resumo = construir_resumo_check_run(resultado)
        conclusao = "success" if not resultado.violacoes else "failure"

        primeiro_lote = todas_anotacoes[:LIMITE_ANOTACOES_CHECK_RUN]
        carga_criacao: dict[str, object] = {
            "name": "style-guard",
            "head_sha": commit_sha,
            "status": "completed",
            "conclusion": conclusao,
            "output": {
                "title": titulo_resumo,
                "summary": texto_resumo,
                "annotations": primeiro_lote,
            },
        }
        resposta_criacao = self._requisitar_json(
            metodo="POST",
            caminho_url=f"/repos/{repositorio_completo}/check-runs",
            token_bearer=token_instalacao,
            corpo_json=carga_criacao,
        )
        if not isinstance(resposta_criacao, dict) or not isinstance(resposta_criacao.get("id"), int):
            raise RuntimeError("Resposta invalida ao criar Check Run no GitHub.")
        identificador_check_run = int(resposta_criacao["id"])

        for deslocamento in range(LIMITE_ANOTACOES_CHECK_RUN, len(todas_anotacoes), LIMITE_ANOTACOES_CHECK_RUN):
            lote_adicional = todas_anotacoes[deslocamento : deslocamento + LIMITE_ANOTACOES_CHECK_RUN]
            self._requisitar_json(
                metodo="PATCH",
                caminho_url=f"/repos/{repositorio_completo}/check-runs/{identificador_check_run}",
                token_bearer=token_instalacao,
                corpo_json={
                    "output": {
                        "title": titulo_resumo,
                        "summary": texto_resumo,
                        "annotations": lote_adicional,
                    }
                },
            )

        return identificador_check_run
