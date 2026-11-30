# -*- coding: utf-8 -*-
"""Benchmark da camada de OCR.

Mede de verdade, em documentos sinteticos com gabarito:
  - latencia da camada de texto x OCR por pagina
  - acuracia de campo (nome, cpf, sei, pa) em cada caminho
  - acuracia da deteccao de rotacao (0, 90, 180, 270)

Uso:
    python bench/bench_ocr.py                 # 8 documentos, 4 rotacoes
    python bench/bench_ocr.py --docs 4 --rotacoes 0 180

Escreve docs/OCR.md com as tabelas medidas. Nada de numero inventado: se o
OCR nao estiver instalado, o script avisa e mede so' a camada de texto.
"""
from __future__ import annotations

import argparse
import io
import os
import statistics
import sys
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)

import pymupdf  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app import ocr  # noqa: E402
from app.fields import extrair_campos  # noqa: E402

FONTE = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
CAMPOS = ("nome", "cpf", "sei", "pa")

# Documentos de teste: valores validos de verdade (CPF com digito correto)
DOCS = [
    {
        "nome": "JOAO DA SILVA",
        "cpf": "43500446809",
        "sei": "140.00123456/2024-11",
        "pa": "3/2024",
        "data": "11/03/2024",
    },
    {
        "nome": "MARIA SOUZA LIMA",
        "cpf": "52998224725",
        "sei": "140.00987654/2023-05",
        "pa": "12/2023",
        "data": "07/09/2023",
    },
    {
        "nome": "CARLOS PEREIRA",
        "cpf": "11144477735",
        "sei": "140.00555555/2025-77",
        "pa": "45/2025",
        "data": "22/01/2025",
    },
    {
        "nome": "ANA BEATRIZ ROCHA",
        "cpf": "12345678909",
        "sei": "140.00246813/2022-90",
        "pa": "8/2022",
        "data": "30/06/2022",
    },
]


def texto_padrao(doc: dict) -> list[str]:
    cpf = doc["cpf"]
    return [
        "NOME: %s" % doc["nome"],
        "CPF: %s.%s.%s-%s" % (cpf[:3], cpf[3:6], cpf[6:9], cpf[9:]),
        "SEI: %s" % doc["sei"],
        "PROCESSO: %s" % doc["pa"],
        "DATA: %s" % doc["data"],
    ]


def fonte(tamanho: int):
    try:
        return ImageFont.truetype(FONTE, tamanho)
    except Exception:
        return ImageFont.load_default()


def imagem_doc(doc: dict, largura=1100, altura=320) -> bytes:
    img = Image.new("RGB", (largura, altura), "white")
    desenho = ImageDraw.Draw(img)
    f = fonte(30)
    for i, linha in enumerate(texto_padrao(doc)):
        desenho.text((40, 30 + i * 55), linha, fill="black", font=f)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def pdf_com_texto(doc: dict) -> bytes:
    documento = pymupdf.open()
    pagina = documento.new_page(width=595, height=400)
    y = 60
    for linha in texto_padrao(doc):
        pagina.insert_text((50, y), linha, fontsize=12)
        y += 26
    dados = documento.tobytes()
    documento.close()
    return dados


def pdf_escaneado(doc: dict, angulo: int = 0) -> bytes:
    png = imagem_doc(doc)
    if angulo % 360:
        png = ocr.girar_png(png, angulo)
    documento = pymupdf.open()
    largura, altura = Image.open(io.BytesIO(png)).size
    pagina = documento.new_page(width=595, height=595 * altura / max(1, largura))
    pagina.insert_image(pagina.rect, stream=png)
    dados = documento.tobytes()
    documento.close()
    return dados


def acertos(texto: str, doc: dict) -> dict:
    """Quais campos do gabarito apareceram na extracao."""
    achados = {}
    for campo in extrair_campos(texto):
        achados.setdefault(campo["key"], set()).add(campo["value"])
    resultado = {}
    for campo in CAMPOS:
        esperado = doc[campo]
        if campo == "cpf":
            ok = esperado in achados.get("cpf", set())
        elif campo == "nome":
            ok = any(esperado.split()[0] in v for v in achados.get("nome", set()))
        else:
            ok = esperado in achados.get(campo, set())
        resultado[campo] = ok
    return resultado


def _p95(valores: list[float]) -> float:
    """Percentil 95 honesto: em amostra pequena, cai no maior valor."""
    if not valores:
        return 0.0
    ordenado = sorted(valores)
    indice = min(len(ordenado) - 1, int(round(0.95 * (len(ordenado) - 1))))
    return ordenado[indice]


def medir_camada_texto(docs: list[dict]) -> dict:
    tempos = []
    acertos_total = {c: 0 for c in CAMPOS}
    for doc in docs:
        dados = pdf_com_texto(doc)
        inicio = time.perf_counter()
        documento = pymupdf.open(stream=dados, filetype="pdf")
        texto = "\n".join(p.get_text() for p in documento)
        documento.close()
        tempos.append((time.perf_counter() - inicio) * 1000)
        for campo, ok in acertos(texto, doc).items():
            acertos_total[campo] += int(ok)
    n = len(docs)
    return {
        "n": n,
        "ms_medio": statistics.mean(tempos),
        "ms_p95": _p95(tempos),
        "acuracia": {c: acertos_total[c] / n for c in CAMPOS},
    }


def medir_ocr(docs: list[dict], rotacoes: list[int]) -> dict:
    tempos = []
    acertos_total = {c: 0 for c in CAMPOS}
    utilizavel = 0
    total_paginas = 0
    giradas = 0
    leituras = []
    detalhe = []

    for doc in docs:
        for angulo in rotacoes:
            dados = pdf_escaneado(doc, angulo)
            paginas = ocr.renderizar_paginas(dados, dpi=200)
            inicio = time.perf_counter()
            resultado = ocr.ocr_pagina(paginas[0], rotacao_auto=True)
            tempos.append((time.perf_counter() - inicio) * 1000)
            leituras.append(resultado["leituras"])

            total_paginas += 1
            if resultado["angulo"] % 360:
                giradas += 1

            achados = acertos(resultado["texto"], doc)
            for campo, ok in achados.items():
                acertos_total[campo] += int(ok)
            # leitura util = achou o CPF e o numero do processo (os dois campos
            # que provam que o texto saiu legivel, nao so' "algum texto")
            if achados["cpf"] and achados["pa"]:
                utilizavel += 1
            detalhe.append((angulo, resultado["angulo"], resultado["leituras"],
                            achados["cpf"] and achados["pa"]))

    total = max(1, total_paginas)
    return {
        "n": len(tempos),
        "ms_medio": statistics.mean(tempos) if tempos else 0.0,
        "ms_p95": _p95(tempos),
        "acuracia": {c: acertos_total[c] / total for c in CAMPOS},
        "utilizavel": utilizavel / total,
        "giradas": giradas,
        "leituras_medio": statistics.mean(leituras) if leituras else 0.0,
        "detalhe": detalhe,
    }


def escrever_md(caminho: str, camada: dict, ocr_res: dict | None, rotacoes: list[int]) -> None:
    linhas = ["# OCR - numeros medidos", ""]
    linhas.append("Gerado por `bench/bench_ocr.py`. Documentos sinteticos com gabarito, "
                  "CPU sem GPU, 1 pagina por documento.")
    linhas.append("")
    linhas.append("## Camada de texto (PDF digital)")
    linhas.append("")
    linhas.append("| metrica | valor |")
    linhas.append("|---|---|")
    linhas.append("| documentos | %d |" % camada["n"])
    linhas.append("| latencia media | %.1f ms |" % camada["ms_medio"])
    linhas.append("| latencia p95 | %.1f ms |" % camada["ms_p95"])
    for campo in CAMPOS:
        linhas.append("| acerto %s | %.0f%% |" % (campo, camada["acuracia"][campo] * 100))

    if ocr_res:
        linhas.append("")
        linhas.append("## OCR (PDF escaneado)")
        linhas.append("")
        linhas.append("| metrica | valor |")
        linhas.append("|---|---|")
        linhas.append("| paginas processadas | %d |" % ocr_res["n"])
        linhas.append("| latencia media por pagina | %.0f ms |" % ocr_res["ms_medio"])
        linhas.append("| latencia p95 | %.0f ms |" % ocr_res["ms_p95"])
        linhas.append("| leituras por pagina (media) | %.2f |" % ocr_res["leituras_medio"])
        linhas.append("| leitura utilizavel (cpf + processo) | %.0f%% |" % (ocr_res["utilizavel"] * 100))
        linhas.append("| paginas que o pipeline precisou girar | %d |" % ocr_res["giradas"])
        for campo in CAMPOS:
            linhas.append("| acerto %s | %.0f%% |" % (campo, ocr_res["acuracia"][campo] * 100))
        linhas.append("")
        linhas.append("Rotacoes testadas: %s." % ", ".join(str(r) for r in rotacoes))
        linhas.append("")
        linhas.append("| desenhado em | girado pelo pipeline | leituras | campos ok |")
        linhas.append("|---|---|---|---|")
        for desenhado, detectado, n, ok in ocr_res["detalhe"]:
            linhas.append("| %d | %d | %d | %s |" % (desenhado, detectado, n, "sim" if ok else "nao"))
    else:
        linhas.append("")
        linhas.append("## OCR")
        linhas.append("")
        linhas.append("Motor de OCR nao instalado neste ambiente - so' a camada "
                      "de texto foi medida. Para medir OCR:")
        linhas.append("")
        linhas.append("```")
        linhas.append("pip install pymupdf pillow numpy rapidocr-onnxruntime opencv-python-headless")
        linhas.append("python bench/bench_ocr.py")
        linhas.append("```")

    linhas.append("")
    with open(caminho, "w", encoding="utf-8") as f:
        f.write("\n".join(linhas))
    print("escrito:", caminho)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--docs", type=int, default=len(DOCS))
    parser.add_argument("--rotacoes", type=int, nargs="*", default=[0, 90, 180, 270])
    parser.add_argument("--saida", default=os.path.join(RAIZ, "docs", "OCR.md"))
    args = parser.parse_args()

    docs = DOCS[: max(1, args.docs)]
    print("documentos: %d | rotacoes: %s" % (len(docs), args.rotacoes))

    camada = medir_camada_texto(docs)
    print("camada de texto: %.1f ms medio | acertos: %s"
          % (camada["ms_medio"], {k: round(v, 2) for k, v in camada["acuracia"].items()}))

    motor = ocr.motor_disponivel()
    print("motor de OCR:", motor or "AUSENTE")

    resultado_ocr = None
    if motor:
        resultado_ocr = medir_ocr(docs, args.rotacoes)
        print("OCR: %.0f ms medio/pagina | utilizavel %.0f%% | acertos: %s"
              % (resultado_ocr["ms_medio"],
                 resultado_ocr["utilizavel"] * 100,
                 {k: round(v, 2) for k, v in resultado_ocr["acuracia"].items()}))

    escrever_md(args.saida, camada, resultado_ocr, args.rotacoes)


if __name__ == "__main__":
    main()
