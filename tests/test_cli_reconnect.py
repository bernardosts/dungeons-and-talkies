"""Hermetic tests for frontend/cli/reconnect.py (SU-3): NO sockets, NO real WireClient.

A FakeClient records start/send/close calls and serves a scripted frame list from next_frame
(then raises TimeoutError, like a quiet real stream). A FakeFactory hands out FakeClients and
records the (base_url, conn_id) pairs it was called with. Every test asserts a CONTRACT
consequence (return value, frame sent, token_store state, sleep value, conn_id) -- never a
bare "did not raise".
"""

from __future__ import annotations

import pytest

from frontend.cli.client import StreamEndedError, TransportError
from frontend.cli.identity import TokenStore
from frontend.cli.reconnect import ReconnectController

BASE_URL = "http://127.0.0.1:9"  # never contacted: the factory is always a fake


class FakeClient:
    """Minimal WireClient stand-in: no socket, scripted frames, recorded calls."""

    def __init__(
        self,
        conn_id: str,
        frames: list[dict] | None = None,
        start_error: Exception | None = None,
        next_error: Exception | None = None,
    ) -> None:
        self.conn_id = conn_id
        self.frames = list(frames) if frames else []
        self.start_error = start_error
        self.next_error = next_error
        self.sent: list[dict] = []
        self.start_calls = 0
        self.close_calls = 0

    def start(self) -> None:
        self.start_calls += 1
        if self.start_error is not None:
            raise self.start_error

    def send(self, frame: dict) -> None:
        self.sent.append(frame)

    def next_frame(self, timeout: float | None = None) -> dict:
        if self.next_error is not None:
            raise self.next_error
        if self.frames:
            return self.frames.pop(0)
        raise TimeoutError("no frame")

    def close(self) -> None:
        self.close_calls += 1


class FakeFactory:
    """Records every (base_url, conn_id) call and hands out prebuilt FakeClients."""

    def __init__(self, clients: list[FakeClient]) -> None:
        self.clients = list(clients)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, base_url: str, conn_id: str) -> FakeClient:
        self.calls.append((base_url, conn_id))
        return self.clients.pop(0)


class FakeSleep:
    def __init__(self) -> None:
        self.values: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.values.append(seconds)


AUTH_OK = {"type": "auth_ok", "room_id": "room-x", "player_id": "p1", "is_dm": True}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DTC_CONN_PREFIX", raising=False)


def _controller(store: TokenStore, factory: FakeFactory, sleep: FakeSleep | None = None) -> ReconnectController:
    return ReconnectController(
        base_url=BASE_URL,
        token_store=store,
        client_factory=factory,
        sleep=sleep if sleep is not None else FakeSleep(),
    )


def _store_with_token() -> TokenStore:
    store = TokenStore()
    store.set(token="tok-abc", room_id="room-x", is_dm=False, player_id="p1", invite_code="INV1")
    return store


# 1. No token -> role-less: False, no client created, token_store untouched.
def test_no_token_returns_false_without_touching_store() -> None:
    store = TokenStore()
    factory = FakeFactory([])
    controller = _controller(store, factory)
    assert controller.reconnect() is False
    assert factory.calls == []
    assert controller.client is None
    assert store.token is None and store.room_id is None


# 2. Happy path: fresh client, auth frame, auth_ok captured, resume from anchor.
def test_happy_path_sends_auth_and_resume() -> None:
    store = _store_with_token()
    client = FakeClient("cli-1", frames=[AUTH_OK])
    factory = FakeFactory([client])
    controller = _controller(store, factory)

    assert controller.reconnect() is True
    assert factory.calls == [(BASE_URL, "cli-1")]
    assert client.start_calls == 1
    assert controller.client is client
    assert client.sent == [
        {"type": "auth", "room_id": "room-x", "token": "tok-abc"},
        {"type": "resume", "room_id": "room-x", "seq": 0},
    ]
    assert controller.is_dm is True  # captured from auth_ok
    assert store.token == "tok-abc"  # token NOT cleared on success


# 3. Old client closed before new one (never a parallel stream, 409 rule).
def test_old_client_closed_before_new_client_starts() -> None:
    store = _store_with_token()
    old = FakeClient("cli-0")
    new = FakeClient("cli-1", frames=[AUTH_OK])
    factory = FakeFactory([new])
    controller = _controller(store, factory)
    controller.client = old  # seed a previous client

    assert controller.reconnect() is True
    assert old.close_calls == 1
    assert new.start_calls == 1
    assert controller.client is new


# 4. Fresh conn_id per attempt: cli-1 then cli-2 (never reuse).
def test_mints_fresh_conn_id_each_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DTC_CONN_PREFIX", raising=False)
    store = _store_with_token()
    c1, c2 = FakeClient("cli-1", frames=[AUTH_OK]), FakeClient("cli-2", frames=[AUTH_OK])
    factory = FakeFactory([c1, c2])
    controller = _controller(store, factory)

    assert controller.reconnect() is True
    assert controller.reconnect() is True
    assert [cid for _, cid in factory.calls] == ["cli-1", "cli-2"]


# 5. Auth error frame -> identity unrecoverable: clear token, NO retry (factory called once).
def test_auth_error_frame_clears_token_without_retry() -> None:
    store = _store_with_token()
    client = FakeClient("cli-1", frames=[{"type": "error", "message": "authentication failed"}])
    factory = FakeFactory([client])
    controller = _controller(store, factory)

    assert controller.reconnect() is False
    assert len(factory.calls) == 1  # exactly one attempt: no retry on auth failure
    assert store.token is None and store.room_id is None


# 6. Transient failure on every attempt -> exhaustion: clear token, sleep 1.0/2.0/4.0.
def test_transient_exhaustion_clears_token_and_sleeps_backoffs() -> None:
    store = _store_with_token()
    clients = [FakeClient(cid, next_error=StreamEndedError("stream ended")) for cid in ("cli-1", "cli-2", "cli-3")]
    factory = FakeFactory(clients)
    sleep = FakeSleep()
    controller = _controller(store, factory, sleep)

    assert controller.reconnect() is False
    assert len(factory.calls) == 3  # exactly max_attempts
    assert sleep.values == [1.0, 2.0, 4.0]  # pinned 4.2 schedule, incl. after the last failure
    assert store.token is None and store.room_id is None


# 6b. Transient via start() TransportError on every attempt behaves the same.
def test_transport_error_on_start_exhausts_and_clears() -> None:
    store = _store_with_token()
    clients = [FakeClient(cid, start_error=TransportError("refused")) for cid in ("cli-1", "cli-2", "cli-3")]
    factory = FakeFactory(clients)
    sleep = FakeSleep()
    controller = _controller(store, factory, sleep)

    assert controller.reconnect() is False
    assert len(factory.calls) == 3
    assert sleep.values == [1.0, 2.0, 4.0]
    assert store.token is None


# 7. Transient then success: sleep exactly once with 1.0; token NOT cleared.
def test_transient_then_success_returns_true() -> None:
    store = _store_with_token()
    c1 = FakeClient("cli-1", start_error=TransportError("refused"))
    c2 = FakeClient("cli-2", frames=[AUTH_OK])
    factory = FakeFactory([c1, c2])
    sleep = FakeSleep()
    controller = _controller(store, factory, sleep)

    assert controller.reconnect() is True
    assert sleep.values == [1.0]
    assert store.token == "tok-abc"
    assert controller.client is c2


# 8. note_seq: event seqs are max-wins; live-only frames never move the anchor.
def test_note_seq_anchor_rules() -> None:
    controller = _controller(TokenStore(), FakeFactory([]))
    assert controller.last_seq == 0

    controller.note_seq({"type": "event", "seq": 5, "kind": "turn_complete", "payload": {}, "room_id": None})
    assert controller.last_seq == 5

    # Out-of-order: a lower seq must NOT move the anchor (max-wins).
    controller.note_seq({"type": "event", "seq": 3, "kind": "chat_appended", "payload": {}, "room_id": None})
    assert controller.last_seq == 5

    controller.note_seq({"type": "event", "seq": 7, "kind": "turn_complete", "payload": {}, "room_id": None})
    assert controller.last_seq == 7

    # Live-only frames carry NO seq: they must not move the anchor.
    controller.note_seq({"type": "room_status", "status": "ACTIVE", "room_id": None})
    controller.note_seq({"type": "harness_state", "state": "started", "turn_seq": 3, "room_id": None})
    controller.note_seq({"type": "narration", "payload": {}, "room_id": None})
    controller.note_seq({"type": "error", "message": "boom"})
    assert controller.last_seq == 7


# 9. mint_conn_id honours DTC_CONN_PREFIX.
def test_mint_conn_id_env_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DTC_CONN_PREFIX", "dtc-test")
    controller = _controller(TokenStore(), FakeFactory([]))
    assert controller.mint_conn_id() == "dtc-test-1"
    assert controller.mint_conn_id() == "dtc-test-2"


# 9b. Default prefix is "cli" when DTC_CONN_PREFIX is unset.
def test_mint_conn_id_default_prefix() -> None:
    controller = _controller(TokenStore(), FakeFactory([]))
    assert controller.mint_conn_id() == "cli-1"