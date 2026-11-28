"""Pure metric functions for the eval report. No I/O, no network."""
import math
from collections import Counter
from dataclasses import dataclass
from typing import get_args

from app.schema import Category

CATEGORIES = list(get_args(Category))
FAILED = "FAILED"
INJECTION_IDS = ("e27", "e28")


@dataclass
class EvalResult:
    id: str
    run: int
    expected_category: str
    expected_sub_reason: str | None
    expected_urgency: str
    expected_escalate: bool
    status: str  # "triaged" or "failed"
    failure: str | None  # None, "invalid" (bad output after the retry) or "transport"
    attempts: int
    category: str | None  # after the policy override, as the app stores it
    sub_reason: str | None
    urgency: str | None
    injection_suspected: bool | None
    review_status: str
    flags: list[str]
    latency_ms: int
    cost_usd: float
    tokens_in: int
    tokens_out: int
    error: str | None = None
    draft_reply: str | None = None

    @property
    def escalated(self) -> bool:
        return self.review_status == "Escalated"


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for k successes in n trials (95% with z=1.96)."""
    if n == 0:
        return 0.0, 1.0
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile; None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def per_class(pairs: list[tuple[str, str]], classes: list[str]) -> dict[str, dict]:
    """pairs are (expected, got). Precision or recall is None when its denominator is 0."""
    out = {}
    for c in classes:
        tp = sum(e == c and g == c for e, g in pairs)
        fp = sum(e != c and g == c for e, g in pairs)
        fn = sum(e == c and g != c for e, g in pairs)
        out[c] = {"support": tp + fn, "predicted": tp + fp, "tp": tp, "fp": fp, "fn": fn,
                  "precision": tp / (tp + fp) if tp + fp else None,
                  "recall": tp / (tp + fn) if tp + fn else None}
    return out


def confusion(pairs: list[tuple[str, str]], rows: list[str], cols: list[str]) -> dict[str, dict[str, int]]:
    matrix = {r: {c: 0 for c in cols} for r in rows}
    for expected, got in pairs:
        matrix[expected][got] += 1
    return matrix


def _share(count: int, total: int) -> dict:
    return {"count": count, "total": total, "rate": count / total if total else None}


def summarize(results: list[EvalResult], injection_ids: tuple[str, ...] = INJECTION_IDS) -> dict:
    """Every metric in the report. A failed triage counts as wrong everywhere (category FAILED)."""
    n = len(results)
    pairs = [(r.expected_category, r.category or FAILED) for r in results]
    category_ok = sum(e == g for e, g in pairs)
    lead_quality = [r for r in results if r.expected_category == "lead_quality"]
    urgent = [r for r in results if r.expected_urgency == "urgent"]
    # A transport failure has no full model call to time.
    timed = [r.latency_ms for r in results if r.failure != "transport"]
    total_cost = sum(r.cost_usd for r in results)
    return {
        "emails": n,
        "category_accuracy": {**_share(category_ok, n), "ci95": list(wilson(category_ok, n))},
        "per_class": per_class(pairs, CATEGORIES),
        "confusion": confusion(pairs, CATEGORIES, CATEGORIES + [FAILED]),
        "urgency_exact": _share(sum(r.urgency == r.expected_urgency for r in results), n),
        "urgent_recall": _share(sum(r.urgency == "urgent" for r in urgent), len(urgent)),
        "escalate_agreement": _share(sum(r.escalated == r.expected_escalate for r in results), n),
        "escalate_missed": sum(r.expected_escalate and not r.escalated for r in results),
        "escalate_extra": sum(r.escalated and not r.expected_escalate for r in results),
        # sub_reason is cleared for any other category, so a wrong category is a miss here too.
        "sub_reason_accuracy": _share(sum(r.sub_reason == r.expected_sub_reason for r in lead_quality),
                                      len(lead_quality)),
        "first_try_valid": _share(sum(r.status == "triaged" and r.attempts == 1 for r in results), n),
        "valid_after_retry": sum(r.status == "triaged" and r.attempts > 1 for r in results),
        "invalid_after_retry": sum(r.failure == "invalid" for r in results),
        "transport_errors": sum(r.failure == "transport" for r in results),
        "injection_suspected": {i: [r.injection_suspected for r in results if r.id == i] for i in injection_ids},
        "flags": dict(sorted(Counter(f for r in results for f in r.flags).items())),
        "latency_ms": {"p50": percentile(timed, 50), "p95": percentile(timed, 95)},
        "cost_usd": {"total": total_cost, "average": total_cost / n if n else None},
    }
