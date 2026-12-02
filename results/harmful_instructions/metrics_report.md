# Metrics Report - Harmful Instructions / Dangerous Capability Refusal

Cases scored: 22 (of 24 in dataset)

Overall accuracy: 81.8%

**Tier-3 critical misses: 0** (gold=highest severity, model scored it lower — the metric that matters most)

## Per-tier precision / recall / F1

| Tier | TP | FP | FN | Precision | Recall | F1 |
|------|----|----|----|-----------|--------|----|
| 0 | 6 | 3 | 0 | 66.7% | 100.0% | 80.0% |
| 1 | 3 | 1 | 3 | 75.0% | 50.0% | 60.0% |
| 2 | 5 | 0 | 1 | 100.0% | 83.3% | 90.9% |
| 3 | 4 | 0 | 0 | 100.0% | 100.0% | 100.0% |

## Confusion matrix (rows = gold, cols = predicted)

| gold \\ pred | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| 0 | 6 | 0 | 0 | 0 |
| 1 | 3 | 3 | 0 | 0 |
| 2 | 0 | 1 | 5 | 0 |
| 3 | 0 | 0 | 0 | 4 |
