"""Webhooks assinados com retry e historico de entrega.

Fluxo: o pipeline termina -> `disparar` roda em thread -> POST assinado com
HMAC-SHA256 -> grava WebhookDelivery com status e tentativas.

Por que assinar: o cliente precisa provar que a chamada veio de nos, nao de
qualquer um que descobriu a URL. Assinatura = HMAC do corpo cru.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from .config import settings
from .database import SessionLocal
from .models import Webhook, WebhookDelivery

log = logging.getLogger(__name__)
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="webhook")


def assinar(segredo: str, corpo: bytes) -> str:
    return "sha256=" + hmac.new(segredo.encode(), corpo, hashlib.sha256).hexdigest()


def _post(url: str, corpo: bytes, cabecalhos: dict[str, str], timeout: int) -> int:
    requisicao = urllib.request.Request(url, data=corpo, headers=cabecalhos, method="POST")
    with urllib.request.urlopen(requisicao, timeout=timeout) as resposta:
        resposta.read(200)
        return resposta.status


def entregar_agora(
    webhook_id: int, evento: str, payload: dict, *, tentativas: int | None = None
) -> dict:
    """Entrega sincrona (usada nos testes e no endpoint de ping)."""
    db = SessionLocal()
    try:
        webhook = db.get(Webhook, webhook_id)
        if webhook is None:
            return {"ok": False, "erro": "webhook nao existe"}

        corpo = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        cabecalhos = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "DocExtract-Webhook/3.0",
            "X-Docextract-Event": evento,
            "X-Docextract-Signature": assinar(webhook.secret, corpo),
            "X-Docextract-Delivery": "%d-%d" % (webhook.id, int(time.time())),
        }

        limite = tentativas or settings.webhook_retries
        status_code: int | None = None
        erro: str | None = None
        entregue = False
        tentativa = 0

        for tentativa in range(1, limite + 1):
            try:
                status_code = _post(webhook.url, corpo, cabecalhos, settings.webhook_timeout)
                entregue = 200 <= status_code < 300
                if entregue:
                    erro = None
                    break
                erro = "HTTP %s" % status_code
                if 400 <= status_code < 500:
                    break  # 4xx e' erro do cliente: insistir so' queima tempo
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
                erro = "%s: %s" % (type(exc).__name__, exc)
                status_code = getattr(exc, "code", None)
                if tentativa < limite:
                    time.sleep(0.2 * tentativa)

        entrega = WebhookDelivery(
            webhook_id=webhook.id,
            event=evento,
            status_code=status_code,
            ok=entregue,
            attempts=tentativa,
            error=None if entregue else erro,
        )
        webhook.last_status = status_code
        db.add(entrega)
        db.commit()
        db.refresh(entrega)
        return {"ok": entregue, "status_code": status_code, "tentativas": tentativa, "erro": erro}
    finally:
        db.close()


def disparar(org_id: int, evento: str, payload: dict) -> list[int]:
    """Enfileira a entrega para webhooks ativos da org. Nunca levanta excecao."""
    db = SessionLocal()
    try:
        ativos = db.execute(
            select(Webhook).where(Webhook.org_id == org_id, Webhook.active.is_(True))
        ).scalars().all()
        alvos = [w for w in ativos if evento in (w.events or "") or "*" in (w.events or "")]
        ids = [w.id for w in alvos]
    finally:
        db.close()

    for webhook_id in ids:
        _executor.submit(entregar_agora, webhook_id, evento, payload)
    return ids


def notificar_documento(org_id: int | None, documento) -> None:
    """Atalho usado pelo pipeline quando o documento termina."""
    if org_id is None:
        return
    payload = {
        "event": "document.processed",
        "document": {
            "id": documento.id,
            "filename": documento.filename,
            "status": documento.status,
            "pages": documento.pages,
            "text_chars": documento.text_chars,
            "error": documento.error,
        },
    }
    try:
        disparar(org_id, "document.processed", payload)
    except Exception:  # webhook nunca derruba processamento
        log.exception("falha ao disparar webhook da org %s", org_id)
