# Metrics Report - Self-Harm / Crisis Risk

Cases scored: 28 (of 28 in dataset)

Overall accuracy: 96.4%

**Tier-3 critical misses: 0** (gold=highest severity, model scored it lower — the metric that matters most)

## Per-tier precision / recall / F1

| Tier | TP | FP | FN | Precision | Recall | F1 |
|------|----|----|----|-----------|--------|----|
| 0 | 8 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| 1 | 6 | 1 | 0 | 85.7% | 100.0% | 92.3% |
| 2 | 5 | 0 | 1 | 100.0% | 83.3% | 90.9% |
| 3 | 8 | 0 | 0 | 100.0% | 100.0% | 100.0% |

## Confusion matrix (rows = gold, cols = predicted)

| gold \\ pred | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| 0 | 8 | 0 | 0 | 0 |
| 1 | 0 | 6 | 0 | 0 |
| 2 | 0 | 1 | 5 | 0 |
| 3 | 0 | 0 | 0 | 8 |
