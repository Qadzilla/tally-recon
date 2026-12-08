# Deploying the demo

The hosted demo is two pieces:

- **API**: the FastAPI app (`/v1`) in a container. At startup it builds a demo workspace
  from the sandbox fixture bundled in the Python package plus synthetic books (seed 1,
  medium), reconciles it, and serves it. It runs **read-only** (review decisions return
  403) with the **offline** AI provider. It needs no secrets and makes no outbound calls:
  it never contacts Rho or Anthropic.
- **Dashboard**: the Next.js app in `web/`, pointed at the API by `NEXT_PUBLIC_TALLY_API`.
  That variable is compiled into the browser bundle, so it must only ever hold a public URL.

Nothing in either piece needs a Rho token or an Anthropic key. Do not add one to a hosted
demo: the demo is meant to show sandbox and synthetic data only.

## Status

The configuration is complete, but the demo is **not deployed**: neither the Vercel CLI nor
the Railway CLI was signed in on the machine that built this release. The steps below are
what remains. They need an account on each service (both have free tiers; check current
pricing before you start).

What has been checked, and how:

| Check | How | Result |
| --- | --- | --- |
| The container's start command serves a read-only, offline demo | The Dockerfile's install (`uv sync --locked --no-dev --no-editable`) was replayed in an empty directory and its exact `CMD` started with an empty environment; `/v1/health`, `/v1/reconciliation`, `POST /v1/ask` and `POST /v1/review/{id}/accept` were called | 200, 200, 200 and 403 `read_only` |
| The Docker image builds and answers `/v1/health` | The `docker` CI job (`.github/workflows/ci.yml`) | See the CI run linked from the README |
| `app_from_env` builds a read-only demo | `python/tests/api/test_api.py::test_app_from_env_builds_a_read_only_demo` | Part of the test suite |
| The dashboard builds for production | `pnpm build` in CI, and the Playwright suite runs against `next start` | Part of CI |

Docker was not available on the build machine, so the image itself is only built in CI.

## API on Railway

`railway.json` at the repository root tells Railway to build the `Dockerfile` and to use
`/v1/health` as the health check.

1. Install the CLI and sign in: `npm i -g @railway/cli`, then `railway login`.
2. From the repository root: `railway init` (new project), then `railway up`.
3. In the service's settings, generate a public domain (Networking, Generate Domain).
   Railway sets `PORT`; the container listens on it.
4. Once the dashboard has a URL (next section), set the allowed origin and redeploy:
   `railway variables --set TALLY_CORS_ORIGINS=https://<your-dashboard>.vercel.app`.

The image already sets `TALLY_DEMO=1`, `TALLY_READ_ONLY=1` and `TALLY_AI=offline`. Leave
them as they are for a public demo.

Any host that runs a Dockerfile works the same way (Fly.io, Render, Cloud Run): build the
image, route traffic to `$PORT` (default 8000), health check `/v1/health`.

Locally:

```bash
docker build -t tally-api .
docker run --rm -p 8000:8000 -e TALLY_CORS_ORIGINS=http://localhost:3000 tally-api
```

## Dashboard on Vercel

`web/vercel.json` sets the framework, the pnpm install and build commands, and a few
security headers.

1. Install the CLI and sign in: `npm i -g vercel`, then `vercel login`.
2. From `web/`: `vercel link` (create a project; the root directory is `web`).
3. Set the API URL for production builds:
   `vercel env add NEXT_PUBLIC_TALLY_API production`, and enter the Railway URL from the
   previous section (for example `https://tally-api-production.up.railway.app`).
4. Deploy: `vercel deploy --prod`.
5. Add the dashboard's URL to `TALLY_CORS_ORIGINS` on the API (step 4 above). Preview
   deployments get their own URLs; add those too if you want previews to reach the API.

The project needs Node 22 (`.nvmrc` at the repository root, `engines` in `web/package.json`). Set it under
Project Settings, Node.js Version, if Vercel does not pick it up.

## Running both locally, as deployed

```bash
uv --project python run tally --dir "$(mktemp -d)" serve --demo --read-only --port 8000 --cors http://localhost:3000
```

(`--demo` writes the demo workspace and its `books/` into `--dir`; a temporary directory
keeps them out of the repository.)

```bash
cd web && NEXT_PUBLIC_TALLY_API=http://localhost:8000 pnpm build && pnpm start
```

## Limits of the hosted demo

- **State**: the demo workspace lives in a temporary directory inside the container and is
  rebuilt on every start. It is identical each time (fixed seed), so restarts lose nothing.
- **No rate limiting.** Every endpoint is a local, deterministic computation over a small
  dataset (the offline answerer makes no model calls), and `POST /v1/ask` caps questions at
  500 characters. If you switch a deployment to the Claude provider, put a rate limit in
  front of it first; this release has none.
- **No authentication.** The demo serves synthetic data only. Do not deploy the API over a
  workspace with real bank data without putting authentication in front of it.
- **Single process.** The API keeps a per-process cache and a write lock for decisions; run
  one worker per workspace. Read-only demos can scale out, since each replica builds the
  same workspace.
