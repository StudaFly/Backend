import argparse
import asyncio
import getpass
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.app.core import document_crypto
from src.app.core.config import parse_provider_chain, settings
from src.app.core.exceptions import StudaFlyException
from src.app.core.locale import SUPPORTED_LOCALES
from src.app.models.destination import Destination
from src.app.services import (
    account_service,
    contract_service,
    document_reminder_service,
    notification_service,
    platform_admin_service,
)
from src.app.services.ai.benchmark import (
    BenchmarkCase,
    format_summary,
    run_benchmark,
    summarize,
)
from src.app.services.ai.prompts.common import MOBILITY_TYPE_NAMES, country_in_english
from src.app.services.ai.providers import OpenAICompatProvider, provider_configs
from src.app.services.ai.router import AIRouter, build_router
from src.app.services.ai_content_service import KINDS
from src.app.services.ai_content_tools import (
    AI_CONTENT_DIR,
    export_content,
    import_content,
    pregenerate,
)
from src.app.services.link_check import check_links, format_report
from src.app.services.official_sources import load_library


async def _with_sessions(action: Callable[[async_sessionmaker[AsyncSession]], Awaitable]):
    engine = create_async_engine(settings.DATABASE_URL)
    try:
        return await action(async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


async def _with_session(action: Callable[[AsyncSession], Awaitable]):
    async def run(sessions: async_sessionmaker[AsyncSession]):
        async with sessions() as db:
            return await action(db)

    return await _with_sessions(run)


def _read_password() -> str:
    password = getpass.getpass("Password (min. 8 characters): ")
    if len(password) < 8:
        sys.exit("Password must be at least 8 characters")
    if getpass.getpass("Confirm password: ") != password:
        sys.exit("Passwords do not match")
    return password


def create_platform_admin(email: str, name: str | None) -> None:
    existing = asyncio.run(
        _with_session(lambda db: platform_admin_service.find_by_email(db, email))
    )
    password = None if existing else _read_password()
    user, changed = asyncio.run(
        _with_session(
            lambda db: platform_admin_service.grant_platform_admin(db, email, name, password)
        )
    )
    if not changed:
        print(f"{user.email} is already a platform admin")
        return
    print(f"{user.email} is now a platform admin. MFA must be set up at the next sign-in.")


def revoke_platform_admin(email: str) -> None:
    user = asyncio.run(
        _with_session(lambda db: platform_admin_service.revoke_platform_admin(db, email))
    )
    print(f"{user.email} is no longer a platform admin (now a student account)")


async def _maintenance(db: AsyncSession, tasks: tuple[str, ...]) -> dict:
    results = {}
    if "contracts" in tasks:
        results["expired_contracts"] = await contract_service.expire_contracts(db)
    if "invitations" in tasks:
        results["expired_invitations"] = await account_service.expire_invitations(db)
    if "accounts" in tasks:
        report = await account_service.purge_due_accounts(db)
        results["purged_accounts"] = report.purged
        results["skipped_accounts"] = report.skipped
    if "audit" in tasks:
        results["purged_audit_logs"] = await account_service.purge_audit_logs(db)
    if "reminders" in tasks:
        results["deadline_reminders"] = await notification_service.send_deadline_reminders(db)
    if "documents" in tasks:
        results["document_reminders"] = await document_reminder_service.send_expiry_reminders(db)
        results["purged_document_access_logs"] = await account_service.purge_document_access_logs(
            db
        )
    return results


def run_maintenance(*tasks: str) -> None:
    results = asyncio.run(_with_session(lambda db: _maintenance(db, tasks)))
    for key, value in results.items():
        print(f"{key}: {value}")


def _csv(allowed: tuple[str, ...]) -> Callable[[str], list[str]]:
    canonical = {item.lower(): item for item in allowed}

    def parse(value: str) -> list[str]:
        names = parse_provider_chain(value)
        items = [canonical[name] for name in names if name in canonical]
        if not items or len(items) != len(names):
            raise argparse.ArgumentTypeError(
                f"expected a comma-separated list of {', '.join(allowed)}"
            )
        return items

    return parse


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def _benchmark_providers(names: list[str]) -> list[OpenAICompatProvider]:
    configs = provider_configs(settings)
    providers = []
    for name in names:
        config = configs.get(name)
        if config is None:
            sys.exit(f"Error: unknown AI provider {name!r} ({', '.join(configs)})")
        if not config.configured:
            sys.exit(f"Error: AI provider {name} is not configured (AI_{name.upper()}_* settings)")
        providers.append(OpenAICompatProvider(config))
    return providers


async def _benchmark_destinations(
    db: AsyncSession, count: int
) -> list[tuple[str, str, str | None]]:
    rows = await db.scalars(
        select(Destination).order_by(Destination.country, Destination.city).limit(count)
    )
    return [(d.city, country_in_english(d.country, d.country_code), d.country_code) for d in rows]


def run_ai_benchmark(args: argparse.Namespace) -> None:
    providers = _benchmark_providers(args.chain)
    destinations = asyncio.run(
        _with_session(lambda db: _benchmark_destinations(db, args.destinations))
    )
    if not destinations:
        sys.exit("Error: the destinations table is empty (run `make seed`)")
    cases = [
        BenchmarkCase(city, country, mobility_type, locale, run, country_code)
        for city, country, country_code in destinations
        for mobility_type in args.types
        for locale in args.locales
        for run in range(1, args.runs + 1)
    ]
    records = asyncio.run(run_benchmark(providers, cases, Path(args.out)))
    print()
    print(format_summary(summarize(records)))
    print(f"\nRaw responses written to {args.out}/")


def _destination_pair(value: str) -> tuple[str, str]:
    city, separator, country = value.partition(",")
    if not separator or not city.strip() or not country.strip():
        raise argparse.ArgumentTypeError('expected "City,Country"')
    return city.strip(), country.strip()


def _content_router(chain: list[str]) -> AIRouter:
    router = build_router(settings.model_copy(update={"AI_PROVIDER_CHAIN": ",".join(chain)}))
    if not router.providers:
        sys.exit(f"Error: no configured AI provider in {','.join(chain)} (AI_<NAME>_* settings)")
    return router


def run_ai_pregenerate(args: argparse.Namespace) -> None:
    router = None if args.dry_run else _content_router(args.chain)
    report = asyncio.run(
        _with_sessions(
            lambda sessions: pregenerate(
                sessions,
                router,
                kinds=args.kinds,
                locales=args.locales,
                types=args.types,
                destinations=args.destination,
                concurrency=args.concurrency,
                max_items=args.max,
                force=args.force,
                dry_run=args.dry_run,
            )
        )
    )
    for label in report.unknown_destinations:
        print(f"unknown destination: {label}")
    if args.dry_run:
        print(f"planned: {report.planned}")
    print(f"generated: {report.generated}")
    print(f"translated: {report.translated}")
    print(f"skipped: {report.skipped}")
    print(f"failed: {report.failed}")
    print(f"duration: {report.duration_s:.1f} s")


def run_ai_export(args: argparse.Namespace) -> None:
    paths = asyncio.run(
        _with_session(
            lambda db: export_content(db, Path(args.out), kinds=args.kinds, locales=args.locales)
        )
    )
    for path in paths:
        print(f"written: {path}")


def run_ai_import(args: argparse.Namespace) -> None:
    report = asyncio.run(
        _with_session(
            lambda db: import_content(db, Path(args.in_dir), keep_existing=args.keep_existing)
        )
    )
    for label in report.unknown_destinations:
        print(f"unknown destination: {label}")
    print(f"imported: {report.imported}")
    print(f"skipped: {report.skipped}")
    print(f"invalid: {report.invalid}")
    print(f"untranslated: {report.untranslated}")


def run_ai_check_links(args: argparse.Namespace) -> None:
    sources = load_library().sources
    if args.only:
        unknown = set(args.only) - {source.id for source in sources}
        if unknown:
            sys.exit(f"Error: unknown source ids: {', '.join(sorted(unknown))}")
        sources = tuple(source for source in sources if source.id in args.only)
    statuses = asyncio.run(
        check_links(sources, concurrency=args.concurrency, timeout_s=args.timeout)
    )
    for line in format_report(statuses):
        print(line)
    if any(status.outcome == "broken" for status in statuses):
        sys.exit(1)


def generate_documents_key() -> None:
    print(document_crypto.generate_master_key())
    print(
        "\nSet it as DOCUMENTS_MASTER_KEY and store it in the team's secret manager.\n"
        "Never change it on a running environment: documents would become unreadable.",
        file=sys.stderr,
    )


def ensure_storage_bucket() -> None:
    from src.app.services import storage_service

    if settings.APP_ENV == "production":
        sys.exit(
            "Refused in production: create the bucket in Cloudflare R2 with the EU jurisdiction "
            "(docs/documents-storage.md)."
        )
    backend = storage_service.get_storage()
    if not isinstance(backend, storage_service.S3StorageBackend):
        return
    created = asyncio.run(backend.ensure_bucket())
    print(f"Bucket {backend.bucket} {'created' if created else 'already exists'}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.app.cli", description="StudaFly administration commands"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    grant = commands.add_parser("create-platform-admin", help="Create or promote a platform admin")
    grant.add_argument("--email", required=True)
    grant.add_argument("--name")
    revoke = commands.add_parser("revoke-platform-admin", help="Remove the platform admin rights")
    revoke.add_argument("--email", required=True)
    commands.add_parser("expire-contracts", help="Mark ended contracts as expired")
    commands.add_parser("purge-deleted-users", help="Delete accounts whose grace period is over")
    commands.add_parser("send-reminders", help="Notify students about upcoming task deadlines")
    commands.add_parser(
        "document-reminders",
        help="Notify students about expiring documents and purge old document access logs",
    )
    commands.add_parser(
        "generate-documents-key", help="Print a new master key for the document encryption"
    )
    commands.add_parser(
        "ensure-storage-bucket", help="Development: create the documents bucket if missing"
    )
    commands.add_parser(
        "maintenance",
        help="Daily jobs: contracts, invitations, purge, audit, reminders, documents",
    )
    benchmark = commands.add_parser(
        "ai-benchmark", help="Compare AI providers on checklist generation (real API calls)"
    )
    benchmark.add_argument(
        "--chain",
        type=_csv(tuple(provider_configs(settings))),
        default=settings.AI_PROVIDER_CHAIN,
        help="Comma-separated providers, each tested alone (default: AI_PROVIDER_CHAIN)",
    )
    benchmark.add_argument("--destinations", type=_positive_int, default=3)
    benchmark.add_argument(
        "--types",
        type=_csv(tuple(MOBILITY_TYPE_NAMES)),
        default=",".join(MOBILITY_TYPE_NAMES),
    )
    benchmark.add_argument(
        "--locales", type=_csv(SUPPORTED_LOCALES), default=",".join(SUPPORTED_LOCALES)
    )
    benchmark.add_argument("--runs", type=_positive_int, default=1)
    benchmark.add_argument("--out", default="ai_benchmark_out")

    kinds = _csv(tuple(KINDS))
    locales = _csv(SUPPORTED_LOCALES)
    generate = commands.add_parser(
        "ai-pregenerate",
        help="Generate the missing AI content in French, then translate it (real API calls)",
    )
    generate.add_argument("--kinds", type=kinds, default=",".join(KINDS))
    generate.add_argument("--locales", type=locales, default=",".join(SUPPORTED_LOCALES))
    generate.add_argument(
        "--types", type=_csv(tuple(MOBILITY_TYPE_NAMES)), default=",".join(MOBILITY_TYPE_NAMES)
    )
    generate.add_argument(
        "--destination",
        type=_destination_pair,
        action="append",
        help='"City,Country" as stored in the destinations table (repeatable)',
    )
    generate.add_argument(
        "--chain",
        type=_csv(tuple(provider_configs(settings))),
        default=settings.AI_PROVIDER_CHAIN,
        help="Comma-separated providers with fallback (default: AI_PROVIDER_CHAIN)",
    )
    generate.add_argument("--concurrency", type=_positive_int, default=1)
    generate.add_argument("--max", type=_positive_int)
    generate.add_argument(
        "--force", action="store_true", help="Regenerate and retranslate existing content"
    )
    generate.add_argument("--dry-run", action="store_true", help="List the work, call nothing")

    export = commands.add_parser("ai-export", help="Write the stored AI content to JSON files")
    export.add_argument("--out", default=str(AI_CONTENT_DIR))
    export.add_argument("--kinds", type=kinds, default=",".join(KINDS))
    export.add_argument("--locales", type=locales, default=",".join(SUPPORTED_LOCALES))

    load = commands.add_parser("ai-import", help="Load AI content JSON files into the database")
    load.add_argument("--in", dest="in_dir", default=str(AI_CONTENT_DIR))
    load.add_argument(
        "--keep-existing", action="store_true", help="Do not overwrite content already stored"
    )

    links = commands.add_parser(
        "ai-check-links", help="Open every official source link and report the broken ones"
    )
    links.add_argument("--only", action="append", help="Source id to check (repeatable)")
    links.add_argument("--concurrency", type=_positive_int, default=6)
    links.add_argument("--timeout", type=_positive_int, default=20)
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)

    try:
        if args.command == "create-platform-admin":
            create_platform_admin(args.email, args.name)
        elif args.command == "revoke-platform-admin":
            revoke_platform_admin(args.email)
        elif args.command == "expire-contracts":
            run_maintenance("contracts")
        elif args.command == "purge-deleted-users":
            run_maintenance("accounts")
        elif args.command == "send-reminders":
            run_maintenance("reminders")
        elif args.command == "document-reminders":
            run_maintenance("documents")
        elif args.command == "generate-documents-key":
            generate_documents_key()
        elif args.command == "ensure-storage-bucket":
            ensure_storage_bucket()
        elif args.command == "ai-benchmark":
            run_ai_benchmark(args)
        elif args.command == "ai-pregenerate":
            run_ai_pregenerate(args)
        elif args.command == "ai-export":
            run_ai_export(args)
        elif args.command == "ai-import":
            run_ai_import(args)
        elif args.command == "ai-check-links":
            run_ai_check_links(args)
        else:
            run_maintenance(
                "contracts", "invitations", "accounts", "audit", "reminders", "documents"
            )
    except StudaFlyException as exc:
        sys.exit(f"Error: {exc.message}")


if __name__ == "__main__":
    main()
