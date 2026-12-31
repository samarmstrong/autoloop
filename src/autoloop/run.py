"""Orchestrate a run from a single pinned base commit."""

import hashlib
import os
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from . import judge, pareto, storage
from .runners import auto_judge, execute, load_config, parse_output, resolve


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


def prepare(args, names, cfg=None):
    entries = []
    pareto_meta = None
    cfg = cfg or {}
    families = getattr(args, "pareto_families", None) or []
    if not families and not (args.models or []):
        families = cfg.get("pareto_families") or []
    if families:
        preset = args.pareto_preset
        if preset is None and not args.pareto_weights:
            preset = cfg.get("pareto_preset")
        picks, pareto_meta = pareto.select_families(
            families,
            preset=preset,
            weights=args.pareto_weights,
            pool=args.pareto_pool,
            min_perf=args.pareto_min_perf,
        )
        for pick in picks:
            entries.append((pick["id"], pick["spec"], pick["meta"]))
    for item in args.models or []:
        for spec in item.split(","):
            if spec.strip():
                entries.append((None, spec.strip(), None))
    if not entries:
        raise ValueError("provide --models or --pareto-families")
    models = [resolve(spec, names, args.harness) for _, spec, _ in entries]
    candidates = []
    used = set()
    for i, ((stem, spec, meta), model) in enumerate(zip(entries, models, strict=True), 1):
        base_id = stem or (spec if spec in names else f"c{i}")
        name = base_id
        while name.lower() in used or name.lower() == "judges":
            name += "-2"
        used.add(name.lower())
        entry = dict(
            id=name,
            spec=str(model),
            harness=model.harness,
            model=model.model,
            effort=model.effort,
            checks=[],
            layer1=None,
            layer2=None,
        )
        if meta is not None:
            entry["pareto"] = meta
        candidates.append(entry)
    return models, candidates, pareto_meta


def resolve_judges(args, cfg, names, saved=None):
    pareto_judges = getattr(args, "pareto_judges", None) or []
    judge_preset = getattr(args, "pareto_judge_preset", None)
    if getattr(args, "no_judge", False):
        if args.judge or pareto_judges:
            raise ValueError("--no-judge cannot be combined with --judge or --pareto-judges")
        return []
    judges = []
    if pareto_judges or args.judge:
        if pareto_judges:
            preset = judge_preset if judge_preset is not None else cfg.get("pareto_judge_preset")
            picks, _ = pareto.select_families(pareto_judges, preset=preset)
            judges.extend(resolve(pick["spec"], names) for pick in picks)
        judges.extend(resolve(spec, names) for spec in args.judge)
        return judges
    if saved:
        return [resolve(spec, names) for spec in saved]
    if cfg.get("pareto_judges") or cfg.get("judges"):
        if cfg.get("pareto_judges"):
            preset = judge_preset if judge_preset is not None else cfg.get("pareto_judge_preset")
            picks, _ = pareto.select_families(cfg["pareto_judges"], preset=preset)
            judges.extend(resolve(pick["spec"], names) for pick in picks)
        judges.extend(cfg.get("judges") or [])
        return judges
    default = auto_judge(names)
    return [default] if default else []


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
    cfg = load_config(storage.HOME)
    names = cfg["aliases"]
    models, candidates, pareto_meta = prepare(args, names, cfg)
    judges = resolve_judges(args, cfg, names)
    if not args.no_judge and not judges:
        print("warning: no judge available", file=sys.stderr)
    if getattr(args, "dry_run", False):
        plan = dict(
            dry_run=True,
            repo_name=repo.name,
            repo=str(repo),
            base_commit=base,
            harness_mode="controlled" if args.harness else "native",
            skill_name=skill.name if skill else None,
            setup=list(args.setup),
            checks=list(args.check),
            candidates=[
                {
                    "id": c["id"],
                    "spec": c["spec"],
                    "command": m.command(),
                    **({"pareto": c["pareto"]} if "pareto" in c else {}),
                }
                for c, m in zip(candidates, models, strict=True)
            ],
            judge_models=list(map(str, judges)),
            judge_criteria=getattr(args, "judge_criteria", None),
            log=str(log),
        )
        if pareto_meta is not None:
            plan["pareto"] = pareto_meta
        return plan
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
    if pareto_meta is not None:
        data["pareto"] = pareto_meta
    stop = threading.Event()
    with storage.locked(folder):
        (folder / "objective.txt").write_text(objective)
        storage.save(folder, data)
        try:
            setup_env = dict(os.environ, AUTOLOOP_REPO=str(repo))
            for c in candidates:
                dest = folder / c["id"]
                dest.mkdir()
                tree = dest / "worktree"
                storage.git(
                    repo,
                    "worktree",
                    "add",
                    "-b",
                    storage.branch(folder, c["id"]),
                    str(tree),
                    base,
                )
                for index, command in enumerate(args.setup):
                    prefix = dest / f"setup-{index + 1}"
                    code, _ = execute(
                        ["/bin/sh", "-c", command], tree, prefix, args.timeout, stop, env=setup_env
                    )
                    if code:
                        raise ValueError(
                            f"setup failed for {c['id']} (exit {code}): {tail(prefix) or command}"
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
            judge.evaluate(
                folder,
                data,
                objective,
                judges,
                args.timeout,
                stop,
                criteria=getattr(args, "judge_criteria", None),
                max_parallel=args.max_parallel,
            )
            data["status"] = "complete"
        finally:
            storage.save(folder, data, log=data["status"] == "complete")
    return data


def rejudge(args):
    folder = storage.locate(args.run_id, args.latest)
    with storage.locked(folder):
        data = storage.read(folder)
        if data["status"] != "complete":
            raise ValueError("run is incomplete")
        skill = args.skill.expanduser() if args.skill else None
        raw = skill.read_bytes() if skill else b""
        supplied = "\n\n".join(filter(None, [raw.decode(), args.prompt]))
        saved_path = folder / "objective.txt"
        if supplied.strip():
            objective = supplied
            if (
                data.get("objective_sha256")
                and hashlib.sha256(objective.encode()).hexdigest() != data["objective_sha256"]
            ):
                print(
                    "warning: supplied objective differs from original objective_sha256",
                    file=sys.stderr,
                )
        elif saved_path.is_file():
            objective = saved_path.read_text()
        else:
            raise ValueError(
                "original objective was not saved for this run; pass --skill or --prompt"
            )
        cfg = load_config(storage.HOME)
        names = cfg["aliases"]
        judges = resolve_judges(args, cfg, names, saved=data.get("judge_models"))
        if not judges:
            raise ValueError("no judge available; pass --judge or --pareto-judges")
        criteria = (
            args.judge_criteria if args.judge_criteria is not None else data.get("judge_criteria")
        )
        stop = threading.Event()
        judge.evaluate(folder, data, objective, judges, args.timeout, stop, criteria=criteria)
        storage.save(folder, data, log=True)
    return data
