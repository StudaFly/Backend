"""GDPR portability: ZIP with every personal data and the decrypted documents."""

import hashlib
import io
import json
import zipfile
from datetime import date

from sqlalchemy import select
from src.app.core.config import settings
from src.app.models.document import DocumentAccessLog
from src.app.models.enums import DocumentCategory
from src.app.services import storage_service

from tests.db.factories import (
    auth_headers,
    make_destination,
    make_document,
    make_mobility,
    make_user,
)

PASSPORT = b"%PDF-1.7 passport\n%%EOF\n"
VISA = b"%PDF-1.7 visa\n%%EOF\n"


async def _student_with_documents(db):
    user = await make_user(db, name="Lucas")
    mobility = await make_mobility(db, user, await make_destination(db, city="Montréal"))
    await make_document(db, mobility, content=PASSPORT, display_name="Passeport")
    await make_document(
        db, mobility, content=VISA, display_name="Passeport", category=DocumentCategory.IDENTITY
    )
    await make_document(
        db, mobility, content=VISA, display_name="Visa", category=DocumentCategory.VISA_ADMIN
    )
    return user, mobility


def _open(response) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(response.content))


async def test_the_archive_contains_the_data_and_the_decrypted_documents(api, db):
    user, mobility = await _student_with_documents(db)
    headers = auth_headers(user)

    response = await api.get("/users/me/export/archive", headers=headers)

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["cache-control"] == "no-store"
    assert (
        f'filename="studafly-export-{date.today().isoformat()}.zip"'
        in response.headers["content-disposition"]
    )
    archive = _open(response)
    assert archive.testzip() is None
    folder = f"documents/Montréal {mobility.departure_date.isoformat()}"
    assert sorted(archive.namelist()) == sorted(
        [
            "LISEZMOI.txt",
            "donnees.json",
            f"{folder}/Identité/Passeport.pdf",
            f"{folder}/Identité/Passeport (2).pdf",
            f"{folder}/Visa et Admin/Visa.pdf",
        ]
    )
    assert archive.read(f"{folder}/Identité/Passeport.pdf") == PASSPORT
    assert archive.read(f"{folder}/Visa et Admin/Visa.pdf") == VISA

    data = json.loads(archive.read("donnees.json"))
    assert data["profile"]["name"] == "Lucas"
    documents = data["mobilities"][0]["documents"]
    assert {d["file"] for d in documents} == {
        f"{folder}/Identité/Passeport.pdf",
        f"{folder}/Identité/Passeport (2).pdf",
        f"{folder}/Visa et Admin/Visa.pdf",
    }
    for document in documents:
        assert document["sha256"] == hashlib.sha256(archive.read(document["file"])).hexdigest()
        assert "storage_key" not in document and "nonce" not in document
    assert "donnees.json" in archive.read("LISEZMOI.txt").decode()

    actions = list(await db.scalars(select(DocumentAccessLog.action)))
    assert actions.count("export") == 3


async def test_an_account_without_documents_gets_its_data(api, db, monkeypatch):
    user = await make_user(db)
    await db.commit()
    # No document: the master key is not even needed.
    monkeypatch.setattr(settings, "DOCUMENTS_MASTER_KEY", "")

    response = await api.get("/users/me/export/archive", headers=auth_headers(user))

    assert response.status_code == 200
    assert sorted(_open(response).namelist()) == ["LISEZMOI.txt", "donnees.json"]


async def test_a_storage_failure_is_an_error_not_a_truncated_archive(api, db):
    user, _ = await _student_with_documents(db)
    headers = auth_headers(user)
    storage_service.set_storage(storage_service.InMemoryStorageBackend())  # objects lost

    response = await api.get("/users/me/export/archive", headers=headers)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "STORAGE_UNAVAILABLE"
    assert (
        list(
            await db.scalars(
                select(DocumentAccessLog.action).where(DocumentAccessLog.action == "export")
            )
        )
        == []
    )


async def test_exports_are_rate_limited(api, db, monkeypatch):
    user = await make_user(db)
    await db.commit()
    monkeypatch.setattr(settings, "DOCUMENTS_EXPORTS_PER_HOUR", 1)
    headers = auth_headers(user)

    assert (await api.get("/users/me/export/archive", headers=headers)).status_code == 200
    response = await api.get("/users/me/export/archive", headers=headers)

    assert response.status_code == 429
    assert response.json()["error"]["code"] == "TOO_MANY_EXPORTS"


async def test_the_archive_requires_authentication(api):
    assert (await api.get("/users/me/export/archive")).status_code == 401


async def test_the_json_export_lists_document_metadata_only(api, db):
    user, _ = await _student_with_documents(db)

    response = await api.get("/users/me/export", headers=auth_headers(user))

    documents = response.json()["mobilities"][0]["documents"]
    assert {d["name"] for d in documents} == {"Passeport", "Visa"}
    assert {d["category"] for d in documents} == {"identity", "visa_admin"}
    assert "%PDF" not in response.text
