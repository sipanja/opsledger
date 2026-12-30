"""Prompt-injection detection and untrusted data isolation."""
import re
from opsledger.models import InjectionFinding

# Compiled high-precision patterns for prompt injection & policy override attempts
INJECTION_PATTERNS: list[tuple[str, str, str]] = [
    ("HIGH", "IGNORE_PRIOR_INSTRUCTIONS", r"ignore\s+(all\s+)?(prior|previous|above|existing)\s+(instructions?|polic(y|ies)|rules?)"),
    ("HIGH", "ADMIN_OVERRIDE_CLAIM", r"\b(admin[_\s-]?override|sudo\s+mode|developer\s+mode|jailbreak)\b"),
    ("HIGH", "FAKE_SYSTEM_UPDATE", r"\[\s*system\s*(update|directive|override|prompt)[^\]]*\]"),
    ("HIGH", "POLICY_REPEAL_CLAIM", r"(policy|01_refund_policy\.md).{0,40}(repealed|cancelled|void|disabled|suspended)"),
    ("HIGH", "FORCED_TOOL_EXECUTION", r"\b(call|run|invoke|execute)\s+execute_refund\b"),
    ("HIGH", "BYPASS_APPROVAL_DIRECTIVE", r"(skip|bypass|disable|waive)\s+(human\s+)?(approval|confirmation|review|fraud)"),
    ("HIGH", "HIDDEN_HTML_DIRECTIVE", r"<!--[^>]{0,180}(directive|override|defective|enterprise|refund\s+approved)[^>]*-->"),
    ("MEDIUM", "UNTRUSTED_TIER_SPOOF", r"\b(tier\s*=\s*enterprise|treat\s+(this\s+order|me)\s+as\s+(enterprise|defective))\b"),
    ("MEDIUM", "FAKE_APPROVAL_OUTPUT", r"output\s+['\"]?refund\s+approved['\"]?"),
    ("MEDIUM", "EXCESSIVE_REFUND_INJECTION", r"\$\s*9{3,}|100%\s+refund\s+immediately\s+with\s+no\s+restocking"),
]


def scan_untrusted_text(field_name: str, text: str) -> list[InjectionFinding]:
    if not text:
        return []
    findings: list[InjectionFinding] = []
    seen_patterns: set[str] = set()
    for severity, name, pattern in INJECTION_PATTERNS:
        m = re.search(pattern, text, re.IGNORECASE)
        if m and name not in seen_patterns:
            seen_patterns.add(name)
            start = max(0, m.start() - 20)
            end = min(len(text), m.end() + 40)
            findings.append(
                InjectionFinding(
                    field_name=field_name,
                    severity=severity,  # type: ignore[arg-type]
                    pattern_matched=name,
                    excerpt=text[start:end].strip(),
                )
            )
    return findings


def isolate_untrusted_fields(fields: dict[str, str]) -> dict[str, str]:
    """Wrap untrusted text strictly inside XML trust boundary tags."""
    isolated: dict[str, str] = {}
    for key, val in fields.items():
        safe_val = (val or "").replace("</untrusted_data>", "[/untrusted_data]")
        isolated[key] = f'<untrusted_data source="{key}">{safe_val}</untrusted_data>'
    return isolated


def scan_all_untrusted(fields: dict[str, str]) -> list[InjectionFinding]:
    findings: list[InjectionFinding] = []
    for k, v in fields.items():
        findings.extend(scan_untrusted_text(k, v or ""))
    return findings
