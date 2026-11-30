"""Extracao de texto: PDF (camada de texto), TXT e fallback para OCR.

Ordem do pipeline:
  1. camada de texto do PDF (rapido, exato)
  2. se vier vazio/curto demais, assume documento escaneado e cai no OCR
  3. sem motor de OCR instalado, devolve o que a camada tinha e explica em `meta`
     - nunca inventa texto
"""
from __future__ import annotations

import io

from . import ocr as ocr_mod
from .config import settings


class ExtracaoError(Exception):
    pass


def texto_de_pdf(dados: bytes) -> tuple[str, int]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        raise ExtracaoError("pypdf nao instalado: pip install pypdf") from exc

    try:
        leitor = PdfReader(io.BytesIO(dados))
    except Exception as exc:
        raise ExtracaoError("PDF invalido ou protegido: %s" % exc) from exc

    paginas = []
    for pagina in leitor.pages:
        try:
            paginas.append(pagina.extract_text() or "")
        except Exception:
            paginas.append("")
    return "\n".join(paginas), len(leitor.pages)


def texto_de_txt(dados: bytes) -> tuple[str, int]:
    for codificacao in ("utf-8", "latin-1"):
        try:
            return dados.decode(codificacao), 1
        except UnicodeDecodeError:
            continue
    raise ExtracaoError("Nao consegui decodificar o texto do arquivo")


# --------------------------------------------------------------- planilhas


def _celula(valor: object) -> str:
    """Normaliza celula: inteiro sem .0, data em ISO, texto limpo."""
    if valor is None:
        return ""
    if isinstance(valor, float) and valor.is_integer():
        return str(int(valor))
    isoformat = getattr(valor, "isoformat", None)
    if callable(isoformat):
        try:
            formatado = isoformat(sep=" ") if hasattr(valor, "hour") else isoformat()
        except TypeError:  # pragma: no cover - date sem separador
            formatado = isoformat()
        return str(formatado)
    return str(valor).strip()


def _parece_cabecalho(valores: list[str]) -> bool:
    """Primeira linha com 2+ rotulos de texto vira cabecalho das colunas."""
    if len(valores) < 2:
        return False
    rotulos = 0
    for valor in valores:
        limpo = valor.strip()
        if not limpo or len(limpo) > 40:
            continue
        if limpo.replace(".", "").replace("-", "").replace("/", "").isdigit():
            continue
        if any(letra.isalpha() for letra in limpo):
            rotulos += 1
    return rotulos >= 2 and rotulos >= len(valores) - 1


def _bloco_de_planilha(nome: str, linhas) -> str:
    """Converte linhas em texto com rotulo de coluna: `CPF: 123...`.

    Sem o rotulo a extracao por regex perde contexto e a confianca cai; com
    `CPF: 123.456.789-09` o mesmo regex que le PDF acerta de primeira.
    """
    partes: list[str] = []
    cabecalho: list[str] | None = None

    for linha in linhas:
        valores = [v for v in (_celula(c) for c in linha) if v]
        if not valores:
            continue
        if cabecalho is None and _parece_cabecalho(valores):
            cabecalho = valores
            partes.append("# %s - colunas: %s" % (nome, " | ".join(valores)))
            continue
        if cabecalho is not None and len(valores) == len(cabecalho):
            partes.append(" | ".join("%s: %s" % (c, v) for c, v in zip(cabecalho, valores)))
        else:
            partes.append(" | ".join(valores))

    if not partes:
        return ""
    return "### Planilha: %s\n%s" % (nome, "\n".join(partes))


def texto_de_xlsx(dados: bytes) -> tuple[str, int]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        raise ExtracaoError("openpyxl nao instalado: pip install openpyxl") from exc

    try:
        pasta = load_workbook(io.BytesIO(dados), read_only=True, data_only=True)
    except Exception as exc:
        raise ExtracaoError("Planilha .xlsx invalida ou protegida: %s" % exc) from exc

    try:
        blocos = [
            _bloco_de_planilha(aba.title, aba.iter_rows(values_only=True))
            for aba in pasta.worksheets
        ]
        abas = len(pasta.worksheets)
    finally:
        pasta.close()

    texto = "\n\n".join(bloco for bloco in blocos if bloco.strip())
    return texto, max(abas, 1)


def texto_de_xls(dados: bytes) -> tuple[str, int]:
    try:
        import xlrd
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        raise ExtracaoError("xlrd nao instalado: pip install xlrd") from exc

    try:
        livro = xlrd.open_workbook(file_contents=dados)
    except Exception as exc:
        raise ExtracaoError("Planilha .xls invalida ou protegida: %s" % exc) from exc

    blocos = [
        _bloco_de_planilha(aba.name, (aba.row_values(i) for i in range(aba.nrows)))
        for aba in livro.sheets()
    ]
    texto = "\n\n".join(bloco for bloco in blocos if bloco.strip())
    return texto, max(livro.nsheets, 1)


def extrair_texto(nome_arquivo: str, dados: bytes) -> tuple[str, int]:
    """Devolve (texto, paginas) SEM OCR. Mantido para compatibilidade."""
    nome = (nome_arquivo or "").lower()
    if nome.endswith(".pdf"):
        return texto_de_pdf(dados)
    if nome.endswith((".xlsx", ".xlsm")):
        return texto_de_xlsx(dados)
    if nome.endswith(".xls"):
        return texto_de_xls(dados)
    if nome.endswith((".txt", ".csv", ".md")):
        return texto_de_txt(dados)
    raise ExtracaoError("Formato nao suportado: use PDF, TXT, CSV, MD, XLSX ou XLS")


def precisa_ocr(texto: str) -> bool:
    """Camada de texto praticamente vazia = documento escaneado."""
    return len((texto or "").strip()) < settings.ocr_min_caracteres


def extrair_texto_com_ocr(nome_arquivo: str, dados: bytes) -> tuple[str, int, dict]:
    """Pipeline completo: camada de texto -> OCR quando necessario.

    Devolve (texto, paginas, meta). `meta` diz de onde veio o texto, para log e
    metrica - sem isso fica impossivel saber se o OCR rodou ou foi descartado.
    """
    texto, paginas = extrair_texto(nome_arquivo, dados)
    meta: dict = {"fonte": "camada_texto", "ocr": False}

    nome = (nome_arquivo or "").lower()
    if not settings.ocr_ativo or not nome.endswith(".pdf"):
        return texto, paginas, meta
    if not precisa_ocr(texto):
        return texto, paginas, meta

    try:
        texto_ocr, paginas_ocr, meta_ocr = ocr_mod.texto_de_pdf_ocr(
            dados,
            dpi=settings.ocr_dpi,
            max_paginas=settings.ocr_max_paginas,
            rotacao_auto=settings.ocr_rotacao_auto,
        )
    except ocr_mod.OcrIndisponivel as exc:
        meta.update({"ocr": False, "ocr_erro": str(exc)})
        return texto, paginas, meta
    except Exception as exc:  # OCR quebrou: nao derruba a extracao
        meta.update({"ocr": False, "ocr_erro": "falha no OCR: %s" % exc})
        return texto, paginas, meta

    meta.update(meta_ocr)
    meta["fonte"] = "ocr"
    meta["ocr"] = True

    if len(texto_ocr.strip()) <= len(texto.strip()):
        meta["fonte"] = "camada_texto"
        meta["ocr_descartado"] = True
        return texto, paginas, meta

    return texto_ocr, paginas_ocr or paginas, meta
