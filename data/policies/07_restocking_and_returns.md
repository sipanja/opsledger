# Returns Handling, Condition Grading, and Packaging

- **Document ID:** `07_restocking_and_returns.md`
- **Effective Date:** `2025-01-25`
- **Owner:** Warehouse & Reverse Logistics
- **Status:** Active

## §1 Condition Grades
- §1.1 **Grade A (Sealed / Unopened):** Factory seal intact, all accessories present, resellable as new.
- §1.2 **Grade B (Opened / Complete):** Packaging opened, item unused or lightly tested, all original accessories included.
- §1.3 **Grade C (Incomplete / Missing Accessories):** Missing manuals, cables, chargers, or inner packaging.

## §2 Opened Electronics Handling
- §2.1 For non-EU, non-Enterprise, non-defective orders, **Grade B opened electronics** returned for buyer's remorse incur the applicable restocking fee (**15%** pre-`2026-09-01`, **20%** on/after `2026-09-01` per `10_addendum_2026_09.md §2.1`).
- §2.2 **Grade C** returns may be downgraded to partial refund or held for warehouse inspection; automated agents must flag `items_opened=true` when the customer discloses opening the item.

## §3 Return Label Validity
- §3.1 Return merchandise authorization (RMA) labels expire **14 days** after issuance.
- §3.2 Refunds are released only after approved human confirmation in OpsLedger; idempotency keys prevent double disbursement on carrier webhook retries.
