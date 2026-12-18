# Dungeons & Talkies - backend image.
# Runs the uvicorn host-server (`python -m backend.main`). The game engine is
# spawned as a subprocess of the SAME interpreter (`python -m engine.main`), so
# both `backend` and `engine` must be importable from this image.
# Build context is the REPO ROOT (see docker/docker-compose.yml). ASCII only.

FROM python:3.11-slim

WORKDIR /app

# Install dependencies first so this layer is cached independently of source
# changes. setuptools requires the packages declared in pyproject.toml
# (engine, backend) to exist on disk to build the wheel, so create empty stubs,
# install, then drop the stubs. The real source is copied below and takes
# precedence at runtime via PYTHONPATH=/app. No secrets are baked in.
COPY pyproject.toml README.md ./
RUN mkdir -p engine backend \
    && touch engine/__init__.py backend/__init__.py \
    && pip install --no-cache-dir . \
    && rm -rf engine backend

# Real application source (shadows the stub install above via PYTHONPATH).
COPY backend/ ./backend/
COPY engine/ ./engine/

# Engine subprocess resolves `import engine` from the repo root on PYTHONPATH.
ENV PYTHONPATH=/app

EXPOSE 8000

CMD ["python", "-m", "backend.main"]
