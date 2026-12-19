"""Managed Git worktrees, saved patches, and append-only run history."""

import fcntl
import json
import os
import re
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

HOME = Path.home() / ".autoloop"
RUNS = HOME / "runs"
RUN_ID = r"\d{8}T\d{12}Z-[0-9a-f]{8}"


def git(repo, *args, raw=False, optional=False, env=None):
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, env=env)
    if proc.returncode:
        if optional:
            return None
        raise ValueError(proc.stderr.decode(errors="replace").strip() or f"git {args[0]} failed")
    return proc.stdout if raw else proc.stdout.decode(errors="replace").strip()


def root(path="."):
    return Path(git(path, "rev-parse", "--show-toplevel")).resolve()


def log_path(args, repo=None):
    if args.local_log:
        path = (repo or root()) / ".autoloop" / "runs.jsonl"
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError("local log cannot be a symlink")
        if git(path.parent.parent, "ls-files", "--", ".autoloop/runs.jsonl"):
            raise ValueError("untrack .autoloop/runs.jsonl before using --local-log")
        return path
    path = (args.log or HOME / "runs.jsonl").expanduser().resolve()
    if repo and path.is_relative_to(repo):
        rel = path.relative_to(repo)
        if ".git" in rel.parts or git(repo, "--literal-pathspecs", "ls-files", "--", str(rel)):
            raise ValueError("choose a log outside Git metadata and tracked files")
    return path


def dirty(repo, log):
    status = git(repo, "status", "--porcelain=v1", "-z", "-uall", raw=True)
    if status and status.startswith(b"?? ") and status.count(b"\0") == 1:
        return repo / os.fsdecode(status[3:-1]) != log
    return bool(status)


def folders():
    if RUNS.exists():
        for folder in sorted(RUNS.iterdir(), reverse=True):
            if (
                re.fullmatch(RUN_ID, folder.name)
                and not folder.is_symlink()
                and (folder / "run.json").is_file()
            ):
                yield folder


def locate(run_id, latest=False):
    for folder in folders():
        if latest or folder.name == run_id:
            return folder
    raise ValueError("no matching run")


@contextmanager
def locked(folder, blocking=True):
    with (folder / ".lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


def read(folder):
    data = json.loads((folder / "run.json").read_text())
    if folder.name != data["run_id"]:
        raise ValueError("mismatched run metadata")
    return data


def save(folder, data, log=False):
    tmp = folder / "run.tmp"
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(folder / "run.json")
    if log:
        path = Path(data["log"])
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        record = {k: v for k, v in data.items() if k not in ("repo", "log", "git_dir")}
        with path.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            handle.write(json.dumps(record) + "\n")
            handle.flush()


def history(path):
    latest = {}
    if path.exists():
        with path.open() as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            for n, line in enumerate(handle, 1):
                if line.strip():
                    record = json.loads(line)
                    if record.get("schema_version") != 1:
                        raise ValueError(f"unsupported log schema on line {n}")
                    latest[record["run_id"]] = record
    return list(latest.values())


def candidate(data, name):
    for c in data["candidates"]:
        if c["id"] == name and re.fullmatch(r"[\w-]+", name):
            return c
    raise ValueError(f"unknown candidate {name}")


def branch(folder, name):
    return f"autoloop/{folder.name}/{name}"


def snapshot(tree, base, dest):
    git(tree, "add", "-A", "--", ".")
    args = ["diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-renames", base]
    patch = git(
        tree,
        *args,
        "--binary",
        "--full-index",
        "--no-color",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        raw=True,
    )
    (dest / "patch.diff").write_bytes(patch)
    rows = git(tree, *args, "--numstat", "-z", raw=True).split(b"\0")[:-1]
    totals = [sum(int(row.split(b"\t", 2)[i].replace(b"-", b"0")) for row in rows) for i in (0, 1)]
    return dict(
        files_changed=len(rows),
        insertions=totals[0],
        deletions=totals[1],
        diff_stat=git(tree, *args, "--stat", "--no-color"),
        tip=git(tree, "rev-parse", "HEAD"),
    )


def fingerprint(tree):
    """Compare both the index and non-ignored worktree content at cleanup."""
    staged = git(tree, "write-tree")
    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(temp) / "index"))
        git(tree, "read-tree", staged, env=env)
        git(tree, "add", "-A", "--", ".", env=env)
        return [staged, git(tree, "write-tree", env=env)]


def original(data):
    repo = Path(data["repo"])
    if root(repo) != repo or git(repo, "rev-parse", "--absolute-git-dir") != data["git_dir"]:
        raise ValueError("original repository has moved")
    return repo


def apply_patch(folder, data, name, new_branch):
    candidate(data, name)
    repo = original(data)
    if dirty(repo, Path(data["log"])):
        raise ValueError("working tree is dirty; commit or stash changes first")
    path = folder / name / "patch.diff"
    if not path.stat().st_size:
        raise ValueError("empty patch")
    args = ["apply", "--3way", str(path)]
    # --3way --check can report success even when the actual merge conflicts.
    # Perform a real merge into a disposable index, then check the working files.
    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(temp) / "index"))
        git(repo, "read-tree", "HEAD", env=env)
        git(repo, *args, "--cached", env=env)
        if not git(repo, "diff", "--cached", "--name-only", env=env):
            raise ValueError("patch already applied")
    git(repo, *args, "--check")
    if new_branch:
        git(repo, "switch", "-c", new_branch)
    git(repo, *args)


def cleanup(folder, data):
    repo = original(data)
    for c in data["candidates"]:
        name = candidate(data, c["id"])["id"]
        tree = folder / name / "worktree"
        ref = branch(folder, name)
        tip = git(repo, "rev-parse", "--verify", f"refs/heads/{ref}", optional=True)
        if tip and tip != c.get("tip", data["base_commit"]):
            raise ValueError(f"branch moved since capture: {ref}")
        if tree.exists():
            if (
                tree.is_symlink()
                or root(tree) != tree.resolve()
                or git(tree, "symbolic-ref", "HEAD") != "refs/heads/" + ref
            ):
                raise ValueError(f"unexpected checkout: {tree}")
            if "fingerprint" in c and fingerprint(tree) != c["fingerprint"]:
                raise ValueError(f"worktree changed since capture: {tree}")
            git(repo, "worktree", "remove", "--force", str(tree))
        if tip:
            git(repo, "branch", "-D", "--", ref)
    data["cleaned"] = True
    save(folder, data)
