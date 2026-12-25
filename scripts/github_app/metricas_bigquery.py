"""Registro best-effort de metricas de execucao de PR no BigQuery via REST API."""

from dataclasses import asdict, dataclass
import json
import sys
import urllib.error
import urllib.request

URL_TOKEN_METADATA = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
URL_TEMPLATE_INSERT_BIGQUERY = "https://bigquery.googleapis.com/bigquery/v2/projects/{projeto}/datasets/{dataset}/tables/{tabela}/insertAll"
TIMEOUT_BIGQUERY_SEGUNDOS = 10


@dataclass(frozen=True)
class RegistroExecucaoPullRequest:
    """Espelha o schema da tabela style_guard_metrics.execucoes_pr no BigQuery."""

    timestamp_utc: str
    repositorio: str
    numero_pr: int
    commit_sha: str
    acao_pr: str
    arquivos_analisados: int
    total_violacoes: int
    contagem_por_regra_json: str
    duracao_ms: int
    conclusao: str


def obter_token_metadata_gcp() -> str | None:
    """Solicita token OAuth2 ao Metadata Server do Cloud Run."""
    requisicao = urllib.request.Request(
        url=URL_TOKEN_METADATA,
        headers={"Metadata-Flavor": "Google"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(requisicao, timeout=TIMEOUT_BIGQUERY_SEGUNDOS) as resposta:
            carga = json.loads(resposta.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as erro_metadata:
        print(f"style-guard-app aviso: falha ao obter token metadata GCP: {erro_metadata}", file=sys.stderr)
        return None

    token = carga.get("access_token") if isinstance(carga, dict) else None
    return token if isinstance(token, str) and token else None


def registrar_execucao_bigquery(projeto_gcp: str, dataset_bigquery: str, tabela_bigquery: str, registro: RegistroExecucaoPullRequest) -> bool:
    """Envia uma linha de metrica ao BigQuery sem interromper o fluxo principal em falha."""
    if not projeto_gcp or not dataset_bigquery or not tabela_bigquery:
        return False

    token_oauth = obter_token_metadata_gcp()
    if token_oauth is None:
        return False

    url_insert = URL_TEMPLATE_INSERT_BIGQUERY.format(
        projeto=projeto_gcp,
        dataset=dataset_bigquery,
        tabela=tabela_bigquery,
    )
    corpo = json.dumps({"rows": [{"json": asdict(registro)}]}).encode("utf-8")
    requisicao = urllib.request.Request(
        url=url_insert,
        data=corpo,
        headers={
            "Authorization": f"Bearer {token_oauth}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(requisicao, timeout=TIMEOUT_BIGQUERY_SEGUNDOS) as resposta:
            carga = json.loads(resposta.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as erro_bigquery:
        print(f"style-guard-app aviso: falha ao enviar metrica ao BigQuery: {erro_bigquery}", file=sys.stderr)
        return False

    erros_insercao = carga.get("insertErrors") if isinstance(carga, dict) else None
    if erros_insercao:
        print(f"style-guard-app aviso: BigQuery reportou insertErrors: {erros_insercao}", file=sys.stderr)
        return False
    return True
