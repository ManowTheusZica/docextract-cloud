"""Limites por plano e medicao de uso.

O uso e' medido a partir dos proprios documentos do mes corrente: nada de
contador paralelo para desincronizar. Trade-off conhecido: a cota de paginas e'
verificada no upload, entao um documento grande pode passar do teto por 1
arquivo. Preferimos isso a recusar um job que ja' foi processado.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Document, Organization

LIMITES: dict[str, dict[str, int]] = {
    "free": {
        "docs_mes": 100,
        "paginas_mes": 500,
        "rpm": 60,
        "assentos": 3,
        "webhooks": 1,
        "chaves": 3,
        "storage_mb": 200,
    },
    "pro": {
        "docs_mes": 5000,
        "paginas_mes": 50000,
        "rpm": 600,
        "assentos": 25,
        "webhooks": 10,
        "chaves": 25,
        "storage_mb": 20000,
    },
}

PLANOS = {
    "free": {"nome": "Free", "preco_brl": 0, "descricao": "Para testar e projetos pessoais"},
    "pro": {"nome": "Pro", "preco_brl": 79, "descricao": "Para times e uso em producao"},
}


def limites_do_plano(plano: str) -> dict[str, int]:
    return LIMITES.get(plano, LIMITES["free"])


def inicio_do_mes(agora: datetime | None = None) -> datetime:
    agora = agora or datetime.now(timezone.utc)
    # naive UTC: o banco guarda DateTime sem timezone
    return datetime(agora.year, agora.month, 1)


def fim_do_mes(agora: datetime | None = None) -> datetime:
    agora = agora or datetime.now(timezone.utc)
    if agora.month == 12:
        return datetime(agora.year + 1, 1, 1)
    return datetime(agora.year, agora.month + 1, 1)


def uso_do_mes(db: Session, org_id: int, agora: datetime | None = None) -> dict[str, int]:
    inicio = inicio_do_mes(agora)
    linha = db.execute(
        select(
            func.count(Document.id),
            func.coalesce(func.sum(Document.pages), 0),
            func.coalesce(func.sum(Document.size_bytes), 0),
        ).where(Document.org_id == org_id, Document.created_at >= inicio)
    ).one()
    return {
        "documentos": int(linha[0] or 0),
        "paginas": int(linha[1] or 0),
        "bytes": int(linha[2] or 0),
    }


def resumo_uso(db: Session, org: Organization) -> dict:
    limites = limites_do_plano(org.plan)
    uso = uso_do_mes(db, org.id)

    def bloco(chave: str, valor: float, teto: int) -> dict:
        return {
            "uso": valor,
            "limite": teto,
            "restante": max(teto - valor, 0),
            "percentual": round(min(valor / teto * 100, 100), 1) if teto else 0.0,
        }

    return {
        "org": org.slug,
        "plano": org.plan,
        "renova_em": fim_do_mes().date().isoformat(),
        "documentos": bloco("documentos", uso["documentos"], limites["docs_mes"]),
        "paginas": bloco("paginas", uso["paginas"], limites["paginas_mes"]),
        "armazenamento_mb": bloco(
            "armazenamento_mb", round(uso["bytes"] / (1024 * 1024), 2), limites["storage_mb"]
        ),
    }


def _estourou(codigo: str, mensagem: str, usado: float, teto: int) -> HTTPException:
    return HTTPException(
        status.HTTP_402_PAYMENT_REQUIRED,
        detail={
            "code": codigo,
            "message": mensagem,
            "usado": usado,
            "limite": teto,
            "plano": "free",
            "acao": "faca upgrade em POST /billing/checkout ou aguarde a renovacao",
        },
    )


def verificar_cota_documento(db: Session, org: Organization) -> None:
    """Chamado antes de gravar o documento. Estoura 402 com motivo claro."""
    limites = limites_do_plano(org.plan)
    uso = uso_do_mes(db, org.id)

    if uso["documentos"] >= limites["docs_mes"]:
        raise _estourou(
            "quota_documentos",
            "Cota mensal de documentos do plano %s atingida" % org.plan,
            uso["documentos"],
            limites["docs_mes"],
        )
    if uso["paginas"] >= limites["paginas_mes"]:
        raise _estourou(
            "quota_paginas",
            "Cota mensal de paginas do plano %s atingida" % org.plan,
            uso["paginas"],
            limites["paginas_mes"],
        )
    if uso["bytes"] >= limites["storage_mb"] * 1024 * 1024:
        raise _estourou(
            "quota_storage",
            "Cota mensal de armazenamento do plano %s atingida" % org.plan,
            round(uso["bytes"] / (1024 * 1024), 2),
            limites["storage_mb"],
        )


def verificar_cota_recurso(db: Session, org: Organization, recurso: str, atual: int) -> None:
    """Assentos, chaves e webhooks: limite simples de quantidade."""
    limites = limites_do_plano(org.plan)
    teto = limites[recurso]
    if atual >= teto:
        raise _estourou(
            "quota_%s" % recurso,
            "Limite de %s do plano %s atingido" % (recurso, org.plan),
            atual,
            teto,
        )
