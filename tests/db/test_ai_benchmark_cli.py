"""`ai-benchmark` reads its destinations from the database; the provider calls are faked."""

from src.app import cli
from src.app.services.ai.benchmark import BenchmarkRecord

from tests.db.conftest import TEST_DATABASE_URL, _database_url
from tests.db.factories import make_destination


async def test_benchmark_destinations_come_from_the_table(db):
    await make_destination(db, city="Berlin", country="Allemagne", country_code="DE")
    await make_destination(db, city="Lisbonne", country="Portugal", country_code="PT")
    await make_destination(db, city="Santiago", country="Chili", country_code=None)
    await db.flush()

    destinations = await cli._benchmark_destinations(db, 2)

    assert destinations == [("Berlin", "Germany", "DE"), ("Santiago", "Chili", None)]


def test_benchmark_command(monkeypatch, capsys, tmp_path):
    seen = {}

    async def fake_destinations(db, count):
        seen["count"] = count
        return [("Lisbonne", "Portugal", "PT")]

    async def fake_run(providers, cases, out_dir):
        seen["providers"] = [p.name for p in providers]
        seen["cases"] = cases
        seen["out"] = out_dir
        return [BenchmarkRecord(provider="groq", model="m", outcome="ok", task_count=20)]

    monkeypatch.setattr(cli.settings, "AI_GROQ_API_KEY", "test-key")
    monkeypatch.setattr(cli, "_benchmark_destinations", fake_destinations)
    monkeypatch.setattr(cli, "run_benchmark", fake_run)

    with _database_url(TEST_DATABASE_URL):
        cli.main(
            [
                "ai-benchmark",
                "--chain",
                "groq",
                "--destinations",
                "1",
                "--types",
                "stage",
                "--locales",
                "fr,es",
                "--runs",
                "2",
                "--out",
                str(tmp_path),
            ]
        )

    assert seen["count"] == 1
    assert seen["providers"] == ["groq"]
    assert [(c.city, c.mobility_type, c.locale, c.run) for c in seen["cases"]] == [
        ("Lisbonne", "stage", "fr", 1),
        ("Lisbonne", "stage", "fr", 2),
        ("Lisbonne", "stage", "es", 1),
        ("Lisbonne", "stage", "es", 2),
    ]
    assert {c.country_code for c in seen["cases"]} == {"PT"}
    output = capsys.readouterr().out
    assert "groq" in output and "1 (100%)" in output
