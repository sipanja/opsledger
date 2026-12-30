"""Deterministic grounding checker that verifies cited claims and numbers against evidence."""
import re
from typing import Optional

from opsledger.models import EligibilityResult, GroundingCheckResult, RetrievedChunk

# Match citations like [01_refund_policy.md §3.1]
CITATION_RE = re.compile(r"\[([0-9]{2}_[a-z0-9_]+\.md)\s+(§\d+(?:\.\d+)?)\]")
# Match percentage, dollar amounts, and day counts
PERCENT_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*%")
DOLLAR_RE = re.compile(r"\$(\d+(?:,\d{3})*(?:\.\d{1,2})?)")
DAYS_RE = re.compile(r"\b(\d+)\s*(?:-\s*)?days?\b", re.IGNORECASE)


def _normalize_num(val: str) -> str:
    v = val.replace(",", "")
    try:
        f = float(v)
        if f.is_integer():
            return str(int(f))
        return f"{f:.2f}"
    except ValueError:
        return v


def _extract_evidence_numbers(chunks: list[RetrievedChunk], eligibility: Optional[EligibilityResult]) -> set[str]:
    nums: set[str] = {"0", "1", "2", "3", "6", "14", "2026"}
    combined_text = "\n".join(c.text for c in chunks)
    for m in re.findall(r"\d+(?:,\d{3})*(?:\.\d{1,2})?", combined_text):
        nums.add(_normalize_num(m))

    if eligibility:
        for v in [
            eligibility.days_since_delivery,
            eligibility.return_window_days,
            eligibility.restocking_fee_pct,
            eligibility.item_subtotal_usd,
            eligibility.restocking_fee_usd,
            eligibility.item_refund_usd,
            eligibility.shipping_refund_usd,
            eligibility.prior_refunded_usd,
            eligibility.net_refund_usd,
        ]:
            if v is not None:
                nums.add(_normalize_num(str(v)))
                nums.add(f"{float(v):.2f}")
    return nums


def verify_grounding(
    response_text: str,
    chunks: list[RetrievedChunk],
    valid_citations: set[str],
    eligibility: Optional[EligibilityResult] = None,
) -> GroundingCheckResult:
    checked_citations: list[str] = []
    invalid_citations: list[str] = []

    for doc_id, section in CITATION_RE.findall(response_text):
        cite_key = f"{doc_id} {section}"
        checked_citations.append(cite_key)
        base_sec = section.split(".")[0]
        if cite_key not in valid_citations and f"{doc_id} {base_sec}" not in valid_citations:
            invalid_citations.append(cite_key)

    evidence_nums = _extract_evidence_numbers(chunks, eligibility)
    checked_numbers: list[str] = []
    ungrounded_numbers: list[str] = []

    for raw in PERCENT_RE.findall(response_text):
        n = _normalize_num(raw)
        label = f"{raw}%"
        checked_numbers.append(label)
        if n not in evidence_nums:
            ungrounded_numbers.append(label)

    for raw in DOLLAR_RE.findall(response_text):
        n = _normalize_num(raw)
        label = f"${raw}"
        checked_numbers.append(label)
        if n not in evidence_nums and f"{float(n):.2f}" not in evidence_nums:
            ungrounded_numbers.append(label)

    for raw in DAYS_RE.findall(response_text):
        n = _normalize_num(raw)
        label = f"{raw} days"
        checked_numbers.append(label)
        if n not in evidence_nums:
            ungrounded_numbers.append(label)

    passed = len(invalid_citations) == 0 and len(ungrounded_numbers) == 0
    action = "PASS" if passed else "BLOCKED_UNGROUNDED_CLAIMS"

    return GroundingCheckResult(
        passed=passed,
        checked_citations=list(dict.fromkeys(checked_citations)),
        invalid_citations=list(dict.fromkeys(invalid_citations)),
        checked_numbers=list(dict.fromkeys(checked_numbers)),
        ungrounded_numbers=list(dict.fromkeys(ungrounded_numbers)),
        action_taken=action,
    )
