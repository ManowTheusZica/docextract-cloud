"""CRUD de webhooks + historico + ping de teste.

O segredo e' gerado aqui e mostrado no painel: o cliente precisa dele para
validar a assinatura HMAC de cada entrega.
"""
from __future__ import annotations

import secrets
import urllib.parse

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Webhook, WebhookDelivery
from ..quota import verificar_cota_recurso
from ..schemas import DeliveryOut, WebhookCreate, WebhookOut, WebhookUpdate
from ..tenancy import Contexto, contexto, exigir_gestao
from ..webhooks import entregar_agora

router = APIRouter(prefix="/orgs/webhooks", tags=["webhooks"])


def _validar_url(url: str) -> str:
    partes = urllib.parse.urlparse(url)
    if partes.scheme not in ("http", "https") or not partes.netloc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "URL precisa ser http(s) valida")
    return url


def _out(webhook: Webhook) -> WebhookOut:
    return WebhookOut(
        id=webhook.id,
        url=webhook.url,
        events=webhook.events,
        active=webhook.active,
        last_status=webhook.last_status,
        secret=webhook.secret,
    )


@router.get("", response_model=list[WebhookOut])
def listar(ctx: Contexto = Depends(contexto), db: Session = Depends(get_db)):
    itens = db.execute(
        select(Webhook).where(Webhook.org_id == ctx.org.id).order_by(Webhook.id.desc())
    ).scalars().all()
    return [_out(w) for w in itens]


@router.post("", response_model=WebhookOut, status_code=status.HTTP_201_CREATED)
def criar(
    dados: WebhookCreate,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    ativos = db.execute(
        select(Webhook).where(Webhook.org_id == ctx.org.id)
    ).scalars().all()
    verificar_cota_recurso(db, ctx.org, "webhooks", len(ativos))

    webhook = Webhook(
        org_id=ctx.org.id,
        url=_validar_url(dados.url),
        secret="whsec_" + secrets.token_urlsafe(24),
        events=dados.events or "document.processed",
    )
    db.add(webhook)
    db.commit()
    db.refresh(webhook)
    return _out(webhook)


@router.patch("/{webhook_id}", response_model=WebhookOut)
def atualizar(
    webhook_id: int,
    dados: WebhookUpdate,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    webhook = db.get(Webhook, webhook_id)
    if webhook is None or webhook.org_id != ctx.org.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Webhook nao encontrado")
    if dados.url is not None:
        webhook.url = _validar_url(dados.url)
    if dados.events is not None:
        webhook.events = dados.events
    if dados.active is not None:
        webhook.active = dados.active
    db.commit()
    db.refresh(webhook)
    return _out(webhook)


@router.delete("/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
def remover(
    webhook_id: int,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    webhook = db.get(Webhook, webhook_id)
    if webhook is None or webhook.org_id != ctx.org.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Webhook nao encontrado")
    db.delete(webhook)
    db.commit()


@router.get("/{webhook_id}/deliveries", response_model=list[DeliveryOut])
def entregas(
    webhook_id: int,
    limite: int = Query(50, ge=1, le=200),
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    webhook = db.get(Webhook, webhook_id)
    if webhook is None or webhook.org_id != ctx.org.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Webhook nao encontrado")
    return list(
        db.execute(
            select(WebhookDelivery)
            .where(WebhookDelivery.webhook_id == webhook.id)
            .order_by(WebhookDelivery.id.desc())
            .limit(limite)
        ).scalars()
    )


@router.post("/{webhook_id}/ping")
def ping(
    webhook_id: int,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    """Entrega sincrona de um evento de teste - e' o botao 'testar' do painel."""
    exigir_gestao(ctx)
    webhook = db.get(Webhook, webhook_id)
    if webhook is None or webhook.org_id != ctx.org.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Webhook nao encontrado")
    resultado = entregar_agora(
        webhook.id,
        "ping",
        {"event": "ping", "org": ctx.org.slug, "message": "teste do painel"},
    )
    return resultado
