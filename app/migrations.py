"""Migracao leve e idempotente: create_all + ALTER TABLE para bancos antigos.

Nao e' Alembic de proposito: o projeto tem 3 colunas novas e uma tabela por
recurso. Trocar por Alembic agora so' adicionaria cerimonia. Se o schema comecar
a mudar de forma destrutiva, e' aqui que se troca.
"""
from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from .models import Document, Membership, Organization, User

# tabela -> colunas que podem faltar em bancos criados antes do v3
COLUNAS_NOVAS: dict[str, list[tuple[str, str]]] = {
    "documents": [
        ("org_id", "INTEGER"),
        ("uploaded_by", "VARCHAR(255)"),
        ("storage_key", "VARCHAR(255)"),
    ],
}


def adicionar_colunas(engine: Engine) -> list[str]:
    inspetor = inspect(engine)
    tabelas = set(inspetor.get_table_names())
    aplicadas: list[str] = []

    with engine.begin() as conexao:
        for tabela, colunas in COLUNAS_NOVAS.items():
            if tabela not in tabelas:
                continue
            existentes = {coluna["name"] for coluna in inspetor.get_columns(tabela)}
            for nome, tipo in colunas:
                if nome in existentes:
                    continue
                conexao.execute(text("ALTER TABLE %s ADD COLUMN %s %s" % (tabela, nome, tipo)))
                aplicadas.append("%s.%s" % (tabela, nome))
    return aplicadas


def migrar_dados(sessao: Session) -> int:
    """Cada usuario antigo ganha um workspace; documentos orfaos entram nele."""
    migrados = 0
    usuarios = sessao.query(User).all()
    for usuario in usuarios:
        vinculo = (
            sessao.query(Membership).filter(Membership.user_id == usuario.id).first()
        )
        if vinculo is not None:
            org_id = vinculo.org_id
        else:
            nome = "Workspace de %s" % usuario.email.split("@")[0]
            org = Organization(name=nome[:120], slug=_slug_livre(sessao, nome))
            sessao.add(org)
            sessao.flush()
            sessao.add(Membership(org_id=org.id, user_id=usuario.id, role="owner"))
            sessao.flush()
            org_id = org.id

        orfaos = (
            sessao.query(Document)
            .filter(Document.user_id == usuario.id, Document.org_id.is_(None))
            .all()
        )
        for documento in orfaos:
            documento.org_id = org_id
            documento.uploaded_by = usuario.email
            migrados += 1
    sessao.commit()
    return migrados


def _slug_livre(sessao: Session, nome: str) -> str:
    import re

    base = re.sub(r"[^a-z0-9]+", "-", nome.lower()).strip("-") or "org"
    candidato, contador = base[:100], 2
    while sessao.query(Organization).filter(Organization.slug == candidato).first():
        candidato = "%s-%d" % (base[:95], contador)
        contador += 1
    return candidato


def aplicar(engine: Engine, sessao_factory) -> dict:
    colunas = adicionar_colunas(engine)
    sessao = sessao_factory()
    try:
        documentos = migrar_dados(sessao)
    finally:
        sessao.close()
    return {"colunas_adicionadas": colunas, "documentos_migrados": documentos}
