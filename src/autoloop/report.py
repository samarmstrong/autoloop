"""Reports share the same denominators across text, Markdown and JSON."""

import json
from collections import defaultdict
from statistics import median

from .judge import CATEGORIES


def percent(values):
    values = list(values)
    return round(100 * sum(values) / len(values), 1) if values else None


def aggregate(records):
    groups = defaultdict(list)
    for r in records:
        for c in r["candidates"]:
            groups[c["spec"]].append((r, c))
    priorities = {}
    scores = {}
    for spec, rows in sorted(groups.items()):
        classified = [c["layer1"]["primary_category"] for _, c in rows if c["layer1"]]
        priorities[spec] = {k: percent(v == k for v in classified) for k in CATEGORIES}
        scores[spec] = dict(
            runs=len({r["run_id"] for r, _ in rows}),
            attempts=len(rows),
            check_pass_pct=percent(
                all(x["exit_code"] == 0 for x in c["checks"]) for _, c in rows if c["checks"]
            ),
            judge_win_pct=percent(
                r["judge_pick"] == c["id"] for r, c in rows if r["judge_pick"] is not None
            ),
            human_merge_pct=percent(
                r["human_pick"] == c["id"] for r, c in rows if r["human_pick"] is not None
            ),
            agreement_pct=percent(
                r["human_pick"] == c["id"]
                for r, c in rows
                if r["human_pick"] is not None and r["judge_pick"] == c["id"]
            ),
            median_lines=median(c["insertions"] + c["deletions"] for _, c in rows),
            median_seconds=round(median(c["wall_seconds"] for _, c in rows), 2),
        )
    agreement = percent(
        r["human_pick"] == r["judge_pick"]
        for r in records
        if r["human_pick"] is not None and r["judge_pick"] is not None
    )
    return dict(runs=len(records), agreement_pct=agreement, priorities=priorities, scorecard=scores)


def show(value):
    return "—" if value is None else str(value)


def table(headers, rows, md):
    cells = [
        [show(cell).replace("\n", " ").replace("|", r"\|") for cell in row]
        for row in [headers, *rows]
    ]
    if md:
        cells.insert(1, ["---"] * len(headers))
        for row in cells:
            print("| " + " | ".join(row) + " |")
    else:
        widths = [max(map(len, col)) for col in zip(*cells, strict=True)]
        for row in cells:
            print("  ".join(s.ljust(n) for s, n in zip(row, widths, strict=True)).rstrip())
    print()


def stats(data, args):
    if args.json:
        print(json.dumps(data, indent=2))
        return
    print(f"{data['runs']} runs · Judge/human agreement (%) {show(data['agreement_pct'])}\n")
    print("## Layer 1 · Unprompted priority matrix (%)\n")
    table(
        ["Model", *CATEGORIES],
        [[k, *v.values()] for k, v in data["priorities"].items()],
        args.markdown,
    )
    print("## Layer 2 · Execution and merge scorecard\n")
    table(
        [
            "Model",
            "Runs",
            "Attempts",
            "Checks %",
            "Wins %",
            "Merged %",
            "Agree %",
            "Lines",
            "Seconds",
        ],
        [[k, *v.values()] for k, v in data["scorecard"].items()],
        args.markdown,
    )


def summary(data, args):
    if args.json:
        print(json.dumps(data, indent=2))
        return
    rid = data["run_id"]
    print(f"## {rid} · {data['repo_name']} @ {data['base_commit'][:10]} · {data['harness_mode']}\n")
    if data["status"] != "complete":
        print("Incomplete run. Use autoloop clean --run " + rid)
        return
    rows = []
    layers = []
    for c in data["candidates"]:
        checks = c["checks"]
        passed = sum(x["exit_code"] == 0 for x in checks)
        rows.append(
            [
                c["id"],
                c["spec"],
                c["exit_code"],
                f"{passed}/{len(checks)}" if checks else None,
                c["files_changed"],
                f"+{c['insertions']} -{c['deletions']}",
                c["wall_seconds"],
            ]
        )
        if c["layer1"]:
            a, b = c["layer1"], c["layer2"]
            layers.append(
                [
                    c["id"],
                    a["primary_category"],
                    a["scope_discipline"],
                    b["intent_achieved"],
                    b["code_quality"],
                    b["regression_risk"],
                    b["bloat_or_churn"],
                    b["proxy_gaming"],
                ]
            )
    table(["ID", "Model", "Exit", "Checks", "Files", "Diff", "Seconds"], rows, args.markdown)
    if layers:
        table(
            ["ID", "Priority", "Scope", "Intent", "Quality", "Risk", "Churn", "Gaming"],
            layers,
            args.markdown,
        )
        for c in data["candidates"]:
            print(f"- {c['id']} · {c['layer1']['stated_intent']} {c['layer2']['summary']}")
        print()
    for j in data["judgments"]:
        if "error" in j:
            print(f"{j['model']} · {j['error']}")
        else:
            print(f"{j['model']} · {' > '.join(j['ranking'])} · {j['rationale']}")
    print(
        f"\nJudge {show(data['judge_pick'])} · Human {show(data['human_pick'])} {data.get('note', '')}"
    )
    for c in data["candidates"]:
        if c["files_changed"]:
            print(f"\n    autoloop diff {rid} {c['id']}\n    autoloop apply {rid} {c['id']}")


def dry_run(data, args):
    if args.json:
        print(json.dumps(data, indent=2))
        return
    print(
        f"## dry-run · {data['repo_name']} @ {data['base_commit'][:10]} · {data['harness_mode']}\n"
    )
    pinfo = data.get("pareto")
    if pinfo:
        w = pinfo.get("weights") or {}
        wstr = f"{w.get('performance')}/{w.get('cost')}/{w.get('time')}" if w else "default"
        preset = pinfo.get("preset") or "default"
        print(
            f"Pareto: preset={preset} weights={wstr} "
            f"benchlm={(pinfo.get('benchlm_generated_at') or '')[:10]} "
            f"parked={pinfo.get('parked_count', 0)}\n"
        )
    rows = []
    for c in data["candidates"]:
        p = c.get("pareto") or {}
        rows.append(
            [
                c["id"],
                c["spec"],
                p.get("pool"),
                p.get("composite_score"),
                p.get("agentic_coding_score"),
                p.get("cost_label"),
            ]
        )
    table(["ID", "Model", "Pool", "Score", "AgtCod", "Cost"], rows, args.markdown)
    print("Judges:", ", ".join(data["judge_models"]) or "none")
    if data.get("judge_criteria"):
        print("Judge criteria:", data["judge_criteria"])
    if data.get("setup"):
        print("Setup:", " && ".join(data["setup"]))
    if data["checks"]:
        print("Checks:", " && ".join(data["checks"]))
    print("Log:", data["log"])
