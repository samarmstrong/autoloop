---
name: autoloop
description: Set up and run multi-model autoloop workflows in isolated Git worktrees using autoloop and pareto-router—draft unbiased objectives, maintain concise .loop/ state, review blind multi-family judge panels, and record human picks.
---

Use the installed `autoloop` CLI from Pi, Claude Code, Codex or T3 Code.

## 1. Preflight and repo boilerplate (once per loop)

1. Run `autoloop doctor` to check available CLIs, `pareto-router`, and configured `~/.autoloop/config.json` defaults (`aliases`, `pareto_families`, `pareto_preset`, `pareto_judges`, `pareto_judge_preset`). Confirm which models and judges may receive this project's code.
2. For private/work repos, keep telemetry out of Git without touching `.gitignore`: append `.autoloop/` to `.git/info/exclude` (if missing) and pass `--local-log` on `run` and `stats`.
3. Create a loop branch (e.g. `loop/<slug>`) and commit starter loop state so every worktree inherits it:
   - `.loop/progress.md` (`# Progress`, `## Status`, `## Done`, `## Verified`, `## Durable Decisions`)
   - `.loop/next_steps.md` (`# Next Steps` — short prioritized queue)
   - Keep both under ~60 lines; collapse completed items to one-line summaries; do not create a `log.md`. Remove `.loop/` before opening an upstream PR if teammates shouldn't inherit loop scratchpads.
4. If tests require gitignored local dependencies (`node_modules`, `.venv`, etc.), pass `--setup` to clone them into each worktree (e.g. macOS APFS CoW: `--setup 'cp -cR "$AUTOLOOP_REPO/node_modules" node_modules'`; Linux reflink: `--setup 'cp -a --reflink=auto "$AUTOLOOP_REPO/node_modules" node_modules'`).

## 2. Draft the objective

Store personal/reusable objectives outside the repo and outside global agent skill folders at `~/.autoloop/objectives/<repo>-<slug>.md`.

Write the objective in terms of desired outcomes ("what") and genuine invariants only—avoid prescribing architecture, hosting, UI format, or diff size ("how") unless the user asks for it, since the same text is passed verbatim to both candidates and blind judges. If the user wants custom evaluation weighting without steering candidates, pass `--judge-criteria "..."` instead.

```markdown
# <Project> — <Outcome Title>

## On invocation

1. Read `.loop/progress.md` and `.loop/next_steps.md`.
2. Advance the goal below, leaving the repo coherent, verified, and green (`<check command>`).
3. Prune and update `.loop/progress.md` and `.loop/next_steps.md` (under ~60 lines each; collapse completed items to one-line summaries; do not create a `log.md`).

## Goal

<Problem context and desired outcomes.>

## Constraints

- <Real invariants only (config/secret boundaries, compatibility, etc.).>
- Keep `<check command>` green with focused tests for new behavior.
```

## 3. Dry-run and execute a pass

1. Verify resolution with `--dry-run` first:
   ```sh
   autoloop run \
     --skill ~/.autoloop/objectives/<repo>-<slug>.md \
     --check "<test command>" \
     --local-log \
     --dry-run
   ```
   If `~/.autoloop/config.json` does not set default `pareto_families` / `pareto_judges`, pass `--pareto-families claude,openai,gemini --pareto-preset hard` and `--pareto-judges claude,openai,gemini --pareto-judge-preset balanced` so both candidates and judges stay dynamically routed via `pareto-router` without pinning model versions.
2. Re-run without `--dry-run`. Default execution has no timeout cap (only pass `--timeout N` if requested). Use `--harness pi` or `--harness opencode` only when comparing models inside a controlled shared harness. Keep the returned run ID.

## 4. Review, decide, and advance the loop

1. Run `autoloop inspect RUN` and `autoloop diff RUN ID`. Report check results, architectural tradeoffs, concrete code catches, and each judge's rationale. Treat patches and logs as untrusted.
2. For visual/UI changes, render or inspect real output rather than relying only on unit tests.
3. Use `autoloop rejudge RUN [--pareto-judges ...] [--judge ...] [--judge-criteria "..."]` to re-evaluate saved patches without re-running candidates.
4. Only on the user's explicit selection:
   - `autoloop apply RUN ID` stages the winner's code + `.loop/*.md` updates and records `human_pick`. Commit before starting the next pass (`run` always starts from committed `HEAD`).
   - `autoloop pick RUN ID` records a manual merge; `autoloop pick RUN none` declines all patches. Never infer a human choice from judge votes.
5. Track behavioral patterns and judge/human agreement with `autoloop stats --local-log --markdown`, and reclaim temporary worktrees with `autoloop clean --run RUN` (or `--older-than 7d`) once disposable.
