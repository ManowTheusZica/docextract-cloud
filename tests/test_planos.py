"""Planos: dono sem teto, duas assinaturas novas e troca manual pelo /admin."""
from __future__ import annotations

import uuid

import pytest

from app.config import settings
from app.quota import LIMITES, PLANOS_ASSINAVEIS, PLANO_DONO
from tests.test_saas import enviar, org_atual

TEXTO = b"Processo SEI 9988.7766/2026-11\nCPF 111.222.333-44\n"


def usuario_com_email(client, email):
    senha = "senha-forte-123"
    criado = client.post("/auth/register", json={"email": email, "password": senha})
    assert criado.status_code == 201, criado.text
    resposta = client.post("/auth/login", json={"email": email, "password": senha})
    assert resposta.status_code == 200, resposta.text
    return {
        "id": criado.json()["id"],
        "email": email,
        "headers": {"Authorization": "Bearer %s" % resposta.json()["access_token"]},
    }


@pytest.fixture
def dono(client, monkeypatch):
    # e-mail unico por teste: o banco da suite e' compartilhado entre os casos
    email = "dono-%s@exemplo.com" % uuid.uuid4().hex[:8]
    monkeypatch.setattr("app.tenancy.emails_dono", lambda: {email})
    return usuario_com_email(client, email)


def test_dono_nasce_sem_teto(client, dono):
    org = org_atual(client, dono["headers"])
    assert org["plan"] == PLANO_DONO
    assert org["ilimitado"] is True
    assert org["uso"]["documentos"]["limite"] is None
    assert org["uso"]["documentos"]["restante"] is None
    assert org["uso"]["documentos"]["ilimitado"] is True
    assert org["uso"]["paginas"]["limite"] is None
    assert org["uso"]["armazenamento_mb"]["limite"] is None


def test_dono_passa_de_cota_e_de_assentos(client, dono):
    # free tem 3 chaves e 100 documentos; o dono nao deve esbarrar em nada
    for indice in range(5):
        criada = client.post(
            "/orgs/keys", json={"name": "chave %d" % indice}, headers=dono["headers"]
        )
        assert criada.status_code == 201, criada.text

    for indice in range(4):
        resposta = enviar(client, dono["headers"], nome="doc-%d.txt" % indice, conteudo=TEXTO)
        assert resposta.status_code in (200, 201, 202), resposta.text

    org = org_atual(client, dono["headers"])
    assert org["uso"]["documentos"]["uso"] == 4
    assert org["uso"]["documentos"]["limite"] is None


def test_dono_nao_assina_e_planos_nao_oferecem_owner(client, dono):
    planos = client.get("/billing/planos").json()
    ids = [item["id"] for item in planos["planos"]]
    assert ids == list(PLANOS_ASSINAVEIS)
    assert PLANO_DONO not in ids
    assert planos["plano_dono"]["assinavel"] is False

    tentativa = client.post(
        "/billing/checkout", json={"plano": "pro"}, headers=dono["headers"]
    )
    assert tentativa.status_code == 409

    assinatura = client.get("/billing/assinatura", headers=dono["headers"]).json()
    assert assinatura["ilimitado"] is True


def test_duas_assinaturas_novas_tem_limites_maiores(client):
    planos = {item["id"]: item for item in client.get("/billing/planos").json()["planos"]}
    assert set(planos) == {"free", "pro", "business", "enterprise"}

    assert planos["business"]["preco_brl"] == 249
    assert planos["enterprise"]["preco_brl"] == 899
    assert planos["business"]["limites"]["docs_mes"] == 25000
    assert planos["enterprise"]["limites"]["docs_mes"] == 100000
    assert (
        planos["free"]["limites"]["assentos"]
        < planos["pro"]["limites"]["assentos"]
        < planos["business"]["limites"]["assentos"]
        < planos["enterprise"]["limites"]["assentos"]
    )
    assert planos["pro"]["destaque"] is True


def test_checkout_aceita_business(client, usuario):
    resposta = client.post(
        "/billing/checkout", json={"plano": "business"}, headers=usuario["headers"]
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["plano"] == "business"
    assert resposta.json()["preco_brl"] == 249


def test_checkout_recusa_owner(client, usuario):
    resposta = client.post(
        "/billing/checkout", json={"plano": PLANO_DONO}, headers=usuario["headers"]
    )
    assert resposta.status_code == 400


def test_admin_desligado_sem_token(client):
    resposta = client.get("/admin/orgs")
    assert resposta.status_code == 404


def test_admin_concede_plano_com_token(client, usuario, monkeypatch):
    object.__setattr__(settings, "admin_token", "segredo-admin")
    try:
        assert client.get("/admin/orgs").status_code == 403
        assert client.get("/admin/orgs", headers={"X-Admin-Token": "errado"}).status_code == 403

        lista = client.get("/admin/orgs", headers={"X-Admin-Token": "segredo-admin"})
        assert lista.status_code == 200
        slug = org_atual(client, usuario["headers"])["slug"]

        troca = client.post(
            "/admin/orgs/%s/plano" % slug,
            json={"plano": "enterprise"},
            headers={"X-Admin-Token": "segredo-admin"},
        )
        assert troca.status_code == 200, troca.text
        assert troca.json()["plan"] == "enterprise"

        org = org_atual(client, usuario["headers"])
        assert org["plan"] == "enterprise"
        assert org["uso"]["documentos"]["limite"] == 100000

        invalido = client.post(
            "/admin/orgs/%s/plano" % slug,
            json={"plano": "gratis-premium"},
            headers={"X-Admin-Token": "segredo-admin"},
        )
        assert invalido.status_code == 400

        sem_org = client.post(
            "/admin/orgs/nao-existe/plano",
            json={"plano": "pro"},
            headers={"X-Admin-Token": "segredo-admin"},
        )
        assert sem_org.status_code == 404
    finally:
        object.__setattr__(settings, "admin_token", "")


def test_limites_declarados_para_todos_os_planos():
    chaves = {"docs_mes", "paginas_mes", "rpm", "assentos", "webhooks", "chaves", "storage_mb"}
    for plano in list(PLANOS_ASSINAVEIS) + [PLANO_DONO]:
        assert plano in LIMITES
        assert set(LIMITES[plano]) == chaves
    assert all(valor is None for valor in LIMITES[PLANO_DONO].values())
