"""Integracao com git diff e git status para filtrar apenas linhas alteradas."""

from pathlib import Path
import re
import subprocess

from modelos import ViolacaoEstilo

PADRAO_HUNK_GIT = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _executar_git(diretorio_trabalho: Path, argumentos: list[str]) -> str:
    """Executa um subcomando git e retorna stdout ou levanta RuntimeError."""
    try:
        processo = subprocess.run(
            ["git", *argumentos],
            cwd=diretorio_trabalho,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as erro_os:
        raise RuntimeError(f"Falha ao executar git: {erro_os}") from erro_os

    if processo.returncode != 0:
        mensagem_erro = processo.stderr.strip() or f"codigo {processo.returncode}"
        raise RuntimeError(f"Comando git {' '.join(argumentos)} falhou: {mensagem_erro}")
    return processo.stdout


def obter_raiz_repositorio_git(diretorio_inicial: Path) -> Path:
    """Resolve o diretorio raiz do repositorio git contendo o caminho informado."""
    saida = _executar_git(diretorio_inicial, ["rev-parse", "--show-toplevel"])
    return Path(saida.strip()).resolve()


def _parsear_diff_unificado(saida_diff: str, raiz_git: Path) -> dict[Path, set[int]]:
    """Extrai o mapa de arquivo -> conjunto de linhas adicionadas/modificadas do diff."""
    linhas_por_arquivo: dict[Path, set[int]] = {}
    arquivo_atual: Path | None = None

    for linha in saida_diff.splitlines():
        if linha.startswith("+++ "):
            alvo = linha[4:].strip()
            if alvo == "/dev/null":
                arquivo_atual = None
                continue
            caminho_relativo = alvo[2:] if alvo.startswith("b/") else alvo
            arquivo_atual = (raiz_git / caminho_relativo).resolve()
            linhas_por_arquivo.setdefault(arquivo_atual, set())
            continue

        if arquivo_atual is None or not linha.startswith("@@ "):
            continue

        correspondencia = PADRAO_HUNK_GIT.match(linha)
        if correspondencia is None:
            continue

        inicio = int(correspondencia.group(1))
        quantidade_texto = correspondencia.group(2)
        quantidade = 1 if quantidade_texto is None else int(quantidade_texto)
        if quantidade <= 0:
            continue
        linhas_por_arquivo[arquivo_atual].update(range(inicio, inicio + quantidade))

    return linhas_por_arquivo


def obter_linhas_alteradas_git(diretorio_inicial: Path, apenas_staged: bool) -> dict[Path, set[int] | None]:
    """Retorna arquivos e linhas alteradas (None indica arquivo untracked completo)."""
    raiz_git = obter_raiz_repositorio_git(diretorio_inicial)
    argumentos_diff = ["diff", "--unified=0", "--no-color"]
    if apenas_staged:
        argumentos_diff.append("--cached")
    else:
        argumentos_diff.append("HEAD")

    # Fallback para repositorios sem commit inicial ainda
    try:
        saida_diff = _executar_git(raiz_git, argumentos_diff)
    except RuntimeError:
        if apenas_staged:
            raise
        saida_diff = _executar_git(raiz_git, ["diff", "--unified=0", "--no-color"])

    mapa_alteracoes: dict[Path, set[int] | None] = {
        caminho: linhas
        for caminho, linhas in _parsear_diff_unificado(saida_diff, raiz_git).items()
        if linhas
    }

    if not apenas_staged:
        saida_untracked = _executar_git(raiz_git, ["ls-files", "--others", "--exclude-standard"])
        for linha_caminho in saida_untracked.splitlines():
            caminho_limpo = linha_caminho.strip()
            if caminho_limpo:
                caminho_resolvido = (raiz_git / caminho_limpo).resolve()
                if caminho_resolvido.is_file():
                    mapa_alteracoes[caminho_resolvido] = None

    return mapa_alteracoes


def violacao_atinge_linhas_alteradas(violacao: ViolacaoEstilo, linhas_alteradas: set[int] | None) -> bool:
    """Verifica se uma violacao toca ao menos uma linha alterada no diff."""
    if linhas_alteradas is None:
        return True
    if violacao.linha in linhas_alteradas:
        return True
    if violacao.linha_fim is not None and violacao.linha_fim >= violacao.linha:
        for numero_linha in range(violacao.linha, violacao.linha_fim + 1):
            if numero_linha in linhas_alteradas:
                return True
    for linha_ocorrencia in violacao.linhas_ocorrencias:
        if linha_ocorrencia in linhas_alteradas:
            return True
    return False
