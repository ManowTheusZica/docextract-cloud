"""Cobranca em modo teste, com a assinatura do Stripe validada de verdade.

Nada aqui chama a API do Stripe: `POST /billing/checkout` devolve a intencao de
compra e o link do painel. O que muda o plano e' o webhook, exatamente como em
producao - a diferenca e' que em teste o evento e' assinado com o segredo local.

Ativar producao = preencher STRIPE_SECRET_KEY, criar a sessao no Stripe e trocar
`modo` para "stripe" no corpo de checkout.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..models import Organization, agora_naive
from ..quota import PLANOS, PLANOS_ASSINAVEIS, PLANO_DONO, limites_do_plano, resumo_uso
from ..schemas import CheckoutIn
from ..tenancy import Contexto, contexto, exigir_dono

router = APIRouter(prefix="/billing", tags=["cobranca"])

TOLERANCIA_SEGUNDOS = 300


@router.get("/planos")
def planos():
    """Somente o que da' para assinar. O plano owner nao aparece aqui."""
    return {
        "planos": [
            {
                "id": chave,
                "nome": PLANOS[chave]["nome"],
                "preco_brl": PLANOS[chave]["preco_brl"],
                "descricao": PLANOS[chave]["descricao"],
                "destaque": PLANOS[chave]["destaque"],
                "limites": limites_do_plano(chave),
            }
            for chave in PLANOS_ASSINAVEIS
        ],
        "plano_dono": {"id": PLANO_DONO, "nome": "Owner", "ilimitado": True, "assinavel": False},
    }


@router.get("/assinatura")
def assinatura(ctx: Contexto = Depends(contexto), db: Session = Depends(get_db)):
    return {
        "org": ctx.org.slug,
        "plano": ctx.org.plan,
        "ilimitado": ctx.org.plan == PLANO_DONO,
        "plano_desde": ctx.org.plano_desde,
        "preco_brl": PLANOS.get(ctx.org.plan, PLANOS["free"])["preco_brl"],
        "uso": resumo_uso(db, ctx.org),
        "modo": "teste" if not ctx.org.stripe_subscription_id else "stripe",
    }


@router.post("/checkout")
def checkout(
    dados: CheckoutIn,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_dono(ctx)
    if ctx.org.plan == PLANO_DONO:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Organizacao do dono ja' e' ilimitada; nao precisa de assinatura",
        )
    if dados.plano not in PLANOS_ASSINAVEIS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Plano inexistente. Assinaveis: %s" % ", ".join(PLANOS_ASSINAVEIS),
        )
    if dados.plano == ctx.org.plan:
        raise HTTPException(status.HTTP_409_CONFLICT, "A organizacao ja' esta nesse plano")

    return {
        "modo": "simulado",
        "plano": dados.plano,
        "preco_brl": PLANOS[dados.plano]["preco_brl"],
        # em producao: url da sessao criada no Stripe (checkout.stripe.com/...)
        "checkout_url": None,
        "instrucoes": (
            "Modo teste: assine o evento em POST /billing/webhook com a assinatura "
            "HMAC de STRIPE_WEBHOOK_SECRET. Em producao, preencha STRIPE_SECRET_KEY "
            "e crie a sessao no Stripe."
        ),
        "evento_exemplo": {
            "type": "checkout.session.completed",
            "data": {"object": {"metadata": {"org_id": ctx.org.id, "plano": dados.plano}}},
        },
    }


def verificar_assinatura(corpo: bytes, cabecalho: str, segredo: str) -> None:
    """Formato do Stripe: t=<timestamp>,v1=<hex>. Compara em tempo constante."""
    partes = {}
    for item in (cabecalho or "").split(","):
        if "=" in item:
            chave, valor = item.split("=", 1)
            partes.setdefault(chave.strip(), valor.strip())

    timestamp = partes.get("t")
    assinatura = partes.get("v1")
    if not timestamp or not assinatura:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Assinatura ausente")

    try:
        idade = abs(time.time() - int(timestamp))
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Timestamp invalido")
    if idade > TOLERANCIA_SEGUNDOS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Assinatura expirada")

    esperado = hmac.new(
        segredo.encode(), (timestamp + ".").encode() + corpo, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(esperado, assinatura):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Assinatura invalida")


@router.post("/webhook")
async def webhook_stripe(request: Request, db: Session = Depends(get_db)):
    """Unico caminho que troca de plano. Sem assinatura valida, nada acontece."""
    corpo = await request.body()
    assinatura = request.headers.get("stripe-signature", "")
    verificar_assinatura(corpo, assinatura, settings.stripe_webhook_secret)

    try:
        evento = json.loads(corpo.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payload invalido")

    tipo = evento.get("type", "")
    objeto = (evento.get("data") or {}).get("object") or {}
    metadados = objeto.get("metadata") or {}

    org = None
    if metadados.get("org_id"):
        org = db.get(Organization, int(metadados["org_id"]))
    elif metadados.get("org_slug"):
        org = db.execute(
            select(Organization).where(Organization.slug == metadados["org_slug"])
        ).scalar_one_or_none()

    if org is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organizacao do evento nao encontrada")

    if tipo == "checkout.session.completed":
        plano = metadados.get("plano", "pro")
        if plano not in PLANOS and plano != PLANO_DONO:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Plano invalido no evento")
        org.plan = plano
        org.plano_desde = agora_naive()
        org.stripe_customer_id = objeto.get("customer") or org.stripe_customer_id
        org.stripe_subscription_id = objeto.get("subscription") or org.stripe_subscription_id
        db.commit()
        return {"ok": True, "org": org.slug, "plano": org.plan}

    if tipo in ("customer.subscription.deleted", "invoice.payment_failed"):
        org.plan = "free"
        org.stripe_subscription_id = None
        org.plano_desde = agora_naive()
        db.commit()
        return {"ok": True, "org": org.slug, "plano": org.plan, "motivo": tipo}

    return {"ok": True, "ignorado": tipo}
