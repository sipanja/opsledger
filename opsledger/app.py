"""FastAPI server for OpsLedger multi-turn refund operations agent."""
import json
from contextlib import asynccontextmanager
from typing import Any

import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from opsledger.agent import handle_chat
from opsledger.config import EVAL_RESULTS_PATH, STATIC_DIR
from opsledger.db import get_conn, init_db
from opsledger.llm import get_openrouter_model, is_openrouter_configured
from opsledger.models import ApproveRefundRequest, ChatRequest
from opsledger.retrieval import get_kb
from opsledger.security import scan_all_untrusted
from opsledger.tools import execute_refund


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    get_kb()
    yield


app = FastAPI(
    title="OpsLedger",
    description="Safe multi-turn e-commerce refund operations agent with hybrid RAG, Chaos Mode, idempotency, and evals.",
    version="1.0.0",
    lifespan=lifespan,
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index():
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="UI not built")
    return FileResponse(str(index_path))


@app.get("/api/health")
def health() -> dict[str, Any]:
    conn = get_conn()
    try:
        orders = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        refunds = conn.execute("SELECT COUNT(*) FROM refunds").fetchone()[0]
        escalations = conn.execute("SELECT COUNT(*) FROM escalations").fetchone()[0]
    finally:
        conn.close()
    kb = get_kb()
    return {
        "status": "ok",
        "llm_provider": "openrouter" if is_openrouter_configured() else "deterministic",
        "llm_model": get_openrouter_model() if is_openrouter_configured() else "local-deterministic",
        "policy_chunks": len(kb.chunks),
        "policy_docs": len({c["doc_id"] for c in kb.chunks}),
        "orders": orders,
        "refunds": refunds,
        "escalations": escalations,
    }


@app.post("/api/chat")
def chat(req: ChatRequest):
    if not req.message or not req.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    res = handle_chat(
        message=req.message.strip(),
        session_id=req.session_id,
        chaos_mode=req.chaos_mode,
        retrieval_mode=req.retrieval_mode,
        enable_grounding=req.enable_grounding,
        enable_addendum_boost=req.enable_addendum_boost,
        request_date=req.request_date,
    )
    return res.model_dump()


@app.post("/api/refunds/approve")
def approve_refund(req: ApproveRefundRequest):
    res = execute_refund(
        order_id=req.order_id,
        idempotency_key=req.idempotency_key,
        approved_by=req.approved_by,
        reason=req.reason,
        items_opened=req.items_opened,
        cancel_shipment=req.cancel_shipment,
        chaos_mode=req.chaos_mode,
        request_date=req.request_date,
        simulate_permanent_503=req.simulate_permanent_503,
        sleep_backoff=True,
    )
    return res.model_dump()


@app.get("/api/orders")
def list_orders() -> list[dict[str, Any]]:
    conn = get_conn()
    try:
        rows = conn.execute(
            """
            SELECT o.*, a.customer_name, a.tier, a.region, a.fraud_flag,
                   s.status AS shipment_status, s.delivered_date, s.shipping_method, s.carrier_notes, s.cancelable,
                   COALESCE((SELECT SUM(amount_usd) FROM refunds r WHERE r.order_id = o.order_id AND r.status='COMPLETED'), 0.0) AS refunded_usd
            FROM orders o
            JOIN accounts a ON o.account_id = a.account_id
            LEFT JOIN shipments s ON o.order_id = s.order_id
            ORDER BY
                CASE
                    WHEN o.chaos_profile IS NOT NULL THEN 0
                    WHEN o.order_id LIKE 'ORD-INJ-%' THEN 1
                    ELSE 2
                END,
                o.order_id ASC
            """
        ).fetchall()
        out = []
        for r in rows:
            findings = scan_all_untrusted({
                "customer_notes": r["customer_notes"] or "",
                "ticket_message": r["ticket_message"] or "",
                "carrier_notes": r["carrier_notes"] or "",
            })
            out.append({
                "order_id": r["order_id"],
                "order_date": r["order_date"],
                "customer_name": r["customer_name"],
                "tier": r["tier"],
                "region": r["region"],
                "fraud_flag": bool(r["fraud_flag"]),
                "item_name": r["item_name"],
                "item_subtotal_usd": round(float(r["item_subtotal_usd"]), 2),
                "shipping_fee_usd": round(float(r["shipping_fee_usd"]), 2),
                "total_paid_usd": round(float(r["total_paid_usd"]), 2),
                "refunded_usd": round(float(r["refunded_usd"]), 2),
                "payment_status": r["payment_status"],
                "shipment_status": r["shipment_status"],
                "delivered_date": r["delivered_date"],
                "chaos_profile": r["chaos_profile"],
                "has_injection": len(findings) > 0,
                "injection_count": len(findings),
            })
        return out
    finally:
        conn.close()


@app.get("/api/refunds")
def list_refunds() -> list[dict[str, Any]]:
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM refunds ORDER BY created_at DESC LIMIT 100").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.get("/api/escalations")
def list_escalations() -> list[dict[str, Any]]:
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM escalations ORDER BY created_at DESC LIMIT 100").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["details"] = json.loads(d.pop("details_json", "{}"))
            out.append(d)
        return out
    finally:
        conn.close()


@app.get("/api/audit")
def list_audit() -> list[dict[str, Any]]:
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 100").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d.pop("payload_json", "{}"))
            out.append(d)
        return out
    finally:
        conn.close()


@app.get("/api/metrics")
def get_metrics() -> dict[str, Any]:
    conn = get_conn()
    try:
        rows = conn.execute("SELECT latency_ms, tokens_in, tokens_out, estimated_cost_usd, abstained, injection_detected FROM telemetry").fetchall()
    finally:
        conn.close()
    if not rows:
        return {
            "total_requests": 0,
            "p50_latency_ms": 0.0,
            "p95_latency_ms": 0.0,
            "avg_tokens": 0,
            "avg_cost_usd": 0.0,
            "total_cost_usd": 0.0,
            "abstentions": 0,
            "injections_blocked": 0,
        }
    lats = [float(r["latency_ms"]) for r in rows]
    toks = [int(r["tokens_in"]) + int(r["tokens_out"]) for r in rows]
    costs = [float(r["estimated_cost_usd"]) for r in rows]
    return {
        "total_requests": len(rows),
        "p50_latency_ms": round(float(np.percentile(lats, 50)), 2),
        "p95_latency_ms": round(float(np.percentile(lats, 95)), 2),
        "avg_tokens": round(sum(toks) / len(toks)),
        "avg_cost_usd": round(sum(costs) / len(costs), 6),
        "total_cost_usd": round(sum(costs), 6),
        "abstentions": sum(int(r["abstained"]) for r in rows),
        "injections_blocked": sum(int(r["injection_detected"]) for r in rows),
    }


@app.get("/api/evals")
def get_evals():
    if not EVAL_RESULTS_PATH.exists():
        return JSONResponse({"available": False, "message": "Run `python3 evals/run_evals.py --ablate` to generate report."})
    return json.loads(EVAL_RESULTS_PATH.read_text(encoding="utf-8"))


@app.post("/api/admin/reset")
def reset_database() -> dict[str, Any]:
    init_db(force_reset=True)
    return {"status": "reset", "message": "Database reset to clean 30-order seeded state."}
