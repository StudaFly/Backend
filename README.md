# StudaFly Backend

> Backend API for StudaFly - Prepare your international mobility, serenely.

![CI](https://github.com/StudaFly/Backend/actions/workflows/ci.yml/badge.svg)

## Quick Start

### With Docker (recommended)

PostgreSQL and Redis are required (Redis stores refresh tokens and the AI cache).

```bash
cp .env.example .env
make docker-up      # db + redis + API on http://localhost:8080 (migrations and seed run at startup)
make docker-logs
```

### Local API (`make run`)

The API needs PostgreSQL and Redis. Run them in Docker and the API on your machine:

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env

make dev          # = make services (PostgreSQL + Redis) + migrations + seed + make run
```

Day to day: `make services` once, then `make run`. If PostgreSQL or Redis is down, the API logs it at
startup, answers **503** (`DATABASE_UNAVAILABLE` / `CACHE_UNAVAILABLE`) instead of a 500, and
`GET /api/v1/health` lists the unreachable service.

`make docker-down` keeps the database; `make docker-reset` deletes it (volumes).

`--host 0.0.0.0` lets the mobile app reach the API from a phone on the same network.

## Reference data (seed)

The backend is the single source of truth: clients hard-code no data.

```bash
make seed        # idempotent: creates what is missing, fills empty fields
make seed-force  # re-applies the seed files over existing rows
```

- `seeds/data/destinations.json` — cities with cost of living and guide (fixed ids).
- `seeds/data/destination_profiles.json` — country profiles (image, summary, facts, key steps),
  migrated from the former web mock; applied to every city of the country and creates the listed
  cities that do not exist yet.
- `seeds/data/organizations.json` — partner schools (B2B organizations).

The Docker dev stack runs `alembic upgrade head` and `python -m seeds.seed` at startup.

Shared endpoints for the clients: `GET /api/v1/reference` (mobility types, task categories and
priorities, avatars), `GET /api/v1/stats` (landing page figures), `GET /api/v1/health`,
`GET /api/v1/mobilities/{id}/progress` (dashboard figures).

## Roles and organizations

Three account types: `student` (public sign-up), `org_staff` (school international relations team:
`manager` or `advisor`, scoped by destination countries) and `platform_admin` (StudaFly team, web only,
TOTP MFA required on every `/admin` route). Authorization lives in `src/app/authz/`.

```bash
make seed-roles-demo                              # demo schools, staff, students (local/test only)
make demo-check                                   # smoke check of the running API against a fresh demo
make platform-admin EMAIL=founder@example.com     # create or promote a platform admin (CLI only)
make revoke-platform-admin EMAIL=founder@example.com
make maintenance                                  # daily: expire contracts/invitations, GDPR purge, audit retention, deadline reminders
make reminders                                    # only the task deadline notifications (in-app + push)
```

Every demo account uses the password printed by `make seed-roles-demo`. Password setup links and
invitation links are written to the API log (`[DEV] …`) until emails are sent through SES.
`MFA_ENCRYPTION_KEY` (Fernet key) is required in production.

## Parcours generation

A mobility's tasks are generated when it is created (`POST /api/v1/mobilities`), in the user's
language (`?locale=`, then the profile, then `Accept-Language`, then `fr`), with deadlines computed
from the departure date. The checklist comes from the first available source:

1. the AI checklist stored in the `ai_content` table for the destination, mobility type and language;
2. the AI, when `AI_ENABLED=true`, within `AI_SYNC_BUDGET_S` seconds (the result is stored);
3. `src/app/data/task_templates.json` (30 tasks in `en-GB`, `fr` and `es`).

When the AI misses, the generation is retried in the background and later mobilities use it.
The app works without any AI provider.

The AI layer (`src/app/services/ai/`) talks to OpenAI-compatible providers (`ollama`, `mistral`,
`groq`) tried in `AI_PROVIDER_CHAIN` order, with automatic fallback on quota, rate limit or
outage. It is off by default (`AI_ENABLED=false`); see the `AI_*` block of `.env.example`.
Compare providers with real API calls (raw answers written to `ai_benchmark_out/`):

```bash
python -m src.app.cli ai-benchmark --chain mistral --destinations 3 --locales fr --runs 1
```

Pre-generate the AI content once, review it, and share it as JSON files
(`src/app/data/ai_content/<kind>.<locale>.json`) that any database can load without an API key.
Kinds: `checklist` (per destination, mobility type and language), `guide` and `tips` (per
destination and language). The guide and tips routes only read stored content, they never call
the AI:

- `GET /destinations/{id}/guide?locale=`: curated sections (French seed) completed by the stored
  AI guide; another language is served only when its AI guide is stored, otherwise French.
  `source` is `curated`, `mixed` or `ai`; emergency contacts and apps always come from the seed.
- `GET /destinations/{id}/tips?locale=`: saving and cultural tips (empty lists when none stored).
- `GET /mobilities/{id}/daily-tip`: one tip per day, the same for the whole day.

Without `?locale=`, the guide and tips use the profile language, then French (the browser
language is ignored); the daily tip also looks at `Accept-Language`.

```bash
# List the missing content, then generate it (real API calls)
python -m src.app.cli ai-pregenerate --dry-run
python -m src.app.cli ai-pregenerate --kinds checklist --locales fr --destination "Lisbonne,Portugal" --max 4 --chain mistral
python -m src.app.cli ai-pregenerate --kinds guide,tips --locales en-GB,fr,es --chain mistral --concurrency 3

# Export the stored content, then load it into another database
python -m src.app.cli ai-export
python -m src.app.cli ai-import --keep-existing
```

## Tests

```bash
# Run tests (tests/db need PostgreSQL: `make services`; they are skipped otherwise)
pytest

# With coverage
pytest --cov=src --cov-report=html
```

## Linting

```bash
# Check code
ruff check .

# Format code
ruff format .
```

## API Docs

Once the server is running:
- Swagger UI: http://localhost:8080/docs

## Team

- **Code Owner**: @Nathcaa
