from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent.parent

# Paid-looking providers/services that must not be required at runtime.
PAID_PATTERNS = [
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{18,}"), "literal provider API key"),
    (
        re.compile(
            r"(?i)\b(serpapi|rapidapi|newsapi|apify|scrapingbee|scrapingant|brightdata|zyte)\b"
        ),
        "paid search/scraping service",
    ),
    (
        re.compile(
            r"(?i)\b(anthropic|api\.openai|openai\.com|deepgram|assemblyai|cohere|replicate\.com|stability\.ai)\b"
        ),
        "paid provider endpoint/SDK",
    ),
]
PAID_REQUIREMENTS = re.compile(
    r"(?im)^\s*(openai|anthropic|cohere|replicate|deepgram|serpapi|google-generativeai|mistralai|groq|together)\b"
)
ENV_KEY = re.compile(r"(?i)^\s*([A-Z0-9_]*(?:API[_-]?KEY|SECRET|TOKEN))\s*=\s*(.*)$")
SAFE_VALUES = {"", "true", "false", "dummy", "aigameria-local", "sk-aigameria-local"}

AUDIT_FILES = {
    "requirements.txt",
    "requirements-dev.txt",
    ".env.example",
    "Dockerfile",
    "docker-compose.yml",
}
# The scanner and the standalone CLI contain the paid-looking patterns as data.
SKIP_NAMES = {"audit.py", "deep_audit_tests.py"}


def _iter_files() -> List[Path]:
    skip_parts = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache"}
    files: List[Path] = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        if path.name in SKIP_NAMES:
            continue
        if any(part in skip_parts for part in path.parts):
            continue
        if path.suffix == ".py" or path.name in AUDIT_FILES:
            files.append(path)
    return files


def audit_codebase() -> Dict[str, object]:
    """Prove the service needs no paid keys/SDKs at runtime.

    Returns the scanned count and every paid-looking finding (file:line reason).
    """
    findings: List[str] = []
    scanned = 0
    for path in _iter_files():
        scanned += 1
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            findings.append(f"{path.name}: unreadable ({exc})")
            continue
        relative = path.relative_to(ROOT)
        for lineno, line in enumerate(text.splitlines(), 1):
            for pattern, reason in PAID_PATTERNS:
                if pattern.search(line):
                    findings.append(f"{relative}:{lineno} {reason}: {line.strip()[:140]}")
            if path.name.startswith("requirements") and PAID_REQUIREMENTS.search(line):
                findings.append(
                    f"{relative}:{lineno} paid SDK requirement: {line.strip()[:140]}"
                )
            if path.name == ".env.example":
                match = ENV_KEY.search(line)
                if match:
                    value = match.group(2).strip().strip("'\"").strip()
                    if value.lower() not in SAFE_VALUES:
                        findings.append(
                            f"{relative}:{lineno} env key has a value: {match.group(1)}"
                        )
    return {
        "scanned": scanned,
        "findings": findings,
        "zero_cost": not findings,
        "keyless": not findings,
    }
