# Deployment (Docker Compose)

## 1. What this deploys

A single-container-pair deployment behind one origin:

- **backend** image (python:3.11-slim) runs `python -m backend.main` (uvicorn host
  server) on internal port 8000. The game engine is spawned as a subprocess of the
  same interpreter (`python -m engine.main`), so both packages ship in this image.
- **caddy** image (frontend.Dockerfile: node builds the Vite SPA into `dist/`,
  caddy:2-alpine serves it) publishes the only host port: `${DNT_EDGE_PORT:-8090}:80`.

Caddy serves the built static SPA and reverse-proxies `/sse`, `/inbound` and
`/health` to the backend. WHY: the frontend uses same-origin relative URLs and the
backend has no CORS configured; serving both under one origin (spec
`docs/mvp/frontend-web.md` sec 9.2, prod option A) means no CORS is needed. TLS is
not handled here -- plain HTTP on :80 inside the compose network; terminate TLS on
whatever fronts the container.

## 2. Prerequisites

docker, docker compose v2 (plugin), make, curl (used by `make status`/`smoke`).
Nothing else needs to be installed on the host.

## 3. Configuration

```
cp docker/.env.example docker/.env
```

| Variable             | Default            | Purpose                                                        |
|----------------------|--------------------|----------------------------------------------------------------|
| DNT_EDGE_PORT        | 8090               | Host port published for the edge (8080 is occupied on the dev machine). |
| OPENROUTER_BASE_URL  | (empty)            | OpenAI-compatible base URL for the LLM adapter.                |
| OPENROUTER_API_KEY   | (empty)            | OpenRouter API key.                                            |
| LLM_MODEL            | (empty)            | Model slug passed to the LLM adapter.                          |

Honesty note: the LLM variables are optional at boot -- compose passes them
through with `${VAR:-}` defaults and the backend starts fine without them; they
are required at runtime for LLM turns to actually work.

`.env` is gitignored (never commit it). The EDGE default 8090 must match what you
pass to the make targets: if you set `DNT_EDGE_PORT=8091`, run
`EDGE=8091 make -C docker status` / `EDGE=8091 make -C docker smoke` (the Makefile's
`EDGE ?= 8090` variable is independent of the compose `.env`).

## 4. Commands

All targets run from the repo root as `make -C docker <target>`. `.env` is picked
up automatically when it exists (Makefile adds `--env-file .env`).

| Target     | What it does                                                          |
|------------|-----------------------------------------------------------------------|
| start      | `docker compose up -d --build --wait` -- builds both images, waits for the backend healthcheck. |
| stop       | `docker compose stop` -- stops containers, keeps everything.          |
| tear-down  | `docker compose down --remove-orphans` -- removes containers and networks, PRESERVES the named volume `dnt-data` (game data survives). |
| wipe       | `docker compose down --remove-orphans --volumes` -- tear-down PLUS removes the `dnt-data` volume: ALL game state is destroyed. |
| status     | `compose ps` + curl `/health` on the edge port (warns if backend not reachable). |
| smoke      | Runs the smoke checks from section 5.                                 |
| logs       | `compose logs -f --tail 100` for both services.                       |

Data persistence: the named volume `dnt-data` (mounted at `/data` in the backend;
holds `DNT_DATA_DIR`, `DNT_EVENT_ROOT=/data/dnt-data/rooms`, and
`DNT_CHECKPOINT_DB=/data/dnt-checkpoints.db`) survives `tear-down`. To wipe it:
`make -C docker wipe`.

## 5. Smoke test

`make -C docker smoke` (or `EDGE=<port> make -C docker smoke`) checks, all against
the published edge port:

1. `GET /health` JSON contains `"status": "ok"` -> `health: PASS`
2. `GET /` (index HTML) contains `<div id="root"` -> `index: PASS`
3. `GET /sse/smoke-test` with `--max-time 3`: curl exit 28 (timeout = stream stayed
   open) -> `sse: PASS`; exit 7 -> `sse: FAIL (connection refused)`; anything else
   -> `sse: inconclusive`

Expected output on success:

`== DNT smoke (edge :8090) ==` then `health: PASS`, `index: PASS`,
`sse: PASS (stream stayed open)`.

## 6. Architecture sketch

```
browser
  |
  v
caddy edge :8090 (host) -> :80 (container)
  |-- static SPA: /srv  (built from frontend/web, Vite)
  |-- handle /sse/*     -> reverse_proxy backend:8000 (flush_interval -1)
  |-- handle /inbound   -> reverse_proxy backend:8000
  |-- handle /health    -> reverse_proxy backend:8000
  |-- handle *          -> try_files /index.html, file_server
                          |
                          v
                  backend :8000 (python -m backend.main)
                          |
                          v
                  engine subprocess (python -m engine.main)
                          |
                          v
                  volume dnt-data -> /data (rooms, checkpoint db)
```

## 7. Troubleshooting

- Port 8090 busy (or taken): change `DNT_EDGE_PORT` in `docker/.env` and remember
  to pass `EDGE=<newport>` to `make status` / `make smoke`.
- Backend unhealthy / never becomes ready: `make -C docker logs`. The compose
  healthcheck probes `http://localhost:8000/health` inside the container every
  10s with a 20s start period; caddy will not start until it is healthy.
- SSE not streaming (frames arrive batched/delayed): the Caddyfile sets
  `flush_interval -1` on `/sse/*` specifically to disable response buffering. If
  you edit the Caddyfile, keep that -- SSE frames are `data: <json>\n\n` and must
  not be coalesced.
- Frontend code changed but the site looks the same: `make -C docker start`
  rebuilds the images (`--build`), including the SPA in the caddy image.