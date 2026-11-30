from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..models import Document, Job, Membership, Organization
from ..quota import verificar_cota_documento
from ..queueing import hash_conteudo, submit
from ..schemas import DocumentOut, JobOut
from ..storage import StorageIndisponivel, ler, remover, salvar
from ..tenancy import Contexto, contexto, exigir_escrita

router = APIRouter(prefix="/documents", tags=["documents"])

TIPOS_ACEITOS = (".pdf", ".txt", ".csv", ".md", ".xlsx", ".xlsm", ".xls")
MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xlsm": "application/vnd.ms-excel.sheet.macroenabled.12",
    ".xls": "application/vnd.ms-excel",
}


def _dono_do_registro(db: Session, org: Organization) -> int:
    """Com API key nao existe usuario; o registro fica no owner da org."""
    vinculo = db.execute(
        select(Membership)
        .where(Membership.org_id == org.id, Membership.role == "owner")
        .order_by(Membership.id)
    ).scalars().first()
    if vinculo is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Organizacao sem owner definido")
    return vinculo.user_id


def _buscar(db: Session, org_id: int, documento_id: int) -> Document:
    documento = db.get(Document, documento_id)
    # 404 (e nao 403) para nao confirmar que o id existe em outra organizacao
    if documento is None or documento.org_id != org_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Documento nao encontrado")
    return documento


@router.post("", response_model=DocumentOut, status_code=status.HTTP_202_ACCEPTED)
def enviar(
    arquivo: UploadFile = File(...),
    db: Session = Depends(get_db),
    ctx: Contexto = Depends(contexto),
):
    exigir_escrita(ctx)
    nome = arquivo.filename or "arquivo"
    if not nome.lower().endswith(TIPOS_ACEITOS):
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            "Formato nao suportado. Envie PDF, TXT, CSV, MD, XLSX ou XLS.",
        )

    conteudo = arquivo.file.read()
    limite = settings.max_upload_mb * 1024 * 1024
    if len(conteudo) > limite:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            "Arquivo maior que %d MB" % settings.max_upload_mb,
        )
    if not conteudo:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Arquivo vazio")

    # cota antes de gravar: 402 com motivo, nao erro no meio do pipeline
    verificar_cota_documento(db, ctx.org)

    digest = hash_conteudo(conteudo)
    try:
        chave = salvar(ctx.org.id, digest, nome, conteudo)
    except Exception as exc:  # storage fora do ar nao pode virar 500 cego
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Armazenamento indisponivel: %s" % exc
        )

    documento = Document(
        user_id=ctx.user.id if ctx.user else _dono_do_registro(db, ctx.org),
        org_id=ctx.org.id,
        uploaded_by=ctx.ator,
        filename=nome,
        sha256=digest,
        size_bytes=len(conteudo),
        storage_key=chave,
        status="queued",
    )
    db.add(documento)
    db.commit()
    db.refresh(documento)

    db.add(Job(document_id=documento.id, status="queued"))
    db.commit()

    from ..metrics import registro

    registro.documentos.inc(tipo=nome.rsplit(".", 1)[-1].lower())
    submit(documento.id, conteudo)

    db.refresh(documento)
    return documento


@router.get("", response_model=list[DocumentOut])
def listar(
    db: Session = Depends(get_db),
    ctx: Contexto = Depends(contexto),
    limite: int = Query(20, ge=1, le=100),
    pagina: int = Query(1, ge=1),
    status_filtro: str | None = Query(None, alias="status"),
):
    consulta = (
        select(Document)
        .where(Document.org_id == ctx.org.id)
        .order_by(Document.id.desc())
        .offset((pagina - 1) * limite)
        .limit(limite)
    )
    if status_filtro:
        consulta = consulta.where(Document.status == status_filtro)
    return list(db.execute(consulta).scalars())


@router.get("/{documento_id}", response_model=DocumentOut)
def detalhar(
    documento_id: int,
    db: Session = Depends(get_db),
    ctx: Contexto = Depends(contexto),
):
    return _buscar(db, ctx.org.id, documento_id)


@router.get("/{documento_id}/job", response_model=JobOut)
def trabalho(
    documento_id: int,
    db: Session = Depends(get_db),
    ctx: Contexto = Depends(contexto),
):
    _buscar(db, ctx.org.id, documento_id)
    tarefa = db.execute(select(Job).where(Job.document_id == documento_id)).scalar_one_or_none()
    if tarefa is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job nao encontrado")
    return tarefa


@router.get("/{documento_id}/file")
def baixar(
    documento_id: int,
    db: Session = Depends(get_db),
    ctx: Contexto = Depends(contexto),
):
    documento = _buscar(db, ctx.org.id, documento_id)
    try:
        conteudo = ler(documento.storage_key)
    except StorageIndisponivel as exc:
        raise HTTPException(status.HTTP_410_GONE, str(exc))

    extensao = "." + documento.filename.rsplit(".", 1)[-1].lower()
    return Response(
        content=conteudo,
        media_type=MEDIA_TYPES.get(extensao, "application/octet-stream"),
        headers={
            "Content-Disposition": 'attachment; filename="%s"' % documento.filename.replace('"', "")
        },
    )


@router.post("/{documento_id}/reprocess", response_model=DocumentOut, status_code=202)
def reprocessar(
    documento_id: int,
    db: Session = Depends(get_db),
    ctx: Contexto = Depends(contexto),
):
    """Roda de novo o pipeline no arquivo guardado - sem o cliente reenviar nada."""
    exigir_escrita(ctx)
    documento = _buscar(db, ctx.org.id, documento_id)
    try:
        conteudo = ler(documento.storage_key)
    except StorageIndisponivel as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc))

    documento.status = "queued"
    documento.error = None
    tarefa = db.execute(select(Job).where(Job.document_id == documento.id)).scalar_one_or_none()
    if tarefa is None:
        db.add(Job(document_id=documento.id, status="queued"))
    else:
        tarefa.status = "queued"
        tarefa.error = None
        tarefa.finished_at = None
    db.commit()

    submit(documento.id, conteudo)
    db.refresh(documento)
    return documento


@router.delete("/{documento_id}", status_code=status.HTTP_204_NO_CONTENT)
def remover_documento(
    documento_id: int,
    db: Session = Depends(get_db),
    ctx: Contexto = Depends(contexto),
):
    exigir_escrita(ctx)
    documento = _buscar(db, ctx.org.id, documento_id)
    chave = documento.storage_key
    db.delete(documento)
    db.commit()
    try:
        remover(chave)
    except Exception:  # arquivo orfao nao pode impedir o delete do registro
        pass
