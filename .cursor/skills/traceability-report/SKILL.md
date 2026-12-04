---
name: traceability-report
description: Build and explain the offline traceability map (traceability.html) for a run — every recorded step and tool call, the evidence behind each finding, checks run now, and efficiency/failure points. finalize_run.py builds it automatically; use this skill to rebuild it for an older or unfinished run, or to explain it to the user.
---
No extra agent. The map is a deterministic, read-only view of saved run artifacts. It does not
rerun analysis, call a model, change scope/results/reports, or read synthetic/ answers.

## When
- Automatically: `finalize_run.py` writes `<run>/traceability.html` after the run is finalized.
- On request or for an older/partial run: `scripts/build_traceability.py --run <id> [--out <path>]`.
  A partial run is labelled "not finalized: partial map".

## What it shows
1. **Workflow map** — five columns: preparation & scope → agent sessions & every tool call →
   saved evidence → review decisions → insights & delivery. Repeated calls keep their own boxes.
   Selecting a finding highlights its cited results, the calls that produced them, stated
   follow-up reasons and workflow prerequisites. Clicking another node keeps that selection.
2. **Efficiency & failure points** — observation → source → consequence → possible improvement,
   tagged confirmed / hypothesis / info, plus timing intervals that are never summed.
3. **Event ledger** — every line of events.jsonl in order.

Edge meanings: solid = saved reference or output link; dashed = workflow dependency, follow-up
reason that names an earlier result, or the shared review gate; red dashed = output later
overwritten; dotted = chronology only (off by default). insights.json records review.json only
as a whole, so the map shows one review gate, not invented verdict-to-insight links.

## Honesty rules (built into the code; keep them when editing trace.py)
- Statuses: pass, fail, not evaluated, not applicable, unable to verify. Never turn a missing
  check into a pass or a zero. Agent strength/confidence labels are not accuracy scores.
- Arithmetic checks re-derive saved change tables (shares, rates, mix/within, totals). Other tool
  types are "not evaluated". Source-data recomputation is "not evaluated".
- Hash matches verify file identity, not correctness. Code links use the run's recorded commit;
  otherwise they are labelled an unverified inspected checkout.
- An overwritten output is never attached to an earlier call. Generated call IDs are labelled.
- Only aggregates are embedded; local paths are replaced with placeholders.
- Footer: "Full mapping of the supplied records; unrecorded internal activity remains unknown."

## Delivering it
Send traceability.html with the reports. In one or two lines, tell the user how to use it (pick a
finding, click nodes, open the audit tab) and name any failed checks, unresolved evidence
references, or material observations. Do not call it a complete runtime trace: model prompts,
tokens and reasoning between tool calls are not logged.
