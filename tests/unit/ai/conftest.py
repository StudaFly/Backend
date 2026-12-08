"""Re-enable the AI loggers: `alembic/env.py` calls `fileConfig`, which disables existing loggers
when the DB tests run first in the same process."""

import pytest
from src.app.services.ai import providers, quota, router


@pytest.fixture(autouse=True)
def enabled_ai_loggers(monkeypatch):
    for module in (providers, quota, router):
        monkeypatch.setattr(module.logger, "disabled", False)
