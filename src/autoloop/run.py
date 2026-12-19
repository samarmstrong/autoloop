"""Orchestrate a run from a single pinned base commit."""

import hashlib
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from . import judge, storage
from .runners import aliases, auto_judge, execute, parse_output, resolve


def tail(prefix):
    parts = []
    for suffix in (".stdout", ".stderr"):
        with prefix.with_suffix(suffix).open("rb") as stream:
            stream.seek(max(0, stream.seek(0, 2) - 2000))
            parts.append(stream.read().decode(errors="replace"))
    return "\n".join(parts).strip()[-2000:]


def attempt(folder, c, model, objective, base, args, stop):
    dest = folder / c["id"]
    tree = dest / "worktree"
    prefix = dest / "agent"
    prompt = (
        objective
        + "\n\nMake changes only in this worktree. Do not switch branches, push, or modify other checkouts."
    )
    c["exit_code"], c["wall_seconds"] = execute(
        model.command(), tree, prefix, args.timeout, stop, prompt
    )
    _, metrics = parse_output(prefix.with_suffix(".stdout"))
    c.update(metrics)
    if metrics.get("error") and not c["exit_code"]:
        c["exit_code"] = 1
    c.update(storage.snapshot(tree, base, dest))
    for index, command in enumerate(args.check):
        if stop.is_set():
            break
        prefix = dest / f"check-{index + 1}"
        code, duration = execute(["/bin/sh", "-c", command], tree, prefix, args.timeout, stop)
        c["checks"].append(
            dict(command=command, exit_code=code, wall_seconds=duration, tail=tail(prefix))
        )

    c["fingerprint"] = storage.fingerprint(tree)


def prepare(args, names):
    specs = [s for item in args.models for s in item.split(",")]
    models = [resolve(s, names, args.harness) for s in specs]
    candidates = []
    used = set()
    for i, (spec, model) in enumerate(zip(specs, models, strict=True), 1):
        stem = spec if spec in names else f"c{i}"
        name = stem
        while name.lower() in used or name.lower() == "judges":
            name += "-2"
        used.add(name.lower())
        candidates.append(
            dict(
                id=name,
                spec=str(model),
                harness=model.harness,
                model=model.model,
                effort=model.effort,
                checks=[],
                layer1=None,
                layer2=None,
            )
        )
    return models, candidates


def run(args):
    repo = storage.root(args.repo)
    base = storage.git(repo, "rev-parse", "--verify", "--end-of-options", args.base + "^{commit}")
    log = storage.log_path(args, repo)
    if storage.RUNS.resolve().is_relative_to(repo):
        raise ValueError("the run storage directory must be outside the target repository")
    if log.exists() and not log.is_file():
        raise ValueError("log must be a file")
    if storage.dirty(repo, log):
        print("warning: dirty working tree; using committed base only", file=sys.stderr)
    skill = args.skill.expanduser() if args.skill else None
    raw = skill.read_bytes() if skill else b""
    objective = "\n\n".join(filter(None, [raw.decode(), args.prompt]))
    if not objective.strip():
        raise ValueError("provide --skill or --prompt")
    names = aliases(storage.HOME)
    models, candidates = prepare(args, names)
    judges = [resolve(s, names) for s in args.judge]
    if not args.no_judge and not judges:
        default = auto_judge(names)
        if default:
            judges.append(default)
        else:
            print("warning: no judge available", file=sys.stderr)
    now = datetime.now(UTC)
    rid = now.strftime("%Y%m%dT%H%M%S%fZ-") + uuid.uuid4().hex[:8]
    folder = storage.RUNS / rid
    folder.mkdir(mode=0o700, parents=True)
    data = dict(
        schema_version=1,
        run_id=rid,
        timestamp=now.isoformat(),
        repo_name=repo.name,
        repo=str(repo),
        git_dir=storage.git(repo, "rev-parse", "--absolute-git-dir"),
        log=str(log),
        base_commit=base,
        harness_mode="controlled" if args.harness else "native",
        skill_name=skill.name if skill else None,
        skill_sha256=hashlib.sha256(raw).hexdigest() if skill else None,
        objective_sha256=hashlib.sha256(objective.encode()).hexdigest(),
        candidates=candidates,
        judge_models=list(map(str, judges)),
        judge_pick=None,
        human_pick=None,
        status="incomplete",
    )
    stop = threading.Event()
    with storage.locked(folder):
        storage.save(folder, data)
        try:
            for c in candidates:
                dest = folder / c["id"]
                dest.mkdir()
                storage.git(
                    repo,
                    "worktree",
                    "add",
                    "-b",
                    storage.branch(folder, c["id"]),
                    str(dest / "worktree"),
                    base,
                )
            with ThreadPoolExecutor(max_workers=args.max_parallel) as pool:
                tasks = [
                    pool.submit(attempt, folder, c, m, objective, base, args, stop)
                    for c, m in zip(candidates, models, strict=True)
                ]
                try:
                    for task in tasks:
                        task.result()
                except BaseException:
                    stop.set()
                    for task in tasks:
                        task.cancel()
                    raise
            judge.evaluate(folder, data, objective, judges, args.timeout, stop)
            data["status"] = "complete"
        finally:
            storage.save(folder, data, log=data["status"] == "complete")
    return data
