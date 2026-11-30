"""Chaves de API por organizacao.

Regra: chave nao gerencia a organizacao (nao cria convite, nao mexe em cobranca).
Por isso o papel da chave e' limitado a member/viewer - uma chave vazada nao
consegue expulsar ninguem nem trocar o plano.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import ApiKey, agora_naive
from ..quota import verificar_cota_recurso
from ..schemas import ApiKeyCriada, ApiKeyCreate, ApiKeyOut
from ..tenancy import Contexto, contexto, exigir_gestao, gerar_chave

router = APIRouter(prefix="/orgs/keys", tags=["chaves"])

PAPEIS_DE_CHAVE = ("member", "viewer")


def _validar(papel: str) -> str:
    if papel not in PAPEIS_DE_CHAVE:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Chave aceita apenas os papeis: %s" % ", ".join(PAPEIS_DE_CHAVE),
        )
    return papel


@router.get("", response_model=list[ApiKeyOut])
def listar(
    incluir_revogadas: bool = Query(False),
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    consulta = select(ApiKey).where(ApiKey.org_id == ctx.org.id).order_by(ApiKey.id.desc())
    if not incluir_revogadas:
        consulta = consulta.where(ApiKey.revoked_at.is_(None))
    return list(db.execute(consulta).scalars())


@router.post("", response_model=ApiKeyCriada, status_code=status.HTTP_201_CREATED)
def criar(
    dados: ApiKeyCreate,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    papel = _validar(dados.role)
    ativas = db.execute(
        select(ApiKey).where(ApiKey.org_id == ctx.org.id, ApiKey.revoked_at.is_(None))
    ).scalars().all()
    verificar_cota_recurso(db, ctx.org, "chaves", len(ativas))

    completa, prefixo, chave_hash = gerar_chave()
    chave = ApiKey(
        org_id=ctx.org.id,
        name=dados.name,
        prefix=prefixo,
        key_hash=chave_hash,
        role=papel,
        created_by=ctx.user.id if ctx.user else None,
    )
    db.add(chave)
    db.commit()
    db.refresh(chave)
    # a chave completa aparece so' aqui; depois disso nao tem como recuperar
    return ApiKeyCriada(
        id=chave.id,
        name=chave.name,
        prefix=chave.prefix,
        role=chave.role,
        created_at=chave.created_at,
        key=completa,
    )


@router.post("/{key_id}/rotate", response_model=ApiKeyCriada)
def rotacionar(
    key_id: int,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    antiga = db.get(ApiKey, key_id)
    if antiga is None or antiga.org_id != ctx.org.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chave nao encontrada")
    if antiga.revoked_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Chave ja' revogada")

    antiga.revoked_at = agora_naive()
    completa, prefixo, chave_hash = gerar_chave()
    nova = ApiKey(
        org_id=ctx.org.id,
        name=antiga.name,
        prefix=prefixo,
        key_hash=chave_hash,
        role=antiga.role,
        created_by=ctx.user.id if ctx.user else None,
    )
    db.add(nova)
    db.commit()
    db.refresh(nova)
    return ApiKeyCriada(
        id=nova.id,
        name=nova.name,
        prefix=nova.prefix,
        role=nova.role,
        created_at=nova.created_at,
        key=completa,
    )


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
def revogar(
    key_id: int,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    chave = db.get(ApiKey, key_id)
    if chave is None or chave.org_id != ctx.org.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chave nao encontrada")
    chave.revoked_at = agora_naive()
    db.commit()
