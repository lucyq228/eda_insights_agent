"""Traceability map: every event and call is kept, links are honest, checks are real."""
import json
import re

import pandas as pd
import pytest

from insight_core import trace
from insight_core.state import MILESTONES, sha, write_artifact

RATE = "rate-change-decomposition"


def _event(time, event, actor="coordinator", message="", **details):
    return {"time": f"2026-11-05T10:{time}", "event": event, "actor": actor, "message": message, "details": details}


@pytest.fixture
def run(tmp_path):
    d = tmp_path / "runs" / "20261105-100000-loans"
    (d / "results").mkdir(parents=True)
    t = pd.DataFrame({"group": ["Higher", "Prime"], "baseline_n": [20, 80], "comparison_n": [40, 60],
                      "baseline_events": [4, 4], "comparison_events": [10, 3]})
    for role in ("baseline", "comparison"):
        t[f"{role}_share"] = t[f"{role}_n"] / 100
        t[f"{role}_rate"] = t[f"{role}_events"] / t[f"{role}_n"]
    t["expected_events"] = t.comparison_n * t.baseline_rate
    t["mix_pp"] = 100 * (t.comparison_share - t.baseline_share) * t.baseline_rate
    t["within_pp"] = 100 * (t.comparison_events - t.expected_events) / 100
    t.to_csv(d / "results/H1.S1__groups.csv", index=False)
    pd.DataFrame({"role": ["baseline", "comparison"], "n": [100, 100], "events": [8, 13]}).to_csv(
        d / "results/H1.S1__cohorts.csv", index=False)
    finding = {"label": "Observed rate change (pp)", "metric": "rate_change_pp", "estimate": 5.0, "n": 200,
               "evidence_type": "descriptive"}
    write_artifact(d, "results/H1.S1.json", {"label": "H1.S1", "tool": RATE, "params": {"by": "group"},
                   "hypothesis": "H1", "purpose": "Screen tier", "summary": "Rate change +5 pp", "findings": [finding],
                   "grouping_columns": {}, "tables": {"groups": {"file": "H1.S1__groups.csv"},
                                                      "cohorts": {"file": "H1.S1__cohorts.csv"}}})
    write_artifact(d, "results/F1.json", {"label": "F1", "tool": RATE, "params": {"by": "group"},
                   "followup_reason": "H1.S1 shows Higher-tier mix; rerun to confirm", "summary": "Rate change +5 pp",
                   "findings": [finding], "grouping_columns": {},
                   "tables": {"groups": {"file": "H1.S1__groups.csv"}, "cohorts": {"file": "H1.S1__cohorts.csv"}}})
    write_artifact(d, "results/multiple-testing-adjustment.json", {"label": "multiple-testing-adjustment",
                   "tool": "multiple-testing-adjustment", "params": {}, "summary": "0 unique tests", "q_values": []})
    artifacts = {
        "run.json": {"run_id": d.name, "data_path": str(tmp_path / "secret" / "loans.csv"), "request": "Why did it rise?"},
        "approved_scope.json": {"project_name": "Loan run", "min_n": 30, "max_followups": 4,
                                "hypotheses": [{"id": "H1"}, {"id": "H2"}]},
        "review.json": {"hypothesis_verdicts": [
            {"id": "H1", "verdict": "supported", "reasoning": "Reconciles.", "evidence": [{"result": "H1.S1"}]},
            {"id": "H2", "verdict": "not_evaluated", "reasoning": "Not pursued.", "evidence": [{"result": "F1"}]}]},
        "insights.json": {"headline_summary": "Rate rose", "insights": [
            {"id": "I1", "title": "Higher-tier mix explains the rise", "statement": "Higher tier grew.",
             "strength": "moderate", "confidence": "medium", "caveats": ["Descriptive"],
             "evidence": [{"result": "H1.S1", "finding": "Observed rate change (pp)"}]},
            {"id": "I2", "title": "Broken citation", "statement": "x", "strength": "weak", "confidence": "low",
             "evidence": [{"result": "H1.S1", "finding": "no such finding"}]}]},
    }
    for _, name, _, upstream in MILESTONES:
        if name in artifacts or name.endswith(("quality.json", "data.json", "index.json")):
            write_artifact(d, name, artifacts.get(name, {}), upstream)
    write_artifact(d, "run.json", artifacts["run.json"])
    mt_sha = sha(d / "results/multiple-testing-adjustment.json")
    events = [_event("00:00", "run start", message="data=loans.csv; request=Why did it rise?"),
              _event("00:05", "scope approved", message="version 1; user said: go ahead"),
              _event("00:06", "prepared data", message="200 rows"),
              _event("00:07", "tool start", message="H1.S1 " + RATE, label="H1.S1", tool=RATE, invocation_id="a1"),
              _event("00:08", "tool complete", message="H1.S1 ok", label="H1.S1", tool=RATE, runtime_seconds=.2,
                     ok=True, invocation_id="a1", result_sha256=sha(d / "results/H1.S1.json")),
              _event("00:09", "tool start", message="multiple-testing-adjustment x", label="multiple-testing-adjustment",
                     tool="multiple-testing-adjustment", invocation_id="m1"),
              _event("00:10", "tool complete", message="multiple-testing-adjustment (1.0s): 0 unique tests",
                     label="multiple-testing-adjustment", tool="multiple-testing-adjustment", runtime_seconds=1.0,
                     ok=True, invocation_id="m1", result_sha256="old-bytes"),
              _event("00:11", "refused", message="F0 adjusted-correlation: blocked"),
              _event("00:12", "shell", actor="agent", message="python .cursor/skills/insight-shelf/scripts/run_tool.py"),
              _event("00:13", "tool start", message="F1 " + RATE, label="F1", tool=RATE),
              _event("00:14", "tool complete", message="F1 ok", label="F1", tool=RATE, runtime_seconds=.2, ok=True),
              _event("00:15", "tool start", message="multiple-testing-adjustment x", label="multiple-testing-adjustment",
                     tool="multiple-testing-adjustment", invocation_id="m2"),
              _event("00:16", "tool complete", message="multiple-testing-adjustment (1.0s): 0 unique tests",
                     label="multiple-testing-adjustment", tool="multiple-testing-adjustment", runtime_seconds=1.0,
                     ok=True, invocation_id="m2", result_sha256=mt_sha),
              _event("00:20", "subagent start", actor="a3-review-insights", message="task=review"),
              _event("00:30", "subagent stop", actor="a3-review-insights", message="status=completed; summary="),
              _event("00:31", "report", actor="review-insights", message="2 insights"),
              _event("00:32", "run finalized", message="Rate rose")]
    (d / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n</script><script>alert(1)\n",
                                    encoding="utf-8")
    return d


def test_every_event_and_call_is_kept_with_honest_links(run):
    p = trace.collect(run)
    nodes = {n["id"]: n for n in p["nodes"]}
    kinds = {(e["a"], e["b"]): e["kind"] for e in p["edges"]}
    assert len(p["events"]) == 17                       # unreadable line is counted, not dropped silently
    calls = [n for n in p["nodes"] if n["kind"] == "call"]
    assert [c["label"] for c in calls] == ["H1.S1", "multiple-testing-adjustment", "F0", "F1", "multiple-testing-adjustment"]
    assert calls[2]["status"] == "refused"               # refusals are visible, shell echoes are not calls
    assert "generated for display" in calls[3]["record"]["invocation_id"]
    mt_calls = [c["id"] for c in calls if c["label"] == "multiple-testing-adjustment"]
    assert kinds[(mt_calls[0], "result:multiple-testing-adjustment")] == "overwritten"
    assert kinds[(mt_calls[1], "result:multiple-testing-adjustment")] == "recorded"
    assert kinds[("result:H1.S1", calls[3]["id"])] == "reason"          # follow-up reason names H1.S1
    assert kinds[("gate:review", "I1")] == "gate"
    assert not any(a.startswith("review:") and b == "I1" for a, b in kinds)  # no invented verdict links
    assert nodes["I1"]["bridge"]["items"][0]["segments"]                 # "Higher" row located by name
    assert "Higher: n 20 → 40" in nodes["I1"]["bridge"]["items"][0]["segments"][0]


def test_checks_are_real_and_failures_stay_visible(run):
    status = {(c["target"], c["check"]): c["status"] for c in trace.collect(run)["checks"]}
    assert status[("H1.S1", "Saved table arithmetic")] == "pass"
    assert status[("multiple-testing-adjustment", "Saved table arithmetic")] == "not evaluated"
    assert status[("I1", "Evidence references resolve")] == "pass"
    assert status[("I2", "Evidence references resolve")] == "fail"
    assert status[("source data", "Recompute group counts from the prepared dataset")] == "not evaluated"
    t = pd.read_csv(run / "results/H1.S1__groups.csv")
    t.loc[0, "mix_pp"] = 99
    t.to_csv(run / "results/H1.S1__groups.csv", index=False)
    status = {(c["target"], c["check"]): c["status"] for c in trace.collect(run)["checks"]}
    assert status[("H1.S1", "Saved table arithmetic")] == "fail"


def test_issues_and_offline_html(run):
    p = trace.collect(run)
    titles = " ".join(i["title"] for i in p["issues"])
    assert "zero tests" in titles and "Overwritten outputs" in titles and "Failed, refused" in titles
    limits = next(i for i in p["issues"] if i["title"] == "Audit trail limits")["observation"]
    assert "code commit" in limits and "unreadable event line" in limits
    out = trace.build(run)
    html = (run / "traceability.html").read_text(encoding="utf-8")
    assert out["complete_run"] and "I2: Evidence references resolve" in out["failed_checks"]
    assert str(run.parent.parent) not in html and "secret" not in html  # local paths scrubbed
    assert html.count("</script>") == 2                                 # payload cannot close its tag
    assert not re.search(r"""(src|href)=["']https?://""", html)         # no external resources
    assert "unrecorded internal activity remains unknown" in html


def test_partial_run_is_labelled(run):
    lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
    (run / "events.jsonl").write_text("\n".join(l for l in lines if "run finalized" not in l), encoding="utf-8")
    p = trace.collect(run)
    assert not p["meta"]["complete"] and p["stats"][-1][0] == "not finalized"
