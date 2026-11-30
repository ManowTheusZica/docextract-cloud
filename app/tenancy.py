"""Multi-tenancy: resolve de quem e' a requisicao e o que ela pode fazer.

Dois jeitos de autenticar, um unico contexto:
  Authorization: Bearer <jwt>   -> usuario logado (painel)
  X-API-Key: dx_...             -> integracao servidor-a-servidor

Regra de ouro: toda consulta de documento/chave/webhook filtra por org_id. Sem
esse filtro o produto vaza dado entre clientes - e' o bug mais caro que existe.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db
from .models import ApiKey, Membership, Organization, User, agora_naive
from .quota import PLANO_DONO, limites_do_plano
from .security import decode_token

PAPEIS = ("owner", "admin", "member", "viewer")
_PODE_ESCREVER = ("owner", "admin", "member")
_PODE_GERENCIAR = ("owner", "admin")

PREFIXO_CHAVE = "dx_live_"
_janelas: dict[str, deque] = defaultdict(deque)


@dataclass
class Contexto:
    org: Organization
    role: str
    user: User | None
    via: str  # "jwt" | "key"
    ator: str
    api_key_id: int | None = None

    @property
    def pode_escrever(self) -> bool:
        return self.role in _PODE_ESCREVER

    @property
    def pode_gerenciar(self) -> bool:
        return self.role in _PODE_GERENCIAR


def exigir_escrita(ctx: Contexto) -> None:
    if not ctx.pode_escrever:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "O papel '%s' nao pode enviar ou apagar documentos" % ctx.role,
        )


def exigir_gestao(ctx: Contexto) -> None:
    if not ctx.pode_gerenciar:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "O papel '%s' nao pode gerenciar a organizacao" % ctx.role,
        )


def exigir_dono(ctx: Contexto) -> None:
    if ctx.role != "owner":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Apenas o owner pode fazer isso")


def slugificar(texto: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (texto or "").lower()).strip("-")
    return base or "org"


def slug_unico(db: Session, texto: str) -> str:
    base = slugificar(texto)[:100]
    candidato, contador = base, 2
    while db.execute(select(Organization.id).where(Organization.slug == candidato)).first():
        candidato = "%s-%d" % (base, contador)
        contador += 1
    return candidato


def emails_dono() -> set:
    """OWNER_EMAILS do ambiente, normalizado (minusculo, sem espaco)."""
    return {item.strip().lower() for item in settings.owner_emails.split(",") if item.strip()}


def eh_email_dono(email: str | None) -> bool:
    return bool(email) and email.strip().lower() in emails_dono()


def aplicar_plano_dono(db: Session, org: Organization, usuario: User | None) -> Organization:
    """Dono nao tem teto: qualquer org dele vira plano owner.

    Roda no maximo uma vez por request e so' grava quando muda algo, entao o
    custo e' uma comparacao de string no caminho quente.
    """
    if usuario is not None and org.plan != PLANO_DONO and eh_email_dono(usuario.email):
        org.plan = PLANO_DONO
        db.commit()
        db.refresh(org)
    return org


def criar_organizacao(db: Session, nome: str, dono: User | None = None) -> Organization:
    org = Organization(name=nome[:120], slug=slug_unico(db, nome))
    db.add(org)
    db.flush()
    if dono is not None:
        db.add(Membership(org_id=org.id, user_id=dono.id, role="owner"))
        db.flush()
    return org


def organizacao_do_usuario(db: Session, usuario: User) -> Organization:
    """Primeira org do usuario; se nao tem nenhuma, cria o workspace pessoal."""
    vinculo = db.execute(
        select(Membership).where(Membership.user_id == usuario.id).order_by(Membership.id)
    ).scalars().first()
    if vinculo is not None:
        org = db.get(Organization, vinculo.org_id)
        if org is not None:
            return org
    org = criar_organizacao(db, "Workspace de %s" % usuario.email.split("@")[0], usuario)
    db.commit()
    db.refresh(org)
    return org


def papel_do_usuario(db: Session, org_id: int, user_id: int) -> str | None:
    vinculo = db.execute(
        select(Membership).where(Membership.org_id == org_id, Membership.user_id == user_id)
    ).scalar_one_or_none()
    return vinculo.role if vinculo else None


# ---------------------------------------------------------------- chaves de API


def gerar_chave() -> tuple[str, str, str]:
    """Devolve (chave_completa, prefixo, hash). A completa nao e' guardada."""
    corpo = PREFIXO_CHAVE + secrets.token_urlsafe(32)
    prefixo = corpo[: len(PREFIXO_CHAVE) + 8]
    return corpo, prefixo, hash_chave(corpo)


def hash_chave(chave: str) -> str:
    return hashlib.sha256(chave.encode("utf-8")).hexdigest()


def gerar_token_convite() -> tuple[str, str]:
    token = base64.urlsafe_b64encode(secrets.token_bytes(24)).decode().rstrip("=")
    return token, hash_chave(token)


def _limitar_por_chave(prefixo: str, limite: int | None) -> None:
    if limite is None:
        return
    agora = datetime.now(timezone.utc).timestamp()
    janela = _janelas[prefixo]
    while janela and agora - janela[0] > 60:
        janela.popleft()
    if len(janela) >= limite:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Rate limit da chave estourado: %d req/min (plano). Tente em 1 minuto." % limite,
            headers={"Retry-After": "60"},
        )
    janela.append(agora)


def _contexto_por_chave(db: Session, chave: str) -> Contexto:
    prefixo = chave[: len(PREFIXO_CHAVE) + 8]
    candidatas = db.execute(
        select(ApiKey).where(ApiKey.prefix == prefixo, ApiKey.revoked_at.is_(None))
    ).scalars().all()
    alvo = None
    for candidata in candidatas:
        if hmac.compare_digest(candidata.key_hash, hash_chave(chave)):
            alvo = candidata
            break
    if alvo is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "API key invalida ou revogada")

    org = db.get(Organization, alvo.org_id)
    if org is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Organizacao da chave nao existe")

    _limitar_por_chave(prefixo, limites_do_plano(org.plan)["rpm"])

    agora = agora_naive()
    if alvo.last_used_at is None or (agora - alvo.last_used_at).total_seconds() > 60:
        alvo.last_used_at = agora
        db.commit()

    return Contexto(
        org=org,
        role=alvo.role,
        user=None,
        via="key",
        ator="chave:%s" % alvo.prefix,
        api_key_id=alvo.id,
    )


def contexto(
    x_api_key: str | None = Header(None, alias="X-API-Key"),
    x_org_slug: str | None = Header(None, alias="X-Org-Slug"),
    authorization: str | None = Header(None),
    db: Session = Depends(get_db),
) -> Contexto:
    if x_api_key:
        return _contexto_por_chave(db, x_api_key.strip())

    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Informe 'Authorization: Bearer <token>' ou 'X-API-Key: dx_...'",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = authorization.split(" ", 1)[1].strip()
    dados = decode_token(token)
    usuario = db.get(User, int(dados["sub"]))
    if usuario is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Usuario nao existe")

    if x_org_slug:
        org = db.execute(
            select(Organization).where(Organization.slug == x_org_slug.strip())
        ).scalar_one_or_none()
        if org is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Organizacao nao encontrada")
        papel = papel_do_usuario(db, org.id, usuario.id)
        if papel is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Voce nao participa dessa organizacao")
        org = aplicar_plano_dono(db, org, usuario)
        _limitar_por_chave("user:%d" % usuario.id, limites_do_plano(org.plan)["rpm"])
        return Contexto(org=org, role=papel, user=usuario, via="jwt", ator=usuario.email)

    org = organizacao_do_usuario(db, usuario)
    org = aplicar_plano_dono(db, org, usuario)
    _limitar_por_chave("user:%d" % usuario.id, limites_do_plano(org.plan)["rpm"])
    papel = papel_do_usuario(db, org.id, usuario.id) or "viewer"
    return Contexto(org=org, role=papel, user=usuario, via="jwt", ator=usuario.email)


def usuario_do_contexto(ctx: Contexto = Depends(contexto)) -> Contexto:
    """Garante que a chamada veio de uma pessoa (e nao de uma API key)."""
    if ctx.user is None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Essa acao exige login de usuario; API key nao gerencia a organizacao",
        )
    return ctx
