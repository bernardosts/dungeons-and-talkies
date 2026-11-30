# Dungeons & Talkies - harness backend.
#
# The harness owns room/session state and drives the engine (the MCP game
# server) strictly over MCP stdio. It runs the LangGraph loop, holds the
# per-room lock, and serves the frontend over the wire contract
# (WebSocket / SSE). See docs/mvp/harness.md.
