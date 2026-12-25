"""Validacao HMAC-SHA256 de webhooks e emissao de JWT RS256 via openssl."""

import base64
import hashlib
import hmac
import json
import os
import subprocess
import tempfile
import time

PREFIXO_ASSINATURA_GITHUB = "sha256="
ATRASO_EMISSAO_JWT_SEGUNDOS = 60
VALIDADE_JWT_SEGUNDOS = 540
TIMEOUT_OPENSSL_SEGUNDOS = 10


def validar_assinatura_webhook(corpo_bytes: bytes, cabecalho_assinatura: str, segredo_webhook: str) -> bool:
    """Valida o header X-Hub-Signature-256 usando comparacao em tempo constante."""
    if not segredo_webhook or not cabecalho_assinatura:
        return False
    if not cabecalho_assinatura.startswith(PREFIXO_ASSINATURA_GITHUB):
        return False

    assinatura_recebida = cabecalho_assinatura[len(PREFIXO_ASSINATURA_GITHUB) :].strip().lower()
    digest_esperado = hmac.new(
        segredo_webhook.encode("utf-8"),
        corpo_bytes,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(assinatura_recebida, digest_esperado)


def _codificar_base64url(dados_bytes: bytes) -> str:
    """Codifica bytes em Base64 URL-safe sem preenchimento '='."""
    return base64.urlsafe_b64encode(dados_bytes).rstrip(b"=").decode("ascii")


def _normalizar_chave_pem(chave_privada_pem: str) -> str:
    """Converte sequencias literais '\\n' vindas de variaveis de ambiente em quebras reais."""
    texto_limpo = chave_privada_pem.strip()
    if "\\n" in texto_limpo and "\n" not in texto_limpo:
        texto_limpo = texto_limpo.replace("\\n", "\n")
    return f"{texto_limpo}\n"


def gerar_jwt_github_app(identificador_app: str, chave_privada_pem: str, instante_atual: int | None = None) -> str:
    """Assina um JWT RS256 para autenticacao de GitHub App usando openssl."""
    agora = int(time.time()) if instante_atual is None else instante_atual
    cabecalho = {"alg": "RS256", "typ": "JWT"}
    carga = {
        "iat": agora - ATRASO_EMISSAO_JWT_SEGUNDOS,
        "exp": agora + VALIDADE_JWT_SEGUNDOS,
        "iss": str(identificador_app),
    }

    cabecalho_b64 = _codificar_base64url(json.dumps(cabecalho, separators=(",", ":")).encode("utf-8"))
    carga_b64 = _codificar_base64url(json.dumps(carga, separators=(",", ":")).encode("utf-8"))
    mensagem_assinatura = f"{cabecalho_b64}.{carga_b64}".encode("ascii")

    descritor_arquivo, caminho_chave = tempfile.mkstemp(prefix="style_guard_key_", suffix=".pem")
    try:
        os.chmod(caminho_chave, 0o600)
        with os.fdopen(descritor_arquivo, "w", encoding="utf-8") as arquivo_chave:
            arquivo_chave.write(_normalizar_chave_pem(chave_privada_pem))

        processo = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", caminho_chave],
            input=mensagem_assinatura,
            capture_output=True,
            timeout=TIMEOUT_OPENSSL_SEGUNDOS,
            check=False,
        )
    finally:
        if os.path.exists(caminho_chave):
            os.remove(caminho_chave)

    if processo.returncode != 0:
        mensagem_erro = processo.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Falha ao assinar JWT com openssl: {mensagem_erro}")

    assinatura_b64 = _codificar_base64url(processo.stdout)
    return f"{cabecalho_b64}.{carga_b64}.{assinatura_b64}"
