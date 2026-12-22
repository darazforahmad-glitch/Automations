# Post Scheduler

[![CI](https://github.com/darazforahmad-glitch/Automations/actions/workflows/ci.yml/badge.svg)](https://github.com/darazforahmad-glitch/Automations/actions/workflows/ci.yml)

Schedules daily posts to LinkedIn and X. Django REST backend, Celery scheduler,
Next.js frontend.

Currently runs in **dry-run mode** — the scheduler is fully live, but publishes
are written to the log instead of the platforms. Nothing can reach a real
account until you connect OAuth and flip `DRY_RUN_PUBLISHING=False`.

## Layout

```
backend/            Django + DRF + Celery
  config/           settings, celery app, urls
  core/             token encryption, shared models, health check
  accounts/         SocialAccount, OAuth flows, token lifecycle
  posts/            Post, Publication, scheduler tasks, API
  publishing/       per-platform publishers (+ dry-run)
frontend/           Next.js 16 app (queue, composer, accounts)
docker-compose.yml  postgres, redis, web, worker, beat
```

## Running it

Start Postgres and Redis:

```bash
docker compose up -d db redis
```

Backend (first run):

```bash
cd backend && cp .env.example .env
```

Two keys are required — generate both and paste them into `.env`:

```bash
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

`DJANGO_DEBUG` defaults to **False**. The copied `.env` sets it to `True` for
local development — never do that on a deployed instance.

Then:

```bash
cd backend && .venv/bin/python manage.py migrate && .venv/bin/python manage.py seed_demo
```

Three processes, three terminals:

```bash
cd backend && .venv/bin/python manage.py runserver 8080
```

```bash
cd backend && .venv/bin/celery -A config worker --loglevel=info
```

```bash
cd backend && .venv/bin/celery -A config beat --loglevel=info --scheduler django_celery_beat.schedulers:DatabaseScheduler
```

Frontend:

```bash
cd frontend && npm run dev
```

The UI is at `http://localhost:3000`, the API at `http://localhost:8080`, Django
admin at `http://localhost:8080/admin/`. The seed command creates `demo` /
`demo12345`.

> Ports: this project uses **8080**, not 8000 — port 8000 is already taken on
> this machine.

## Deploying

```bash
docker compose up -d
```

That is the whole deployment: Postgres, Redis, gunicorn, one worker, one beat.
The image runs gunicorn as a non-root user with static files baked in and
served by WhiteNoise, so no nginx is required in front. Migrations run once via
the entrypoint on the `web` container only, so worker and beat cannot race them.

`docker-compose.yml` pins `DJANGO_DEBUG=False`, overriding `backend/.env` —
the deployment must not depend on how your local env file happens to be set.
If you put a TLS-terminating proxy in front, set `DJANGO_BEHIND_TLS=True` to
turn on the SSL redirect and secure cookies.

Note the compose file does **not** bind-mount the source, so code changes need
`docker compose build`. For development, run the dev server and Celery on the
host and use `docker compose up -d db redis` for infrastructure only.

## CI

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every push and
pull request:

| Job | What it checks |
|---|---|
| Backend | missing migrations, `check --deploy` (warnings fail), 20 tests against real Postgres + Redis |
| Frontend | `tsc --noEmit`, ESLint, production build |
| Docker | the backend image still builds |

The deploy check treats warnings as errors, so weakening the production
settings breaks the build instead of being discovered in production. Tests run
against real Postgres because the scheduler relies on
`select_for_update(skip_locked=True)`, which SQLite cannot express.

## How the scheduling works

A `Publication` row *is* the schedule. Celery Beat ticks every minute and runs
`dispatch_due_publications`, which claims due rows with
`select_for_update(skip_locked=True)` and hands each to a worker.

This is deliberately not `apply_async(eta=...)`. An ETA task lives in the broker,
so a Redis restart or a purged queue silently discards every future post. Here
the database is the source of truth and Celery only ever carries "publish row N,
now" — downtime makes posts late, not lost, and a retry is a status change
rather than a message that has to survive.

State machine:

```
draft → queued → claimed → publishing → published
                    ↓           ↓
                 skipped      failed → (retry) → queued
```

Guarantees worth knowing about:

- **No double posts.** `remote_id` is written before the status flips to
  published. If an attempt reaches the platform but crashes, the retry sees the
  id and reconciles instead of resending.
- **No posts at the wrong time.** Anything more than `DISPATCH_GRACE_PERIOD_MINUTES`
  late is marked `skipped`. A "good morning" post firing at 3am after an outage
  is worse than no post.
- **Independent platforms.** A LinkedIn failure never blocks the X copy.
- **Crash recovery.** Abandoned `claimed` rows are re-queued. Rows stuck in
  `publishing` are reported but never auto-retried, since they may already have
  posted.

## Connecting the platforms

Both are off until you register a developer app and fill in `.env`.

**X** — [developer.x.com](https://developer.x.com). Create a Web App
(confidential client). Scopes: `tweet.read tweet.write users.read offline.access`.
Callback: `http://localhost:8080/api/v1/accounts/x/callback/`.
`offline.access` is what yields a refresh token, so the connection renews itself
indefinitely. Note X rotates the refresh token on every use — the code saves the
new one under a row lock, which is why two concurrent publishes can't invalidate
each other's token.

**LinkedIn** — [developer.linkedin.com](https://developer.linkedin.com). Add both
"Sign In with LinkedIn using OpenID Connect" and "Share on LinkedIn" products
(self-serve, no review needed for posting to your own profile). Scopes:
`openid profile w_member_social`. Callback:
`http://localhost:8080/api/v1/accounts/linkedin/callback/`.

⚠️ **LinkedIn's 60-day trap.** Unless your app is approved for the Marketing
Developer Platform, LinkedIn issues a ~60 day access token and **no refresh
token**. There is no way to renew it programmatically — you must reconnect by
hand. The daily `warn_about_expiring_tokens` task logs a warning starting
`TOKEN_EXPIRY_WARNING_DAYS` out, and the Accounts page shows "expiring". Without
that, the automation would simply stop two months in with no error.

### Going live

1. Fill in the client IDs/secrets in `.env`.
2. Connect both accounts from the Accounts page.
3. Set `DRY_RUN_PUBLISHING=False` and restart the worker.

## Notifications

Two failure modes here are silent by nature: a LinkedIn token expiring with no
refresh path, and a publication stranded mid-publish. Both are detected — the
point of this module is that the detection actually reaches you.

Alerts fire on an expiring token that cannot refresh itself, a publication
stuck in `publishing`, and a post that failed permanently.

The default channel is `console`, which writes to the log and therefore reaches
nobody. **Set a real one.** `ntfy` is the least work — pick an unguessable
topic, install the app, subscribe to the same topic:

```bash
NOTIFY_CHANNELS=ntfy
NTFY_TOPIC=some-unguessable-topic-name
```

`telegram` and `email` are also available (see [.env.example](backend/.env.example)).
Prove it works before you depend on it:

```bash
cd backend && .venv/bin/python manage.py test_notification
```

Repeats of the same condition are throttled for `NOTIFY_THROTTLE_SECONDS`
(20h), so the daily expiry check nags once a day rather than on every run.
Escalating urgency still gets through, because the throttle key includes the
day count. Delivery failures are logged and swallowed — a broken webhook must
never take down a publish task.

## Operational notes

- **Run exactly one `celery beat`.** Two schedulers dispatch every post twice.
  The compose file pins `replicas: 1`.
- **Tokens are encrypted at rest** with Fernet (`FERNET_KEY`). Rotating that key
  makes stored tokens unreadable and forces a reconnect. It is never exposed
  through the API or the admin.
- **Times are stored in UTC.** Posting slots are defined in the user's local
  timezone and converted per day, so a DST change moves the UTC instant rather
  than the "09:15" you asked for.
- **Write quotas are tight.** X's free tier allows roughly 500 posts/month and
  ~17 per 24h per user — fine for a couple of posts a day, but worth checking
  against current limits, which change often.

## Tests

```bash
cd backend && .venv/bin/python manage.py test
```

20 tests cover the scheduling loop against the dry-run publisher: dispatch and
claiming, batch limits, duplicate protection, retry backoff and give-up,
re-auth flagging, stale skipping, crash recovery, timezone slot maths, and the
audit trail.

## Not built yet

- AI drafting from the topic bank (the `Topic` model and the `approved` gate are
  in place for it)
- Image/media uploads
- X threads
- Engagement metrics
