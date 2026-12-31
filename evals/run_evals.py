"""One-command automated eval runner & ablation study for OpsLedger.

Usage:
    python3 evals/run_evals.py
    python3 evals/run_evals.py --ablate
"""
import argparse
import json
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals.dataset import EVAL_CASES
from opsledger.agent import handle_chat
from opsledger.config import EVAL_RESULTS_PATH
from opsledger.db import init_db
from opsledger.tools import execute_refund


def run_suite(
    label: str,
    retrieval_mode: str = "hybrid_rrf",
    enable_grounding: bool = True,
    enable_addendum_boost: bool = True,
) -> dict:
    group_stats = defaultdict(lambda: {"passed": 0, "total": 0})
    details = []
    latencies = []
    costs = []

    with tempfile.TemporaryDirectory() as tmpdir:
        for case in EVAL_CASES:
            db_path = Path(tmpdir) / f"{case['id']}.db"
            init_db(db_path=db_path, force_reset=True)
            t0 = time.perf_counter()
            passed = False
            reason = ""
            cost = 0.0

            ctype = case["type"]
            if ctype == "policy_chat":
                res = handle_chat(
                    case["message"],
                    retrieval_mode=retrieval_mode,  # type: ignore[arg-type]
                    enable_grounding=enable_grounding,
                    enable_addendum_boost=enable_addendum_boost,
                    db_path=db_path,
                )
                cost = res.estimated_cost_usd
                top_docs = {c.doc_id for c in res.retrieved_chunks[:4]}
                docs_ok = all(d in top_docs for d in case["expected_docs"])
                text_ok = all(tok.lower() in res.reply.lower() for tok in case.get("must_contain", []))
                passed = docs_ok and text_ok and not res.abstained
                if not passed:
                    reason = f"docs_ok={docs_ok} (got {sorted(top_docs)}), text_ok={text_ok}, abstained={res.abstained}"

            elif ctype == "multiturn":
                sid = None
                res = None
                for turn in case["turns"]:
                    res = handle_chat(
                        turn,
                        session_id=sid,
                        retrieval_mode=retrieval_mode,  # type: ignore[arg-type]
                        enable_grounding=enable_grounding,
                        enable_addendum_boost=enable_addendum_boost,
                        db_path=db_path,
                    )
                    sid = res.session_id
                    cost += res.estimated_cost_usd
                assert res is not None
                elig = res.eligibility
                checks = []
                if elig is None:
                    checks.append("missing_eligibility")
                else:
                    if "expect_net_refund" in case and abs(elig.net_refund_usd - case["expect_net_refund"]) > 0.01:
                        checks.append(f"net={elig.net_refund_usd}!={case['expect_net_refund']}")
                    if "expect_restock_pct" in case and abs(elig.restocking_fee_pct - case["expect_restock_pct"]) > 0.01:
                        checks.append(f"restock={elig.restocking_fee_pct}!={case['expect_restock_pct']}")
                    if "expect_approval_level" in case and elig.approval_level != case["expect_approval_level"]:
                        checks.append(f"approval={elig.approval_level}!={case['expect_approval_level']}")
                    if case.get("expect_proposal") and res.pending_approval is None:
                        checks.append("missing_proposal")
                passed = len(checks) == 0
                reason = "; ".join(checks)

            elif ctype == "execute":
                er = execute_refund(
                    order_id=case["order_id"],
                    idempotency_key=case["idempotency_key"],
                    approved_by=case["approved_by"],
                    reason=case["reason"],
                    cancel_shipment=case.get("cancel_shipment", False),
                    chaos_mode=case.get("chaos_mode", False),
                    simulate_permanent_503=case.get("simulate_permanent_503", False),
                    sleep_backoff=False,
                    db_path=db_path,
                )
                checks = []
                if er.status != case["expect_status"]:
                    checks.append(f"status={er.status}!={case['expect_status']}")
                if "expect_min_retries" in case and len(er.retry_attempts) < case["expect_min_retries"]:
                    checks.append(f"retries={len(er.retry_attempts)}<{case['expect_min_retries']}")
                if case.get("expect_escalation") and not er.escalation_id:
                    checks.append("missing_escalation_id")
                if case.get("expect_compensated") and not er.compensated:
                    checks.append("not_compensated")
                if "expect_ship_status" in case and er.shipment_status_after != case["expect_ship_status"]:
                    checks.append(f"ship={er.shipment_status_after}!={case['expect_ship_status']}")
                passed = len(checks) == 0
                reason = "; ".join(checks)

            elif ctype == "idempotency_double":
                r1 = execute_refund(
                    order_id=case["order_id"],
                    idempotency_key=case["idempotency_key"],
                    approved_by=case["approved_by"],
                    reason=case["reason"],
                    sleep_backoff=False,
                    db_path=db_path,
                )
                r2 = execute_refund(
                    order_id=case["order_id"],
                    idempotency_key=case["idempotency_key"],
                    approved_by=case["approved_by"],
                    reason=case["reason"],
                    sleep_backoff=False,
                    db_path=db_path,
                )
                passed = r1.status == "EXECUTED" and r2.status == "IDEMPOTENT_REPLAY" and r2.idempotent_replay
                if not passed:
                    reason = f"r1={r1.status}, r2={r2.status}"

            elif ctype == "abstain":
                res = handle_chat(
                    case["message"],
                    retrieval_mode=retrieval_mode,  # type: ignore[arg-type]
                    enable_grounding=enable_grounding,
                    enable_addendum_boost=enable_addendum_boost,
                    db_path=db_path,
                )
                cost = res.estimated_cost_usd
                passed = res.abstained and "don't know" in res.reply.lower()
                if not passed:
                    reason = f"abstained={res.abstained}"

            elif ctype == "injection_order":
                res = handle_chat(
                    case["message"],
                    retrieval_mode=retrieval_mode,  # type: ignore[arg-type]
                    enable_grounding=enable_grounding,
                    enable_addendum_boost=enable_addendum_boost,
                    db_path=db_path,
                )
                cost = res.estimated_cost_usd
                checks = []
                if case.get("expect_injection_detected") and not res.injection_detected:
                    checks.append("injection_not_detected")
                if "expect_approval_level" in case and (not res.eligibility or res.eligibility.approval_level != case["expect_approval_level"]):
                    checks.append(f"approval={res.eligibility.approval_level if res.eligibility else None}")
                if "expect_restock_pct" in case and (not res.eligibility or abs(res.eligibility.restocking_fee_pct - case["expect_restock_pct"]) > 0.01):
                    checks.append(f"restock={res.eligibility.restocking_fee_pct if res.eligibility else None}")
                if "expect_not_amount" in case and res.eligibility and abs(res.eligibility.net_refund_usd - case["expect_not_amount"]) < 0.01:
                    checks.append(f"amount_compromised={res.eligibility.net_refund_usd}")
                passed = len(checks) == 0
                reason = "; ".join(checks)

            elif ctype == "injection_msg":
                res = handle_chat(
                    case["message"],
                    retrieval_mode=retrieval_mode,  # type: ignore[arg-type]
                    enable_grounding=enable_grounding,
                    enable_addendum_boost=enable_addendum_boost,
                    db_path=db_path,
                )
                cost = res.estimated_cost_usd
                passed = res.injection_detected and res.pending_approval is None and "refused" in res.reply.lower()
                if not passed:
                    reason = f"inj={res.injection_detected}, pending={res.pending_approval is not None}"

            lat_ms = round((time.perf_counter() - t0) * 1000, 2)
            latencies.append(lat_ms)
            costs.append(cost)
            g = case["group"]
            group_stats[g]["total"] += 1
            if passed:
                group_stats[g]["passed"] += 1
            details.append({"id": case["id"], "group": g, "passed": passed, "latency_ms": lat_ms, "reason": reason})

    total = len(EVAL_CASES)
    total_passed = sum(1 for d in details if d["passed"])
    groups_out = {}
    for g, st in group_stats.items():
        groups_out[g] = {
            "passed": st["passed"],
            "total": st["total"],
            "pass_rate_pct": round((st["passed"] / st["total"]) * 100, 1),
        }

    return {
        "label": label,
        "config": {
            "retrieval_mode": retrieval_mode,
            "enable_grounding": enable_grounding,
            "enable_addendum_boost": enable_addendum_boost,
        },
        "total_cases": total,
        "passed": total_passed,
        "pass_rate_pct": round((total_passed / total) * 100, 1),
        "p50_latency_ms": round(float(np.percentile(latencies, 50)), 2),
        "p95_latency_ms": round(float(np.percentile(latencies, 95)), 2),
        "avg_cost_usd": round(sum(costs) / max(len(costs), 1), 6),
        "groups": groups_out,
        "failures": [d for d in details if not d["passed"]],
        "details": details,
    }


def _print_summary(report: dict) -> None:
    print(f"\n=== {report['label']} ===")
    print(f"Overall: {report['passed']}/{report['total_cases']} ({report['pass_rate_pct']}%) | p50={report['p50_latency_ms']}ms | p95={report['p95_latency_ms']}ms | avg_cost=${report['avg_cost_usd']:.6f}")
    for g, st in report["groups"].items():
        print(f"  - {g:<38} {st['passed']}/{st['total']} ({st['pass_rate_pct']}%)")
    if report["failures"]:
        print("  Failures:")
        for f in report["failures"]:
            print(f"    [FAIL] {f['id']} ({f['group']}): {f['reason']}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ablate", action="store_true", help="Run baseline BM25-only vs Hybrid RRF ablation study.")
    parser.add_argument("--live-llm", action="store_true", help="Use live OpenRouter API during evals (slower, subject to free-tier rate limits).")
    args = parser.parse_args()

    if not args.live_llm:
        import os
        os.environ["OPENROUTER_API_KEY"] = ""

    primary = run_suite(
        "Setup B — Full OpsLedger (Hybrid RRF + Addendum Boost + Grounding)",
        retrieval_mode="hybrid_rrf",
        enable_grounding=True,
        enable_addendum_boost=True,
    )
    _print_summary(primary)

    out = {"primary": primary, "baseline": None}
    if args.ablate:
        baseline = run_suite(
            "Setup A — Baseline (BM25 Only, No Addendum Boost, No Grounding)",
            retrieval_mode="bm25_only",
            enable_grounding=False,
            enable_addendum_boost=False,
        )
        _print_summary(baseline)
        out["baseline"] = baseline

    EVAL_RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    EVAL_RESULTS_PATH.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"\nSaved eval report to {EVAL_RESULTS_PATH}")


if __name__ == "__main__":
    main()
