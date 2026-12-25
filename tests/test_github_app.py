"""Testes unitarios e de integracao local para o GitHub App do style-guard."""

import base64
import hashlib
import hmac
import json
from pathlib import Path
import subprocess
import sys
import threading
import urllib.error
import urllib.request

import pytest

RAIZ_PROJETO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ_PROJETO / "scripts"))

from corretor_deterministico import aplicar_correcoes_deterministicas, corrigir_assinaturas_multilinha, corrigir_nomes_locais_mapeados
from git_diff import extrair_linhas_alteradas_de_patch
from github_app.analisador_pr import ArquivoPullRequest, analisar_arquivos_pull_request
from github_app.assinatura import gerar_jwt_github_app, validar_assinatura_webhook
from github_app.cliente_github import ClienteGitHubApp, LIMITE_ANOTACOES_CHECK_RUN
from github_app.metricas_bigquery import RegistroExecucaoPullRequest
from github_app.servidor import ConfiguracaoServidor, MARCADOR_COMMIT_AUTOFIX, criar_classe_manipulador, processar_evento_webhook
from modelos import ConfiguracaoStyleGuard, ViolacaoEstilo, carregar_configuracao_de_toml


def _criar_configuracao_teste() -> ConfiguracaoServidor:
    """Constroi uma configuracao de servidor sintetica para testes."""
    return ConfiguracaoServidor(
        identificador_app="123456",
        chave_privada_pem="CHAVE_FAKE",
        segredo_webhook="segredo-de-teste",
        projeto_gcp="projeto-teste",
        dataset_bigquery="dataset_teste",
        tabela_bigquery="execucoes_pr",
        porta=0,
    )


def _assinar_corpo_teste(corpo_bytes: bytes, segredo: str) -> str:
    """Calcula header X-Hub-Signature-256 valido para um payload de teste."""
    resumo_hmac = hmac.new(segredo.encode("utf-8"), corpo_bytes, hashlib.sha256).hexdigest()
    return f"sha256={resumo_hmac}"


def test_validar_assinatura_webhook() -> None:
    corpo = b'{"action":"opened"}'
    assinatura_valida = _assinar_corpo_teste(corpo, "segredo-forte")
    assert validar_assinatura_webhook(corpo, assinatura_valida, "segredo-forte") is True
    assert validar_assinatura_webhook(corpo, assinatura_valida, "outro-segredo") is False
    assert validar_assinatura_webhook(corpo, "sha1=invalido", "segredo-forte") is False
    assert validar_assinatura_webhook(corpo, "", "segredo-forte") is False


def test_gerar_jwt_github_app_assinado_com_openssl(tmp_path: Path) -> None:
    caminho_privada = tmp_path / "privada.pem"
    caminho_publica = tmp_path / "publica.pem"
    subprocess.run(
        ["openssl", "genrsa", "-out", str(caminho_privada), "2048"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "rsa", "-in", str(caminho_privada), "-pubout", "-out", str(caminho_publica)],
        check=True,
        capture_output=True,
    )

    chave_pem_linha_unica = caminho_privada.read_text(encoding="utf-8").replace("\n", "\\n")
    token_jwt = gerar_jwt_github_app("998877", chave_pem_linha_unica, instante_atual=1_700_000_000)
    partes = token_jwt.split(".")
    assert len(partes) == 3

    cabecalho_json = json.loads(base64.urlsafe_b64decode(partes[0] + "==").decode("utf-8"))
    carga_json = json.loads(base64.urlsafe_b64decode(partes[1] + "==").decode("utf-8"))
    assert cabecalho_json == {"alg": "RS256", "typ": "JWT"}
    assert carga_json["iss"] == "998877"
    assert carga_json["iat"] == 1_699_999_940
    assert carga_json["exp"] == 1_700_000_540

    caminho_assinatura = tmp_path / "assinatura.bin"
    caminho_assinatura.write_bytes(base64.urlsafe_b64decode(partes[2] + "==="))
    verificacao = subprocess.run(
        ["openssl", "dgst", "-sha256", "-verify", str(caminho_publica), "-signature", str(caminho_assinatura)],
        input=f"{partes[0]}.{partes[1]}".encode("ascii"),
        capture_output=True,
        check=False,
    )
    assert verificacao.returncode == 0


def test_extrair_linhas_alteradas_de_patch() -> None:
    patch = "\n".join(
        [
            "@@ -10,4 +10,5 @@ def exemplo():",
            " linha_contexto_1",
            "-linha_removida",
            "+linha_nova_1",
            "+linha_nova_2",
            " linha_contexto_2",
            "@@ -30,2 +31,3 @@",
            " outro_contexto",
            "+linha_nova_3",
        ]
    )
    assert extrair_linhas_alteradas_de_patch(patch) == {11, 12, 32}


def test_analisar_arquivos_pr_filtra_linhas_e_aplica_toml() -> None:
    codigo_python = "\n".join(
        [
            "def funcao_legada(tol: float) -> float:",
            "    return tol",
            "",
            "def funcao_nova(valor_entrada: int) -> int:",
            "    tmp = valor_entrada + 1",
            "    return tmp",
        ]
    )
    patch_apenas_nova = "\n".join(
        [
            "@@ -4,3 +4,3 @@",
            " def funcao_nova(valor_entrada: int) -> int:",
            "-    return valor_entrada",
            "+    tmp = valor_entrada + 1",
            "+    return tmp",
        ]
    )
    resultado_padrao = analisar_arquivos_pull_request(
        [
            ArquivoPullRequest(caminho_relativo="src/modulo.py", conteudo_fonte=codigo_python, texto_patch=patch_apenas_nova),
            ArquivoPullRequest(caminho_relativo="README.md", conteudo_fonte="# titulo", texto_patch="@@ -1 +1 @@\n+# titulo"),
        ],
        ConfiguracaoStyleGuard(),
    )
    assert resultado_padrao.arquivos_analisados == 1
    assert [violacao.codigo_regra for violacao in resultado_padrao.violacoes] == ["SG006"]
    assert resultado_padrao.violacoes[0].identificador == "tmp"

    config_personalizada = carregar_configuracao_de_toml('[style-guard]\nnomes_permitidos = ["tmp"]\n')
    resultado_permitido = analisar_arquivos_pull_request(
        [ArquivoPullRequest(caminho_relativo="src/modulo.py", conteudo_fonte=codigo_python, texto_patch=patch_apenas_nova)],
        config_personalizada,
    )
    assert resultado_permitido.violacoes == []


def test_publicar_check_run_pagina_acima_de_50_anotacoes() -> None:
    chamadas_registradas: list[tuple[str, str, dict[str, object] | None]] = []

    class ClienteStub(ClienteGitHubApp):
        def _requisitar_json(self, metodo: str, caminho_url: str, token_bearer: str, corpo_json: dict[str, object] | None = None) -> object:
            chamadas_registradas.append((metodo, caminho_url, corpo_json))
            return {"id": 4242}

    violacoes = [
        ViolacaoEstilo(
            caminho_arquivo="src/app.py",
            linha=numero_linha,
            coluna=1,
            codigo_regra="SG002",
            nome_regra="excecao-generica",
            mensagem=f"erro {numero_linha}",
            dica_correcao="corrigir",
        )
        for numero_linha in range(1, LIMITE_ANOTACOES_CHECK_RUN + 16)
    ]
    from github_app.analisador_pr import ResultadoAnalisePullRequest

    resultado = ResultadoAnalisePullRequest(
        arquivos_analisados=1,
        violacoes=violacoes,
        contagem_por_regra={"SG002": len(violacoes)},
    )
    cliente = ClienteStub(identificador_app="1", chave_privada_pem="fake")
    identificador = cliente.publicar_check_run("sraverage/repo", "abc123", resultado, "tok_instalacao")
    assert identificador == 4242
    assert len(chamadas_registradas) == 2
    assert chamadas_registradas[0][0] == "POST"
    assert chamadas_registradas[1][0] == "PATCH"
    assert chamadas_registradas[1][1] == "/repos/sraverage/repo/check-runs/4242"

    saida_post = chamadas_registradas[0][2]["output"] if chamadas_registradas[0][2] is not None else {}
    saida_patch = chamadas_registradas[1][2]["output"] if chamadas_registradas[1][2] is not None else {}
    assert isinstance(saida_post, dict) and isinstance(saida_patch, dict)
    assert len(saida_post["annotations"]) == LIMITE_ANOTACOES_CHECK_RUN
    assert len(saida_patch["annotations"]) == 15


def test_processar_evento_webhook_com_cliente_fake() -> None:
    metricas_capturadas: list[RegistroExecucaoPullRequest] = []

    class ClienteFake:
        def obter_token_instalacao(self, identificador_instalacao: int) -> str:
            assert identificador_instalacao == 77
            return "token-fake"

        def baixar_conteudo_arquivo(self, repositorio_completo: str, caminho_arquivo: str, referencia_git: str, token_instalacao: str) -> str | None:
            if caminho_arquivo == ".style-guard.toml":
                return None
            return "def exemplo(res: int) -> int:\n    return res\n"

        def baixar_arquivo_com_sha(self, repositorio_completo: str, caminho_arquivo: str, referencia_git: str, token_instalacao: str) -> tuple[str, str] | None:
            conteudo = self.baixar_conteudo_arquivo(repositorio_completo, caminho_arquivo, referencia_git, token_instalacao)
            return (conteudo, "blob-sha-1") if conteudo is not None else None

        def listar_arquivos_pull_request(self, repositorio_completo: str, numero_pr: int, token_instalacao: str) -> list[dict[str, object]]:
            return [{"filename": "servico.py", "patch": "@@ -1,2 +1,2 @@\n+def exemplo(res: int) -> int:\n+    return res"}]

        def publicar_check_run(self, repositorio_completo: str, commit_sha: str, resultado: object, token_instalacao: str) -> int:
            return 9001

    config = _criar_configuracao_teste()
    status_ping, resposta_ping = processar_evento_webhook("ping", {}, config)
    assert status_ping == 200 and resposta_ping["status"] == "pong"

    status_ignorado, resposta_ignorado = processar_evento_webhook("pull_request", {"action": "closed"}, config)
    assert status_ignorado == 202 and resposta_ignorado["status"] == "ignorado"

    carga_pr = {
        "action": "opened",
        "repository": {"full_name": "sraverage/style-guard"},
        "pull_request": {"number": 12, "head": {"sha": "deadbeef"}},
        "installation": {"id": 77},
    }
    status_pr, resposta_pr = processar_evento_webhook(
        evento_github="pull_request",
        carga_json=carga_pr,
        configuracao_servidor=config,
        cliente_github=ClienteFake(),
        registrador_metricas=lambda registro: (metricas_capturadas.append(registro), True)[1],
    )
    assert status_pr == 200
    assert resposta_pr["check_run_id"] == 9001
    assert resposta_pr["total_violacoes"] == 1
    assert resposta_pr["conclusao"] == "failure"
    assert len(metricas_capturadas) == 1
    assert metricas_capturadas[0].numero_pr == 12
    assert metricas_capturadas[0].contagem_por_regra_json == '{"SG006": 1}'


def test_servidor_http_healthz_e_webhook_hmac() -> None:
    from http.server import ThreadingHTTPServer

    config = _criar_configuracao_teste()
    servidor = ThreadingHTTPServer(("127.0.0.1", 0), criar_classe_manipulador(config))
    porta_local = servidor.server_address[1]
    thread_servidor = threading.Thread(target=servidor.serve_forever, daemon=True)
    thread_servidor.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{porta_local}/health", timeout=5) as resposta_health:
            assert resposta_health.status == 200
            dados_health = json.loads(resposta_health.read().decode("utf-8"))
            assert dados_health["status"] == "ok"

        corpo_invalido = b'{"zen":"teste"}'
        req_invalida = urllib.request.Request(
            url=f"http://127.0.0.1:{porta_local}/webhook",
            data=corpo_invalido,
            headers={"Content-Type": "application/json", "X-GitHub-Event": "ping"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as erro_capturado:
            urllib.request.urlopen(req_invalida, timeout=5)
        assert erro_capturado.value.code == 401

        req_valida = urllib.request.Request(
            url=f"http://127.0.0.1:{porta_local}/webhook",
            data=corpo_invalido,
            headers={
                "Content-Type": "application/json",
                "X-GitHub-Event": "ping",
                "X-Hub-Signature-256": _assinar_corpo_teste(corpo_invalido, config.segredo_webhook),
            },
            method="POST",
        )
        with urllib.request.urlopen(req_valida, timeout=5) as resposta_ping:
            assert resposta_ping.status == 200
            dados_ping = json.loads(resposta_ping.read().decode("utf-8"))
            assert dados_ping["status"] == "pong"
    finally:
        servidor.shutdown()
        servidor.server_close()
        thread_servidor.join(timeout=5)


def test_corrigir_assinaturas_multilinha_e_preservar_comentario() -> None:
    codigo = "\n".join(
        [
            "def somar(",
            "    valor_a: int,",
            "    valor_b: int,",
            ") -> int:",
            "    return valor_a + valor_b",
            "",
            "async def buscar(",
            "    identificador: str,",
            ") -> str:",
            "    return identificador",
            "",
            "def com_comentario(",
            "    parametro: int,  # manter comentario",
            ") -> int:",
            "    return parametro",
        ]
    )
    corrigido, alteracoes = corrigir_assinaturas_multilinha(codigo, linhas_alteradas={1, 7, 12})
    assert "def somar(valor_a: int, valor_b: int) -> int:" in corrigido
    assert "async def buscar(identificador: str) -> str:" in corrigido
    assert "parametro: int,  # manter comentario" in corrigido
    assert len(alteracoes) == 2


def test_corrigir_nomes_locais_mapeados_respeita_parametros_e_colisoes() -> None:
    codigo = "\n".join(
        [
            "class Exemplo:",
            "    def calcular(self, res: int) -> int:",
            "        tmp = res + 1",
            "        idx = 2",
            "        indice = 3",
            "        self.tmp = tmp",
            "        return tmp + idx + indice",
        ]
    )
    config = carregar_configuracao_de_toml(
        "\n".join(
            [
                "[style-guard.renomeacoes_sg006]",
                'res = "resultado"',
                'tmp = "valor_temporario"',
                'idx = "indice"',
            ]
        )
    )
    resultado = aplicar_correcoes_deterministicas(Path("exemplo.py"), codigo, linhas_alteradas={3, 4}, configuracao=config)
    assert "def calcular(self, res: int) -> int:" in resultado.codigo_corrigido
    assert "valor_temporario = res + 1" in resultado.codigo_corrigido
    assert "self.tmp = valor_temporario" in resultado.codigo_corrigido
    assert "idx = 2" in resultado.codigo_corrigido
    assert any("valor_temporario" in item for item in resultado.alteracoes_aplicadas)


def test_webhook_autofix_commita_evita_loop_e_ignora_fork() -> None:
    commits_criados: list[tuple[str, str, str, str]] = []

    class ClienteAutoFixFake:
        def __init__(self, mensagem_head: str) -> None:
            self.mensagem_head = mensagem_head

        def obter_token_instalacao(self, identificador_instalacao: int) -> str:
            return "token-fake"

        def baixar_conteudo_arquivo(self, repositorio_completo: str, caminho_arquivo: str, referencia_git: str, token_instalacao: str) -> str | None:
            return None

        def listar_arquivos_pull_request(self, repositorio_completo: str, numero_pr: int, token_instalacao: str) -> list[dict[str, object]]:
            return [
                {
                    "filename": "modulo.py",
                    "patch": "@@ -1,4 +1,4 @@\n+def exemplo(\n+    entrada: int,\n+) -> int:\n+    return entrada",
                }
            ]

        def baixar_arquivo_com_sha(self, repositorio_completo: str, caminho_arquivo: str, referencia_git: str, token_instalacao: str) -> tuple[str, str] | None:
            return ("def exemplo(\n    entrada: int,\n) -> int:\n    return entrada\n", "sha-blob-original")

        def obter_mensagem_commit(self, repositorio_completo: str, commit_sha: str, token_instalacao: str) -> str:
            return self.mensagem_head

        def atualizar_arquivo_branch(self, repositorio_completo: str, caminho_arquivo: str, conteudo_novo: str, sha_blob_atual: str, nome_branch: str, mensagem_commit: str, token_instalacao: str) -> str:
            commits_criados.append((caminho_arquivo, nome_branch, conteudo_novo, mensagem_commit))
            return "novo-commit-sha"

        def publicar_check_run(self, repositorio_completo: str, commit_sha: str, resultado: object, token_instalacao: str) -> int:
            return 777

    config_autofix = ConfiguracaoServidor(
        identificador_app="123456",
        chave_privada_pem="FAKE",
        segredo_webhook="segredo",
        projeto_gcp="proj",
        dataset_bigquery="ds",
        tabela_bigquery="tb",
        porta=0,
        auto_fix_habilitado=True,
    )
    carga_mesmo_repo = {
        "action": "opened",
        "repository": {"full_name": "sraverage/demo"},
        "pull_request": {
            "number": 5,
            "head": {"sha": "sha1", "ref": "feat/teste", "repo": {"full_name": "sraverage/demo"}},
        },
        "installation": {"id": 99},
    }
    status_ok, resposta_ok = processar_evento_webhook(
        evento_github="pull_request",
        carga_json=carga_mesmo_repo,
        configuracao_servidor=config_autofix,
        cliente_github=ClienteAutoFixFake("feat: codigo inicial"),
        registrador_metricas=lambda registro: True,
    )
    assert status_ok == 200
    assert resposta_ok["conclusao"] == "success"
    assert resposta_ok["total_violacoes"] == 0
    assert len(commits_criados) == 1
    assert "def exemplo(entrada: int) -> int:" in commits_criados[0][2]
    assert MARCADOR_COMMIT_AUTOFIX in commits_criados[0][3]

    # Evita loop quando o HEAD ja e um commit de auto-fix
    processar_evento_webhook(
        evento_github="pull_request",
        carga_json=carga_mesmo_repo,
        configuracao_servidor=config_autofix,
        cliente_github=ClienteAutoFixFake(f"style: correcao {MARCADOR_COMMIT_AUTOFIX}"),
        registrador_metricas=lambda registro: True,
    )
    assert len(commits_criados) == 1

    # Nunca tenta commitar em PR vindo de fork externo
    carga_fork = {
        "action": "opened",
        "repository": {"full_name": "sraverage/demo"},
        "pull_request": {
            "number": 6,
            "head": {"sha": "sha2", "ref": "feat/fork", "repo": {"full_name": "terceiro/demo"}},
        },
        "installation": {"id": 99},
    }
    processar_evento_webhook(
        evento_github="pull_request",
        carga_json=carga_fork,
        configuracao_servidor=config_autofix,
        cliente_github=ClienteAutoFixFake("feat: vindo de fork"),
        registrador_metricas=lambda registro: True,
    )
    assert len(commits_criados) == 1
