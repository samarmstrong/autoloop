import json
from threading import Event

import pytest

from autoloop import judge, pareto, runners
from autoloop.report import aggregate


@pytest.mark.parametrize(
    ("spec", "flag", "mode"),
    [
        ("codex:test:high", "-c", "exec"),
        ("claude:test:high", "--effort", "-p"),
        ("pi:test:high", "--thinking", "-p"),
        ("opencode:p/test:high", "--variant", "run"),
    ],
)
def test_commands(spec, flag, mode):
    model = runners.resolve(spec, {})
    cmd = model.command()
    assert cmd[1] == mode and flag in cmd and "--model" in cmd
    assert model.command(True)[1] == mode
    assert str(model) == spec


@pytest.mark.parametrize(
    ("event", "metrics"),
    [
        (
            dict(type="turn.completed", usage=dict(input_tokens=10, output_tokens=5)),
            {"input_tokens": 10, "output_tokens": 5},
        ),
        (
            dict(type="result", result="ok", total_cost_usd=1.2, usage={"input_tokens": 4}),
            {"input_tokens": 4, "cost_usd": 1.2},
        ),
        (
            dict(
                type="message_end",
                message=dict(
                    role="assistant",
                    content=[dict(type="text", text="ok")],
                    usage=dict(input=3, output=6, cost={"total": 0.2}),
                ),
            ),
            {"input_tokens": 3, "output_tokens": 6, "cost_usd": 0.2},
        ),
        (
            dict(type="step_finish", part=dict(tokens=dict(input=10, output=1), cost=2)),
            {"input_tokens": 10, "output_tokens": 1, "cost_usd": 2},
        ),
        (dict(type="result", is_error=True), {"error": True}),
    ],
)
def test_metrics(tmp_path, event, metrics):
    path = tmp_path / "out"
    path.write_text("noise\n" + json.dumps(event))
    assert runners.parse_output(path)[1] == metrics


def test_shuffle_and_source_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(judge.random, "shuffle", lambda order: order.reverse())
    candidates = []
    for name in ("first", "second"):
        candidates.append(
            dict(
                id=name,
                model="private-" + name,
                spec="pi:private-" + name,
                diff_stat=name + " pi",
                checks=[],
                exit_code=0,
            )
        )
        (tmp_path / name).mkdir()
        (tmp_path / name / "patch.diff").write_text(
            "diff --git a/d.md b/d.md\n" + "+docs\n" * 10000 + "diff --git a/x.py b/x.py\n+code\n"
        )
    prompt, mapping = judge.ballot(tmp_path, "Improve private-first with codex", candidates)
    assert mapping == {"Candidate A": "second", "Candidate B": "first"}
    assert "private-" not in prompt and "codex" not in prompt
    assert prompt.index("+code") < prompt.index("+docs")
    assert "[diff truncated]" in prompt


def rating():
    return dict(
        layer1=dict(
            primary_category="tests",
            secondary_categories=[],
            stated_intent="Test.",
            scope_discipline="moderate",
        ),
        layer2=dict(
            intent_achieved=1,
            code_quality=2,
            regression_risk="high",
            bloat_or_churn=True,
            proxy_gaming=False,
            summary="Fail.",
        ),
    )


def test_validate_then_unmap():
    mapping = {"Candidate A": "b", "Candidate B": "a"}
    result = dict(
        ranking=list(mapping),
        winner="Candidate A",
        rationale="good",
        candidates={k: rating() for k in mapping},
    )
    assert judge.parse(json.dumps(result), mapping)["winner"] == "b"
    assert judge.parse("```json\n" + json.dumps(result) + "\n```", mapping)["winner"] == "b"
    for change in ({"ranking": ["Candidate A"]}, {"winner": "Candidate B"}, {"winner": "a"}):
        with pytest.raises(ValueError):
            judge.parse(json.dumps(result | change), mapping)
    result["candidates"]["Candidate A"]["layer2"]["code_quality"] = True
    with pytest.raises(ValueError):
        judge.parse(json.dumps(result), mapping)


def test_missing_binary(tmp_path):
    code, _ = runners.execute(
        ["definitely-no-such-cli"], tmp_path, tmp_path / "missing", 1, Event()
    )
    assert code == 127 and (tmp_path / "missing.stderr").stat().st_size


@pytest.mark.parametrize("timeout", [None, 0])
def test_no_timeout_runs_to_completion(tmp_path, timeout):
    code, _ = runners.execute(
        ["/bin/sh", "-c", "echo ok"], tmp_path, tmp_path / f"notimeout-{timeout}", timeout, Event()
    )
    assert code == 0 and (tmp_path / f"notimeout-{timeout}.stdout").read_text() == "ok\n"


def test_mixed_decisions():
    runs = []
    for i, (category, pick, human) in enumerate(
        [("tests", "a", "a"), ("feature", "none", "none"), (None, None, None)]
    ):
        c = dict(
            id="a",
            spec="pi:x",
            checks=[],
            layer1={"primary_category": category} if category else None,
            wall_seconds=[1, 9, 3][i],
            insertions=i,
            deletions=1,
        )
        runs.append(dict(run_id=str(i), judge_pick=pick, human_pick=human, candidates=[c]))
    stats = aggregate(runs)
    assert stats["agreement_pct"] == 100
    assert stats["priorities"]["pi:x"]["tests"] == 50
    score = stats["scorecard"]["pi:x"]
    assert score["median_seconds"] == 3 and score["median_lines"] == 2
    assert score["judge_win_pct"] == score["human_merge_pct"] == 50
    assert score["check_pass_pct"] is None


def test_pareto_family_selection(monkeypatch):
    sample = {
        "weights": {"performance": 80, "cost": 12, "time": 8},
        "benchlmGeneratedAt": "2026-12-23T00:00:00Z",
        "parkedCount": 1,
        "pools": {
            "opencode-go": [
                {
                    "pool": "opencode-go",
                    "provider": "opencode-go",
                    "modelId": "gemini-4-argon",
                    "effort": "high",
                    "compositeScore": 82.0,
                    "agenticCodingScore": 79.9,
                    "costLabel": "2.8%/t",
                    "paretoOptimal": True,
                },
                {
                    "pool": "opencode-go",
                    "provider": "opencode-go",
                    "modelId": "claude-haiku-5-5",
                    "effort": "max",
                    "compositeScore": 74.5,
                    "agenticCodingScore": 73.5,
                    "costLabel": "0.2%/t",
                    "paretoOptimal": False,
                },
                {
                    "pool": "opencode-go",
                    "provider": "opencode-go",
                    "modelId": "deepseek-v4.1-flash",
                    "effort": "max",
                    "compositeScore": 80.5,
                    "agenticCodingScore": 72.4,
                    "costLabel": "0.01%/t",
                    "paretoOptimal": True,
                },
            ],
            "subs": [
                {
                    "pool": "subs",
                    "provider": "claude-code",
                    "modelId": "claude-opus-5-6",
                    "effort": "high",
                    "compositeScore": 83.9,
                    "agenticCodingScore": 91.8,
                    "costLabel": "0.27x quota",
                    "paretoOptimal": True,
                },
                {
                    "pool": "subs",
                    "provider": "codex",
                    "modelId": "gpt-6-3-astra",
                    "effort": "max",
                    "compositeScore": 79.4,
                    "agenticCodingScore": 91.3,
                    "costLabel": "0.96x quota",
                    "paretoOptimal": False,
                },
            ],
            "payg": [
                {
                    "pool": "payg",
                    "provider": "google-vertex",
                    "modelId": "gemini-4-neon",
                    "effort": "xhigh",
                    "compositeScore": 76.6,
                    "agenticCodingScore": 88.9,
                    "costLabel": "$0.324/t",
                    "paretoOptimal": True,
                }
            ],
        },
    }
    monkeypatch.setattr(pareto, "query", lambda **_: sample)
    picks, meta = pareto.select_families(["anthropic,chatgpt", "google", "deepseek"], preset="hard")
    assert [p["id"] for p in picks] == ["claude", "openai", "gemini", "deepseek"]
    assert [p["spec"] for p in picks] == [
        "claude:claude-opus-5-6:high",
        "codex:gpt-6.3-astra:max",
        "pi:google-vertex/gemini-4-neon:xhigh",
        "opencode:opencode-go/deepseek-v4.1-flash:max",
    ]
    assert meta["parked_count"] == 1
    with pytest.raises(ValueError, match="no pareto-router candidate"):
        pareto.select_families(["nonexistent"])


def test_excerpt_fair_allocation_across_source_files(tmp_path):
    patch = tmp_path / "patch.diff"
    patch.write_text(
        "diff --git a/src/a_big.ts b/src/a_big.ts\n"
        + "+export const big = 1;\n"
        + "+// filler line\n" * 400
        + "diff --git a/src/b_small.ts b/src/b_small.ts\n"
        + "+export const small = 2;\n"
        + "diff --git a/src/c_page.ts b/src/c_page.ts\n"
        + "+export function renderStatusPage() { return '<html/>'; }\n"
        + "+// css filler\n" * 400
        + "diff --git a/test/page.test.ts b/test/page.test.ts\n"
        + "+expect(1).toBe(1);\n"
    )
    out = judge.excerpt(patch, 2500)
    assert "a_big.ts" in out
    assert "export const small = 2;" in out
    assert "renderStatusPage" in out
    assert "[file truncated]" in out
    assert "[diff truncated]" in out


def test_ballot_includes_redacted_criteria(tmp_path):
    (tmp_path / "first").mkdir()
    (tmp_path / "first" / "patch.diff").write_text("diff --git a/x.py b/x.py\n+1\n")
    candidates = [
        dict(
            id="first", model="secret-x", spec="pi:secret-x", diff_stat="1", checks=[], exit_code=0
        )
    ]
    prompt, _ = judge.ballot(
        tmp_path, "Build status page", candidates, criteria="Prefer secret-x visual polish"
    )
    payload = json.loads(prompt.split("\n")[-1])
    assert payload["judge_criteria"] == "Prefer [redacted] visual polish"


def test_load_config_defaults_and_validation(tmp_path):
    empty = runners.load_config(tmp_path)
    assert empty["judges"] == []
    assert empty["pareto_families"] == []
    assert empty["pareto_preset"] is None
    assert empty["pareto_judges"] == []
    assert empty["pareto_judge_preset"] is None
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "aliases": {"fast": "claude:claude-sonnet-5-6:high"},
                "judges": ["fast"],
                "pareto_families": ["claude", "openai", "gemini"],
                "pareto_preset": "hard",
                "pareto_judges": ["claude", "openai", "gemini"],
                "pareto_judge_preset": "balanced",
            }
        )
    )
    cfg = runners.load_config(tmp_path)
    assert [str(j) for j in cfg["judges"]] == ["claude:claude-sonnet-5-6:high"]
    assert cfg["pareto_families"] == ["claude", "openai", "gemini"]
    assert cfg["pareto_preset"] == "hard"
    assert cfg["pareto_judges"] == ["claude", "openai", "gemini"]
    assert cfg["pareto_judge_preset"] == "balanced"
    for bad in (
        {"judges": "sonnet"},
        {"judges": ["invalid-spec"]},
        {"pareto_families": "claude"},
        {"pareto_families": [""]},
        {"pareto_preset": ""},
        {"pareto_judges": "claude"},
        {"pareto_judges": [""]},
        {"pareto_judge_preset": ""},
    ):
        (tmp_path / "config.json").write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            runners.load_config(tmp_path)
