import json
from threading import Event

import pytest

from autoloop import judge, runners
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
