import json
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import IO

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.core.config import settings
from src.app.core.exceptions import StudaFlyException
from src.app.models.departure_step_check import DepartureStepCheck
from src.app.models.destination import Destination
from src.app.models.document import Document
from src.app.models.invitation import Invitation
from src.app.models.mobility import Mobility
from src.app.models.organization import Organization
from src.app.models.organization_member import OrganizationMember
from src.app.models.premium_grant import PremiumGrant
from src.app.models.student_enrollment import StudentEnrollment
from src.app.models.student_note import StudentNote
from src.app.models.task import Task
from src.app.models.user import User
from src.app.services import cache_service, document_files, document_service, entitlements
from src.app.services.document_reminder_service import CATEGORY_LABELS


def _iso(value) -> str | None:
    return value.isoformat() if value else None


async def export_user(db: AsyncSession, user: User) -> dict:
    mobilities = []
    rows = await db.execute(
        select(Mobility, Destination)
        .join(Destination, Destination.id == Mobility.destination_id)
        .where(Mobility.user_id == user.id)
        .order_by(Mobility.created_at)
    )
    for mobility, destination in rows.all():
        tasks = await db.scalars(
            select(Task).where(Task.mobility_id == mobility.id).order_by(Task.deadline, Task.title)
        )
        documents = await db.scalars(
            select(Document)
            .where(Document.mobility_id == mobility.id)
            .order_by(Document.created_at)
        )
        checks = await db.scalars(
            select(DepartureStepCheck)
            .where(DepartureStepCheck.mobility_id == mobility.id)
            .order_by(DepartureStepCheck.checked_at)
        )
        mobilities.append(
            {
                "id": str(mobility.id),
                "type": mobility.type,
                "status": mobility.status,
                "destination": {"city": destination.city, "country": destination.country},
                "departure_date": _iso(mobility.departure_date),
                "return_date": _iso(mobility.return_date),
                "school": mobility.school,
                "created_at": _iso(mobility.created_at),
                "tasks": [
                    {
                        "title": t.title,
                        "description": t.description,
                        "category": t.category,
                        "deadline": _iso(t.deadline),
                        "is_completed": t.is_completed,
                        "priority": t.priority,
                    }
                    for t in tasks
                ],
                "documents": [
                    {
                        "id": str(d.id),
                        "name": d.display_name,
                        "original_filename": d.original_filename,
                        "category": d.category.value,
                        "mime_type": d.mime_type,
                        "size_bytes": d.size_bytes,
                        "sha256": d.sha256,
                        "expires_at": _iso(d.expires_at),
                        "created_at": _iso(d.created_at),
                    }
                    for d in documents
                ],
                "departure_checked_steps": [
                    {"step_id": c.step_id, "checked_at": _iso(c.checked_at)} for c in checks
                ],
            }
        )

    organizations = dict((await db.execute(select(Organization.id, Organization.name))).all())
    enrollments = await db.scalars(
        select(StudentEnrollment)
        .where(StudentEnrollment.student_id == user.id)
        .order_by(StudentEnrollment.joined_at)
    )
    memberships = await db.scalars(
        select(OrganizationMember).where(OrganizationMember.user_id == user.id)
    )
    notes = await db.scalars(
        select(StudentNote)
        .where(StudentNote.student_id == user.id)
        .order_by(StudentNote.created_at)
    )
    grants = await db.scalars(
        select(PremiumGrant)
        .where(PremiumGrant.user_id == user.id)
        .order_by(PremiumGrant.created_at)
    )
    invitations = await db.scalars(
        select(Invitation)
        .where(func.lower(Invitation.email) == user.email.lower())
        .order_by(Invitation.created_at)
    )
    premium = await entitlements.premium_for(db, user.id)

    return {
        "exported_at": datetime.now(UTC).isoformat(),
        "profile": {
            "id": str(user.id),
            "email": user.email,
            "name": user.name,
            "phone": user.phone,
            "avatar_emoji": user.avatar_emoji,
            "account_type": user.account_type.value,
            "email_verified": user.email_verified,
            "enable_notifications": user.enable_notifications,
            "locale": user.locale,
            "created_at": _iso(user.created_at),
            "last_login_at": _iso(user.last_login_at),
        },
        "premium": {
            "active": premium.active,
            "source": premium.source,
            "until": _iso(premium.until),
        },
        "premium_grants": [
            {
                "source": g.source.value,
                "amount_cents": g.amount_cents,
                "currency": g.currency,
                "starts_at": _iso(g.starts_at),
                "ends_at": _iso(g.ends_at),
                "revoked_at": _iso(g.revoked_at),
            }
            for g in grants
        ],
        "mobilities": mobilities,
        "organizations": [
            {
                "organization": organizations.get(e.organization_id),
                "status": e.status.value,
                "source": e.source.value,
                "joined_at": _iso(e.joined_at),
                "ended_at": _iso(e.ended_at),
            }
            for e in enrollments
        ],
        "staff_memberships": [
            {
                "organization": organizations.get(m.organization_id),
                "org_role": m.org_role.value,
                "is_active": m.is_active,
            }
            for m in memberships
        ],
        "notes_written_about_you": [
            {
                "organization": organizations.get(n.organization_id),
                "body": n.body,
                "created_at": _iso(n.created_at),
            }
            for n in notes
        ],
        "invitations": [
            {
                "organization": organizations.get(i.organization_id),
                "kind": i.kind.value,
                "status": i.status.value,
                "created_at": _iso(i.created_at),
            }
            for i in invitations
        ],
    }


# --- Archive (data + documents) ----------------------------------------------------------------

README = """Export de tes données StudaFly
==============================

Exporté le {date}.

Contenu de l'archive :

- donnees.json : toutes tes données (profil, mobilités, tâches, établissement, notes de ton
  équipe RI, informations sur tes documents). Format JSON, lisible par n'importe quel outil.
- documents/ : tes documents, déchiffrés, rangés par mobilité puis par catégorie. Pour chaque
  document, donnees.json indique son chemin dans l'archive (champ « file ») et son empreinte
  SHA-256 (champ « sha256 ») pour vérifier qu'il est intact.

Conserve cette archive en lieu sûr : elle contient tes documents d'identité en clair.

Tu peux modifier tes informations ou supprimer ton compte à tout moment depuis ton profil.
"""

_SPOOL_IN_MEMORY = 20 * 1024 * 1024
CHUNK_SIZE = 1024 * 1024


class TooManyExportsError(StudaFlyException):
    def __init__(self) -> None:
        super().__init__(
            "Too many exports, try again later", code="TOO_MANY_EXPORTS", status_code=429
        )


@dataclass
class Archive:
    file: IO[bytes]
    filename: str
    size: int

    def chunks(self):
        self.file.seek(0)
        try:
            while chunk := self.file.read(CHUNK_SIZE):
                yield chunk
        finally:
            self.file.close()


def _folder(name: str) -> str:
    return document_files.clean_filename(name, "sans-nom")


def _unique(path: str, used: set[str]) -> str:
    stem, dot, extension = path.rpartition(".")
    if not dot or "/" in extension:
        stem, extension = path, ""
    candidate, index = path, 2
    while candidate in used:
        candidate = f"{stem} ({index}).{extension}" if extension else f"{path} ({index})"
        index += 1
    used.add(candidate)
    return candidate


async def export_archive(db: AsyncSession, user: User) -> Archive:
    """A ZIP with donnees.json, LISEZMOI.txt and the decrypted documents.

    Built fully before it is sent (in memory up to 20 MB, then in a temporary file deleted on
    close): a storage or decryption failure is a clean error, never a truncated archive.
    """
    count = await cache_service.incr(f"exports:archive:{user.id}", 3600)
    if count > settings.DOCUMENTS_EXPORTS_PER_HOUR:
        raise TooManyExportsError()

    data = await export_user(db, user)
    folders = {}
    rows = await db.execute(
        select(Mobility.id, Destination.city, Mobility.departure_date)
        .join(Destination, Destination.id == Mobility.destination_id)
        .where(Mobility.user_id == user.id)
    )
    for mobility_id, city, departure in rows.all():
        folders[mobility_id] = _folder(f"{city} {departure.isoformat()}")

    spool = tempfile.SpooledTemporaryFile(max_size=_SPOOL_IN_MEMORY)
    try:
        paths: dict[str, str] = {}
        used: set[str] = set()
        with zipfile.ZipFile(spool, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("LISEZMOI.txt", README.format(date=date.today().strftime("%d/%m/%Y")))
            async for document, content in document_service.export_contents(db, user.id):
                name = document_files.download_name(document.display_name, document.mime_type)
                path = _unique(
                    "/".join(
                        (
                            "documents",
                            folders.get(document.mobility_id, "sans-mobilite"),
                            CATEGORY_LABELS[document.category].replace("&", "et"),
                            document_files.clean_filename(name),
                        )
                    ),
                    used,
                )
                paths[str(document.id)] = path
                # PDF and images are already compressed.
                archive.writestr(path, content, compress_type=zipfile.ZIP_STORED)
            for mobility in data["mobilities"]:
                for document in mobility["documents"]:
                    document["file"] = paths.get(document["id"])
            archive.writestr(
                "donnees.json", json.dumps(data, ensure_ascii=False, indent=2, default=str)
            )
        await db.commit()
        size = spool.tell()
    except BaseException:
        spool.close()
        await db.rollback()
        raise
    return Archive(
        file=spool, filename=f"studafly-export-{date.today().isoformat()}.zip", size=size
    )
