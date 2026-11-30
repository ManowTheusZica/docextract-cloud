"""Camada de OCR: PDF escaneado, deteccao de pagina invertida e escolha de motor.

O ponto central deste modulo: PDF de scanner nao tem camada de texto, e' so'
imagem. Sem OCR o texto sai vazio e a extracao de campos falha silenciosamente.
Aqui a gente transforma pagina em imagem, passa no motor de OCR e - o detalhe
que a maioria dos projetos esquece - detecta quando a pagina esta de cabeca
para baixo (comum em digitalizacao de processo).

Motores suportados, em ordem de preferencia:
  1. rapidocr-onnxruntime  (pip puro, sem binario de sistema)
  2. pytesseract           (precisa do binario tesseract no PATH)

Se nenhum estiver disponivel, o modulo levanta OcrIndisponivel em vez de
devolver texto vazio e fingir que deu certo.
"""
from __future__ import annotations

import io
import threading

PALAVRAS_CHAVE = (
    "nome", "cpf", "rg", "cnh", "registro", "processo", "sei", "protocolo",
    "data", "endereco", "endereço", "municipio", "município", "bairro", "cep",
    "uf", "nascimento", "filiacao", "filiação", "documento", "certidao",
    "certidão", "detran", "requerimento", "assinatura", "valor", "total",
)

# Abaixo disso o texto lido e' considerado ruim e a pagina e' testada invertida.
LIMIAR_ROTACAO = 2.0

_motor = None
_motor_nome = None
_trava = threading.Lock()


class OcrIndisponivel(Exception):
    """Nenhum motor de OCR instalado neste ambiente."""


def _carregar_motor():
    """Carrega o primeiro motor disponivel (singleton, thread-safe)."""
    global _motor, _motor_nome
    with _trava:
        if _motor is not None:
            return _motor_nome, _motor
        try:
            from rapidocr_onnxruntime import RapidOCR

            _motor = RapidOCR()
            _motor_nome = "rapidocr"
            return _motor_nome, _motor
        except Exception:
            pass
        try:
            import pytesseract  # noqa: F401

            pytesseract.get_tesseract_version()
            _motor = pytesseract
            _motor_nome = "tesseract"
            return _motor_nome, _motor
        except Exception:
            pass
        raise OcrIndisponivel(
            "Nenhum motor de OCR instalado. Use: pip install rapidocr-onnxruntime "
            "opencv-python-headless pillow numpy pymupdf"
        )


def motor_disponivel() -> str | None:
    """Nome do motor que sera usado, ou None se nao houver nenhum."""
    try:
        nome, _ = _carregar_motor()
        return nome
    except OcrIndisponivel:
        return None


def pontuar(texto: str) -> float:
    """Score de legibilidade: palavras-chave encontradas + proporcao de letras.

    Serve para comparar duas leituras da MESMA pagina (normal e invertida) e
    ficar com a melhor. Pagina de cabeca para baixo produz texto sem sentido,
    entao o score cai.
    """
    if not texto:
        return 0.0
    baixo = texto.lower()
    acertos = sum(1 for p in PALAVRAS_CHAVE if p in baixo)
    letras = sum(1 for c in texto if c.isalpha())
    proporcao = letras / max(1, len(texto))
    return float(acertos) + proporcao


def _ocr_bytes(png: bytes) -> str:
    """Roda o motor escolhido numa imagem PNG e devolve o texto."""
    nome, motor = _carregar_motor()
    if nome == "rapidocr":
        import numpy as np
        from PIL import Image

        img = Image.open(io.BytesIO(png)).convert("RGB")
        resultado, _ = motor(np.array(img))
        if not resultado:
            return ""
        linhas = []
        for item in resultado:
            if len(item) >= 2:
                linhas.append(item[1])
        return "\n".join(linhas)
    # tesseract
    from PIL import Image

    img = Image.open(io.BytesIO(png)).convert("RGB")
    return motor.image_to_string(img, lang="por")


def renderizar_paginas(dados: bytes, dpi: int = 200, max_paginas: int | None = None):
    """PDF -> lista de PNGs (uma por pagina)."""
    try:
        import pymupdf
    except ImportError:  # pragma: no cover
        try:
            import fitz as pymupdf  # type: ignore
        except ImportError as exc:
            raise OcrIndisponivel("pymupdf nao instalado: pip install pymupdf") from exc

    try:
        doc = pymupdf.open(stream=dados, filetype="pdf")
    except Exception as exc:
        raise ValueError("PDF invalido para OCR: %s" % exc) from exc

    escala = dpi / 72.0
    paginas = []
    for indice, pagina in enumerate(doc):
        if max_paginas is not None and indice >= max_paginas:
            break
        pix = pagina.get_pixmap(matrix=pymupdf.Matrix(escala, escala))
        paginas.append(pix.tobytes("png"))
    doc.close()
    return paginas


def girar_png(png: bytes, angulo: int) -> bytes:
    from PIL import Image

    img = Image.open(io.BytesIO(png))
    if angulo % 360 == 0:
        return png
    saida = io.BytesIO()
    img.rotate(-angulo, expand=True).save(saida, format="PNG")
    return saida.getvalue()


def ocr_pagina(png: bytes, rotacao_auto: bool = True) -> dict:
    """OCR de uma pagina, testando rotacoes quando a leitura sai ruim.

    Custo: 1 leitura no caminho normal. So' gasta a segunda (e a terceira)
    quando o score indica que o texto nao faz sentido.
    """
    if not rotacao_auto:
        texto = _ocr_bytes(png)
        return {"texto": texto, "angulo": 0, "score": pontuar(texto), "leituras": 1}

    texto = _ocr_bytes(png)
    melhor = {"texto": texto, "angulo": 0, "score": pontuar(texto)}
    leituras = 1

    if melhor["score"] < LIMIAR_ROTACAO:
        # ordem dos testes: 180 primeiro (o caso mais comum em scanner),
        # depois 90/270 (pagina digitalizada deitada). Nao da' para confiar
        # no formato da imagem: pagina A4 deitada e' paisagem, mas o scanner
        # pode salvar com as dimensoes trocadas. Testa e decide pelo score.
        candidatos = [180, 90, 270]
        for angulo in candidatos:
            texto_alt = _ocr_bytes(girar_png(png, angulo))
            leituras += 1
            score = pontuar(texto_alt)
            if score > melhor["score"]:
                melhor = {"texto": texto_alt, "angulo": angulo, "score": score}
            if melhor["score"] >= LIMIAR_ROTACAO:
                break

    melhor["leituras"] = leituras
    return melhor


def texto_de_pdf_ocr(dados: bytes, dpi: int = 200, max_paginas: int | None = None,
                     rotacao_auto: bool = True) -> tuple[str, int, dict]:
    """PDF escaneado -> (texto, paginas, meta)."""
    paginas_png = renderizar_paginas(dados, dpi=dpi, max_paginas=max_paginas)
    textos = []
    rotacoes = []
    leituras = 0
    for png in paginas_png:
        resultado = ocr_pagina(png, rotacao_auto=rotacao_auto)
        textos.append(resultado["texto"])
        rotacoes.append(resultado["angulo"])
        leituras += resultado["leituras"]
    meta = {
        "motor": motor_disponivel(),
        "dpi": dpi,
        "paginas_ocr": len(paginas_png),
        "rotacoes": rotacoes,
        "leituras": leituras,
        "girou": sum(1 for a in rotacoes if a % 360 != 0),
    }
    return "\n".join(textos), len(paginas_png), meta
