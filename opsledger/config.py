"""Central configuration for OpsLedger."""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
POLICIES_DIR = DATA_DIR / "policies"
DB_PATH = DATA_DIR / "opsledger.db"
STATIC_DIR = BASE_DIR / "static"
EVALS_DIR = BASE_DIR / "evals"
EVAL_RESULTS_PATH = EVALS_DIR / "results.json"

# Agent safety limits
MAX_AGENT_STEPS = 6
MAX_RETRIES = 3
RETRY_BASE_DELAY_MS = 120  # Exponential backoff: 120ms, 240ms, 480ms

# Policy cutoffs & thresholds
ADDENDUM_EFFECTIVE_DATE = "2026-09-01"
DEFAULT_REF_DATE = "2026-12-31"
OPS_LEAD_THRESHOLD_USD = 500.0
FINANCE_DIRECTOR_THRESHOLD_USD = 1500.0
ENTERPRISE_STREAMLINED_USD = 750.0

# Fixed Chaos Mode test order IDs
CHAOS_ORDER_503 = "ORD-CHAOS-503"
CHAOS_ORDER_TIMEOUT = "ORD-CHAOS-TIMEOUT"

# Reference token pricing (for telemetry estimation when running in local deterministic mode)
# Modeled on a lightweight tool-calling model: $0.15 / 1M input, $0.60 / 1M output
REF_INPUT_COST_PER_1M = 0.15
REF_OUTPUT_COST_PER_1M = 0.60
