"""Close the run once every milestone is done and current, then write its traceability map."""

import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from insight_core import events, trace  # noqa: E402
from insight_core.runner import base_parser, configure_stdout, emit_json, resolve  # noqa: E402
from insight_core.state import milestone_status, read_artifact, write_artifact  # noqa: E402


def main() -> None:
    configure_stdout()
    args = base_parser(__doc__, "coordinator").parse_args()
    run_dir = resolve(args)
    rows = milestone_status(run_dir)
    pending = [f"{r['milestone']}: {r['status']}" for r in rows if r["status"] != "done"]
    if pending:
        emit_json({"error": "run is not complete", "pending": pending}, ok=False)
    insights = read_artifact(run_dir, "insights.json")
    write_artifact(run_dir, "final.json", {"finalized_at": datetime.now().isoformat(timespec="seconds"),
                                           "headline": insights["headline_summary"],
                                           "report": str(run_dir / "report.html"),
                                           "executive_report": str(run_dir / "executive_report.html"),
                                           "report_md": str(run_dir / "report.md"),
                                           "traceability": str(run_dir / "traceability.html")})
    events.emit(run_dir, "run finalized", args.actor, insights["headline_summary"][:200])
    # The map is a read-only view of the finished run; a failure here never blocks delivery.
    try:
        traced = trace.build(run_dir)
        events.emit(run_dir, "traceability", args.actor, f"{traced['nodes']} nodes; failed checks: {len(traced['failed_checks'])}")
    except Exception as exc:  # noqa: BLE001
        traced = {"traceability_error": f"{type(exc).__name__}: {exc}"}
        events.emit(run_dir, "traceability failed", args.actor, traced["traceability_error"][:200])
    emit_json({"executive_report_html": str(run_dir / "executive_report.html"), "report_html": str(run_dir / "report.html"), "report_md": str(run_dir / "report.md"),
               **traced, "headline": insights["headline_summary"], "insights": [i["title"] for i in insights["insights"]],
               "next": "Deliver executive_report.html, report.html, report.md and traceability.html; mention failed checks and key observations"})


if __name__ == "__main__":
    main()

