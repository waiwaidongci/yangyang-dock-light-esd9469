"""Check indicator optics using Rosner's two-sided generalized ESD test."""
import numpy as np
from scipy.stats import shapiro, t

from src.domain.numeric import matrix, number


def rosner(residuals, alpha, maximum):
    remaining = np.arange(len(residuals))
    ranked = []
    rejected = 0
    for step in range(1, maximum + 1):
        current = residuals[remaining]
        scale = np.std(current, ddof=1)
        if scale < 1e-10:
            break
        deviations = np.abs(current - np.mean(current)) / scale
        position = int(np.argmax(deviations))
        count = len(current)
        critical_t = t.isf(alpha / (2 * count), df=count - 2)
        critical = (count - 1) * critical_t / np.sqrt(count * (count - 2 + critical_t ** 2))
        ratio = deviations[position]
        ranked.append((int(remaining[position]), number(ratio), number(critical)))
        remaining = np.delete(remaining, position)
        # Rosner's test keeps through the last significant round, including
        # any masked candidates removed before reaching that round.
        if ratio > critical:
            rejected = step
    return ranked, rejected


def evaluate(rows, params):
    ordered = sorted(rows, key=lambda row: row["id"])
    readings = matrix(ordered, ("reference_lux", "measured_lux"))
    residuals = (readings[:, 1] / readings[:, 0] - 1) * 100
    if np.std(residuals, ddof=1) < 1e-8:
        raise ValueError("Bench readings have no measurable variation. Repeat the reference calibration.")
    maximum = min(16, max(1, len(rows) // 10))
    ranked, count = rosner(residuals, params.alpha, maximum)
    rejected = {index for index, _, _ in ranked[:count]}
    retained = np.array([value for i, value in enumerate(residuals) if i not in rejected])
    if np.ptp(retained) < 1e-8:
        raise ValueError("Retained calibration measurements have no spread to evaluate the reference fit.")
    # The residual normality check is diagnostic after screening, not an
    # independent estimate of the false positive rate of this staged test.
    probability = shapiro(retained).pvalue
    candidates = {index: (rank, statistic, critical)
                  for rank, (index, statistic, critical) in enumerate(ranked, start=1)}
    def result_record(index, row):
        rank, statistic, cutoff = candidates.get(index, (None, None, None))
        return {"id": row["id"], "relative_lux_error_pct": number(residuals[index]),
                "inspection_order": rank, "esd_statistic": statistic,
                "critical_value": cutoff, "review": index in rejected}

    return {
        "metrics": {
            "retained_fit_probability": number(probability),
            "recheck_count": len(rejected),
            "retained_reference_bias_pct": number(retained.mean()),
        },
        "diagnostics": {
            "alpha": params.alpha,
            "candidate_limit": maximum,
            "retained_standard_deviation_pct": number(retained.std(ddof=1)),
            "sequential_rounds": [{"inspection_order": rank, "id": ordered[index]["id"],
                                   "esd_statistic": ratio, "critical_value": cutoff}
                                  for rank, (index, ratio, cutoff) in enumerate(ranked, start=1)],
        },
        "records": [result_record(i, row) for i, row in enumerate(ordered)],
    }
