"""Central configuration for OpsLedger."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
POLICIES_DIR = DATA_DIR / "policies"
DB_PATH = DATA_DIR / "opsledger.db"
STATIC_DIR = BASE_DIR / "static"
EVALS_DIR = BASE_DIR / "evals"
EVAL_RESULTS_PATH = EVALS_DIR / "results.json"


def _load_dotenv() -> None:
    """Lightweight .env loader (no external dependency required)."""
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


_load_dotenv()

# OpenRouter LLM configuration (optional; falls back cleanly to deterministic engine if unset)
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free").strip()
OPENROUTER_FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv(
        "OPENROUTER_FALLBACK_MODELS",
        "openrouter/free,meta-llama/llama-3.3-70b-instruct:free,google/gemma-3-27b-it:free,qwen/qwen3-next-80b-a3b-instruct:free",
    ).split(",")
    if m.strip()
]
OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1/chat/completions").strip()
OPENROUTER_TIMEOUT_S = float(os.getenv("OPENROUTER_TIMEOUT_S", "18.0"))
OPENROUTER_SITE_URL = os.getenv("OPENROUTER_SITE_URL", "https://opsledger.local").strip()
OPENROUTER_APP_NAME = os.getenv("OPENROUTER_APP_NAME", "OpsLedger").strip()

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

# Reference token pricing ($ / 1M tokens) for fallback cost estimation
REF_INPUT_COST_PER_1M = 0.15
REF_OUTPUT_COST_PER_1M = 0.60
