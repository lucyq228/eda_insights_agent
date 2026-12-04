"""Traceability map: what a run did, which evidence supports each finding, and what was checked.

Reads saved run artifacts and events.jsonl only. It never executes logged commands, reruns
analysis, or calls a model. Writes one offline traceability.html. Statements recorded by the
agents and checks performed while building the map stay labelled separately.
"""
from __future__ import annotations

import html
import inspect
import json
import re
import subprocess
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import pandas as pd

from .paths import ROOT
from .state import MILESTONES, read_artifact, sha

TEMPLATE = Path(__file__).with_name("templates") / "traceability.html"
COLUMNS = ["01 · Preparation & scope", "02 · Agent sessions & tool calls", "03 · Saved evidence",
           "04 · Review decisions", "05 · Insights & delivery"]
COLORS = ["#13815a", "#2f6db5", "#b5461f", "#7a4fb5", "#a6780b", "#1b8a95", "#b53a76", "#5f7d1f"]
CHANGE_TOOLS = ("rate-change-decomposition", "count-change-contribution")
MAX_ROWS = 200
SCRIPTS = ".cursor/skills/{}/scripts/{}.py"
# event -> (column, title, artifact it saves, script that writes it)
STEP_EVENTS = {
    "run start": (0, "Start request", "run.json", SCRIPTS.format("run-insights-project", "start_run")),
    "profile": (0, "Profile data", "profile.json", SCRIPTS.format("profile-eda", "profile_data")),
    "scope saved": (0, "Save scope proposal", "scope_proposal.json", SCRIPTS.format("scope", "save_scope")),
    "feasibility": (0, "Feasibility check", "feasibility.json", SCRIPTS.format("feasibility", "save_feasibility")),
    "user answers": (0, "Record user answers", "answers.json", SCRIPTS.format("run-insights-project", "record_answers")),
    "approval refused": (0, "Approval refused", None, SCRIPTS.format("run-insights-project", "approve_scope")),
    "scope approved": (0, "User approves scope", "approved_scope.json", SCRIPTS.format("run-insights-project", "approve_scope")),
    "step skipped": (0, "Planned step skipped", "step_waivers.json", SCRIPTS.format("run-insights-project", "skip_step")),
    "data quality": (0, "Data quality checks", "data_quality.json", SCRIPTS.format("profile-eda", "data_quality")),
    "prepared data": (0, "Prepare dataset", "prepared_data.json", SCRIPTS.format("prepare-data", "prepare_data")),
    "report": (4, "Build analytical report", "report.json", SCRIPTS.format("review-insights", "build_report")),
    "executive report": (4, "Build executive report", "executive_report.json",
                         SCRIPTS.format("executive-report", "build_executive_report")),
    "run finalized": (4, "Finalize run", "final.json", SCRIPTS.format("run-insights-project", "finalize_run")),
}
CHAIN = ["run start", "profile", "scope saved", "feasibility", "scope approved", "data quality", "prepared data"]


# ---------------------------------------------------------------- reading the run

def _events(run_dir: Path) -> tuple[list[dict], int]:
    rows, bad = [], 0
    path = run_dir / "events.jsonl"
    for line in (path.read_text(encoding="utf-8").splitlines() if path.exists() else []):
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            bad += 1
    return rows, bad


def _results(run_dir: Path) -> dict:
    out = {}
    for path in sorted((run_dir / "results").glob("*.json")):
        try:
            r = json.loads(path.read_text(encoding="utf-8"))
            out[r.get("label", path.stem)] = r
        except json.JSONDecodeError:
            out[path.stem] = {"label": path.stem, "error": "unreadable result file"}
    return out


def _time(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _span(a, b) -> str:
    ta, tb = _time(a), _time(b)
    if not ta or not tb:
        return "unknown"
    s = int((tb - ta).total_seconds())
    return f"{s // 3600}h {s % 3600 // 60:02d}m {s % 60:02d}s" if s >= 3600 else f"{s // 60}m {s % 60:02d}s"


def _num(v):
    return f"{v:.6g}" if isinstance(v, float) else str(v)


def _git(*args) -> str | None:
    try:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or None
    except Exception:
        return None


def _repo_url() -> str | None:
    url = _git("remote", "get-url", "origin") or ""
    m = re.search(r"github\.com[:/](.+?)(?:\.git)?$", url)
    return f"https://github.com/{m.group(1)}" if m else None


def _code(tool: str | None = None, path: str | None = None, line: int = 1, commit=None, repo=None) -> dict:
    """Source location for a tool function or script; excerpts come from the inspected checkout."""
    excerpt = ""
    try:
        if tool:
            from . import registry
            fn = registry.function(tool)
            path = Path(inspect.getsourcefile(fn)).resolve().relative_to(ROOT).as_posix()
            lines, line = inspect.getsourcelines(fn)
            excerpt = "".join(lines[:60])
        elif path and (ROOT / path).exists():
            excerpt = "\n".join((ROOT / path).read_text(encoding="utf-8").splitlines()[:40])
    except Exception:
        pass
    if not path:
        return {}
    return {"path": path, "line": line, "excerpt": excerpt,
            "url": f"{repo}/blob/{commit['sha']}/{path}#L{line}" if repo and commit.get("sha") else None}


def _brief(name: str, data: dict | None):
    """Aggregate artifact view; the profile is reduced so no sample values reach the HTML."""
    if data is None:
        return None
    if name == "profile.json":
        return {"n_rows": data.get("n_rows"), "n_columns": data.get("n_columns"), "flags": data.get("flags"),
                "columns": [{k: c.get(k) for k in ("name", "type", "missing_pct", "n_unique")}
                            for c in data.get("columns", [])]}
    if name == "run.json":
        return {**data, "data_path": Path(str(data.get("data_path", ""))).name}
    return data


def _table(run_dir: Path, result: dict) -> dict | None:
    tables = result.get("tables") or {}
    name = "groups" if "groups" in tables else next(iter(tables), None)
    if not name:
        return None
    try:
        df = pd.read_csv(run_dir / "results" / tables[name]["file"])
    except Exception:
        return {"columns": ["note"], "rows": [["Saved table file is missing or unreadable."]], "note": ""}
    note = f"Complete saved table {tables[name]['file']} ({len(df)} rows)."
    if len(df) > MAX_ROWS:
        note = f"First {MAX_ROWS} of {len(df)} rows from {tables[name]['file']}; the full table stays in the run folder."
    if result.get("tool") == CHANGE_TOOLS[0]:
        note += (" Mix = 100 × (comparison share − baseline share) × baseline rate. Within = 100 × (comparison events −"
                 " expected events) / comparison total. Shares and rates are fractions. Different groupings explain the"
                 " same change; do not add partitions.")
    df = df.head(MAX_ROWS).astype(object).where(df.head(MAX_ROWS).notna(), None)
    return {"columns": [str(c) for c in df.columns], "rows": df.values.tolist(), "note": note}


# ---------------------------------------------------------------- checks made now

def _arithmetic(run_dir: Path, result: dict) -> tuple[str, str, str]:
    """Independent re-derivation of saved change tables (formulas, totals, reconciliation)."""
    tool = result.get("tool")
    if result.get("error"):
        return "fail", "Result recorded an error.", ""
    if tool not in CHANGE_TOOLS:
        return "not evaluated", "No independent recomputation is implemented for this tool type.", ""
    from .executive import change_table
    try:
        t, _, start, end = change_table(run_dir, result)
    except Exception as exc:
        return "fail", f"Saved table does not reconcile: {exc}", ""
    if tool == CHANGE_TOOLS[0]:
        b = pd.read_csv(run_dir / "results" / result["tables"]["cohorts"]["file"]).set_index("role")
        calc = (f"100 × ({b.loc['comparison', 'events']:g}/{b.loc['comparison', 'n']:g} − "
                f"{b.loc['baseline', 'events']:g}/{b.loc['baseline', 'n']:g}) = {end - start:+.4f} pp; "
                f"Σ mix {t.mix_pp.sum():+.4f} pp + Σ within {t.within_pp.sum():+.4f} pp = "
                f"{t.mix_pp.sum() + t.within_pp.sum():+.4f} pp")
        return "pass", "Shares, rates, expected events, mix and within re-derived from saved counts; they reconcile.", calc
    calc = f"Observed {end:g} − expected {start:g} = {end - start:+g}; Σ group contributions {t.contribution.sum():+g}"
    return "pass", "Group contributions re-derived as observed − expected; totals match the result summary.", calc


def _resolves(evidence: list, results: dict) -> list[str]:
    missing = []
    for ev in evidence or []:
        r = results.get(ev.get("result"))
        if r is None:
            missing.append(f"{ev.get('result')} (no result)")
        elif ev.get("finding") and not any(f.get("label") == ev["finding"] for f in r.get("findings", [])):
            missing.append(f"{ev['result']} / {ev['finding']} (no such finding)")
    return missing


def _segment_rows(run_dir: Path, result: dict, text: str) -> list[dict]:
    """Rows of a change table whose group labels are named in the claim (automatic name match)."""
    if result.get("tool") not in CHANGE_TOOLS or result.get("error"):
        return []
    try:
        t = pd.read_csv(run_dir / "results" / result["tables"]["groups"]["file"])
    except Exception:
        return []
    cols = list(result.get("grouping_columns", {})) or ["group"]
    low = text.lower()
    named = lambda v: isinstance(v, str) and (v.lower() in low or (len(v.split()[0]) >= 4 and v.split()[0].lower() in low))
    out = []
    for _, row in t.iterrows():
        if not all(named(row[c]) for c in cols if c in t):
            continue
        label = " × ".join(str(row[c]) for c in cols if c in t)
        if result["tool"] == CHANGE_TOOLS[0]:
            calc = (f"{label}: n {row.baseline_n:g} → {row.comparison_n:g}, events {row.baseline_events:g} → "
                    f"{row.comparison_events:g}; mix = 100 × ({row.comparison_share:.4f} − {row.baseline_share:.4f}) × "
                    f"{row.baseline_rate:.4f} = {row.mix_pp:+.4f} pp; within = {row.within_pp:+.4f} pp")
        else:
            calc = f"{label}: observed {row.observed:g} − expected {row.expected:g} = {row.contribution:+g}"
        out.append(calc)
    return out[:6]


# ---------------------------------------------------------------- build

def collect(run_dir: Path) -> dict:
    run = read_artifact(run_dir, "run.json") or {}
    scope = read_artifact(run_dir, "approved_scope.json") or read_artifact(run_dir, "scope_proposal.json") or {}
    if "scope" in scope and "hypotheses" not in scope:
        scope = scope["scope"]
    review = read_artifact(run_dir, "review.json") or {}
    insights = read_artifact(run_dir, "insights.json") or {}
    analyses = read_artifact(run_dir, "analyses_index.json") or {}
    story = read_artifact(run_dir, "executive_story.json") or {}
    results = _results(run_dir)
    events, bad_lines = _events(run_dir)
    repo = _repo_url()
    commit = ({"sha": run["code_commit"], "provenance": "Code commit recorded by this run."} if run.get("code_commit")
              else {"sha": _git("rev-parse", "HEAD"),
                    "provenance": "Inspected checkout; this run did not record its code commit, so the match is unverified."})

    nodes, edges = [], []
    add = lambda **n: nodes.append({"status": "recorded", "description": "", "record": None, **n}) or n["id"]
    edge = lambda a, b, kind, why: edges.append({"a": a, "b": b, "kind": kind, "why": why})
    last_of, seen_artifacts = {}, set()
    for i, ev in enumerate(events):
        if ev.get("event") in STEP_EVENTS:
            last_of[ev["event"]] = i

    # Workflow steps recorded as events (columns 1 and 5).
    step_node = {}
    for i, ev in enumerate(events):
        name = ev.get("event")
        if name not in STEP_EVENTS:
            continue
        col, title, artifact, script = STEP_EVENTS[name]
        current = last_of[name] == i
        record = {"event": ev}
        if artifact and current:
            record["artifact"] = _brief(artifact, read_artifact(run_dir, artifact))
            seen_artifacts.add(artifact)
        elif artifact:
            record["note"] = f"A later save replaced {artifact}; only this event record is available."
        step_node[i] = add(id=f"e{i}", col=col, order=i, kind="step", title=title,
                           badge=f"{str(ev.get('time', ''))[11:19]} · {ev.get('message', '')[:70]}",
                           status="refused" if name == "approval refused" else "recorded",
                           description=f"{ev.get('actor')}: {ev.get('message', '')}", record=record,
                           code=_code(path=script, commit=commit, repo=repo))
    for _, artifact, owner, _ in MILESTONES:  # saved artifacts with no event (older runs)
        name = next((k for k, v in STEP_EVENTS.items() if v[2] == artifact), None)
        if name and artifact not in seen_artifacts and (run_dir / artifact).exists():
            col, title, _, script = STEP_EVENTS[name]
            last_of[name] = f"a:{artifact}"
            step_node[last_of[name]] = add(id=f"a:{artifact}", col=col, order=len(events), kind="step", title=title,
                                           badge="artifact present · event not recorded", status="missing event",
                                           description=f"{artifact} exists, but no event records when or by whom it was saved.",
                                           record={"artifact": _brief(artifact, read_artifact(run_dir, artifact))},
                                           code=_code(path=script, commit=commit, repo=repo))
    chain = [step_node[last_of[n]] for n in CHAIN if n in last_of]
    for a, b in zip(chain, chain[1:]):
        edge(a, b, "structural", "Workflow gate: this milestone requires the previous one.")
    prepared = step_node.get(last_of.get("prepared data"))

    # Every tool invocation and agent session (column 2).
    open_tools, open_agents, calls, by_label = [], defaultdict(list), [], defaultdict(list)
    for i, ev in enumerate(events):
        name, d = ev.get("event"), ev.get("details") or {}
        if name == "tool start":
            open_tools.append((i, ev))
        elif name == "tool complete":
            match = next((s for s in open_tools if d.get("invocation_id") and
                          (s[1].get("details") or {}).get("invocation_id") == d["invocation_id"]), None)
            match = match or next((s for s in open_tools if (s[1].get("details") or {}).get("label") == d.get("label")), None)
            if match:
                open_tools.remove(match)
            calls.append((match, (i, ev)))
        elif name == "refused":
            calls.append((None, (i, ev)))
        elif name == "subagent start":
            open_agents[ev.get("actor")].append((i, ev))
        elif name == "subagent stop":
            start = open_agents[ev.get("actor")].pop(0) if open_agents[ev.get("actor")] else None
            add(id=f"agent{i}", col=1, order=start[0] if start else i, kind="agent",
                title=f"Agent session · {ev.get('actor')}",
                badge=f"{_span(start[1]['time'], ev['time']) if start else 'start not recorded'} · {ev.get('message', '')[:50]}",
                description="Subagent session recorded by the Cursor hook. Its internal model calls, prompts and tokens are not logged.",
                record={"start": start[1] if start else None, "stop": ev})
    calls += [(s, None) for s in open_tools]
    for i, ev in (s for v in open_agents.values() for s in v):
        add(id=f"agent{i}", col=1, order=i, kind="agent", title=f"Agent session · {ev.get('actor')}",
            badge="no stop recorded", status="incomplete", description="Start recorded without a matching stop.", record={"start": ev})
    calls.sort(key=lambda c: (c[0] or c[1])[0])
    for n, (start, done) in enumerate(calls, 1):
        first = (start or done)[1]
        d = {**((start or (0, {}))[1].get("details") or {}), **(((done or (0, {}))[1].get("details")) or {})}
        label = d.get("label") or first.get("message", "").split(" ")[0]
        tool = d.get("tool") or (first.get("message", "").split(" ")[1:2] or ["?"])[0].rstrip(":")
        cid = d.get("invocation_id") or f"call-{n}"
        status = ("refused" if first.get("event") == "refused" else "no completion recorded" if done is None
                  else "error" if d.get("ok") is False else "ok")
        if status in ("ok", "error"):  # refused and unfinished calls write no result
            by_label[label].append((f"call{n}", d.get("result_sha256")))
        add(id=f"call{n}", col=1, order=(start or done)[0], kind="call", title=f"{n:02d} · {label}",
            badge=f"{tool} · {d.get('runtime_seconds', '?')}s" + ("" if status == "ok" else f" · {status}"), status=status,
            description=(results.get(label, {}).get("followup_reason") and "Follow-up reason: " + results[label]["followup_reason"])
            or results.get(label, {}).get("purpose") or "",
            record={"invocation_id": cid if d.get("invocation_id") else f"{cid} (generated for display, not an original ID)",
                    "start": start[1] if start else None, "complete": done[1] if done else None,
                    "event_index": [x[0] for x in (start, done) if x]},
            code=_code(tool=tool, commit=commit, repo=repo), tool=tool, label=label)
        if prepared and status != "refused":
            edge(prepared, f"call{n}", "structural", "Runs on the prepared dataset under the locked scope.")

    # Saved results and planned steps without results (column 3).
    checks, arithmetic = [], {}
    labels = set(results)
    for label, r in results.items():
        status, detail, calc = _arithmetic(run_dir, r)
        arithmetic[label] = (status, detail, calc)
        checks.append({"target": label, "check": "Saved table arithmetic", "status": status, "detail": detail,
                       "method": "Re-derived from saved complete CSV tables" if r.get("tool") in CHANGE_TOOLS else "—"})
        rid = add(id=f"result:{label}", col=2, order=10**6, kind="result", title=f"{label} · {r.get('tool')}",
                  badge=str(r.get("summary") or r.get("error") or "")[:90], status="error" if r.get("error") else "recorded",
                  description=" · ".join(x for x in [r.get("purpose"), r.get("followup_reason") and "Follow-up: " + r["followup_reason"],
                                                     r.get("hypothesis") and f"Question {r['hypothesis']}"] if x),
                  record={**{k: v for k, v in r.items() if k != "tables"},
                          "tables": {k: {kk: vv for kk, vv in t.items() if kk != "preview"} for k, t in (r.get("tables") or {}).items()}},
                  table=_table(run_dir, r), check={"status": status, "detail": detail, "calculation": calc})
        current = sha(run_dir / "results" / f"{label}.json")
        invocations = by_label.get(label, [])
        for k, (cid, out_sha) in enumerate(invocations):
            is_current = out_sha == current if out_sha else k == len(invocations) - 1
            edge(cid, rid, "recorded" if is_current else "overwritten",
                 "Invocation wrote this result file." if is_current else
                 "Same output filename; a later invocation replaced this output, which is no longer available.")
        if not invocations:
            checks.append({"target": label, "check": "Result has an invocation event", "status": "unable to verify",
                           "detail": "No tool event names this result.", "method": "events.jsonl"})
        for other in labels - {label}:
            if r.get("followup_reason") and re.search(rf"(?<![\w.]){re.escape(other)}(?![\w])", r["followup_reason"]):
                for cid, _ in invocations[-1:]:
                    edge(f"result:{other}", cid, "reason", f"Follow-up reason cites {other}.")
    for step in analyses.get("steps", []):
        if step.get("status") in ("skipped", "missing", "error") and step["step_id"] not in results:
            add(id=f"step:{step['step_id']}", col=2, order=10**6, kind="result", status=step["status"],
                title=f"{step['step_id']} · {step['tool']}", badge=f"planned · {step['status']}",
                description=step.get("skip_reason") or "Planned step has no saved result.", record=step)

    # Review decisions (column 4) and the review gate.
    for v in review.get("hypothesis_verdicts", []):
        vid = add(id=f"review:{v['id']}", col=3, order=10**6, kind="review", title=f"{v['id']} · {v['verdict'].replace('_', ' ')}",
                  badge="Saved reviewer verdict", description=v.get("reasoning", ""), record=v,
                  code=_code(path=SCRIPTS.format("review-insights", "save_review"), commit=commit, repo=repo))
        for ev in v.get("evidence", []):
            if ev.get("result") in results:
                edge(f"result:{ev['result']}", vid, "recorded", "Verdict cites this result.")
    if review.get("intersection_review"):
        item = review["intersection_review"]
        iid = add(id="review:intersections", col=3, order=10**6, kind="review", title=f"Intersections · {item.get('status')}",
                  badge="Saved intersection review", description=item.get("reason", ""), record=item)
        for ev in item.get("evidence", []):
            if ev.get("result") in results:
                edge(f"result:{ev['result']}", iid, "recorded", "Intersection review cites this result.")
    gate = None
    if review:
        gate = add(id="gate:review", col=3, order=10**6, kind="gate", title="Review gate · review.json",
                   badge="insights.json is saved against this review",
                   description="insights.json records review.json as its upstream file. Individual verdict-to-insight links are "
                               "not recorded, so the map shows one shared gate instead of inventing them.",
                   record={"upstream_of_insights": (insights.get("upstream") or {}),
                           "dimension_coverage": review.get("dimension_coverage"), "challenges": review.get("challenges"),
                           "rerun_requests": review.get("rerun_requests")})
        for v in review.get("hypothesis_verdicts", []):
            edge(f"review:{v['id']}", gate, "structural", "Verdict saved in review.json.")

    # Insights, recommendations and delivery (column 5).
    min_n, alpha = int(scope.get("min_n", 30)), float(scope.get("alpha", .05))
    mt = results.get("multiple-testing-adjustment") or {}
    qmap = {(q["result"], q["label"]): q["q"] for q in mt.get("q_values", [])}
    from .review import CAUSAL
    findings = []
    for k, ins in enumerate(insights.get("insights", [])):
        color = COLORS[k % len(COLORS)]
        bridge, limits = [], list(ins.get("caveats", []))
        if CAUSAL.search(f"{ins.get('title', '')} {ins.get('statement', '')}"):
            limits.append("Wording may read as causal; the cited evidence is observational or descriptive.")
        for ev in ins.get("evidence", []):
            r = results.get(ev.get("result"), {})
            f = next((x for x in r.get("findings", []) if x.get("label") == ev.get("finding")), None)
            a_status, a_detail, calc = arithmetic.get(ev.get("result"), ("unable to verify", "Result not found.", ""))
            values = "Finding not found in the result." if not f else "; ".join(str(x) for x in [
                f"{f.get('metric')} = {_num(f.get('estimate'))}", f"n = {f.get('n')}",
                f.get("ci_low") is not None and f"CI [{_num(f.get('ci_low'))}, {_num(f.get('ci_high'))}]",
                qmap.get((ev.get("result"), ev.get("finding"))) is not None and f"q = {_num(qmap[(ev['result'], ev['finding'])])}",
                f.get("evidence_type") and f"evidence type: {f['evidence_type']}"] if x)
            if f and f.get("n") is not None and f["n"] < min_n:
                limits.append(f"{ev['result']}: n = {f['n']} is below min_n = {min_n}.")
            q = qmap.get((ev.get("result"), ev.get("finding")))
            if q is not None and q >= alpha:
                limits.append(f"{ev['result']}: q = {q:.3g} is not significant after FDR.")
            limits += [f"{ev.get('result')}: {flag}" for flag in r.get("flags", [])]
            rows = _segment_rows(run_dir, r, f"{ins.get('title', '')} {ins.get('statement', '')}")
            bridge.append({"source": f"{ev.get('result')} · {ev.get('finding') or 'whole result'} · {r.get('tool', 'missing')}",
                           "evidence": values, "calculation": calc or "No formula recomputed for this tool type.",
                           "segments": rows, "validation": f"{a_status}: {a_detail}"})
        reviewer = [f"{v['id']} ({v['verdict']}): {v.get('reasoning', '')}" for v in review.get("hypothesis_verdicts", [])
                    if {e.get("result") for e in v.get("evidence", [])} & {e.get("result") for e in ins.get("evidence", [])}]
        missing = _resolves(ins.get("evidence"), results)
        checks.append({"target": ins["id"], "check": "Evidence references resolve", "status": "fail" if missing else "pass",
                       "detail": "; ".join(missing) or f"{len(ins.get('evidence', []))} reference(s) resolve to saved findings.",
                       "method": "Match result label and finding label"})
        nid = add(id=ins["id"], col=4, order=10**6, kind="finding", finding=True, color=color,
                  title=f"{ins['id']} · {ins.get('title', '')}",
                  badge=f"Recorded strength {ins.get('strength')} · confidence {ins.get('confidence')}",
                  description=ins.get("statement", ""), record=ins,
                  bridge={"claim": ins.get("statement", ""), "items": bridge, "limits": list(dict.fromkeys(limits)),
                          "reviewer": reviewer, "unresolved": missing})
        findings.append({"id": ins["id"], "title": ins.get("title", ""), "color": color})
        for ev in ins.get("evidence", []):
            if ev.get("result") in results:
                edge(f"result:{ev['result']}", nid, "recorded", f"Insight cites finding “{ev.get('finding')}”.")
        if gate:
            edge(gate, nid, "gate", "Insight set saved after this review (shared gate, not a per-verdict link).")
    for k, rec in enumerate(insights.get("recommendations", []), 1):
        rid = add(id=f"rec{k}", col=4, order=10**6, kind="recommendation", title=f"Action {k} · {rec.get('action', '')[:60]}",
                  badge=f"Evidence type {rec.get('evidence_type')}", description=rec.get("rationale", ""), record=rec)
        for ev in rec.get("evidence", []):
            if ev.get("result") in results:
                edge(f"result:{ev['result']}", rid, "recorded", "Recommendation cites this result.")
    report = step_node.get(last_of.get("report"))
    executive = step_node.get(last_of.get("executive report"))
    final = step_node.get(last_of.get("run finalized"))
    for n in nodes:
        if n["kind"] in ("finding", "recommendation") and report:
            edge(n["id"], report, "recorded", "report.html/report.md are built from insights.json.")
    if report and executive:
        edge(report, executive, "recorded", "executive_report.json records report.json as its upstream checkpoint.")
    for sec in story.get("sections", []):
        for iid in sec.get("insight_ids", []):
            if executive and any(n["id"] == iid for n in nodes):
                edge(iid, executive, "recorded", f"Executive section “{sec.get('headline', '')}” uses this insight.")
    for src in (executive or report,):
        if src and final:
            edge(src, final, "structural", "Finalization requires every milestone to be current.")

    # Chronology (optional connectors).
    timed = sorted((n for n in nodes if isinstance(n.get("order"), int) and n["order"] < len(events)), key=lambda n: n["order"])
    for a, b in zip(timed, timed[1:]):
        edge(a["id"], b["id"], "sequence", "Recorded event order only.")

    # Integrity checks.
    for _, artifact, _, upstream in MILESTONES:
        data = read_artifact(run_dir, artifact)
        if data and upstream:
            ok = (data.get("upstream") or {}).get("sha256") == sha(run_dir / upstream)
            checks.append({"target": artifact, "check": f"Upstream hash matches {upstream}", "status": "pass" if ok else "fail",
                           "detail": "File identity only; not analytical correctness.", "method": "SHA-256"})
    rep = read_artifact(run_dir, "report.json") or {}
    if rep.get("evidence_sha256"):
        changed = [f for f, h in rep["evidence_sha256"].items() if sha(run_dir / f) != h]
        checks.append({"target": "report.json", "check": "Report evidence fingerprints still match",
                       "status": "fail" if changed else "pass", "detail": ", ".join(changed) or "All fingerprinted files unchanged.",
                       "method": "SHA-256"})
    verdicts = {v["id"] for v in review.get("hypothesis_verdicts", [])}
    planned = [h["id"] for h in scope.get("hypotheses", [])]
    if planned and review:
        gap = [h for h in planned if h not in verdicts]
        checks.append({"target": "review.json", "check": "Every scoped question has a verdict", "status": "fail" if gap else "pass",
                       "detail": ", ".join(gap) or f"{len(planned)} of {len(planned)} questions have verdicts.",
                       "method": "Compare scope hypotheses with verdicts"})
    for v in review.get("hypothesis_verdicts", []):
        missing = _resolves(v.get("evidence"), results)
        if missing:
            checks.append({"target": f"review:{v['id']}", "check": "Evidence references resolve", "status": "fail",
                           "detail": "; ".join(missing), "method": "Match result label and finding label"})
    checks.append({"target": "source data", "check": "Recompute group counts from the prepared dataset", "status": "not evaluated",
                   "detail": "The map checks saved aggregate arithmetic only; it does not re-read prepared or original data.",
                   "method": "—"})

    issues = _issues(events, bad_lines, nodes, results, insights, review, scope, run, analyses)
    timing = _timing(events, results)
    n_calls = sum(n["kind"] == "call" for n in nodes)
    tool_types = {n.get("tool") for n in nodes if n["kind"] == "call"}
    passed = [c for c in checks if c["status"] == "pass"]
    failed = [c for c in checks if c["status"] == "fail"]
    finished = last_of.get("run finalized")
    return {
        "meta": {"run_id": run_dir.name, "title": scope.get("project_name") or run_dir.name, "request": run.get("request"),
                 "data": Path(str(run.get("data_path", ""))).name, "commit": commit, "repo": repo,
                 "generated_at": datetime.now().isoformat(timespec="seconds"),
                 "complete": isinstance(finished, int),
                 "scope_note": "Full mapping of the supplied records; unrecorded internal activity remains unknown."},
        "stats": [[n_calls, f"tool invocations · {len(tool_types)} tool types"],
                  [len(results), "saved results"], [len(events), "recorded events"],
                  [f"{len(passed)} / {len(passed) + len(failed)}", "checks passed now" + (f" · {len(failed)} failed" if failed else "")],
                  [_span(events[0]["time"], events[finished]["time"]) if events and isinstance(finished, int) else "not finalized",
                   "start → finalized · timestamps as logged"]],
        "columns": COLUMNS, "nodes": nodes, "edges": [e for e in edges if e["a"] and e["b"]], "findings": findings,
        "checks": checks, "issues": issues, "timing": timing, "events": events}


def _issues(events, bad_lines, nodes, results, insights, review, scope, run, analyses) -> list[dict]:
    out = []
    issue = lambda title, observation, source, consequence, improvement, kind="confirmed": out.append(
        {"title": title, "observation": observation, "source": source, "consequence": consequence,
         "improvement": improvement, "kind": kind})
    calls = [n for n in nodes if n["kind"] == "call"]
    runtime = lambda n: float(((n["record"].get("complete") or {}).get("details") or {}).get("runtime_seconds") or 0)
    total = sum(runtime(n) for n in calls)
    noop = [n for n in calls if n.get("tool") == "multiple-testing-adjustment"
            and "0 unique tests" in ((n["record"].get("complete") or {}).get("message") or "")]
    if noop:
        t = sum(runtime(n) for n in noop)
        issue(f"{len(noop)} FDR refresh(es) with zero tests",
              f"{len(noop)} multiple-testing-adjustment call(s) reported 0 unique tests and used {t:.3f}s"
              + (f" ({100 * t / total:.0f}% of logged tool time)." if total else "."),
              "events.jsonl tool complete messages",
              "No statistical result changed. The cost is small next to agent and approval intervals.",
              "Skip the refresh when no p-values exist, keeping a 'not applicable' record.")
    keys = Counter((n.get("tool"), json.dumps(results.get(n.get("label"), {}).get("params"), sort_keys=True))
                   for n in calls if n.get("tool") != "multiple-testing-adjustment" and n["status"] == "ok")
    dupes = [k for k, c in keys.items() if c > 1]
    if dupes:
        issue("Repeated identical calls", f"{len(dupes)} tool/parameter combination(s) ran more than once.",
              "Tool events paired with result parameters", "Possible wasted work, or a deliberate rerun after a data change.",
              "Compare input versions before rerunning; reuse saved evidence when inputs match.", "hypothesis")
    reused = Counter(n.get("label") for n in calls)
    over = sorted(k for k, c in reused.items() if c > 1)
    if over:
        issue("Overwritten outputs", f"Output filename(s) written more than once: {', '.join(over)}. Only the last output survives.",
              "Tool events vs results/ folder", "Earlier outputs cannot be inspected.",
              "Keep immutable per-invocation outputs, or accept overwrite for derived summaries such as FDR.")
    failed = [n for n in calls if n["status"] != "ok"] + [e for e in events if e.get("event") in ("stage failed", "approval refused")]
    if failed:
        issue("Failed, refused or incomplete steps", f"{len(failed)} step(s) did not complete normally.",
              "events.jsonl", "Retries and refusals consume time and may leave gaps.",
              "Inspect each red node; feasibility and refusals are safeguards, not necessarily errors.")
    cited = {e.get("result") for i in insights.get("insights", []) + insights.get("recommendations", []) for e in i.get("evidence", [])}
    reviewed = {e.get("result") for v in review.get("hypothesis_verdicts", []) for e in v.get("evidence", [])}
    unused = sorted(set(results) - cited - reviewed - {"multiple-testing-adjustment", "multiple-testing"})
    if unused:
        issue("Results not cited by review or insights", f"{len(unused)} result(s): {', '.join(unused)}.",
              "Results vs review.json / insights.json evidence", "Not automatically waste: screens can rule things out.",
              "Record why uncited results were not used, so their role stays visible.", "hypothesis")
    follow = [r for r in results.values() if r.get("followup_reason")]
    if follow:
        issue("Follow-up budget use", f"{len(follow)} of {scope.get('max_followups', 12)} follow-ups used.",
              "Result follow-up reasons", "Shows how adaptive the investigation was.", "No action needed unless the budget ran out.",
              "info")
    gaps = []
    for a, b in zip(events, events[1:]):
        ta, tb = _time(a.get("time")), _time(b.get("time"))
        if ta and tb and (tb - ta).total_seconds() >= 300:
            gaps.append(f"{a.get('event')} → {b.get('event')} ({_span(a['time'], b['time'])})")
    if gaps:
        issue("Long unexplained intervals", "; ".join(gaps[:4]) + ".", "Consecutive event timestamps",
              "Could be user waiting, agent reasoning or unlogged work; the log cannot tell which.",
              "Log agent turns and user-wait states to separate them.", "hypothesis")
    missing = []
    if not run.get("code_commit"):
        missing.append("code commit")
    if not any((e.get("details") or {}).get("invocation_id") for e in events):
        missing.append("tool invocation IDs")
    if any(e.get("event") == "subagent stop" and "summary=" in e.get("message", "") and e["message"].rstrip().endswith("summary=")
           for e in events):
        missing.append("subagent summaries (some empty)")
    if bad_lines:
        missing.append(f"{bad_lines} unreadable event line(s)")
    issue("Audit trail limits", "Not recorded: " + ", ".join(missing + ["model prompts and completions", "token use and cost",
                                                                       "per-model-call latency"]) + ".",
          "run.json, events.jsonl", "Agent reasoning between tool calls cannot be reconstructed.",
          "Add model-call logging if a full runtime trace is needed.")
    return out


def _timing(events, results) -> list[list]:
    rows = []
    if events:
        end = next((e for e in reversed(events) if e.get("event") == "run finalized"), events[-1])
        rows.append(["Whole run", f"{events[0].get('time')} → {end.get('time')}", _span(events[0].get("time"), end.get("time")),
                     "Wall clock from the first to the last recorded event."])
    starts = defaultdict(list)
    for e in events:
        if e.get("event") == "subagent start":
            starts[e.get("actor")].append(e)
        elif e.get("event") == "subagent stop" and starts[e.get("actor")]:
            s = starts[e.get("actor")].pop(0)
            rows.append([f"Agent session · {e.get('actor')}", f"{s.get('time')} → {e.get('time')}", _span(s.get("time"), e.get("time")),
                         "Elapsed start/stop interval; no per-model-call breakdown."])
    by_tool = defaultdict(float)
    for e in events:
        d = e.get("details") or {}
        if e.get("event") == "tool complete" and d.get("runtime_seconds") is not None:
            by_tool[d.get("tool")] += float(d["runtime_seconds"])
    for tool, secs in sorted(by_tool.items(), key=lambda x: -x[1]):
        rows.append([f"Logged tool runtime · {tool}", "sum of invocations", f"{secs:.3f}s",
                     "Measured inside the tool executor; not CPU, model latency or waiting time."])
    return rows


def render(payload: dict) -> str:
    data = json.dumps(payload, default=str).replace("</", "<\\/")
    return (TEMPLATE.read_text(encoding="utf-8").replace("__TITLE__", html.escape(payload["meta"]["title"]))
            .replace("__PAYLOAD__", data))


def _scrub(obj, paths: list[tuple[str, str]]):
    if isinstance(obj, dict):
        return {k: _scrub(v, paths) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v, paths) for v in obj]
    if isinstance(obj, str):
        for old, new in paths:
            obj = obj.replace(old, new)
    return obj


def build(run_dir: Path, out: Path | None = None) -> dict:
    """Write traceability.html for a run folder and return a short summary."""
    payload = collect(run_dir)
    data_path = (read_artifact(run_dir, "run.json") or {}).get("data_path")
    paths = [(str(run_dir), "<run>"), (str(run_dir.parent), "<runs>"), (str(ROOT), "<repo>")]
    if data_path:
        paths.insert(0, (str(Path(data_path).parent), "<data>"))
    paths += [(p.replace("\\", "/"), n) for p, n in paths if "\\" in p]
    payload = _scrub(payload, paths)
    out = out or run_dir / "traceability.html"
    out.write_text(render(payload), encoding="utf-8")
    fails = [f"{c['target']}: {c['check']}" for c in payload["checks"] if c["status"] == "fail"]
    return {"traceability_html": str(out), "nodes": len(payload["nodes"]), "events": len(payload["events"]),
            "failed_checks": fails, "issues": [i["title"] for i in payload["issues"]],
            "complete_run": payload["meta"]["complete"]}
