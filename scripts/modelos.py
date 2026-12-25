"""Modelos de dados, constantes globais e leitura de configuracao do style-guard."""

from dataclasses import dataclass
from pathlib import Path
import tomllib

LINHAS_MINIMAS_DUPLICACAO = 5

NOMES_OPACOS_PADRAO: frozenset[str] = frozenset(
    {"pi", "n_x", "n_y", "res", "obj", "lb", "ub", "tmp", "val", "idx", "cnt", "ret", "arr", "buf"}
)

NOMES_PERMITIDOS_PADRAO: frozenset[str] = frozenset({"_", "self", "cls"})

EXTENSOES_PYTHON: frozenset[str] = frozenset({".py"})

EXTENSOES_NAO_PYTHON: frozenset[str] = frozenset(
    {".ts", ".tsx", ".mts", ".js", ".jsx", ".c", ".cpp", ".cc", ".h", ".hpp"}
)

EXTENSOES_SUPORTADAS: frozenset[str] = EXTENSOES_PYTHON | EXTENSOES_NAO_PYTHON

DIRETORIOS_IGNORADOS_PADRAO: frozenset[str] = frozenset(
    {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build", ".mypy_cache", ".ruff_cache"}
)

NOME_ARQUIVO_CONFIGURACAO = ".style-guard.toml"


@dataclass(frozen=True)
class ViolacaoEstilo:
    """Representa uma violacao deterministica detectada pelo style-guard."""

    caminho_arquivo: str
    linha: int
    coluna: int
    codigo_regra: str
    nome_regra: str
    mensagem: str
    dica_correcao: str
    linha_fim: int | None = None
    escopo: str | None = None
    identificador: str | None = None
    linhas_ocorrencias: tuple[int, ...] = ()

    def para_dicionario(self) -> dict[str, object]:
        """Converte a violacao para dicionario serializavel em JSON."""
        dados: dict[str, object] = {
            "caminho_arquivo": self.caminho_arquivo,
            "linha": self.linha,
            "coluna": self.coluna,
            "codigo_regra": self.codigo_regra,
            "nome_regra": self.nome_regra,
            "mensagem": self.mensagem,
            "dica_correcao": self.dica_correcao,
        }
        if self.linha_fim is not None:
            dados["linha_fim"] = self.linha_fim
        if self.escopo is not None:
            dados["escopo"] = self.escopo
        if self.identificador is not None:
            dados["identificador"] = self.identificador
        if self.linhas_ocorrencias:
            dados["linhas_ocorrencias"] = list(self.linhas_ocorrencias)
        return dados

    def formatar_compacto(self) -> str:
        """Formata a violacao em linha unica cirurgica para economizar tokens."""
        localizacao = f"{self.caminho_arquivo}:L{self.linha}"
        if self.linha_fim is not None and self.linha_fim != self.linha:
            localizacao = f"{localizacao}-L{self.linha_fim}"
        localizacao = f"{localizacao}:{self.coluna}"
        return f"{localizacao} [{self.codigo_regra} {self.nome_regra}] {self.mensagem} | {self.dica_correcao}"


@dataclass(frozen=True)
class ConfiguracaoStyleGuard:
    """Configuracao efetiva de execucao do style-guard."""

    linhas_minimas_duplicacao: int = LINHAS_MINIMAS_DUPLICACAO
    nomes_opacos_proibidos: frozenset[str] = NOMES_OPACOS_PADRAO
    nomes_permitidos: frozenset[str] = NOMES_PERMITIDOS_PADRAO
    regras_desabilitadas: frozenset[str] = frozenset()
    diretorios_ignorados: frozenset[str] = DIRETORIOS_IGNORADOS_PADRAO
    renomeacoes_sg006: tuple[tuple[str, str], ...] = ()


def _extrair_conjunto_strings(dados: dict[str, object], chave: str) -> frozenset[str]:
    """Extrai um frozenset de strings de uma tabela TOML validando os tipos."""
    valor_bruto = dados.get(chave)
    if valor_bruto is None:
        return frozenset()
    if not isinstance(valor_bruto, list) or not all(isinstance(item, str) for item in valor_bruto):
        raise ValueError(f"Campo '{chave}' em {NOME_ARQUIVO_CONFIGURACAO} deve ser uma lista de strings.")
    return frozenset(item.strip() for item in valor_bruto if item.strip())


def _extrair_renomeacoes_sg006(dados: dict[str, object], origem_descricao: str) -> tuple[tuple[str, str], ...]:
    """Extrai o mapeamento opcional [style-guard.renomeacoes_sg006] validando identificadores."""
    secao_bruta = dados.get("renomeacoes_sg006")
    if secao_bruta is None:
        return ()
    if not isinstance(secao_bruta, dict):
        raise ValueError(f"Campo 'renomeacoes_sg006' em {origem_descricao} deve ser uma tabela chave = valor.")

    pares_validados: list[tuple[str, str]] = []
    for nome_antigo, nome_novo in sorted(secao_bruta.items()):
        if not isinstance(nome_antigo, str) or not isinstance(nome_novo, str):
            raise ValueError(f"Entradas de 'renomeacoes_sg006' em {origem_descricao} devem ser strings.")
        antigo_limpo = nome_antigo.strip()
        novo_limpo = nome_novo.strip()
        if not antigo_limpo.isidentifier() or not novo_limpo.isidentifier():
            raise ValueError(f"Identificador invalido em 'renomeacoes_sg006': '{antigo_limpo}' -> '{novo_limpo}'.")
        if antigo_limpo != novo_limpo:
            pares_validados.append((antigo_limpo, novo_limpo))
    return tuple(pares_validados)


def carregar_configuracao_de_toml(conteudo_toml: str, origem_descricao: str = NOME_ARQUIVO_CONFIGURACAO, regras_ignoradas_cli: tuple[str, ...] = ()) -> ConfiguracaoStyleGuard:
    """Carrega configuracao a partir de texto TOML combinada com regras ignoradas extras."""
    regras_extras = frozenset(codigo.strip().upper() for codigo in regras_ignoradas_cli if codigo.strip())
    dados_toml = tomllib.loads(conteudo_toml)
    secao_bruta = dados_toml.get("style-guard", dados_toml)
    if not isinstance(secao_bruta, dict):
        raise ValueError(f"Secao de configuracao invalida em {origem_descricao}.")

    linhas_minimas = secao_bruta.get("linhas_minimas_duplicacao", LINHAS_MINIMAS_DUPLICACAO)
    if not isinstance(linhas_minimas, int) or isinstance(linhas_minimas, bool) or linhas_minimas < 2:
        raise ValueError(f"Campo 'linhas_minimas_duplicacao' em {origem_descricao} deve ser inteiro >= 2.")

    nomes_opacos_extras = frozenset(
        nome.lower() for nome in _extrair_conjunto_strings(secao_bruta, "nomes_opacos_proibidos")
    )
    nomes_permitidos_extras = _extrair_conjunto_strings(secao_bruta, "nomes_permitidos")
    regras_toml = frozenset(
        codigo.upper() for codigo in _extrair_conjunto_strings(secao_bruta, "regras_desabilitadas")
    )
    diretorios_extras = _extrair_conjunto_strings(secao_bruta, "diretorios_ignorados")
    renomeacoes_sg006 = _extrair_renomeacoes_sg006(secao_bruta, origem_descricao)

    nomes_opacos_finais = (NOMES_OPACOS_PADRAO | nomes_opacos_extras) - frozenset(
        nome.lower() for nome in nomes_permitidos_extras
    )

    return ConfiguracaoStyleGuard(
        linhas_minimas_duplicacao=linhas_minimas,
        nomes_opacos_proibidos=nomes_opacos_finais,
        nomes_permitidos=NOMES_PERMITIDOS_PADRAO | nomes_permitidos_extras,
        regras_desabilitadas=regras_toml | regras_extras,
        diretorios_ignorados=DIRETORIOS_IGNORADOS_PADRAO | diretorios_extras,
        renomeacoes_sg006=renomeacoes_sg006,
    )


def carregar_configuracao(diretorio_raiz: Path, regras_ignoradas_cli: tuple[str, ...] = ()) -> ConfiguracaoStyleGuard:
    """Carrega configuracao de .style-guard.toml (se existir) combinada com flags da CLI."""
    caminho_config = diretorio_raiz / NOME_ARQUIVO_CONFIGURACAO
    regras_cli = frozenset(codigo.strip().upper() for codigo in regras_ignoradas_cli if codigo.strip())

    if not caminho_config.is_file():
        return ConfiguracaoStyleGuard(regras_desabilitadas=regras_cli)

    conteudo_toml = caminho_config.read_bytes().decode("utf-8")
    return carregar_configuracao_de_toml(
        conteudo_toml=conteudo_toml,
        origem_descricao=str(caminho_config),
        regras_ignoradas_cli=regras_ignoradas_cli,
    )
