from datetime import date
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.authz import Actor, require_account_type
from src.app.db.session import get_db
from src.app.models.enums import AccountType, DocumentCategory
from src.app.schemas.common import PaginatedResponse, ResponseBase
from src.app.schemas.document import DocumentRead, DocumentUpdate, DocumentUsage
from src.app.services import document_service
from src.app.services.document_service import DocumentUpload

# Documents are a student feature, private to their owner: staff and admins have no access.
student = require_account_type(AccountType.STUDENT)

mobility_router = APIRouter()
document_router = APIRouter()


def _content_disposition(kind: str, filename: str) -> str:
    ascii_name = filename.encode("ascii", "ignore").decode().replace('"', "") or "document"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


@mobility_router.get("/{mobility_id}/documents", response_model=PaginatedResponse[DocumentRead])
async def list_documents(
    mobility_id: UUID,
    category: DocumentCategory | None = None,
    q: str | None = Query(default=None, max_length=100),
    checklist_task_id: UUID | None = Query(default=None, alias="checklistTaskId"),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=50, ge=1, le=document_service.MAX_PER_PAGE, alias="perPage"),
    actor: Actor = Depends(student),
    db: AsyncSession = Depends(get_db),
) -> PaginatedResponse[DocumentRead]:
    items, total = await document_service.list_documents(
        db,
        actor.user.id,
        mobility_id,
        category=category,
        q=q,
        checklist_task_id=checklist_task_id,
        page=page,
        per_page=per_page,
    )
    return PaginatedResponse(data=items, total=total, page=page, per_page=per_page)


@mobility_router.post(
    "/{mobility_id}/documents", response_model=ResponseBase[DocumentRead], status_code=201
)
async def upload_document(
    mobility_id: UUID,
    file: UploadFile = File(...),
    category: DocumentCategory = Form(...),
    display_name: str | None = Form(default=None, alias="displayName", max_length=255),
    expires_at: date | None = Form(default=None, alias="expiresAt"),
    checklist_task_id: UUID | None = Form(default=None, alias="checklistTaskId"),
    actor: Actor = Depends(student),
    db: AsyncSession = Depends(get_db),
) -> ResponseBase[DocumentRead]:
    document = await document_service.upload_document(
        db,
        actor.user.id,
        mobility_id,
        file,
        DocumentUpload(
            category=category,
            display_name=display_name,
            expires_at=expires_at,
            checklist_task_id=checklist_task_id,
        ),
    )
    return ResponseBase(data=document, message="Document uploaded successfully")


# Declared before /{document_id}.
@document_router.get("/usage", response_model=ResponseBase[DocumentUsage])
async def get_usage(
    actor: Actor = Depends(student),
    db: AsyncSession = Depends(get_db),
) -> ResponseBase[DocumentUsage]:
    return ResponseBase(data=await document_service.usage(db, actor.user.id))


@document_router.get("/{document_id}", response_model=ResponseBase[DocumentRead])
async def get_document(
    document_id: UUID,
    actor: Actor = Depends(student),
    db: AsyncSession = Depends(get_db),
) -> ResponseBase[DocumentRead]:
    return ResponseBase(data=await document_service.get_document(db, actor.user.id, document_id))


@document_router.get(
    "/{document_id}/content",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}, "image/jpeg": {}, "image/png": {}}}},
)
async def get_document_content(
    document_id: UUID,
    download: bool = False,
    actor: Actor = Depends(student),
    db: AsyncSession = Depends(get_db),
) -> Response:
    result = await document_service.read_content(db, actor.user.id, document_id, download=download)
    return Response(
        content=result.content,
        media_type=result.document.mime_type,
        headers={
            "Content-Disposition": _content_disposition(
                "attachment" if download else "inline", result.filename
            ),
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@document_router.patch("/{document_id}", response_model=ResponseBase[DocumentRead])
async def update_document(
    document_id: UUID,
    payload: DocumentUpdate,
    actor: Actor = Depends(student),
    db: AsyncSession = Depends(get_db),
) -> ResponseBase[DocumentRead]:
    document = await document_service.update_document(db, actor.user.id, document_id, payload)
    return ResponseBase(data=document, message="Document updated successfully")


@document_router.delete("/{document_id}", status_code=204)
async def delete_document(
    document_id: UUID,
    actor: Actor = Depends(student),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await document_service.delete_document(db, actor.user.id, document_id)
    return Response(status_code=204)
