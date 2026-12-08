"""Official link checker: outcome per answer and CLI report, on a fake network (no real request)."""

import httpx
import pytest
from src.app import cli
from src.app.services.link_check import USER_AGENT, check_links, format_report
from src.app.services.official_sources import OfficialSource

LABELS = {"fr": "Libellé", "en-GB": "Label", "es": "Etiqueta"}


def _source(source_id: str, url: str) -> OfficialSource:
    return OfficialSource(
        id=source_id, scope="ABROAD", categories=("admin",), url=url, labels=LABELS, about="x"
    )


SOURCES = [
    _source("ok-page", "https://ok.test/page"),
    _source("moved-page", "https://old.test/page"),
    _source("gone-page", "https://gone.test/page"),
    _source("bot-wall", "https://wall.test/page"),
    _source("down-site", "https://down.test/page"),
]


def _network(request: httpx.Request) -> httpx.Response:
    assert request.headers["User-Agent"] == USER_AGENT
    host = request.url.host
    if host == "ok.test":
        return httpx.Response(200, text="<html><title> Passeport &amp; visa </title></html>")
    if host == "old.test":
        return httpx.Response(301, headers={"Location": "https://new.test/page"})
    if host == "new.test":
        return httpx.Response(200, text="<title>New</title>")
    if host == "gone.test":
        return httpx.Response(404, text="<title>Not found</title>")
    if host == "wall.test":
        return httpx.Response(403)
    raise httpx.ConnectError("unreachable", request=request)


async def _check(sources=SOURCES):
    return await check_links(sources, transport=httpx.MockTransport(_network))


async def test_each_link_gets_an_outcome():
    statuses = {status.source_id: status for status in await _check()}

    assert (statuses["ok-page"].outcome, statuses["ok-page"].detail) == ("ok", "Passeport & visa")
    assert statuses["moved-page"].final_url == "https://new.test/page"
    assert statuses["moved-page"].outcome == "ok"
    assert (statuses["gone-page"].outcome, statuses["gone-page"].status) == ("broken", 404)
    assert (statuses["bot-wall"].outcome, statuses["bot-wall"].status) == ("blocked", 403)
    assert statuses["down-site"].outcome == "broken"
    assert statuses["down-site"].status is None
    assert statuses["down-site"].detail == "ConnectError"


async def test_report_lists_the_redirects_and_the_totals():
    lines = format_report(await _check())

    assert any("moved-page" in line and "-> https://new.test/page" in line for line in lines)
    assert not any("ok-page" in line and "->" in line for line in lines)
    assert lines[-1].startswith("5 links: 2 ok, 1 blocked")
    assert lines[-1].endswith("2 broken")


def _run_cli(monkeypatch, argv, sources):
    async def fake_check(selected, **kwargs):
        return await _check(list(selected))

    monkeypatch.setattr(cli, "check_links", fake_check)
    monkeypatch.setattr(cli, "load_library", lambda: type("L", (), {"sources": tuple(sources)}))
    cli.main(argv)


def test_cli_fails_when_a_link_is_broken(monkeypatch, capsys):
    with pytest.raises(SystemExit) as exit_info:
        _run_cli(monkeypatch, ["ai-check-links"], SOURCES)

    assert exit_info.value.code == 1
    assert "2 broken" in capsys.readouterr().out


def test_cli_checks_only_the_requested_sources(monkeypatch, capsys):
    _run_cli(monkeypatch, ["ai-check-links", "--only", "ok-page", "--only", "bot-wall"], SOURCES)

    out = capsys.readouterr().out
    assert "2 links: 1 ok, 1 blocked" in out
    assert "gone-page" not in out


def test_cli_rejects_an_unknown_source(monkeypatch):
    with pytest.raises(SystemExit) as exit_info:
        _run_cli(monkeypatch, ["ai-check-links", "--only", "nope"], SOURCES)

    assert "unknown source ids: nope" in str(exit_info.value.code)


def test_the_real_library_is_checked_by_default(monkeypatch):
    seen = []

    async def fake_check(selected, **kwargs):
        seen.extend(selected)
        return []

    monkeypatch.setattr(cli, "check_links", fake_check)
    cli.main(["ai-check-links"])

    assert seen == list(cli.load_library().sources)
