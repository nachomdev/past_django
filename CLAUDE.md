# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

A personal Django 4.2 site (deployed at basurero.com.ar) hosting a collection of small, mostly client-side learning games and tools, served by a single app, `pastapp`. UI text and many identifiers are in Spanish.

## Commands

The virtualenvs live one level up, outside this repo. Use `../venv311` (Python 3.11, same as the server; needed by the `mcp` SDK). `../venv` is the old Python 3.9 one and can't import the MCP server. On Windows:

```bash
../venv311/Scripts/python manage.py runserver                     # Django only
../venv311/Scripts/python -m uvicorn past_django.asgi:application --port 8011   # Django + MCP (what production should run)
```

Set `MCP_BASE_URL` (public origin, e.g. `http://127.0.0.1:8011` locally) when running the ASGI app; it defaults to `https://basurero.com.ar`.

- Apply migrations: `python manage.py migrate`
- Create migration after model changes: `python manage.py makemigrations pastapp`
- Load verb data: `python manage.py loaddata pastapp_data_utf8.json` (`pastapp_data_linux.json` is the same data dumped on the server)
- Tests: `python manage.py test pastapp` (single test: `python manage.py test pastapp.tests.SomeTestCase.test_method`). `pastapp/tests.py` covers the Vivir app, `pastapp/tests_mcp.py` the MCP server (services, consent view, and a full OAuth + tools flow against the ASGI app with Starlette's TestClient). Tests override `STORAGES` because the manifest static storage fails without `collectstatic`.
- Production static files: `python manage.py collectstatic` (writes to `/var/www/basurero.com.ar/static/`).

`STORAGES` uses `ManifestStaticFilesStorage`, so with `DEBUG = False` any `{% static %}` reference to a file not yet collected raises an error — run `collectstatic` after adding or renaming static files.

## Architecture

Everything lives in `pastapp`: one `views.py`, one `urls.py`, and per-feature template + JS + CSS triples under `templates/pastapp/`, `static/pastapp/js/`, `static/pastapp/css/`. Templates are standalone pages (no base template / `{% extends %}`); third-party libs (Bootstrap, SweetAlert2, Chart.js, d3, topojson) come from CDNs.

Features and where their data lives:

- **Past-tense verb Wordle** (`/past` → `pasto.html` + `wordle.js`): verbs come from the `Verb` model, serialized by `get_verbs_json()` into the template as `verbos_json` with Spanish keys (`infinitivo`, `pasado`, `espa`) — the JS depends on those keys, not the model field names. If the DB is empty it falls back to a hardcoded list. Each guess is POSTed to `/save_attempt` and stored as `PlayLog`.
- **Dictations** (`/dictation...`): content is the hardcoded `DICTATIONS` list in `views.py` (not the DB). Adding a dictation = appending a dict with `id`, `title`, `text`, `hard_words`.
- **Push-up tracker "flexiones"** (`/flexiones`): the only feature using Django auth (custom login/signup views, not `django.contrib.auth.views`). The page is a shell; `flexiones.js` drives it through JSON endpoints under `/flexiones/api/` backed by `PushUpLog` / `PushUpGoal`. The client sends its local date (`YYYY-MM-DD`) so totals follow the user's day, not server UTC.
- **Vivir** (`/vivir`): workout routine (from a PDF plan) with tabs Inicio (Día / Semana / Mes views with arrows: sessions, meals, water, estimated kcal balance; a floating + button adds training, a meal or water; tapping a day opens it), Entrenamiento (day navigation, per-day routine choice, item add/remove, per-item log of sets/reps/kg or minutes/km/rpm, steps for walks), Comidas (meal search over `VIVIR_FOODS` + the user's own `VivirFood`, portions, water) and Pesos (body-weight log). Reuses the flexiones login (`flexiones_login` honors `?next=` and shows the "Vivir" brand when next is `/vivir`). Content is hardcoded in `views.py`: `VIVIR_EXERCISES` (catalog; `met` + `minutes` give kcal = (MET - 1) x 3.5 x kg / 200 x min (resting MET is already in the base burn; an item may carry a manual `kcal` that overrides it), kg = latest body weight on or before that date, default 70; `mode` = reps / cardio / free decides what the item logs; optional `heavy` = {kg, met} raises the MET when the heaviest set reaches that kg, `met_for_load` / `metForLoad`), `VIVIR_ROUTINES` (items reference catalog names; no cycles or week-based variants; includes the quick "100/200 flexiones" routines), plus the user's own `VivirRoutine` (key `u<id>`, created from the routine picker with catalog exercises; `vivir_routine_for` resolves fixed or own keys, and deleting one materializes the items of days that used it, which then show "Rutina borrada"), `VIVIR_WEEK_PLAN` (suggested routine per weekday) and `VIVIR_FOODS` (kcal per portion). User data: `VivirPlan` (profile: sex/birth year/height for the daily base burn: Mifflin-St Jeor x 1.2, else 26 kcal/kg), `VivirSession` (per date: done, minutes, `routine` key or blank = suggested, `items` JSON or null = routine defaults — logged sets live inside these items as `set_list` [{reps, kg}] (older items may have flat `sets`/`reps`/`kg`), cardio as km/rpm (walks log `steps` instead of rpm), and `per_rep` scales minutes with total reps; non-reps items saved from the editor carry `done: true` so minutes-only items count as logged — and water), `VivirExercise` / `VivirFood` (user's own catalog entries; a meal whose name isn't in `VIVIR_FOODS` is upserted into `VivirFood`), `VivirMeal` (kcal stored as total = per-portion x portions), `VivirBodyWeight` (one per date; re-posting a date replaces it). `vivir.js` resolves routines/items/kcal client-side and talks to `/vivir/api/` (`data` = profile/weights/own catalogs/last loads — `last` per exercise plus `recent` (up to 3, newest first) so the editor pre-fills the last load before the viewed day, `week` (`?span=month` for a month) and `day` = per-range data); same local-date convention as flexiones.
- **Vivir MCP server** (`pastapp/vivir_mcp/`): remote MCP server for claude.ai custom connectors, built on the official `mcp` SDK (v2, where FastMCP is renamed `MCPServer`). `past_django/asgi.py` dispatches `/mcp`, `/authorize`, `/token`, `/register`, `/revoke` and `/.well-known/oauth-*` to the MCP Starlette app and everything else to Django (wrapped in `ASGIStaticFilesHandler` when DEBUG, like runserver). `server.py`: tools `log_workout`, `log_meal`, `update_meal` (fix a logged meal by id: description, kcal per portion, protein, portions, type, date), `log_weight`, `get_day`, `get_range` (Spanish params like `fecha`, `desde`, `hasta`), Streamable HTTP stateless + JSON responses, Host/Origin checks from `ALLOWED_HOSTS` + `MCP_BASE_URL`. `services.py`: plain-Django logic, a Python port of vivir.js's routine/kcal rules (keep them in sync). `oauth.py`: own OAuth 2.1 authorization server (dynamic client registration, PKCE, 1 h access + 90-day rotating refresh tokens, scope `vivir`, tokens bound to `MCP_BASE_URL/mcp`) storing `McpClient` / `McpAuthCode` / `McpToken` (sha256 hashes only). `/authorize` redirects to the Django view `vivir_mcp_authorize` (`/vivir/mcp/autorizar`, login + "Permitir/Cancelar"), which receives the request signed with `django.core.signing` and issues the code. `common.py` has no SDK imports so views can use it. Every access goes to `McpAccessLog` (registration, authorize, consent/denied, token/refresh/revoke, each tool call with args/result/IP/duration, and rejected 401/403/421 requests) and to the `pastapp.mcp` logger; browse it in the Django admin. "Today" in tools uses `VIVIR_TIME_ZONE` (Buenos Aires).
- **Geografía** (`/geografia`): the view reads the TopoJSON files in `static/pastapp/maps/` and inlines them into the template.
- **Francés, English, Chino**: purely client-side; all content/logic is in the JS file (or inline in `chino.html`).

JSON POST endpoints are `@csrf_exempt` and parse `request.body` with `json.loads`; follow that pattern for new endpoints called from `fetch`.

### Desafio do Torcedor (`torcedor` app)

Minimal backend for an Android app for Brasileirão fans (applicationId `ar.com.basurero.torcedor`); the app must keep working if this backend is down. Everything lives under `/torcedor/` except `/app-ads.txt` (root). Settings are in the `TORCEDOR` dict, `TORCEDOR_DATA_DIR` and a named `torcedor` cache (file-based, shared by the gunicorn workers; the `default` cache is untouched).

- `GET /torcedor/config.json`: served from the versioned file `torcedor/config/torcedor.json` (clubs with slug/name/QID/colors/Google News query, feature flags, `min_app_version`, games, ranking `min_plays`, AdMob pub id). Keys starting with `_` are not served. Edit the file, not the DB.
- `POST /torcedor/api/result` `{install_id, date, game, club, solved, attempts}`: stores only `sha256("torcedor:" + install_id)` in `ResultSubmission` (unique per install/date/game, purged after 14 days by `update_squads`), accepts dates within ±1 day of today in `America/Sao_Paulo`, rate-limited per IP (`CF-Connecting-IP`, then `X-Forwarded-For`) and per install, and increments `DailyClubStat` with `F()`. `attempts_sum` counts solved plays only (average = attempts_sum / solved).
- `GET /torcedor/api/ranking?date=&game=`: per club plays, `solved_pct`, `avg_attempts`, hiding clubs under `min_plays`; cached 5 min.
- `/torcedor/privacidade`, `/torcedor/termos`: pt-BR legal pages (standalone templates).
- `manage.py update_squads`: builds `squads.json` from pt.wikipedia "Elenco atual" templates (`torcedor/ptwiki.py`: article title from the club QID's ptwiki sitelink, then the inline `{{Elenco atual de futebol}}`, the club's own `{{Elenco ...}}` templates, or a template search validated by the club article title; picks valid size > freshest "Última atualização" > biggest) and enriches players via Wikidata (birth date, nationality, photo, sitelinks). `torcedor/squads.py` has the sanity check (18–45 players, ≤30% drop vs previous; a failing club keeps its previous data), the merge and the atomic write (tmp + `os.replace`). Production writes to `STATIC_ROOT/torcedor/squads.json` (nginx serves `/static/torcedor/squads.json`); locally `var/torcedor/` (gitignored), served by `/torcedor/squads.json`. Scheduled weekly by `deploy/systemd/torcedor-squads.{service,timer}` (not installed automatically).
- Tests: `python manage.py test torcedor` (network calls are mocked).

Some views (`index_past`, `pastest`, `juan`, `azar`) are not routed and reference templates that no longer exist. `pastapp/refactor_wordle.py` is a one-off script that extracted the Wordle CSS/JS out of old templates; it is not part of the app.

## Deployment notes

`settings.py` is used as-is in production (`DEBUG = True`, SQLite, hardcoded `SECRET_KEY` and `ALLOWED_HOSTS`). `nohup.out` shows the server has been run with `runserver 0.0.0.0:8443` (Python 3.11). Production now runs gunicorn under systemd (`/etc/systemd/system/gunicorn.service`, project in `/var/www/past_django`, unix socket `gunicorn.sock` behind nginx). The MCP server needs gunicorn to serve the ASGI app: `-k uvicorn_worker.UvicornWorker past_django.asgi:application` instead of `past_django.wsgi:application`, plus `Environment=MCP_BASE_URL=https://basurero.com.ar` (venv must be Python 3.10+; `pip install -r requirements.txt`, `migrate`). claude.ai only connects over HTTPS; the connector URL is `https://basurero.com.ar/mcp`. `db.sqlite3` is gitignored.
