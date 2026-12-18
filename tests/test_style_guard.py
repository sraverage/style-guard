"""Suite de testes unitarios, integracao git/CLI e auto-auditoria do style-guard."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

RAIZ_PROJETO = Path(__file__).resolve().parent.parent
DIRETORIO_SCRIPTS = RAIZ_PROJETO / "scripts"
if str(DIRETORIO_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(DIRETORIO_SCRIPTS))

from modelos import ConfiguracaoStyleGuard, ViolacaoEstilo, carregar_configuracao
from regras_genericas import verificar_arquivo_nao_python, verificar_duplicacao_blocos
from regras_python import verificar_arquivo_python
from style_guard import main as executar_cli


def _executar_git_teste(diretorio: Path, argumentos: list[str]) -> None:
    """Executa comando git em repositorio temporario de teste."""
    subprocess.run(["git", *argumentos], cwd=diretorio, check=True, capture_output=True, text=True)


def _inicializar_repo_teste(diretorio: Path) -> None:
    """Inicializa repositorio git com usuario configurado para commits de teste."""
    _executar_git_teste(diretorio, ["init", "-b", "main"])
    _executar_git_teste(diretorio, ["config", "user.email", "teste@exemplo.com"])
    _executar_git_teste(diretorio, ["config", "user.name", "Teste"])


def _filtrar_por_regra(violacoes: list[ViolacaoEstilo], codigo_regra: str) -> list[ViolacaoEstilo]:
    """Filtra violacoes por codigo de regra."""
    return [violacao for violacao in violacoes if violacao.codigo_regra == codigo_regra]


def test_sg001_ignora_quatro_linhas_e_detecta_cinco_ou_mais_agrupadas() -> None:
    codigo_quatro_linhas = "\n".join(
        [
            "def funcao_alfa() -> int:",
            "    total_alfa = 1",
            "    total_alfa += 2",
            "    total_alfa += 3",
            "    return total_alfa",
            "",
            "def funcao_beta() -> int:",
            "    total_alfa = 1",
            "    total_alfa += 2",
            "    total_alfa += 3",
            "    return total_alfa",
        ]
    )
    violacoes_quatro = verificar_duplicacao_blocos([(Path("quatro.py"), codigo_quatro_linhas)], ConfiguracaoStyleGuard())
    assert violacoes_quatro == []

    bloco_repetido = [
        "    acumulador = 10",
        "    acumulador += 20",
        "    acumulador += 30",
        "    acumulador += 40",
        "    acumulador += 50",
        "    return acumulador",
    ]
    codigo_seis_linhas = "\n".join(
        [
            "def bloco_um() -> int:",
            *bloco_repetido,
            "",
            "# comentario entre blocos",
            "def bloco_dois() -> int:",
            *bloco_repetido,
        ]
    )
    violacoes_seis = verificar_duplicacao_blocos([(Path("seis.py"), codigo_seis_linhas)], ConfiguracaoStyleGuard())
    assert len(violacoes_seis) == 1
    assert violacoes_seis[0].codigo_regra == "SG001"
    assert violacoes_seis[0].linha == 11
    assert violacoes_seis[0].linha_fim == 16
    assert "bloco de 6 linhas" in violacoes_seis[0].mensagem


def test_sg001_detecta_duplicacao_entre_arquivos_distintos() -> None:
    trecho_comum = "\n".join(
        [
            "soma_parcial = 1",
            "soma_parcial += 2",
            "soma_parcial += 3",
            "soma_parcial += 4",
            "soma_parcial += 5",
        ]
    )
    violacoes = verificar_duplicacao_blocos(
        [(Path("modulo_a.py"), trecho_comum), (Path("modulo_b.py"), trecho_comum)],
        ConfiguracaoStyleGuard(),
    )
    assert len(violacoes) == 1
    assert violacoes[0].caminho_arquivo == "modulo_b.py"
    assert "modulo_a.py:L1-L5" in violacoes[0].mensagem


@pytest.mark.parametrize(
    ("trecho_python", "deve_falhar"),
    [
        ("try:\n    pass\nexcept:\n    pass\n", True),
        ("try:\n    pass\nexcept Exception:\n    pass\n", True),
        ("try:\n    pass\nexcept BaseException:\n    pass\n", True),
        ("try:\n    pass\nexcept (ValueError, Exception):\n    pass\n", True),
        ("try:\n    pass\nexcept ValueError:\n    pass\n", False),
    ],
)
def test_sg002_excecao_generica_python(trecho_python: str, deve_falhar: bool) -> None:
    violacoes = _filtrar_por_regra(
        verificar_arquivo_python(Path("exemplo.py"), trecho_python, ConfiguracaoStyleGuard()),
        "SG002",
    )
    assert bool(violacoes) is deve_falhar


@pytest.mark.parametrize(
    ("extensao", "trecho_codigo", "deve_falhar"),
    [
        (".ts", "try { rodar(); } catch (erro) {}\n", True),
        (".ts", "try { rodar(); } catch (erro) {\n  console.error(erro);\n}\n", False),
        (".cpp", "try { rodar(); } catch (...) { tratar(); }\n", True),
    ],
)
def test_sg002_excecao_generica_nao_python(extensao: str, trecho_codigo: str, deve_falhar: bool) -> None:
    violacoes = _filtrar_por_regra(
        verificar_arquivo_nao_python(Path(f"exemplo{extensao}"), trecho_codigo, ConfiguracaoStyleGuard()),
        "SG002",
    )
    assert bool(violacoes) is deve_falhar


def test_sg003_supressao_linter_em_comentarios_e_ignora_strings() -> None:
    codigo_python = "\n".join(
        [
            'texto_literal = "# type: ignore e # noqa"',
            "numero_valido = 1  # type: ignore[assignment]",
            "outro_valido = 2  # noqa: E501",
            "terceiro_valido = 3  # pyright: ignore",
        ]
    )
    violacoes_py = _filtrar_por_regra(
        verificar_arquivo_python(Path("supressao.py"), codigo_python, ConfiguracaoStyleGuard()),
        "SG003",
    )
    assert [violacao.linha for violacao in violacoes_py] == [2, 3, 4]

    codigo_ts = "\n".join(
        [
            'const aviso = "// @ts-ignore";',
            "// @ts-ignore",
            "/* eslint-disable no-console */",
            "// NOLINTNEXTLINE",
        ]
    )
    violacoes_ts = _filtrar_por_regra(
        verificar_arquivo_nao_python(Path("supressao.ts"), codigo_ts, ConfiguracaoStyleGuard()),
        "SG003",
    )
    assert [violacao.linha for violacao in violacoes_ts] == [2, 3, 4]


@pytest.mark.parametrize(
    ("assinatura", "deve_falhar"),
    [
        ("def calcular(tol: float = 1e-6) -> float:\n    return tol\n", True),
        ("def calcular(eps: float) -> float:\n    return eps\n", True),
        ("def calcular(erro_tol: float) -> float:\n    return erro_tol\n", True),
        ("def calcular(fator_escala: float) -> float:\n    return fator_escala\n", False),
    ],
)
def test_sg004_parametro_tolerancia(assinatura: str, deve_falhar: bool) -> None:
    violacoes = _filtrar_por_regra(
        verificar_arquivo_python(Path("tolerancia.py"), assinatura, ConfiguracaoStyleGuard()),
        "SG004",
    )
    assert bool(violacoes) is deve_falhar


def test_sg005_assinatura_multilinha_e_casos_validos_em_linha_unica() -> None:
    codigo = "\n".join(
        [
            'def valida_linha_unica(mapa: dict[str, int] | None = None) -> tuple[int, int]:',
            '    """Docstring',
            '    multilinha no corpo nao dispara SG005."""',
            "    return (1, 2)",
            "",
            "def invalida_quebrada(",
            "    primeiro_valor: int,",
            "    segundo_valor: int,",
            ") -> int:",
            "    return primeiro_valor + segundo_valor",
            "",
            "async def async_invalida(",
            "    entrada: str,",
            ") -> str:",
            "    return entrada",
        ]
    )
    violacoes = _filtrar_por_regra(
        verificar_arquivo_python(Path("assinaturas.py"), codigo, ConfiguracaoStyleGuard()),
        "SG005",
    )
    assert [(violacao.identificador, violacao.linha, violacao.linha_fim) for violacao in violacoes] == [
        ("invalida_quebrada", 6, 9),
        ("async_invalida", 12, 14),
    ]


def test_sg006_agrupa_ocorrencias_por_escopo_e_permite_especiais() -> None:
    codigo = "\n".join(
        [
            "class Calculadora:",
            "    def __init__(self, fator_inicial: int) -> None:",
            "        self.res = fator_inicial",
            "",
            "    def somar(self, x: int) -> int:",
            "        res = x + self.res",
            "        for _ in range(2):",
            "            res += 1",
            "        return res",
        ]
    )
    violacoes = _filtrar_por_regra(
        verificar_arquivo_python(Path("escopos.py"), codigo, ConfiguracaoStyleGuard()),
        "SG006",
    )
    mapa_por_identificador = {violacao.identificador: violacao for violacao in violacoes}
    assert set(mapa_por_identificador.keys()) == {"x", "res"}

    violacao_x = mapa_por_identificador["x"]
    assert violacao_x.escopo == "Calculadora.somar()"
    assert violacao_x.linhas_ocorrencias == (5, 6)

    violacao_res = mapa_por_identificador["res"]
    assert violacao_res.escopo == "Calculadora.somar()"
    assert violacao_res.linhas_ocorrencias == (6, 8, 9)


def test_configuracao_toml_personaliza_regras(tmp_path: Path) -> None:
    arquivo_toml = tmp_path / ".style-guard.toml"
    arquivo_toml.write_text(
        "\n".join(
            [
                "[style-guard]",
                "linhas_minimas_duplicacao = 6",
                'nomes_opacos_proibidos = ["aux"]',
                'nomes_permitidos = ["res"]',
                'regras_desabilitadas = ["SG002"]',
            ]
        ),
        encoding="utf-8",
    )
    configuracao = carregar_configuracao(tmp_path, ("SG004",))
    assert configuracao.linhas_minimas_duplicacao == 6
    assert "aux" in configuracao.nomes_opacos_proibidos
    assert "res" not in configuracao.nomes_opacos_proibidos
    assert "res" in configuracao.nomes_permitidos
    assert configuracao.regras_desabilitadas == frozenset({"SG002", "SG004"})


def test_cli_diff_e_staged_filtram_apenas_linhas_alteradas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _inicializar_repo_teste(tmp_path)
    arquivo_py = tmp_path / "servico.py"
    arquivo_py.write_text(
        "def legado() -> int:\n    res = 1\n    return res\n",
        encoding="utf-8",
    )
    _executar_git_teste(tmp_path, ["add", "servico.py"])
    _executar_git_teste(tmp_path, ["commit", "-m", "commit inicial"])

    monkeypatch.chdir(tmp_path)

    # Sem alteracoes: diff limpo mesmo com violacao antiga
    assert executar_cli(["--diff"]) == 0
    assert capsys.readouterr().out == ""

    # Alterando apenas linha limpa: violacao antiga continua filtrada
    arquivo_py.write_text(
        "def legado() -> int:\n    res = 1\n    return res\n\ndef novo_metodo(valor_entrada: int) -> int:\n    return valor_entrada\n",
        encoding="utf-8",
    )
    assert executar_cli(["--diff"]) == 0
    capsys.readouterr()

    # Introduzindo violacao em nova linha e colocando no staged
    arquivo_py.write_text(
        "def legado() -> int:\n    res = 1\n    return res\n\ndef novo_metodo(\n    valor_entrada: int,\n) -> int:\n    return valor_entrada\n",
        encoding="utf-8",
    )
    _executar_git_teste(tmp_path, ["add", "servico.py"])
    codigo_staged = executar_cli(["--staged", "--format", "json"])
    assert codigo_staged == 1
    carga_json = json.loads(capsys.readouterr().out)
    assert carga_json["total"] == 1
    assert carga_json["violacoes"][0]["codigo_regra"] == "SG005"


def test_cli_saida_compacta_e_codigos_de_erro(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    arquivo_sujo = tmp_path / "sujo.py"
    arquivo_sujo.write_text("def ruim(tol: float) -> float:\n    return tol\n", encoding="utf-8")

    codigo_violacao = executar_cli([str(arquivo_sujo)])
    assert codigo_violacao == 1
    saida = capsys.readouterr().out
    assert "SG004" in saida
    assert "tol" in saida

    codigo_ignorado = executar_cli(["--ignorar-regra", "SG004", str(arquivo_sujo)])
    assert codigo_ignorado == 0
    assert capsys.readouterr().out == ""

    codigo_inexistente = executar_cli([str(tmp_path / "nao_existe.py")])
    assert codigo_inexistente == 2


def test_auto_auditoria_style_guard_sem_violacoes() -> None:
    """Garante que o proprio codigo e os testes do style-guard passam com zero violacoes."""
    processo = subprocess.run(
        ["style-guard", "--format", "json", str(RAIZ_PROJETO / "scripts"), str(RAIZ_PROJETO / "tests")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert processo.returncode == 0, processo.stdout + processo.stderr
    carga = json.loads(processo.stdout)
    assert carga["total"] == 0
