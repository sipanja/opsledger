# Core Refund Policy

- **Document ID:** `01_refund_policy.md`
- **Effective Date:** `2025-01-15`
- **Owner:** Revenue & Customer Operations
- **Status:** Active (Partially superseded by `10_addendum_2026_09.md` for orders placed on or after `2026-09-01`)

## §1 Scope and Purpose
This document defines the baseline refund rules for all standard retail and business e-commerce orders processed by OpsLedger. Specific exceptions for warranties, account tiers, regions, and fraud are governed by their respective policy documents.

## §2 Standard Return Window
- §2.1 **14-day return window:** Customers may request a full or partial refund within **14 days** of the carrier-confirmed delivery date.
- §2.2 **Unopened items within 14 days:** Items returned unopened and in original sealed packaging within 14 days qualify for a **100% refund** of the item subtotal with **0% restocking fee**.
- §2.3 **After 14 days (late returns):** Baseline return requests submitted between **15 and 30 days** after delivery are eligible only for partial refund subject to a **15% restocking fee**, unless overridden by warranty, tier, regional law, or dated addendum.
- §2.4 **Beyond 30 days:** Standard non-defective returns requested more than **30 days** after delivery are **ineligible** for refund unless explicitly covered by Warranty (`04_warranty_policy.md §3`) or Enterprise tier goodwill rules (`06_account_tier_rules.md §4`).

## §3 Restocking Fee Schedule (Baseline Pre-2026-09-01)
- §3.1 **Baseline late restocking fee:** For orders placed before `2026-09-01`, non-defective returns submitted after **14 days** incur a **15% restocking fee** deducted from the item subtotal.
- §3.2 **Opened electronics:** Opened consumer electronics returned for buyer's remorse ("changed mind") incur a **15% restocking fee** even if returned within **14 days** (see `07_restocking_and_returns.md §2` for condition grading).
- §3.3 **Conflict Note:** This restocking fee conflicts with and is overridden by:
  - `04_warranty_policy.md §2.1` for defective or DOA items (**0% restocking fee**).
  - `06_account_tier_rules.md §4.1` for Enterprise tier accounts (**0% restocking fee**).
  - `05_regional_exceptions.md §2.1` for EU statutory 14-day withdrawal (**0% restocking fee**).
  - `10_addendum_2026_09.md §2.1` for orders placed on or after `2026-09-01` (**20% restocking fee** for Standard and Plus tiers).

## §4 Shipping Fees and Deductions
- §4.1 **Non-refundable shipping:** Outbound shipping fees are **non-refundable** for buyer's remorse returns.
- §4.2 **Carrier or merchant fault:** Outbound shipping fees are **100% refundable** when the item is defective, DOA, wrong item shipped, or lost in transit (`02_shipping_and_sla.md §3`).
- §4.3 **Prior refunds deduction:** Any prior partial refunds or credits already issued on an order must be subtracted from the remaining refundable balance. The cumulative refunded total may never exceed the total amount originally paid.

## §5 Non-Refundable Categories
- §5.1 Digital software licenses once activated, perishable consumables, customized/engraved goods, and final-sale clearance items are **non-refundable** unless defective or damaged on arrival.
- §5.2 Refund processing requires human confirmation for every mutating payout and must use a unique idempotency key to prevent duplicate payouts.
