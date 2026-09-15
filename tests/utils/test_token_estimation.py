import json

from nanobot.utils import helpers
from nanobot.utils.helpers import (
    estimate_message_tokens,
    estimate_prompt_tokens,
    estimate_prompt_tokens_chain,
    truncate_text_to_tokens,
)


class _NoCounterProvider:
    pass


class _BrokenCounterProvider:
    def estimate_prompt_tokens(self, messages, tools=None, model=None):
        raise RuntimeError("counter unavailable")


def test_estimate_prompt_tokens_chain_falls_back_without_provider_counter() -> None:
    tokens, source = estimate_prompt_tokens_chain(
        _NoCounterProvider(),
        "test-model",
        [{"role": "user", "content": "hello"}],
    )

    assert tokens > 0
    assert source == "tiktoken"


def test_estimate_prompt_tokens_chain_falls_back_when_provider_counter_fails() -> None:
    tokens, source = estimate_prompt_tokens_chain(
        _BrokenCounterProvider(),
        "test-model",
        [{"role": "user", "content": "hello"}],
    )

    assert tokens > 0
    assert source == "tiktoken"


def test_estimate_prompt_tokens_uses_conservative_fallback_when_tiktoken_fails(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        helpers,
        "_get_token_encoding",
        lambda: (_ for _ in ()).throw(RuntimeError("encoding unavailable")),
    )

    content = "你" * 1_000
    messages = [{"role": "user", "content": content}]
    tokens = estimate_prompt_tokens(messages)
    chain_tokens, source = estimate_prompt_tokens_chain(
        _NoCounterProvider(),
        "test-model",
        messages,
    )

    actual_tokens = len(helpers.tiktoken.get_encoding("cl100k_base").encode(content)) + 4
    assert tokens == len(content.encode("utf-8")) + 4
    assert tokens >= actual_tokens
    assert chain_tokens == tokens
    assert source == "heuristic"


def test_estimate_message_tokens_uses_utf8_byte_fallback(monkeypatch) -> None:
    monkeypatch.setattr(
        helpers,
        "_get_token_encoding",
        lambda: (_ for _ in ()).throw(RuntimeError("encoding unavailable")),
    )
    content = "🙂你" * 100

    assert estimate_message_tokens({"role": "user", "content": content}) == (
        len(content.encode("utf-8")) + 4
    )


def test_truncate_text_to_tokens_uses_utf8_byte_budget_fallback(monkeypatch) -> None:
    monkeypatch.setattr(
        helpers,
        "_get_token_encoding",
        lambda: (_ for _ in ()).throw(RuntimeError("encoding unavailable")),
    )

    result = truncate_text_to_tokens("🙂你" * 100, 40)

    assert result.endswith("\n... (truncated)")
    assert len(result.encode("utf-8")) <= 40


def test_estimate_prompt_tokens_caches_tools_encoding(monkeypatch) -> None:
    helpers._get_token_encoding.cache_clear()
    helpers._TOOLS_TOKEN_CACHE.clear()

    class FakeEncoding:
        def __init__(self) -> None:
            self.encoded: list[str] = []

        def encode(self, text: str) -> list[int]:
            self.encoded.append(text)
            return list(range(max(1, len(text) // 4)))

    fake_encoding = FakeEncoding()
    get_encoding_calls = 0

    def fake_get_encoding(name: str) -> FakeEncoding:
        nonlocal get_encoding_calls
        assert name == "cl100k_base"
        get_encoding_calls += 1
        return fake_encoding

    monkeypatch.setattr(helpers.tiktoken, "get_encoding", fake_get_encoding)
    tools = [{"type": "function", "function": {"name": "demo", "description": "cached"}}]
    messages = [{"role": "user", "content": "hello"}]

    first = estimate_prompt_tokens(messages, tools)
    second = estimate_prompt_tokens(messages, tools)

    assert first == second
    assert get_encoding_calls == 1
    rendered_tools = "\n" + json.dumps(tools, ensure_ascii=False)
    assert fake_encoding.encoded.count(rendered_tools) == 1


def test_estimate_prompt_tokens_recomputes_when_tool_items_change(monkeypatch) -> None:
    helpers._get_token_encoding.cache_clear()
    helpers._TOOLS_TOKEN_CACHE.clear()

    class FakeEncoding:
        def __init__(self) -> None:
            self.encoded: list[str] = []

        def encode(self, text: str) -> list[int]:
            self.encoded.append(text)
            return list(range(max(1, len(text) // 4)))

    fake_encoding = FakeEncoding()
    monkeypatch.setattr(helpers.tiktoken, "get_encoding", lambda _name: fake_encoding)

    tools = [{"type": "function", "function": {"name": "before"}}]
    messages = [{"role": "user", "content": "hello"}]
    estimate_prompt_tokens(messages, tools)

    tools[0] = {"type": "function", "function": {"name": "after"}}
    estimate_prompt_tokens(messages, tools)

    before_tools = "\n" + json.dumps(
        [{"type": "function", "function": {"name": "before"}}], ensure_ascii=False
    )
    after_tools = "\n" + json.dumps(tools, ensure_ascii=False)
    assert before_tools in fake_encoding.encoded
    assert after_tools in fake_encoding.encoded


# ---------------------------------------------------------------------------
# Per-message caching
# ---------------------------------------------------------------------------


def _long_conversation(turns: int) -> list[dict]:
    messages = []
    for index in range(turns):
        messages.append({"role": "user", "content": f"question {index} " + "word " * 80})
        messages.append({"role": "assistant", "content": f"answer {index} " + "token " * 80})
    return messages


def test_repeated_estimates_reuse_cached_message_counts(monkeypatch) -> None:
    """A conversation is re-estimated many times per turn; encode once per message."""
    messages = _long_conversation(10)
    helpers._MESSAGE_TOKEN_CACHE.clear()

    encoder = helpers._get_token_encoding()
    encoded: list[str] = []
    original = encoder.encode

    def counting(text, *args, **kwargs):
        encoded.append(text)
        return original(text, *args, **kwargs)

    monkeypatch.setattr(encoder, "encode", counting)

    first = estimate_prompt_tokens(messages)
    assert len(encoded) == len(messages)

    encoded.clear()
    second = estimate_prompt_tokens(messages)

    assert second == first
    assert encoded == []


def test_growing_conversation_only_encodes_the_new_message(monkeypatch) -> None:
    """The common case is one more message than last time."""
    messages = _long_conversation(10)
    helpers._MESSAGE_TOKEN_CACHE.clear()
    estimate_prompt_tokens(messages)

    encoder = helpers._get_token_encoding()
    encoded: list[str] = []
    original = encoder.encode
    monkeypatch.setattr(
        encoder, "encode", lambda text, *a, **k: (encoded.append(text), original(text, *a, **k))[1]
    )

    messages.append({"role": "user", "content": "a brand new question"})
    estimate_prompt_tokens(messages)

    assert len(encoded) == 1
    assert "a brand new question" in encoded[0]


def test_edited_message_is_recounted() -> None:
    """Compaction rewrites history in place; a stale count would hide that."""
    helpers._MESSAGE_TOKEN_CACHE.clear()
    messages = [{"role": "user", "content": "short"}]
    small = estimate_prompt_tokens(messages)

    messages[0]["content"] = "a considerably longer replacement " * 50
    large = estimate_prompt_tokens(messages)

    assert large > small * 10


def test_cached_estimate_matches_a_single_pass_count() -> None:
    """Caching must not drift meaningfully from counting the whole prompt at once."""
    helpers._MESSAGE_TOKEN_CACHE.clear()
    messages = _long_conversation(40)

    cached = estimate_prompt_tokens(messages)

    encoder = helpers._get_token_encoding()
    parts: list[str] = []
    for message in messages:
        parts.extend(helpers._message_text_parts(message))
    single_pass = len(encoder.encode("\n".join(parts))) + len(messages) * 4

    assert abs(cached - single_pass) <= max(8, single_pass // 200)


def test_message_token_cache_is_bounded() -> None:
    """A long-lived gateway must not grow the cache without limit."""
    helpers._MESSAGE_TOKEN_CACHE.clear()
    limit = helpers._MESSAGE_TOKEN_CACHE_MAX

    for index in range(limit + 200):
        estimate_prompt_tokens([{"role": "user", "content": f"unique message {index}"}])

    assert len(helpers._MESSAGE_TOKEN_CACHE) <= limit


def test_distinct_messages_do_not_share_a_count() -> None:
    """Different content must never collapse onto one cache entry."""
    helpers._MESSAGE_TOKEN_CACHE.clear()
    short = estimate_prompt_tokens([{"role": "user", "content": "hi"}])
    long = estimate_prompt_tokens([{"role": "user", "content": "hi " * 500}])
    assert long > short

    # Same text under a different field must still be counted.
    named = estimate_prompt_tokens([{"role": "tool", "content": "hi", "name": "lookup"}])
    assert named > short
