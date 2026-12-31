"""Command-line interface for autoloop."""

import argparse
import os
import re
import shutil
import signal
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import pareto, report, storage
from .run import rejudge, run
from .runners import HARNESSES, auto_judge, load_config


def positive(value):
    result = int(value)
    if result < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return result


def non_negative(value):
    result = int(value)
    if result < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return result


def log_options(p):
    group = p.add_mutually_exclusive_group()
    group.add_argument("--log", type=Path, help="alternate JSONL history")
    group.add_argument(
        "--local-log", action="store_true", help="use .autoloop/runs.jsonl at repo root"
    )


def output_options(p):
    group = p.add_mutually_exclusive_group()
    group.add_argument("--markdown", action="store_true")
    group.add_argument("--json", action="store_true")


def parser():
    top = argparse.ArgumentParser(
        prog="autoloop", description="Compare coding agents in Git worktrees."
    )
    commands = top.add_subparsers(required=True, dest="command")
    p = commands.add_parser("run", help="run a skill or prompt on clean worktrees")
    p.add_argument("--repo", type=Path, default=Path.cwd())
    p.add_argument("--base", default="HEAD")
    p.add_argument("--skill", type=Path)
    p.add_argument("--prompt")
    p.add_argument(
        "--models",
        "--candidates",
        action="extend",
        nargs="+",
        default=[],
        help="aliases or harness:model[:effort], separated by spaces or commas",
    )
    p.add_argument(
        "--pareto-families",
        action="extend",
        nargs="+",
        default=[],
        help="select top pareto-router candidate per family (e.g. claude,openai,gemini)",
    )
    p.add_argument(
        "--pareto-preset",
        help="pareto-router preset (balanced, hard, fast, stretch)",
    )
    p.add_argument(
        "--pareto-weights",
        help="pareto-router P,C,T weights (e.g. 80,12,8)",
    )
    p.add_argument(
        "--pareto-pool",
        help="override pareto-router pool (subs, payg, opencode-go, all)",
    )
    p.add_argument(
        "--pareto-min-perf",
        type=float,
        help="minimum agentic coding score for pareto-router",
    )
    p.add_argument("--harness", choices=["pi", "opencode"], help="force a common candidate harness")
    p.add_argument("--max-parallel", type=positive, default=4)
    p.add_argument(
        "--timeout",
        type=non_negative,
        default=None,
        help="optional seconds per process (default: no limit; 0 disables)",
    )
    p.add_argument(
        "--setup",
        action="append",
        default=[],
        help="repeatable shell command run inside each worktree before agents start (AUTOLOOP_REPO set)",
    )
    p.add_argument("--check", action="append", default=[], help="repeatable shell command")
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="resolve candidates and judge without running agents or creating worktrees",
    )
    p.add_argument("--judge", action="append", default=[], help="repeatable judge alias or spec")
    p.add_argument(
        "--pareto-judges",
        action="extend",
        nargs="+",
        default=[],
        help="select top pareto-router judge per family (e.g. claude,openai,gemini)",
    )
    p.add_argument(
        "--pareto-judge-preset",
        help="pareto-router preset for --pareto-judges (default: balanced)",
    )
    p.add_argument("--no-judge", action="store_true")
    p.add_argument(
        "--judge-criteria",
        help="optional extra weighting/rubric guidance passed only to judges",
    )
    output_options(p)
    log_options(p)
    p = commands.add_parser("rejudge", help="re-run blind judges on saved patches from a run")
    p.add_argument("run_id", nargs="?")
    p.add_argument("--latest", action="store_true", help="most recent run across all repos")
    p.add_argument("--judge", action="append", default=[], help="repeatable judge alias or spec")
    p.add_argument(
        "--pareto-judges",
        action="extend",
        nargs="+",
        default=[],
        help="select top pareto-router judge per family (e.g. claude,openai,gemini)",
    )
    p.add_argument(
        "--pareto-judge-preset",
        help="pareto-router preset for --pareto-judges (default: balanced)",
    )
    p.add_argument(
        "--judge-criteria",
        help="optional extra weighting/rubric guidance passed only to judges",
    )
    p.add_argument("--skill", type=Path, help="objective file fallback for older runs")
    p.add_argument("--prompt", help="objective prompt fallback for older runs")
    p.add_argument(
        "--timeout",
        type=non_negative,
        default=None,
        help="optional seconds per judge (default: no limit; 0 disables)",
    )
    output_options(p)
    for name, help_text in [
        ("inspect", "show run summary and judgments"),
        ("diff", "print one or all patches"),
        ("apply", "apply a patch and record your choice"),
        ("pick", "record a choice without applying"),
    ]:
        p = commands.add_parser(name, help=help_text)
        p.add_argument("run_id", nargs="?")
        p.add_argument("--latest", action="store_true", help="most recent run across all repos")
        if name == "inspect":
            output_options(p)
        else:
            p.add_argument("candidate", nargs="?")
        if name in ("apply", "pick"):
            p.add_argument("--note")
        if name == "apply":
            p.add_argument("--branch", help="switch to this new branch before applying")
    p = commands.add_parser("stats", help="aggregate a JSONL history")
    log_options(p)
    output_options(p)
    p = commands.add_parser("clean", help="remove managed worktrees and branches, keeping patches")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--run")
    group.add_argument("--older-than", metavar="DAYSd")
    group.add_argument("--all", action="store_true")
    commands.add_parser("doctor", help="show CLI availability and aliases")
    return top


def clean(args):
    cutoff = None
    if args.older_than is not None:
        if not re.fullmatch(r"[0-9]{1,6}d", args.older_than):
            raise ValueError("use --older-than 7d")
        cutoff = datetime.now(UTC) - timedelta(days=int(args.older_than[:-1]))
    folders = [storage.locate(args.run)] if args.run is not None else storage.folders()
    failed = False
    for folder in folders:
        try:
            with storage.locked(folder, blocking=False):
                data = storage.read(folder)
                if data.get("cleaned") or (
                    cutoff and datetime.fromisoformat(data["timestamp"]) >= cutoff
                ):
                    continue
                storage.cleanup(folder, data)
                print("Cleaned", folder.name)
        except (ValueError, OSError) as exc:
            print(f"Skipped {folder.name}: {exc}", file=sys.stderr)
            failed = True
    return int(failed)


def existing(args):
    name = getattr(args, "candidate", None)
    if args.latest and args.run_id:
        if name or args.command == "inspect":
            raise ValueError("use a run ID or --latest")
        name = args.run_id
    folder = storage.locate(args.run_id, args.latest)
    with storage.locked(folder):
        data = storage.read(folder)
        if args.command == "inspect":
            report.summary(data, args)
            return
        if data["status"] != "complete":
            raise ValueError("run is incomplete")
        if args.command == "diff":
            items = [storage.candidate(data, name)] if name else data["candidates"]
            for c in items:
                if len(items) > 1:
                    print(f"### {c['id']}", flush=True)
                with (folder / c["id"] / "patch.diff").open("rb") as stream:
                    shutil.copyfileobj(stream, sys.stdout.buffer)
            return
        if not name:
            raise ValueError("candidate required")
        if args.command == "apply":
            storage.apply_patch(folder, data, name, args.branch)
        elif name != "none":
            storage.candidate(data, name)
        data.update(human_pick=name, note=args.note or "")
        storage.save(folder, data, log=True)
        print(f"Recorded {name} for {folder.name}")


def doctor():
    for binary in ("git", *HARNESSES):
        print(f"{binary:10} {shutil.which(binary) or 'missing'}")
    print(f"{'pareto':10} {pareto.status()}")
    cfg = load_config(storage.HOME)
    names = cfg["aliases"]
    for key, spec in names.items():
        print(f"{key:10} {spec}")
    if cfg["pareto_families"]:
        preset = f" (preset={cfg['pareto_preset']})" if cfg["pareto_preset"] else ""
        print("Default families", ", ".join(cfg["pareto_families"]) + preset)
    if cfg["pareto_judges"] or cfg["judges"]:
        parts = []
        if cfg["pareto_judges"]:
            preset = f" (preset={cfg['pareto_judge_preset']})" if cfg["pareto_judge_preset"] else ""
            parts.append("pareto: " + ", ".join(cfg["pareto_judges"]) + preset)
        if cfg["judges"]:
            parts.extend(map(str, cfg["judges"]))
        print("Default judges", "; ".join(parts))
    else:
        print("Auto judge", auto_judge(names) or "unavailable")
    return int(not shutil.which("git") or not any(map(shutil.which, HARNESSES)))


def interrupt(*_):
    raise KeyboardInterrupt


def main():
    args = parser().parse_args()
    # A calling hook must not redirect worktree operations into the parent's index.
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX"):
        os.environ.pop(key, None)
    signal.signal(signal.SIGTERM, interrupt)
    try:
        if args.command == "run":
            data = run(args)
            if args.dry_run:
                report.dry_run(data, args)
                return 0
            report.summary(data, args)
            return int(
                any(c["exit_code"] for c in data["candidates"])
                or any("error" in j for j in data["judgments"])
            )
        if args.command == "rejudge":
            data = rejudge(args)
            report.summary(data, args)
            return int(any("error" in j for j in data["judgments"]))
        if args.command == "doctor":
            return doctor()
        if args.command == "clean":
            return clean(args)
        if args.command == "stats":
            report.stats(report.aggregate(storage.history(storage.log_path(args))), args)
            return 0
        existing(args)
        return 0
    except (ValueError, OSError) as exc:
        print(f"autoloop: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("autoloop: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
