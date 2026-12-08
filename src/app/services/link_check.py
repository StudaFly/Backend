import asyncio
import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import httpx

from src.app.services.official_sources import OfficialSource

USER_AGENT = "StudaFlyLinkCheck/1.0 (official sources check)"
BLOCKED_STATUSES = frozenset({401, 403, 405, 406, 412, 429, 503})
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_TITLE_SCAN_CHARS = 300_000

LinkOutcome = Literal["ok", "blocked", "broken"]


@dataclass(frozen=True)
class LinkStatus:
    source_id: str
    url: str
    outcome: LinkOutcome
    status: int | None
    final_url: str
    detail: str


def _title(body: str) -> str:
    match = _TITLE.search(body[:_TITLE_SCAN_CHARS])
    return " ".join(html.unescape(match.group(1)).split()) if match else ""


def _outcome(status: int) -> LinkOutcome:
    if status < 400:
        return "ok"
    return "blocked" if status in BLOCKED_STATUSES else "broken"


async def _check(client: httpx.AsyncClient, source: OfficialSource) -> LinkStatus:
    try:
        response = await client.get(source.url)
    except httpx.HTTPError as exc:
        return LinkStatus(source.id, source.url, "broken", None, source.url, type(exc).__name__)
    return LinkStatus(
        source.id,
        source.url,
        _outcome(response.status_code),
        response.status_code,
        str(response.url),
        _title(response.text),
    )


async def check_links(
    sources: Sequence[OfficialSource],
    *,
    concurrency: int = 6,
    timeout_s: float = 20.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[LinkStatus]:
    semaphore = asyncio.Semaphore(concurrency)

    async def limited(client: httpx.AsyncClient, source: OfficialSource) -> LinkStatus:
        async with semaphore:
            return await _check(client, source)

    async with httpx.AsyncClient(
        follow_redirects=True,
        timeout=timeout_s,
        headers={"User-Agent": USER_AGENT},
        transport=transport,
    ) as client:
        return list(await asyncio.gather(*(limited(client, source) for source in sources)))


def format_report(statuses: Sequence[LinkStatus]) -> list[str]:
    lines = []
    for item in statuses:
        status = item.status if item.status is not None else "-"
        moved = (
            f" -> {item.final_url}" if item.final_url.rstrip("/") != item.url.rstrip("/") else ""
        )
        lines.append(f"{item.outcome:<8} {status!s:<4} {item.source_id:<24} {item.detail}{moved}")
    counts = {
        outcome: sum(s.outcome == outcome for s in statuses)
        for outcome in ("ok", "blocked", "broken")
    }
    lines.append(
        f"{len(statuses)} links: {counts['ok']} ok, {counts['blocked']} blocked "
        f"(the site refuses automated checks: open them in a browser), {counts['broken']} broken"
    )
    return lines
