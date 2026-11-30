"""Migracao de banco v2 (sem org) para v3: colunas novas + backfill de workspace."""
from __future__ import annotations

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.migrations import adicionar_colunas, migrar_dados

ESQUEMA_V2 = [
    "CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR(255) UNIQUE,"
    " password_hash VARCHAR(255), created_at DATETIME)",
    "CREATE TABLE documents (id INTEGER PRIMARY KEY, user_id INTEGER, filename VARCHAR(255),"
    " sha256 VARCHAR(64), size_bytes INTEGER, pages INTEGER, text_chars INTEGER,"
    " status VARCHAR(20), error TEXT, created_at DATETIME)",
]


def test_banco_v2_ganha_org_e_documento_migrado(tmp_path):
    engine = create_engine("sqlite:///%s" % (tmp_path / "v2.db"))
    with engine.begin() as conexao:
        for comando in ESQUEMA_V2:
            conexao.execute(text(comando))
        conexao.execute(
            text(
                "INSERT INTO users (id, email, password_hash) "
                "VALUES (1, 'velho@exemplo.com', 'hash')"
            )
        )
        conexao.execute(
            text(
                "INSERT INTO documents (id, user_id, filename, sha256, size_bytes, pages,"
                " text_chars, status) VALUES (1, 1, 'antigo.txt', 'abc123', 10, 1, 10, 'done')"
            )
        )

    colunas = adicionar_colunas(engine)
    assert "documents.org_id" in colunas
    assert "documents.storage_key" in colunas
    # idempotente: rodar de novo nao adiciona nada
    assert adicionar_colunas(engine) == []

    Base.metadata.create_all(bind=engine)  # cria organizations/memberships que faltam

    Sessao = sessionmaker(bind=engine)
    with Sessao() as sessao:
        migrados = migrar_dados(sessao)
        orgs = sessao.execute(text("SELECT id, name, slug FROM organizations")).all()
        documento = sessao.execute(
            text("SELECT org_id, uploaded_by FROM documents WHERE id = 1")
        ).one()
        vinculo = sessao.execute(
            text("SELECT role FROM memberships WHERE user_id = 1")
        ).one()

    assert migrados == 1
    assert len(orgs) == 1
    assert orgs[0][2] == "workspace-de-velho"
    assert documento[0] == orgs[0][0]
    assert documento[1] == "velho@exemplo.com"
    assert vinculo[0] == "owner"
