import json
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from src.app.models.enums import DocumentCategory

SOURCES_PATH = Path(__file__).resolve().parents[1] / "data" / "official_sources.json"
HOME_COUNTRY = "FR"
ABROAD, EU, NON_EU = "ABROAD", "EU", "NON_EU"


class OfficialSource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    scope: str
    categories: tuple[str, ...]
    document_category: DocumentCategory | None = None
    mobility_types: tuple[str, ...] | None = None
    url: str
    labels: dict[str, str]
    about: str


class SourceLibrary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    checked_on: str
    eu_countries: frozenset[str]
    sources: tuple[OfficialSource, ...]


@lru_cache(maxsize=1)
def load_library() -> SourceLibrary:
    with open(SOURCES_PATH, encoding="utf-8") as f:
        return SourceLibrary.model_validate(json.load(f))


def _in_scope(source: OfficialSource, country_code: str, in_eu: bool) -> bool:
    if source.scope == ABROAD:
        return True
    if source.scope == EU:
        return in_eu
    if source.scope == NON_EU:
        return bool(country_code) and not in_eu
    return source.scope == country_code


def sources_for(country_code: str | None, mobility_type: str) -> list[OfficialSource]:
    code = (country_code or "").upper()
    if code == HOME_COUNTRY:
        return []
    library = load_library()
    in_eu = code in library.eu_countries
    return [
        source
        for source in library.sources
        if _in_scope(source, code, in_eu)
        and (source.mobility_types is None or mobility_type in source.mobility_types)
    ]


def resolve_links(
    source_ids: Iterable[str], allowed: Iterable[OfficialSource], locale: str
) -> list[dict[str, str]] | None:
    by_id = {source.id: source for source in allowed}
    links = []
    for source_id in dict.fromkeys(source_ids):
        source = by_id.get(source_id)
        if source is not None:
            links.append({"label": source.labels[locale], "url": source.url})
    return links or None


def document_category_for(
    source_ids: Iterable[str], allowed: Iterable[OfficialSource]
) -> DocumentCategory | None:
    by_id = {source.id: source for source in allowed}
    for source_id in source_ids:
        source = by_id.get(source_id)
        if source is not None and source.document_category is not None:
            return source.document_category
    return None
