"""`tasks.source`: origin of each task (template, ai, custom) and reversible migration."""

from datetime import date, timedelta

import pytest
from sqlalchemy import text
from src.app.models.task import Task
from src.app.services import ai_content_service
from src.app.services.ai.prompts.checklist import CHECKLIST_PROMPT_VERSION

from tests.db.conftest import alembic, make_engine, run, truncate_all
from tests.db.factories import (
    auth_headers,
    grant_premium,
    make_destination,
    make_mobility,
    make_user,
)
from tests.unit.ai.fakes import checklist_data

DEPARTURE = date.today() + timedelta(days=200)


@pytest.fixture(autouse=True)
def no_background_generation(monkeypatch):
    async def ignore(**_):
        return None

    monkeypatch.setattr(ai_content_service, "schedule_generation", ignore)


async def _setup(db):
    student = await make_user(db)
    await grant_premium(db, student)
    destination = await make_destination(db, city="Lisbonne", country="Portugal", country_code="PT")
    await db.commit()
    return student, destination


async def _create_mobility(api, student, destination) -> str:
    response = await api.post(
        "/mobilities",
        json={
            "destinationId": str(destination.id),
            "type": "erasmus",
            "departureDate": DEPARTURE.isoformat(),
        },
        headers=auth_headers(student),
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]["id"]


async def _tasks(api, student, mobility_id) -> list[dict]:
    response = await api.get(f"/mobilities/{mobility_id}/tasks", headers=auth_headers(student))
    assert response.status_code == 200
    return response.json()["data"]


async def test_template_tasks_are_marked_template(api, db):
    student, destination = await _setup(db)

    mobility_id = await _create_mobility(api, student, destination)

    assert {t["source"] for t in await _tasks(api, student, mobility_id)} == {"template"}


async def test_tasks_from_a_stored_ai_checklist_are_marked_ai(api, db):
    student, destination = await _setup(db)
    await ai_content_service.store_content(
        db,
        kind="checklist",
        destination_id=destination.id,
        locale="fr",
        mobility_type="erasmus",
        prompt_version=CHECKLIST_PROMPT_VERSION,
        payload=checklist_data(20),
        provider="groq",
        model="small",
    )

    mobility_id = await _create_mobility(api, student, destination)

    tasks = await _tasks(api, student, mobility_id)
    assert len(tasks) == 20
    assert {t["source"] for t in tasks} == {"ai"}


async def test_a_task_added_by_the_student_is_custom(api, db):
    student, destination = await _setup(db)
    mobility_id = await _create_mobility(api, student, destination)

    response = await api.post(
        f"/mobilities/{mobility_id}/tasks",
        json={"title": "Appeler ma banque", "category": "finance"},
        headers=auth_headers(student),
    )

    assert response.status_code == 201
    assert response.json()["data"]["source"] == "custom"


async def test_renaming_a_generated_task_makes_it_custom(api, db):
    student, destination = await _setup(db)
    mobility_id = await _create_mobility(api, student, destination)
    renamed, kept = (await _tasks(api, student, mobility_id))[:2]

    rename = await api.patch(
        f"/tasks/{renamed['id']}",
        json={"title": "Mon intitulé à moi"},
        headers=auth_headers(student),
    )
    same_title = await api.patch(
        f"/tasks/{kept['id']}",
        json={"title": kept["title"], "priority": 3},
        headers=auth_headers(student),
    )
    completed = await api.patch(f"/tasks/{kept['id']}/complete", headers=auth_headers(student))

    assert rename.json()["data"]["source"] == "custom"
    assert same_title.json()["data"]["source"] == "template"
    assert completed.json()["data"]["source"] == "template"


async def test_tasks_created_before_the_migration_have_no_source(api, db):
    student, destination = await _setup(db)
    mobility = await make_mobility(db, student, destination)
    db.add(
        Task(
            mobility_id=mobility.id,
            title="Ancienne tâche",
            category="admin",
            is_completed=False,
            priority=2,
        )
    )
    await db.commit()

    tasks = await _tasks(api, student, str(mobility.id))

    assert [(t["title"], t["source"]) for t in tasks] == [("Ancienne tâche", None)]


async def _source_column_exists() -> bool:
    engine = make_engine()
    try:
        async with engine.connect() as conn:
            found = await conn.scalar(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'tasks' AND column_name = 'source'"
                )
            )
            return found is not None
    finally:
        await engine.dispose()


def test_migration_round_trip():
    run(truncate_all())
    try:
        assert run(_source_column_exists())
        alembic("downgrade", "d6e7f8a9b0c1")
        assert not run(_source_column_exists())
    finally:
        alembic("upgrade", "head")
    assert run(_source_column_exists())
