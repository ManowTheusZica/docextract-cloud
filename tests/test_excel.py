"""Planilhas: .xlsx/.xls entram no mesmo pipeline de extracao dos PDFs."""
from __future__ import annotations

import io

from openpyxl import Workbook

from app.extraction import extrair_texto
from tests.test_saas import enviar


def planilha_bytes(linhas=None) -> bytes:
    pasta = Workbook()
    aba = pasta.worksheets[0]
    aba.title = "Processos"
    aba.append(["Nome", "CPF", "SEI", "PA", "Placa"])
    for linha in linhas or [
        ["Maria Silva", "529.982.247-25", "140.12345678/2026-00", "12/2026", "ABC1D23"],
        ["Joao Souza", "111.444.777-35", "140.99887766/2026-11", "34/2026", "XYZ9K88"],
    ]:
        aba.append(linha)
    buffer = io.BytesIO()
    pasta.save(buffer)
    return buffer.getvalue()


def test_xlsx_vira_texto_com_rotulo_de_coluna():
    texto, paginas = extrair_texto("processos.xlsx", planilha_bytes())
    assert paginas == 1
    assert "### Planilha: Processos" in texto
    assert "CPF: 529.982.247-25" in texto
    assert "SEI: 140.12345678/2026-00" in texto
    assert "PA: 12/2026" in texto


def test_xlsx_sem_cabecalho_nao_quebra():
    pasta = Workbook()
    pasta.worksheets[0].append(["529.982.247-25", "140.12345678/2026-00"])
    buffer = io.BytesIO()
    pasta.save(buffer)

    texto, _ = extrair_texto("solto.xlsx", buffer.getvalue())
    assert "529.982.247-25" in texto


def test_upload_de_xlsx_extrai_campos(client, usuario):
    resposta = client.post(
        "/documents",
        files={
            "arquivo": (
                "processos.xlsx",
                planilha_bytes([["Maria Silva", "529.982.247-25", "140.12345678/2026-00", "12/2026", "ABC1D23"]]),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        headers=usuario["headers"],
    )
    assert resposta.status_code == 202, resposta.text

    documento = resposta.json()
    assert documento["status"] == "ready"
    assert documento["pages"] == 1

    campos = {campo["key"]: campo["value"] for campo in documento["fields"]}
    assert campos.get("cpf") == "52998224725"
    assert campos.get("sei")
    assert campos.get("pa")


def test_planilha_vazia_fica_sem_texto(client, usuario):
    pasta = Workbook()
    pasta.worksheets[0].title = "Vazia"
    buffer = io.BytesIO()
    pasta.save(buffer)

    resposta = client.post(
        "/documents",
        files={"arquivo": ("vazia.xlsx", buffer.getvalue(), "application/vnd.ms-excel")},
        headers=usuario["headers"],
    )
    assert resposta.status_code == 202, resposta.text
    assert resposta.json()["status"] == "sem_texto"


def test_download_de_xlsx_tem_content_type_certo(client, usuario):
    criado = client.post(
        "/documents",
        files={"arquivo": ("processos.xlsx", planilha_bytes(), "application/octet-stream")},
        headers=usuario["headers"],
    ).json()

    arquivo = client.get("/documents/%d/file" % criado["id"], headers=usuario["headers"])
    assert arquivo.status_code == 200
    assert arquivo.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


def test_docx_continua_recusado_com_lista_de_formatos(client, usuario):
    resposta = enviar(client, usuario["headers"], nome="contrato.docx", conteudo=b"PK..")
    assert resposta.status_code == 415
    assert "XLSX" in resposta.text
