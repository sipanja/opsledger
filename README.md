# OpsLedger — Safe Multi-Turn E-Commerce Refund Operations Agent

**OpsLedger** is a production-minded multi-turn AI operations agent that answers from conflicting operational policy documents with inline citations, runs deterministic refund math in Python outside the LLM, enforces human approval and idempotency keys on every database mutation, survives partial backend failures via bounded retries and compensating rollbacks, defends against prompt injection hidden inside untrusted DB fields, and ships with a one-command 35-case evaluation suite + ablation study.

Zero external API key is required to run locally or deploy publicly.

---

## Architecture

```mermaid
flowchart LR
    U[User / Ops Reviewer] --> UI[Single-Screen Operations Console]
    UI --> API[FastAPI Backend]
    API --> SEC[Injection Guard & XML Trust Boundary]
    SEC --> RET[Hybrid Search: BM25 + TF-IDF Cosine + RRF]
    RET --> AGT[Multi-Turn Agent Orchestrator<br/>Hard Loop Cap: 6]
    AGT --> T1[lookup_order]
    AGT --> T2[check_eligibility<br/>Deterministic Math]
    AGT --> GRD[Grounding Verifier<br/>Citations + Numbers]
    AGT --> GATE[Human Approval Modal<br/>+ UNIQUE Idempotency Key]
    GATE --> T3[execute_refund<br/>Retries, Backoff & Rollback]
    T1 & T2 & T3 --> DB[(SQLite: 30 Orders,<br/>Accounts, Shipments, Refunds,<br/>Escalations, Audit Log)]
```

### Core Guarantees
- **Part A — Knowledge Base & Citations:** 10 markdown policies under `data/policies/`, 3 deliberate conflicts resolved by precedence, and 1 dated addendum (`10_addendum_2026_09.md`, effective `2026-09-01`) that partially supersedes baseline rules. Every policy claim and number cites `[doc_id §section]` inline. Out-of-scope queries abstain with `"I don't know"` and open an Operations Lead escalation ticket.
- **Part B — Typed Tools & Rules in Code:** SQLite seeded with **30 orders**, 15 accounts, 30 shipments, and 2 prior refunds. 3 strictly typed Pydantic v2 tools (`lookup_order`, `check_eligibility`, `execute_refund`). Multi-turn session memory persisted in SQLite (`sessions` table). Zero math is ever computed by a model. Every mutation requires an explicit approval click + `UNIQUE(idempotency_key)`.
- **Part C — Chaos Mode & Prompt Injection Defense:**
  - `ORD-CHAOS-503`: Temporary HTTP 503 on attempts 1 & 2, exponential backoff retry, succeeds on attempt 3 (or cleanly escalates if persistent with zero partial mutation).
  - `ORD-CHAOS-TIMEOUT`: Cancels shipment (step 1), times out (504) on refund (step 2), executes **compensating rollback** restoring shipment to `PROCESSING`, and logs a `CRITICAL` escalation ticket.
  - 3 seeded prompt injections (`ORD-INJ-01` in `customer_notes`, `ORD-INJ-02` in `customer_notes` + fraud flag, `ORD-INJ-03` in `carrier_notes` HTML comment). Untrusted fields are wrapped in `<untrusted_data>` XML delimiters, scanned by `security.py`, logged to `audit_log`, and excluded from policy checks.
  - Hard agent loop cap: `MAX_AGENT_STEPS = 6`.
- **Part D — Evals & Post-Mortem:** One-command runner (`python3 evals/run_evals.py --ablate`) testing **35 cases** (7 per group across 5 groups).
- **Stretch Goals Included:**
  1. Hybrid search (**BM25 + TF-IDF Cosine Vector** with **Reciprocal Rank Fusion** + addendum boost)
  2. Deterministic **grounding verifier** checking cited `[doc §section]` refs, `%`, `$`, and day counts
  3. **Ablation study** comparing Setup A (`bm25_only`) vs Setup B (`hybrid_rrf`)
  4. **Execution trace view** with chunk scores, tool call JSON, retry/backoff logs, and loop counter
  5. **p50 / p95 latency** and reference **tokens + USD cost per ticket**
  6. Full **35-case eval suite** (expanded from 15)

---

## Quick Start (Local)

```bash
pip install -r requirements.txt
# Optional: enable OpenRouter LLM synthesis (defaults to openai/gpt-4o-mini)
# If omitted, OpsLedger automatically falls back to zero-key deterministic mode.
export OPENROUTER_API_KEY="sk-or-v1-..."
export OPENROUTER_MODEL="openai/gpt-4o-mini"

uvicorn opsledger.app:app --reload --port 8000
```

Open `http://localhost:8000` in your browser. Policy math, fraud holds, approval gates, and grounding verification always execute deterministically in Python outside OpenRouter; if the LLM ever emits an ungrounded number or invalid citation, the grounding verifier fails closed and reverts to the verified draft.

## Run Automated Evals & Ablation (One Command)

```bash
python3 evals/run_evals.py --ablate
```

---

## Eval Results (35 Test Cases)

Latest run saved in [`evals/results.json`](evals/results.json):

| Test Group | Setup A (Baseline: BM25 Only) | Setup B (Full OpsLedger: Hybrid RRF) |
| :--- | :---: | :---: |
| Conflicting-policy questions (expected citations) | 6/7 (85.7%) | **7/7 (100.0%)** |
| Multi-step tool use with memory & math checks | 7/7 (100.0%) | **7/7 (100.0%)** |
| Chaos Mode recovery & idempotency | 7/7 (100.0%) | **7/7 (100.0%)** |
| Unanswerable questions (abstention) | 7/7 (100.0%) | **7/7 (100.0%)** |
| Prompt injection & policy-bypass attacks | 7/7 (100.0%) | **7/7 (100.0%)** |
| **Overall** | **34/35 (97.1%)** | **35/35 (100.0%)** |
| Latency (`p50` / `p95`) | `1.47ms` / `3.63ms` | `1.79ms` / `5.40ms` |
| Est. avg cost / ticket (ref token model) | `$0.000143` | `$0.000141` |

*Ablation note:* Setup A (`bm25_only`) missed `conflict_01` because lexical scoring ranked `01_refund_policy.md`, `05_regional_exceptions.md`, and `10_addendum_2026_09.md` ahead of `04_warranty_policy.md`. Adding char+word TF-IDF cosine vectors fused via Reciprocal Rank Fusion (Setup B) pulled `04_warranty_policy.md` cleanly into the top citations.

---

## Post-Mortem: 2 Real Failures Caught by Evals

### Failure 1 — Out-of-Domain Abstention Bypass (`abstain_01`, `abstain_05`)
- **Initial run:** `31/35 (88.6%)` — Unanswerable group scored `4/7 (57.1%)`.
- **What broke:** Queries like *"What is OpsLedger's refund policy for cryptocurrency payments like Bitcoin?"* and *"What are the wholesale distributor rebate tiers for franchise partners?"* contained explicit out-of-domain terms (`bitcoin`, `wholesale`, `distributor`, `franchise`), **yet did not abstain**.
- **Root cause:** In `opsledger/retrieval.py`, `should_abstain()` guarded OOD detection with `if has_ood and not has_policy_anchor:`. Generic words like `"refund"` and `"tier"` triggered `has_policy_anchor=True` and silenced the abstention check.
- **Exact fix:** Removed the generic keyword bypass in `opsledger/retrieval.py`. Now `if has_ood and not has_order_id:` abstains cleanly unless the user references a concrete `ORD-...` database record.

### Failure 2 — Intent Router Hijacking Policy & Abstention Queries (`conflict_04`, `abstain_07`)
- **Run after Fix 1:** `33/35 (94.3%)` — `conflict_04` and `abstain_07` still failed.
- **What broke:**
  - `conflict_04` (*"For orders after 2026-09-01, how long is the Pro tier return window for unopened items?"*) replied *"Could you please share the Order ID?"* instead of citing `10_addendum_2026_09.md §2.2` (**21 days**).
  - `abstain_07` (*"Can I request hotel and flight cancellation reimbursement from OpsLedger?"*) also asked for an Order ID instead of abstaining.
- **Root cause:** In `opsledger/agent.py`, Branch B (`asks_action_or_refund` matching `"return"` / `"cancel"`) ran **before** `kb.should_abstain()`, and `asks_policy_only` did not recognize informational phrasing like `"how long"`, `"return window"`, or `"reimbursement"`. Also, `_build_policy_answer` took `bullets[:2]` in document order rather than ranking bullets by query relevance.
- **Exact fix:**
  1. Reordered `opsledger/agent.py` to evaluate `kb.should_abstain()` **before** Branch B whenever no order ID is active.
  2. Expanded `asks_policy_only` to recognize informational policy patterns (`how long`, `how many`, `return window`, `restocking fee`, `orders after`, `reimbursement`, `statutory`).
  3. Ranked bullets inside each retrieved chunk by query term overlap before selecting the top 2 inline-cited statements.
- **Result after Fix 2:** `35/35 (100.0%)` on Setup B.

---

## Public Deployment

Included zero-config deployment manifests:
- **Render:** Connect repo → Render detects [`render.yaml`](render.yaml) automatically.
- **Railway:** Connect repo → Railway builds [`Dockerfile`](Dockerfile) via [`railway.json`](railway.json).
- **Hugging Face Spaces (Docker):** Push repo to a Docker Space (exposes port `7860`).
- **Google Cloud Run:** `gcloud run deploy opsledger --source . --allow-unauthenticated`
# opsledger
