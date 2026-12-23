"""Resolve best-per-family candidates from pareto-router."""

import json
import os
import re
import shlex
import shutil
import subprocess

FAMILY_ALIASES = {
    "anthropic": "claude",
    "claude": "claude",
    "chatgpt": "openai",
    "codex": "openai",
    "gpt": "openai",
    "openai": "openai",
    "gemini": "gemini",
    "google": "gemini",
    "vertex": "gemini",
    "go": "opencode-go",
    "open": "opencode-go",
    "opencode-go": "opencode-go",
    "oss": "opencode-go",
}

FAMILY_POOLS = {
    "claude": ("subs", "payg", "opencode-go"),
    "openai": ("subs", "payg", "opencode-go"),
    "gemini": ("payg", "opencode-go"),
    "opencode-go": ("opencode-go",),
    "deepseek": ("opencode-go", "payg"),
    "qwen": ("opencode-go", "payg"),
    "kimi": ("opencode-go", "payg"),
    "glm": ("opencode-go", "payg"),
    "minimax": ("opencode-go", "payg"),
    "muse": ("opencode-go", "payg"),
    "grok": ("opencode-go", "payg"),
}

HARNESS_EFFORTS = {
    "claude": {"low", "medium", "high", "xhigh", "max"},
    "codex": {"low", "medium", "high", "xhigh", "max"},
    "pi": {"off", "minimal", "low", "medium", "high", "xhigh", "max"},
    "opencode": {"minimal", "low", "medium", "high", "xhigh", "max"},
}


def command():
    override = os.environ.get("AUTOLOOP_PARETO_BIN", "").strip()
    if override:
        parts = shlex.split(override)
        if not parts:
            return None
        return parts if os.path.sep in parts[0] or shutil.which(parts[0]) else None
    binary = shutil.which("pareto-router")
    if binary:
        return [binary]
    npx = shutil.which("npx")
    if npx:
        return [npx, "-y", "pareto-router"]
    return None


def status():
    cmd = command()
    return " ".join(cmd) if cmd else "missing"


def normalize_family(name):
    key = name.strip().lower()
    if not key:
        raise ValueError("empty pareto family")
    return FAMILY_ALIASES.get(key, key)


def matches_family(family, candidate):
    model_id = str(candidate.get("modelId", "")).lower()
    provider = str(candidate.get("provider", "")).lower()
    pool = str(candidate.get("pool", "")).lower()
    if family == "opencode-go":
        return pool == "opencode-go" or provider == "opencode-go"
    if family == "claude":
        return model_id.startswith("claude-")
    if family == "openai":
        return bool(re.match(r"^(gpt-|o[134](?:-|$)|codex)", model_id))
    if family == "gemini":
        return model_id.startswith("gemini-")
    return model_id.startswith(family) or provider == family


def normalize_codex_model(model_id):
    return re.sub(r"^(gpt-\d+)-(\d+)(?=-|$)", r"\1.\2", model_id)


def to_spec(candidate):
    provider = str(candidate["provider"]).lower()
    model_id = str(candidate["modelId"])
    effort = str(candidate.get("effort") or "").lower()
    if provider == "claude-code":
        harness, model = "claude", model_id
    elif provider in ("codex", "openai-codex"):
        harness, model = "codex", normalize_codex_model(model_id)
    elif provider in ("opencode-go", "opencode", "openrouter"):
        harness, model = "opencode", f"{provider}/{model_id}"
    else:
        harness, model = "pi", f"{provider}/{model_id}"
    if effort not in HARNESS_EFFORTS[harness]:
        effort = ""
    return ":".join(filter(None, (harness, model, effort)))


def query(preset=None, weights=None, min_perf=None):
    base = command()
    if not base:
        raise ValueError("pareto-router not found on PATH (install pareto-router or npx)")
    cmd = [*base, "route", "--pool", "all", "--collapse-efforts", "--limit", "100", "--json"]
    if preset:
        cmd += ["--preset", preset]
    if weights:
        cmd += ["--weights", weights]
    if min_perf is not None:
        cmd += ["--min-perf", str(min_perf)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if proc.returncode:
        detail = (proc.stderr or proc.stdout).strip()
        raise ValueError(f"pareto-router failed: {detail or f'exit {proc.returncode}'}")
    try:
        payload = json.loads(proc.stdout)
    except ValueError as exc:
        raise ValueError(f"pareto-router returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("pools"), dict):
        raise ValueError("pareto-router output missing pools")
    return payload


def select_families(families, preset=None, weights=None, pool=None, min_perf=None):
    raw = [item for entry in families for item in entry.split(",") if item.strip()]
    if not raw:
        raise ValueError("provide at least one pareto family")
    normalized = [normalize_family(name) for name in raw]
    payload = query(preset=preset, weights=weights, min_perf=min_perf)
    pools = payload["pools"]
    picks = []
    for family in normalized:
        order = (pool,) if pool else FAMILY_POOLS.get(family, ("subs", "opencode-go", "payg"))
        chosen = None
        for pool_name in order:
            for cand in pools.get(pool_name) or []:
                if matches_family(family, cand):
                    chosen = cand
                    break
            if chosen:
                break
        if not chosen:
            raise ValueError(
                f"no pareto-router candidate for family {family!r} in pools {', '.join(order)}"
            )
        picks.append(
            dict(
                id=family,
                spec=to_spec(chosen),
                meta=dict(
                    family=family,
                    pool=chosen.get("pool"),
                    provider=chosen.get("provider"),
                    model_id=chosen.get("modelId"),
                    effort=chosen.get("effort"),
                    composite_score=chosen.get("compositeScore"),
                    agentic_coding_score=chosen.get("agenticCodingScore"),
                    cost_label=chosen.get("costLabel"),
                    pareto_optimal=chosen.get("paretoOptimal"),
                ),
            )
        )
    meta = dict(
        families=normalized,
        preset=preset,
        weights=payload.get("weights"),
        pool=pool,
        min_perf=min_perf,
        benchlm_generated_at=payload.get("benchlmGeneratedAt"),
        parked_count=payload.get("parkedCount", 0),
    )
    return picks, meta
