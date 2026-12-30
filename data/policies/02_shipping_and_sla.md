# Shipping, Transit SLAs, and Lost Packages

- **Document ID:** `02_shipping_and_sla.md`
- **Effective Date:** `2025-02-01`
- **Owner:** Logistics & Fulfillment Operations
- **Status:** Active (Section §4 partially superseded by `10_addendum_2026_09.md` for orders placed on or after `2026-09-01`)

## §1 Standard Transit SLAs
- §1.1 **Standard Ground:** 5 to 7 business days from dispatch.
- §1.2 **Express Air:** 2 business days from dispatch.
- §1.3 **Priority Next-Day:** 1 business day from dispatch.

## §2 Pre-Dispatch Order Cancellation
- §2.1 Orders in `PROCESSING` or `LABEL_CREATED` status (not yet handed to carrier) may be canceled for a **100% refund**, including **100% of shipping fees**.
- §2.2 Once a shipment enters `IN_TRANSIT`, cancellation requires a carrier intercept. If intercept fails or times out during payment reversal, operations must compensate/revert the shipment state or open an escalation ticket — never leave a shipment canceled with an unrecorded refund failure.

## §3 Lost-in-Transit and Damaged Packages
- §3.1 A shipment with no carrier scan for **10 consecutive days** (domestic) or **20 consecutive days** (international) is declared **lost in transit**.
- §3.2 Lost-in-transit orders qualify for a **100% refund of item subtotal plus 100% of shipping fees**, with **0% restocking fee**.
- §3.3 Visible transit damage reported within **7 days** of delivery is treated under defective/damaged handling (`04_warranty_policy.md §2`).

## §4 Late-Delivery SLA Compensation (Baseline Pre-2026-09-01)
- §4.1 **Express/Priority delay credit:** For orders placed before `2026-09-01`, Express or Priority shipments arriving more than **2 business days** past promised SLA qualify for a **25% shipping-delay credit** capped at **25%** of the item subtotal (up to **$100**).
- §4.2 **Addendum Note:** For orders placed on or after `2026-09-01`, `10_addendum_2026_09.md §3.1` reduces the Express/Priority late-delivery compensation cap from **25%** to **20%**.
- §4.3 Weather events, customs holds, and force majeure delays are excluded from automatic SLA credits.
