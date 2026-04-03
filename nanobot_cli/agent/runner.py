"""Shared execution loop for tool-using agents."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from loguru import logger

from nanobot_cli.agent.hook import AgentHook, AgentHookContext
from nanobot_cli.agent.tools.registry import ToolRegistry
from nanobot_cli.providers.base import LLMProvider, ToolCallRequest
from nanobot_cli.utils.helpers import build_assistant_message

_DEFAULT_MAX_ITERATIONS_MESSAGE = (
    "I reached the maximum number of tool call iterations ({max_iterations}) "
    "without completing the task. You can try breaking the task into smaller steps."
)
_DEFAULT_ERROR_MESSAGE = "Sorry, I encountered an error calling the AI model."

# Fraction of context_window_tokens that triggers in-loop tool-result compaction.
_COMPACT_THRESHOLD = 0.80
# How many most-recent tool-call rounds to keep intact during compaction.
_COMPACT_KEEP_RECENT_ROUNDS = 3


@dataclass(slots=True)
class AgentRunSpec:
    """Configuration for a single agent execution."""

    initial_messages: list[dict[str, Any]]
    tools: ToolRegistry
    model: str
    max_iterations: int
    temperature: float | None = None
    max_tokens: int | None = None
    reasoning_effort: str | None = None
    hook: AgentHook | None = None
    error_message: str | None = _DEFAULT_ERROR_MESSAGE
    max_iterations_message: str | None = None
    concurrent_tools: bool = False
    fail_on_tool_error: bool = False
    max_llm_errors: int = 3
    # How many times to attempt recovery when the LLM response is truncated
    # (finish_reason == "length") before giving up and returning the partial result.
    max_length_recoveries: int = 3
    # When > 0, compact old tool results when the message list approaches this
    # token budget.  0 disables in-loop compaction entirely.
    context_window_tokens: int = 0


@dataclass(slots=True)
class AgentRunResult:
    """Outcome of a shared agent execution."""

    final_content: str | None
    messages: list[dict[str, Any]]
    tools_used: list[str] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    stop_reason: str = "completed"
    error: str | None = None
    tool_events: list[dict[str, str]] = field(default_factory=list)


class AgentRunner:
    """Run a tool-capable LLM loop without product-layer concerns."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    async def run(self, spec: AgentRunSpec) -> AgentRunResult:
        hook = spec.hook or AgentHook()
        messages = list(spec.initial_messages)
        final_content: str | None = None
        tools_used: list[str] = []
        usage = {"prompt_tokens": 0, "completion_tokens": 0}
        error: str | None = None
        stop_reason = "completed"
        tool_events: list[dict[str, str]] = []
        consecutive_llm_errors = 0
        consecutive_length_truncations = 0

        for iteration in range(spec.max_iterations):
            context = AgentHookContext(iteration=iteration, messages=messages)
            await hook.before_iteration(context)
            kwargs: dict[str, Any] = {
                "messages": messages,
                "tools": spec.tools.get_definitions(),
                "model": spec.model,
            }
            if spec.temperature is not None:
                kwargs["temperature"] = spec.temperature
            if spec.max_tokens is not None:
                kwargs["max_tokens"] = spec.max_tokens
            if spec.reasoning_effort is not None:
                kwargs["reasoning_effort"] = spec.reasoning_effort

            if hook.wants_streaming():
                async def _stream(delta: str) -> None:
                    await hook.on_stream(context, delta)

                response = await self.provider.chat_stream_with_retry(
                    **kwargs,
                    on_content_delta=_stream,
                )
            else:
                response = await self.provider.chat_with_retry(**kwargs)

            raw_usage = response.usage or {}
            usage = {
                "prompt_tokens": int(raw_usage.get("prompt_tokens", 0) or 0),
                "completion_tokens": int(raw_usage.get("completion_tokens", 0) or 0),
            }
            context.response = response
            context.usage = usage
            context.tool_calls = list(response.tool_calls)

            if response.has_tool_calls:
                if hook.wants_streaming():
                    await hook.on_stream_end(context, resuming=True)

                messages.append(build_assistant_message(
                    response.content or "",
                    tool_calls=[tc.to_openai_tool_call() for tc in response.tool_calls],
                    reasoning_content=response.reasoning_content,
                    thinking_blocks=response.thinking_blocks,
                ))
                tools_used.extend(tc.name for tc in response.tool_calls)

                await hook.before_execute_tools(context)

                results, new_events, fatal_error = await self._execute_tools(spec, response.tool_calls)
                tool_events.extend(new_events)
                context.tool_results = list(results)
                context.tool_events = list(new_events)
                if fatal_error is not None:
                    error = f"Error: {type(fatal_error).__name__}: {fatal_error}"
                    stop_reason = "tool_error"
                    context.error = error
                    context.stop_reason = stop_reason
                    await hook.after_iteration(context)
                    break
                for tool_call, result in zip(response.tool_calls, results):
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "name": tool_call.name,
                        "content": result,
                    })
                consecutive_llm_errors = 0
                consecutive_length_truncations = 0
                # Compact old tool results if we're approaching the context limit.
                if spec.context_window_tokens > 0:
                    messages = self._maybe_compact_messages(
                        messages, spec.context_window_tokens,
                    )
                await hook.after_iteration(context)
                continue

            if hook.wants_streaming():
                await hook.on_stream_end(context, resuming=False)

            clean = hook.finalize_content(context, response.content)
            if response.finish_reason == "error":
                consecutive_llm_errors += 1
                err_detail = clean or _DEFAULT_ERROR_MESSAGE
                error = err_detail

                if consecutive_llm_errors >= spec.max_llm_errors:
                    final_content = spec.error_message or _DEFAULT_ERROR_MESSAGE
                    stop_reason = "error"
                    context.final_content = final_content
                    context.error = error
                    context.stop_reason = stop_reason
                    await hook.after_iteration(context)
                    break

                # Inject the error as a user message so the LLM can adjust and retry.
                recovery_msg = (
                    f"[System: The previous AI call failed with error: {err_detail}. "
                    f"This is attempt {consecutive_llm_errors} of {spec.max_llm_errors}. "
                    "Please try a different approach or simplify your response.]"
                )
                messages.append({"role": "user", "content": recovery_msg})
                context.error = error
                context.stop_reason = "error_recovery"
                await hook.after_iteration(context)
                continue

            # Fix 1: handle output-length truncation — inject a continuation prompt
            # instead of silently returning a partial/incomplete response.
            if response.finish_reason == "length":
                consecutive_length_truncations += 1
                if consecutive_length_truncations <= spec.max_length_recoveries:
                    logger.warning(
                        "LLM response truncated (length), injecting continuation "
                        "({}/{})",
                        consecutive_length_truncations,
                        spec.max_length_recoveries,
                    )
                    # Preserve whatever partial content was produced, then ask the
                    # LLM to continue from where it left off.
                    if clean:
                        messages.append(build_assistant_message(
                            clean,
                            reasoning_content=response.reasoning_content,
                            thinking_blocks=response.thinking_blocks,
                        ))
                    recovery_msg = (
                        f"[System: Your previous response was cut off due to output length "
                        f"limits (truncation {consecutive_length_truncations}/"
                        f"{spec.max_length_recoveries}). "
                        "Please continue from exactly where you left off without repeating "
                        "what you already said.]"
                    )
                    messages.append({"role": "user", "content": recovery_msg})
                    context.stop_reason = "length_recovery"
                    await hook.after_iteration(context)
                    continue
                # Exhausted length recoveries — return what we have.
                logger.error(
                    "LLM response repeatedly truncated ({} times), giving up",
                    consecutive_length_truncations,
                )
                stop_reason = "length"
                if clean:
                    messages.append(build_assistant_message(
                        clean,
                        reasoning_content=response.reasoning_content,
                        thinking_blocks=response.thinking_blocks,
                    ))
                final_content = clean or ""
                context.final_content = final_content
                context.stop_reason = stop_reason
                await hook.after_iteration(context)
                break

            consecutive_llm_errors = 0
            consecutive_length_truncations = 0
            messages.append(build_assistant_message(
                clean,
                reasoning_content=response.reasoning_content,
                thinking_blocks=response.thinking_blocks,
            ))
            final_content = clean
            context.final_content = final_content
            context.stop_reason = stop_reason
            await hook.after_iteration(context)
            break
        else:
            stop_reason = "max_iterations"
            template = spec.max_iterations_message or _DEFAULT_MAX_ITERATIONS_MESSAGE
            final_content = template.format(max_iterations=spec.max_iterations)

        return AgentRunResult(
            final_content=final_content,
            messages=messages,
            tools_used=tools_used,
            usage=usage,
            stop_reason=stop_reason,
            error=error,
            tool_events=tool_events,
        )

    @staticmethod
    def _maybe_compact_messages(
        messages: list[dict[str, Any]],
        context_window_tokens: int,
    ) -> list[dict[str, Any]]:
        """Truncate old tool results when the message list nears the context limit.

        Keeps the *_COMPACT_KEEP_RECENT_ROUNDS* most recent tool-call rounds
        intact and replaces the content of older tool messages with a short
        placeholder so that later LLM calls have room to breathe.  Only
        activates when the estimated token count exceeds *_COMPACT_THRESHOLD*
        of *context_window_tokens*.
        """
        from nanobot_cli.utils.helpers import estimate_prompt_tokens

        estimated = estimate_prompt_tokens(messages)
        budget = context_window_tokens * _COMPACT_THRESHOLD
        if estimated < budget:
            return messages

        # Locate the start index of each tool-call round (assistant w/ tool_calls).
        round_starts = [
            i for i, m in enumerate(messages)
            if m.get("role") == "assistant" and m.get("tool_calls")
        ]
        if len(round_starts) <= _COMPACT_KEEP_RECENT_ROUNDS:
            return messages

        # Everything before this index belongs to "old" rounds that can be compacted.
        compact_before = round_starts[-_COMPACT_KEEP_RECENT_ROUNDS]

        compacted = 0
        result: list[dict[str, Any]] = []
        for i, msg in enumerate(messages):
            if msg.get("role") == "tool" and i < compact_before:
                content = msg.get("content", "")
                char_count: int
                if isinstance(content, str):
                    char_count = len(content)
                elif isinstance(content, list):
                    char_count = sum(
                        len(b.get("text", "")) if isinstance(b, dict) else len(str(b))
                        for b in content
                    )
                else:
                    char_count = len(str(content))
                if char_count > 80:
                    result.append({**msg, "content": f"[compacted: {char_count} chars]"})
                    compacted += 1
                    continue
            result.append(msg)

        if compacted:
            logger.info(
                "In-loop compaction: compacted {} old tool results "
                "(estimated {}/{} tokens, threshold {:.0%})",
                compacted, int(estimated), context_window_tokens, _COMPACT_THRESHOLD,
            )
        return result

    async def _execute_tools(
        self,
        spec: AgentRunSpec,
        tool_calls: list[ToolCallRequest],
    ) -> tuple[list[Any], list[dict[str, str]], BaseException | None]:
        if spec.concurrent_tools:
            tool_results = await asyncio.gather(*(
                self._run_tool(spec, tool_call)
                for tool_call in tool_calls
            ))
        else:
            tool_results = [
                await self._run_tool(spec, tool_call)
                for tool_call in tool_calls
            ]

        results: list[Any] = []
        events: list[dict[str, str]] = []
        fatal_error: BaseException | None = None
        for result, event, error in tool_results:
            results.append(result)
            events.append(event)
            if error is not None and fatal_error is None:
                fatal_error = error
        return results, events, fatal_error

    async def _run_tool(
        self,
        spec: AgentRunSpec,
        tool_call: ToolCallRequest,
    ) -> tuple[Any, dict[str, str], BaseException | None]:
        try:
            result = await spec.tools.execute(tool_call.name, tool_call.arguments)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            event = {
                "name": tool_call.name,
                "status": "error",
                "detail": str(exc),
            }
            if spec.fail_on_tool_error:
                return f"Error: {type(exc).__name__}: {exc}", event, exc
            return f"Error: {type(exc).__name__}: {exc}", event, None

        detail = "" if result is None else str(result)
        detail = detail.replace("\n", " ").strip()
        if not detail:
            detail = "(empty)"
        elif len(detail) > 120:
            detail = detail[:120] + "..."
        return result, {
            "name": tool_call.name,
            "status": "error" if isinstance(result, str) and result.startswith("Error") else "ok",
            "detail": detail,
        }, None
