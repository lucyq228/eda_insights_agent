"""Build traceability.html for a run, finalized or partial. Reads saved artifacts only; never reruns analysis."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from insight_core import trace  # noqa: E402
from insight_core.runner import base_parser, configure_stdout, emit_json, resolve  # noqa: E402


def main() -> None:
    configure_stdout()
    parser = base_parser(__doc__, "coordinator")
    parser.add_argument("--out", help="output path (default: <run>/traceability.html)")
    args = parser.parse_args()
    run_dir = resolve(args)
    out = trace.build(run_dir, Path(args.out) if args.out else None)
    emit_json({**out, "next": "Open the HTML; report failed checks, evidence gaps and material observations to the user"})


if __name__ == "__main__":
    main()
