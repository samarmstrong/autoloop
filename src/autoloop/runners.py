"""Harness command lines and process lifetime management."""

import json
import os
import re
import shutil
import signal
import subprocess
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Event

HARNESSES = ("codex", "claude", "pi", "opencode")
DEFAULTS = {
    "astra": "codex:gpt-6.3-astra:high",
    "opus": "claude:claude-opus-5-5",
    "fable": "claude:claude-fable-5-2",
    "sonnet": "claude:claude-sonnet-5-5",
    "neon": "pi:google-vertex/gemini-4-neon",
    "deepseek": "opencode:opencode-go/deepseek-v4-pro",
}


def aliases(home: Path):
    path = home / "config.json"
    config = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(config, dict) or not isinstance(config.get("aliases", {}), dict):
        raise ValueError("config.json must contain an aliases object")
    result = DEFAULTS | config.get("aliases", {})
    for key, value in result.items():
        if not re.fullmatch(r"[a-zA-Z0-9][\w-]*", key) or key == "none":
            raise ValueError(f"invalid alias: {key}")
        resolve(value, {})
    return result


@dataclass(frozen=True)
class Model:
    harness: str
    model: str
    effort: str = ""

    def __str__(self):
        return ":".join(filter(None, (self.harness, self.model, self.effort)))

    def command(self, judge=False):
        h, m, e = self.harness, self.model, self.effort
        if h == "codex":
            mode = "read-only" if judge else "workspace-write"
            cmd = [h, "exec", "--json", "--ephemeral", "--sandbox", mode, "--model", m]
            if judge:
                cmd += ["--skip-git-repo-check"]
            if e:
                cmd += ["-c", f'model_reasoning_effort="{e}"']
            return cmd + ["-"]
        if h == "claude":
            cmd = [h, "-p", "--model", m, "--no-session-persistence", "--output-format", "json"]
            cmd += ["--tools", ""] if judge else ["--dangerously-skip-permissions"]
            return cmd + (["--effort", e] if e else [])
        if h == "pi":
            cmd = [h, "-p", "--no-session", "--mode", "json", "--model", m]
            if judge:
                cmd += ["--no-tools", "--no-extensions", "--no-context-files"]
            return cmd + (["--thinking", e] if e else [])
        return [h, "run", "--format", "json", "--model", m] + (["--variant", e] if e else [])


def resolve(spec, names, controlled=None):
    value = names.get(spec, spec) if isinstance(spec, str) else ""
    if not re.fullmatch(r"(codex|claude|pi|opencode):[a-zA-Z0-9_][\w./@+-]*(?::[\w-]+)?", value):
        raise ValueError(f"expected alias or harness:model[:effort], got {spec!r}")
    harness, model, *effort = value.split(":")
    if controlled and "/" not in model:
        if harness == "claude":
            model = "anthropic/" + model
        elif harness == "codex":
            model = ("openai-codex/" if controlled == "pi" else "openai/") + model
    return Model(controlled or harness, model, *effort)


def auto_judge(names):
    for h in HARNESSES:
        if shutil.which(h):
            for spec in names.values():
                if spec.startswith(h + ":"):
                    return resolve(spec, {})
    return None


def execute(cmd, cwd, prefix, timeout, stop: Event, prompt="", env=None):
    """Keep output off pipes. Terminate the whole process group on timeout/cancel."""
    start = time.monotonic()
    with (
        prefix.with_suffix(".stdout").open("wb") as out,
        prefix.with_suffix(".stderr").open("wb") as err,
    ):
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=err,
                env=env,
                start_new_session=True,
            )
        except OSError as exc:
            err.write(str(exc).encode())
            return 127, 0.0
        try:
            data = prompt.encode()
            while not stop.is_set():
                if timeout:
                    remaining = timeout - (time.monotonic() - start)
                    if remaining <= 0:
                        break
                    step = min(0.3, remaining)
                else:
                    step = 0.3
                try:
                    proc.communicate(data, timeout=step)
                    return proc.returncode, round(time.monotonic() - start, 3)
                except subprocess.TimeoutExpired:
                    data = None
            err.write(b"\nCancelled\n" if stop.is_set() else b"\nTimed out\n")
            return 130 if stop.is_set() else 124, round(time.monotonic() - start, 3)
        finally:
            if proc.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                    time.sleep(0.15)
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except PermissionError:
                        # macOS returns EPERM for a group containing only zombies.
                        if proc.poll() is None:
                            proc.kill()
                proc.wait()
                proc.stdin.close()


def parse_output(path):
    """Read terminal events only, avoiding duplicate usage from streaming deltas."""
    metrics = {}
    messages = []

    def add(key, value):
        if isinstance(value, (int, float)):
            metrics[key] = metrics.get(key, 0) + value

    with path.open(errors="replace") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("type")
            item = event.get("item") or {}
            part = event.get("part") or {}
            message = event.get("message") or {}
            usage = {}
            if event.get("is_error") or kind in ("error", "turn.failed"):
                metrics["error"] = True
            if "winner" in event:
                messages = [line]
            elif kind == "result":
                messages = [event.get("result", "")]
                add("cost_usd", event.get("total_cost_usd"))
                usage = event.get("usage")
            elif kind == "item.completed" and item.get("type") == "agent_message":
                messages = [item.get("text", "")]
            elif kind == "turn.completed":
                usage = event.get("usage")
            elif kind == "message_end" and message.get("role") == "assistant":
                messages = [
                    p.get("text", "") for p in message.get("content", []) if p.get("type") == "text"
                ]
                if message.get("stopReason") in ("error", "aborted"):
                    metrics["error"] = True
                usage = message.get("usage")
                if usage:
                    add("cost_usd", (usage.get("cost") or {}).get("total"))
            elif kind == "text":
                messages.append(part.get("text", ""))
            elif kind == "step_finish":
                usage = part.get("tokens")
                add("cost_usd", part.get("cost"))
            if usage:
                for key in ("input", "output"):
                    add(key + "_tokens", usage.get(key + "_tokens", usage.get(key)))
    return "".join(messages), metrics
