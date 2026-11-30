"""Testes da camada de OCR.

Nada aqui depende de motor de OCR de verdade: o motor e' substituido por um
falso, para o teste rodar em CI sem baixar modelo de 100 MB. O teste de
ponta-a-ponta com OCR real fica atras de OCR_TESTE_REAL=1.
"""
from __future__ import annotations

import importlib.util
import io
import os

import pytest

from app import extraction, ocr
from app.config import settings


TEM_PIL = importlib.util.find_spec("PIL") is not None
TEM_PYMUPDF = importlib.util.find_spec("pymupdf") is not None

precisa_pil = pytest.mark.skipif(not TEM_PIL, reason="pillow nao instalado")
precisa_pdf = pytest.mark.skipif(not TEM_PYMUPDF, reason="pymupdf nao instalado")


def texto_ruim(n: int = 60) -> str:
    return "xq zz wk " * n


def texto_bom() -> str:
    return (
        "NOME: JOAO DA SILVA\nCPF: 435.004.468-09\n"
        "PROCESSO: 3/2024 SEI: 140.1234/2024\nDATA: 11/03/2024\n"
    )


# ---------------------------------------------------------------- pontuacao


def test_pontuar_texto_com_palavras_chave_vence_ruido():
    assert ocr.pontuar(texto_bom()) > ocr.pontuar(texto_ruim())


def test_pontuar_texto_vazio_e_zero():
    assert ocr.pontuar("") == 0.0


def test_pontuar_distingue_invertido_sem_palavra_chave():
    # leitura de pagina de cabeca para baixo: sem palavra reconhecivel
    assert ocr.pontuar("||| ### $$$ %%%") < ocr.LIMIAR_ROTACAO


# ---------------------------------------------------------------- decisao de OCR


def test_precisa_ocr_com_camada_vazia():
    assert extraction.precisa_ocr("") is True
    assert extraction.precisa_ocr("   \n  ") is True


def test_precisa_ocr_com_texto_de_verdade():
    assert extraction.precisa_ocr(texto_bom() * 3) is False


# ---------------------------------------------------------------- rotacao


def _png_branco(largura=200, altura=100):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (largura, altura), "white").save(buf, format="PNG")
    return buf.getvalue()


@precisa_pil
def test_ocr_pagina_nao_gira_quando_texto_e_bom(monkeypatch):
    chamadas = []

    def falso(png):
        chamadas.append(png)
        return texto_bom()

    monkeypatch.setattr(ocr, "_ocr_bytes", falso)
    resultado = ocr.ocr_pagina(_png_branco())

    assert resultado["angulo"] == 0
    assert resultado["leituras"] == 1
    assert len(chamadas) == 1


@precisa_pil
def test_ocr_pagina_detecta_pagina_invertida(monkeypatch):
    def falso(png):
        # a "pagina" so' tem texto legivel quando passada girada de 180
        if png is not None and getattr(falso, "girou", False):
            return texto_bom()
        return texto_ruim()

    # simula: primeira leitura ruim, segunda (apos girar) boa
    estado = {"n": 0}

    def motor(png):
        estado["n"] += 1
        return texto_ruim() if estado["n"] == 1 else texto_bom()

    monkeypatch.setattr(ocr, "_ocr_bytes", motor)
    resultado = ocr.ocr_pagina(_png_branco())

    assert resultado["angulo"] == 180
    assert resultado["leituras"] == 2
    assert resultado["score"] > ocr.LIMIAR_ROTACAO


@precisa_pil
def test_ocr_pagina_sem_rotacao_auto_faz_uma_leitura(monkeypatch):
    chamadas = []
    monkeypatch.setattr(ocr, "_ocr_bytes", lambda png: chamadas.append(1) or texto_ruim())

    resultado = ocr.ocr_pagina(_png_branco(), rotacao_auto=False)

    assert resultado["angulo"] == 0
    assert resultado["leituras"] == 1
    assert len(chamadas) == 1


@precisa_pil
def test_girar_png_90_troca_dimensoes():
    from PIL import Image

    girado = ocr.girar_png(_png_branco(200, 100), 90)
    largura, altura = Image.open(io.BytesIO(girado)).size
    assert (largura, altura) == (100, 200)


@precisa_pil
def test_girar_png_zero_devolve_original():
    png = _png_branco()
    assert ocr.girar_png(png, 0) is png


# ---------------------------------------------------------------- pipeline


def _pdf_com_texto(linhas=None) -> bytes:
    """PDF com camada de texto de verdade."""
    import pymupdf

    doc = pymupdf.open()
    pagina = doc.new_page()
    pagina.insert_text((72, 100), (linhas or texto_bom())[:900], fontsize=11)
    dados = doc.tobytes()
    doc.close()
    return dados


def _pdf_escaneado(linhas=None) -> bytes:
    """PDF so' com imagem: sem camada de texto, como sai do scanner."""
    import pymupdf
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (1000, 300), "white")
    desenho = ImageDraw.Draw(img)
    desenho.text((40, 60), (linhas or texto_bom())[:120], fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    doc = pymupdf.open()
    pagina = doc.new_page(width=595, height=200)
    pagina.insert_image(pymupdf.Rect(0, 0, 595, 200), stream=buf.getvalue())
    dados = doc.tobytes()
    doc.close()
    return dados


@precisa_pdf
def test_pdf_com_camada_nao_chama_ocr(monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError("OCR nao deveria ser chamado")

    monkeypatch.setattr(ocr, "texto_de_pdf_ocr", explode)
    texto, paginas, meta = extraction.extrair_texto_com_ocr("doc.pdf", _pdf_com_texto())

    assert "JOAO" in texto
    assert paginas == 1
    assert meta["fonte"] == "camada_texto"
    assert meta["ocr"] is False


@precisa_pdf
def test_pdf_escaneado_usa_ocr(monkeypatch):
    def falso(dados, dpi=200, max_paginas=None, rotacao_auto=True):
        return texto_bom(), 1, {
            "motor": "falso",
            "dpi": dpi,
            "paginas_ocr": 1,
            "rotacoes": [180],
            "leituras": 2,
            "girou": 1,
        }

    monkeypatch.setattr(ocr, "texto_de_pdf_ocr", falso)
    texto, paginas, meta = extraction.extrair_texto_com_ocr("scan.pdf", _pdf_escaneado())

    assert "CPF" in texto
    assert meta["fonte"] == "ocr"
    assert meta["ocr"] is True
    assert meta["rotacoes"] == [180]


@precisa_pdf
def test_sem_motor_de_ocr_nao_quebra(monkeypatch):
    def indisponivel(*args, **kwargs):
        raise ocr.OcrIndisponivel("nenhum motor instalado")

    monkeypatch.setattr(ocr, "texto_de_pdf_ocr", indisponivel)
    texto, paginas, meta = extraction.extrair_texto_com_ocr("scan.pdf", _pdf_escaneado())

    assert texto.strip() == ""
    assert meta["ocr"] is False
    assert "nenhum motor" in meta["ocr_erro"]


@precisa_pdf
def test_ocr_que_falha_nao_derruba_extracao(monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("bug no motor")

    monkeypatch.setattr(ocr, "texto_de_pdf_ocr", explode)
    texto, paginas, meta = extraction.extrair_texto_com_ocr("scan.pdf", _pdf_escaneado())

    assert meta["ocr"] is False
    assert "falha no OCR" in meta["ocr_erro"]


@precisa_pdf
def test_ocr_desligado_por_configuracao(monkeypatch):
    class ConfigDesligada:
        ocr_ativo = False
        ocr_dpi = 200
        ocr_max_paginas = None
        ocr_rotacao_auto = True
        ocr_min_caracteres = 40

    monkeypatch.setattr(extraction, "settings", ConfigDesligada())
    monkeypatch.setattr(ocr, "texto_de_pdf_ocr", lambda *a, **k: pytest.fail("nao deveria rodar"))

    _texto, _paginas, meta = extraction.extrair_texto_com_ocr("scan.pdf", _pdf_escaneado())
    assert meta["ocr"] is False


# ---------------------------------------------------------------- OCR real


@precisa_pil
@precisa_pdf
@pytest.mark.skipif(
    os.getenv("OCR_TESTE_REAL") != "1" or ocr.motor_disponivel() is None,
    reason="OCR real desligado (use OCR_TESTE_REAL=1 com rapidocr instalado)",
)
def test_ocr_real_le_cpf_de_pdf_escaneado():
    from PIL import Image, ImageDraw, ImageFont

    try:
        fonte = ImageFont.truetype(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 30
        )
    except Exception:
        pytest.skip("fonte DejaVu indisponivel")

    img = Image.new("RGB", (900, 220), "white")
    desenho = ImageDraw.Draw(img)
    desenho.text((30, 40), "Nome: JOAO DA SILVA", fill="black", font=fonte)
    desenho.text((30, 90), "CPF: 435.004.468-09", fill="black", font=fonte)
    desenho.text((30, 140), "Processo: 3/2024", fill="black", font=fonte)
    buf = io.BytesIO()
    img.save(buf, format="PNG")

    import pymupdf

    doc = pymupdf.open()
    pagina = doc.new_page(width=595, height=200)
    pagina.insert_image(pymupdf.Rect(0, 0, 595, 200), stream=buf.getvalue())
    dados = doc.tobytes()
    doc.close()

    texto, _paginas, meta = extraction.extrair_texto_com_ocr("scan.pdf", dados)

    assert meta["ocr"] is True
    assert "435" in texto
    assert "2024" in texto


# ------------------------------------------------------- motor ausente


def test_motor_ausente_retorna_none(monkeypatch):
    """Ambiente sem RapidOCR e sem Tesseract: nao deve explodir no import."""
    import builtins

    real_import = builtins.__import__

    def sem_motores(nome, *args, **kwargs):
        if nome in ("rapidocr_onnxruntime", "pytesseract"):
            raise ImportError("nao instalado")
        return real_import(nome, *args, **kwargs)

    monkeypatch.setattr(ocr, "_motor", None)
    monkeypatch.setattr(ocr, "_motor_nome", None)
    monkeypatch.setattr(builtins, "__import__", sem_motores)

    assert ocr.motor_disponivel() is None
    with pytest.raises(ocr.OcrIndisponivel):
        ocr._ocr_bytes(b"nao importa")


@precisa_pdf
def test_pdf_invalido_no_render_levanta_value_error():
    with pytest.raises(ValueError):
        ocr.renderizar_paginas(b"isto nao e um pdf")
