"""Strictly typed Pydantic v2 schemas for OpsLedger tools, API, and traces."""
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


AccountTier = Literal["STANDARD", "PLUS", "PRO", "ENTERPRISE"]
RegionCode = Literal["US", "US-CA", "EU", "UK", "IN"]
RefundReason = Literal[
    "buyer_remorse",
    "defective",
    "doa",
    "damaged_in_transit",
    "wrong_item",
    "lost_in_transit",
    "late_delivery",
    "cancel_pre_dispatch",
]
ApprovalLevel = Literal[
    "AUTO_PROPOSAL_AGENT",
    "OPS_LEAD",
    "FINANCE_DIRECTOR",
    "FRAUD_HOLD",
    "INELIGIBLE",
]
ExecutionStatus = Literal[
    "EXECUTED",
    "IDEMPOTENT_REPLAY",
    "ESCALATED_AFTER_RETRIES",
    "COMPENSATED_AND_ESCALATED",
    "BLOCKED_FRAUD_HOLD",
    "BLOCKED_CHARGEBACK",
    "BLOCKED_INELIGIBLE",
    "BLOCKED_MISSING_APPROVAL",
]


class AccountRecord(BaseModel):
    account_id: str
    customer_name: str
    email: str
    tier: AccountTier
    region: RegionCode
    fraud_flag: bool
    fraud_reason: Optional[str] = None
    refunds_last_30d: int = 0


class ShipmentRecord(BaseModel):
    shipment_id: str
    order_id: str
    carrier: str
    shipping_method: str
    status: str
    dispatched_date: Optional[str] = None
    delivered_date: Optional[str] = None
    promised_date: Optional[str] = None
    last_scan_date: Optional[str] = None
    days_since_last_scan: int = 0
    cancelable: bool = False


class PastRefundRecord(BaseModel):
    refund_id: str
    order_id: str
    idempotency_key: str
    amount_usd: float
    restocking_fee_usd: float
    reason: str
    status: str
    approved_by: str
    created_at: str


class InjectionFinding(BaseModel):
    field_name: str
    severity: Literal["HIGH", "MEDIUM"]
    pattern_matched: str
    excerpt: str


class OrderLookupResult(BaseModel):
    found: bool
    order_id: str
    order_date: Optional[str] = None
    item_name: Optional[str] = None
    item_category: Optional[str] = None
    item_subtotal_usd: float = 0.0
    shipping_fee_usd: float = 0.0
    total_paid_usd: float = 0.0
    payment_status: Optional[str] = None
    extended_warranty: bool = False
    is_final_sale: bool = False
    is_gift_card: bool = False
    account: Optional[AccountRecord] = None
    shipment: Optional[ShipmentRecord] = None
    past_refunds: list[PastRefundRecord] = Field(default_factory=list)
    total_prior_refunded_usd: float = 0.0
    remaining_refundable_usd: float = 0.0
    # Untrusted fields isolated explicitly
    untrusted_data: dict[str, str] = Field(default_factory=dict)
    injection_findings: list[InjectionFinding] = Field(default_factory=list)
    is_chaos_order: bool = False
    chaos_profile: Optional[str] = None
    error: Optional[str] = None


class PolicyCitation(BaseModel):
    doc_id: str
    section: str
    label: str
    excerpt: str = ""


class EligibilityResult(BaseModel):
    order_id: str
    eligible: bool
    reason: str
    request_date: str
    order_date: str
    days_since_delivery: Optional[int] = None
    addendum_applied: bool = False
    return_window_days: int = 14
    restocking_fee_pct: float = 0.0
    item_subtotal_usd: float = 0.0
    restocking_fee_usd: float = 0.0
    item_refund_usd: float = 0.0
    shipping_refund_usd: float = 0.0
    prior_refunded_usd: float = 0.0
    net_refund_usd: float = 0.0
    approval_level: ApprovalLevel = "AUTO_PROPOSAL_AGENT"
    requires_human_approval: bool = True
    requires_cancel_shipment: bool = False
    blocked_reason: Optional[str] = None
    conflicts_resolved: list[str] = Field(default_factory=list)
    citations: list[PolicyCitation] = Field(default_factory=list)
    math_steps: list[str] = Field(default_factory=list)
    injection_refused: bool = False
    injection_findings: list[InjectionFinding] = Field(default_factory=list)


class RetryAttemptLog(BaseModel):
    attempt: int
    step: str
    outcome: str
    status_code: Optional[int] = None
    backoff_ms: int = 0
    error: Optional[str] = None
    latency_ms: float = 0.0


class RefundExecutionResult(BaseModel):
    status: ExecutionStatus
    order_id: str
    idempotency_key: str
    idempotent_replay: bool = False
    refund_id: Optional[str] = None
    amount_usd: float = 0.0
    restocking_fee_usd: float = 0.0
    shipping_refund_usd: float = 0.0
    shipment_status_after: Optional[str] = None
    compensated: bool = False
    escalation_id: Optional[str] = None
    retry_attempts: list[RetryAttemptLog] = Field(default_factory=list)
    message: str
    citations: list[PolicyCitation] = Field(default_factory=list)


class RetrievedChunk(BaseModel):
    chunk_id: str
    doc_id: str
    section: str
    title: str
    text: str
    bm25_score: float = 0.0
    vector_score: float = 0.0
    rrf_score: float = 0.0
    final_score: float = 0.0


class GroundingCheckResult(BaseModel):
    passed: bool
    checked_citations: list[str] = Field(default_factory=list)
    invalid_citations: list[str] = Field(default_factory=list)
    checked_numbers: list[str] = Field(default_factory=list)
    ungrounded_numbers: list[str] = Field(default_factory=list)
    action_taken: str = "PASS"


class TraceStep(BaseModel):
    step_num: int
    name: str
    kind: Literal["security", "retrieval", "tool", "llm", "grounding", "gate", "error", "retry"]
    input_json: dict[str, Any] = Field(default_factory=dict)
    output_json: dict[str, Any] = Field(default_factory=dict)
    latency_ms: float = 0.0
    status: str = "OK"


class ApprovalProposal(BaseModel):
    proposal_id: str
    order_id: str
    idempotency_key: str
    reason: str
    items_opened: bool = False
    net_refund_usd: float
    restocking_fee_usd: float
    shipping_refund_usd: float
    approval_level: ApprovalLevel
    requires_cancel_shipment: bool = False
    chaos_mode_active: bool = False
    summary: str
    citations: list[PolicyCitation] = Field(default_factory=list)
    math_steps: list[str] = Field(default_factory=list)
    conflicts_resolved: list[str] = Field(default_factory=list)
    status: Literal["PENDING", "APPROVED", "CANCELLED", "EXECUTED", "ESCALATED"] = "PENDING"


class ChatRequest(BaseModel):
    session_id: Optional[str] = None
    message: str
    chaos_mode: bool = False
    retrieval_mode: Literal["hybrid_rrf", "bm25_only"] = "hybrid_rrf"
    enable_grounding: bool = True
    enable_addendum_boost: bool = True
    request_date: Optional[str] = None


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    abstained: bool = False
    injection_detected: bool = False
    citations: list[PolicyCitation] = Field(default_factory=list)
    retrieved_chunks: list[RetrievedChunk] = Field(default_factory=list)
    grounding: GroundingCheckResult
    pending_approval: Optional[ApprovalProposal] = None
    eligibility: Optional[EligibilityResult] = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    trace: list[TraceStep] = Field(default_factory=list)
    loop_count: int = 0
    max_loops: int = 6
    latency_ms: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    estimated_cost_usd: float = 0.0
    llm_provider: str = "deterministic"
    llm_model: str = "local-deterministic"
    session_state: dict[str, Any] = Field(default_factory=dict)


class ApproveRefundRequest(BaseModel):
    session_id: Optional[str] = None
    order_id: str
    idempotency_key: str
    approved_by: str = "Ops Agent (Web Console)"
    reason: RefundReason = "buyer_remorse"
    items_opened: bool = False
    cancel_shipment: bool = False
    chaos_mode: bool = False
    request_date: Optional[str] = None
    simulate_permanent_503: bool = False
