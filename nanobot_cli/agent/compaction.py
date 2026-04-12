"""Shared message compaction utilities.

All compaction must cut at round boundaries — a "round" starts with an
assistant message carrying ``tool_calls`` and includes all following
``role: "tool"`` results.  Cutting mid-round would break the
``tool_call_id`` correspondence the API requires.

Three call sites reuse these helpers:
- ``AgentRunner._maybe_compact_messages``   (in-loop soft compaction)
- ``AgentRunner._force_compact_messages``   (overflow hard compaction)
- ``AgentLoop._compact_for_continuation``   (between continuation rounds)
"""

from __future__ import annotations

from typing import Any

from loguru import logger

from nanobot_cli.utils.helpers import estimate_prompt_tokens


def find_round_starts(messages: list[dict[str, Any]]) -> list[int]:
    """Return indices of assistant messages that begin a tool-call round."""
    return [
        i for i, m in enumerate(messages)
        if m.get("role") == "assistant" and m.get("tool_calls")
    ]


def _content_char_count(content: Any) -> int:
    """Estimate character count of a message content field."""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(
            len(b.get("text", "")) if isinstance(b, dict) else len(str(b))
            for b in content
        )
    return len(str(content))


def compact_tool_results(
    messages: list[dict[str, Any]],
    compact_before: int,
    *,
    min_chars: int = 80,
    also_truncate_assistant: bool = False,
    assistant_max_chars: int = 500,
    assistant_keep_chars: int = 200,
) -> tuple[list[dict[str, Any]], int]:
    """Replace old tool results (before *compact_before*) with short placeholders.

    Returns ``(compacted_messages, count_compacted)``.

    When *also_truncate_assistant* is True, non-tool-call assistant messages
    in the old region are truncated as well (used by force-compaction).
    """
    result: list[dict[str, Any]] = []
    compacted = 0
    for i, msg in enumerate(messages):
        if i < compact_before:
            role = msg.get("role", "")
            if role == "tool":
                clen = _content_char_count(msg.get("content", ""))
                if clen > min_chars:
                    result.append({**msg, "content": f"[compacted: {clen} chars]"})
                    compacted += 1
                    continue
            elif (
                also_truncate_assistant
                and role == "assistant"
                and not msg.get("tool_calls")
            ):
                content = msg.get("content", "")
                if isinstance(content, str) and len(content) > assistant_max_chars:
                    result.append({
                        **msg,
                        "content": content[:assistant_keep_chars] + "\n...[truncated]",
                    })
                    compacted += 1
                    continue
        result.append(msg)
    return result, compacted


def drop_old_rounds(
    messages: list[dict[str, Any]],
    target_tokens: int,
    *,
    min_keep: int = 2,
    summary_template: str = (
        "[Context compacted: {dropped} older messages were "
        "removed to fit the context window. "
        "Continue the task with the remaining context.]"
    ),
) -> tuple[list[dict[str, Any]], int]:
    """Drop complete tool-call rounds from oldest until under *target_tokens*.

    Always preserves system messages and the first user message (the
    original task request) so the agent retains task context.

    Returns ``(trimmed_messages, count_dropped)``.
    """
    round_starts = find_round_starts(messages)
    safe_keep = min(min_keep, len(round_starts))

    best_cut = 0
    for ri in range(len(round_starts) - safe_keep):
        best_cut = round_starts[ri + 1]  # cut just before next round
        probe_sys = [m for m in messages[:best_cut] if m.get("role") == "system"]
        if estimate_prompt_tokens(probe_sys + messages[best_cut:]) <= target_tokens:
            break

    if best_cut <= 0:
        return list(messages), 0

    # Preserve system messages and the first user message.
    preserved: list[dict[str, Any]] = []
    first_user_kept = False
    for m in messages[:best_cut]:
        if m.get("role") == "system":
            preserved.append(m)
        elif m.get("role") == "user" and not first_user_kept:
            preserved.append(m)
            first_user_kept = True

    dropped = best_cut - len(preserved)
    summary = {
        "role": "system",
        "content": summary_template.format(dropped=dropped),
    }
    return preserved + [summary] + messages[best_cut:], dropped
