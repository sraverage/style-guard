#!/usr/bin/env python3
"""CLI deterministica do style-guard para validar diretrizes globais de codigo."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys

DIRETORIO_SCRIPTS = str(Path(__file__).resolve().parent)
if DIRETORIO_SCRIPTS not in sys.path:
    sys.path.insert(0, DIRETORIO_SCRIPTS)

from git_diff import obter_linhas_alteradas_git, violacao_atinge_linhas_alteradas
from modelos import (
    ConfiguracaoStyleGuard,
    EXTENSOES_PYTHON,
    EXTENSOES_SUPORTADAS,
    ViolacaoEstilo,
    carregar_configuracao,
)
from regras_genericas import verificar_arquivo_nao_python, verificar_duplicacao_blocos
from regras_python import verificar_arquivo_python


def _arquivo_suportado(caminho_arquivo: Path, configuracao: ConfiguracaoStyleGuard) -> bool:
    """Verifica extensao suportada e se o arquivo nao esta em diretorio ignorado."""
    if caminho_arquivo.suffix.lower() not in EXTENSOES_SUPORTADAS:
        return False
    return not any(parte in configuracao.diretorios_ignorados for parte in caminho_arquivo.parts)


def _coletar_arquivos_alvo(caminhos_entrada: list[Path], configuracao: ConfiguracaoStyleGuard) -> list[Path]:
    """Coleta e ordena todos os arquivos suportados a partir de arquivos ou diretorios."""
    arquivos_encontrados: set[Path] = set()
    for caminho in caminhos_entrada:
        caminho_resolvido = caminho.resolve()
        if not caminho_resolvido.exists():
            raise FileNotFoundError(f"Caminho nao encontrado: {caminho}")
        if caminho_resolvido.is_file():
            if _arquivo_suportado(caminho_resolvido, configuracao):
                arquivos_encontrados.add(caminho_resolvido)
            continue

        for raiz_atual, subdiretorios, nomes_arquivos in os.walk(caminho_resolvido):
            subdiretorios[:] = sorted(
                subdiretorio for subdiretorio in subdiretorios if subdiretorio not in configuracao.diretorios_ignorados
            )
            for nome_arquivo in nomes_arquivos:
                candidato = Path(raiz_atual) / nome_arquivo
                if _arquivo_suportado(candidato, configuracao):
                    arquivos_encontrados.add(candidato.resolve())

    return sorted(arquivos_encontrados)


def _ler_conteudo_texto(caminho_arquivo: Path) -> str | None:
    """Le arquivo UTF-8 ignorando silenciosamente apenas arquivos binarios nao-UTF8."""
    try:
        return caminho_arquivo.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None


def _analisar_arquivos(caminhos_arquivos: list[Path], configuracao: ConfiguracaoStyleGuard, permitir_duplicacao_cruzada: bool) -> list[ViolacaoEstilo]:
    """Executa todas as regras nos arquivos fornecidos."""
    violacoes: list[ViolacaoEstilo] = []
    fontes_carregadas: list[tuple[Path, str]] = []

    for caminho_arquivo in caminhos_arquivos:
        conteudo = _ler_conteudo_texto(caminho_arquivo)
        if conteudo is None:
            continue
        fontes_carregadas.append((caminho_arquivo, conteudo))
        if caminho_arquivo.suffix.lower() in EXTENSOES_PYTHON:
            violacoes.extend(verificar_arquivo_python(caminho_arquivo, conteudo, configuracao))
        else:
            violacoes.extend(verificar_arquivo_nao_python(caminho_arquivo, conteudo, configuracao))

    if permitir_duplicacao_cruzada:
        violacoes.extend(verificar_duplicacao_blocos(fontes_carregadas, configuracao))
    else:
        for caminho_arquivo, conteudo in fontes_carregadas:
            violacoes.extend(verificar_duplicacao_blocos([(caminho_arquivo, conteudo)], configuracao))

    return violacoes


def _ordenar_e_normalizar_caminhos(violacoes: list[ViolacaoEstilo], diretorio_base: Path) -> list[ViolacaoEstilo]:
    """Converte caminhos absolutos para relativos ao diretorio base quando possivel e ordena."""
    violacoes_normalizadas: list[ViolacaoEstilo] = []
    for violacao in violacoes:
        caminho_absoluto = Path(violacao.caminho_arquivo)
        try:
            caminho_exibicao = str(caminho_absoluto.relative_to(diretorio_base))
        except ValueError:
            caminho_exibicao = violacao.caminho_arquivo
        violacoes_normalizadas.append(
            ViolacaoEstilo(
                caminho_arquivo=caminho_exibicao,
                linha=violacao.linha,
                coluna=violacao.coluna,
                codigo_regra=violacao.codigo_regra,
                nome_regra=violacao.nome_regra,
                mensagem=violacao.mensagem,
                dica_correcao=violacao.dica_correcao,
                linha_fim=violacao.linha_fim,
                escopo=violacao.escopo,
                identificador=violacao.identificador,
                linhas_ocorrencias=violacao.linhas_ocorrencias,
            )
        )

    return sorted(
        violacoes_normalizadas,
        key=lambda item: (item.caminho_arquivo, item.linha, item.coluna, item.codigo_regra),
    )


def _formatar_saida(violacoes: list[ViolacaoEstilo], formato: str) -> str:
    """Formata a lista de violacoes em formato compacto ou JSON."""
    contagem_regras = dict(sorted(Counter(violacao.codigo_regra for violacao in violacoes).items()))
    if formato == "json":
        carga = {
            "total": len(violacoes),
            "resumo_por_regra": contagem_regras,
            "violacoes": [violacao.para_dicionario() for violacao in violacoes],
        }
        return json.dumps(carga, ensure_ascii=False, indent=2)

    if not violacoes:
        return ""

    arquivos_distintos = len({violacao.caminho_arquivo for violacao in violacoes})
    resumo_regras = ", ".join(f"{codigo}: {quantidade}" for codigo, quantidade in contagem_regras.items())
    linhas_saida = [
        f"style-guard: {len(violacoes)} violacao(oes) em {arquivos_distintos} arquivo(s) [{resumo_regras}]"
    ]
    linhas_saida.extend(violacao.formatar_compacto() for violacao in violacoes)
    return "\n".join(linhas_saida)


def _criar_parser() -> argparse.ArgumentParser:
    """Constroi o parser de argumentos de linha de comando."""
    parser = argparse.ArgumentParser(
        prog="style-guard",
        description="Verificador estatico deterministico de diretrizes de engenharia (SG001-SG006).",
    )
    parser.add_argument(
        "caminhos",
        nargs="*",
        default=["."],
        help="Arquivos ou diretorios a verificar (padrao: diretorio atual).",
    )
    grupo_git = parser.add_mutually_exclusive_group()
    grupo_git.add_argument(
        "--diff",
        action="store_true",
        help="Verifica apenas arquivos e linhas alteradas no working tree + untracked.",
    )
    grupo_git.add_argument(
        "--staged",
        action="store_true",
        help="Verifica apenas arquivos e linhas na staging area (ideal para pre-commit).",
    )
    parser.add_argument(
        "--format",
        choices=("compact", "json"),
        default="compact",
        dest="formato",
        help="Formato de saida (padrao: compact).",
    )
    parser.add_argument(
        "--ignorar-regra",
        action="append",
        default=[],
        dest="regras_ignoradas",
        help="Codigo de regra a ignorar (ex.: SG001). Pode ser repetido.",
    )
    parser.add_argument(
        "--sem-duplicacao-cruzada",
        action="store_true",
        help="Verifica SG001 apenas dentro de cada arquivo individualmente.",
    )
    return parser


def main(argumentos_cli: list[str] | None = None) -> int:
    """Ponto de entrada principal da CLI style-guard."""
    parser = _criar_parser()
    opcoes = parser.parse_args(argumentos_cli)
    diretorio_atual = Path.cwd().resolve()

    try:
        configuracao = carregar_configuracao(diretorio_atual, tuple(opcoes.regras_ignoradas))
        if opcoes.diff or opcoes.staged:
            mapa_git = obter_linhas_alteradas_git(diretorio_atual, apenas_staged=opcoes.staged)
            arquivos_alvo = sorted(
                caminho for caminho in mapa_git if caminho.exists() and _arquivo_suportado(caminho, configuracao)
            )
            violacoes_brutas = _analisar_arquivos(
                arquivos_alvo,
                configuracao,
                permitir_duplicacao_cruzada=not opcoes.sem_duplicacao_cruzada,
            )
            violacoes_filtradas = [
                violacao
                for violacao in violacoes_brutas
                if violacao_atinge_linhas_alteradas(violacao, mapa_git.get(Path(violacao.caminho_arquivo).resolve()))
            ]
        else:
            caminhos_entrada = [Path(texto_caminho) for texto_caminho in opcoes.caminhos]
            arquivos_alvo = _coletar_arquivos_alvo(caminhos_entrada, configuracao)
            violacoes_filtradas = _analisar_arquivos(
                arquivos_alvo,
                configuracao,
                permitir_duplicacao_cruzada=not opcoes.sem_duplicacao_cruzada,
            )
    except (FileNotFoundError, RuntimeError, ValueError, OSError) as erro_execucao:
        print(f"style-guard erro: {erro_execucao}", file=sys.stderr)
        return 2

    violacoes_finais = _ordenar_e_normalizar_caminhos(violacoes_filtradas, diretorio_atual)
    texto_saida = _formatar_saida(violacoes_finais, opcoes.formato)
    if texto_saida:
        print(texto_saida)
    return 1 if violacoes_finais else 0


if __name__ == "__main__":
    raise SystemExit(main())
