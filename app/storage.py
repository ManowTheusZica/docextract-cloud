"""Guarda o arquivo original para permitir download e reprocessamento.

Modos:
  none  -> nao guarda (so' o hash). Barato, mas nao da' para reprocessar.
  disk  -> pasta local (default; usado em dev e em volume Docker).
  s3    -> MinIO/S3 compativel. Precisa de boto3 e credenciais no ambiente.

O caminho guardado no banco e' opaco de proposito: quem tem o banco nao
descobre o arquivo, e o download sempre passa pela checagem de organizacao.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from .config import settings


class StorageIndisponivel(Exception):
    pass


def _ext(nome: str) -> str:
    ext = os.path.splitext(nome or "")[1].lower()
    return ext if ext in (".pdf", ".txt", ".csv", ".md") else ".bin"


def montar_chave(org_id: int, sha256: str, nome: str) -> str:
    return "org-%d/%s%s" % (org_id, sha256[:32], _ext(nome))


def _cliente_s3():
    try:
        import boto3  # type: ignore
    except ImportError as exc:  # pragma: no cover - depende do ambiente
        raise StorageIndisponivel("boto3 nao instalado: pip install boto3") from exc
    kwargs = {"region_name": settings.s3_region}
    if settings.s3_endpoint:
        kwargs["endpoint_url"] = settings.s3_endpoint
    return boto3.client("s3", **kwargs)


def salvar(org_id: int, sha256: str, nome: str, conteudo: bytes) -> str | None:
    modo = settings.storage_mode.lower()
    if modo == "none":
        return None

    chave = montar_chave(org_id, sha256, nome)
    if modo == "s3":
        _cliente_s3().put_object(
            Bucket=settings.s3_bucket,
            Key=chave,
            Body=conteudo,
            ContentType="application/octet-stream",
        )
        return chave

    destino = Path(settings.storage_dir) / chave
    destino.parent.mkdir(parents=True, exist_ok=True)
    if not destino.exists():
        tmp = destino.with_suffix(destino.suffix + ".tmp")
        tmp.write_bytes(conteudo)
        tmp.replace(destino)
    return chave


def ler(chave: str | None) -> bytes:
    if not chave:
        raise StorageIndisponivel("Conteudo original nao guardado (STORAGE_MODE=none)")
    if settings.storage_mode.lower() == "s3":
        resposta = _cliente_s3().get_object(Bucket=settings.s3_bucket, Key=chave)
        return resposta["Body"].read()

    caminho = Path(settings.storage_dir) / chave
    if not caminho.exists():
        raise StorageIndisponivel("Arquivo original sumiu do armazenamento")
    return caminho.read_bytes()


def remover(chave: str | None) -> None:
    if not chave:
        return
    if settings.storage_mode.lower() == "s3":
        _cliente_s3().delete_object(Bucket=settings.s3_bucket, Key=chave)
        return
    caminho = Path(settings.storage_dir) / chave
    if caminho.exists():
        caminho.unlink()


def hash_conteudo(conteudo: bytes) -> str:
    return hashlib.sha256(conteudo).hexdigest()
