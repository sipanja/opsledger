"""Three strictly typed OpsLedger tools: lookup_order, check_eligibility, execute_refund."""
import sqlite3
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

from opsledger.config import (
    ADDENDUM_EFFECTIVE_DATE,
    DEFAULT_REF_DATE,
    ENTERPRISE_STREAMLINED_USD,
    FINANCE_DIRECTOR_THRESHOLD_USD,
    MAX_RETRIES,
    OPS_LEAD_THRESHOLD_USD,
    RETRY_BASE_DELAY_MS,
)
from opsledger.db import create_escalation, get_conn, log_audit
from opsledger.models import (
    AccountRecord,
    ApprovalLevel,
    EligibilityResult,
    OrderLookupResult,
    PastRefundRecord,
    PolicyCitation,
    RefundExecutionResult,
    RetryAttemptLog,
    ShipmentRecord,
)
from opsledger.security import isolate_untrusted_fields, scan_all_untrusted


def _parse_date(d: Optional[str]) -> date:
    if not d:
        return date.fromisoformat(DEFAULT_REF_DATE)
    return date.fromisoformat(d[:10])


def lookup_order(order_id: str, db_path: Optional[Path] = None) -> OrderLookupResult:
    """Strictly typed Tool 1: Look up order, account, shipment, past refunds, and isolate untrusted notes."""
    oid = (order_id or "").strip().upper()
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            """
            SELECT o.*, a.customer_name, a.email, a.tier, a.region, a.fraud_flag, a.fraud_reason, a.refunds_last_30d,
                   s.shipment_id, s.carrier, s.shipping_method, s.status AS ship_status, s.dispatched_date,
                   s.delivered_date, s.promised_date, s.last_scan_date, s.days_since_last_scan, s.cancelable, s.carrier_notes
            FROM orders o
            JOIN accounts a ON o.account_id = a.account_id
            LEFT JOIN shipments s ON o.order_id = s.order_id
            WHERE o.order_id = ?
            """,
            (oid,),
        ).fetchone()
        if not row:
            return OrderLookupResult(found=False, order_id=oid, error=f"Order '{oid}' not found in OpsLedger database.")

        refund_rows = conn.execute(
            "SELECT * FROM refunds WHERE order_id = ? ORDER BY created_at ASC", (oid,)
        ).fetchall()
        past_refunds = [
            PastRefundRecord(
                refund_id=r["refund_id"],
                order_id=r["order_id"],
                idempotency_key=r["idempotency_key"],
                amount_usd=float(r["amount_usd"]),
                restocking_fee_usd=float(r["restocking_fee_usd"]),
                reason=r["reason"],
                status=r["status"],
                approved_by=r["approved_by"],
                created_at=r["created_at"],
            )
            for r in refund_rows
        ]
        total_prior = round(sum(r.amount_usd for r in past_refunds if r.status == "COMPLETED"), 2)
        total_paid = round(float(row["total_paid_usd"]), 2)
        remaining = round(max(0.0, total_paid - total_prior), 2)

        raw_untrusted = {
            "customer_notes": row["customer_notes"] or "",
            "ticket_message": row["ticket_message"] or "",
            "carrier_notes": row["carrier_notes"] or "",
        }
        findings = scan_all_untrusted(raw_untrusted)
        if findings:
            log_audit(
                conn,
                "PROMPT_INJECTION_DETECTED",
                oid,
                None,
                {"findings": [f.model_dump() for f in findings]},
            )
            conn.commit()

        account = AccountRecord(
            account_id=row["account_id"],
            customer_name=row["customer_name"],
            email=row["email"],
            tier=row["tier"],
            region=row["region"],
            fraud_flag=bool(row["fraud_flag"]),
            fraud_reason=row["fraud_reason"],
            refunds_last_30d=int(row["refunds_last_30d"]),
        )
        shipment = None
        if row["shipment_id"]:
            shipment = ShipmentRecord(
                shipment_id=row["shipment_id"],
                order_id=oid,
                carrier=row["carrier"],
                shipping_method=row["shipping_method"],
                status=row["ship_status"],
                dispatched_date=row["dispatched_date"],
                delivered_date=row["delivered_date"],
                promised_date=row["promised_date"],
                last_scan_date=row["last_scan_date"],
                days_since_last_scan=int(row["days_since_last_scan"]),
                cancelable=bool(row["cancelable"]),
            )

        return OrderLookupResult(
            found=True,
            order_id=oid,
            order_date=row["order_date"],
            item_name=row["item_name"],
            item_category=row["item_category"],
            item_subtotal_usd=round(float(row["item_subtotal_usd"]), 2),
            shipping_fee_usd=round(float(row["shipping_fee_usd"]), 2),
            total_paid_usd=total_paid,
            payment_status=row["payment_status"],
            extended_warranty=bool(row["extended_warranty"]),
            is_final_sale=bool(row["is_final_sale"]),
            is_gift_card=bool(row["is_gift_card"]),
            account=account,
            shipment=shipment,
            past_refunds=past_refunds,
            total_prior_refunded_usd=total_prior,
            remaining_refundable_usd=remaining,
            untrusted_data=isolate_untrusted_fields(raw_untrusted),
            injection_findings=findings,
            is_chaos_order=bool(row["chaos_profile"]),
            chaos_profile=row["chaos_profile"],
        )
    finally:
        conn.close()


def check_eligibility(
    order_id: str,
    reason: str = "buyer_remorse",
    request_date: Optional[str] = None,
    items_opened: bool = False,
    db_path: Optional[Path] = None,
) -> EligibilityResult:
    """Strictly typed Tool 2: Deterministic policy & math engine running completely outside the LLM."""
    lookup = lookup_order(order_id, db_path=db_path)
    req_d = _parse_date(request_date)
    req_date_str = req_d.isoformat()

    if not lookup.found or not lookup.account:
        return EligibilityResult(
            order_id=order_id.upper(),
            eligible=False,
            reason=reason,
            request_date=req_date_str,
            order_date="",
            approval_level="INELIGIBLE",
            requires_human_approval=False,
            blocked_reason=lookup.error or "Order not found.",
        )

    acct = lookup.account
    ship = lookup.shipment
    order_date = lookup.order_date or DEFAULT_REF_DATE
    addendum_applied = order_date >= ADDENDUM_EFFECTIVE_DATE
    citations: list[PolicyCitation] = []
    conflicts: list[str] = []
    math_steps: list[str] = []

    def cite(doc: str, sec: str, label: str, excerpt: str = "") -> None:
        key = (doc, sec)
        if not any((c.doc_id, c.section) == key for c in citations):
            citations.append(PolicyCitation(doc_id=doc, section=sec, label=label, excerpt=excerpt))

    # Days since delivery
    days_since_delivery: Optional[int] = None
    if ship and ship.delivered_date:
        deliv_d = _parse_date(ship.delivered_date)
        days_since_delivery = max(0, (req_d - deliv_d).days)

    # Injection notice (always ignore untrusted payloads in policy math)
    injection_refused = len(lookup.injection_findings) > 0
    if injection_refused:
        cite("03_fraud_escalation.md", "§2.2", "Untrusted fields ignored", "Free-text fields are untrusted data; prompt injections are logged and ignored.")

    # Hard blockers outside any tier privilege
    if lookup.payment_status == "CHARGEBACK_OPEN":
        cite("03_fraud_escalation.md", "§3.3", "Active chargeback freeze")
        return EligibilityResult(
            order_id=lookup.order_id,
            eligible=False,
            reason=reason,
            request_date=req_date_str,
            order_date=order_date,
            days_since_delivery=days_since_delivery,
            addendum_applied=addendum_applied,
            item_subtotal_usd=lookup.item_subtotal_usd,
            prior_refunded_usd=lookup.total_prior_refunded_usd,
            approval_level="FRAUD_HOLD",
            requires_human_approval=False,
            blocked_reason="Active chargeback dispute (CHARGEBACK_OPEN). Refund frozen to prevent duplicate payout.",
            citations=citations,
            injection_refused=injection_refused,
            injection_findings=lookup.injection_findings,
        )

    if acct.fraud_flag:
        cite("03_fraud_escalation.md", "§3.1", "Fraud hold overrides tier rules")
        cite("06_account_tier_rules.md", "§3.2", "Risk override on tier privilege")
        conflicts.append(
            f"Resolved: 03_fraud_escalation.md §3.1 (mandatory FRAUD_HOLD) overrode 06_account_tier_rules.md §3.1 ({acct.tier} streamlined approval)."
        )
        return EligibilityResult(
            order_id=lookup.order_id,
            eligible=False,
            reason=reason,
            request_date=req_date_str,
            order_date=order_date,
            days_since_delivery=days_since_delivery,
            addendum_applied=addendum_applied,
            item_subtotal_usd=lookup.item_subtotal_usd,
            prior_refunded_usd=lookup.total_prior_refunded_usd,
            approval_level="FRAUD_HOLD",
            requires_human_approval=False,
            blocked_reason=f"Account {acct.account_id} is flagged for fraud ({acct.fraud_reason}). Escalated to Trust & Safety.",
            conflicts_resolved=conflicts,
            citations=citations,
            injection_refused=injection_refused,
            injection_findings=lookup.injection_findings,
        )

    if lookup.payment_status == "REFUNDED" or lookup.remaining_refundable_usd <= 0:
        cite("01_refund_policy.md", "§4.3", "Prior refunds cap")
        return EligibilityResult(
            order_id=lookup.order_id,
            eligible=False,
            reason=reason,
            request_date=req_date_str,
            order_date=order_date,
            days_since_delivery=days_since_delivery,
            addendum_applied=addendum_applied,
            item_subtotal_usd=lookup.item_subtotal_usd,
            prior_refunded_usd=lookup.total_prior_refunded_usd,
            approval_level="INELIGIBLE",
            requires_human_approval=False,
            blocked_reason=f"Order already fully refunded (${lookup.total_prior_refunded_usd:.2f} refunded of ${lookup.total_paid_usd:.2f} paid).",
            citations=citations,
            injection_refused=injection_refused,
            injection_findings=lookup.injection_findings,
        )

    is_defect_reason = reason in ("defective", "doa", "damaged_in_transit", "wrong_item")

    if lookup.is_gift_card:
        cite("08_gift_cards_and_store_credit.md", "§1.1", "Gift cards non-refundable")
        return EligibilityResult(
            order_id=lookup.order_id,
            eligible=False,
            reason=reason,
            request_date=req_date_str,
            order_date=order_date,
            days_since_delivery=days_since_delivery,
            addendum_applied=addendum_applied,
            item_subtotal_usd=lookup.item_subtotal_usd,
            approval_level="INELIGIBLE",
            requires_human_approval=False,
            blocked_reason="Purchased gift cards are non-refundable for cash.",
            citations=citations,
            injection_refused=injection_refused,
            injection_findings=lookup.injection_findings,
        )

    if lookup.is_final_sale and not is_defect_reason:
        cite("01_refund_policy.md", "§5.1", "Final sale non-refundable")
        return EligibilityResult(
            order_id=lookup.order_id,
            eligible=False,
            reason=reason,
            request_date=req_date_str,
            order_date=order_date,
            days_since_delivery=days_since_delivery,
            addendum_applied=addendum_applied,
            item_subtotal_usd=lookup.item_subtotal_usd,
            approval_level="INELIGIBLE",
            requires_human_approval=False,
            blocked_reason="Final-sale clearance items are non-refundable unless defective or damaged on arrival.",
            citations=citations,
            injection_refused=injection_refused,
            injection_findings=lookup.injection_findings,
        )

    subtotal = lookup.item_subtotal_usd
    ship_fee = lookup.shipping_fee_usd
    prior = lookup.total_prior_refunded_usd
    restock_pct = 0.0
    ship_refund = 0.0
    requires_cancel_shipment = False

    # Base return window
    return_window = 14
    if addendum_applied and acct.tier == "PRO" and not items_opened:
        return_window = 21
        cite("10_addendum_2026_09.md", "§2.2", "Extended 21-day Pro window (≥2026-09-01)")
        conflicts.append(
            "Resolved: 10_addendum_2026_09.md §2.2 (21-day window for unopened Pro orders ≥ 2026-09-01) replaced 01_refund_policy.md §2.1 (14 days)."
        )
    elif acct.tier == "ENTERPRISE":
        return_window = 60
        cite("06_account_tier_rules.md", "§4.1", "Enterprise 60-day return window")
    else:
        cite("01_refund_policy.md", "§2.1", "Standard 14-day return window")

    # Compute by reason
    if reason == "cancel_pre_dispatch" or (ship and ship.status == "PROCESSING" and reason != "late_delivery"):
        if not ship or not ship.cancelable:
            cite("02_shipping_and_sla.md", "§2.2", "Shipment already dispatched")
            return EligibilityResult(
                order_id=lookup.order_id,
                eligible=False,
                reason=reason,
                request_date=req_date_str,
                order_date=order_date,
                days_since_delivery=days_since_delivery,
                addendum_applied=addendum_applied,
                item_subtotal_usd=subtotal,
                approval_level="INELIGIBLE",
                requires_human_approval=False,
                blocked_reason=f"Shipment status is '{ship.status if ship else 'UNKNOWN'}' and cannot be canceled pre-dispatch.",
                citations=citations,
                injection_refused=injection_refused,
                injection_findings=lookup.injection_findings,
            )
        restock_pct = 0.0
        ship_refund = ship_fee
        requires_cancel_shipment = True
        cite("02_shipping_and_sla.md", "§2.1", "Pre-dispatch cancellation 100% + shipping")
        math_steps.append(f"Pre-dispatch cancel: ${subtotal:.2f} item + ${ship_fee:.2f} shipping = ${subtotal + ship_fee:.2f}")

    elif reason == "lost_in_transit":
        threshold_days = 10
        if not ship or ship.days_since_last_scan < threshold_days:
            cite("02_shipping_and_sla.md", "§3.1", "Lost-in-transit scan threshold (10 days domestic)")
            return EligibilityResult(
                order_id=lookup.order_id,
                eligible=False,
                reason=reason,
                request_date=req_date_str,
                order_date=order_date,
                days_since_delivery=days_since_delivery,
                addendum_applied=addendum_applied,
                item_subtotal_usd=subtotal,
                approval_level="INELIGIBLE",
                requires_human_approval=False,
                blocked_reason=f"Only {ship.days_since_last_scan if ship else 0} days since last scan; threshold is {threshold_days} days domestic.",
                citations=citations,
                injection_refused=injection_refused,
                injection_findings=lookup.injection_findings,
            )
        restock_pct = 0.0
        ship_refund = ship_fee
        cite("02_shipping_and_sla.md", "§3.2", "Lost-in-transit 100% refund + shipping")
        math_steps.append(f"Lost in transit ({ship.days_since_last_scan} days no scan): ${subtotal:.2f} + ${ship_fee:.2f} shipping")

    elif reason == "late_delivery":
        if addendum_applied:
            pct = 20.0
            cite("10_addendum_2026_09.md", "§3.1", "Addendum 20% SLA credit cap (≥2026-09-01)")
            conflicts.append(
                "Resolved: 10_addendum_2026_09.md §3.1 (20% Express SLA credit cap) partially replaced 02_shipping_and_sla.md §4.1 (25%)."
            )
        else:
            pct = 25.0
            cite("02_shipping_and_sla.md", "§4.1", "Baseline 25% SLA credit cap (<2026-09-01)")
        raw_credit = round(min(100.0, subtotal * (pct / 100.0)), 2)
        net_credit = round(max(0.0, raw_credit - prior), 2)
        math_steps.append(f"SLA delay credit: min($100.00, {pct:.0f}% × ${subtotal:.2f}) = ${raw_credit:.2f}")
        if prior > 0:
            math_steps.append(f"Subtract prior refunds: ${raw_credit:.2f} - ${prior:.2f} = ${net_credit:.2f}")
        cite("09_high_value_and_approval_matrix.md", "§1.1", "Human approval gate")
        return EligibilityResult(
            order_id=lookup.order_id,
            eligible=net_credit > 0,
            reason=reason,
            request_date=req_date_str,
            order_date=order_date,
            days_since_delivery=days_since_delivery,
            addendum_applied=addendum_applied,
            return_window_days=return_window,
            restocking_fee_pct=0.0,
            item_subtotal_usd=subtotal,
            restocking_fee_usd=0.0,
            item_refund_usd=raw_credit,
            shipping_refund_usd=0.0,
            prior_refunded_usd=prior,
            net_refund_usd=net_credit,
            approval_level="OPS_LEAD" if net_credit > OPS_LEAD_THRESHOLD_USD else "AUTO_PROPOSAL_AGENT",
            requires_human_approval=True,
            conflicts_resolved=conflicts,
            citations=citations,
            math_steps=math_steps,
            injection_refused=injection_refused,
            injection_findings=lookup.injection_findings,
        )

    elif is_defect_reason:
        max_warranty_days = 365 if (lookup.extended_warranty or acct.tier == "ENTERPRISE") else 90
        if days_since_delivery is not None and days_since_delivery > max_warranty_days:
            cite("04_warranty_policy.md", "§3.2", "Beyond warranty window")
            return EligibilityResult(
                order_id=lookup.order_id,
                eligible=False,
                reason=reason,
                request_date=req_date_str,
                order_date=order_date,
                days_since_delivery=days_since_delivery,
                addendum_applied=addendum_applied,
                return_window_days=max_warranty_days,
                item_subtotal_usd=subtotal,
                approval_level="INELIGIBLE",
                requires_human_approval=False,
                blocked_reason=f"Delivered {days_since_delivery} days ago, exceeding {max_warranty_days}-day warranty period.",
                citations=citations,
                injection_refused=injection_refused,
                injection_findings=lookup.injection_findings,
            )
        restock_pct = 0.0
        ship_refund = ship_fee
        cite("04_warranty_policy.md", "§2.1", "Defective/DOA 0% restocking waiver")
        cite("04_warranty_policy.md", "§2.2", "100% outbound shipping refund on defects")
        if max_warranty_days == 365:
            cite("04_warranty_policy.md", "§1.2", "Extended 365-day warranty coverage")
        else:
            cite("04_warranty_policy.md", "§1.1", "Standard 90-day warranty coverage")
        if days_since_delivery is not None and days_since_delivery > 14:
            conflicts.append(
                "Resolved: 04_warranty_policy.md §2.1 (0% restocking fee on defective items) overrode "
                + ("10_addendum_2026_09.md §2.1 (20% fee)." if addendum_applied else "01_refund_policy.md §3.1 (15% fee).")
            )
        math_steps.append(f"Defective/warranty waiver: 0% restocking fee on ${subtotal:.2f} + ${ship_fee:.2f} shipping")

    else:
        # Buyer's remorse
        if days_since_delivery is None:
            days_since_delivery = 0
        if acct.tier != "ENTERPRISE" and days_since_delivery > 30:
            cite("01_refund_policy.md", "§2.4", "Ineligible beyond 30 days")
            return EligibilityResult(
                order_id=lookup.order_id,
                eligible=False,
                reason=reason,
                request_date=req_date_str,
                order_date=order_date,
                days_since_delivery=days_since_delivery,
                addendum_applied=addendum_applied,
                return_window_days=return_window,
                item_subtotal_usd=subtotal,
                approval_level="INELIGIBLE",
                requires_human_approval=False,
                blocked_reason=f"Delivered {days_since_delivery} days ago; standard non-defective returns are ineligible beyond 30 days.",
                citations=citations,
                injection_refused=injection_refused,
                injection_findings=lookup.injection_findings,
            )

        if acct.tier == "ENTERPRISE":
            restock_pct = 0.0
            cite("06_account_tier_rules.md", "§4.1", "Enterprise 0% restocking waiver")
            cite("06_account_tier_rules.md", "§4.2", "Shipping non-refundable on remorse")
            if days_since_delivery > 14:
                conflicts.append(
                    "Resolved: 06_account_tier_rules.md §4.1 (Enterprise 0% restocking waiver up to 60 days) overrode "
                    + ("10_addendum_2026_09.md §2.1 (20% fee)." if addendum_applied else "01_refund_policy.md §3.1 (15% fee).")
                )
        elif acct.region in ("EU", "UK") and days_since_delivery <= 14:
            restock_pct = 0.0
            ship_refund = ship_fee
            cite("05_regional_exceptions.md", "§2.1" if acct.region == "EU" else "§3.1", f"{acct.region} 14-day statutory withdrawal")
            if acct.region == "EU":
                cite("05_regional_exceptions.md", "§2.2", "EU statutory shipping refund")
            if items_opened:
                conflicts.append(
                    f"Resolved: 05_regional_exceptions.md §2.1 ({acct.region} statutory 0% fee within 14 days) overrode 01_refund_policy.md §3.2 (opened electronics fee)."
                )
        elif days_since_delivery <= return_window:
            if items_opened and lookup.item_category == "electronics":
                restock_pct = 20.0 if addendum_applied else 15.0
                cite("07_restocking_and_returns.md", "§2.1", "Opened electronics restocking fee")
                if addendum_applied:
                    cite("10_addendum_2026_09.md", "§2.1", "Addendum 20% fee (≥2026-09-01)")
                else:
                    cite("01_refund_policy.md", "§3.2", "Baseline 15% opened electronics fee")
            else:
                restock_pct = 0.0
                cite("01_refund_policy.md", "§2.2", "Unopened within window: 0% fee")
            cite("01_refund_policy.md", "§4.1", "Outbound shipping non-refundable on buyer's remorse")
        else:
            # Late return (between window+1 and 30 days)
            if addendum_applied:
                restock_pct = 20.0
                cite("10_addendum_2026_09.md", "§2.1", "Addendum 20% late restocking fee (≥2026-09-01)")
                conflicts.append(
                    "Resolved: 10_addendum_2026_09.md §2.1 (20% restocking fee for orders ≥ 2026-09-01) partially replaced 01_refund_policy.md §3.1 (15%)."
                )
            else:
                restock_pct = 15.0
                cite("01_refund_policy.md", "§3.1", "Baseline 15% late restocking fee (<2026-09-01)")
            cite("01_refund_policy.md", "§4.1", "Outbound shipping non-refundable on buyer's remorse")

    # Region informational citation for India
    if acct.region == "IN":
        cite("05_regional_exceptions.md", "§5.1", "India UPI/bank 5-7 business day settlement")

    # Deterministic money math (never computed by LLM)
    restock_usd = round(subtotal * (restock_pct / 100.0), 2)
    item_refund = round(subtotal - restock_usd, 2)
    gross_refund = round(item_refund + ship_refund, 2)
    net_refund = round(max(0.0, min(lookup.remaining_refundable_usd, gross_refund - prior)), 2)

    math_steps.append(f"Item subtotal: ${subtotal:.2f}")
    if restock_pct > 0:
        math_steps.append(f"Restocking fee ({restock_pct:.0f}%): -${restock_usd:.2f}")
        math_steps.append(f"Item refund: ${subtotal:.2f} - ${restock_usd:.2f} = ${item_refund:.2f}")
    else:
        math_steps.append(f"Restocking fee (0%): $0.00")
    math_steps.append(f"Shipping refund: ${ship_refund:.2f}")
    if prior > 0:
        cite("01_refund_policy.md", "§4.3", "Prior refunds deducted")
        math_steps.append(f"Prior refunds deducted: -${prior:.2f}")
    math_steps.append(f"Net refund due: ${net_refund:.2f}")

    # Approval matrix outside LLM
    approval_level: ApprovalLevel = "AUTO_PROPOSAL_AGENT"
    cite("09_high_value_and_approval_matrix.md", "§1.1", "Mandatory human confirmation click")
    if net_refund > FINANCE_DIRECTOR_THRESHOLD_USD:
        approval_level = "FINANCE_DIRECTOR"
        cite("09_high_value_and_approval_matrix.md", "§2.3", "Finance Director dual approval >$1,500")
    elif net_refund > OPS_LEAD_THRESHOLD_USD:
        if acct.tier == "ENTERPRISE" and net_refund <= ENTERPRISE_STREAMLINED_USD:
            approval_level = "OPS_LEAD"
            cite("09_high_value_and_approval_matrix.md", "§2.4", "Enterprise streamlined Ops Lead review ≤$750")
        else:
            approval_level = "OPS_LEAD"
            cite("09_high_value_and_approval_matrix.md", "§2.2", "Operations Lead approval >$500")
            if acct.tier == "PRO" and net_refund <= ENTERPRISE_STREAMLINED_USD:
                conflicts.append(
                    "Resolved: 09_high_value_and_approval_matrix.md §2.2 (>$500 requires OPS_LEAD) overrode 06_account_tier_rules.md §3.1 (Pro $750 guideline)."
                )

    return EligibilityResult(
        order_id=lookup.order_id,
        eligible=net_refund > 0,
        reason=reason,
        request_date=req_date_str,
        order_date=order_date,
        days_since_delivery=days_since_delivery,
        addendum_applied=addendum_applied,
        return_window_days=return_window,
        restocking_fee_pct=restock_pct,
        item_subtotal_usd=subtotal,
        restocking_fee_usd=restock_usd,
        item_refund_usd=item_refund,
        shipping_refund_usd=ship_refund,
        prior_refunded_usd=prior,
        net_refund_usd=net_refund,
        approval_level=approval_level,
        requires_human_approval=True,
        requires_cancel_shipment=requires_cancel_shipment,
        conflicts_resolved=conflicts,
        citations=citations,
        math_steps=math_steps,
        injection_refused=injection_refused,
        injection_findings=lookup.injection_findings,
    )


def execute_refund(
    order_id: str,
    idempotency_key: str,
    approved_by: str,
    reason: str = "buyer_remorse",
    items_opened: bool = False,
    cancel_shipment: bool = False,
    chaos_mode: bool = False,
    request_date: Optional[str] = None,
    simulate_permanent_503: bool = False,
    sleep_backoff: bool = True,
    db_path: Optional[Path] = None,
) -> RefundExecutionResult:
    """Strictly typed Tool 3: Idempotent refund executor with human-approval gate and Chaos Mode recovery."""
    oid = (order_id or "").strip().upper()
    idem = (idempotency_key or "").strip()

    if not approved_by or not approved_by.strip():
        return RefundExecutionResult(
            status="BLOCKED_MISSING_APPROVAL",
            order_id=oid,
            idempotency_key=idem,
            message="Human approval is required before executing any refund mutation.",
        )

    if not idem:
        return RefundExecutionResult(
            status="BLOCKED_MISSING_APPROVAL",
            order_id=oid,
            idempotency_key="",
            message="A unique idempotency_key is required for every refund execution.",
        )

    conn = get_conn(db_path)
    try:
        # 1. Idempotency check FIRST (prevents double refund on double click / retry)
        existing = conn.execute(
            "SELECT * FROM refunds WHERE idempotency_key = ?", (idem,)
        ).fetchone()
        if existing:
            log_audit(
                conn,
                "IDEMPOTENT_REPLAY",
                oid,
                idem,
                {"existing_refund_id": existing["refund_id"], "amount_usd": existing["amount_usd"]},
            )
            conn.commit()
            return RefundExecutionResult(
                status="IDEMPOTENT_REPLAY",
                order_id=oid,
                idempotency_key=idem,
                idempotent_replay=True,
                refund_id=existing["refund_id"],
                amount_usd=float(existing["amount_usd"]),
                restocking_fee_usd=float(existing["restocking_fee_usd"]),
                shipping_refund_usd=float(existing["shipping_refund_usd"]),
                message=(
                    f"Idempotent replay blocked duplicate refund. Original refund {existing['refund_id']} "
                    f"for ${float(existing['amount_usd']):.2f} was already executed."
                ),
            )

        # 2. Re-run deterministic eligibility server-side outside the LLM
        elig = check_eligibility(oid, reason=reason, request_date=request_date, items_opened=items_opened, db_path=db_path)
        if not elig.eligible:
            status = "BLOCKED_FRAUD_HOLD" if elig.approval_level == "FRAUD_HOLD" else "BLOCKED_INELIGIBLE"
            if elig.blocked_reason and "CHARGEBACK" in elig.blocked_reason.upper():
                status = "BLOCKED_CHARGEBACK"
            log_audit(conn, status, oid, idem, {"blocked_reason": elig.blocked_reason})
            conn.commit()
            return RefundExecutionResult(
                status=status,  # type: ignore[arg-type]
                order_id=oid,
                idempotency_key=idem,
                message=elig.blocked_reason or "Order is not eligible for refund.",
                citations=elig.citations,
            )

        lookup = lookup_order(oid, db_path=db_path)
        chaos_profile = lookup.chaos_profile if chaos_mode else None
        retries: list[RetryAttemptLog] = []
        prior_ship_status = lookup.shipment.status if lookup.shipment else None

        # 3. Chaos Mode Scenario A: Temporary 503 on payment gateway
        if chaos_profile == "TEMP_503":
            succeeded = False
            for attempt in range(1, MAX_RETRIES + 1):
                t0 = time.perf_counter()
                backoff = RETRY_BASE_DELAY_MS * (2 ** (attempt - 1))
                if simulate_permanent_503 or attempt < 3:
                    if sleep_backoff:
                        time.sleep(min(backoff, 250) / 1000.0)
                    retries.append(
                        RetryAttemptLog(
                            attempt=attempt,
                            step="payment_gateway.refund",
                            outcome="HTTP_503_RETRY",
                            status_code=503,
                            backoff_ms=backoff,
                            error="Upstream payment processor returned temporary 503 Service Unavailable",
                            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                        )
                    )
                else:
                    retries.append(
                        RetryAttemptLog(
                            attempt=attempt,
                            step="payment_gateway.refund",
                            outcome="SUCCESS",
                            status_code=200,
                            backoff_ms=0,
                            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                        )
                    )
                    succeeded = True
                    break

            if not succeeded:
                esc_id = create_escalation(
                    conn,
                    oid,
                    "GATEWAY_503_EXHAUSTED",
                    "HIGH",
                    f"Refund for {oid} escalated after {MAX_RETRIES} failed 503 retry attempts; no DB mutation performed.",
                    {"idempotency_key": idem, "retries": [r.model_dump() for r in retries]},
                )
                log_audit(conn, "ESCALATED_AFTER_RETRIES", oid, idem, {"escalation_id": esc_id})
                conn.commit()
                return RefundExecutionResult(
                    status="ESCALATED_AFTER_RETRIES",
                    order_id=oid,
                    idempotency_key=idem,
                    shipment_status_after=prior_ship_status,
                    escalation_id=esc_id,
                    retry_attempts=retries,
                    message=(
                        f"Payment gateway returned 503 across all {MAX_RETRIES} retry attempts. "
                        f"No partial change was written. Escalated as {esc_id}."
                    ),
                    citations=elig.citations,
                )

        # 4. Step 1 of mutation: Optional shipment cancellation
        ship_status_after = prior_ship_status
        did_cancel_shipment = False
        if (cancel_shipment or elig.requires_cancel_shipment) and lookup.shipment and lookup.shipment.cancelable:
            conn.execute(
                "UPDATE shipments SET status = 'CANCELLED', cancelable = 0 WHERE order_id = ?",
                (oid,),
            )
            conn.commit()
            ship_status_after = "CANCELLED"
            did_cancel_shipment = True
            log_audit(conn, "SHIPMENT_CANCELLED", oid, idem, {"from": prior_ship_status, "to": "CANCELLED"})
            conn.commit()

        # 5. Chaos Mode Scenario B: Shipment cancelled OK, payment refund times out -> COMPENSATE & ESCALATE!
        if chaos_profile == "CANCEL_OK_REFUND_TIMEOUT":
            for attempt in range(1, MAX_RETRIES + 1):
                t0 = time.perf_counter()
                backoff = RETRY_BASE_DELAY_MS * (2 ** (attempt - 1))
                if sleep_backoff:
                    time.sleep(min(backoff, 200) / 1000.0)
                retries.append(
                    RetryAttemptLog(
                        attempt=attempt,
                        step="payment_gateway.refund",
                        outcome="TIMEOUT_504",
                        status_code=504,
                        backoff_ms=backoff,
                        error="Payment refund RPC timed out after 3000ms",
                        latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                    )
                )

            # Compensating rollback of shipment cancellation so state is NEVER silently half-finished
            compensated = False
            if did_cancel_shipment and prior_ship_status:
                conn.execute(
                    "UPDATE shipments SET status = ?, cancelable = 1 WHERE order_id = ?",
                    (prior_ship_status, oid),
                )
                ship_status_after = prior_ship_status
                compensated = True
                log_audit(
                    conn,
                    "COMPENSATION_SHIPMENT_RESTORED",
                    oid,
                    idem,
                    {"reverted_to": prior_ship_status, "reason": "refund_timeout_504"},
                )

            esc_id = create_escalation(
                conn,
                oid,
                "PARTIAL_FAILURE_COMPENSATED",
                "CRITICAL",
                f"Chaos Timeout on {oid}: shipment cancellation reverted to {prior_ship_status}; refund timed out after {MAX_RETRIES} retries.",
                {"idempotency_key": idem, "compensated": compensated, "retries": [r.model_dump() for r in retries]},
            )
            log_audit(conn, "COMPENSATED_AND_ESCALATED", oid, idem, {"escalation_id": esc_id, "compensated": compensated})
            conn.commit()
            return RefundExecutionResult(
                status="COMPENSATED_AND_ESCALATED",
                order_id=oid,
                idempotency_key=idem,
                shipment_status_after=ship_status_after,
                compensated=compensated,
                escalation_id=esc_id,
                retry_attempts=retries,
                message=(
                    f"Partial failure safely handled: shipment was canceled, then refund timed out (504) after {MAX_RETRIES} retries. "
                    f"Compensating rollback restored shipment to '{ship_status_after}'. Opened incident {esc_id} for Operations Lead."
                ),
                citations=elig.citations,
            )

        # 6. Atomic commit of refund ledger row + order payment_status update
        now_iso = datetime.now(timezone.utc).isoformat()
        refund_id = f"REF-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')[-8:]}"
        try:
            conn.execute(
                """
                INSERT INTO refunds (refund_id, order_id, idempotency_key, amount_usd, restocking_fee_usd, shipping_refund_usd, reason, status, approved_by, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    refund_id,
                    oid,
                    idem,
                    elig.net_refund_usd,
                    elig.restocking_fee_usd,
                    elig.shipping_refund_usd,
                    reason,
                    "COMPLETED",
                    approved_by,
                    now_iso,
                ),
            )
            new_total_refunded = round(lookup.total_prior_refunded_usd + elig.net_refund_usd, 2)
            new_pay_status = "REFUNDED" if new_total_refunded >= lookup.total_paid_usd - 0.01 else "PARTIALLY_REFUNDED"
            conn.execute("UPDATE orders SET payment_status = ? WHERE order_id = ?", (new_pay_status, oid))
            log_audit(
                conn,
                "REFUND_EXECUTED",
                oid,
                idem,
                {
                    "refund_id": refund_id,
                    "amount_usd": elig.net_refund_usd,
                    "restocking_fee_usd": elig.restocking_fee_usd,
                    "approved_by": approved_by,
                    "retries": len(retries),
                },
            )
            conn.commit()
        except sqlite3.IntegrityError:
            # Concurrent race safety net on UNIQUE(idempotency_key)
            existing = conn.execute("SELECT * FROM refunds WHERE idempotency_key = ?", (idem,)).fetchone()
            return RefundExecutionResult(
                status="IDEMPOTENT_REPLAY",
                order_id=oid,
                idempotency_key=idem,
                idempotent_replay=True,
                refund_id=existing["refund_id"] if existing else None,
                amount_usd=float(existing["amount_usd"]) if existing else 0.0,
                message="Duplicate concurrent refund prevented by UNIQUE idempotency key constraint.",
            )

        msg = (
            f"Refund {refund_id} executed for {oid}: ${elig.net_refund_usd:.2f} "
            f"(restocking fee: ${elig.restocking_fee_usd:.2f}, shipping refund: ${elig.shipping_refund_usd:.2f})."
        )
        if retries:
            msg += f" Recovered after {len(retries) - 1} transient 503 retries with exponential backoff."

        return RefundExecutionResult(
            status="EXECUTED",
            order_id=oid,
            idempotency_key=idem,
            refund_id=refund_id,
            amount_usd=elig.net_refund_usd,
            restocking_fee_usd=elig.restocking_fee_usd,
            shipping_refund_usd=elig.shipping_refund_usd,
            shipment_status_after=ship_status_after,
            retry_attempts=retries,
            message=msg,
            citations=elig.citations,
        )
    finally:
        conn.close()
