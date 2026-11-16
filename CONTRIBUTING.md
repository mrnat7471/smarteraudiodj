# Contributing to SMARTERaudiodj

Thanks for helping. Bug reports, ideas and pull requests are all welcome.

## Reporting a bug

Open an issue with:

- what you expected and what happened instead;
- steps to reproduce, and the relevant part of `docker compose logs <service>`;
- your versions: SMARTERaudiodj commit, AzuraCast version, host OS/architecture.

Never paste API keys, `.env` contents or listener data into an issue. Security problems go privately: see [SECURITY.md](SECURITY.md).

## Development setup

Follow the README's Quick start, then work in a branch:

```bash
git checkout -b my-change
```

The backend, workers and engine images contain the source, so rebuild after changing them:

```bash
docker compose build backend celery_worker celery_beat   # backend changes
docker compose build liquidsoap mixpreview                # liquidsoap/ changes
docker compose up -d
```

## Tests

Every change should keep these green, and new behaviour should come with tests.

```bash
# Backend (uses a MySQL test database, so run as the MySQL root user)
docker compose run --rm --no-deps backend sh -c \
  'MYSQL_USER=root MYSQL_PASSWORD="$MYSQL_ROOT_PASSWORD" python manage.py test'

# Transitions: renders real audio through Liquidsoap and measures it
./scripts/test-transitions.sh

# Frontend type check and build
cd frontend && npm ci && npm run build
```

Changing models? Add the migration (`python manage.py makemigrations`) and commit it.

## Guidelines

- **Timing lives in one place.** Transition timings are planned in `backend/playout/transitions.py` (integer milliseconds, pure functions) and only executed by `liquidsoap/transitions.liq`. Change the plan there, and add a render scenario in `liquidsoap/tests/render_transitions.py` for any new mix shape.
- **Business logic in services.** Views and Celery tasks orchestrate; logic goes in each app's `services.py` (or a focused module).
- **Never break the stream.** Anything the engine depends on must fail safe: skip an item rather than hand the engine something it cannot play.
- **Paid APIs.** Anything that calls OpenAI or ElevenLabs must respect the monthly budget (`ai_providers/budget.py`) and be mocked in tests.
- Keep pull requests focused, and describe what you tested.

## Licence

By contributing you agree that your contributions are licensed under the [GNU AGPL-3.0](LICENSE), the project's licence.
