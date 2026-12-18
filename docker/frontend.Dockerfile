# Dungeons & Talkies - frontend edge image.
# Stage 1 builds the Vite SPA (tsc --noEmit && vite build -> dist/).
# Stage 2 serves dist/ with Caddy, which also reverse-proxies /sse, /inbound
# and /health to the backend so the same-origin relative URLs in the SPA work
# without CORS. Build context is the REPO ROOT. ASCII only.

FROM node:22-alpine AS build

WORKDIR /app

# Install dependencies first (cached layer); package-lock.json drives npm ci.
COPY frontend/web/package*.json ./
RUN npm ci

# Copy the rest of the frontend source and build.
COPY frontend/web/ ./
RUN npm run build

FROM caddy:2-alpine

COPY --from=build /app/dist /srv
COPY docker/Caddyfile /etc/caddy/Caddyfile

EXPOSE 80
