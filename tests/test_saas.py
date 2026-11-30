"""Testes do v3: multi-tenant, RBAC, chaves, cotas, webhooks, storage e cobranca."""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.database import SessionLocal
from app.models import Document
from tests.conftest import criar_usuario

TEXTO = b"Processo SEI 1234.5678/2026-00\nCPF 123.456.789-09\nPlaca ABC1D23\n"


def enviar(client, headers, nome="nota.txt", conteudo=TEXTO):
    return client.post(
        "/documents",
        files={"arquivo": (nome, conteudo, "text/plain")},
        headers=headers,
    )


def org_atual(client, headers, slug=None):
    h = dict(headers)
    if slug:
        h["X-Org-Slug"] = slug
    resposta = client.get("/orgs/current", headers=h)
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


# --------------------------------------------------------------- organizacoes


def test_registro_cria_workspace_com_owner(client, usuario):
    corpo = org_atual(client, usuario["headers"])
    assert corpo["role"] == "owner"
    assert corpo["plan"] == "free"
    assert corpo["slug"].startswith("workspace-de-")
    assert corpo["uso"]["documentos"]["limite"] == 100


def test_criar_org_e_listar(client, usuario):
    criada = client.post("/orgs", json={"name": "Detran Analytics"}, headers=usuario["headers"])
    assert criada.status_code == 201, criada.text
    org = criada.json()
    assert org["slug"] == "detran-analytics"
    assert org["role"] == "owner"

    lista = client.get("/orgs", headers=usuario["headers"])
    assert lista.status_code == 200
    slugs = [item["slug"] for item in lista.json()]
    assert "detran-analytics" in slugs and len(slugs) >= 2


def test_documento_de_outra_org_da_404(client, usuario):
    outro = criar_usuario(client)
    doc = enviar(client, usuario["headers"]).json()

    assert client.get("/documents/%d" % doc["id"], headers=outro["headers"]).status_code == 404
    listagem = client.get("/documents", headers=outro["headers"]).json()
    assert all(item["id"] != doc["id"] for item in listagem)


# ---------------------------------------------------------------------- RBAC


def test_convite_aceito_vira_viewer_sem_escrita(client, usuario):
    convidado = criar_usuario(client)
    org = org_atual(client, usuario["headers"])

    convite = client.post(
        "/orgs/invites",
        json={"email": convidado["email"], "role": "viewer"},
        headers=usuario["headers"],
    )
    assert convite.status_code == 201, convite.text
    token = convite.json()["token"]
    assert token

    aceite = client.post(
        "/orgs/invites/accept", json={"token": token}, headers=convidado["headers"]
    )
    assert aceite.status_code == 200, aceite.text
    assert aceite.json()["role"] == "viewer"

    # com X-Org-Slug o convidado entra na org do dono
    dentro = org_atual(client, convidado["headers"], slug=org["slug"])
    assert dentro["role"] == "viewer"

    # viewer le, mas nao escreve
    assert client.get("/documents", headers={**convidado["headers"], "X-Org-Slug": org["slug"]}).status_code == 200
    negado = enviar(client, {**convidado["headers"], "X-Org-Slug": org["slug"]})
    assert negado.status_code == 403

    # e nao gerencia chaves
    chave = client.post(
        "/orgs/keys",
        json={"name": "chave do viewer"},
        headers={**convidado["headers"], "X-Org-Slug": org["slug"]},
    )
    assert chave.status_code == 403


def test_convite_para_outro_email_e_recusado(client, usuario):
    outro = criar_usuario(client)
    convite = client.post(
        "/orgs/invites",
        json={"email": "ninguem-%d@exemplo.com" % id(object()), "role": "member"},
        headers=usuario["headers"],
    )
    token = convite.json()["token"]
    aceite = client.post("/orgs/invites/accept", json={"token": token}, headers=outro["headers"])
    assert aceite.status_code == 403


def test_owner_unico_nao_pode_ser_rebaixado(client, usuario):
    org = org_atual(client, usuario["headers"])
    resposta = client.patch(
        "/orgs/members/%d" % usuario["id"],
        json={"role": "member"},
        headers=usuario["headers"],
    )
    assert resposta.status_code == 409
    assert org["role"] == "owner"


# ------------------------------------------------------------------- API keys


def test_api_key_autentica_e_nao_gerencia(client, usuario):
    criada = client.post(
        "/orgs/keys", json={"name": "integracao n8n"}, headers=usuario["headers"]
    )
    assert criada.status_code == 201, criada.text
    corpo = criada.json()
    assert corpo["key"].startswith("dx_live_")
    headers_chave = {"X-API-Key": corpo["key"]}

    assert client.get("/documents", headers=headers_chave).status_code == 200
    assert enviar(client, headers_chave).status_code == 202

    # chave nao cria outra chave nem convida
    assert client.post(
        "/orgs/keys", json={"name": "outra chave"}, headers=headers_chave
    ).status_code == 403
    assert (
        client.post(
            "/orgs/invites", json={"email": "a@b.com"}, headers=headers_chave
        ).status_code
        == 403
    )

    revogada = client.delete("/orgs/keys/%d" % corpo["id"], headers=usuario["headers"])
    assert revogada.status_code == 204
    assert client.get("/documents", headers=headers_chave).status_code == 401


def test_rotacao_invalida_chave_antiga(client, usuario):
    criada = client.post("/orgs/keys", json={"name": "rotaciona"}, headers=usuario["headers"]).json()
    nova = client.post("/orgs/keys/%d/rotate" % criada["id"], headers=usuario["headers"])
    assert nova.status_code == 200, nova.text
    assert nova.json()["key"] != criada["key"]
    assert client.get("/documents", headers={"X-API-Key": criada["key"]}).status_code == 401
    assert client.get("/documents", headers={"X-API-Key": nova.json()["key"]}).status_code == 200


# ---------------------------------------------------------------------- cotas


def test_cota_de_documentos_retorna_402(client, usuario):
    org = org_atual(client, usuario["headers"])
    db = SessionLocal()
    try:
        inicio = datetime.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        for indice in range(100):
            db.add(
                Document(
                    user_id=usuario["id"],
                    org_id=org["id"],
                    filename="cheio-%d.txt" % indice,
                    sha256=hashlib.sha256(b"%d" % indice).hexdigest(),
                    size_bytes=10,
                    created_at=inicio + timedelta(minutes=indice),
                )
            )
        db.commit()
    finally:
        db.close()

    resposta = enviar(client, usuario["headers"])
    assert resposta.status_code == 402, resposta.text
    detalhe = resposta.json()["detail"]
    assert detalhe["code"] == "quota_documentos"
    assert detalhe["limite"] == 100


# ------------------------------------------------------------------- webhooks


class _Receptor(BaseHTTPRequestHandler):
    recebidos: list[dict] = []

    def do_POST(self):  # noqa: N802 - assinatura da stdlib
        tamanho = int(self.headers.get("Content-Length", "0"))
        corpo = self.rfile.read(tamanho)
        _Receptor.recebidos.append({"headers": dict(self.headers), "corpo": corpo})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, *args):  # silencio no pytest
        pass


@contextmanager
def receptor():
    _Receptor.recebidos = []
    servidor = ThreadingHTTPServer(("127.0.0.1", 0), _Receptor)
    thread = threading.Thread(target=servidor.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:%d/hook" % servidor.server_address[1]
    finally:
        servidor.shutdown()
        servidor.server_close()


def test_webhook_entrega_assinada(client, usuario):
    with receptor() as url:
        criado = client.post(
            "/orgs/webhooks", json={"url": url}, headers=usuario["headers"]
        )
        assert criado.status_code == 201, criado.text
        webhook = criado.json()
        assert webhook["secret"].startswith("whsec_")

        ping = client.post("/orgs/webhooks/%d/ping" % webhook["id"], headers=usuario["headers"])
        assert ping.status_code == 200
        assert ping.json()["ok"] is True

        assert len(_Receptor.recebidos) == 1
        recebido = _Receptor.recebidos[0]
        assinatura = recebido["headers"]["X-Docextract-Signature"]
        esperado = "sha256=" + hmac.new(
            webhook["secret"].encode(), recebido["corpo"], hashlib.sha256
        ).hexdigest()
        assert assinatura == esperado
        assert recebido["headers"]["X-Docextract-Event"] == "ping"
        assert json.loads(recebido["corpo"])["event"] == "ping"

        entregas = client.get(
            "/orgs/webhooks/%d/deliveries" % webhook["id"], headers=usuario["headers"]
        ).json()
        assert entregas and entregas[0]["ok"] is True
        assert entregas[0]["status_code"] == 200


def test_webhook_url_invalida_e_recusada(client, usuario):
    resposta = client.post(
        "/orgs/webhooks", json={"url": "ftp://sem-no-http"}, headers=usuario["headers"]
    )
    assert resposta.status_code == 400


# -------------------------------------------------------- storage e pipeline


def test_upload_guarda_arquivo_e_permite_download(client, usuario):
    enviado = enviar(client, usuario["headers"], nome="processo.txt")
    assert enviado.status_code == 202, enviado.text
    doc = enviado.json()
    assert doc["status"] in ("ready", "queued", "sem_texto")

    download = client.get("/documents/%d/file" % doc["id"], headers=usuario["headers"])
    assert download.status_code == 200
    assert download.content == TEXTO

    reprocessado = client.post("/documents/%d/reprocess" % doc["id"], headers=usuario["headers"])
    assert reprocessado.status_code == 202, reprocessado.text
    job = client.get("/documents/%d/job" % doc["id"], headers=usuario["headers"]).json()
    assert job["status"] == "done"


def test_delete_remove_arquivo(client, usuario):
    doc = enviar(client, usuario["headers"]).json()
    assert client.delete("/documents/%d" % doc["id"], headers=usuario["headers"]).status_code == 204
    assert client.get("/documents/%d" % doc["id"], headers=usuario["headers"]).status_code == 404


# ------------------------------------------------------------------- cobranca


def assinar_stripe(corpo: bytes, segredo: str = "whsec_teste_local") -> str:
    timestamp = str(int(time.time()))
    assinatura = hmac.new(segredo.encode(), (timestamp + ".").encode() + corpo, hashlib.sha256).hexdigest()
    return "t=%s,v1=%s" % (timestamp, assinatura)


def test_webhook_de_cobranca_troca_plano(client, usuario):
    org = org_atual(client, usuario["headers"])
    payload = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "customer": "cus_teste",
                "subscription": "sub_teste",
                "metadata": {"org_id": org["id"], "plano": "pro"},
            }
        },
    }
    corpo = json.dumps(payload).encode()

    invalido = client.post(
        "/billing/webhook", content=corpo, headers={"stripe-signature": "t=1,v1=abc"}
    )
    assert invalido.status_code == 400

    valido = client.post(
        "/billing/webhook", content=corpo, headers={"stripe-signature": assinar_stripe(corpo)}
    )
    assert valido.status_code == 200, valido.text
    assert valido.json()["plano"] == "pro"

    assinatura = client.get("/billing/assinatura", headers=usuario["headers"]).json()
    assert assinatura["plano"] == "pro"
    assert assinatura["uso"]["documentos"]["limite"] == 5000


def test_checkout_exige_owner(client, usuario):
    plano = client.post("/billing/checkout", json={"plano": "pro"}, headers=usuario["headers"])
    assert plano.status_code == 200, plano.text
    corpo = plano.json()
    assert corpo["modo"] == "simulado"
    assert corpo["plano"] == "pro"
    assert corpo["evento_exemplo"]["data"]["object"]["metadata"]["org_id"]
