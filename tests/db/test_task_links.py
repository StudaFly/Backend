"""`tasks.links`: official sources of the AI tasks in the API, and reversible migration."""

from datetime import date, timedelta

import pytest
from sqlalchemy import text
from src.app.services import ai_content_service

from tests.db.ai_fakes import store_ai_content
from tests.db.conftest import alembic, make_engine, run, truncate_all
from tests.db.factories import auth_headers, grant_premium, make_destination, make_user
from tests.unit.ai.fakes import checklist_data

DEPARTURE = date.today() + timedelta(days=200)


@pytest.fixture(autouse=True)
def no_background_generation(monkeypatch):
    async def ignore(**_):
        return None

    monkeypatch.setattr(ai_content_service, "schedule_generation", ignore)


async def _setup(db, *, premium=True):
    student = await make_user(db)
    if premium:
        await grant_premium(db, student)
    destination = await make_destination(db, city="Lisbonne", country="Portugal", country_code="PT")
    await db.commit()
    return student, destination


async def _store_checklist(db, destination, locale="fr"):
    data = checklist_data(20)
    data["tasks"][0]["source_ids"] = ["pt-travel-advice", "invented-id", "us-esta"]
    data["tasks"][1]["source_ids"] = ["pt-travel-advice", "fr-ameli-study-abroad"]
    await store_ai_content(
        db,
        kind="checklist",
        destination_id=destination.id,
        locale=locale,
        mobility_type="erasmus",
        payload=data,
        provider="groq",
    )


async def _tasks(api, student, destination, locale="fr") -> list[dict]:
    created = await api.post(
        "/mobilities",
        params={"locale": locale},
        json={
            "destinationId": str(destination.id),
            "type": "erasmus",
            "departureDate": DEPARTURE.isoformat(),
        },
        headers=auth_headers(student),
    )
    assert created.status_code == 201, created.text
    response = await api.get(
        f"/mobilities/{created.json()['data']['id']}/tasks",
        params={"locale": locale},
        headers=auth_headers(student),
    )
    assert response.status_code == 200
    return response.json()["data"]


async def test_ai_tasks_carry_their_official_sources(api, db):
    student, destination = await _setup(db)
    await _store_checklist(db, destination, locale="en-GB")

    tasks = await _tasks(api, student, destination, locale="en-GB")

    first = next(t for t in tasks if t["title"] == "Prepare step 0")
    assert first["links"] == [
        {
            "label": "French travel advice for Portugal (France Diplomatie)",
            "url": "https://www.diplomatie.gouv.fr/fr/conseils-aux-voyageurs/"
            "conseils-par-pays-destination/portugal/",
        }
    ]
    assert all(
        t["links"] == [] for t in tasks if t["title"] not in ("Prepare step 0", "Prepare step 1")
    )


async def test_ai_tasks_offer_the_document_of_their_sources(api, db):
    student, destination = await _setup(db)
    await _store_checklist(db, destination)

    tasks = {t["title"]: t for t in await _tasks(api, student, destination)}

    assert tasks["Prepare step 1"]["documentCategory"] == "insurance"
    assert tasks["Prepare step 0"]["documentCategory"] is None
    assert tasks["Prepare step 2"]["documentCategory"] is None


async def test_template_tasks_have_no_links(api, db):
    student, destination = await _setup(db, premium=False)
    await _store_checklist(db, destination)

    tasks = await _tasks(api, student, destination)

    assert {t["source"] for t in tasks} == {"template"}
    assert all(t["links"] == [] for t in tasks)


async def _links_column_exists() -> bool:
    engine = make_engine()
    try:
        async with engine.connect() as conn:
            found = await conn.scalar(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'tasks' AND column_name = 'links'"
                )
            )
            return found is not None
    finally:
        await engine.dispose()


def test_migration_round_trip():
    run(truncate_all())
    try:
        assert run(_links_column_exists())
        alembic("downgrade", "e7f8a9b0c1d2")
        assert not run(_links_column_exists())
    finally:
        alembic("upgrade", "head")
    assert run(_links_column_exists())
