"""
Import tests: verify that all modules can be imported without error.
Covers class definitions, constants, and function signatures
without requiring a database or external service connection.
"""

import importlib


def test_import_models():
    importlib.import_module("src.app.models")


def test_import_schemas():
    for mod in [
        "src.app.schemas.budget",
        "src.app.schemas.common",
        "src.app.schemas.departure_plan",
        "src.app.schemas.document",
        "src.app.schemas.guide",
        "src.app.schemas.mobility",
        "src.app.schemas.task",
        "src.app.schemas.tips",
        "src.app.schemas.user",
    ]:
        importlib.import_module(mod)


def test_import_services():
    for mod in [
        "src.app.services.ai_content_service",
        "src.app.services.ai_content_tools",
        "src.app.services.audit_service",
        "src.app.services.auth_service",
        "src.app.services.google_oauth_service",
        "src.app.services.budget_service",
        "src.app.services.cache_service",
        "src.app.services.checklist_service",
        "src.app.services.departure_plan_service",
        "src.app.services.document_service",
        "src.app.services.guide_service",
        "src.app.services.mfa_service",
        "src.app.services.mobility_service",
        "src.app.services.notification_service",
        "src.app.services.organization_service",
        "src.app.services.platform_admin_service",
        "src.app.services.storage_service",
        "src.app.services.timeline_service",
        "src.app.services.tips_service",
        "src.app.services.user_service",
    ]:
        importlib.import_module(mod)


def test_import_ai():
    for mod in [
        "src.app.services.ai.benchmark",
        "src.app.services.ai.errors",
        "src.app.services.ai.prompts.checklist",
        "src.app.services.ai.prompts.common",
        "src.app.services.ai.prompts.departure_plan",
        "src.app.services.ai.prompts.guide",
        "src.app.services.ai.prompts.tips",
        "src.app.services.ai.providers",
        "src.app.services.ai.quota",
        "src.app.services.ai.router",
        "src.app.services.ai.safety",
        "src.app.services.ai.schemas",
        "src.app.services.ai.types",
    ]:
        importlib.import_module(mod)


def test_import_workers():
    for mod in [
        "src.app.workers.notification_worker",
    ]:
        importlib.import_module(mod)


def test_import_db():
    for mod in [
        "src.app.db.base",
        "src.app.db.session",
    ]:
        importlib.import_module(mod)
