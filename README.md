# autoloop

Give several coding agents the same open-ended task. Each gets a fresh Git worktree. Compare the resulting patches, run your own checks, ask a blind judge to rank them, and record what you actually kept.

Python 3.11+, Git and a POSIX shell (macOS, Linux or WSL). No Python runtime dependencies. Install and sign in to the agent CLIs you plan to use.

## Install

```sh
uvx --from git+https://github.com/samarmstrong/autoloop autoloop doctor
uv tool install git+https://github.com/samarmstrong/autoloop
```

The first command runs once. The second puts `autoloop` on your PATH. Run `autoloop doctor` on each machine to see executables, aliases and the default judge. It makes no model calls. Verify access to your chosen models with their respective providers.

## First comparison

From a Git repository with a commit, substitute the project's test command.

```sh
autoloop run --models astra opus \
  --prompt "Choose and implement one small improvement. Explain why." \
  --check "make test" --judge sonnet
autoloop inspect --latest
autoloop diff --latest astra
```

Review the result. If you choose Astra, start a new branch with its patch staged.

```sh
autoloop apply --latest astra --branch review-improvement
git diff --cached
autoloop stats
```

`--latest` is global across repositories. Use the printed run ID instead when working on multiple projects. Named candidates use their alias. Explicit specs receive IDs such as `c1`. The summary prints exact commands.

- `run` starts from the committed `--base` (default `HEAD`) of `--repo` (default current repo). Dirty changes stay behind. Pass `--skill task.md`, `--prompt`, or both. Repeat `--setup` to prepare each worktree before agents start (with `AUTOLOOP_REPO` pointing to the source checkout, e.g. cloning ignored `node_modules`). Repeat `--check` to run more shell commands. The patch includes new non-ignored files and binary changes, captured before the checks.
- `apply RUN ID` requires a clean checkout, checks for conflicts in a temporary Git index, then uses `git apply --3way`. Omit `--branch` to stage on the current branch. Review and commit as usual.
- `pick RUN ID --note "merged manually"` records a manual selection. Use `pick RUN none` to decline all patches. Both `apply` and `pick` update `human_pick`. This is your declared decision. There is no polling of Git or hosting services.
- `clean --run RUN`, `clean --older-than 7d` or `clean --all` removes managed worktrees and branches. Completed runs with later non-ignored edits or moved branches are skipped. Keep personal files out of temporary trees, including ignored files. Saved patches, output and history survive cleanup.
- `run`, `inspect` and `stats` support `--markdown` and `--json`. Agent or judge failures produce a nonzero run exit. Failed checks are comparison data.

## Models and harnesses

In **native** mode each alias selects a CLI and uses its existing authentication. Specs are `harness:model[:effort]`. Mix aliases and specs, separated by spaces or commas. Use `--models` or `--candidates`.

| Alias | Default spec |
| --- | --- |
| astra | `codex:gpt-6.3-astra:high` |
| opus | `claude:claude-opus-5-5` |
| fable | `claude:claude-fable-5-2` |
| sonnet | `claude:claude-sonnet-5-5` |
| neon | `pi:google-vertex/gemini-4-neon` |
| deepseek | `opencode:opencode-go/deepseek-v4-pro` |

In **controlled** mode, add `--harness pi` or `--harness opencode` to give candidates a common tool environment. Judges keep their own harnesses.

```sh
autoloop run --skill improve.md --models opus sonnet --harness pi \
  --max-parallel 2 --timeout 900 --check "make test" --no-judge
```

The defaults are four parallel candidates and no per-process timeout (pass `--timeout N` to cap each agent, check or judge). Bare Claude and Codex model names gain a provider prefix in controlled mode. Provider-qualified names pass through. Model availability, provider names, pricing and supported effort levels vary. Override aliases or configure default Pareto candidate/judge families in `~/.autoloop/config.json` (no hardcoded model versions needed):

```json
{
  "aliases": {"opus": "claude:opus:high", "fast": "pi:anthropic/claude-sonnet-5:medium"},
  "pareto_families": ["claude", "openai", "gemini"],
  "pareto_preset": "hard",
  "pareto_judges": ["claude", "openai", "gemini"],
  "pareto_judge_preset": "balanced"
}
```

Configured `pareto_families` apply when neither `--models` nor `--pareto-families` is passed; configured `pareto_preset` applies when neither `--pareto-preset` nor `--pareto-weights` is passed; configured `pareto_judges` (or static `"judges"`) apply when neither `--judge`, `--pareto-judges`, nor `--no-judge` is passed (replacing the single-CLI auto-judge).

If [`pareto-router`](https://github.com/samarmstrong/pareto-router) is installed, select the top non-parked `(model, effort)` per model family dynamically instead of pinning static specs:

```sh
autoloop run --pareto-families claude,openai,gemini --pareto-preset hard \
  --skill improve.md --check "make test" --dry-run
```

`--pareto-weights P,C,T`, `--pareto-pool NAME`, and `--pareto-min-perf N` forward directly to `pareto-router`, respecting shared cooldowns in `~/.pareto-router/limits.json`. Omit `--dry-run` to execute.

## Blind review

By default `pareto_judges` (or static `judges`) from `~/.autoloop/config.json` review the run, or if unset, the first available configured CLI in Codex, Claude, Pi, OpenCode order. Use `--no-judge` to skip, `--pareto-judges claude,openai,gemini` (with optional `--pareto-judge-preset balanced`) to resolve a multi-family panel dynamically via `pareto-router`, repeat `--judge` for explicit reviewers, or pass `--judge-criteria "..."` to supply human weighting guidance to judges without changing the candidate prompt.

Each judge runs its native read-only coding harness loop inside a freshly shuffled, anonymized workspace containing `objective.md`, optional `criteria.md`, `manifest.json`, a clean `base/` repository snapshot, and per-candidate `patch.diff`, patched `tree/`, and full `checks/` outputs—letting every reviewer explore files and diffs dynamically without artificial truncation. Known candidate, model, and harness identifiers are redacted across workspace files, and temporary workspaces are cleaned up after voting while transcripts and manifests remain under `judges/`.

Use `autoloop rejudge RUN [--pareto-judges ...] [--judge ...] [--judge-criteria "..."]` to re-evaluate saved patches from a finished run without re-running the candidates. Prior judge logs are preserved under `judges/`, `judges-2/`, etc.

1. **Priority** classifies the chosen work, secondary categories, intent and scope discipline.
2. **Execution** scores intent achieved and code quality from 1–5, assesses risk, flags churn and proxy gaming, then ranks candidates. A judge can choose `none`.

Only validated ballots are mapped back to candidates. The most votes wins, with ties recorded as `none`. Per-field modes use judge order to break ties. Inspect individual ballots with `inspect RUN --json`.

## History and privacy

`~/.autoloop/runs.jsonl` holds schema v1 records. Each decision appends an updated record. Stats use the latest record per run ID. Use the same `--log PATH` on `run` and `stats` for a separate history. For private projects use `--local-log` on both commands and exclude `.autoloop/` from Git. This writes only the selected history to `<repo>/.autoloop/runs.jsonl`. Later decisions use the original log automatically.

The matrix counts classified attempts. Scorecards group by resolved spec. Check pass means every requested check passed. Win and merge rates exclude missing judgments and undecided runs respectively. Explicit `none` counts. Overall agreement includes mutual declines. A model's agreement rate measures how often humans accepted its judge wins among reviewed runs. Lines and seconds are medians of additions plus deletions and agent runtime.

Worktrees, patches, run metadata and full process logs always live under `~/.autoloop/runs/<run-id>/`. Logs can contain sensitive output. Worktrees share Git metadata and are not a security sandbox. Only use trusted projects, commands and agents. Check provider permissions before sending code, objectives or check output to models.

## Pi and agent skills

Clone the repo and symlink or copy [the skill](skills/autoloop/SKILL.md) into your agent's skills directory (`~/.agents/skills/autoloop` or `~/.claude/skills/autoloop`). It encodes the outcome-focused objective template, `.loop/{progress,next_steps}.md` boilerplate, Pareto family routing, and multi-family judging workflow. For Pi, load the optional [extension](adapters/pi/index.ts) with `pi -e ./adapters/pi/index.ts` or copy it to `~/.pi/agent/extensions/autoloop/index.ts`. Use `/autoloop doctor` or `/autoloop run --skill ~/.autoloop/objectives/task.md --check "make test"`. The wrapper calls the installed CLI.

## Development

```sh
uv run ruff check .
uv run ruff format --check .
uv run pytest -v
```

Tests use temporary Git repositories and stub model executables. [MIT licensed](LICENSE).
