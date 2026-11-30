"""Limites por plano e medicao de uso.

O uso e' medido a partir dos proprios documentos do mes corrente: nada de
contador paralelo para desincronizar.

Ilimitado e' representado por None (e nao por um numero gigante): assim a
checagem de cota e' literalmente pulada e o JSON sai com null, que o painel
mostra como "ilimitado". Um teto de 1 bilhao seria mentira com cara de verdade.

Trade-off conhecido: a cota de paginas e' verificada no upload, entao um
documento grande pode passar do teto por 1 arquivo. Preferimos isso a recusar
um job que ja' foi processado.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Document, Organization

LIMITES: dict[str, dict[str, int | None]] = {
    "free": {
        "docs_mes": 100,
        "paginas_mes": 500,
        "rpm": 120,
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
    "business": {
        "docs_mes": 25000,
        "paginas_mes": 250000,
        "rpm": 1200,
        "assentos": 100,
        "webhooks": 50,
        "chaves": 100,
        "storage_mb": 100000,
    },
    "enterprise": {
        "docs_mes": 100000,
        "paginas_mes": 1000000,
        "rpm": 3000,
        "assentos": 500,
        "webhooks": 200,
        "chaves": 500,
        "storage_mb": 500000,
    },
    # plano do dono: sem teto em nada, nao aparece na lista de assinaturas
    "owner": {
        "docs_mes": None,
        "paginas_mes": None,
        "rpm": None,
        "assentos": None,
        "webhooks": None,
        "chaves": None,
        "storage_mb": None,
    },
}

PLANOS = {
    "free": {
        "nome": "Free",
        "preco_brl": 0,
        "descricao": "Para testar e projetos pessoais",
        "destaque": False,
    },
    "pro": {
        "nome": "Pro",
        "preco_brl": 79,
        "descricao": "Para times e uso em produção",
        "destaque": True,
    },
    "business": {
        "nome": "Business",
        "preco_brl": 249,
        "descricao": "Para operação com volume e vários setores",
        "destaque": False,
    },
    "enterprise": {
        "nome": "Enterprise",
        "preco_brl": 899,
        "descricao": "Para volume alto, integrações e SLA",
        "destaque": False,
    },
}

PLANOS_ASSINAVEIS = ("free", "pro", "business", "enterprise")
PLANO_DONO = "owner"


def limites_do_plano(plano: str) -> dict[str, int | None]:
    return LIMITES.get(plano, LIMITES["free"])


def eh_ilimitado(valor: int | None) -> bool:
    return valor is None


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

    def bloco(valor: float, teto: int | None) -> dict:
        if teto is None:
            return {
                "uso": valor,
                "limite": None,
                "restante": None,
                "percentual": 0.0,
                "ilimitado": True,
            }
        return {
            "uso": valor,
            "limite": teto,
            "restante": max(teto - valor, 0),
            "percentual": round(min(valor / teto * 100, 100), 1) if teto else 0.0,
            "ilimitado": False,
        }

    return {
        "org": org.slug,
        "plano": org.plan,
        "ilimitado": org.plan == PLANO_DONO,
        "renova_em": fim_do_mes().date().isoformat(),
        "documentos": bloco(uso["documentos"], limites["docs_mes"]),
        "paginas": bloco(uso["paginas"], limites["paginas_mes"]),
        "armazenamento_mb": bloco(
            round(uso["bytes"] / (1024 * 1024), 2), limites["storage_mb"]
        ),
    }


def _estourou(
    codigo: str, mensagem: str, usado: float, teto: int, plano: str
) -> HTTPException:
    return HTTPException(
        status.HTTP_402_PAYMENT_REQUIRED,
        detail={
            "code": codigo,
            "message": mensagem,
            "usado": usado,
            "limite": teto,
            "plano": plano,
            "acao": "faça upgrade em POST /billing/checkout ou aguarde a renovação",
        },
    )


def verificar_cota_documento(db: Session, org: Organization) -> None:
    """Chamado antes de gravar o documento. Estoura 402 com motivo claro."""
    if org.plan == PLANO_DONO:
        return
    limites = limites_do_plano(org.plan)

    teto_docs = limites["docs_mes"]
    teto_paginas = limites["paginas_mes"]
    teto_storage = limites["storage_mb"]
    if teto_docs is None or teto_paginas is None or teto_storage is None:
        return

    uso = uso_do_mes(db, org.id)

    if uso["documentos"] >= teto_docs:
        raise _estourou(
            "quota_documentos",
            "Cota mensal de documentos do plano %s atingida" % org.plan,
            uso["documentos"],
            teto_docs,
            org.plan,
        )
    if uso["paginas"] >= teto_paginas:
        raise _estourou(
            "quota_paginas",
            "Cota mensal de paginas do plano %s atingida" % org.plan,
            uso["paginas"],
            teto_paginas,
            org.plan,
        )
    if uso["bytes"] >= teto_storage * 1024 * 1024:
        raise _estourou(
            "quota_storage",
            "Cota mensal de armazenamento do plano %s atingida" % org.plan,
            round(uso["bytes"] / (1024 * 1024), 2),
            teto_storage,
            org.plan,
        )


def verificar_cota_recurso(db: Session, org: Organization, recurso: str, atual: int) -> None:
    """Assentos, chaves e webhooks: limite simples de quantidade."""
    teto = limites_do_plano(org.plan)[recurso]
    if teto is None:
        return
    if atual >= teto:
        raise _estourou(
            "quota_%s" % recurso,
            "Limite de %s do plano %s atingido" % (recurso, org.plan),
            atual,
            teto,
            org.plan,
        )
