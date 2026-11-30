import os
import tempfile
import uuid
from pathlib import Path

import pytest

BANCO = Path(tempfile.mkdtemp(prefix="docextract-teste-")) / "teste.db"
os.environ["DATABASE_URL"] = "sqlite:///%s" % BANCO
os.environ["SECRET_KEY"] = "chave-de-teste"
os.environ["QUEUE_MODE"] = "inline"
os.environ["RATE_LIMIT_PER_MINUTE"] = "1000"
os.environ["STORAGE_MODE"] = "disk"
os.environ["STORAGE_DIR"] = str(BANCO.parent / "storage")
os.environ["STRIPE_WEBHOOK_SECRET"] = "whsec_teste_local"
os.environ["WEBHOOK_TIMEOUT"] = "2"
os.environ["WEBHOOK_RETRIES"] = "2"

from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    Base.metadata.create_all(bind=engine)
    with TestClient(app) as c:
        yield c


def criar_usuario(client) -> dict:
    """Registra + loga e devolve email, senha, headers e id."""
    email = "teste-%s@exemplo.com" % uuid.uuid4().hex[:12]
    senha = "senha-forte-123"
    criado = client.post("/auth/register", json={"email": email, "password": senha})
    assert criado.status_code == 201, criado.text
    resposta = client.post("/auth/login", json={"email": email, "password": senha})
    token = resposta.json()["access_token"]
    return {
        "id": criado.json()["id"],
        "email": email,
        "senha": senha,
        "headers": {"Authorization": "Bearer %s" % token},
    }


@pytest.fixture
def usuario(client):
    return criar_usuario(client)
