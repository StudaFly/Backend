"""Document space (US-21, US-24, US-25): upload, listing, content, edit, deletion.

Documents are private to their owner: another user, whatever their role, gets a 404.
"""

import hashlib
import io
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import pytest
from PIL import Image
from sqlalchemy import func, select, update
from src.app.core.config import settings
from src.app.models.document import (
    Document,
    DocumentAccessLog,
    DocumentReminder,
    UserDocumentKey,
)
from src.app.models.mobility import Mobility
from src.app.models.task import Task
from src.app.models.user import User
from src.app.services import account_service

from tests.db.factories import (
    auth_headers,
    make_destination,
    make_document,
    make_mobility,
    make_platform_admin,
    make_user,
)

PDF = b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"


@dataclass
class Student:
    user: User
    mobility: Mobility

    @property
    def headers(self) -> dict[str, str]:
        return auth_headers(self.user)


async def _student(db, name: str) -> Student:
    user = await make_user(db, name=name)
    destination = await make_destination(db, city=f"City {uuid.uuid4().hex[:6]}")
    mobility = await make_mobility(db, user, destination)
    await db.commit()
    return Student(user, mobility)


@pytest.fixture
async def lucas(db) -> Student:
    return await _student(db, "Lucas")


@pytest.fixture
async def emma(db) -> Student:
    return await _student(db, "Emma")


async def _upload(api, student: Student, content: bytes = PDF, **form):
    data = {"category": "identity", **form}
    filename = form.pop("filename", "Passeport.pdf")
    return await api.post(
        f"/mobilities/{student.mobility.id}/documents",
        data={k: v for k, v in data.items() if k != "filename"},
        files={"file": (filename, content, "application/pdf")},
        headers=student.headers,
    )


async def _count(db, model, *where) -> int:
    return await db.scalar(select(func.count()).select_from(model).where(*where))


def _jpeg_with_gps() -> bytes:
    exif = Image.Exif()
    exif[0x8825] = {1: "N", 2: (48.0, 51.0, 24.0)}
    exif[0x010F] = "PhoneMaker"
    output = io.BytesIO()
    Image.new("RGB", (30, 30), "green").save(output, format="JPEG", exif=exif.tobytes())
    return output.getvalue()


# --- Upload ------------------------------------------------------------------------------------


async def test_upload_stores_only_ciphertext(api, db, lucas, documents_storage):
    response = await _upload(
        api, lucas, displayName="Mon passeport", expiresAt=str(date.today() + timedelta(days=400))
    )

    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert data["displayName"] == "Mon passeport"
    assert data["originalFilename"] == "Passeport.pdf"
    assert data["mimeType"] == "application/pdf"
    assert data["category"] == "identity"
    assert data["sizeBytes"] == len(PDF)
    assert data["sha256"] == hashlib.sha256(PDF).hexdigest()
    assert data["status"] == "valid"
    for secret in ("storageKey", "nonce", "ownerId"):
        assert secret not in data

    document = await db.get(Document, uuid.UUID(data["id"]))
    assert document.storage_key == f"documents/{lucas.user.id}/{document.id}"
    stored = documents_storage.objects[document.storage_key]
    assert stored != PDF and b"Catalog" not in stored
    key = await db.get(UserDocumentKey, lucas.user.id)
    assert key.key_version == 1 and len(key.wrapped_key) > 32


async def test_the_content_round_trips_with_safe_headers(api, lucas):
    document = (await _upload(api, lucas, displayName="Visa Schengen")).json()["data"]

    response = await api.get(f"/documents/{document['id']}/content", headers=lucas.headers)

    assert response.status_code == 200
    assert response.content == PDF
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"].startswith(
        'inline; filename="Visa Schengen.pdf"'
    )

    download = await api.get(
        f"/documents/{document['id']}/content?download=true", headers=lucas.headers
    )
    assert download.headers["content-disposition"].startswith("attachment;")


async def test_non_ascii_names_are_encoded_in_the_header(api, lucas):
    document = (await _upload(api, lucas, displayName="Récépissé préfecture")).json()["data"]

    response = await api.get(f"/documents/{document['id']}/content", headers=lucas.headers)

    assert (
        "filename*=UTF-8''R%C3%A9c%C3%A9piss%C3%A9%20pr%C3%A9fecture.pdf"
        in (response.headers["content-disposition"])
    )


async def test_exif_is_removed_before_encryption(api, lucas):
    response = await _upload(api, lucas, content=_jpeg_with_gps(), filename="CNI.jpg")
    document = response.json()["data"]
    assert document["mimeType"] == "image/jpeg"

    content = (await api.get(f"/documents/{document['id']}/content", headers=lucas.headers)).content

    assert b"PhoneMaker" not in content
    assert not Image.open(io.BytesIO(content)).getexif()
    assert document["sha256"] == hashlib.sha256(content).hexdigest()


async def test_a_spoofed_file_is_refused(api, db, lucas, documents_storage):
    response = await _upload(api, lucas, content=b"MZ\x90\x00 malware", filename="passport.pdf")

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "UNSUPPORTED_FILE_TYPE"
    assert documents_storage.objects == {}
    assert await _count(db, Document) == 0


async def test_the_size_limit(api, lucas, monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENTS_MAX_FILE_SIZE_MB", 1)

    response = await _upload(api, lucas, content=PDF + b"0" * (1024 * 1024))

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "FILE_TOO_LARGE"


async def test_the_quota_counts_every_mobility(api, db, lucas, monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENTS_USER_QUOTA_MB", 1)
    big = PDF + b"0" * (600 * 1024)
    assert (await _upload(api, lucas, content=big)).status_code == 201
    other = await make_mobility(db, lucas.user, await make_destination(db, city="Lisbonne"))
    await db.commit()

    response = await _upload(api, Student(lucas.user, other), content=big)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "DOCUMENTS_QUOTA_EXCEEDED"


async def test_uploads_are_rate_limited(api, lucas, monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENTS_UPLOADS_PER_HOUR", 2)
    for _ in range(2):
        assert (await _upload(api, lucas)).status_code == 201

    response = await _upload(api, lucas)

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "TOO_MANY_UPLOADS"


async def test_an_invalid_category_is_refused(api, lucas):
    response = await _upload(api, lucas, category="passport")
    assert response.status_code == 422


async def test_without_master_key_the_space_is_unavailable(api, lucas, monkeypatch):
    monkeypatch.setattr(settings, "DOCUMENTS_MASTER_KEY", "")

    response = await _upload(api, lucas)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DOCUMENTS_KEY_MISSING"


# --- Listing -----------------------------------------------------------------------------------


async def test_listing_filters_searches_and_paginates(api, db, lucas):
    await _upload(api, lucas, displayName="Passeport")
    await _upload(api, lucas, displayName="Visa Schengen", category="visa_admin")
    await _upload(api, lucas, displayName="Attestation 100%", category="insurance")
    url = f"/mobilities/{lucas.mobility.id}/documents"

    everything = (await api.get(url, headers=lucas.headers)).json()
    assert everything["total"] == 3
    assert {d["displayName"] for d in everything["data"]} == {
        "Passeport",
        "Visa Schengen",
        "Attestation 100%",
    }

    visas = (await api.get(f"{url}?category=visa_admin", headers=lucas.headers)).json()
    assert [d["displayName"] for d in visas["data"]] == ["Visa Schengen"]

    search = (await api.get(f"{url}?q=schen", headers=lucas.headers)).json()
    assert [d["displayName"] for d in search["data"]] == ["Visa Schengen"]
    # LIKE wildcards are searched literally.
    percent = (await api.get(url, params={"q": "100%"}, headers=lucas.headers)).json()
    assert [d["displayName"] for d in percent["data"]] == ["Attestation 100%"]
    assert (await api.get(url, params={"q": "%"}, headers=lucas.headers)).json()["total"] == 1

    page = (await api.get(f"{url}?perPage=2&page=2", headers=lucas.headers)).json()
    assert (page["total"], len(page["data"]), page["page"], page["perPage"]) == (3, 1, 2, 2)


async def test_each_mobility_has_its_own_documents(api, db, lucas):
    await _upload(api, lucas)
    other = await make_mobility(db, lucas.user, await make_destination(db, city="Lisbonne"))
    await db.commit()

    response = await api.get(f"/mobilities/{other.id}/documents", headers=lucas.headers)

    assert response.json()["total"] == 0


async def test_usage(api, lucas):
    await _upload(api, lucas)

    usage = (await api.get("/documents/usage", headers=lucas.headers)).json()["data"]

    assert usage == {
        "usedBytes": len(PDF),
        "quotaBytes": 250 * 1024 * 1024,
        "maxFileBytes": 15 * 1024 * 1024,
        "count": 1,
    }


@pytest.mark.parametrize(
    "days,status",
    [
        (None, "no_expiry"),
        (-1, "expired"),
        (0, "expiring_soon"),
        (30, "expiring_soon"),
        (31, "valid"),
    ],
)
async def test_the_status_is_computed_from_the_expiry_date(api, lucas, days, status):
    form = {} if days is None else {"expiresAt": str(date.today() + timedelta(days=days))}

    document = (await _upload(api, lucas, **form)).json()["data"]

    assert document["status"] == status
    assert document["daysUntilExpiry"] == days


# --- Access control (OWASP Broken Access Control) ----------------------------------------------


async def test_another_student_gets_404_everywhere(api, db, lucas, emma, documents_storage):
    document = (await _upload(api, lucas)).json()["data"]
    doc_url = f"/documents/{document['id']}"
    mobility_url = f"/mobilities/{lucas.mobility.id}/documents"

    responses = [
        await api.get(doc_url, headers=emma.headers),
        await api.get(f"{doc_url}/content", headers=emma.headers),
        await api.patch(doc_url, json={"displayName": "pwned"}, headers=emma.headers),
        await api.delete(doc_url, headers=emma.headers),
        await api.get(mobility_url, headers=emma.headers),
        await _upload(api, Student(emma.user, lucas.mobility)),
    ]

    assert [r.status_code for r in responses] == [404] * 6
    db.expire_all()
    stored = await db.get(Document, uuid.UUID(document["id"]))
    assert stored.display_name == "Passeport.pdf"
    assert stored.storage_key in documents_storage.objects


async def test_an_unknown_document_is_also_404(api, lucas):
    response = await api.get(f"/documents/{uuid.uuid4()}", headers=lucas.headers)
    assert response.status_code == 404


async def test_staff_and_admins_have_no_access(api, db, school):
    student = school.students["madrid"]
    document = await make_document(db, school.mobilities["madrid"])
    admin = await make_platform_admin(db)
    await db.commit()

    for headers in (
        school.headers("europe"),  # the student's advisor
        school.headers("manager"),
        auth_headers(admin, mfa=True),
    ):
        for url in (
            f"/documents/{document.id}",
            f"/documents/{document.id}/content",
            f"/mobilities/{school.mobilities['madrid'].id}/documents",
        ):
            response = await api.get(url, headers=headers)
            assert response.status_code in (403, 404), url
            assert "passeport" not in response.text.lower()
    assert student.id == document.owner_id


async def test_endpoints_require_authentication(api, lucas):
    assert (await api.get(f"/mobilities/{lucas.mobility.id}/documents")).status_code == 401
    assert (await api.get("/documents/usage")).status_code == 401


# --- Task link (US-25) -------------------------------------------------------------------------


async def test_a_document_can_be_linked_to_a_task_of_the_same_mobility(api, db, lucas, emma):
    task = Task(
        mobility_id=lucas.mobility.id, title="Scanner ton passeport", category="admin", priority=1
    )
    foreign = Task(mobility_id=emma.mobility.id, title="Visa", category="admin", priority=1)
    db.add_all([task, foreign])
    await db.commit()

    refused = await _upload(api, lucas, checklistTaskId=str(foreign.id))
    linked = await _upload(api, lucas, checklistTaskId=str(task.id))
    await _upload(api, lucas)

    assert refused.status_code == 404
    assert linked.json()["data"]["checklistTaskId"] == str(task.id)
    listing = await api.get(
        f"/mobilities/{lucas.mobility.id}/documents",
        params={"checklistTaskId": str(task.id)},
        headers=lucas.headers,
    )
    assert [d["id"] for d in listing.json()["data"]] == [linked.json()["data"]["id"]]

    # Deleting the task keeps the document, without the link.
    await api.delete(f"/tasks/{task.id}", headers=lucas.headers)
    document = await api.get(f"/documents/{linked.json()['data']['id']}", headers=lucas.headers)
    assert document.json()["data"]["checklistTaskId"] is None


# --- Update ------------------------------------------------------------------------------------


async def test_rename_recategorize_and_change_the_expiry(api, db, lucas):
    document = (await _upload(api, lucas, expiresAt=str(date.today() + timedelta(days=20)))).json()[
        "data"
    ]
    document_id = uuid.UUID(document["id"])
    db.add(DocumentReminder(document_id=document_id, threshold="J-30"))
    await db.commit()
    url = f"/documents/{document_id}"

    same_date = await api.patch(
        url, json={"displayName": "  Passeport 2025  "}, headers=lucas.headers
    )
    assert same_date.json()["data"]["displayName"] == "Passeport 2025"
    assert await _count(db, DocumentReminder, DocumentReminder.document_id == document_id) == 1

    new_date = str(date.today() + timedelta(days=3650))
    response = await api.patch(
        url, json={"category": "visa_admin", "expiresAt": new_date}, headers=lucas.headers
    )

    data = response.json()["data"]
    assert (data["category"], data["expiresAt"], data["status"]) == (
        "visa_admin",
        new_date,
        "valid",
    )
    # A new date resets the reminders already sent.
    assert await _count(db, DocumentReminder, DocumentReminder.document_id == document_id) == 0

    cleared = await api.patch(url, json={"expiresAt": None}, headers=lucas.headers)
    assert cleared.json()["data"]["status"] == "no_expiry"


@pytest.mark.parametrize(
    "payload", [{"displayName": "   "}, {"category": "passport"}, {"storageKey": "x"}]
)
async def test_invalid_updates_are_refused(api, lucas, payload):
    document = (await _upload(api, lucas)).json()["data"]

    response = await api.patch(f"/documents/{document['id']}", json=payload, headers=lucas.headers)

    assert response.status_code == 422


async def test_moving_a_document_to_another_mobility_unlinks_its_task(api, db, lucas, emma):
    task = Task(mobility_id=lucas.mobility.id, title="Passeport", category="admin", priority=1)
    db.add(task)
    other = await make_mobility(db, lucas.user, await make_destination(db, city="Lisbonne"))
    await db.commit()
    document = (await _upload(api, lucas, checklistTaskId=str(task.id))).json()["data"]
    url = f"/documents/{document['id']}"

    refused = await api.patch(
        url, json={"mobilityId": str(emma.mobility.id)}, headers=lucas.headers
    )
    moved = await api.patch(url, json={"mobilityId": str(other.id)}, headers=lucas.headers)

    assert refused.status_code == 404
    assert moved.json()["data"]["mobilityId"] == str(other.id)
    assert moved.json()["data"]["checklistTaskId"] is None
    # Still readable: the encryption is bound to the owner and the document, not the mobility.
    assert (await api.get(f"{url}/content", headers=lucas.headers)).content == PDF


# --- Deletion ----------------------------------------------------------------------------------


async def test_delete_removes_the_object_and_the_row(api, db, lucas, documents_storage):
    document = (await _upload(api, lucas)).json()["data"]
    stored = await db.get(Document, uuid.UUID(document["id"]))
    key, headers = stored.storage_key, lucas.headers

    response = await api.delete(f"/documents/{document['id']}", headers=headers)

    assert response.status_code == 204
    assert key not in documents_storage.objects
    assert (await api.get(f"/documents/{document['id']}", headers=headers)).status_code == 404
    db.expire_all()
    assert await db.get(Document, uuid.UUID(document["id"])) is None


async def test_deleting_a_mobility_removes_its_objects(api, db, lucas, documents_storage):
    await _upload(api, lucas)
    assert len(documents_storage.objects) == 1

    response = await api.delete(f"/mobilities/{lucas.mobility.id}", headers=lucas.headers)

    assert response.status_code == 204
    assert documents_storage.objects == {}
    assert await _count(db, Document) == 0


# --- Integrity and logs ------------------------------------------------------------------------


async def test_a_tampered_object_is_never_returned(api, db, lucas, documents_storage):
    document = (await _upload(api, lucas)).json()["data"]
    stored = await db.get(Document, uuid.UUID(document["id"]))
    cipher = documents_storage.objects[stored.storage_key]
    documents_storage.objects[stored.storage_key] = bytes([cipher[0] ^ 1]) + cipher[1:]

    response = await api.get(f"/documents/{document['id']}/content", headers=lucas.headers)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "DOCUMENT_INTEGRITY_ERROR"
    assert b"Catalog" not in response.content


async def test_every_access_is_logged_without_the_file_name(api, db, lucas):
    document = (await _upload(api, lucas, displayName="Passeport secret")).json()["data"]
    url = f"/documents/{document['id']}"
    await api.get(f"{url}/content", headers=lucas.headers)
    await api.get(f"{url}/content?download=1", headers=lucas.headers)
    await api.patch(url, json={"displayName": "Autre"}, headers=lucas.headers)
    await api.delete(url, headers=lucas.headers)

    logs = list(await db.scalars(select(DocumentAccessLog).order_by(DocumentAccessLog.created_at)))

    assert [log.action for log in logs] == ["upload", "view", "download", "update", "delete"]
    assert {log.actor_id for log in logs} == {lucas.user.id}
    assert {str(log.document_id) for log in logs} == {document["id"]}


async def test_access_logs_are_purged_after_the_retention(db, lucas):
    old = DocumentAccessLog(actor_id=lucas.user.id, document_id=uuid.uuid4(), action="view")
    recent = DocumentAccessLog(actor_id=lucas.user.id, document_id=uuid.uuid4(), action="view")
    db.add_all([old, recent])
    await db.commit()
    await db.execute(
        update(DocumentAccessLog)
        .where(DocumentAccessLog.id == old.id)
        .values(created_at=datetime.now(UTC) - timedelta(days=366))
    )
    await db.commit()

    assert await account_service.purge_document_access_logs(db) == 1
    assert await _count(db, DocumentAccessLog) == 1


async def test_tasks_tell_which_document_completes_them(api, db, lucas):
    db.add_all(
        [
            Task(
                mobility_id=lucas.mobility.id,
                title="Scanner son passeport ou sa carte d'identité",
                category="admin",
                priority=1,
                document_category="identity",
            ),
            Task(mobility_id=lucas.mobility.id, title="Budget", category="finance", priority=2),
        ]
    )
    await db.commit()

    response = await api.get(f"/mobilities/{lucas.mobility.id}/tasks", headers=lucas.headers)

    categories = {t["title"]: t["documentCategory"] for t in response.json()["data"]}
    assert categories == {
        "Scanner son passeport ou sa carte d'identité": "identity",
        "Budget": None,
    }
