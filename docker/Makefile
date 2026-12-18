# Dungeons & Talkies - docker helpers. Run from the docker/ directory
# (e.g. `make -C docker start` or `cd docker && make start`). ASCII only.

EDGE ?= 8090

# .env is optional (copy docker/.env.example to docker/.env to customise).
# When absent, compose falls back to the defaults baked into docker-compose.yml
# and the EDGE default above.
ENV_FILE := $(if $(wildcard .env),--env-file .env,)

.PHONY: start stop tear-down wipe status smoke logs

start:
	docker compose $(ENV_FILE) -f docker-compose.yml up -d --build --wait

stop:
	docker compose $(ENV_FILE) -f docker-compose.yml stop

# tear-down removes containers and networks but PRESERVES volumes (game data
# survives). The `wipe` target also removes the volume (destroys all game data).
tear-down:
	docker compose $(ENV_FILE) -f docker-compose.yml down --remove-orphans

# wipe also REMOVES the dnt-data volume -- all game state is destroyed.
wipe:
	docker compose $(ENV_FILE) -f docker-compose.yml down --remove-orphans --volumes

status:
	docker compose $(ENV_FILE) -f docker-compose.yml ps
	@curl -sf http://localhost:$(EDGE)/health || echo "backend not reachable"

smoke:
	@echo "== DNT smoke (edge :$(EDGE)) =="
	@curl -sf http://localhost:$(EDGE)/health | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"' && echo "health: PASS" || { echo "health: FAIL"; exit 1; }
	@curl -sf http://localhost:$(EDGE)/ | grep -q '<div id="root"' && echo "index: PASS" || { echo "index: FAIL"; exit 1; }
	@curl -sN --max-time 3 http://localhost:$(EDGE)/sse/smoke-test >/dev/null 2>&1; rc=$$?; if [ "$$rc" = "28" ]; then echo "sse: PASS (stream stayed open)"; elif [ "$$rc" = "7" ]; then echo "sse: FAIL (connection refused)"; else echo "sse: inconclusive (curl exit $$rc)"; fi

logs:
	docker compose $(ENV_FILE) -f docker-compose.yml logs -f --tail 100
