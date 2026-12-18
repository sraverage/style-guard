"""Regras de analise estatica para codigo Python usando ast e tokenize."""

import ast
from dataclasses import dataclass, field
import io
from pathlib import Path
import re
import tokenize

from modelos import ConfiguracaoStyleGuard, ViolacaoEstilo

EXCECOES_GENERICAS_PYTHON: frozenset[str] = frozenset({"Exception", "BaseException"})

NOMES_TOLERANCIA_EXATOS: frozenset[str] = frozenset(
    {"tol", "eps", "epsilon", "atol", "rtol", "tolerance", "tolerancia", "tolerancia_numerica"}
)

SUFIXOS_TOLERANCIA: tuple[str, ...] = ("_tol", "_eps", "_epsilon")

PADRAO_SUPRESSAO_PYTHON = re.compile(
    r"#\s*(?:type:\s*ignore\b|noqa\b|pylint:\s*disable\b|pyright:\s*ignore\b)",
    re.IGNORECASE,
)

ABERTURAS_DELIMITADORES: frozenset[str] = frozenset({"(", "[", "{"})
FECHAMENTOS_DELIMITADORES: frozenset[str] = frozenset({")", "]", "}"})


@dataclass
class _RegistroIdentificadorEscopo:
    """Agrupa declaracao inicial e todas as ocorrencias de um nome em um escopo."""

    primeira_linha: int
    primeira_coluna: int
    ocorrencias: set[int] = field(default_factory=set)


def _nome_eh_opaco(identificador: str, configuracao: ConfiguracaoStyleGuard) -> bool:
    """Verifica se um identificador viola a convencao de nomenclatura descritiva."""
    if identificador in configuracao.nomes_permitidos:
        return False
    if identificador.startswith("__") and identificador.endswith("__"):
        return False
    if len(identificador) == 1:
        return True
    return identificador.lower() in configuracao.nomes_opacos_proibidos


def _nome_parametro_tolerancia(nome_parametro: str) -> bool:
    """Verifica se um parametro expoe tolerancia numerica na assinatura."""
    nome_normalizado = nome_parametro.lower()
    if nome_normalizado in NOMES_TOLERANCIA_EXATOS:
        return True
    return nome_normalizado.endswith(SUFIXOS_TOLERANCIA)


def _extrair_nomes_alvo(alvo: ast.AST) -> list[tuple[str, int, int]]:
    """Extrai nomes atribuidos em alvos simples, tuplas, listas ou expressoes starred."""
    if isinstance(alvo, ast.Name):
        return [(alvo.id, alvo.lineno, alvo.col_offset + 1)]
    if isinstance(alvo, (ast.Tuple, ast.List)):
        nomes_encontrados: list[tuple[str, int, int]] = []
        for elemento in alvo.elts:
            nomes_encontrados.extend(_extrair_nomes_alvo(elemento))
        return nomes_encontrados
    if isinstance(alvo, ast.Starred):
        return _extrair_nomes_alvo(alvo.value)
    return []


def _extrair_argumentos_funcao(no_funcao: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.arg]:
    """Retorna todos os parametros declarados em uma funcao Python."""
    argumentos = no_funcao.args
    lista_argumentos: list[ast.arg] = []
    lista_argumentos.extend(argumentos.posonlyargs)
    lista_argumentos.extend(argumentos.args)
    lista_argumentos.extend(argumentos.kwonlyargs)
    if argumentos.vararg is not None:
        lista_argumentos.append(argumentos.vararg)
    if argumentos.kwarg is not None:
        lista_argumentos.append(argumentos.kwarg)
    return lista_argumentos


def _captura_excecao_generica(tipo_excecao: ast.expr | None) -> str | None:
    """Retorna o nome da excecao generica capturada ou None quando especifica."""
    if tipo_excecao is None:
        return "except:"
    if isinstance(tipo_excecao, ast.Name) and tipo_excecao.id in EXCECOES_GENERICAS_PYTHON:
        return tipo_excecao.id
    if isinstance(tipo_excecao, ast.Tuple):
        for elemento in tipo_excecao.elts:
            if isinstance(elemento, ast.Name) and elemento.id in EXCECOES_GENERICAS_PYTHON:
                return elemento.id
    return None


class _VisitantePython(ast.NodeVisitor):
    """Percorre o AST Python coletando SG002, SG004 e SG006 agrupado por escopo."""

    def __init__(self, caminho_texto: str, configuracao: ConfiguracaoStyleGuard) -> None:
        self.caminho_texto = caminho_texto
        self.configuracao = configuracao
        self.pilha_escopos: list[str] = ["<modulo>"]
        self.declaracoes_por_escopo: dict[tuple[str, str], _RegistroIdentificadorEscopo] = {}
        self.ocorrencias_por_escopo: dict[tuple[str, str], set[int]] = {}
        self.violacoes: list[ViolacaoEstilo] = []

    def _escopo_atual(self) -> str:
        """Retorna o identificador textual completo do escopo corrente."""
        if len(self.pilha_escopos) == 1:
            return self.pilha_escopos[0]
        return ".".join(self.pilha_escopos[1:])

    def _registrar_declaracao(self, nome: str, linha: int, coluna: int) -> None:
        """Registra declaracao local ou parametro se o nome for opaco."""
        if "SG006" in self.configuracao.regras_desabilitadas:
            return
        if not _nome_eh_opaco(nome, self.configuracao):
            return
        chave = (self._escopo_atual(), nome)
        registro = self.declaracoes_por_escopo.get(chave)
        if registro is None:
            self.declaracoes_por_escopo[chave] = _RegistroIdentificadorEscopo(
                primeira_linha=linha,
                primeira_coluna=coluna,
                ocorrencias={linha},
            )
        else:
            registro.ocorrencias.add(linha)
        self._registrar_ocorrencia(nome, linha)

    def _registrar_ocorrencia(self, nome: str, linha: int) -> None:
        """Registra uso ou referencia de um identificador no escopo atual."""
        chave = (self._escopo_atual(), nome)
        linhas = self.ocorrencias_por_escopo.get(chave)
        if linhas is None:
            self.ocorrencias_por_escopo[chave] = {linha}
        else:
            linhas.add(linha)

    def _visitar_bloco_funcao(self, no_funcao: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        """Analisa assinatura (SG004/SG006) e corpo de funcao em seu proprio escopo."""
        for decorator in no_funcao.decorator_list:
            self.visit(decorator)
        for padrao in no_funcao.args.defaults:
            self.visit(padrao)
        for padrao_kw in no_funcao.args.kw_defaults:
            if padrao_kw is not None:
                self.visit(padrao_kw)

        self.pilha_escopos.append(f"{no_funcao.name}()")
        for argumento in _extrair_argumentos_funcao(no_funcao):
            linha_arg = argumento.lineno
            coluna_arg = argumento.col_offset + 1
            if "SG004" not in self.configuracao.regras_desabilitadas and _nome_parametro_tolerancia(argumento.arg):
                self.violacoes.append(
                    ViolacaoEstilo(
                        caminho_arquivo=self.caminho_texto,
                        linha=linha_arg,
                        coluna=coluna_arg,
                        codigo_regra="SG004",
                        nome_regra="parametro-tolerancia",
                        mensagem=f"parametro '{argumento.arg}' expoe tolerancia numerica em '{no_funcao.name}'",
                        dica_correcao="Mova a tolerancia para uma constante global do modulo",
                        escopo=self._escopo_atual(),
                        identificador=argumento.arg,
                    )
                )
            self._registrar_declaracao(argumento.arg, linha_arg, coluna_arg)

        for instrucao in no_funcao.body:
            self.visit(instrucao)
        self.pilha_escopos.pop()

    def visit_ClassDef(self, no_classe: ast.ClassDef) -> None:
        """Empilha o nome da classe ao visitar seus metodos e atributos."""
        for base in no_classe.bases:
            self.visit(base)
        for decorator in no_classe.decorator_list:
            self.visit(decorator)
        self.pilha_escopos.append(no_classe.name)
        for instrucao in no_classe.body:
            self.visit(instrucao)
        self.pilha_escopos.pop()

    def visit_FunctionDef(self, no_funcao: ast.FunctionDef) -> None:
        """Processa definicao de funcao sincrona."""
        self._visitar_bloco_funcao(no_funcao)

    def visit_AsyncFunctionDef(self, no_funcao: ast.AsyncFunctionDef) -> None:
        """Processa definicao de funcao assincrona."""
        self._visitar_bloco_funcao(no_funcao)

    def visit_Assign(self, no_atribuicao: ast.Assign) -> None:
        """Registra nomes atribuidos em atribuicoes simples ou multiplas."""
        for alvo in no_atribuicao.targets:
            for nome, linha, coluna in _extrair_nomes_alvo(alvo):
                self._registrar_declaracao(nome, linha, coluna)
        self.generic_visit(no_atribuicao)

    def visit_AnnAssign(self, no_atribuicao: ast.AnnAssign) -> None:
        """Registra nome atribuido em anotacao de tipo."""
        for nome, linha, coluna in _extrair_nomes_alvo(no_atribuicao.target):
            self._registrar_declaracao(nome, linha, coluna)
        self.generic_visit(no_atribuicao)

    def visit_AugAssign(self, no_atribuicao: ast.AugAssign) -> None:
        """Registra nome usado em atribuicao aumentada."""
        for nome, linha, coluna in _extrair_nomes_alvo(no_atribuicao.target):
            self._registrar_declaracao(nome, linha, coluna)
        self.generic_visit(no_atribuicao)

    def visit_NamedExpr(self, no_walrus: ast.NamedExpr) -> None:
        """Registra nome atribuido via operador walrus."""
        self._registrar_declaracao(no_walrus.target.id, no_walrus.target.lineno, no_walrus.target.col_offset + 1)
        self.generic_visit(no_walrus)

    def visit_For(self, no_laco: ast.For) -> None:
        """Registra variaveis de iteracao de laco for."""
        for nome, linha, coluna in _extrair_nomes_alvo(no_laco.target):
            self._registrar_declaracao(nome, linha, coluna)
        self.generic_visit(no_laco)

    def visit_AsyncFor(self, no_laco: ast.AsyncFor) -> None:
        """Registra variaveis de iteracao de laco async for."""
        for nome, linha, coluna in _extrair_nomes_alvo(no_laco.target):
            self._registrar_declaracao(nome, linha, coluna)
        self.generic_visit(no_laco)

    def visit_comprehension(self, no_compreensao: ast.comprehension) -> None:
        """Registra variaveis de iteracao em compreensoes."""
        for nome, linha, coluna in _extrair_nomes_alvo(no_compreensao.target):
            self._registrar_declaracao(nome, linha, coluna)
        self.generic_visit(no_compreensao)

    def _visitar_bloco_with(self, no_with: ast.With | ast.AsyncWith) -> None:
        """Registra variaveis vinculadas em blocos with ou async with."""
        for item in no_with.items:
            if item.optional_vars is not None:
                for nome, linha, coluna in _extrair_nomes_alvo(item.optional_vars):
                    self._registrar_declaracao(nome, linha, coluna)
        self.generic_visit(no_with)

    def visit_With(self, no_with: ast.With) -> None:
        """Registra variaveis vinculadas em blocos with."""
        self._visitar_bloco_with(no_with)

    def visit_AsyncWith(self, no_with: ast.AsyncWith) -> None:
        """Registra variaveis vinculadas em blocos async with."""
        self._visitar_bloco_with(no_with)

    def visit_ExceptHandler(self, no_except: ast.ExceptHandler) -> None:
        """Detecta SG002 e registra eventual variavel de excecao para SG006."""
        if "SG002" not in self.configuracao.regras_desabilitadas:
            excecao_generica = _captura_excecao_generica(no_except.type)
            if excecao_generica is not None:
                self.violacoes.append(
                    ViolacaoEstilo(
                        caminho_arquivo=self.caminho_texto,
                        linha=no_except.lineno,
                        coluna=no_except.col_offset + 1,
                        codigo_regra="SG002",
                        nome_regra="excecao-generica",
                        mensagem=f"captura generica '{excecao_generica}' mascara falhas inesperadas",
                        dica_correcao="Capture apenas excecoes especificas ou deixe propagar",
                        escopo=self._escopo_atual(),
                    )
                )
        if no_except.name is not None:
            self._registrar_declaracao(no_except.name, no_except.lineno, no_except.col_offset + 1)
        self.generic_visit(no_except)

    def visit_Name(self, no_nome: ast.Name) -> None:
        """Registra ocorrencias de leitura/escrita de identificadores no escopo."""
        self._registrar_ocorrencia(no_nome.id, no_nome.lineno)

    def finalizar_violacoes_nomes(self) -> list[ViolacaoEstilo]:
        """Consolida 1 violacao SG006 por (escopo, identificador) com todas as ocorrencias."""
        violacoes_nomes: list[ViolacaoEstilo] = []
        for (escopo, identificador), registro in self.declaracoes_por_escopo.items():
            ocorrencias_totais = sorted(registro.ocorrencias | self.ocorrencias_por_escopo.get((escopo, identificador), set()))
            linhas_texto = ", ".join(str(numero_linha) for numero_linha in ocorrencias_totais)
            violacoes_nomes.append(
                ViolacaoEstilo(
                    caminho_arquivo=self.caminho_texto,
                    linha=registro.primeira_linha,
                    coluna=registro.primeira_coluna,
                    codigo_regra="SG006",
                    nome_regra="nome-opaco",
                    mensagem=f"'{identificador}' em {escopo} (ocorrencias nas linhas [{linhas_texto}])",
                    dica_correcao=f"Renomeie todas as ocorrencias de '{identificador}' neste escopo em lote",
                    escopo=escopo,
                    identificador=identificador,
                    linhas_ocorrencias=tuple(ocorrencias_totais),
                )
            )
        return violacoes_nomes


def _verificar_tokens_python(caminho_texto: str, conteudo_fonte: str, configuracao: ConfiguracaoStyleGuard) -> list[ViolacaoEstilo]:
    """Detecta SG003 (comentarios de supressao) e SG005 (assinaturas def multilinha)."""
    violacoes: list[ViolacaoEstilo] = []
    leitor = io.StringIO(conteudo_fonte).readline
    em_assinatura_def = False
    profundidade_delimitadores = 0
    linha_inicio_def = 0
    coluna_inicio_def = 0
    nome_funcao_atual: str | None = None
    esperando_nome_funcao = False

    for token in tokenize.generate_tokens(leitor):
        tipo_token = token.type
        texto_token = token.string
        linha_token, coluna_token = token.start

        if tipo_token == tokenize.COMMENT:
            if "SG003" not in configuracao.regras_desabilitadas:
                correspondencia = PADRAO_SUPRESSAO_PYTHON.search(texto_token)
                if correspondencia is not None:
                    violacoes.append(
                        ViolacaoEstilo(
                            caminho_arquivo=caminho_texto,
                            linha=linha_token,
                            coluna=coluna_token + 1 + correspondencia.start(),
                            codigo_regra="SG003",
                            nome_regra="supressao-linter",
                            mensagem=f"supressao de verificador '{correspondencia.group(0).strip()}'",
                            dica_correcao="Corrija a incompatibilidade na origem sem silenciar linter/tipos",
                        )
                    )
            continue

        if "SG005" in configuracao.regras_desabilitadas:
            continue

        if not em_assinatura_def:
            if tipo_token == tokenize.NAME and texto_token == "def":
                em_assinatura_def = True
                profundidade_delimitadores = 0
                linha_inicio_def = linha_token
                coluna_inicio_def = coluna_token + 1
                nome_funcao_atual = None
                esperando_nome_funcao = True
            continue

        if esperando_nome_funcao and tipo_token == tokenize.NAME:
            nome_funcao_atual = texto_token
            esperando_nome_funcao = False
        elif tipo_token == tokenize.OP:
            if texto_token in ABERTURAS_DELIMITADORES:
                profundidade_delimitadores += 1
            elif texto_token in FECHAMENTOS_DELIMITADORES and profundidade_delimitadores > 0:
                profundidade_delimitadores -= 1
            elif texto_token == ":" and profundidade_delimitadores == 0:
                if linha_token > linha_inicio_def:
                    rotulo_funcao = nome_funcao_atual or "<funcao>"
                    violacoes.append(
                        ViolacaoEstilo(
                            caminho_arquivo=caminho_texto,
                            linha=linha_inicio_def,
                            coluna=coluna_inicio_def,
                            codigo_regra="SG005",
                            nome_regra="assinatura-multilinha",
                            mensagem=f"assinatura de '{rotulo_funcao}' ocupa L{linha_inicio_def}-L{linha_token}",
                            dica_correcao=f"Compacte a assinatura de '{rotulo_funcao}' em uma unica linha",
                            linha_fim=linha_token,
                            identificador=rotulo_funcao,
                        )
                    )
                em_assinatura_def = False

    return violacoes


def verificar_arquivo_python(caminho_arquivo: Path, conteudo_fonte: str, configuracao: ConfiguracaoStyleGuard) -> list[ViolacaoEstilo]:
    """Executa todas as regras especificas de Python em um arquivo fonte."""
    caminho_texto = str(caminho_arquivo)
    violacoes: list[ViolacaoEstilo] = []

    try:
        arvore_ast = ast.parse(conteudo_fonte, filename=caminho_texto)
    except SyntaxError as erro_sintaxe:
        return [
            ViolacaoEstilo(
                caminho_arquivo=caminho_texto,
                linha=erro_sintaxe.lineno or 1,
                coluna=erro_sintaxe.offset or 1,
                codigo_regra="SG000",
                nome_regra="erro-sintaxe",
                mensagem=f"erro de sintaxe Python: {erro_sintaxe.msg}",
                dica_correcao="Corrija a sintaxe antes de reexecutar o style-guard",
            )
        ]

    visitante = _VisitantePython(caminho_texto=caminho_texto, configuracao=configuracao)
    visitante.visit(arvore_ast)
    violacoes.extend(visitante.violacoes)
    violacoes.extend(visitante.finalizar_violacoes_nomes())

    try:
        violacoes.extend(_verificar_tokens_python(caminho_texto, conteudo_fonte, configuracao))
    except tokenize.TokenError as erro_token:
        linha_erro = erro_token.args[1][0] if len(erro_token.args) > 1 and isinstance(erro_token.args[1], tuple) else 1
        violacoes.append(
            ViolacaoEstilo(
                caminho_arquivo=caminho_texto,
                linha=linha_erro,
                coluna=1,
                codigo_regra="SG000",
                nome_regra="erro-sintaxe",
                mensagem=f"erro de tokenizacao Python: {erro_token.args[0]}",
                dica_correcao="Corrija delimitadores ou strings nao fechadas",
            )
        )

    return violacoes
