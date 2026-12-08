"""`users.locale`: profile field (read, update, validation, export) and reversible migration."""

import pytest
from sqlalchemy import text

from tests.db.conftest import alembic, make_engine, run, truncate_all
from tests.db.factories import auth_headers, make_user


async def test_locale_is_empty_by_default(api, db):
    student = await make_user(db)
    await db.commit()

    response = await api.get("/users/me", headers=auth_headers(student))

    assert response.status_code == 200
    assert response.json()["data"]["locale"] is None


@pytest.mark.parametrize("locale", ["en-GB", "fr", "es"])
async def test_locale_can_be_updated(api, db, locale):
    student = await make_user(db)
    await db.commit()

    response = await api.patch("/users/me", json={"locale": locale}, headers=auth_headers(student))

    assert response.status_code == 200, response.text
    assert response.json()["data"]["locale"] == locale
    me = await api.get("/users/me", headers=auth_headers(student))
    assert me.json()["data"]["locale"] == locale


async def test_locale_can_be_cleared(api, db):
    student = await make_user(db, locale="es")
    await db.commit()

    response = await api.patch("/users/me", json={"locale": None}, headers=auth_headers(student))

    assert response.status_code == 200
    assert response.json()["data"]["locale"] is None


@pytest.mark.parametrize("locale", ["de", "en", "en-US", "FR", ""])
async def test_unsupported_locale_is_rejected(api, db, locale):
    student = await make_user(db, locale="fr")
    await db.commit()

    response = await api.patch("/users/me", json={"locale": locale}, headers=auth_headers(student))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    me = await api.get("/users/me", headers=auth_headers(student))
    assert me.json()["data"]["locale"] == "fr"


async def test_other_fields_keep_the_locale(api, db):
    student = await make_user(db, locale="en-GB")
    await db.commit()

    response = await api.patch(
        "/users/me", json={"phone": "0600000000"}, headers=auth_headers(student)
    )

    assert response.json()["data"]["locale"] == "en-GB"


async def test_export_contains_the_locale(api, db):
    student = await make_user(db, locale="es")
    await db.commit()

    response = await api.get("/users/me/export", headers=auth_headers(student))

    assert response.status_code == 200
    assert response.json()["profile"]["locale"] == "es"


async def _locale_column_exists() -> bool:
    engine = make_engine()
    try:
        async with engine.connect() as conn:
            found = await conn.scalar(
                text(
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'users' AND column_name = 'locale'"
                )
            )
            return found is not None
    finally:
        await engine.dispose()


def test_migration_round_trip():
    run(truncate_all())
    try:
        assert run(_locale_column_exists())
        alembic("downgrade", "b4c5d6e7f8a9")
        assert not run(_locale_column_exists())
    finally:
        alembic("upgrade", "head")
    assert run(_locale_column_exists())
