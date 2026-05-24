"""Micro-benchmarks for hot paths the optimizations target.

Run repeatedly across each optimization to quantify the speedup.
Each benchmark prints: <name>  <iterations>x  <total_ms>  <ms_per_op>
"""

from __future__ import annotations

import asyncio
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

# Ensure we import wtbot from this worktree
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from wtbot.agent.skills import SkillsLoader  # noqa: E402
from wtbot.agent.tools.filesystem import (  # noqa: E402
    EditFileTool,
    ListDirTool,
    ReadFileTool,
    WriteFileTool,
)
from wtbot.agent.tools.registry import ToolRegistry  # noqa: E402
from wtbot.session.manager import Session, SessionManager  # noqa: E402
from wtbot.utils.helpers import estimate_prompt_tokens  # noqa: E402


def _bench(name: str, fn: Callable[[], Any], iters: int = 50) -> tuple[str, float, float]:
    # Warm-up
    for _ in range(3):
        fn()
    times: list[float] = []
    for _ in range(iters):
        t0 = time.perf_counter()
        fn()
        times.append((time.perf_counter() - t0) * 1000.0)
    total = sum(times)
    avg = total / iters
    median = statistics.median(times)
    p95 = sorted(times)[int(iters * 0.95)] if iters >= 20 else max(times)
    return f"{name:<40} {iters:>4}x  total={total:7.1f}ms  mean={avg:7.3f}ms  median={median:7.3f}ms  p95={p95:7.3f}ms", avg, median


async def _bench_async(name: str, fn, iters: int = 50) -> tuple[str, float, float]:
    for _ in range(3):
        await fn()
    times: list[float] = []
    for _ in range(iters):
        t0 = time.perf_counter()
        await fn()
        times.append((time.perf_counter() - t0) * 1000.0)
    total = sum(times)
    avg = total / iters
    median = statistics.median(times)
    p95 = sorted(times)[int(iters * 0.95)] if iters >= 20 else max(times)
    return f"{name:<40} {iters:>4}x  total={total:7.1f}ms  mean={avg:7.3f}ms  median={median:7.3f}ms  p95={p95:7.3f}ms", avg, median


# ----------------------------------------------------------------------
# Bench 1: session.save (sync) vs async_save  — long-session hot path
# ----------------------------------------------------------------------

def make_long_session(n_messages: int) -> Session:
    s = Session(key="bench:s1")
    for i in range(n_messages):
        s.messages.append({
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"This is message {i}. " + ("filler text " * 20),
            "timestamp": "2024-01-01T00:00:00",
        })
    return s


def bench_session_save() -> list[tuple[str, float, float]]:
    results = []
    for n in (50, 200, 500):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td)
            mgr = SessionManager(workspace)
            session = make_long_session(n)
            r = _bench(f"session.save (sync) n={n}", lambda: mgr.save(session), iters=30)
            results.append(r)

            async def _do_async():
                await mgr.async_save(session)

            r = asyncio.run(_bench_async(f"session.async_save n={n}", _do_async, iters=30))
            results.append(r)
    return results


def bench_get_history() -> list[tuple[str, float, float]]:
    results = []
    for n in (50, 200, 500):
        session = make_long_session(n)
        r = _bench(f"Session.get_history n={n}", lambda: session.get_history(max_messages=0), iters=300)
        results.append(r)
    return results


# ----------------------------------------------------------------------
# Bench 2: ToolRegistry.get_definitions — per-iteration cost
# ----------------------------------------------------------------------

def bench_tool_definitions() -> list[tuple[str, float, float]]:
    workspace = Path(tempfile.mkdtemp())
    reg = ToolRegistry()
    reg.register(ReadFileTool(workspace=workspace))
    reg.register(WriteFileTool(workspace=workspace))
    reg.register(EditFileTool(workspace=workspace))
    reg.register(ListDirTool(workspace=workspace))
    return [_bench("ToolRegistry.get_definitions x4 tools", reg.get_definitions, iters=2000)]


# ----------------------------------------------------------------------
# Bench 3: estimate_prompt_tokens on long history  — per-iteration cost
# ----------------------------------------------------------------------

def bench_token_estimate() -> list[tuple[str, float, float]]:
    msgs = [{"role": "system", "content": "You are wtbot. " * 100}]
    for i in range(80):
        msgs.append({
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"Message {i}. " + ("Some longer content goes here. " * 30),
        })
    return [_bench("estimate_prompt_tokens 80 msgs", lambda: estimate_prompt_tokens(msgs), iters=100)]


# ----------------------------------------------------------------------
# Bench 4: SkillsLoader.build_skills_summary
# ----------------------------------------------------------------------

def bench_skills_summary() -> list[tuple[str, float, float]]:
    workspace = Path(tempfile.mkdtemp())
    loader = SkillsLoader(workspace)
    return [_bench("SkillsLoader.build_skills_summary", loader.build_skills_summary, iters=200)]


# ----------------------------------------------------------------------
# Bench 5: stream chunk parsing — pydantic dump cost
# ----------------------------------------------------------------------

def bench_parse_chunks() -> list[tuple[str, float, float]]:
    """Simulate pydantic-like SDK chunks (with model_dump) for parser."""
    from wtbot.providers.openai_compat_provider import OpenAICompatProvider

    class _FakeChoice:
        def __init__(self, content: str | None, finish: str | None = None):
            self.delta = SimpleNamespace(content=content, tool_calls=None)
            self.finish_reason = finish

    class _FakeChunk:
        def __init__(self, content: str | None, finish: str | None = None):
            self._content = content
            self._finish = finish
            self.choices = [_FakeChoice(content, finish)] if content is not None else []

        def model_dump(self) -> dict:
            # Pydantic-style dump cost: simulate a non-trivial nested copy
            return {
                "choices": [
                    {
                        "delta": {"content": self._content, "tool_calls": None},
                        "finish_reason": self._finish,
                    }
                ] if self._content is not None else [],
                "usage": None,
            }

    chunks = [_FakeChunk(f"token{i} ") for i in range(800)]
    chunks.append(_FakeChunk(None, "stop"))
    return [_bench("OpenAICompatProvider._parse_chunks 800 chunks",
                   lambda: OpenAICompatProvider._parse_chunks(chunks), iters=30)]


# ----------------------------------------------------------------------
# Run all benches
# ----------------------------------------------------------------------

def main() -> None:
    print("=" * 100)
    print(f"wtbot perf benchmark  Python {sys.version.split()[0]}  {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 100)

    suites = [
        ("session save", bench_session_save),
        ("get history", bench_get_history),
        ("tool definitions", bench_tool_definitions),
        ("token estimate", bench_token_estimate),
        ("skills summary", bench_skills_summary),
        ("parse chunks", bench_parse_chunks),
    ]
    summary: dict[str, float] = {}
    for label, fn in suites:
        print(f"\n--- {label} ---")
        for line, mean_ms, median_ms in fn():
            print(line)
            # Use line prefix as key so before/after rows match
            key = line.split("  ")[0]
            summary[key] = median_ms

    out_path = ROOT / "scripts" / "_last_bench.json"
    if "--save" in sys.argv:
        save_path = ROOT / "scripts" / sys.argv[sys.argv.index("--save") + 1]
        save_path.write_text(json.dumps(summary, indent=2))
        print(f"\nSaved median timings to {save_path}")
    if "--baseline" in sys.argv:
        out_path.write_text(json.dumps(summary, indent=2))
        print(f"\nBaseline saved to {out_path}")


if __name__ == "__main__":
    main()
