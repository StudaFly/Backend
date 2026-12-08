"""Task content references: template ids and AI checklist items with a title fingerprint."""

import uuid

import pytest
from src.app.services.task_refs import (
    AIRef,
    ai_ref,
    fingerprint,
    parse_ai_ref,
    parse_template_ref,
    template_ref,
)


def test_template_reference_round_trip():
    assert template_ref("accommodation") == "template:accommodation"
    assert parse_template_ref("template:accommodation") == "accommodation"


@pytest.mark.parametrize("ref", [None, "", "template:", "ai:x:1:y", "accommodation"])
def test_not_a_template_reference(ref):
    assert parse_template_ref(ref) is None


def test_ai_reference_round_trip():
    content_id = uuid.uuid4()

    ref = ai_ref(content_id, 4, "Find a flat")

    assert len(ref) <= 80
    assert parse_ai_ref(ref) == AIRef(content_id, 4, fingerprint("Find a flat"))


def test_fingerprint_depends_on_the_title():
    assert fingerprint("Find a flat") == fingerprint("Find a flat")
    assert fingerprint("Find a flat") != fingerprint("Find a room")
    assert len(fingerprint("Find a flat")) == 12


@pytest.mark.parametrize(
    "ref",
    [
        None,
        "",
        "template:accommodation",
        "ai:not-a-uuid:1:abc",
        f"ai:{uuid.uuid4()}:one:abc",
        "ai:1",
    ],
)
def test_not_an_ai_reference(ref):
    assert parse_ai_ref(ref) is None
