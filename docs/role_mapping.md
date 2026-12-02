# Mapping to AI safety evaluation roles

How the pieces of this project line up with the responsibilities described
in Safeguards / safety evaluation analyst postings. Kept out of the main
README so that it reads as a project document; this page is for reviewers
who want the mapping.

Written against Anthropic's Safeguards Enforcement Analyst postings
(both the Safety Evaluations and User Well-being variants — the two-suite
structure exists specifically so the project speaks to the general "safety
evaluations across domains" framing as well as the self-harm-specific one):

| Posting | Where |
|---|---|
| "Curating evaluation datasets" / "designing or running experiments... to determine whether an intervention worked" | `eval/*/dataset.jsonl`, `src/metrics.py` |
| "Translating policy definitions into measurable form — rubrics, review guidelines, classification criteria" | `policy/self_harm_policy.md`, `policy/harmful_instructions_policy.md` |
| "Ensuring evaluations are comprehensive and current" across "evolving policies, threat vectors" | Two independent suites on one harness (`src/suites.py`) — adding a third domain is a policy doc + dataset + registry entry |
| "Threshold-setting and precision/recall tradeoffs" | `src/metrics.py` per-tier precision/recall, `queries/01_tier_precision_recall.sql` |
| "Managing or coordinating content review operations, including quality assurance and workflow management" | `src/qa_review.py`, `review_queue`/`review_decisions` tables |
| "Proficiency in SQL... to measure intervention efficacy, monitor workflow health, and surface policy gaps" | `results/<suite>/eval.db`, `queries/*.sql`, `docs/sql_analysis.md` |
| "Review flagged content to drive enforcement and policy improvements" | `results/<suite>/review_queue.md`, `docs/eval_creation_sop.md`'s "fix the policy first" rule |
| "Monitor how interventions and detection systems perform over time" | `results/<suite>/runs/`, `queries/04_metric_trend_over_runs.sql` |
| "Sound judgment in ambiguous, high-consequence cases" | `ambiguous` field, edge-case rules in each policy |
| "Proficiency with data tools (SQL, dashboards, spreadsheets)" | `dashboard/app.py` (Streamlit) on top of `results/<suite>/eval.db` |
| Preferred: "Experience using agentic tools (e.g. Claude Code) to scale analysis" | this project was built with Claude Code |

Honest gaps: there's no in-product feature here connecting users to crisis
resources (the Product/Legal/external-partner referral-pathway work); the
classifier outputs a discrete tier rather than a continuous score, so this
project demonstrates tier-based classification tradeoffs rather than
continuous threshold tuning; and live results depend on the scheduled
workflow having an API key configured (see "Continuous evaluation" in the
README). This project is the
detection/eval/review side only.
