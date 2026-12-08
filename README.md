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
make maintenance                                  # daily: expire contracts/invitations, GDPR purge, audit retention, deadline reminders, document expiry reminders
make reminders                                    # only the task deadline notifications (in-app + push)
make document-reminders                           # only the document expiry reminders (+ access log retention)
```

Every demo account uses the password printed by `make seed-roles-demo`. Password setup links and
invitation links are written to the API log (`[DEV] …`) until emails are sent through SES.
`MFA_ENCRYPTION_KEY` (Fernet key) is required in production.

Documents space (encrypted storage, R2 setup, key rotation, GDPR): see
[docs/documents-storage.md](docs/documents-storage.md).

## Parcours generation

A mobility's tasks are generated when it is created (`POST /api/v1/mobilities`), in the user's
language (`?locale=`, then the profile, then `fr`), with deadlines computed
from the departure date. The checklist comes from the first available source:

1. the AI checklist stored in the `ai_content` table for the destination, mobility type and language;
2. the AI, when `AI_ENABLED=true`, within `AI_SYNC_BUDGET_S` seconds (the result is stored);
3. `src/app/data/task_templates.json` (33 tasks in `en-GB`, `fr` and `es`).

Each task records its origin in `source`: `template`, `ai` or `custom` (added by the student, or
renamed: a new title makes it `custom`). Tasks created before this field have no origin.

AI tasks also carry `links`: official pages (`{label, url}`, label in the task language) taken
from `src/app/data/official_sources.json`. The AI never writes a link: the prompt lists the ids of
the sources that apply to the trip (every destination abroad, EU or non-EU destinations, the
destination country, sometimes a mobility type) and the AI may cite up to three ids per task;
unknown ids and ids of another destination are dropped. Other tasks answer `links: []`.
Some sources also name the document they lead to (`document_category`: passport and ID card →
`identity`, visas and travel authorisations → `visa_admin`, health cover → `insurance`). An AI
task takes the category of the first such source it cites, so the apps offer to add that
document from the task, as for the "Scanner …" template tasks.
Every URL of the library was checked on the date of `checked_on`: opened with a matching page
title, or, for sites that refuse automated checks, found at that exact address in a search index.
Check them again from time to time (real requests to the official sites, no AI involved):

```bash
python -m src.app.cli ai-check-links            # exit code 1 when a link is broken
python -m src.app.cli ai-check-links --only fr-passport --only gb-student-visa
```

`blocked` means the site refuses automated checks (403, 429...): open those links in a browser.

Generated tasks follow the content language. Each one keeps its origin in `content_ref`: a
template id (`template:<id>`), or the AI checklist it was built from with the item position and a
fingerprint of its title (`ai:<content id>:<index>:<fingerprint>`). When the tasks, the timeline
or the progress are read in another language, the title, the description and the source labels
are rewritten in that language; completion, deadlines and priorities stay. Templates switch
instantly. AI tasks point to the French checklist, so they switch to its stored translation;
when that translation is missing and the account is Premium, it is made within
`AI_SYNC_BUDGET_S` seconds (see below), otherwise the current text stays and the translation is
retried in the background. A task whose title or description was edited keeps its text.
Storing a French checklist again (pre-generation with `--force`, import) drops its translations,
and tasks built from the older version keep their text.

When the AI misses, the generation is retried in the background and later mobilities use it.
The app works without any AI provider.

The AI layer (`src/app/services/ai/`) talks to free OpenAI-compatible providers, tried in
`AI_PROVIDER_CHAIN` order with automatic fallback on quota, rate limit or outage: `groq` (free
API key, rate-limited) and `ollama` (local model, background only). It is off by default
(`AI_ENABLED=false`); see the `AI_*` block of `.env.example`. The local Qwen model thinks before
answering, so `AI_OLLAMA_EXTRA_BODY` raises its `max_tokens` to 32768.
Compare providers with real API calls (raw answers written to `ai_benchmark_out/`):

```bash
python -m src.app.cli ai-benchmark --chain groq,ollama --destinations 3 --locales fr --runs 1
```

Every AI content is written once in French, the reference, then translated by the AI into
British English and Spanish, so the three languages say exactly the same thing. A translation
is a row of `ai_content` whose `source_id` points to the French row; it keeps every non-text
field of the French content (task categories, priorities, deadlines, official sources, step
hours) and has exactly as many items (tasks, steps, tips). The translation request sends only
the texts to translate and the target language: no destination, no personal data. Content in
another language that is not linked to a French row (older independent generations) is never
served. Storing a French content again drops its translations.

Pre-generate the AI content once, review it, and share it as JSON files
(`src/app/data/ai_content/<kind>.<locale>.json`) that any database can load without an API key.
Kinds: `checklist` and `departure_plan` (per destination, mobility type and language), `guide`
and `tips` (per destination and language). The guide, tips and departure plan routes only read
stored content, they never call the AI:

- `GET /destinations/{id}/guide?locale=`: curated sections (French seed) completed by the stored
  AI guide; another language is served only when its AI guide is stored, otherwise French.
  `source` is `curated`, `mixed` or `ai`, and each section (and `keyStepsSource`) says whether it
  is `curated` or `ai`; emergency contacts and apps always come from the seed.
- `GET /destinations/{id}/tips?locale=`: saving and cultural tips (empty lists when none stored).
- `GET /mobilities/{id}/daily-tip`: one tip per day, the same for the whole day.
- `GET /mobilities/{id}/departure-plan?locale=` (Premium only, otherwise 403 `PREMIUM_REQUIRED`):
  the steps of the last 48 hours before departure (Jour J). `source` is `ai` when a plan is stored for the destination, mobility type and
  language, otherwise `template` (`src/app/data/departure_plan_templates.json`, 3 languages).
  The departure date has no time: the plan takes 12:00 (`departureAt`, sent as UTC and read as
  the local time of the departure day). `dueAt` is `departureAt` minus `hoursBeforeDeparture`,
  computed by the code; steps are sorted by `dueAt`. Each step has `checked`, ticked on any
  device. Step `id`s are stable between calls and between languages: they come from the
  English titles of the generic plan, and from the French titles of an AI plan.
- `PUT` / `DELETE /mobilities/{id}/departure-plan/checks/{stepId}` (Premium only): ticks or
  unticks a step, 204, both idempotent. Stored in `departure_step_checks`, deleted with the
  mobility, part of the RGPD export (`departure_checked_steps`).

Every route picks the language the same way: `?locale=`, then the profile language, then French.
The `Accept-Language` header is ignored.

AI content and the Jour J plan are Premium features (admin grant or school contract, see
`services/entitlements.py`). Without Premium (or without a token on the public guide and tips
routes), the guide, tips and daily tip routes answer as if no AI content were stored, and set `aiLocked: true` when
stored AI content was held back, so the clients can show a short Premium hint. `POST
/mobilities` only reads or generates the AI checklist for Premium accounts; others get the
templates, with no AI call and no background generation. A student who becomes Premium can call
`POST /mobilities/{id}/tasks/ai-upgrade` (Premium only): open `template` tasks are replaced by the
AI checklist, completed and `custom` tasks are kept. It answers `upgraded`, `unavailable` (no AI
checklist yet, nothing changed) or `nothing_to_replace` (no open template task, or AI tasks
already there).

`ai-pregenerate` first generates the missing French content (`generate` lines), then translates
it into the other requested languages (`translate` lines), even when `fr` is not requested. A
stored translation is skipped; one not linked to the French content is translated again.
`--force` regenerates the French content when `fr` is requested, and translates again. The
export marks translated files with `"translatedFrom": "fr"`; the import loads the French files
first, links each translation to its French content and keeps the French structure, and counts
as `untranslated` the files or items that are not a translation of it.

```bash
# List the missing content, then generate it (real API calls)
python -m src.app.cli ai-pregenerate --dry-run
python -m src.app.cli ai-pregenerate --kinds checklist --locales fr --destination "Lisbonne,Portugal" --max 4 --chain ollama
python -m src.app.cli ai-pregenerate --kinds guide,tips --locales en-GB,fr,es --chain ollama
python -m src.app.cli ai-pregenerate --kinds departure_plan --locales en-GB,fr,es --chain ollama

# Export the stored content, then load it into another database
python -m src.app.cli ai-export
python -m src.app.cli ai-import --keep-existing
```

## Budget

`GET /destinations/{id}/budget?lifestyle=` returns the monthly cost of living of a destination.
`standard` (the default) is the reference data as stored. `economy` and `comfort` apply the
per-category multipliers of `src/app/core/budget_lifestyle.py`, round each category to the
nearest euro and add them up. No AI is involved and the chosen lifestyle is not stored.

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
