# Unit tests for backend/harness/llm_adapter.py.
# Standalone: no engine or game-logic imports. Does NOT hit the network - a fake
# chat model is injected via chat_model=. Follows the repo convention of
# asyncio.run() in sync tests (no pytest-asyncio).

import asyncio

from backend.harness.llm_adapter import (
    LLMAdapter,
    LLMError,
    _extract_content,
    default_adapter,
)


def _run(coro):
    return asyncio.run(coro)


class _FakeAIMessage:
    """Minimal stand-in for a langchain AIMessage (injectable through complete())."""

    def __init__(self, content="", tool_calls=None, reasoning_content=None):
        self.content = content
        self.tool_calls = list(tool_calls) if tool_calls is not None else []
        self.reasoning_content = reasoning_content


class _FakeChatModel:
    """Minimal stand-in for a langchain ChatOpenAI that accepts injection.

    Mirrors the REAL langchain Runnable contract: ``invoke`` is SYNC (returns
    the message directly) and ``ainvoke`` is the async surface. complete() must
    drive ainvoke; awaiting the sync invoke would raise TypeError.
    """

    def __init__(self, *, content="", tool_calls=None, reasoning_content=None):
        self.content = content
        self.tool_calls = list(tool_calls) if tool_calls is not None else []
        self.reasoning_content = reasoning_content
        self.binded_tools = None
        self.invoked_messages = None

    def bind_tools(self, tools):
        self.binded_tools = tools
        return self

    def invoke(self, messages):
        self.invoked_messages = list(messages)
        return _FakeAIMessage(
            content=self.content,
            tool_calls=self.tool_calls,
            reasoning_content=self.reasoning_content,
        )

    async def ainvoke(self, messages):
        return self.invoke(messages)


def _make_adapter(chat_model, **kwargs):
    """Build an LLMAdapter wired to the given fake chat model."""
    return LLMAdapter(chat_model=chat_model, **kwargs)


# --- complete: text returned, invoke called with the messages ----------------


def test_complete_returns_content_and_invokes_with_messages():
    model = _FakeChatModel(content="Hello, GM.")
    adapter = _make_adapter(model)
    messages = [
        {"role": "system", "content": "be good"},
        {"role": "user", "content": "hi"},
    ]
    text = _run(adapter.complete(messages))
    assert text == "Hello, GM."
    assert model.invoked_messages == messages


def test_complete_forwards_messages_to_injected_model():
    model = _FakeChatModel(content="ok")
    adapter = _make_adapter(model)
    _run(adapter.complete([{"role": "user", "content": "x"}]))
    assert model.invoked_messages == [{"role": "user", "content": "x"}]


# --- complete: empty content raises LLMError -------------------------------


def test_complete_raises_llm_error_on_empty_content():
    model = _FakeChatModel(content="")
    adapter = _make_adapter(model)
    try:
        _run(adapter.complete([{"role": "user", "content": "x"}]))
    except LLMError as exc:
        assert str(exc) == "no content extractable from response"
    else:
        raise AssertionError("LLMError not raised when content is empty")


# --- bind_tools / chat_model property --------------------------------------


def test_bind_tools_forwards_to_underlying_model():
    model = _FakeChatModel()
    tools = [{"name": "dice", "description": "dice", "json_schema": {}}]
    adapter = _make_adapter(model)
    result = adapter.bind_tools(tools)
    assert result is model
    assert model.binded_tools == tools


def test_chat_model_property_returns_injected_model():
    model = _FakeChatModel()
    adapter = _make_adapter(model)
    assert adapter.chat_model is model


# --- default_adapter --------------------------------------------------------


def test_default_adapter_builds_from_env(monkeypatch):
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://x.test/e")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-y")
    monkeypatch.setenv("LLM_MODEL", "m")
    adapter = default_adapter()
    model = adapter.chat_model
    assert model is not None
    assert model.openai_api_base == "https://x.test/e"
    assert model.model == "m"


def test_default_adapter_missing_var_raises(monkeypatch):
    monkeypatch.delenv("OPENROUTER_BASE_URL", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    try:
        try:
            default_adapter()
        except LLMError as exc:
            assert "OPENROUTER_BASE_URL" in str(exc)
        else:
            raise AssertionError("LLMError not raised when env var missing")
    finally:
        pass


# --- __init__: base_url normalization (langchain appends /chat/completions) --


def test_init_base_url_with_chat_completions_suffix_is_stripped(monkeypatch):
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://x.test/api/v1/chat/completions")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-y")
    monkeypatch.setenv("LLM_MODEL", "m")
    adapter = default_adapter()
    model = adapter.chat_model
    assert model is not None
    assert model.openai_api_base == "https://x.test/api/v1"


def test_init_base_url_with_suffix_and_trailing_slash_is_stripped(monkeypatch):
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://x.test/api/v1/chat/completions/")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-y")
    monkeypatch.setenv("LLM_MODEL", "m")
    adapter = default_adapter()
    model = adapter.chat_model
    assert model is not None
    assert model.openai_api_base == "https://x.test/api/v1"


def test_init_base_url_without_suffix_is_untouched(monkeypatch):
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://x.test/api/v1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-y")
    monkeypatch.setenv("LLM_MODEL", "m")
    adapter = default_adapter()
    model = adapter.chat_model
    assert model is not None
    assert model.openai_api_base == "https://x.test/api/v1"


# --- _extract_content -------------------------------------------------------


def test_extract_content_str_content():
    assert _extract_content(_FakeAIMessage(content="hello")) == "hello"


def test_extract_content_list_of_text_blocks_is_concatenated():
    message = _FakeAIMessage(
        content=[
            {"type": "text", "text": "Part 1"},
            {"type": "text", "text": "Part 2"},
        ]
    )
    assert _extract_content(message) == "Part 1Part 2"


def test_extract_content_list_of_text_blocks_mixed_types():
    message = _FakeAIMessage(
        content=[
            "plain item",
            {"type": "text", "text": "part"},
        ]
    )
    assert _extract_content(message) == "plain itempart"


def test_extract_content_reasoning_fallback():
    message = _FakeAIMessage(content=[], reasoning_content="thinking")
    assert _extract_content(message) == "thinking"


def test_extract_content_none_when_no_textual_content():
    message = _FakeAIMessage(content=[{"type": "ignore", "text": "x"}])
    assert _extract_content(message) is None


def test_extract_content_none_when_raw_dict_response():
    # A non-object (raw dict) response has no .content attribute -> None.
    assert _extract_content({"content": "hello"}) is None
