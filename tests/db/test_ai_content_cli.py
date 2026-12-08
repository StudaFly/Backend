"""Pre-generation, export and import of the stored AI content, through the tools and the CLI."""

import asyncio
import json

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker
from src.app import cli
from src.app.models.ai_content import AIContent
from src.app.services.ai.prompts.checklist import CHECKLIST_PROMPT_VERSION
from src.app.services.ai.prompts.guide import GUIDE_PROMPT_VERSION
from src.app.services.ai_content_service import get_content, store_content
from src.app.services.ai_content_tools import export_content, import_content, pregenerate

from tests.db.ai_fakes import FakeRouter, checklist_result
from tests.db.conftest import TEST_DATABASE_URL, _database_url, make_engine, run, truncate_all
from tests.db.factories import make_destination, make_mobility, make_user
from tests.unit.ai.fakes import checklist_data, guide_data


@pytest.fixture
async def sessions(db):
    engine = make_engine()
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def _destinations(db):
    lisbon = await make_destination(db, city="Lisbonne", country="Portugal", country_code="PT")
    madrid = await make_destination(db, city="Madrid", country="Espagne", country_code="ES")
    await db.commit()
    return lisbon, madrid


async def _store(
    db, destination, *, locale="fr", mobility_type="erasmus", count=20, source=None, **fields
):
    return await store_content(
        db,
        kind="checklist",
        destination_id=destination.id,
        locale=locale,
        mobility_type=mobility_type,
        prompt_version=fields.pop("prompt_version", CHECKLIST_PROMPT_VERSION),
        payload=checklist_data(count),
        provider=fields.pop("provider", "ollama"),
        model="small",
        source_id=None if source is None else source.id,
    )


async def _count(db) -> int:
    return await db.scalar(select(func.count()).select_from(AIContent))


def _pregenerate(sessions, router, **options):
    lines = []
    options = {"kinds": ["checklist"], "locales": ["fr"], "types": ["erasmus"], **options}
    return lines, pregenerate(sessions, router, echo=lines.append, **options)


async def test_pregenerate_stores_every_missing_couple(db, sessions):
    lisbon, madrid = await _destinations(db)
    router = FakeRouter()

    lines, job = _pregenerate(sessions, router, locales=["fr", "en-GB"], types=["erasmus", "stage"])
    report = await job

    assert (report.planned, report.generated, report.translated, report.failed) == (8, 4, 4, 0)
    assert await _count(db) == 8
    stored = await get_content(
        db, kind="checklist", destination_id=madrid.id, locale="en-GB", mobility_type="stage"
    )
    reference = await get_content(
        db, kind="checklist", destination_id=madrid.id, locale="fr", mobility_type="stage"
    )
    assert stored.provider == "fake" and len(stored.payload["tasks"]) == 20
    assert stored.source_id == reference.id
    assert all(budget is None for _, budget in router.calls)
    assert sum(line.startswith("ok generate checklist fr") for line in lines) == 4
    assert sum(line.startswith("ok translate checklist en-GB") for line in lines) == 4


async def test_pregenerate_translates_content_not_linked_to_the_reference(db, sessions):
    lisbon, _ = await _destinations(db)
    reference = await _store(db, lisbon)
    await _store(db, lisbon, locale="es")
    await _store(db, lisbon, locale="en-GB", source=reference)
    router = FakeRouter()

    lines, job = _pregenerate(
        sessions, router, locales=["fr", "en-GB", "es"], destinations=[("Lisbonne", "Portugal")]
    )
    report = await job

    assert (report.planned, report.translated, report.skipped) == (1, 1, 2)
    assert lines[0].startswith("ok translate checklist es Lisbonne erasmus")
    spanish = await get_content(
        db, kind="checklist", destination_id=lisbon.id, locale="es", mobility_type="erasmus"
    )
    assert spanish.source_id == reference.id


async def test_pregenerate_translates_from_a_reference_it_did_not_list(db, sessions):
    lisbon, _ = await _destinations(db)
    router = FakeRouter()

    lines, job = _pregenerate(
        sessions, router, locales=["es"], destinations=[("Lisbonne", "Portugal")]
    )
    report = await job

    assert (report.generated, report.translated) == (1, 1)
    assert [request.kind for request, _ in router.calls] == ["checklist", "checklist_translation"]
    assert lines[0].startswith("ok generate checklist fr Lisbonne erasmus")


async def test_a_forced_reference_is_translated_again(db, sessions):
    lisbon, _ = await _destinations(db)
    _, job = _pregenerate(
        sessions, FakeRouter(), locales=["fr", "es"], destinations=[("Lisbonne", "Portugal")]
    )
    await job

    _, job = _pregenerate(
        sessions,
        FakeRouter(),
        locales=["fr", "es"],
        destinations=[("Lisbonne", "Portugal")],
        force=True,
    )
    forced = await job

    assert (forced.generated, forced.translated, forced.skipped) == (1, 1, 0)
    assert await _count(db) == 2


async def test_pregenerate_skips_what_is_stored_unless_forced(db, sessions):
    lisbon, madrid = await _destinations(db)
    await _store(db, lisbon, provider="groq")
    await _store(db, madrid, prompt_version=CHECKLIST_PROMPT_VERSION - 1)

    _, job = _pregenerate(sessions, FakeRouter())
    report = await job
    assert (report.skipped, report.generated) == (1, 1)
    lisbon_content = await get_content(
        db, kind="checklist", destination_id=lisbon.id, locale="fr", mobility_type="erasmus"
    )
    assert lisbon_content.provider == "groq"

    _, job = _pregenerate(sessions, FakeRouter(), force=True)
    forced = await job
    assert (forced.skipped, forced.generated) == (0, 2)
    lisbon_id = lisbon.id
    db.expire_all()
    lisbon_content = await get_content(
        db, kind="checklist", destination_id=lisbon_id, locale="fr", mobility_type="erasmus"
    )
    assert lisbon_content.provider == "fake"


async def test_pregenerate_dry_run_calls_nothing(db, sessions):
    await _destinations(db)

    lines, job = _pregenerate(sessions, None, dry_run=True, max_items=1)
    report = await job

    assert (report.planned, report.generated) == (1, 0)
    assert lines == ["planned generate checklist fr Madrid erasmus"]
    assert await _count(db) == 0


async def test_pregenerate_max_limits_the_calls(db, sessions):
    await _destinations(db)
    router = FakeRouter()

    _, job = _pregenerate(sessions, router, types=["erasmus", "stage"], max_items=3)
    report = await job

    assert (report.planned, report.generated, len(router.calls)) == (3, 3, 3)


async def test_pregenerate_failure_does_not_stop_the_run(db, sessions):
    await _destinations(db)

    lines, job = _pregenerate(sessions, FakeRouter(fail_when="Madrid"))
    report = await job

    assert (report.generated, report.failed) == (1, 1)
    assert any(line.startswith("failed generate checklist fr Madrid erasmus") for line in lines)
    assert await _count(db) == 1


async def test_pregenerate_unexpected_error_is_counted(db, sessions):
    await _destinations(db)

    class BrokenRouter(FakeRouter):
        async def generate(self, request, *, budget_s=None):
            raise RuntimeError("boom")

    lines, job = _pregenerate(sessions, BrokenRouter())
    report = await job

    assert report.failed == 2
    assert "failed generate checklist fr Lisbonne erasmus: RuntimeError" in lines


async def test_pregenerate_selected_and_unknown_destinations(db, sessions):
    await _destinations(db)
    router = FakeRouter()

    _, job = _pregenerate(
        sessions, router, destinations=[("Lisbonne", "Portugal"), ("Atlantis", "Nowhere")]
    )
    report = await job

    assert report.generated == 1
    assert report.unknown_destinations == ["Atlantis, Nowhere"]
    assert "Lisbonne" in router.calls[0][0].user


async def test_pregenerate_guide_and_tips_ignore_the_mobility_type(db, sessions):
    lisbon, madrid = await _destinations(db)
    router = FakeRouter()

    lines, job = _pregenerate(
        sessions,
        router,
        kinds=["guide", "tips"],
        locales=["en-GB", "fr", "es"],
        types=["erasmus", "stage"],
    )
    report = await job

    assert (report.planned, report.generated, report.translated) == (12, 4, 8)
    assert sorted({request.kind for request, _ in router.calls}) == [
        "guide",
        "guide_translation",
        "tips",
        "tips_translation",
    ]
    assert all("Mobility" not in request.user for request, _ in router.calls)
    assert any(line.startswith("ok translate guide es Madrid (fake, ") for line in lines)
    rows = (await db.execute(select(AIContent.kind, AIContent.mobility_type))).all()
    assert {mobility_type for _, mobility_type in rows} == {""}
    tips = await get_content(db, kind="tips", destination_id=lisbon.id, locale="es")
    assert len(tips.payload["daily"]) == 20
    assert tips.payload["daily"][0] == "[Spanish (Spain)] AI daily tip 0."

    _, again = _pregenerate(sessions, router, kinds=["guide", "tips"], locales=["fr"])
    assert (await again).skipped == 4


async def test_export_then_import_guide_and_tips(db, sessions, tmp_path):
    await _destinations(db)
    _, job = _pregenerate(sessions, FakeRouter(), kinds=["guide", "tips"], locales=["fr", "es"])
    await job
    before = {
        (c.kind, c.destination_id, c.locale): c.payload for c in await db.scalars(select(AIContent))
    }

    paths = await export_content(db, tmp_path, kinds=["guide", "tips"], locales=["fr", "es"])
    await db.execute(delete(AIContent))
    await db.commit()
    report = await import_content(db, tmp_path, keep_existing=False)

    assert sorted(p.name for p in paths) == [
        "guide.es.json",
        "guide.fr.json",
        "tips.es.json",
        "tips.fr.json",
    ]
    item = json.loads((tmp_path / "guide.fr.json").read_text())["items"][0]
    assert item["mobilityType"] == ""
    assert "translatedFrom" not in json.loads((tmp_path / "guide.fr.json").read_text())
    assert json.loads((tmp_path / "tips.es.json").read_text())["translatedFrom"] == "fr"
    assert (report.imported, report.invalid, report.untranslated) == (8, 0, 0)
    linked = await db.scalars(select(AIContent).where(AIContent.locale == "es"))
    assert all(content.source_id is not None for content in linked)
    after = {
        (c.kind, c.destination_id, c.locale): c.payload for c in await db.scalars(select(AIContent))
    }
    assert after == before


async def test_pregenerate_departure_plans_per_mobility_type(db, sessions):
    lisbon, madrid = await _destinations(db)
    student = await make_user(db, name="Lucas Martin", email="lucas.martin@example.com")
    mobility = await make_mobility(db, student, lisbon)
    await db.commit()
    router = FakeRouter()

    lines, job = _pregenerate(
        sessions,
        router,
        kinds=["departure_plan"],
        locales=["fr", "es"],
        types=["erasmus", "stage"],
    )
    report = await job

    assert (report.planned, report.generated, report.translated, report.failed) == (8, 4, 4, 0)
    assert any(line.startswith("ok translate departure_plan es Madrid stage") for line in lines)
    stored = await get_content(
        db, kind="departure_plan", destination_id=madrid.id, locale="es", mobility_type="stage"
    )
    assert len(stored.payload["steps"]) == 10
    sent = "".join(request.system + request.user for request, _ in router.calls)
    for private in (
        mobility.departure_date.isoformat(),
        str(mobility.departure_date.year),
        str(mobility.id),
        str(student.id),
        str(lisbon.id),
        "Lucas",
        "lucas.martin",
    ):
        assert private not in sent


async def test_export_then_import_departure_plans(db, sessions, tmp_path):
    await _destinations(db)
    _, job = _pregenerate(sessions, FakeRouter(), kinds=["departure_plan"], locales=["en-GB"])
    await job
    before = {
        (c.destination_id, c.mobility_type, c.locale): c.payload
        for c in await db.scalars(select(AIContent))
    }

    paths = await export_content(db, tmp_path, kinds=["departure_plan"], locales=["en-GB", "fr"])
    await db.execute(delete(AIContent))
    await db.commit()
    report = await import_content(db, tmp_path, keep_existing=False)

    assert [p.name for p in paths] == ["departure_plan.en-GB.json", "departure_plan.fr.json"]
    item = json.loads(paths[0].read_text())["items"][0]
    assert item["mobilityType"] == "erasmus"
    assert (report.imported, report.invalid) == (4, 0)
    after = {
        (c.destination_id, c.mobility_type, c.locale): c.payload
        for c in await db.scalars(select(AIContent))
    }
    assert after == before


async def test_pregenerate_respects_concurrency(db, sessions):
    for index in range(4):
        await make_destination(db, city=f"Ville {index}")
    await db.commit()
    running = 0
    peak = 0

    class SlowRouter(FakeRouter):
        async def generate(self, request, *, budget_s=None):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.05)
            running -= 1
            return checklist_result()

    _, job = _pregenerate(sessions, SlowRouter(), concurrency=2)
    report = await job

    assert report.generated == 4
    assert peak == 2


async def test_export_then_import_into_an_empty_table_is_lossless(db, tmp_path):
    lisbon, madrid = await _destinations(db)
    await _store(db, madrid, mobility_type="stage", count=18)
    reference = await _store(db, lisbon)
    await _store(db, lisbon, locale="es", source=reference)
    await _store(db, lisbon, prompt_version=CHECKLIST_PROMPT_VERSION - 1, mobility_type="semestre")
    before = {
        (c.destination_id, c.mobility_type, c.locale): (c.payload, c.provider, c.model)
        for c in await db.scalars(
            select(AIContent).where(AIContent.prompt_version == CHECKLIST_PROMPT_VERSION)
        )
    }

    first = tmp_path / "first"
    paths = await export_content(db, first, kinds=["checklist"], locales=["fr", "es", "en-GB"])
    assert sorted(p.name for p in paths) == [
        "checklist.en-GB.json",
        "checklist.es.json",
        "checklist.fr.json",
    ]
    document = json.loads((first / "checklist.fr.json").read_text(encoding="utf-8"))
    assert document["promptVersion"] == CHECKLIST_PROMPT_VERSION
    assert [i["destination"]["city"] for i in document["items"]] == ["Madrid", "Lisbonne"]
    assert json.loads((first / "checklist.en-GB.json").read_text())["items"] == []
    assert json.loads((first / "checklist.es.json").read_text())["translatedFrom"] == "fr"

    await db.execute(delete(AIContent))
    await db.commit()
    report = await import_content(db, first, keep_existing=False)

    assert (report.imported, report.skipped, report.invalid, report.untranslated) == (3, 0, 0, 0)
    after = {
        (c.destination_id, c.mobility_type, c.locale): (c.payload, c.provider, c.model)
        for c in await db.scalars(select(AIContent))
    }
    assert after == before
    second = tmp_path / "second"
    await export_content(db, second, kinds=["checklist"], locales=["fr", "es", "en-GB"])
    for path in paths:
        assert (second / path.name).read_bytes() == path.read_bytes()


async def test_import_reports_unknown_destinations_and_invalid_data(db, tmp_path):
    lisbon, _ = await _destinations(db)
    valid = {
        "destination": {"city": "Lisbonne", "country": "Portugal"},
        "mobilityType": "erasmus",
        "provider": "ollama",
        "model": "small",
        "payload": checklist_data(20),
    }
    document = {
        "promptVersion": CHECKLIST_PROMPT_VERSION,
        "kind": "checklist",
        "locale": "fr",
        "items": [
            valid,
            {**valid, "destination": {"city": "Atlantis", "country": "Nowhere"}},
            {**valid, "payload": checklist_data(3)},
            {**valid, "provider": None, "payload": "not a payload"},
            {"destination": "Lisbonne"},
        ],
    }
    (tmp_path / "checklist.fr.json").write_text(json.dumps(document), encoding="utf-8")
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "departure.fr.json").write_text(
        json.dumps({**document, "kind": "departure"}), encoding="utf-8"
    )

    report = await import_content(db, tmp_path, keep_existing=False)

    assert report.imported == 1
    assert report.unknown_destinations == ["Atlantis, Nowhere"]
    assert report.invalid == 3 + 2
    assert await _count(db) == 1


def _document(locale, items, **fields):
    return {
        "promptVersion": CHECKLIST_PROMPT_VERSION,
        "kind": "checklist",
        "locale": locale,
        **fields,
        "items": items,
    }


def _item(count=20, title="Prepare"):
    payload = checklist_data(count)
    for task in payload["tasks"]:
        task["title"] = task["title"].replace("Prepare", title)
    return {
        "destination": {"city": "Lisbonne", "country": "Portugal"},
        "mobilityType": "erasmus",
        "provider": "groq",
        "model": "small",
        "payload": payload,
    }


def _write(path, document):
    path.write_text(json.dumps(document), encoding="utf-8")


async def test_import_links_translations_and_skips_the_others(db, tmp_path):
    lisbon, _ = await _destinations(db)
    english = _item(title="Get ready for")
    english["payload"]["tasks"][0]["category"] = "health"
    _write(tmp_path / "checklist.es.json", _document("es", [_item(title="Prepara")]))
    _write(tmp_path / "checklist.en-GB.json", _document("en-GB", [english], translatedFrom="fr"))
    _write(tmp_path / "checklist.fr.json", _document("fr", [_item()]))

    report = await import_content(db, tmp_path, keep_existing=False)

    assert (report.imported, report.untranslated) == (2, 1)
    reference = await get_content(
        db, kind="checklist", destination_id=lisbon.id, locale="fr", mobility_type="erasmus"
    )
    translation = await get_content(
        db, kind="checklist", destination_id=lisbon.id, locale="en-GB", mobility_type="erasmus"
    )
    assert translation.source_id == reference.id
    first = translation.payload["tasks"][0]
    assert first["title"] == "Get ready for step 0"
    assert first["category"] == reference.payload["tasks"][0]["category"]
    assert await _count(db) == 2


async def test_import_skips_translations_that_do_not_match_the_reference(db, tmp_path):
    await _destinations(db)
    _write(tmp_path / "checklist.fr.json", _document("fr", [_item()]))
    _write(tmp_path / "checklist.es.json", _document("es", [_item(18)], translatedFrom="fr"))
    _write(
        tmp_path / "guide.es.json",
        {
            **_document("es", [{**_item(), "payload": guide_data()}], translatedFrom="fr"),
            "kind": "guide",
            "promptVersion": GUIDE_PROMPT_VERSION,
        },
    )

    report = await import_content(db, tmp_path, keep_existing=False)

    assert (report.imported, report.untranslated, report.invalid) == (1, 2, 0)
    assert await _count(db) == 1


async def test_import_keep_existing_leaves_stored_content(db, tmp_path):
    lisbon, madrid = await _destinations(db)
    lisbon_id, madrid_id = lisbon.id, madrid.id
    await _store(db, lisbon, provider="groq")
    await _store(db, madrid, provider="groq")
    await export_content(db, tmp_path, kinds=["checklist"], locales=["fr"])
    document = json.loads((tmp_path / "checklist.fr.json").read_text())
    for item in document["items"]:
        item["provider"] = "ollama"
    (tmp_path / "checklist.fr.json").write_text(json.dumps(document), encoding="utf-8")
    await db.execute(delete(AIContent).where(AIContent.destination_id == madrid_id))
    await db.commit()

    kept = await import_content(db, tmp_path, keep_existing=True)

    assert (kept.imported, kept.skipped) == (1, 1)
    providers = dict((await db.execute(select(AIContent.destination_id, AIContent.provider))).all())
    assert providers == {lisbon_id: "groq", madrid_id: "ollama"}

    replaced = await import_content(db, tmp_path, keep_existing=False)
    assert (replaced.imported, replaced.skipped) == (2, 0)
    db.expire_all()
    providers = dict((await db.execute(select(AIContent.destination_id, AIContent.provider))).all())
    assert providers == {lisbon_id: "ollama", madrid_id: "ollama"}


@pytest.fixture
def cli_database(fake_cache, monkeypatch):
    with _database_url(TEST_DATABASE_URL):
        yield monkeypatch
    run(truncate_all())


async def _seed() -> None:
    engine = make_engine()
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as db:
            lisbon = await make_destination(
                db, city="Lisbonne", country="Portugal", country_code="PT"
            )
            await db.commit()
            await _store(db, lisbon)
    finally:
        await engine.dispose()


async def _clear_content() -> None:
    engine = make_engine()
    try:
        async with engine.begin() as conn:
            await conn.execute(delete(AIContent))
    finally:
        await engine.dispose()


async def _stored_count() -> int:
    engine = make_engine()
    try:
        async with engine.connect() as conn:
            return await conn.scalar(select(func.count()).select_from(AIContent))
    finally:
        await engine.dispose()


def test_cli_export_then_import(cli_database, tmp_path, capsys):
    run(_seed())

    cli.main(["ai-export", "--out", str(tmp_path), "--locales", "fr"])
    run(_clear_content())
    cli.main(["ai-import", "--in", str(tmp_path)])
    cli.main(["ai-import", "--in", str(tmp_path), "--keep-existing"])

    output = capsys.readouterr().out
    assert f"written: {tmp_path / 'checklist.fr.json'}" in output
    assert "imported: 1" in output
    assert "skipped: 1" in output
    assert run(_stored_count()) == 1


def test_cli_pregenerate_dry_run(cli_database, capsys):
    run(_seed())

    cli.main(
        [
            "ai-pregenerate",
            "--dry-run",
            "--kinds",
            "checklist",
            "--locales",
            "fr,en-GB",
            "--types",
            "erasmus",
            "--destination",
            "Lisbonne, Portugal",
            "--destination",
            "Atlantis,Nowhere",
        ]
    )

    output = capsys.readouterr().out
    assert "planned translate checklist en-GB Lisbonne erasmus" in output
    assert "unknown destination: Atlantis, Nowhere" in output
    assert "planned: 1" in output
    assert "skipped: 1" in output


def test_cli_pregenerate_dry_run_for_departure_plans(cli_database, capsys):
    run(_seed())

    cli.main(
        [
            "ai-pregenerate",
            "--dry-run",
            "--kinds",
            "departure_plan",
            "--locales",
            "fr",
            "--types",
            "erasmus,stage",
        ]
    )

    output = capsys.readouterr().out
    assert "planned generate departure_plan fr Lisbonne erasmus" in output
    assert "planned generate departure_plan fr Lisbonne stage" in output
    assert "planned: 2" in output


def test_cli_pregenerate_uses_the_requested_chain(cli_database, monkeypatch, capsys):
    run(_seed())
    chains = []

    def fake_router(config):
        chains.append(config.AI_PROVIDER_CHAIN)
        return FakeRouter()

    monkeypatch.setattr(cli, "build_router", fake_router)

    cli.main(
        [
            "ai-pregenerate",
            "--kinds",
            "checklist",
            "--chain",
            "groq,ollama",
            "--locales",
            "es",
            "--types",
            "stage",
        ]
    )

    assert chains == ["groq,ollama"]
    output = capsys.readouterr().out
    assert "generated: 1" in output
    assert "translated: 1" in output
    assert run(_stored_count()) == 3


def test_cli_pregenerate_needs_a_configured_provider(monkeypatch):
    monkeypatch.setattr(cli.settings, "AI_GROQ_API_KEY", "")

    with pytest.raises(SystemExit, match="no configured AI provider in groq"):
        cli.main(["ai-pregenerate", "--chain", "groq"])


@pytest.mark.parametrize(
    "argv",
    [
        ["ai-pregenerate", "--destination", "Lisbonne"],
        ["ai-pregenerate", "--kinds", "departure"],
        ["ai-pregenerate", "--locales", "de"],
        ["ai-pregenerate", "--max", "0"],
        ["ai-export", "--kinds", "budget"],
    ],
)
def test_cli_rejects_bad_arguments(argv):
    with pytest.raises(SystemExit) as error:
        cli.main(argv)

    assert error.value.code == 2
