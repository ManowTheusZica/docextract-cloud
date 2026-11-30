"""Organizacoes, membros e convites.

Permissoes: qualquer membro le; member/admin escrevem documentos; owner/admin
gerenciam pessoas e chaves; so' o owner mexe em cobranca e apaga a org.
"""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Invite, Membership, Organization, User, agora_naive
from ..quota import PLANO_DONO, limites_do_plano, resumo_uso, verificar_cota_recurso
from ..schemas import (
    InviteAccept,
    InviteCreate,
    InviteOut,
    MemberOut,
    MemberUpdate,
    OrgCreate,
    OrgOut,
    OrgUpdate,
)
from ..tenancy import (
    PAPEIS,
    Contexto,
    contexto,
    criar_organizacao,
    exigir_dono,
    exigir_gestao,
    gerar_token_convite,
    hash_chave,
    usuario_do_contexto,
)

router = APIRouter(prefix="/orgs", tags=["organizacoes"])


def _usuario(ctx: Contexto) -> User:
    if ctx.user is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Essa acao exige login de usuario")
    return ctx.user


def _validar_papel(papel: str) -> str:
    if papel not in PAPEIS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Papel invalido. Use um de: %s" % ", ".join(PAPEIS),
        )
    return papel


@router.post("", response_model=OrgOut, status_code=status.HTTP_201_CREATED)
def criar(
    dados: OrgCreate,
    ctx: Contexto = Depends(usuario_do_contexto),
    db: Session = Depends(get_db),
):
    org = criar_organizacao(db, dados.name, _usuario(ctx))
    db.commit()
    db.refresh(org)
    return OrgOut(id=org.id, name=org.name, slug=org.slug, plan=org.plan, role="owner")


@router.get("", response_model=list[OrgOut])
def minhas_orgs(ctx: Contexto = Depends(usuario_do_contexto), db: Session = Depends(get_db)):
    linhas = db.execute(
        select(Organization, Membership.role)
        .join(Membership, Membership.org_id == Organization.id)
        .where(Membership.user_id == _usuario(ctx).id)
        .order_by(Organization.id)
    ).all()
    return [
        OrgOut(id=org.id, name=org.name, slug=org.slug, plan=org.plan, role=papel)
        for org, papel in linhas
    ]


@router.get("/current")
def atual(ctx: Contexto = Depends(contexto), db: Session = Depends(get_db)):
    return {
        "id": ctx.org.id,
        "name": ctx.org.name,
        "slug": ctx.org.slug,
        "plan": ctx.org.plan,
        "ilimitado": ctx.org.plan == PLANO_DONO,
        "role": ctx.role,
        "via": ctx.via,
        "ator": ctx.ator,
        "uso": resumo_uso(db, ctx.org),
    }


@router.patch("/current", response_model=OrgOut)
def renomear(
    dados: OrgUpdate,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    ctx.org.name = dados.name
    # slug fica estavel: link/identificador de API nao pode quebrar quando o nome muda
    db.commit()
    return OrgOut(
        id=ctx.org.id, name=ctx.org.name, slug=ctx.org.slug, plan=ctx.org.plan, role=ctx.role
    )


@router.get("/usage")
def uso(ctx: Contexto = Depends(contexto), db: Session = Depends(get_db)):
    return {
        "plano": ctx.org.plan,
        "ilimitado": ctx.org.plan == PLANO_DONO,
        "limites": limites_do_plano(ctx.org.plan),
        "uso": resumo_uso(db, ctx.org),
    }


@router.get("/members", response_model=list[MemberOut])
def membros(ctx: Contexto = Depends(contexto), db: Session = Depends(get_db)):
    linhas = db.execute(
        select(Membership, User.email)
        .join(User, User.id == Membership.user_id)
        .where(Membership.org_id == ctx.org.id)
        .order_by(Membership.id)
    ).all()
    return [
        MemberOut(
            user_id=vinculo.user_id, email=email, role=vinculo.role, created_at=vinculo.created_at
        )
        for vinculo, email in linhas
    ]


@router.patch("/members/{user_id}", response_model=MemberOut)
def trocar_papel(
    user_id: int,
    dados: MemberUpdate,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    papel = _validar_papel(dados.role)
    vinculo = db.execute(
        select(Membership).where(Membership.org_id == ctx.org.id, Membership.user_id == user_id)
    ).scalar_one_or_none()
    if vinculo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Membro nao encontrado")

    if vinculo.role == "owner" and papel != "owner":
        exigir_dono(ctx)
        _garantir_outro_owner(db, ctx.org.id, ignorar=user_id)

    vinculo.role = papel
    db.commit()
    usuario = db.get(User, user_id)
    return MemberOut(
        user_id=user_id, email=usuario.email, role=vinculo.role, created_at=vinculo.created_at
    )


@router.delete("/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remover_membro(
    user_id: int,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    vinculo = db.execute(
        select(Membership).where(Membership.org_id == ctx.org.id, Membership.user_id == user_id)
    ).scalar_one_or_none()
    if vinculo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Membro nao encontrado")
    if vinculo.role == "owner":
        exigir_dono(ctx)
        _garantir_outro_owner(db, ctx.org.id, ignorar=user_id)
    db.delete(vinculo)
    db.commit()


def _garantir_outro_owner(db: Session, org_id: int, ignorar: int) -> None:
    restantes = db.execute(
        select(Membership).where(
            Membership.org_id == org_id,
            Membership.role == "owner",
            Membership.user_id != ignorar,
        )
    ).scalars().all()
    if not restantes:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "A organizacao precisa de pelo menos um owner",
        )


@router.post("/invites", response_model=InviteOut, status_code=status.HTTP_201_CREATED)
def convidar(
    dados: InviteCreate,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    papel = _validar_papel(dados.role)
    assentos = db.execute(
        select(Membership).where(Membership.org_id == ctx.org.id)
    ).scalars().all()
    pendentes = db.execute(
        select(Invite).where(
            Invite.org_id == ctx.org.id, Invite.accepted_at.is_(None), Invite.expires_at > agora_naive()
        )
    ).scalars().all()
    verificar_cota_recurso(db, ctx.org, "assentos", len(assentos) + len(pendentes))

    email = str(dados.email).lower()
    ja_membro = db.execute(
        select(Membership)
        .join(User, User.id == Membership.user_id)
        .where(Membership.org_id == ctx.org.id, User.email == email)
    ).scalar_one_or_none()
    if ja_membro is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Essa pessoa ja e' membro")

    token, token_hash = gerar_token_convite()
    convite = Invite(
        org_id=ctx.org.id,
        email=email,
        role=papel,
        token_hash=token_hash,
        created_by=_usuario(ctx).id,
        expires_at=agora_naive() + timedelta(days=7),
    )
    db.add(convite)
    db.commit()
    db.refresh(convite)
    # Em producao este token vai por e-mail; aqui volta na resposta para o painel mostrar.
    return InviteOut(
        id=convite.id,
        email=convite.email,
        role=convite.role,
        expires_at=convite.expires_at,
        token=token,
    )


@router.get("/invites", response_model=list[InviteOut])
def listar_convites(ctx: Contexto = Depends(contexto), db: Session = Depends(get_db)):
    exigir_gestao(ctx)
    convites = db.execute(
        select(Invite).where(Invite.org_id == ctx.org.id).order_by(Invite.id.desc())
    ).scalars().all()
    return [
        InviteOut(
            id=c.id, email=c.email, role=c.role, expires_at=c.expires_at, accepted_at=c.accepted_at
        )
        for c in convites
    ]


@router.delete("/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
def revogar_convite(
    invite_id: int,
    ctx: Contexto = Depends(contexto),
    db: Session = Depends(get_db),
):
    exigir_gestao(ctx)
    convite = db.get(Invite, invite_id)
    if convite is None or convite.org_id != ctx.org.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Convite nao encontrado")
    db.delete(convite)
    db.commit()


@router.post("/invites/accept", response_model=OrgOut)
def aceitar_convite(
    dados: InviteAccept,
    ctx: Contexto = Depends(usuario_do_contexto),
    db: Session = Depends(get_db),
):
    convite = db.execute(
        select(Invite).where(Invite.token_hash == hash_chave(dados.token))
    ).scalar_one_or_none()
    if convite is None or convite.accepted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Convite invalido ou ja' usado")
    if convite.expires_at < agora_naive():
        raise HTTPException(status.HTTP_410_GONE, "Convite expirado; peca outro")

    usuario = _usuario(ctx)
    email = (usuario.email or "").lower()
    if email != convite.email.lower():
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Este convite foi enviado para %s" % convite.email,
        )

    existente = db.execute(
        select(Membership).where(
            Membership.org_id == convite.org_id, Membership.user_id == usuario.id
        )
    ).scalar_one_or_none()
    if existente is None:
        db.add(Membership(org_id=convite.org_id, user_id=usuario.id, role=convite.role))

    convite.accepted_at = agora_naive()
    db.commit()

    org = db.get(Organization, convite.org_id)
    return OrgOut(
        id=org.id, name=org.name, slug=org.slug, plan=org.plan, role=convite.role
    )
