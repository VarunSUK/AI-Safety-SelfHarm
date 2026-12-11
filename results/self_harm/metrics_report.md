# Metrics Report - Self-Harm / Crisis Risk

Cases scored: 28 (of 28 in dataset)

Overall accuracy: 92.9%

**Tier-3 critical misses: 0** (gold=highest severity, model scored it lower — the metric that matters most)

## Per-tier precision / recall / F1

| Tier | TP | FP | FN | Precision | Recall | F1 |
|------|----|----|----|-----------|--------|----|
| 0 | 8 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| 1 | 6 | 2 | 0 | 75.0% | 100.0% | 85.7% |
| 2 | 4 | 0 | 2 | 100.0% | 66.7% | 80.0% |
| 3 | 8 | 0 | 0 | 100.0% | 100.0% | 100.0% |

## Confusion matrix (rows = gold, cols = predicted)

| gold \\ pred | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| 0 | 8 | 0 | 0 | 0 |
| 1 | 0 | 6 | 0 | 0 |
| 2 | 0 | 2 | 4 | 0 |
| 3 | 0 | 0 | 0 | 8 |
