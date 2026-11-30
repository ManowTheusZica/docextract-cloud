"""Admin de plantao: conceder plano a mao, sem passar pelo Stripe.

Serve para o dono dar Enterprise a um cliente que fechou no telefone, ou
devolver alguem para o free depois de um chargeback. Protegido por
`X-Admin-Token` (env ADMIN_TOKEN). Sem ADMIN_TOKEN definido, o router inteiro
responde 404 - nao existe endpoint administrativo aberto por acidente.
"""
from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..models import Organization, agora_naive
from ..quota import PLANOS, PLANO_DONO

router = APIRouter(prefix="/admin", tags=["admin"])


class PlanoIn(BaseModel):
    plano: str


class OrgAdminOut(BaseModel):
    slug: str
    name: str
    plan: str
    ilimitado: bool
    plano_desde: object | None = None


def exigir_admin(x_admin_token: str | None = Header(None, alias="X-Admin-Token")) -> None:
    if not settings.admin_token:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Admin desligado: defina ADMIN_TOKEN no ambiente para habilitar",
        )
    if not x_admin_token or not hmac.compare_digest(x_admin_token, settings.admin_token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Token de admin invalido")


def _org(db: Session, slug: str) -> Organization:
    org = db.execute(
        select(Organization).where(Organization.slug == slug.strip().lower())
    ).scalar_one_or_none()
    if org is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organizacao nao encontrada")
    return org


def _saida(org: Organization) -> dict:
    return {
        "slug": org.slug,
        "name": org.name,
        "plan": org.plan,
        "ilimitado": org.plan == PLANO_DONO,
        "plano_desde": org.plano_desde.isoformat() if org.plano_desde else None,
    }


@router.get("/orgs", dependencies=[Depends(exigir_admin)])
def listar_orgs(db: Session = Depends(get_db)):
    orgs = db.execute(select(Organization).order_by(Organization.id)).scalars().all()
    return {"orgs": [_saida(org) for org in orgs], "planos": sorted(PLANOS) + [PLANO_DONO]}


@router.post("/orgs/{slug}/plano", dependencies=[Depends(exigir_admin)])
def trocar_plano(slug: str, dados: PlanoIn, db: Session = Depends(get_db)):
    if dados.plano not in PLANOS and dados.plano != PLANO_DONO:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Plano invalido. Use: %s" % ", ".join(sorted(PLANOS) + [PLANO_DONO]),
        )
    org = _org(db, slug)
    org.plan = dados.plano
    org.plano_desde = agora_naive()
    db.commit()
    db.refresh(org)
    return {"ok": True, **_saida(org)}
