import argparse
import asyncio
import getpass
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from src.app.core.config import parse_provider_chain, settings
from src.app.core.exceptions import StudaFlyException
from src.app.core.locale import SUPPORTED_LOCALES
from src.app.models.destination import Destination
from src.app.services import (
    account_service,
    contract_service,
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


async def _with_session(action: Callable[[AsyncSession], Awaitable]):
    engine = create_async_engine(settings.DATABASE_URL)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            return await action(db)
    finally:
        await engine.dispose()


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


async def _benchmark_destinations(db: AsyncSession, count: int) -> list[tuple[str, str]]:
    rows = await db.scalars(
        select(Destination).order_by(Destination.country, Destination.city).limit(count)
    )
    return [(d.city, country_in_english(d.country, d.country_code)) for d in rows]


def run_ai_benchmark(args: argparse.Namespace) -> None:
    providers = _benchmark_providers(args.chain)
    destinations = asyncio.run(
        _with_session(lambda db: _benchmark_destinations(db, args.destinations))
    )
    if not destinations:
        sys.exit("Error: the destinations table is empty (run `make seed`)")
    cases = [
        BenchmarkCase(city, country, mobility_type, locale, run)
        for city, country in destinations
        for mobility_type in args.types
        for locale in args.locales
        for run in range(1, args.runs + 1)
    ]
    records = asyncio.run(run_benchmark(providers, cases, Path(args.out)))
    print()
    print(format_summary(summarize(records)))
    print(f"\nRaw responses written to {args.out}/")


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
        "maintenance", help="Daily jobs: contracts, invitations, purge, audit, reminders"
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
        elif args.command == "ai-benchmark":
            run_ai_benchmark(args)
        else:
            run_maintenance("contracts", "invitations", "accounts", "audit", "reminders")
    except StudaFlyException as exc:
        sys.exit(f"Error: {exc.message}")


if __name__ == "__main__":
    main()
