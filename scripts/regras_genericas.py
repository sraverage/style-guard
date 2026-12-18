"""Regras multi-linguagem: duplicacao de blocos (SG001) e verificacoes TS/JS/C/C++."""

from dataclasses import dataclass
from pathlib import Path
import re

from modelos import ConfiguracaoStyleGuard, EXTENSOES_PYTHON, ViolacaoEstilo

PADRAO_SUPRESSAO_COMENTARIO_C_STYLE = re.compile(
    r"@ts-ignore\b|@ts-expect-error\b|eslint-disable\b|NOLINTNEXTLINE\b|NOLINT\b"
)

PADRAO_CATCH_RETICENCIAS = re.compile(r"\bcatch\s*\(\s*\.\.\.\s*\)")

PADRAO_CATCH_VAZIO = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}", re.MULTILINE)


@dataclass(frozen=True)
class _LinhaNormalizada:
    """Representa uma linha de codigo normalizada preservando o numero original."""

    numero_linha: int
    texto_normalizado: str


@dataclass(frozen=True)
class _OrigemBloco:
    """Registra a primeira aparicao de uma janela de linhas normalizadas."""

    indice_arquivo: int
    indice_inicio: int


def _normalizar_linhas_codigo(caminho_arquivo: Path, conteudo_fonte: str) -> list[_LinhaNormalizada]:
    """Remove linhas vazias e comentarios puros para comparar blocos semanticos."""
    eh_python = caminho_arquivo.suffix.lower() in EXTENSOES_PYTHON
    linhas_normalizadas: list[_LinhaNormalizada] = []
    em_comentario_bloco = False

    for numero_linha, linha_bruta in enumerate(conteudo_fonte.splitlines(), start=1):
        texto = linha_bruta.strip()
        if not texto:
            continue
        if eh_python:
            if texto.startswith("#"):
                continue
        else:
            if em_comentario_bloco:
                if "*/" in texto:
                    em_comentario_bloco = False
                continue
            if texto.startswith("//"):
                continue
            if texto.startswith("/*"):
                if "*/" not in texto:
                    em_comentario_bloco = True
                continue
            if texto.startswith("*"):
                continue
        linhas_normalizadas.append(_LinhaNormalizada(numero_linha=numero_linha, texto_normalizado=texto))

    return linhas_normalizadas


def _estender_bloco_duplicado(linhas_origem: list[_LinhaNormalizada], linhas_alvo: list[_LinhaNormalizada], inicio_origem: int, inicio_alvo: int, tamanho_minimo: int) -> int:
    """Estende uma correspondencia minima enquanto as linhas subsequentes coincidirem."""
    comprimento = tamanho_minimo
    limite_origem = len(linhas_origem)
    limite_alvo = len(linhas_alvo)
    while (
        inicio_origem + comprimento < limite_origem
        and inicio_alvo + comprimento < limite_alvo
        and linhas_origem[inicio_origem + comprimento].texto_normalizado
        == linhas_alvo[inicio_alvo + comprimento].texto_normalizado
    ):
        comprimento += 1
    return comprimento


def verificar_duplicacao_blocos(arquivos_fontes: list[tuple[Path, str]], configuracao: ConfiguracaoStyleGuard) -> list[ViolacaoEstilo]:
    """Detecta blocos duplicados com >= N linhas consecutivas (SG001) agrupando sobreposicoes."""
    if "SG001" in configuracao.regras_desabilitadas:
        return []

    tamanho_janela = configuracao.linhas_minimas_duplicacao
    linhas_por_arquivo = [
        _normalizar_linhas_codigo(caminho_arquivo, conteudo_fonte)
        for caminho_arquivo, conteudo_fonte in arquivos_fontes
    ]

    indice_janelas: dict[tuple[str, ...], _OrigemBloco] = {}
    violacoes: list[ViolacaoEstilo] = []

    for indice_arquivo, linhas_arquivo in enumerate(linhas_por_arquivo):
        caminho_atual = str(arquivos_fontes[indice_arquivo][0])
        total_linhas = len(linhas_arquivo)
        if total_linhas < tamanho_janela:
            continue

        indice_linha = 0
        while indice_linha <= total_linhas - tamanho_janela:
            assinatura_janela = tuple(
                linhas_arquivo[deslocamento].texto_normalizado
                for deslocamento in range(indice_linha, indice_linha + tamanho_janela)
            )
            origem = indice_janelas.get(assinatura_janela)
            if origem is None:
                indice_janelas[assinatura_janela] = _OrigemBloco(
                    indice_arquivo=indice_arquivo,
                    indice_inicio=indice_linha,
                )
                indice_linha += 1
                continue

            if origem.indice_arquivo == indice_arquivo and indice_linha < origem.indice_inicio + tamanho_janela:
                indice_linha += 1
                continue

            linhas_origem = linhas_por_arquivo[origem.indice_arquivo]
            comprimento = _estender_bloco_duplicado(
                linhas_origem=linhas_origem,
                linhas_alvo=linhas_arquivo,
                inicio_origem=origem.indice_inicio,
                inicio_alvo=indice_linha,
                tamanho_minimo=tamanho_janela,
            )

            linha_inicio_dup = linhas_arquivo[indice_linha].numero_linha
            linha_fim_dup = linhas_arquivo[indice_linha + comprimento - 1].numero_linha
            linha_inicio_orig = linhas_origem[origem.indice_inicio].numero_linha
            linha_fim_orig = linhas_origem[origem.indice_inicio + comprimento - 1].numero_linha
            caminho_origem = str(arquivos_fontes[origem.indice_arquivo][0])

            violacoes.append(
                ViolacaoEstilo(
                    caminho_arquivo=caminho_atual,
                    linha=linha_inicio_dup,
                    coluna=1,
                    codigo_regra="SG001",
                    nome_regra="bloco-duplicado",
                    mensagem=f"bloco de {comprimento} linhas duplica {caminho_origem}:L{linha_inicio_orig}-L{linha_fim_orig}",
                    dica_correcao="Extraia helper compartilhado ou parametrize a funcao existente",
                    linha_fim=linha_fim_dup,
                )
            )

            # Registra janelas intermediarias do bloco ja reportado e avanca apos o bloco
            for deslocamento_interno in range(1, comprimento - tamanho_janela + 1):
                subjanela = tuple(
                    linhas_arquivo[subindice].texto_normalizado
                    for subindice in range(indice_linha + deslocamento_interno, indice_linha + deslocamento_interno + tamanho_janela)
                )
                indice_janelas.setdefault(
                    subjanela,
                    _OrigemBloco(indice_arquivo=origem.indice_arquivo, indice_inicio=origem.indice_inicio + deslocamento_interno),
                )
            indice_linha += comprimento

    return violacoes


def _avancar_posicao_cursor(caractere: str, linha_atual: int, coluna_atual: int) -> tuple[int, int]:
    """Atualiza linha e coluna 1-based apos consumir um caractere."""
    if caractere == "\n":
        return linha_atual + 1, 1
    return linha_atual, coluna_atual + 1


def _extrair_comentarios_e_codigo_c_style(conteudo_fonte: str) -> tuple[list[tuple[int, int, str]], str]:
    """Separa comentarios (linha, coluna, texto) do codigo sem comentarios preservando linhas."""
    comentarios: list[tuple[int, int, str]] = []
    caracteres_codigo: list[str] = []
    indice = 0
    tamanho = len(conteudo_fonte)
    linha_atual = 1
    coluna_atual = 1
    delimitador_string: str | None = None
    escapado = False

    while indice < tamanho:
        caractere = conteudo_fonte[indice]
        proximo = conteudo_fonte[indice + 1] if indice + 1 < tamanho else ""

        if delimitador_string is not None:
            caracteres_codigo.append(caractere)
            if escapado:
                escapado = False
            elif caractere == "\\":
                escapado = True
            elif caractere == delimitador_string:
                delimitador_string = None
            linha_atual, coluna_atual = _avancar_posicao_cursor(caractere, linha_atual, coluna_atual)
            indice += 1
            continue

        if caractere in ("'", '"', "`"):
            delimitador_string = caractere
            caracteres_codigo.append(caractere)
            coluna_atual += 1
            indice += 1
            continue

        if caractere == "/" and proximo == "/":
            inicio_linha = linha_atual
            inicio_coluna = coluna_atual
            fim = conteudo_fonte.find("\n", indice)
            if fim == -1:
                fim = tamanho
            comentarios.append((inicio_linha, inicio_coluna, conteudo_fonte[indice:fim]))
            indice = fim
            continue

        if caractere == "/" and proximo == "*":
            inicio_linha = linha_atual
            inicio_coluna = coluna_atual
            fim = conteudo_fonte.find("*/", indice + 2)
            trecho = conteudo_fonte[indice:] if fim == -1 else conteudo_fonte[indice : fim + 2]
            comentarios.append((inicio_linha, inicio_coluna, trecho))
            for caractere_interno in trecho:
                if caractere_interno == "\n":
                    caracteres_codigo.append("\n")
                    linha_atual += 1
                    coluna_atual = 1
                else:
                    caracteres_codigo.append(" ")
                    coluna_atual += 1
            indice = tamanho if fim == -1 else fim + 2
            continue

        caracteres_codigo.append(caractere)
        linha_atual, coluna_atual = _avancar_posicao_cursor(caractere, linha_atual, coluna_atual)
        indice += 1

    return comentarios, "".join(caracteres_codigo)


def _linha_e_coluna_por_offset(conteudo_fonte: str, offset: int) -> tuple[int, int]:
    """Calcula linha e coluna 1-based a partir de um indice de caractere."""
    linha = conteudo_fonte.count("\n", 0, offset) + 1
    ultima_quebra = conteudo_fonte.rfind("\n", 0, offset)
    coluna = offset + 1 if ultima_quebra == -1 else offset - ultima_quebra
    return linha, coluna


def verificar_arquivo_nao_python(caminho_arquivo: Path, conteudo_fonte: str, configuracao: ConfiguracaoStyleGuard) -> list[ViolacaoEstilo]:
    """Executa regras SG002 e SG003 para arquivos TS, JS, C e C++."""
    caminho_texto = str(caminho_arquivo)
    violacoes: list[ViolacaoEstilo] = []
    comentarios, codigo_sem_comentarios = _extrair_comentarios_e_codigo_c_style(conteudo_fonte)

    if "SG003" not in configuracao.regras_desabilitadas:
        for linha_comentario, coluna_comentario, texto_comentario in comentarios:
            correspondencia = PADRAO_SUPRESSAO_COMENTARIO_C_STYLE.search(texto_comentario)
            if correspondencia is not None:
                violacoes.append(
                    ViolacaoEstilo(
                        caminho_arquivo=caminho_texto,
                        linha=linha_comentario,
                        coluna=coluna_comentario,
                        codigo_regra="SG003",
                        nome_regra="supressao-linter",
                        mensagem=f"supressao de verificador '{correspondencia.group(0)}'",
                        dica_correcao="Corrija a incompatibilidade na origem sem silenciar linter/tipos",
                    )
                )

    if "SG002" not in configuracao.regras_desabilitadas:
        linhas_reportadas: set[int] = set()
        for padrao in (PADRAO_CATCH_RETICENCIAS, PADRAO_CATCH_VAZIO):
            for correspondencia in padrao.finditer(codigo_sem_comentarios):
                linha_catch, coluna_catch = _linha_e_coluna_por_offset(codigo_sem_comentarios, correspondencia.start())
                if linha_catch in linhas_reportadas:
                    continue
                linhas_reportadas.add(linha_catch)
                violacoes.append(
                    ViolacaoEstilo(
                        caminho_arquivo=caminho_texto,
                        linha=linha_catch,
                        coluna=coluna_catch,
                        codigo_regra="SG002",
                        nome_regra="excecao-generica",
                        mensagem="bloco catch generico ou vazio mascara falhas inesperadas",
                        dica_correcao="Capture apenas erros esperados e trate ou propague explicitamente",
                    )
                )

    return violacoes
