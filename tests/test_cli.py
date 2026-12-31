"""Exercise installed entry point and real Git with only the model CLIs replaced."""

import hashlib
import json
import os
import subprocess
import sys
import time

import pytest

from autoloop import storage

FAKE = r"""
import json,sys,time,os,subprocess
from pathlib import Path
model=sys.argv[sys.argv.index("--model")+1]
prompt=sys.stdin.read()
if prompt.startswith("Inspect the review workspace"):
    if model=="broken":
        print("invalid JSON")
        sys.exit()
    leaks=("astra","opus","codex","claude","opencode","secret-model")
    assert not any(x in prompt.lower() for x in leaks)
    obj=Path("objective.md").read_text()
    assert "Improve" in obj and not any(x in obj.lower() for x in leaks)
    assert Path("base/tracked").read_text()=="base\n"
    manifest=json.loads(Path("manifest.json").read_text())
    answers={}
    for key,c in manifest["candidates"].items():
        diff=Path(c["patch"]).read_text()
        assert not any(x in diff.lower() for x in leaks)
        tree_tracked=Path(c["tree"],"tracked").read_text()
        first="alpha" in diff and "alpha" in tree_tracked
        if c["checks"]:
            assert c["checks"][0]["exit_code"] == (0 if first else 1)
            chk=Path(c["checks"][0]["log"]).read_text()
            assert not any(x in chk.lower() for x in leaks)
        a=dict(primary_category="tests" if first else "docs",secondary_categories=[],
               scope_discipline="focused",stated_intent="Add coverage.")
        b=dict(intent_achieved=4,code_quality=5,regression_risk="low",
               bloat_or_churn=False,proxy_gaming=False,summary="Small.")
        answers[key]=dict(layer1=a,layer2=b)
    order=sorted(answers,key=lambda x:answers[x]["layer1"]["primary_category"]!="tests")
    print(json.dumps(dict(type="result",result=json.dumps(dict(candidates=answers,ranking=order,
          winner=order[0],rationale="It passes.")))))
    sys.exit()
assert "Improve" in prompt
if model=="timeout":
    subprocess.Popen(["sh","-c","sleep 2; touch late"])
    time.sleep(10)
if model=="failure":
    sys.exit(3)
if "Barrier" in prompt:
    markers=Path.home()/"markers"
    markers.mkdir(exist_ok=True)
    (markers/model.split("/")[-1]).touch()
    for _ in range(200):
        if len(list(markers.iterdir()))>=2:
            break
        time.sleep(.02)
    else:
        sys.exit(5)
text="alpha" if "astra" in model or "secret-model" in model else "beta"
assert Path("tracked").read_text()=="base\n"
Path("tracked").write_text(text+"\n")
Path("new file").write_text("new\n")
Path("image").write_bytes(b"\0data")
if "Commit" in prompt:
    subprocess.run(["git","commit","-am","candidate"],check=True)
print(json.dumps(dict(type="turn.completed",usage={"input_tokens":12,"output_tokens":8})))
print("ok",file=sys.stderr)
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    for binary in ("pi", "opencode", "claude", "codex"):
        path = tmp_path / binary
        path.write_text("#!" + sys.executable + "\n" + FAKE)
        path.chmod(0o755)
    repo = tmp_path / "test repo"
    repo.mkdir()
    monkeypatch.chdir(repo)
    storage.git(repo, "init", "-b", "main")
    storage.git(repo, "config", "user.name", "Test")
    storage.git(repo, "config", "user.email", "test@example.org")
    (repo / "tracked").write_text("base\n")
    storage.git(repo, "add", ".")
    storage.git(repo, "commit", "-m", "base")
    return repo


def cli(*args, code=0):
    p = subprocess.run(["autoloop", *args], text=True, capture_output=True, timeout=20)
    assert p.returncode == code, (p.stdout, p.stderr)
    return p


def read(*args, code=0):
    result = cli(*args, "--json", code=code)
    assert result.stdout, result.stderr
    return json.loads(result.stdout)


def test_lifecycle(project, tmp_path):
    skill = tmp_path / "objective.md"
    skill.write_text("Improve tests")
    (project / "tracked").write_text("dirty\n")
    result = cli(
        "run",
        "--skill",
        skill,
        "--prompt",
        "Barrier Commit",
        "--models",
        "astra,opus",
        "--check",
        "echo codex claude; grep alpha tracked",
        "--check",
        "touch generated",
        "--judge",
        "claude:reviewer",
        "--judge",
        "pi:reviewer",
        "--max-parallel",
        "2",
        "--json",
    )
    assert "dirty" in result.stderr
    data = json.loads(result.stdout)
    rid = data["run_id"]
    folder = tmp_path / ".autoloop" / "runs" / rid
    assert data["skill_sha256"] == hashlib.sha256(skill.read_bytes()).hexdigest()
    assert data["human_pick"] is None and data["judge_pick"] == "astra"
    assert data["harness_mode"] == "native"
    assert data["schema_version"] == 1
    assert len(data["judgments"]) == 2
    assert (project / "tracked").read_text() == "dirty\n"
    assert not (project / "new file").exists()
    for c in data["candidates"]:
        assert c["input_tokens"] == 12 and c["output_tokens"] == 8
        assert c["files_changed"] == 3 and c["insertions"] == 2 and c["deletions"] == 1
        assert c["layer2"]["code_quality"] == 5
        assert (folder / c["id"] / "agent.stderr").read_text() == "ok\n"
    patch = cli("diff", "--latest", "astra").stdout
    assert "new file" in patch and "GIT binary patch" in patch and "generated" not in patch
    assert "+alpha" in patch
    assert "It passes." in cli("inspect", rid, "--markdown").stdout
    assert "dirty" in cli("apply", rid, "astra", code=1).stderr
    assert read("inspect", "--latest")["human_pick"] is None
    storage.git(project, "restore", "tracked")
    cli("apply", rid, "astra", "--note", "ready", "--branch", "review")
    assert (project / "tracked").read_text() == "alpha\n"
    assert (project / "image").read_bytes() == b"\0data"
    assert storage.git(project, "branch", "--show-current") == "review"
    assert read("inspect", rid)["note"] == "ready"
    stats = read("stats")
    a, b = [c["spec"] for c in data["candidates"]]
    assert stats["runs"] == 1 and stats["agreement_pct"] == 100
    assert stats["priorities"][a]["tests"] == 100 and stats["priorities"][b]["docs"] == 100
    for field in ("check_pass_pct", "human_merge_pct", "judge_win_pct"):
        assert stats["scorecard"][a][field] == 100 and stats["scorecard"][b][field] == 0
    assert stats["scorecard"][a]["median_lines"] == 3
    cli("pick", rid, "none")
    assert read("stats")["agreement_pct"] == 0
    assert read("inspect", rid)["human_pick"] == "none"
    assert (project / "tracked").read_text() == "alpha\n"
    assert "review" in storage.git(project, "branch")
    cli("clean", "--older-than", "7d")
    assert (folder / "astra" / "worktree").exists()
    cli("clean", "--run", rid)
    assert not (folder / "astra" / "worktree").exists()
    assert "autoloop/" not in storage.git(project, "branch")
    assert cli("diff", rid, "astra").stdout == patch
    assert read("stats")["runs"] == 1
    cli("clean", "--all")


@pytest.mark.parametrize("harness", ["pi", "opencode"])
def test_local_and_controlled(project, tmp_path, harness):
    home = tmp_path / ".autoloop"
    home.mkdir()
    (home / "config.json").write_text('{"aliases":{"astra":"codex:secret-model:high"}}')
    data = read(
        "run",
        "--prompt",
        "Improve",
        "--candidates",
        "astra",
        "claude:custom",
        "--harness",
        harness,
        "--no-judge",
        "--local-log",
    )
    assert data["harness_mode"] == "controlled" and data["judge_pick"] is None
    assert all(c["harness"] == harness for c in data["candidates"])
    assert "secret-model" in data["candidates"][0]["spec"]
    assert not (home / "runs.jsonl").exists()
    assert read("stats")["runs"] == 0
    assert read("stats", "--local-log")["agreement_pct"] is None
    cli("apply", "--latest", "astra")
    assert read("inspect", "--latest")["human_pick"] == "astra"
    assert read("stats", "--local-log")["runs"] == 1
    assert "Layer 1" in cli("stats", "--local-log", "--markdown").stdout


def test_failed_agent_and_judge(project, tmp_path):
    log = tmp_path / "sample.jsonl"
    data = read(
        "run",
        "--models",
        "pi:failure",
        "--prompt",
        "Improve",
        "--judge",
        "claude:broken",
        "--log",
        log,
        code=1,
    )
    assert data["candidates"][0]["exit_code"] == 3
    assert data["judge_pick"] is None and "error" in data["judgments"][0]
    assert "empty patch" in cli("apply", "--latest", "c1", code=1).stderr
    cli("pick", "--latest", "none")
    assert read("stats", "--log", log)["scorecard"]["pi:failure"]["human_merge_pct"] == 0


def test_timeout_kills_process_group(project):
    data = read(
        "run",
        "--models",
        "pi:timeout",
        "--prompt",
        "Improve",
        "--timeout",
        "1",
        "--no-judge",
        code=1,
    )
    assert data["candidates"][0]["exit_code"] == 124
    time.sleep(1.1)
    tree = project.parent / ".autoloop" / "runs" / data["run_id"] / "c1" / "worktree"
    assert not (tree / "late").exists()


def test_automatic_judge_and_base(project):
    (project / "tracked").write_text("changed\n")
    storage.git(project, "commit", "-am", "change")
    data = read(
        "run", "--base", "HEAD~", "--prompt", "Improve", "--models", "astra", "--check", "true"
    )
    assert data["judge_pick"] == "astra"
    cli("apply", "--latest", "astra", code=1)
    assert (project / "tracked").read_text() == "changed\n"
    assert not storage.git(project, "status", "--porcelain")
    assert read("inspect", "--latest")["human_pick"] is None


def test_invalid_and_moved_branch(project):
    cli("run", "--models", "astra", code=1)
    cli("run", "--models", "../bad", "--prompt", "Improve", code=1)
    data = read("run", "--models", "astra", "--prompt", "Improve", "--no-judge")
    cli("pick", "--latest", "../bad", code=1)
    tree = project.parent / ".autoloop" / "runs" / data["run_id"] / "astra" / "worktree"
    storage.git(tree, "commit", "-m", "save")
    assert "branch moved" in cli("clean", "--all", code=1).stderr
    assert tree.is_dir()


def test_cleanup_preserves_later_edits(project):
    data = read("run", "--models", "astra", "--prompt", "Improve", "--no-judge")
    tree = project.parent / ".autoloop" / "runs" / data["run_id"] / "astra" / "worktree"
    (tree / "personal").write_text("keep")
    assert "worktree changed" in cli("clean", "--all", code=1).stderr
    assert (tree / "personal").read_text() == "keep"


def test_log_cannot_overwrite_tracked_file(project):
    cli("run", "--prompt", "Improve", "--models", "astra", "--log", "tracked", code=1)
    assert (project / "tracked").read_text() == "base\n"


def test_pareto_families_dry_run_and_execute(project, tmp_path):
    stub = tmp_path / "pareto-router"
    stub.write_text(
        "#!"
        + sys.executable
        + "\nimport json\n"
        + "print(json.dumps({\n"
        + '  "weights": {"performance": 80, "cost": 12, "time": 8},\n'
        + '  "benchlmGeneratedAt": "2026-12-23T00:00:00Z",\n'
        + '  "parkedCount": 0,\n'
        + '  "pools": {\n'
        + '    "subs": [\n'
        + '      {"pool":"subs","provider":"claude-code","modelId":"claude-opus-5-6","effort":"high",'
        + '"compositeScore":83.9,"agenticCodingScore":91.8,"costLabel":"0.27x quota","paretoOptimal":True},\n'
        + '      {"pool":"subs","provider":"codex","modelId":"gpt-6.3-astra","effort":"max",'
        + '"compositeScore":79.4,"agenticCodingScore":91.3,"costLabel":"0.96x quota","paretoOptimal":False}\n'
        + "    ],\n"
        + '    "payg": [\n'
        + '      {"pool":"payg","provider":"google-vertex","modelId":"gemini-4-neon","effort":"xhigh",'
        + '"compositeScore":76.6,"agenticCodingScore":88.9,"costLabel":"$0.324/t","paretoOptimal":True}\n'
        + "    ]\n"
        + "  }\n"
        + "}))\n"
    )
    stub.chmod(0o755)
    plan = read(
        "run",
        "--pareto-families",
        "claude,openai,gemini",
        "--pareto-preset",
        "hard",
        "--prompt",
        "Improve",
        "--check",
        "true",
        "--dry-run",
    )
    assert plan["dry_run"] is True
    assert [c["id"] for c in plan["candidates"]] == ["claude", "openai", "gemini"]
    assert [c["spec"] for c in plan["candidates"]] == [
        "claude:claude-opus-5-6:high",
        "codex:gpt-6.3-astra:max",
        "pi:google-vertex/gemini-4-neon:xhigh",
    ]
    assert not (tmp_path / ".autoloop" / "runs").exists()
    data = read(
        "run",
        "--pareto-families",
        "claude,openai,gemini",
        "--pareto-preset",
        "hard",
        "--prompt",
        "Improve",
        "--setup",
        'test -f "$AUTOLOOP_REPO/tracked" && echo ready > ../setup.ok',
        "--check",
        "grep alpha tracked",
        "--no-judge",
    )
    assert [c["id"] for c in data["candidates"]] == ["claude", "openai", "gemini"]
    assert data["pareto"]["preset"] == "hard"
    assert data["candidates"][0]["pareto"]["agentic_coding_score"] == 91.8
    assert (
        tmp_path / ".autoloop" / "runs" / data["run_id"] / "claude" / "setup.ok"
    ).read_text() == "ready\n"


def test_rejudge_and_judge_criteria(project, tmp_path):
    data = read(
        "run",
        "--models",
        "astra,opus",
        "--prompt",
        "Improve",
        "--check",
        "grep alpha tracked",
        "--no-judge",
    )
    rid = data["run_id"]
    folder = tmp_path / ".autoloop" / "runs" / rid
    assert (folder / "objective.txt").read_text() == "Improve"
    assert data["judge_pick"] is None
    rejudged = read(
        "rejudge",
        rid,
        "--judge",
        "claude:reviewer",
        "--judge-criteria",
        "Weight visual craft alongside reliability.",
    )
    assert rejudged["judge_pick"] == "astra"
    assert rejudged["judge_criteria"] == "Weight visual craft alongside reliability."
    assert (folder / "judges" / "1" / "manifest.json").is_file()
    assert not (folder / "judges" / "1" / "workspace").exists()
    assert not (folder / "judges" / "_base").exists()
    rejudged2 = read("rejudge", "--latest", "--judge", "pi:reviewer")
    assert rejudged2["judge_pick"] == "astra"
    assert (folder / "judges-2" / "1").is_dir()
    assert read("inspect", rid)["judge_models"] == ["pi:reviewer"]


def test_config_default_judges_and_pareto_families(project, tmp_path):
    stub = tmp_path / "pareto-router"
    stub.write_text(
        "#"
        + "!"
        + sys.executable
        + "\nimport json, sys\n"
        + "args = sys.argv[1:]\n"
        + "preset = args[args.index('--preset') + 1] if '--preset' in args else 'balanced'\n"
        + "subs = (\n"
        + '  [{"pool":"subs","provider":"claude-code","modelId":"claude-opus-5-6","effort":"high"},\n'
        + '   {"pool":"subs","provider":"codex","modelId":"gpt-6.3-astra","effort":"max"}]\n'
        + "  if preset == 'hard' else\n"
        + '  [{"pool":"subs","provider":"claude-code","modelId":"claude-sonnet-5-6","effort":"high"},\n'
        + '   {"pool":"subs","provider":"codex","modelId":"gpt-6.2-sol","effort":"high"}]\n'
        + ")\n"
        + "payg = [{'pool':'payg','provider':'google-vertex','modelId':'gemini-4-neon','effort':'xhigh' if preset == 'hard' else 'high'}]\n"
        + "print(json.dumps({\n"
        + '  "weights": {"performance": 80, "cost": 12, "time": 8},\n'
        + '  "benchlmGeneratedAt": "2026-12-23T00:00:00Z",\n'
        + '  "parkedCount": 0,\n'
        + '  "pools": {"subs": subs, "payg": payg}\n'
        + "}))\n"
    )
    stub.chmod(0o755)
    home = tmp_path / ".autoloop"
    home.mkdir()
    (home / "config.json").write_text(
        json.dumps(
            {
                "pareto_families": ["claude", "openai", "gemini"],
                "pareto_preset": "hard",
                "pareto_judges": ["claude", "openai", "gemini"],
                "pareto_judge_preset": "balanced",
            }
        )
    )
    doc = cli("doctor").stdout
    assert "Default families claude, openai, gemini (preset=hard)" in doc
    assert "Default judges pareto: claude, openai, gemini (preset=balanced)" in doc
    plan = read("run", "--prompt", "Improve", "--check", "true", "--dry-run")
    assert [c["id"] for c in plan["candidates"]] == ["claude", "openai", "gemini"]
    assert plan["pareto"]["preset"] == "hard"
    assert [c["spec"] for c in plan["candidates"]] == [
        "claude:claude-opus-5-6:high",
        "codex:gpt-6.3-astra:max",
        "pi:google-vertex/gemini-4-neon:xhigh",
    ]
    assert plan["judge_models"] == [
        "claude:claude-sonnet-5-6:high",
        "codex:gpt-6.2-sol:high",
        "pi:google-vertex/gemini-4-neon:high",
    ]
    # Explicit --models does not pull in default pareto_families; --pareto-weights skips default preset.
    explicit = read("run", "--models", "astra", "--prompt", "Improve", "--dry-run")
    assert [c["id"] for c in explicit["candidates"]] == ["astra"]
    assert "pareto" not in explicit
    assert len(explicit["judge_models"]) == 3
    weighted = read(
        "run", "--pareto-weights", "60,30,10", "--prompt", "Improve", "--no-judge", "--dry-run"
    )
    assert weighted["pareto"]["preset"] is None
    assert weighted["judge_models"] == []
    # --no-judge conflicts with --pareto-judges.
    assert (
        "--no-judge"
        in cli(
            "run",
            "--models",
            "astra",
            "--prompt",
            "Improve",
            "--pareto-judges",
            "claude",
            "--no-judge",
            code=1,
        ).stderr
    )
    # A run executed with --no-judge falls back to config pareto_judges on rejudge,
    # and --pareto-judges on rejudge overrides the panel dynamically.
    no_judge = read(
        "run",
        "--models",
        "astra,opus",
        "--prompt",
        "Improve",
        "--check",
        "grep alpha tracked",
        "--no-judge",
    )
    rejudged = read("rejudge", no_judge["run_id"])
    assert rejudged["judge_models"] == [
        "claude:claude-sonnet-5-6:high",
        "codex:gpt-6.2-sol:high",
        "pi:google-vertex/gemini-4-neon:high",
    ]
    assert rejudged["judge_pick"] == "astra"
    override = read(
        "rejudge",
        no_judge["run_id"],
        "--pareto-judges",
        "claude,gemini",
        "--pareto-judge-preset",
        "hard",
    )
    assert override["judge_models"] == [
        "claude:claude-opus-5-6:high",
        "pi:google-vertex/gemini-4-neon:xhigh",
    ]
