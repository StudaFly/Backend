"""Student documents: private to their owner, encrypted before reaching the object storage.

Every query filters on the owner: another user's document is "not found" (404, never 403),
whatever their role, so ids cannot be enumerated. Logs never contain file names or content.
"""

import hashlib
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date

from fastapi import UploadFile
from sqlalchemy import Select, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core import document_crypto
from src.app.core.config import settings
from src.app.core.exceptions import NotFoundError, StudaFlyException
from src.app.models.document import (
    Document,
    DocumentAccessLog,
    DocumentReminder,
    UserDocumentKey,
)
from src.app.models.enums import DocumentAction, DocumentCategory
from src.app.models.mobility import Mobility
from src.app.models.task import Task
from src.app.schemas.document import DocumentRead, DocumentUpdate, DocumentUsage
from src.app.services import cache_service, document_files, storage_service

logger = logging.getLogger(__name__)

_MB = 1024 * 1024
MAX_PER_PAGE = 200


class QuotaExceededError(StudaFlyException):
    def __init__(self) -> None:
        super().__init__(
            "Your document storage is full", code="DOCUMENTS_QUOTA_EXCEEDED", status_code=409
        )


class TooManyUploadsError(StudaFlyException):
    def __init__(self) -> None:
        super().__init__(
            "Too many uploads, try again later", code="TOO_MANY_UPLOADS", status_code=429
        )


@dataclass(frozen=True)
class DocumentUpload:
    category: DocumentCategory
    display_name: str | None = None
    expires_at: date | None = None
    checklist_task_id: uuid.UUID | None = None


@dataclass(frozen=True)
class DocumentContent:
    document: Document
    content: bytes

    @property
    def filename(self) -> str:
        return document_files.download_name(self.document.display_name, self.document.mime_type)


def max_file_bytes() -> int:
    return settings.DOCUMENTS_MAX_FILE_SIZE_MB * _MB


def quota_bytes() -> int:
    return settings.DOCUMENTS_USER_QUOTA_MB * _MB


# --- Ownership ---------------------------------------------------------------------------------


async def _get_mobility(db: AsyncSession, user_id: uuid.UUID, mobility_id: uuid.UUID) -> Mobility:
    mobility = await db.scalar(
        select(Mobility).where(Mobility.id == mobility_id, Mobility.user_id == user_id)
    )
    if mobility is None:
        raise NotFoundError("Mobility not found")
    return mobility


async def _check_task(db: AsyncSession, mobility_id: uuid.UUID, task_id: uuid.UUID) -> None:
    """The task must belong to the same mobility (hence to the same student)."""
    found = await db.scalar(
        select(Task.id).where(Task.id == task_id, Task.mobility_id == mobility_id)
    )
    if found is None:
        raise NotFoundError("Task not found")


async def _get_document(db: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    document = await db.scalar(
        select(Document).where(Document.id == document_id, Document.owner_id == user_id)
    )
    if document is None:
        raise NotFoundError("Document not found")
    return document


# --- Keys and access log -----------------------------------------------------------------------


async def _data_key(db: AsyncSession, user_id: uuid.UUID, *, create: bool) -> bytes:
    """The user's clear data key. With create, also locks the row until the commit: the
    uploads of one user are serialized, which keeps the quota check exact."""
    document_crypto.ensure_configured()
    if create:
        await db.execute(
            insert(UserDocumentKey)
            .values(
                user_id=user_id,
                wrapped_key=document_crypto.wrap_key(document_crypto.generate_data_key(), user_id),
                key_version=document_crypto.KEY_VERSION,
            )
            .on_conflict_do_nothing(index_elements=["user_id"])
        )
    query = select(UserDocumentKey).where(UserDocumentKey.user_id == user_id)
    row = await db.scalar(query.with_for_update() if create else query)
    if row is None:
        logger.error("Document key missing for user %s", user_id)
        raise document_crypto.DocumentIntegrityError()
    return document_crypto.unwrap_key(row.wrapped_key, user_id, row.key_version)


def _log(db: AsyncSession, actor_id: uuid.UUID, document_id: uuid.UUID, action: DocumentAction):
    db.add(DocumentAccessLog(actor_id=actor_id, document_id=document_id, action=action.value))


async def _used_bytes(db: AsyncSession, user_id: uuid.UUID) -> int:
    used = await db.scalar(
        select(func.coalesce(func.sum(Document.size_bytes), 0)).where(Document.owner_id == user_id)
    )
    return int(used or 0)


async def _check_upload_rate(user_id: uuid.UUID) -> None:
    count = await cache_service.incr(f"documents:uploads:{user_id}", 3600)
    if count > settings.DOCUMENTS_UPLOADS_PER_HOUR:
        raise TooManyUploadsError()


# --- Queries -----------------------------------------------------------------------------------


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def list_documents(
    db: AsyncSession,
    user_id: uuid.UUID,
    mobility_id: uuid.UUID,
    *,
    category: DocumentCategory | None = None,
    q: str | None = None,
    checklist_task_id: uuid.UUID | None = None,
    page: int = 1,
    per_page: int = 50,
) -> tuple[list[DocumentRead], int]:
    await _get_mobility(db, user_id, mobility_id)
    query: Select = select(Document).where(
        Document.owner_id == user_id, Document.mobility_id == mobility_id
    )
    if category is not None:
        query = query.where(Document.category == category)
    if checklist_task_id is not None:
        query = query.where(Document.checklist_task_id == checklist_task_id)
    if q and q.strip():
        query = query.where(
            Document.display_name.ilike(f"%{_escape_like(q.strip())}%", escape="\\")
        )

    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(
        query.order_by(Document.created_at.desc(), Document.id)
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    return [DocumentRead.model_validate(d) for d in rows], total or 0


async def get_document(
    db: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID
) -> DocumentRead:
    return DocumentRead.model_validate(await _get_document(db, user_id, document_id))


async def usage(db: AsyncSession, user_id: uuid.UUID) -> DocumentUsage:
    count = await db.scalar(
        select(func.count()).select_from(Document).where(Document.owner_id == user_id)
    )
    return DocumentUsage(
        used_bytes=await _used_bytes(db, user_id),
        quota_bytes=quota_bytes(),
        max_file_bytes=max_file_bytes(),
        count=count or 0,
    )


# --- Upload ------------------------------------------------------------------------------------


async def upload_document(
    db: AsyncSession,
    user_id: uuid.UUID,
    mobility_id: uuid.UUID,
    file: UploadFile,
    upload: DocumentUpload,
) -> DocumentRead:
    await _get_mobility(db, user_id, mobility_id)
    if upload.checklist_task_id is not None:
        await _check_task(db, mobility_id, upload.checklist_task_id)
    document_crypto.ensure_configured()
    await _check_upload_rate(user_id)

    raw = await document_files.read_limited(
        file, max_file_bytes(), settings.DOCUMENTS_MAX_FILE_SIZE_MB
    )
    mime_type, content = document_files.sanitize(raw)
    if len(content) > max_file_bytes():
        raise document_files.FileTooLargeError(settings.DOCUMENTS_MAX_FILE_SIZE_MB)

    data_key = await _data_key(db, user_id, create=True)
    if await _used_bytes(db, user_id) + len(content) > quota_bytes():
        raise QuotaExceededError()

    document_id = uuid.uuid4()
    key = storage_service.object_key(user_id, document_id)
    nonce, ciphertext = document_crypto.encrypt_file(data_key, content, user_id, document_id)
    original_filename = document_files.clean_filename(file.filename)
    document = Document(
        id=document_id,
        owner_id=user_id,
        mobility_id=mobility_id,
        checklist_task_id=upload.checklist_task_id,
        display_name=document_files.clean_filename(upload.display_name, original_filename),
        original_filename=original_filename,
        mime_type=mime_type,
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        category=upload.category,
        expires_at=upload.expires_at,
        storage_key=key,
        nonce=nonce,
    )

    await storage_service.get_storage().put(key, ciphertext)
    try:
        db.add(document)
        _log(db, user_id, document_id, DocumentAction.UPLOAD)
        await db.commit()
    except Exception:
        await db.rollback()
        await _delete_objects_quietly([key])
        raise
    await db.refresh(document)
    return DocumentRead.model_validate(document)


# --- Content -----------------------------------------------------------------------------------


async def read_content(
    db: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID, *, download: bool = False
) -> DocumentContent:
    document = await _get_document(db, user_id, document_id)
    data_key = await _data_key(db, user_id, create=False)
    ciphertext = await storage_service.get_storage().get(document.storage_key)
    try:
        content = document_crypto.decrypt_file(
            data_key, document.nonce, ciphertext, user_id, document.id
        )
    except document_crypto.DocumentIntegrityError:
        logger.error("Document %s failed its integrity check", document.id)
        raise
    _log(db, user_id, document.id, DocumentAction.DOWNLOAD if download else DocumentAction.VIEW)
    await db.commit()
    return DocumentContent(document=document, content=content)


async def export_contents(
    db: AsyncSession, user_id: uuid.UUID
) -> AsyncIterator[tuple[Document, bytes]]:
    """Every document of the user with its clear content, one at a time (GDPR portability).
    Each read is logged as an export; the caller commits."""
    documents = list(
        await db.scalars(
            select(Document)
            .where(Document.owner_id == user_id)
            .order_by(Document.created_at, Document.id)
        )
    )
    if not documents:
        return
    data_key = await _data_key(db, user_id, create=False)
    storage = storage_service.get_storage()
    for document in documents:
        ciphertext = await storage.get(document.storage_key)
        content = document_crypto.decrypt_file(
            data_key, document.nonce, ciphertext, user_id, document.id
        )
        _log(db, user_id, document.id, DocumentAction.EXPORT)
        yield document, content


# --- Update / delete ---------------------------------------------------------------------------


async def update_document(
    db: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID, payload: DocumentUpdate
) -> DocumentRead:
    document = await _get_document(db, user_id, document_id)
    changes = payload.model_dump(exclude_unset=True)

    target_mobility = changes.get("mobility_id") or document.mobility_id
    if target_mobility != document.mobility_id:
        await _get_mobility(db, user_id, target_mobility)
        document.mobility_id = target_mobility
        # A task belongs to one mobility: the link does not follow the document.
        if "checklist_task_id" not in changes:
            document.checklist_task_id = None

    if "checklist_task_id" in changes:
        task_id = changes["checklist_task_id"]
        if task_id is not None:
            await _check_task(db, target_mobility, task_id)
        document.checklist_task_id = task_id

    if changes.get("display_name"):
        document.display_name = document_files.clean_filename(
            changes["display_name"], document.display_name
        )
    if changes.get("category"):
        document.category = changes["category"]
    if "expires_at" in changes and changes["expires_at"] != document.expires_at:
        document.expires_at = changes["expires_at"]
        # New date: every reminder threshold applies again.
        await db.execute(
            delete(DocumentReminder).where(DocumentReminder.document_id == document.id)
        )

    _log(db, user_id, document.id, DocumentAction.UPDATE)
    await db.commit()
    await db.refresh(document)
    return DocumentRead.model_validate(document)


async def delete_document(db: AsyncSession, user_id: uuid.UUID, document_id: uuid.UUID) -> None:
    """Final: the encrypted object first (the row stays if the storage fails), then the row."""
    document = await _get_document(db, user_id, document_id)
    await storage_service.get_storage().delete(document.storage_key)
    _log(db, user_id, document.id, DocumentAction.DELETE)
    await db.delete(document)
    await db.commit()


async def delete_objects(db: AsyncSession, *where) -> int:
    """Deletes the stored objects of the matching documents (before their rows are removed by
    a cascade: mobility or account deletion). Raises if the storage is unavailable."""
    keys = list(await db.scalars(select(Document.storage_key).where(*where)))
    storage = storage_service.get_storage()
    for key in keys:
        await storage.delete(key)
    return len(keys)


async def _delete_objects_quietly(keys: list[str]) -> None:
    try:
        storage = storage_service.get_storage()
        for key in keys:
            await storage.delete(key)
    except StudaFlyException:
        logger.warning("Could not remove %d orphan object(s) from the storage", len(keys))
