"""Correcoes deterministicas e seguras (sem LLM) para violacoes Python do style-guard."""

import ast
from dataclasses import dataclass
import io
from pathlib import Path
import re
import tokenize

from modelos import ConfiguracaoStyleGuard, EXTENSOES_PYTHON
from regras_python import ABERTURAS_DELIMITADORES, FECHAMENTOS_DELIMITADORES


@dataclass(frozen=True)
class ResultadoCorrecaoArquivo:
    """Resultado da aplicacao de correcoes deterministicas em um arquivo fonte."""

    codigo_corrigido: str
    alteracoes_aplicadas: tuple[str, ...]


def _faixa_toca_linhas_alteradas(linha_inicio: int, linha_fim: int, linhas_alteradas: set[int] | None) -> bool:
    """Verifica se uma faixa de linhas toca ao menos uma linha alterada no diff."""
    if linhas_alteradas is None:
        return True
    return any(numero_linha in linhas_alteradas for numero_linha in range(linha_inicio, linha_fim + 1))


def _calcular_offsets_linhas(conteudo_fonte: str) -> list[int]:
    """Retorna o indice inicial (caractere) de cada linha 1-based do texto."""
    offsets = [0]
    for indice_caractere, caractere in enumerate(conteudo_fonte):
        if caractere == "\n":
            offsets.append(indice_caractere + 1)
    return offsets


def _offset_por_posicao(offsets_linhas: list[int], linha: int, coluna: int) -> int:
    """Converte par (linha 1-based, coluna 0-based) em offset de caractere."""
    return offsets_linhas[linha - 1] + coluna


def _compactar_cabecalho_def(trecho_original: str) -> str:
    """Compacta um cabecalho def/async def multilinha em uma unica linha continua."""
    texto_unificado = re.sub(r"\s+", " ", trecho_original).strip()
    texto_unificado = re.sub(r"\(\s+", "(", texto_unificado)
    texto_unificado = re.sub(r"\s+\)", ")", texto_unificado)
    texto_unificado = re.sub(r",\s*\)", ")", texto_unificado)
    texto_unificado = re.sub(r"\s+,", ",", texto_unificado)
    texto_unificado = re.sub(r"\s+:", ":", texto_unificado)
    return texto_unificado


def _tokenizar_fonte(conteudo_fonte: str) -> list[tokenize.TokenInfo] | None:
    """Tokeniza codigo Python retornando None quando ha erro de tokenizacao."""
    try:
        return list(tokenize.generate_tokens(io.StringIO(conteudo_fonte).readline))
    except tokenize.TokenError:
        return None


def corrigir_assinaturas_multilinha(conteudo_fonte: str, linhas_alteradas: set[int] | None) -> tuple[str, list[str]]:
    """Compacta assinaturas def/async def multilinha (SG005) preservando comentarios."""
    substituicoes: list[tuple[int, int, str, str]] = []
    offsets_linhas = _calcular_offsets_linhas(conteudo_fonte)
    em_assinatura_def = False
    profundidade = 0
    pos_inicio = (0, 0)
    tem_comentario_interno = False
    esperando_nome = False
    nome_funcao = "<funcao>"

    tokens = _tokenizar_fonte(conteudo_fonte)
    if tokens is None:
        return conteudo_fonte, []

    for token in tokens:
        tipo_token = token.type
        texto_token = token.string
        linha_inicio, coluna_inicio = token.start
        linha_fim, coluna_fim = token.end

        if not em_assinatura_def:
            if tipo_token == tokenize.NAME and texto_token == "def":
                em_assinatura_def = True
                profundidade = 0
                pos_inicio = (linha_inicio, coluna_inicio)
                tem_comentario_interno = False
                esperando_nome = True
                nome_funcao = "<funcao>"
            continue

        if tipo_token == tokenize.COMMENT:
            tem_comentario_interno = True
            continue
        if esperando_nome and tipo_token == tokenize.NAME:
            nome_funcao = texto_token
            esperando_nome = False
        elif tipo_token == tokenize.OP:
            if texto_token in ABERTURAS_DELIMITADORES:
                profundidade += 1
            elif texto_token in FECHAMENTOS_DELIMITADORES and profundidade > 0:
                profundidade -= 1
            elif texto_token == ":" and profundidade == 0:
                if linha_inicio > pos_inicio[0] and not tem_comentario_interno:
                    if _faixa_toca_linhas_alteradas(pos_inicio[0], linha_inicio, linhas_alteradas):
                        inicio_offset = _offset_por_posicao(offsets_linhas, pos_inicio[0], pos_inicio[1])
                        fim_offset = _offset_por_posicao(offsets_linhas, linha_fim, coluna_fim)
                        trecho = conteudo_fonte[inicio_offset:fim_offset]
                        compactado = _compactar_cabecalho_def(trecho)
                        substituicoes.append(
                            (inicio_offset, fim_offset, compactado, f"SG005: compactada assinatura '{nome_funcao}' (L{pos_inicio[0]}-L{linha_inicio})")
                        )
                em_assinatura_def = False

    if not substituicoes:
        return conteudo_fonte, []

    codigo_atualizado = conteudo_fonte
    descricoes: list[str] = []
    for inicio_offset, fim_offset, novo_texto, descricao in reversed(substituicoes):
        codigo_atualizado = codigo_atualizado[:inicio_offset] + novo_texto + codigo_atualizado[fim_offset:]
        descricoes.append(descricao)
    descricoes.reverse()
    return codigo_atualizado, descricoes


def _coletar_substituicoes_funcao_local(no_funcao: ast.FunctionDef | ast.AsyncFunctionDef, mapa_renomeacoes: dict[str, str], linhas_alteradas: set[int] | None) -> tuple[list[tuple[int, int, str]], list[str]]:
    """Coleta posicoes exatas (linha, coluna, novo_nome) para variaveis estritamente locais."""
    nomes_parametros: set[str] = {
        argumento.arg
        for argumento in (
            *no_funcao.args.posonlyargs,
            *no_funcao.args.args,
            *no_funcao.args.kwonlyargs,
        )
    }
    if no_funcao.args.vararg is not None:
        nomes_parametros.add(no_funcao.args.vararg.arg)
    if no_funcao.args.kwarg is not None:
        nomes_parametros.add(no_funcao.args.kwarg.arg)

    nomes_nao_locais: set[str] = set()
    nomes_declarados_locais: set[str] = set()
    todos_identificadores: set[str] = set(nomes_parametros)
    nos_name_alvo: list[ast.Name] = []
    pilha_nos: list[ast.AST] = list(no_funcao.body)

    while pilha_nos:
        no_atual = pilha_nos.pop()
        if isinstance(no_atual, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(no_atual, ast.Global):
            nomes_nao_locais.update(no_atual.names)
        elif isinstance(no_atual, ast.Nonlocal):
            nomes_nao_locais.update(no_atual.names)
        elif isinstance(no_atual, ast.Name):
            todos_identificadores.add(no_atual.id)
            nos_name_alvo.append(no_atual)
            if isinstance(no_atual.ctx, ast.Store):
                nomes_declarados_locais.add(no_atual.id)
        pilha_nos.extend(ast.iter_child_nodes(no_atual))

    renomeacoes_seguras: dict[str, str] = {}
    for nome_antigo, nome_novo in mapa_renomeacoes.items():
        if nome_antigo not in nomes_declarados_locais:
            continue
        if nome_antigo in nomes_parametros or nome_antigo in nomes_nao_locais:
            continue
        if nome_novo in todos_identificadores or nome_novo in renomeacoes_seguras.values():
            continue
        ocorrencias_nome = [no_nome.lineno for no_nome in nos_name_alvo if no_nome.id == nome_antigo]
        if linhas_alteradas is not None and not any(linha in linhas_alteradas for linha in ocorrencias_nome):
            continue
        renomeacoes_seguras[nome_antigo] = nome_novo

    if not renomeacoes_seguras:
        return [], []

    trocas: list[tuple[int, int, str]] = []
    for no_nome in nos_name_alvo:
        if no_nome.id in renomeacoes_seguras:
            trocas.append((no_nome.lineno, no_nome.col_offset, renomeacoes_seguras[no_nome.id]))

    descricoes = [
        f"SG006: '{nome_antigo}' -> '{nome_novo}' em '{no_funcao.name}()'"
        for nome_antigo, nome_novo in sorted(renomeacoes_seguras.items())
    ]
    return trocas, descricoes


def corrigir_nomes_locais_mapeados(conteudo_fonte: str, linhas_alteradas: set[int] | None, mapa_renomeacoes: dict[str, str]) -> tuple[str, list[str]]:
    """Renomeia variaveis estritamente locais conforme [style-guard.renomeacoes_sg006]."""
    if not mapa_renomeacoes:
        return conteudo_fonte, []

    try:
        arvore = ast.parse(conteudo_fonte)
    except SyntaxError:
        return conteudo_fonte, []

    offsets_linhas = _calcular_offsets_linhas(conteudo_fonte)
    trocas_totais: list[tuple[int, int, str]] = []
    descricoes_totais: list[str] = []

    for no_arvore in ast.walk(arvore):
        if isinstance(no_arvore, (ast.FunctionDef, ast.AsyncFunctionDef)):
            trocas_funcao, descricoes_funcao = _coletar_substituicoes_funcao_local(
                no_funcao=no_arvore,
                mapa_renomeacoes=mapa_renomeacoes,
                linhas_alteradas=linhas_alteradas,
            )
            trocas_totais.extend(trocas_funcao)
            descricoes_totais.extend(descricoes_funcao)

    if not trocas_totais:
        return conteudo_fonte, []

    mapa_posicoes = {(linha, coluna): novo_nome for linha, coluna, novo_nome in trocas_totais}
    substituicoes_offset: list[tuple[int, int, str]] = []

    tokens = _tokenizar_fonte(conteudo_fonte)
    if tokens is None:
        return conteudo_fonte, []

    for token in tokens:
        if token.type != tokenize.NAME:
            continue
        novo_nome = mapa_posicoes.get(token.start)
        if novo_nome is None:
            continue
        inicio_offset = _offset_por_posicao(offsets_linhas, token.start[0], token.start[1])
        fim_offset = _offset_por_posicao(offsets_linhas, token.end[0], token.end[1])
        substituicoes_offset.append((inicio_offset, fim_offset, novo_nome))

    codigo_atualizado = conteudo_fonte
    for inicio_offset, fim_offset, novo_nome in sorted(substituicoes_offset, key=lambda item: item[0], reverse=True):
        codigo_atualizado = codigo_atualizado[:inicio_offset] + novo_nome + codigo_atualizado[fim_offset:]
    return codigo_atualizado, descricoes_totais


def aplicar_correcoes_deterministicas(caminho_arquivo: Path, conteudo_fonte: str, linhas_alteradas: set[int] | None, configuracao: ConfiguracaoStyleGuard) -> ResultadoCorrecaoArquivo:
    """Aplica todas as correcoes deterministicas seguras validando a sintaxe final com ast.parse."""
    if caminho_arquivo.suffix.lower() not in EXTENSOES_PYTHON:
        return ResultadoCorrecaoArquivo(codigo_corrigido=conteudo_fonte, alteracoes_aplicadas=())

    codigo_candidato = conteudo_fonte
    alteracoes_totais: list[str] = []

    if "SG005" not in configuracao.regras_desabilitadas:
        codigo_candidato, mudancas_sg005 = corrigir_assinaturas_multilinha(codigo_candidato, linhas_alteradas)
        alteracoes_totais.extend(mudancas_sg005)

    if "SG006" not in configuracao.regras_desabilitadas and configuracao.renomeacoes_sg006:
        codigo_candidato, mudancas_sg006 = corrigir_nomes_locais_mapeados(
            codigo_candidato,
            linhas_alteradas,
            dict(configuracao.renomeacoes_sg006),
        )
        alteracoes_totais.extend(mudancas_sg006)

    if codigo_candidato == conteudo_fonte or not alteracoes_totais:
        return ResultadoCorrecaoArquivo(codigo_corrigido=conteudo_fonte, alteracoes_aplicadas=())

    try:
        ast.parse(codigo_candidato, filename=str(caminho_arquivo))
    except SyntaxError:
        return ResultadoCorrecaoArquivo(codigo_corrigido=conteudo_fonte, alteracoes_aplicadas=())

    return ResultadoCorrecaoArquivo(
        codigo_corrigido=codigo_candidato,
        alteracoes_aplicadas=tuple(alteracoes_totais),
    )
