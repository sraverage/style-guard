"""Analise em memoria de arquivos de Pull Request reaproveitando o motor do style-guard."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from git_diff import extrair_linhas_alteradas_de_patch, violacao_atinge_linhas_alteradas
from modelos import ConfiguracaoStyleGuard, EXTENSOES_PYTHON, ViolacaoEstilo
from regras_genericas import verificar_arquivo_nao_python, verificar_duplicacao_blocos
from regras_python import verificar_arquivo_python
from style_guard import arquivo_suportado


@dataclass(frozen=True)
class ArquivoPullRequest:
    """Representa um arquivo modificado em um Pull Request do GitHub."""

    caminho_relativo: str
    conteudo_fonte: str
    texto_patch: str | None


@dataclass(frozen=True)
class ResultadoAnalisePullRequest:
    """Consolida resultados da analise do style-guard sobre um Pull Request."""

    arquivos_analisados: int
    violacoes: list[ViolacaoEstilo]
    contagem_por_regra: dict[str, int]


def analisar_arquivos_pull_request(arquivos_pr: list[ArquivoPullRequest], configuracao: ConfiguracaoStyleGuard) -> ResultadoAnalisePullRequest:
    """Analisa arquivos do PR em memoria e filtra violacoes nas linhas modificadas."""
    violacoes_brutas: list[ViolacaoEstilo] = []
    fontes_carregadas: list[tuple[Path, str]] = []
    linhas_por_caminho: dict[str, set[int] | None] = {}

    for arquivo_pr in arquivos_pr:
        caminho_objeto = Path(arquivo_pr.caminho_relativo)
        if not arquivo_suportado(caminho_objeto, configuracao):
            continue

        caminho_normalizado = str(caminho_objeto)
        fontes_carregadas.append((caminho_objeto, arquivo_pr.conteudo_fonte))
        linhas_por_caminho[caminho_normalizado] = (
            extrair_linhas_alteradas_de_patch(arquivo_pr.texto_patch)
            if arquivo_pr.texto_patch is not None
            else None
        )

        if caminho_objeto.suffix.lower() in EXTENSOES_PYTHON:
            violacoes_brutas.extend(verificar_arquivo_python(caminho_objeto, arquivo_pr.conteudo_fonte, configuracao))
        else:
            violacoes_brutas.extend(verificar_arquivo_nao_python(caminho_objeto, arquivo_pr.conteudo_fonte, configuracao))

    if fontes_carregadas:
        violacoes_brutas.extend(verificar_duplicacao_blocos(fontes_carregadas, configuracao))

    violacoes_filtradas = [
        violacao
        for violacao in violacoes_brutas
        if violacao_atinge_linhas_alteradas(violacao, linhas_por_caminho.get(violacao.caminho_arquivo))
    ]
    violacoes_ordenadas = sorted(
        violacoes_filtradas,
        key=lambda item: (item.caminho_arquivo, item.linha, item.coluna, item.codigo_regra),
    )
    contagem_por_regra = dict(sorted(Counter(violacao.codigo_regra for violacao in violacoes_ordenadas).items()))

    return ResultadoAnalisePullRequest(
        arquivos_analisados=len(fontes_carregadas),
        violacoes=violacoes_ordenadas,
        contagem_por_regra=contagem_por_regra,
    )


def construir_anotacoes_check_run(violacoes: list[ViolacaoEstilo]) -> list[dict[str, object]]:
    """Converte violacoes do style-guard em anotacoes da GitHub Checks API."""
    anotacoes: list[dict[str, object]] = []
    for violacao in violacoes:
        linha_inicio = max(1, violacao.linha)
        linha_final = violacao.linha_fim if violacao.linha_fim is not None and violacao.linha_fim >= linha_inicio else linha_inicio
        anotacoes.append(
            {
                "path": violacao.caminho_arquivo,
                "start_line": linha_inicio,
                "end_line": linha_final,
                "annotation_level": "failure",
                "title": f"[{violacao.codigo_regra}] {violacao.nome_regra}",
                "message": f"{violacao.mensagem}\nCorrecao sugerida: {violacao.dica_correcao}",
            }
        )
    return anotacoes


def construir_resumo_check_run(resultado: ResultadoAnalisePullRequest) -> tuple[str, str]:
    """Monta titulo e resumo Markdown para o Check Run do GitHub."""
    total_violacoes = len(resultado.violacoes)
    if total_violacoes == 0:
        titulo = f"style-guard: nenhuma violacao em {resultado.arquivos_analisados} arquivo(s)"
        resumo = "Todas as regras deterministicas (`SG001`-`SG006`) passaram nas linhas alteradas deste Pull Request."
        return titulo, resumo

    titulo = f"style-guard: {total_violacoes} violacao(oes) em {resultado.arquivos_analisados} arquivo(s)"
    linhas_resumo = [
        "Violacoes detectadas nas linhas alteradas:",
        "",
        "| Regra | Quantidade |",
        "| :--- | :--- |",
    ]
    for codigo_regra, quantidade in resultado.contagem_por_regra.items():
        linhas_resumo.append(f"| `{codigo_regra}` | {quantidade} |")
    linhas_resumo.append("")
    linhas_resumo.extend(f"- `{violacao.formatar_compacto()}`" for violacao in resultado.violacoes[:30])
    if total_violacoes > 30:
        linhas_resumo.append(f"- ... e mais {total_violacoes - 30} violacao(oes) nas anotacoes do Check Run.")
    return titulo, "\n".join(linhas_resumo)
