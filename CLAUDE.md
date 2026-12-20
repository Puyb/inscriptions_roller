# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Enduroller: a Django site for managing registrations ("inscriptions") for team-based endurance roller-skating races. Single Django app named `inscriptions` doubling as the project package (settings/urls/wsgi/asgi live inside `inscriptions/`, not in a separate project dir). French is the primary language of the domain model (field names, admin labels) and `fr` is the default `LANGUAGE_CODE`; `en` is also supported via `inscriptions/locale`.

Two audiences share one codebase:
- **Public site** (`views.py`, templates outside `templates/admin`): list races, register a team, pay, view participant lists/results, edit an existing registration.
- **Organizer backoffice** (`admin_course.py`, mounted at `/course/`): a heavily customized Django admin scoped to a single race, for validating registrations, entering payments, managing categories/results.
- There's also the superuser-only default Django admin (`admin_main.py`, mounted at `/admin/`) for cross-race/global objects (courses, challenges, logs).

## Stack versions

Django 5.2 LTS on Python 3.12 (Dockerfile), Channels 4 (`runworker mail`). `requirements.txt` lists **direct dependencies only**, pinned exactly (transitive ones are resolved by pip); the Dockerfile no longer swallows `pip install` failures. Two former third-party packages are vendored in `inscriptions/` because they were abandoned and broke on recent Python/Django: the `pinax-theme-bootstrap` templates/tags/context processor (`templates/account/*`, `_messages.html`, `templatetags/theme_tags.py`, `context_processors.theme`) and `django-bootstrap-form` / `django-form-admin` (`templatetags/bootstrap.py`, `formadmin_filters.py`, `templates/bootstrapform|formadmin`). `django-user-accounts` is kept (3.3.x). Stripe: `stripe.api_version = None` on purpose (keeps each account's default API version instead of the SDK-pinned one). Migration history: `docs/django-upgrade-plan.md`.

## Commands

### Setup / run (virtualenv)
```
pip install -r requirements.txt          # add requirements_dev.txt too for debug_toolbar/django-extensions
npm install && npm run build             # builds static/dist via webpack (static/webpack.config.js)
./manage.py migrate
./manage.py loaddata sites
./manage.py createsuperuser
./manage.py runserver
```

### Setup / run (docker)
```
docker-compose up
docker-compose exec django ./manage.py loaddata sites
docker-compose exec django ./manage.py createsuperuser
```
`docker-compose.yml` hardcodes dev credentials/env vars for the `django`, `bounce`, `db` (postgres) and `redis` services. Local overrides go in `docker-compose.override.yml` (see `.dist` template).

### Tests
Tests always run through docker-compose (real PostgreSQL + Redis — some model logic, e.g. `Challenge` fuzzy-matching, only works on Postgres, see Architecture notes below), never on the host directly:
```
scripts/test.sh                                            # unit/functional/integration suite (inscriptions/tests/)
scripts/test.sh inscriptions.tests.test_pricing             # a single test module/class/method
PYTHONWARNINGS=error::DeprecationWarning:inscriptions scripts/test.sh   # deprecations from our code as errors
scripts/test-e2e.sh                                          # Playwright e2e suite (e2e/), brings its own throwaway app+db up and tears it down after
```
Both scripts are thin wrappers around `docker-compose --profile test ...` (services `test`, `django-e2e`, `e2e` — gated behind the `test` compose profile so they never start on a plain `docker-compose up`). Test data is built with `inscriptions/factories.py` (factory_boy), not fixtures — the old `fixtures/course1.json` was removed after it silently bit-rotted out of sync with the model schema (a schema change stops `manage.py test` cold; a factory just fails loudly at the specific field that changed). The e2e stack seeds its own fixed `'e2e'` course via the `setup_e2e_data` management command.

Lint config is in `tox.ini` ([flake8] section) — max-line-length 100, complexity 10, E265/E501 ignored. There's no flake8/tox invocation wired up beyond that config; run `flake8` manually if needed.

### Frontend assets
```
npm run build     # one-off production build (webpack -p)
npm run watch     # rebuild on change
```

### Documentation (organizer docs)
The former django-wiki was replaced by static docs: Markdown in `docs/wiki/`, built by mkdocs (`mkdocs.yml`, `requirements_docs.txt`). The `Dockerfile` has a separate `docs` stage (python 3.12, mkdocs-material) whose output is copied to `/srv/documentation` and served by uwsgi under `/documentation` (see `docker-start.sh`). A doc change therefore ships with the next image build. Local preview: `pip install -r requirements_docs.txt && mkdocs serve`.

### Geocodage local (statistiques)
`Equipe.gerant_ville2` (carte, distances, pays/regions des stats) est resolu **hors-ligne** depuis le referentiel `CodePostal` (GeoNames, CC BY 4.0), jamais par une API externe. A charger apres un deploiement ou sur une base vide :
```
./manage.py import_codes_postaux                 # pays presents dans les equipes (+ FR) ; telecharge depuis download.geonames.org
./manage.py import_codes_postaux --fichier FR.zip --pays FR    # hors-ligne
```
Idempotent (remplace les pays importes). Spec et lots : `docs/stats-repair-plan.md`.

### Background workers
The app sends email through a Django Channels worker, not synchronously in the request:
```
./manage.py runworker mail       # consumes the "mail" channel (inscriptions/consumers.py, routing.py)
```
`docker-start.sh` runs this in a loop alongside the web process. `start-bounce.sh` is the entry point of the `bounce` compose service.

The `bounce-service/` directory is a separate Node service (IMAP + `bounce-handler` + `knex`/Postgres) that reads bounce notifications from the mailbox and writes them back to the same database (`Mail` model). It's deployed and run independently of the Django app.

### Settings selection
`DJANGO_SETTINGS_MODULE=inscriptions.settings` → `inscriptions/settings/__init__.py` loads `default.py`, then either `LOCAL_SETTINGS` env var (dotted module, e.g. `.docker`) or falls back to importing `.local` (copy `local.py.example` → `local.py` for a plain virtualenv setup). Env-driven settings (DB, email, Turnstile captcha keys, Mapquest key, etc.) live in `settings/docker.py`.

## Architecture notes

- **Data model** (`inscriptions/models.py`, ~1500 lines) centers on `Course` (a single race event) → `Categorie`, `Equipe` (a registered team) → `Equipier` (team member), `Paiement`/`PaiementRepartition` (payments, possibly split across teams/methods), `ExtraQuestion`/`ExtraQuestionChoice` (per-race custom signup questions), `Accreditation` (per-user, per-course backoffice roles), `TemplateMail`/`Mail` (outgoing email templates + sent-mail log with open tracking), `Challenge`/`ChallengeCategorie`/`ParticipationChallenge`/`EquipeChallenge`/`ParticipationEquipier` (a multi-race ranking computed across several `Course`s), `Tour` (per-lap race timing).
- **Course vs Edition**: `Course` is the yearly event (name, organiser, city, logo, url, payment settings, `active` = validated by a superuser; `Accreditation` hangs off it). `Edition` (the former `Course` table, ids kept) is one dated occurrence (dates, categories, teams, mails…, its own `active` = published, controlled by the organiser). Public/visible only if `course.active and edition.active`. Course-level fields are exposed read/write on `Edition` through properties (`COURSE_FIELDS`, saved with the edition). **Caution**: the FK on `Categorie`/`Equipe`/`ExtraQuestion`/`Transpondeur`/`TemplateMail`/`Mail` and `Challenge.courses` is still *named* `course` but points to an `Edition` (renaming it to `edition` was left for later: hundreds of references, silent in templates). `equipe.course` is an Edition, `equipe.course.course` the Course.
- **URL scoping**: URLs are `/<course_uid>/<edition_uid>/...`. The `edition` path converter (`urls.py`) matches the two segments; views keep the kwarg name `course_uid`, which now carries the key `"course/edition"` (`Edition.key`, `get_edition()`, `edition_lookup(key, prefix)` in `models.py`). The admin cookie `course_uid` holds the same key. `Edition.legacy_uid` keeps the old single-segment uid; `middleware.legacy_uid_middleware` redirects `/<legacy>/...` (301 GET, 308 otherwise; webhooks `ipn`, `stripe/webhook`, `helloasso/webhook` are rewritten internally, since Stripe does not follow redirects). Course uids may not be reserved words or legacy uids (`valide_uid_course`). The one-segment `/<course_uid>/` route (course page) must stay last in `urls.py`.
- **Historical split**: migrations 0097-0103; the manual grouping of the 76 legacy editions into 19 courses is `migrations/_course_mapping.py`.
- **Admin creation flows** (`/course/inscriptions/edition/add/`): without parameter it creates a new Course (+ first edition, `forms.CourseForm`); with `?course=<uid>` an edition of that course (`forms.EditionForm`, prefilled from the last edition, accredited users only). `/course/choose/` lists courses with nested editions.
- **Two independent `AdminSite` instances**, not one: `admin_main.site` (plain `django.contrib.admin.site`, mounted at `/admin/`, superuser-only) and `admin_course.site` (`CourseAdminSite`, mounted at `/course/`). The organizer picks a race first — `admin.course_setter` (`inscriptions/admin.py`) sets a `course_uid`/`course_id` cookie — and `CourseAdminSite`/`CourseFilteredObjectAdmin` (`admin_course.py`) then filter every queryset to that cookie's course and enforce access through `Accreditation` (unless `request.user.is_superuser`). Don't assume Django's normal per-model permission system alone controls what an organizer can see; check `getCourse()`/`CourseFilteredObjectAdmin` for the course-scoping layer on top of it.
- **Payments**: multiple methods are integrated directly in `views.py` — Paypal-style IPN (`ipn`), Stripe (`stripe_webhook`, `intent_paiement`, `get_intent`), HelloAsso (`helloasso_webhook`, `get_helloasso_token`). Payment amounts can be split across teams via `PaiementRepartition`.
- **Email is always async**: code should send mail by creating a `Mail`/dispatching to the `mail` channel (see `utils.send_mail`, `consumers.MailConsumer`), not by calling Django's `send_mail`/`EmailMessage` directly in a request. `middleware.tracking_middleware` marks a `Mail` as read via a `message_id` query param appended to links/the tracking pixel injected by `MailConsumer`.
- **New-user permission bootstrapping**: `receivers.py` (wired via `AppConfig.ready` in `apps.py`) auto-grants a fixed set of course-management permissions to every new `User` on `post_save` — if you add a new model organizers should manage, add its permissions there too.
- **Meet and Roll integration** (`inscriptions/meetnroll.py`, sister project `../meetnroll`): a button on the edition settings page (`CourseAdminSite.meetnroll`, POST `/course/meetnroll/`) creates/updates the edition's Meet and Roll course through its server-to-server API (`PUT /api/v1/integration/courses/<edition.key>`, idempotent, Bearer `INTEGRATION_API_KEY`) and stores the returned uid in `Edition.meetnroll_uid`. Calls only go enduroller → Meet and Roll. Inactive (no button, 404) unless `MEETNROLL_URL` and `INTEGRATION_API_KEY` are set. Spec: `docs/meetnroll-integration-plan.md`.
- **Challenges** are the one cross-course concept: a `Challenge` aggregates results from several `Course`s via `ChallengeCategorie`, recomputed by `Challenge.compute_challenge()` (triggered from the `admin_main.ChallengeAdmin` actions).
- Custom DB functions: `functions.py`'s `DayOfWeek`/`Hour` have both `as_sqlite`/`as_postgresql` implementations. `models.py`'s `Levenshtein`/`Unaccent`/`RegexpReplace`/`CompareNames` (used for the `Challenge` fuzzy name/participant matching) do **not** — they only work against PostgreSQL with the `unaccent`/`fuzzystrmatch` extensions enabled (see migrations `0022_unaccent`/`0023_fuzzystrmatch`), which is why tests always run through docker-compose against real Postgres rather than SQLite.
- `tools/` has raw SQL helpers (`recreate_sequences.sql`, `truncate.sql`) and `loaddata.sh` for working with production-like data dumps.
- **Tests** (`inscriptions/tests/`, one module per concern: `test_pricing.py`, `test_dossier.py`, `test_numbering.py`, `test_paiements.py`, `test_registration.py`, `test_payment_webhooks.py`, `test_challenges.py`) build data with `inscriptions/factories.py`, not fixtures. `inscriptions/tests/base.py`'s `BaseTestCase` redirects `MEDIA_ROOT` to a temp dir (`Equipe.save()` geocodes via the local `CodePostal` table, empty in tests) — inherit from it instead of `django.test.TestCase` whenever a test creates an `Equipe`/uploads a file. The e2e suite (`e2e/`, Playwright via `pytest-playwright`) drives the actual multi-page JS registration wizard (`inscriptions/static/form.js`) — the one place category-eligibility logic lives client-side only (a per-category JS snippet, `Categorie.validation`, evaluated in the browser; there's no server-side equivalent by design, see `views.form()`), so it's the only test layer that can exercise it.
