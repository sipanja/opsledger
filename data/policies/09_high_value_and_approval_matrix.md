# High-Value Refunds and Approval Matrix

- **Document ID:** `09_high_value_and_approval_matrix.md`
- **Effective Date:** `2025-03-20`
- **Owner:** Finance & Operations Leadership
- **Status:** Active

## §1 Universal Human-in-the-Loop Gate
- §1.1 **No autonomous mutations:** Every database mutation (`execute_refund`, shipment cancellation) requires an explicit human confirmation click in OpsLedger with a unique `idempotency_key`.

## §2 Dollar Threshold Approval Matrix
- §2.1 **Up to $500.00 USD:** Standard Operations Agent review + single human confirmation click (unless `fraud_flag = true`).
- §2.2 **Over $500.00 USD (`> $500`):** Requires **Operations Lead Approval** (`approval_level = OPS_LEAD`) prior to payout, even if the customer is `STANDARD`, `PLUS`, or `PRO`.
- §2.3 **Over $1,500.00 USD (`> $1,500`):** Requires **Finance Director Dual Approval** (`approval_level = FINANCE_DIRECTOR`).
- §2.4 **Conflict Note:** This `$500` threshold overrides the general `$750` `PRO` self-approval guideline in `06_account_tier_rules.md §3.1` for non-Enterprise accounts. Verified `ENTERPRISE` accounts retain streamlined single Ops Lead review up to **$750** when `fraud_flag = false`.

## §3 Retry, Timeout, and Compensation Governance
- §3.1 Transient backend `503 Service Unavailable` failures allow up to **3 bounded retry attempts** with exponential backoff. If exhausted, escalate to Operations Lead with zero partial DB changes.
- §3.2 Partial-failure incidents (e.g., shipment canceled, payment refund timed out) must immediately execute **compensating rollback** (revert shipment state) or log a high-severity escalation incident so no silent half-finished change ever exists.
