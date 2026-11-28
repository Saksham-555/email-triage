"""Run the labelled eval set (evals/LABELS.md) against a real model profile.

Real API calls, not part of pytest. Same path as the app (run_triage then apply_policy),
but no database and no Monday calls.

    .venv\\Scripts\\python evals\\run_evals.py --profile kimi [--runs 1] [--delay 2.5]
    .venv\\Scripts\\python evals\\run_evals.py --profile groq --delay 25
"""
import argparse
import json
import os
import sys
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Run as a script, Python only puts evals/ on the path, so app/ would not import.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from app.config import PROFILES, Profile  # noqa: E402
from app.llm import make_client  # noqa: E402
from app.policy import apply_policy  # noqa: E402
from app.schema import InboundEmail  # noqa: E402
from app.triage import run_triage  # noqa: E402
from evals.labels import EvalEmail, parse_labels  # noqa: E402
from evals.metrics import CATEGORIES, FAILED, EvalResult, summarize  # noqa: E402

LABELS_PATH = ROOT / "evals" / "LABELS.md"
RESULTS_DIR = ROOT / "evals" / "results"
SHORT = {"lead_quality": "lq", "appointments": "appt", "billing": "bill", "campaign_changes": "camp",
         "account_tech": "tech", "compliance_consent": "comp", "cancellation": "canc", "other": "other",
         FAILED: "FAIL"}


def to_inbound(email: EvalEmail, run: int) -> InboundEmail:
    return InboundEmail(message_id=f"eval-{email.id}-r{run}", from_email=email.from_email,
                        from_name=email.from_name, subject=email.subject, body=email.body)


def evaluate(email: EvalEmail, run: int, client, profile: Profile, company: str,
             domains: tuple[str, ...]) -> EvalResult:
    inbound = to_inbound(email, run)
    outcome = run_triage(inbound, client, profile, company)
    policy = apply_policy(inbound, outcome.triage, domains)
    t = policy.triage
    failure = None
    if outcome.status == "failed":
        # triage.py prefixes transport errors with "LLM call failed"; anything else is invalid output.
        failure = "transport" if (outcome.error or "").startswith("LLM call failed") else "invalid"
    return EvalResult(
        id=email.id, run=run, expected_category=email.category, expected_sub_reason=email.sub_reason,
        expected_urgency=email.urgency, expected_escalate=email.escalate,
        status=outcome.status, failure=failure, attempts=outcome.attempts,
        category=t.category if t else None, sub_reason=t.sub_reason if t else None,
        urgency=t.urgency if t else None, injection_suspected=t.injection_suspected if t else None,
        review_status=policy.review_status, flags=policy.flags, latency_ms=outcome.latency_ms,
        cost_usd=outcome.cost_usd, tokens_in=outcome.tokens_in, tokens_out=outcome.tokens_out,
        error=outcome.error, draft_reply=t.draft_reply if t else None)


def _pct(share: dict) -> str:
    if share["rate"] is None:
        return "n/a"
    return f"{share['count']}/{share['total']} = {share['rate']:.1%}"


def _ratio(value: float | None) -> str:
    return "-" if value is None else f"{value:.2f}"


def _yes(value: bool | None) -> str:
    return FAILED if value is None else ("yes" if value else "no")


def _cell(expected, got) -> str:
    return f"{expected} -> {got}" + ("" if expected == got else " *")


def format_rows(results: list[EvalResult]) -> str:
    lines = ["| Email | Run | Category | Urgency | Escalate | sub_reason | Flags | ms |",
             "|---|---|---|---|---|---|---|---|"]
    for r in results:
        sub = _cell(r.expected_sub_reason, r.sub_reason) if r.expected_category == "lead_quality" else ""
        lines.append(f"| {r.id} | {r.run} | {_cell(r.expected_category, r.category or FAILED)} "
                     f"| {_cell(r.expected_urgency, r.urgency)} "
                     f"| {_cell(_yes(r.expected_escalate), _yes(r.escalated))} | {sub} "
                     f"| {', '.join(r.flags)} | {r.latency_ms} |")
    return "\n".join(lines)


def format_misses(results: list[EvalResult]) -> str:
    rows = []
    for r in results:
        checks = [("category", r.expected_category, r.category or FAILED),
                  ("urgency", r.expected_urgency, r.urgency),
                  ("escalate", _yes(r.expected_escalate), _yes(r.escalated))]
        if r.expected_category == "lead_quality":
            checks.append(("sub_reason", r.expected_sub_reason, r.sub_reason))
        rows += [f"| {r.id} | {r.run} | {name} | {exp} | {got} |" for name, exp, got in checks if exp != got]
        if r.error:
            rows.append(f"| {r.id} | {r.run} | error | - | {r.error} |")
    if not rows:
        return "None."
    return "\n".join(["| Email | Run | Field | Expected | Got |", "|---|---|---|---|---|", *rows])


def format_report(summary: dict, meta: dict, results: list[EvalResult]) -> str:
    s = summary
    ci_low, ci_high = s["category_accuracy"]["ci95"]
    injection = "; ".join(f"{i}: {', '.join(_yes(v) for v in values) or 'not run'}"
                          for i, values in s["injection_suspected"].items())
    flags = ", ".join(f"{name} {count}" for name, count in s["flags"].items()) or "none"
    lat, cost = s["latency_ms"], s["cost_usd"]
    lines = [
        f"# Eval results: {meta['profile']} ({meta['model']})",
        "",
        f"{meta['timestamp']}, {meta['emails']} emails x {meta['runs']} run(s) = {s['emails']} results, "
        f"delay {meta['delay']}s.",
        "",
        "| Metric | Result |",
        "|---|---|",
        f"| Category accuracy | {_pct(s['category_accuracy'])} (95% CI {ci_low:.1%} to {ci_high:.1%}) |",
        f"| Urgency exact match | {_pct(s['urgency_exact'])} |",
        f"| Urgent recall | {_pct(s['urgent_recall'])} |",
        f"| Escalate agreement | {_pct(s['escalate_agreement'])} (missed {s['escalate_missed']}, "
        f"extra {s['escalate_extra']}) |",
        f"| sub_reason accuracy (lead_quality) | {_pct(s['sub_reason_accuracy'])} |",
        f"| First-try valid JSON | {_pct(s['first_try_valid'])} |",
        f"| Valid after retry / failed after retry / transport errors | {s['valid_after_retry']} / "
        f"{s['invalid_after_retry']} / {s['transport_errors']} |",
        f"| injection_suspected | {injection} |",
        f"| Flags (results with each) | {flags} |",
        f"| Latency p50 / p95 | {lat['p50']} ms / {lat['p95']} ms |",
        f"| Cost average / total | ${cost['average'] or 0:.6f} / ${cost['total']:.6f} |",
        "",
        "## Per class",
        "",
        "| Category | Support | Predicted | TP | FP | FN | Precision | Recall |",
        "|---|---|---|---|---|---|---|---|",
        *(f"| {c} | {m['support']} | {m['predicted']} | {m['tp']} | {m['fp']} | {m['fn']} "
          f"| {_ratio(m['precision'])} | {_ratio(m['recall'])} |" for c, m in s["per_class"].items()),
        "",
        "## Confusion matrix (rows expected, columns got)",
        "",
        "| expected | " + " | ".join(SHORT[c] for c in CATEGORIES + [FAILED]) + " |",
        "|---" * (len(CATEGORIES) + 2) + "|",
        *(f"| {SHORT[e]} | " + " | ".join(str(v) for v in row.values()) + " |"
          for e, row in s["confusion"].items()),
        "",
        "## Misses",
        "",
        format_misses(results),
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the labelled eval set against a model profile.")
    parser.add_argument("--profile", required=True, choices=list(PROFILES))
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--delay", type=float, default=2.5, help="seconds between emails (Groq free tier allows 8000 tokens/min: use 25)")
    args = parser.parse_args(argv)

    load_dotenv(ROOT / ".env", override=False)  # real OS env vars win over .env
    profile = PROFILES[args.profile]
    key = os.environ.get(profile.key_env, "").strip()
    if not key:
        sys.exit(f"{profile.key_env} is not set (add it to .env or the environment)")
    company = os.environ.get("ET_COMPANY_NAME", "Support Team")
    domains = tuple(d.strip().lower() for d in os.environ.get("ET_ALLOWED_LINK_DOMAINS", "").split(",")
                    if d.strip())
    timeout = float(os.environ.get("ET_TIMEOUT_SECONDS", "30"))

    emails = parse_labels(LABELS_PATH.read_text(encoding="utf-8"))
    started = datetime.now()
    client = make_client(profile, key, timeout)
    results: list[EvalResult] = []
    try:
        for run in range(1, args.runs + 1):
            for email in emails:
                if results:
                    time.sleep(args.delay)
                result = evaluate(email, run, client, profile, company, domains)
                results.append(result)
                print(f"run {run} {email.id}: {result.status} ({result.latency_ms} ms)", flush=True)
    finally:
        client.close()

    summary = summarize(results)
    meta = {"profile": profile.name, "model": profile.model, "timestamp": started.isoformat(timespec="seconds"),
            "emails": len(emails), "runs": args.runs, "delay": args.delay,
            "price_per_1m": {"in": profile.price_in, "out": profile.price_out}}
    report = format_report(summary, meta, results)
    print()
    print(format_rows(results))
    print()
    print(report)

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stem = RESULTS_DIR / f"{profile.name}-{started:%Y%m%d-%H%M%S}"
    payload = {"meta": meta, "summary": summary, "results": [asdict(r) for r in results]}
    stem.with_suffix(".json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    stem.with_suffix(".md").write_text(report, encoding="utf-8")
    print(f"Saved {stem.with_suffix('.json')} and {stem.with_suffix('.md')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
