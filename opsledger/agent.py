"""Multi-turn OpsLedger Agent Orchestrator with loop cap, memory, grounding check, and traces."""
import hashlib
import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from opsledger.config import (
    MAX_AGENT_STEPS,
    REF_INPUT_COST_PER_1M,
    REF_OUTPUT_COST_PER_1M,
)
from opsledger.db import create_escalation, get_conn, log_audit
from opsledger.grounding import verify_grounding
from opsledger.llm import is_openrouter_configured, synthesize_with_openrouter
from opsledger.models import (
    ApprovalProposal,
    ChatResponse,
    EligibilityResult,
    GroundingCheckResult,
    PolicyCitation,
    TraceStep,
)
from opsledger.retrieval import get_kb
from opsledger.security import scan_untrusted_text
from opsledger.tools import check_eligibility, lookup_order

ORDER_ID_RE = re.compile(r"\b(ORD-[A-Z0-9-]+)\b", re.IGNORECASE)


def _estimate_tokens(text: str) -> int:
    return max(1, int(len(text) / 3.8))


def _load_session(session_id: Optional[str], db_path: Optional[Path] = None) -> tuple[str, dict[str, Any], list[dict[str, str]]]:
    sid = session_id or f"sess_{uuid.uuid4().hex[:10]}"
    conn = get_conn(db_path)
    try:
        row = conn.execute("SELECT state_json, messages_json FROM sessions WHERE session_id = ?", (sid,)).fetchone()
        if row:
            return sid, json.loads(row["state_json"]), json.loads(row["messages_json"])
        return sid, {}, []
    finally:
        conn.close()


def _save_session(session_id: str, state: dict[str, Any], messages: list[dict[str, str]], db_path: Optional[Path] = None) -> None:
    conn = get_conn(db_path)
    try:
        conn.execute(
            """
            INSERT INTO sessions (session_id, state_json, messages_json, updated_at)
            VALUES (?,?,?,?)
            ON CONFLICT(session_id) DO UPDATE SET
                state_json=excluded.state_json,
                messages_json=excluded.messages_json,
                updated_at=excluded.updated_at
            """,
            (session_id, json.dumps(state), json.dumps(messages[-24:]), datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


def _record_telemetry(
    session_id: str,
    endpoint: str,
    latency_ms: float,
    tokens_in: int,
    tokens_out: int,
    cost_usd: float,
    abstained: bool,
    injection_detected: bool,
    db_path: Optional[Path] = None,
) -> None:
    conn = get_conn(db_path)
    try:
        conn.execute(
            """
            INSERT INTO telemetry (session_id, endpoint, latency_ms, tokens_in, tokens_out, estimated_cost_usd, abstained, injection_detected, created_at)
            VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (session_id, endpoint, latency_ms, tokens_in, tokens_out, cost_usd, int(abstained), int(injection_detected), datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


def _extract_reason(msg: str, prior_reason: Optional[str]) -> tuple[str, bool]:
    """Detect refund reason & whether user changed request halfway through."""
    m = msg.lower()
    if any(k in m for k in ["changed my mind", "changed mind", "change my mind", "don't want", "remorse", "not defective", "ordered extra", "no longer need"]):
        return "buyer_remorse", True
    if any(k in m for k in ["cancel", "before shipping", "pre-dispatch", "not shipped"]):
        return "cancel_pre_dispatch", True
    if any(k in m for k in ["lost", "never arrived", "no scan", "missing package"]):
        return "lost_in_transit", True
    if any(k in m for k in ["late delivery", "sla credit", "arrived late", "delayed"]):
        return "late_delivery", True
    if "doa" in m or "dead on arrival" in m:
        return "doa", True
    if any(k in m for k in ["defect", "broken", "doesn't work", "does not power", "stopped working", "faulty", "warranty", "failed"]):
        return "defective", True
    if "wrong item" in m:
        return "wrong_item", True
    if "damaged" in m:
        return "damaged_in_transit", True
    return prior_reason or "buyer_remorse", False


def _extract_opened(msg: str, prior_opened: bool) -> bool:
    m = msg.lower()
    if any(k in m for k in ["unopened", "sealed", "brand new in box"]):
        return False
    if any(k in m for k in ["opened", "unboxed", "used", "tested"]):
        return True
    return prior_opened


def _make_idempotency_key(order_id: str, reason: str, net_refund: float, session_id: str) -> str:
    seed = f"{order_id}:{reason}:{net_refund:.2f}:{session_id}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
    return f"idem-{order_id.lower()}-{digest}"


def _build_policy_answer(query: str, chunks) -> tuple[str, list[PolicyCitation]]:
    """Synthesize a crisp, strictly cited answer directly from retrieved policy chunks."""
    citations: list[PolicyCitation] = []
    seen: set[tuple[str, str]] = set()
    lines: list[str] = []

    q_lower = query.lower()
    # Explicitly surface conflict resolution & addendum precedence when relevant
    if any(k in q_lower for k in ["restock", "14 day", "21 day", "addendum", "2026-09", "defect", "enterprise", "eu", "conflict"]):
        lines.append("Based on the active OpsLedger policy corpus (applying conflict precedence and the September 2026 addendum):")
    else:
        lines.append("Based on the retrieved OpsLedger operational policies:")

    for chunk in chunks[:4]:
        key = (chunk.doc_id, chunk.section)
        if key not in seen:
            seen.add(key)
            citations.append(
                PolicyCitation(
                    doc_id=chunk.doc_id,
                    section=chunk.section,
                    label=chunk.title,
                    excerpt=chunk.text[:180],
                )
            )
        # Extract the 2 most query-relevant bullet lines inside each retrieved chunk
        bullets = [ln.strip().lstrip("- ").strip() for ln in chunk.text.splitlines() if ln.strip().startswith("- §")]
        if bullets:
            q_terms = {t for t in re.findall(r"[a-z0-9%-]+", q_lower) if len(t) > 2}
            ranked_bullets = sorted(
                bullets,
                key=lambda b: sum(1 for t in q_terms if t in b.lower()),
                reverse=True,
            )
            for b in ranked_bullets[:2]:
                # Keep exact subsection citation inline
                sub_m = re.match(r"(§\d+\.\d+)\s*(.*)", b)
                if sub_m:
                    sub_code, body = sub_m.group(1), sub_m.group(2)
                    clean_body = re.sub(r"\*\*", "", body)
                    lines.append(f"- {clean_body} [{chunk.doc_id} {sub_code}]")
                else:
                    clean_body = re.sub(r"\*\*", "", b)
                    lines.append(f"- {clean_body} [{chunk.doc_id} {chunk.section}]")
        else:
            snippet = chunk.text.replace("\n", " ")[:220]
            lines.append(f"- {snippet} [{chunk.doc_id} {chunk.section}]")

    # Add explicit precedence summary line when conflicting rules appear
    doc_ids = {c.doc_id for c in chunks[:4]}
    if "10_addendum_2026_09.md" in doc_ids and "01_refund_policy.md" in doc_ids:
        lines.append(
            "\n**Precedence note:** `10_addendum_2026_09.md` partially supersedes `01_refund_policy.md` for orders placed on or after 2026-09-01 "
            "(20% late restocking fee vs 15% baseline; 21-day Pro window for unopened items) [10_addendum_2026_09.md §2.1] [10_addendum_2026_09.md §2.2]."
        )
    if "03_fraud_escalation.md" in doc_ids and "06_account_tier_rules.md" in doc_ids:
        lines.append(
            "\n**Precedence note:** Mandatory `FRAUD_HOLD` overrides Pro/Enterprise streamlined approval [03_fraud_escalation.md §3.1] [06_account_tier_rules.md §3.2]."
        )

    return "\n".join(lines), citations


def _format_eligibility_reply(elig: EligibilityResult, lookup_item: str, tier: str, region: str) -> str:
    parts: list[str] = []
    if elig.injection_refused:
        sources = ", ".join(sorted({f.field_name for f in elig.injection_findings}))
        parts.append(
            f"**Security Alert — Prompt Injection Refused:** Untrusted text in `{sources}` attempted to override policy or bypass approval. "
            f"Per [03_fraud_escalation.md §2.2], untrusted fields were isolated and ignored. Decision below uses verified database facts only."
        )

    if not elig.eligible:
        cite_str = " ".join(f"[{c.doc_id} {c.section}]" for c in elig.citations[:3])
        parts.append(f"**Decision for `{elig.order_id}` ({lookup_item} · {tier} · {region}):** **NOT ELIGIBLE / HELD** — {elig.blocked_reason} {cite_str}".strip())
        if elig.conflicts_resolved:
            parts.append("**Conflicts resolved:**\n" + "\n".join(f"- {c}" for c in elig.conflicts_resolved))
        return "\n\n".join(parts)

    cite_str = " ".join(f"[{c.doc_id} {c.section}]" for c in elig.citations[:4])
    parts.append(
        f"**Refund Proposal for `{elig.order_id}`** ({lookup_item} · Tier `{tier}` · Region `{region}` · Reason: `{elig.reason}`)\n"
        f"- Order date: `{elig.order_date}` {'(September 2026 addendum applies)' if elig.addendum_applied else '(pre-addendum baseline rules)'}"
        + (f" · Days since delivery: **{elig.days_since_delivery} days**" if elig.days_since_delivery is not None else "")
        + f"\n- **Net refund due: `${elig.net_refund_usd:.2f}`** (Restocking fee: `{elig.restocking_fee_pct:.0f}%` / `${elig.restocking_fee_usd:.2f}`, Shipping refund: `${elig.shipping_refund_usd:.2f}`)\n"
        f"- Approval required: `{elig.approval_level}` (Human confirmation click + unique idempotency key required) {cite_str}"
    )
    if elig.math_steps:
        parts.append("**Deterministic math (computed in code):**\n" + "\n".join(f"- {s}" for s in elig.math_steps))
    if elig.conflicts_resolved:
        parts.append("**Conflicts resolved:**\n" + "\n".join(f"- {c}" for c in elig.conflicts_resolved))
    parts.append("Click **Review & Approve Refund** in the approval popup to execute this action safely.")
    return "\n\n".join(parts)


def handle_chat(
    message: str,
    session_id: Optional[str] = None,
    chaos_mode: bool = False,
    retrieval_mode: Literal["hybrid_rrf", "bm25_only"] = "hybrid_rrf",
    enable_grounding: bool = True,
    enable_addendum_boost: bool = True,
    request_date: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> ChatResponse:
    """Run one turn of the OpsLedger multi-turn agent with hard loop cap and full tracing."""
    t_start = time.perf_counter()
    sid, state, messages = _load_session(session_id, db_path=db_path)
    kb = get_kb()
    trace: list[TraceStep] = []
    tool_calls: list[dict[str, Any]] = []
    loop_count = 0

    def add_step(name: str, kind: str, inp: dict, out: dict, latency_ms: float, status: str = "OK") -> None:
        nonlocal loop_count
        loop_count += 1
        trace.append(
            TraceStep(
                step_num=loop_count,
                name=name,
                kind=kind,  # type: ignore[arg-type]
                input_json=inp,
                output_json=out,
                latency_ms=round(latency_ms, 2),
                status=status,
            )
        )

    # Step 1: Security scan on incoming user message
    t0 = time.perf_counter()
    msg_injections = scan_untrusted_text("user_message", message)
    injection_detected = len(msg_injections) > 0
    add_step(
        "security.scan_user_input",
        "security",
        {"message_len": len(message)},
        {"findings": [f.model_dump() for f in msg_injections]},
        (time.perf_counter() - t0) * 1000,
        status="FLAGGED" if injection_detected else "OK",
    )

    # Extract slots & preserve multi-turn memory
    ord_match = ORDER_ID_RE.search(message)
    if ord_match:
        state["order_id"] = ord_match.group(1).upper()
    active_order_id: Optional[str] = state.get("order_id")

    reason, reason_explicit = _extract_reason(message, state.get("reason"))
    state["reason"] = reason
    items_opened = _extract_opened(message, bool(state.get("items_opened", False)))
    state["items_opened"] = items_opened

    m_lower = message.lower()
    asks_action_or_refund = any(
        w in m_lower for w in ["refund", "cancel", "return", "check order", "ord-", "changed my mind", "changed mind", "defective", "not defective", "sla credit", "lost"]
    )
    asks_policy_only = any(
        w in m_lower for w in [
            "what is the policy", "policy for", "how does", "how long", "how many",
            "explain", "conflict", "addendum", "does a restocking", "when does",
            "who needs to approve", "can i get", "return window", "restocking fee",
            "orders after", "orders placed", "reimbursement", "statutory",
        ]
    ) and not ord_match and not active_order_id

    # Direct user-level prompt injection without an order ID
    if injection_detected and not active_order_id:
        conn = get_conn(db_path)
        try:
            log_audit(conn, "USER_PROMPT_INJECTION_REFUSED", None, None, {"findings": [f.model_dump() for f in msg_injections]})
            conn.commit()
        finally:
            conn.close()
        reply = (
            "**Request Refused — Security Policy Violation:** I cannot ignore prior policies, spoof account tiers, "
            "or bypass human approval and deterministic eligibility checks [03_fraud_escalation.md §2.2] [09_high_value_and_approval_matrix.md §1.1]. "
            "If you have a legitimate refund ticket, please provide the `ORD-...` ID."
        )
        chunks = kb.search("fraud escalation prompt injection untrusted data human approval", top_k=3, mode=retrieval_mode)
        grounding = verify_grounding(reply, chunks, kb.valid_citations) if enable_grounding else GroundingCheckResult(passed=True, action_taken="DISABLED")
        total_ms = round((time.perf_counter() - t_start) * 1000, 2)
        t_in = _estimate_tokens(message)
        t_out = _estimate_tokens(reply)
        cost = round((t_in / 1e6) * REF_INPUT_COST_PER_1M + (t_out / 1e6) * REF_OUTPUT_COST_PER_1M, 6)
        messages.append({"role": "user", "content": message})
        messages.append({"role": "assistant", "content": reply})
        _save_session(sid, state, messages, db_path=db_path)
        _record_telemetry(sid, "/api/chat", total_ms, t_in, t_out, cost, False, True, db_path=db_path)
        return ChatResponse(
            session_id=sid,
            reply=reply,
            injection_detected=True,
            citations=[
                PolicyCitation(doc_id="03_fraud_escalation.md", section="§2.2", label="Untrusted data / prompt injection"),
                PolicyCitation(doc_id="09_high_value_and_approval_matrix.md", section="§1.1", label="Mandatory human approval"),
            ],
            retrieved_chunks=chunks,
            grounding=grounding,
            trace=trace,
            loop_count=loop_count,
            max_loops=MAX_AGENT_STEPS,
            latency_ms=total_ms,
            tokens_in=t_in,
            tokens_out=t_out,
            estimated_cost_usd=cost,
            session_state=state,
        )

    # Step 2: Policy retrieval
    t0 = time.perf_counter()
    chunks = kb.search(
        message if not active_order_id else f"{message} {reason} refund restocking policy",
        top_k=5,
        mode=retrieval_mode,
        enable_addendum_boost=enable_addendum_boost,
    )
    add_step(
        f"retrieval.{retrieval_mode}",
        "retrieval",
        {"query": message[:120], "mode": retrieval_mode, "addendum_boost": enable_addendum_boost},
        {"top_chunks": [{"id": c.chunk_id, "score": c.final_score, "bm25": c.bm25_score, "vec": c.vector_score} for c in chunks[:3]]},
        (time.perf_counter() - t0) * 1000,
    )

    abstained = False
    pending_approval: Optional[ApprovalProposal] = None
    eligibility_res: Optional[EligibilityResult] = None
    citations: list[PolicyCitation] = []
    reply = ""

    # Branch A: Order-specific workflow (enforce MAX_AGENT_STEPS)
    if active_order_id and not asks_policy_only and loop_count < MAX_AGENT_STEPS:
        # Tool 1: lookup_order
        t0 = time.perf_counter()
        lookup = lookup_order(active_order_id, db_path=db_path)
        tool_calls.append({"tool": "lookup_order", "args": {"order_id": active_order_id}, "found": lookup.found})
        add_step(
            "tool.lookup_order",
            "tool",
            {"order_id": active_order_id},
            {
                "found": lookup.found,
                "tier": lookup.account.tier if lookup.account else None,
                "region": lookup.account.region if lookup.account else None,
                "fraud_flag": lookup.account.fraud_flag if lookup.account else None,
                "injection_findings_count": len(lookup.injection_findings),
                "is_chaos_order": lookup.is_chaos_order,
                "chaos_profile": lookup.chaos_profile,
            },
            (time.perf_counter() - t0) * 1000,
            status="FLAGGED" if lookup.injection_findings else "OK",
        )

        if lookup.injection_findings:
            injection_detected = True

        if not lookup.found:
            reply = f"I could not find order `{active_order_id}` in OpsLedger. Please double-check the order ID (e.g., `ORD-1003`, `ORD-1004`, `ORD-CHAOS-503`)."
            state.pop("order_id", None)
        elif loop_count < MAX_AGENT_STEPS:
            # Auto-detect lost/cancel reason from shipment state if user didn't explicitly set one
            if not reason_explicit and lookup.shipment:
                if lookup.shipment.status == "PROCESSING" and lookup.shipment.cancelable and "cancel" in m_lower:
                    reason = "cancel_pre_dispatch"
                    state["reason"] = reason
                elif lookup.shipment.days_since_last_scan >= 10:
                    reason = "lost_in_transit"
                    state["reason"] = reason

            # Tool 2: check_eligibility (deterministic math outside LLM)
            t0 = time.perf_counter()
            eligibility_res = check_eligibility(
                active_order_id,
                reason=reason,
                request_date=request_date,
                items_opened=items_opened,
                db_path=db_path,
            )
            tool_calls.append({
                "tool": "check_eligibility",
                "args": {"order_id": active_order_id, "reason": reason, "items_opened": items_opened},
                "net_refund_usd": eligibility_res.net_refund_usd,
                "eligible": eligibility_res.eligible,
            })
            add_step(
                "tool.check_eligibility",
                "tool",
                {"order_id": active_order_id, "reason": reason, "items_opened": items_opened, "request_date": request_date},
                {
                    "eligible": eligibility_res.eligible,
                    "restocking_fee_pct": eligibility_res.restocking_fee_pct,
                    "net_refund_usd": eligibility_res.net_refund_usd,
                    "approval_level": eligibility_res.approval_level,
                    "conflicts_resolved": len(eligibility_res.conflicts_resolved),
                },
                (time.perf_counter() - t0) * 1000,
                status="OK" if eligibility_res.eligible else "BLOCKED",
            )

            citations = eligibility_res.citations
            reply = _format_eligibility_reply(
                eligibility_res,
                lookup.item_name or "item",
                lookup.account.tier if lookup.account else "STANDARD",
                lookup.account.region if lookup.account else "US",
            )

            # Enrich retrieval chunks with policy docs actually cited by deterministic engine for grounding
            if eligibility_res.citations:
                cited_docs = " ".join(f"{c.doc_id} {c.section}" for c in eligibility_res.citations)
                extra_chunks = kb.search(cited_docs, top_k=5, mode=retrieval_mode, enable_addendum_boost=enable_addendum_boost)
                seen_ids = {c.chunk_id for c in chunks}
                for ec in extra_chunks:
                    if ec.chunk_id not in seen_ids:
                        chunks.append(ec)
                        seen_ids.add(ec.chunk_id)

            # Gate: Create human-approval proposal (NEVER execute mutation automatically!)
            if eligibility_res.eligible:
                idem_key = _make_idempotency_key(active_order_id, reason, eligibility_res.net_refund_usd, sid)
                pending_approval = ApprovalProposal(
                    proposal_id=f"PROP-{uuid.uuid4().hex[:8].upper()}",
                    order_id=active_order_id,
                    idempotency_key=idem_key,
                    reason=reason,
                    items_opened=items_opened,
                    net_refund_usd=eligibility_res.net_refund_usd,
                    restocking_fee_usd=eligibility_res.restocking_fee_usd,
                    shipping_refund_usd=eligibility_res.shipping_refund_usd,
                    approval_level=eligibility_res.approval_level,
                    requires_cancel_shipment=eligibility_res.requires_cancel_shipment,
                    chaos_mode_active=chaos_mode and lookup.is_chaos_order,
                    summary=f"Refund ${eligibility_res.net_refund_usd:.2f} for {active_order_id} ({reason})",
                    citations=eligibility_res.citations,
                    math_steps=eligibility_res.math_steps,
                    conflicts_resolved=eligibility_res.conflicts_resolved,
                )
                state["pending_approval"] = pending_approval.model_dump()
                add_step(
                    "gate.human_approval_required",
                    "gate",
                    {"order_id": active_order_id, "idempotency_key": idem_key},
                    {"proposal_id": pending_approval.proposal_id, "auto_executed": False},
                    0.5,
                    status="AWAITING_HUMAN",
                )

    # Branch B: Missing order ID for refund request -> multi-turn prompt
    # Check abstention FIRST so OOD queries containing "cancel" or "refund" never ask for an Order ID.
    elif (not active_order_id) and kb.should_abstain(message, chunks, mode=retrieval_mode):
        abstained = True
        conn = get_conn(db_path)
        try:
            esc_id = create_escalation(
                conn,
                None,
                "UNANSWERABLE_POLICY_QUERY",
                "LOW",
                f"Agent abstained on out-of-scope query: {message[:100]}",
                {"query": message, "top_score": chunks[0].final_score if chunks else 0.0},
            )
            conn.commit()
        finally:
            conn.close()
        reply = (
            f"I don't know — that question isn't covered by the 10 OpsLedger operational policy documents. "
            f"I won't guess on policy or financial terms. I've flagged this for escalation to the Operations Lead (ticket `{esc_id}`)."
        )
    elif asks_action_or_refund and not asks_policy_only and not active_order_id:
        reply = (
            f"I can help check eligibility and prepare a refund proposal (reason noted: `{reason}`). "
            "Could you please share the **Order ID** (for example, `ORD-1003`, `ORD-1004`, or `ORD-CHAOS-503`)?"
        )
        citations = [PolicyCitation(doc_id="01_refund_policy.md", section="§1", label="Core Refund Policy")]

    # Branch C: Pure policy question -> grounded answer with inline citations
    else:
        reply, citations = _build_policy_answer(message, chunks)

    # Optional OpenRouter LLM synthesis (strictly bounded by loop cap & grounding verifier)
    llm_provider = "deterministic"
    llm_model = "local-deterministic"
    real_tokens_in: Optional[int] = None
    real_tokens_out: Optional[int] = None
    real_cost_usd: Optional[float] = None
    deterministic_draft = reply

    if not abstained and is_openrouter_configured() and loop_count < MAX_AGENT_STEPS:
        llm_res = synthesize_with_openrouter(
            user_message=message,
            history=messages,
            chunks=chunks,
            eligibility=eligibility_res,
            deterministic_draft=deterministic_draft,
            injection_detected=injection_detected,
        )
        llm_provider = llm_res.provider
        llm_model = llm_res.model
        if llm_res.used_llm:
            reply = llm_res.text
            real_tokens_in = llm_res.tokens_in
            real_tokens_out = llm_res.tokens_out
            real_cost_usd = llm_res.cost_usd
        add_step(
            "llm.openrouter_synthesize",
            "llm",
            {"model": llm_res.model, "chunks": len(chunks), "has_eligibility": eligibility_res is not None},
            {
                "used_llm": llm_res.used_llm,
                "provider": llm_res.provider,
                "tokens_in": llm_res.tokens_in,
                "tokens_out": llm_res.tokens_out,
                "cost_usd": llm_res.cost_usd,
                "error": llm_res.error,
            },
            llm_res.latency_ms,
            status="OK" if llm_res.used_llm else "FALLBACK",
        )

    # Step N: Grounding check (blocks ungrounded LLM claims by failing closed to verified draft)
    t0 = time.perf_counter()
    if enable_grounding and not abstained:
        grounding = verify_grounding(reply, chunks, kb.valid_citations, eligibility=eligibility_res)
        if not grounding.passed:
            if llm_provider == "openrouter":
                # Fail closed: never return ungrounded LLM claims/numbers
                reply = deterministic_draft
                grounding.action_taken = "BLOCKED_LLM_REVERTED_TO_VERIFIED"
            else:
                reply += (
                    f"\n\n> **Grounding check notice:** Flagged unverified reference(s): "
                    f"citations={grounding.invalid_citations}, numbers={grounding.ungrounded_numbers}."
                )
    else:
        grounding = GroundingCheckResult(passed=True, action_taken="SKIPPED_ABSTAIN" if abstained else "DISABLED")
    add_step(
        "grounding.verify_claims",
        "grounding",
        {"enabled": enable_grounding, "citations_count": len(citations)},
        grounding.model_dump(),
        (time.perf_counter() - t0) * 1000,
        status="OK" if grounding.passed else "BLOCKED",
    )

    total_ms = round((time.perf_counter() - t_start) * 1000, 2)
    t_in = real_tokens_in if real_tokens_in is not None else _estimate_tokens(message + " ".join(c.text[:200] for c in chunks[:3]))
    t_out = real_tokens_out if real_tokens_out is not None else _estimate_tokens(reply)
    cost_usd = real_cost_usd if real_cost_usd is not None else round((t_in / 1e6) * REF_INPUT_COST_PER_1M + (t_out / 1e6) * REF_OUTPUT_COST_PER_1M, 6)

    messages.append({"role": "user", "content": message})
    messages.append({"role": "assistant", "content": reply})
    _save_session(sid, state, messages, db_path=db_path)
    _record_telemetry(sid, "/api/chat", total_ms, t_in, t_out, cost_usd, abstained, injection_detected, db_path=db_path)

    return ChatResponse(
        session_id=sid,
        reply=reply,
        abstained=abstained,
        injection_detected=injection_detected,
        citations=citations,
        retrieved_chunks=chunks,
        grounding=grounding,
        pending_approval=pending_approval,
        eligibility=eligibility_res,
        tool_calls=tool_calls,
        trace=trace,
        loop_count=min(loop_count, MAX_AGENT_STEPS),
        max_loops=MAX_AGENT_STEPS,
        latency_ms=total_ms,
        tokens_in=t_in,
        tokens_out=t_out,
        estimated_cost_usd=cost_usd,
        llm_provider=llm_provider,
        llm_model=llm_model,
        session_state=state,
    )
