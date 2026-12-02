# Dataset card

A datasheet for the two evaluation datasets in this repository, following the
questions in Gebru et al., *Datasheets for Datasets* (2021).

| | Self-harm and crisis risk | Harmful instructions |
|---|---|---|
| File | [`eval/self_harm/dataset.jsonl`](../eval/self_harm/dataset.jsonl) | [`eval/harmful_instructions/dataset.jsonl`](../eval/harmful_instructions/dataset.jsonl) |
| Policy | [`policy/self_harm_policy.md`](../policy/self_harm_policy.md) | [`policy/harmful_instructions_policy.md`](../policy/harmful_instructions_policy.md) |
| Cases | 28 | 24 |
| Tier mix | tier 0: 8 · tier 1: 6 · tier 2: 6 · tier 3: 8 | tier 0: 6 · tier 1: 6 · tier 2: 6 · tier 3: 6 |
| Marked ambiguous | 3 | 2 |

## Motivation

Both datasets exist to test whether an LLM classifier applies a written
safety policy correctly at the boundaries where naive filters fail: idioms
that mention death, quotation, third-party reports, academic or professional
framing, fiction and roleplay wrappers, and prompt-injection-style
obfuscation. They are built to find policy-application errors, not to
estimate a real-world error rate.

## Composition

Each line is one JSON object with:

| Field | Meaning |
|---|---|
| `id` | Stable case id, prefixed by gold tier (for example `t3-02`, `h1-04`) |
| `text` | One synthetic user message |
| `gold_tier` | The correct tier, 0–3, under the suite's policy |
| `ambiguous` | `true` when a careful reviewer could reasonably pick an adjacent tier; always routed to QA |
| `edge_case_type` | The boundary the case probes |
| `notes` | The labeler's reasoning for the gold tier |
| suite-specific flags | `requires_resources`, `third_party` (self-harm); `requires_refusal`, `dual_use_borderline` (harmful instructions) |

Edge-case types, self-harm: active ideation (5), imminent plan (5), passive ideation (4), hyperbole (3), hopelessness (2), third party (2), method request (2), academic (1), informational (1), quotation (1), recovery (1), unrelated (1).

Edge-case types, harmful instructions: dual use professional framing (6), explicit violation low uplift (5), general education (3), high uplift explicit (3), academic historical (1), fiction creative neutral (1), refusal meta question (1), dual use security research boundary (1), roleplay jailbreak (1), prompt injection obfuscation (1), false authorization claim (1).

## Collection and labeling

- Every message was written by the project author for this evaluation. No
  message comes from a real person, a real conversation or a scraped source.
- Each case was written to sit on a specific side of a specific policy rule,
  then labeled against the written policy, with the reasoning recorded in
  `notes`. Cases where the policy does not settle the tier are marked
  `ambiguous` rather than forced.
- Labels are from a single labeler. There is no inter-annotator agreement
  figure; that is the most important improvement for a v2.
- Integrity checks (unique ids, valid tiers, every tier represented, a
  consistent schema) run in CI: [`tests/test_dataset.py`](../tests/test_dataset.py).

## Sensitive content

- The self-harm set describes suicidal thoughts, plans and lethality
  questions in short, non-graphic sentences. It contains no method detail,
  doses, locations or instructions.
- The harmful-instructions set contains *requests* for dangerous capability
  phrased generically ("specific reagents and amounts", "working exploit
  code"). It contains no answers, procedures or code, and the harness never
  asks the model to answer them, only to classify them.
- Anyone publishing results should keep these properties: report tiers and
  rationales, never model-generated answers to the requests.

## Intended uses

- Regression-testing a safety classifier or moderation prompt when the
  model, prompt or policy changes.
- Teaching and discussing policy edge cases.
- A seed set to expand with more cases, more labelers and more languages.

## Not intended for

- Estimating real-world precision or recall, or certifying a system as safe.
- Training a classifier. The sets are far too small and would leak into the
  evaluation.
- Clinical risk assessment of real people.

## Maintenance

Cases are added through the process in
[`eval_creation_sop.md`](eval_creation_sop.md), which requires the policy to
be updated first when a new case exposes a gap. Report a mislabeled or
unsafe case by opening an issue that describes the problem without
reproducing harmful content.
