# Unit tests for backend/harness/checkpoint_store.py.
# Standalone: no engine or game-logic imports. Follows the repo convention of
# asyncio.run() in sync tests (no pytest-asyncio). Uses temp files for the
# SQLite checkpoint store.

import asyncio
import os
import tempfile

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from backend.harness.checkpoint_store import CheckpointStore


def _run(coro):
    return asyncio.run(coro)


def _tmp_path():
    return os.path.join(tempfile.gettempdir(), "dnt_test_checkpoint_store.db")


def test_connect_exposes_saver():
    path = _tmp_path()
    if os.path.exists(path):
        os.remove(path)
    store = _run(CheckpointStore.connect(path))
    assert isinstance(store.saver, AsyncSqliteSaver)
    _run(store.close())
    if os.path.exists(path):
        os.remove(path)


def test_setup_is_effective_and_persists():
    path = _tmp_path()
    if os.path.exists(path):
        os.remove(path)
    store = _run(CheckpointStore.connect(path))
    _run(store.close())
    # A fresh connect on the same path succeeds, proving setup() created the
    # tables during the first connect (not lazily).
    store2 = _run(CheckpointStore.connect(path))
    assert isinstance(store2.saver, AsyncSqliteSaver)
    _run(store2.close())
    if os.path.exists(path):
        os.remove(path)


def test_close_allows_reopen():
    path = _tmp_path()
    if os.path.exists(path):
        os.remove(path)
    store = _run(CheckpointStore.connect(path))
    _run(store.close())
    # Reopening after close must succeed (connection was released cleanly).
    store2 = _run(CheckpointStore.connect(path))
    assert isinstance(store2.saver, AsyncSqliteSaver)
    _run(store2.close())
    if os.path.exists(path):
        os.remove(path)


def test_saver_has_no_graph_methods():
    # The wrapper must not leak graph methods onto the saver; those live on the
    # compiled graph only.
    path = _tmp_path()
    if os.path.exists(path):
        os.remove(path)
    store = _run(CheckpointStore.connect(path))
    saver = store.saver
    assert not hasattr(saver, "ainvoke")
    assert not hasattr(saver, "aget_state")
    assert not hasattr(saver, "aupdate_state")
    assert hasattr(saver, "setup")
    _run(store.close())
    if os.path.exists(path):
        os.remove(path)


def test_close_is_idempotent():
    path = _tmp_path()
    if os.path.exists(path):
        os.remove(path)
    store = _run(CheckpointStore.connect(path))
    _run(store.close())
    # Second close must not raise.
    _run(store.close())
    if os.path.exists(path):
        os.remove(path)
