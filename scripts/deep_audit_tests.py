#!/usr/bin/env python3
"""Strict benchmark & verification suite for the Aigameria backend (6 criteria).

Usage:
    python3 scripts/deep_audit_tests.py --base http://127.0.0.1:8095
    python3 scripts/deep_audit_tests.py --base https://<domain>/aigameria-ai
    python3 scripts/deep_audit_tests.py --audit-only     # codebase audit only

Every check prints [PASS]/[WEAK]/[FAIL] and the run ends with a table of
status, latency, language match, source count and observed weaknesses.
Exit code is 1 when any check FAILs. Uses only the Python standard library.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent

GAMING_TERMS = [
    "L1", "L2", "L3", "R1", "R2", "R3", "FPS", "DPI", "ADS", "FOV",
    "DPS", "Meta", "HUD", "MMR",
]
ARABIC = re.compile(r"[\u0600-\u06FF]")
SPANISH_WORDS = {
    "el", "la", "los", "las", "de", "que", "para", "como", "con", "una",
    "del", "más", "tu", "mejor", "cómo", "qué", "los", "por", "esta",
}
ENGLISH_WORDS = {"the", "and", "for", "with", "your", "how", "best", "this", "that"}
FAKE_STEP = re.compile(r"(?i)(no verified|did not return|no research context|unknown)")
DATE_RE = re.compile(r"20\d{2}")

LANG_QUERIES: Dict[str, Dict[str, str]] = {
    "fa": {
        "game": "Call of Duty Warzone",
        "topic": "best settings",
        "question": "چطور بهترین تنظیمات حساسیت، DPI و ADS را در Warzone تنظیم کنم؟",
    },
    "en": {
        "game": "Counter-Strike 2",
        "topic": "best settings",
        "question": "Best FPS settings, DPI and ADS sensitivity for Counter-Strike 2?",
    },
    "ar": {
        "game": "Elden Ring",
        "topic": "boss guide",
        "question": "كيف أهزم Malenia في Elden Ring وما أفضل إعدادات اللعب؟",
    },
    "es": {
        "game": "EA Sports FC 25",
        "topic": "best settings",
        "question": "¿Cómo configuro el ADS, DPI y FPS para EA Sports FC 25?",
    },
}

FRESHNESS_QUERIES: List[Dict[str, str]] = [
    {
        "game": "Call of Duty Warzone",
        "topic": "latest patch notes",
        "question": "What changed in the latest Warzone patch notes and meta loadout?",
    },
    {
        "game": "Elden Ring",
        "topic": "latest patch notes",
        "question": "What changed in the most recent Elden Ring patch notes?",
    },
]

BREADTH_QUERIES: List[Dict[str, str]] = [
    {"game": "Counter-Strike 2", "question": "Best FPS settings and DPI for CS2"},
    {"game": "Elden Ring", "question": "How do I beat Malenia in Elden Ring?"},
    {"game": "EA Sports FC 25", "question": "Best timed finishing and controller settings in EA FC 25"},
    {"game": "Balatro", "question": "Best joker build strategy for Balatro runs"},
    {"game": "Deep Rock Galactic", "question": "Best Scout loadout for Deep Rock Galactic"},
]

EDGE_QUERIES: List[Dict[str, str]] = [
    {
        "game": "Counter-Strike 2",
        "question": "What is the exact counter-strafe timing and movement accuracy mechanic in CS2?",
    },
    {
        "game": "Elden Ring",
        "question": "How do I dodge Malenia's Waterfowl Dance without taking damage?",
    },
    {
        "game": "Call of Duty Warzone",
        "question": "Which aim assist setting is best for a controller on PC and why?",
    },
    {
        "game": "EA Sports FC 25",
        "question": "What is the exact green timing window for timed finishing in EA FC 25?",
    },
]

ROWS: List[Tuple[str, str, str, float, str]] = []


def record(criterion: str, name: str, status: str, ms: float = 0.0, detail: str = "") -> None:
    ROWS.append((criterion, name, status, float(ms), detail))
    print(f"  [{status:4}] {name:<44} {ms:7.0f}ms  {detail}")


def http_json(
    base: str,
    path: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 180.0,
) -> Tuple[int, Dict[str, Any], float]:
    url = base.rstrip("/") + path
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        method = "POST"
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method=method,
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        status = int(exc.code)
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": f"{type(exc).__name__}: {exc}"}, (time.perf_counter() - started) * 1000
    elapsed_ms = (time.perf_counter() - started) * 1000
    try:
        body = json.loads(raw)
    except Exception:
        body = {"raw": raw[:800]}
    return status, body, elapsed_ms


def ask(
    base: str,
    payload: Dict[str, Any],
    timeout: float,
    use_cache: bool = True,
) -> Tuple[int, Dict[str, Any], float]:
    body = dict(payload)
    body.setdefault("include_sources", True)
    body["use_cache"] = use_cache
    return http_json(base, "/api/v1/ask", body, timeout)


def answer_text(body: Dict[str, Any]) -> str:
    structured = body.get("structured") or {}
    pieces: List[str] = [str(body.get("markdown") or ""), str(structured.get("summary") or "")]
    for key in ("steps", "loadout_or_settings", "pro_tips"):
        pieces.extend(str(item) for item in (structured.get(key) or []))
    return "\n".join(piece for piece in pieces if piece)


def steps_of(body: Dict[str, Any]) -> List[str]:
    return [str(item) for item in ((body.get("structured") or {}).get("steps") or [])]


def sources_of(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    return list((body.get("structured") or {}).get("sources") or [])


def native(text: str, lang: str) -> bool:
    if not (text or "").strip():
        return False
    if lang in {"fa", "ar"}:
        return len(ARABIC.findall(text)) >= 10
    words = set(re.findall(r"[a-záéíóúñü]+", text.lower()))
    if lang == "es":
        return len(words & SPANISH_WORDS) >= 2
    if lang == "en":
        return len(words & ENGLISH_WORDS) >= 3
    return True


def terms_in(text: str) -> List[str]:
    found: List[str] = []
    for term in GAMING_TERMS:
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])", text, re.IGNORECASE):
            found.append(term)
    return found


def criterion_1(base: str, timeout: float) -> None:
    print("\n[1] Multi-language accuracy & native output")
    for lang, payload in LANG_QUERIES.items():
        status, body, ms = ask(base, payload, timeout)
        if status != 200:
            record("1", f"lang={lang} HTTP", "FAIL", ms, f"status={status} body={str(body)[:120]}")
            continue
        structured = body.get("structured") or {}
        text = answer_text(body)
        steps = steps_of(body)
        detected = str(body.get("answer_language") or "")
        source_count = len(sources_of(body))
        record("1", f"lang={lang} HTTP", "PASS", ms,
               f"lang={detected} steps={len(steps)} sources={source_count}")
        record("1", f"lang={lang} answer_language", "PASS" if detected == lang else "FAIL", 0.0,
               f"expected={lang} got={detected}")
        record("1", f"lang={lang} native text", "PASS" if native(text, lang) else "FAIL", 0.0,
               f"chars={len(text)}")
        record("1", f"lang={lang} complete steps", "PASS" if len(steps) >= 3 else "WEAK", 0.0,
               f"steps={len(steps)}")
        found_terms = terms_in(text)
        record("1", f"lang={lang} gaming terms kept", "PASS" if found_terms else "WEAK", 0.0,
               f"terms={found_terms[:8]}")


def criterion_2(base: str, timeout: float) -> None:
    print("\n[2] Speed, cache and concurrency")
    payload = {
        "game": "Counter-Strike 2",
        "topic": "best settings",
        "question": "Best FPS settings and DPI for Counter-Strike 2",
    }
    status, body, cold_ms = ask(base, payload, timeout, use_cache=False)
    if status != 200:
        record("2", "cold request", "FAIL", cold_ms, f"status={status} body={str(body)[:120]}")
        return
    record("2", "cold request (no cache)", "PASS", cold_ms, f"tier={body.get('cache_tier')}")

    status, body, warm_ms = ask(base, payload, timeout)
    record("2", "first cached request", "PASS" if status == 200 and body.get("cached") else "FAIL",
           warm_ms, f"tier={body.get('cache_tier')}")

    status, body, warm2_ms = ask(base, payload, timeout)
    fast = warm2_ms < 250 or warm2_ms < cold_ms / 2
    record("2", "repeat cached + fast", "PASS" if status == 200 and fast else "FAIL",
           warm2_ms, f"tier={body.get('cache_tier')}")

    def burst_call(_: int):
        return ask(base, payload, timeout)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(burst_call, range(6)))
    codes = [result[0] for result in results]
    tiers = [str(result[1].get("cache_tier")) for result in results]
    latencies = [result[2] for result in results]
    rate_limited = [code for code in codes if code in {429, 502, 503, 504}]
    all_ok = all(code == 200 for code in codes)
    record(
        "2",
        "burst of 6 identical asks",
        "PASS" if all_ok and not rate_limited else "FAIL",
        max(latencies) if latencies else 0.0,
        f"codes={sorted(set(codes))} tiers={sorted(set(tiers))} max={max(latencies or [0]):.0f}ms",
    )
    if rate_limited:
        record("2", "no rate-limit/bridge failures", "FAIL", 0.0, f"failed_codes={sorted(set(rate_limited))}")
    else:
        record("2", "no rate-limit/bridge failures", "PASS", 0.0, "no 429/5xx under a 6-way burst")


PAID_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{18,}"), "literal provider API key"),
    (re.compile(r"(?i)\b(serpapi|rapidapi|newsapi|apify|scrapingbee|scrapingant|brightdata|zyte)\b"), "paid search/scraping service"),
    (re.compile(r"(?i)\b(anthropic|api\.openai|openai\.com|deepgram|assemblyai|cohere|replicate\.com|stability\.ai)\b"), "paid provider endpoint/SDK"),
]
PAID_REQUIREMENTS = re.compile(
    r"(?im)^\s*(openai|anthropic|cohere|replicate|deepgram|serpapi|google-generativeai|mistralai|groq|together)\b"
)
ENV_KEY = re.compile(r"(?i)^\s*([A-Z0-9_]*(?:API[_-]?KEY|SECRET|TOKEN))\s*=\s*(.*)$")
SAFE_VALUES = {"", "true", "false", "dummy", "aigameria-local", "sk-aigameria-local"}
KEYLESS_BRIDGES = {"petros-pool", "pollinations-openai", "pollinations-text-post", "duckduckgo-ai-chat", "pollinations-text", "local-openai"}


def iter_audit_files() -> List[Path]:
    files: List[Path] = []
    skip_parts = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache", "live-curl"}
    # These files contain the paid-looking patterns as data, not as usage.
    skip_names = {"deep_audit_tests.py", "audit.py"}
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        if path.name in skip_names:
            continue
        if any(part in skip_parts for part in path.parts):
            continue
        if path.suffix == ".py" or path.name in {
            ".env.example", "requirements.txt", "requirements-dev.txt",
            "Dockerfile", "docker-compose.yml",
        }:
            files.append(path)
    return files


def audit_codebase() -> Tuple[int, List[str]]:
    print("\n[3] Zero-cost / keyless code audit")
    findings: List[str] = []
    scanned = 0
    for path in iter_audit_files():
        scanned += 1
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            findings.append(f"{path.relative_to(ROOT)}: unreadable ({exc})")
            continue
        relative = path.relative_to(ROOT)
        for lineno, line in enumerate(text.splitlines(), 1):
            for pattern, reason in PAID_PATTERNS:
                if pattern.search(line):
                    findings.append(f"{relative}:{lineno} {reason}: {line.strip()[:140]}")
            if path.name.startswith("requirements") and PAID_REQUIREMENTS.search(line):
                findings.append(f"{relative}:{lineno} paid SDK requirement: {line.strip()[:140]}")
            if path.name == ".env.example":
                match = ENV_KEY.search(line)
                if match:
                    value = match.group(2).strip().strip("'\"").strip()
                    if value.lower() not in SAFE_VALUES:
                        findings.append(f"{relative}:{lineno} env key has a value: {match.group(1)}")
    return scanned, findings


def criterion_3(base: str, timeout: float, audit_only: bool = False) -> None:
    scanned, findings = audit_codebase()
    record(
        "3",
        "codebase has no paid keys/SDKs",
        "PASS" if not findings else "FAIL",
        0.0,
        f"files_scanned={scanned} findings={len(findings)}",
    )
    for finding in findings[:20]:
        print(f"        - {finding}")
    if audit_only:
        return
    status, body, ms = http_json(base, "/health", None, 15.0)
    if status != 200:
        record("3", "health endpoint", "FAIL", ms, f"status={status}")
        return
    bridges = body.get("bridges") or []
    names = sorted(str(bridge.get("name")) for bridge in bridges)
    unknown = [name for name in names if name not in KEYLESS_BRIDGES]
    record("3", "health: runtime bridge pool", "PASS" if bridges and not unknown else "FAIL", ms,
           f"bridges={names}")
    record("3", "health: no key fields", "PASS" if "key" not in json.dumps(body).lower() else "WEAK", 0.0,
           f"redis={body.get('redis')} adk={body.get('adk_enabled')}")


def criterion_4(base: str, timeout: float) -> None:
    print("\n[4] Freshness / up-to-date coverage")
    for payload in FRESHNESS_QUERIES:
        status, body, ms = ask(base, payload, timeout)
        if status != 200:
            record("4", f"{payload['game']} freshness", "FAIL", ms, f"status={status}")
            continue
        sources = sources_of(body)
        blob = json.dumps(body, ensure_ascii=False).lower()
        fresh_terms = [term for term in ("patch", "season", "update", "meta", "buff", "nerf", "tier") if term in blob]
        years = DATE_RE.findall(blob)
        titles = [str(source.get("title", ""))[:60] for source in sources[:3]]
        if sources and fresh_terms:
            verdict = "PASS"
        elif sources:
            verdict = "WEAK"
        else:
            verdict = "FAIL"
        record(
            "4",
            f"{payload['game']} freshness",
            verdict,
            ms,
            f"sources={len(sources)} fresh_terms={fresh_terms[:5]} years={sorted(set(years))[:3]} titles={titles}",
        )


def criterion_5(base: str, timeout: float) -> None:
    print("\n[5] All-games breadth (mainstream + indie)")
    for payload in BREADTH_QUERIES:
        status, body, ms = ask(base, payload, timeout)
        if status != 200:
            record("5", f"{payload['game']}", "FAIL", ms, f"status={status}")
            continue
        steps = steps_of(body)
        structured = body.get("structured") or {}
        sources = sources_of(body)
        text = answer_text(body)
        fallback = any(FAKE_STEP.search(step) for step in steps) or any(
            FAKE_STEP.search(step) for step in (structured.get("summary") or "").splitlines()
        )
        verdict = "PASS" if steps and not fallback and sources else ("WEAK" if steps else "FAIL")
        record(
            "5",
            payload["game"],
            verdict,
            ms,
            f"steps={len(steps)} sources={len(sources)} resolved_game={str(structured.get('game'))[:40]!r} fallback={fallback}",
        )


def specificity(body: Dict[str, Any]) -> Tuple[bool, str]:
    structured = body.get("structured") or {}
    blob = answer_text(body).lower()
    digits = re.findall(r"\b\d+(?:\.\d+)?\b", blob)
    keywords = [
        word for word in (
            "ms", "dpi", "sensitivity", "frame", "iframe", "cooldown", "window",
            "recoil", "ads", "aim", "hitbox", "animation", "cancel", "input",
            "buffer", "parry", "dodge", "spacing", "crosshair",
        )
        if word in blob
    ]
    return bool(digits) and bool(keywords), f"numbers={digits[:6]} mechanics={keywords[:6]}"


def criterion_6(base: str, timeout: float) -> None:
    print("\n[6] Deep / non-obvious questions and honest errors")
    for payload in EDGE_QUERIES:
        status, body, ms = ask(base, payload, timeout)
        label = f"{payload['game']}: {payload['question'][:44]}"
        if status != 200:
            record("6", label, "FAIL", ms, f"status={status}")
            continue
        steps = steps_of(body)
        sources = sources_of(body)
        specific, detail = specificity(body)
        record("6", label, "PASS" if specific and steps else "WEAK", ms,
               f"sources={len(sources)} {detail}")

    # Invalid input: an empty question must be rejected cleanly (422).
    status, body, ms = http_json(base, "/api/v1/ask", {"question": "", "use_cache": False}, timeout)
    record("6", "empty question rejected (422)", "PASS" if status == 422 else "FAIL", ms, f"status={status}")

    # Obscure/unknown game: must not fabricate concrete numbers without sources.
    obscure = {
        "question": "How do I beat the secret boss in game Zxqv-9999?",
        "game": "Zxqv-9999",
        "use_cache": False,
    }
    status, body, _ = ask(base, obscure, timeout, use_cache=False)
    if status != 200:
        record("6", "unknown game honest failure", "FAIL", 0.0, f"status={status}")
        return
    text = answer_text(body).lower()
    steps = steps_of(body)
    sources = sources_of(body)
    fabricated = bool(re.findall(r"\b\d{2,}\b", text)) and not sources
    honest = any(marker in text for marker in ("no verified", "did not return", "no specific", "not found", "unknown"))
    record(
        "6",
        "unknown game honest failure",
        "PASS" if not fabricated and (honest or not steps) else "FAIL",
        0.0,
        f"steps={len(steps)} sources={len(sources)} fabricated_numbers={fabricated} honest={honest}",
    )


def print_summary() -> int:
    print("\n=== SUMMARY ===")
    header = f"{'#':<2} {'test':<46} {'status':<6} {'ms':>8}  detail"
    print(header)
    print("-" * len(header))
    for criterion, name, status, ms, detail in ROWS:
        print(f"{criterion:<2} {name[:46]:<46} {status:<6} {ms:8.0f}  {detail[:120]}")
    passed = sum(1 for row in ROWS if row[2] == "PASS")
    weak = sum(1 for row in ROWS if row[2] == "WEAK")
    failed = sum(1 for row in ROWS if row[2] == "FAIL")
    print(f"\nchecks={len(ROWS)} pass={passed} weak={weak} fail={failed}")
    if failed:
        print("RESULT: FAILED (fix the FAIL rows above)")
        return 1
    if weak:
        print("RESULT: PASSED with WEAK rows (review them above)")
        return 0
    print("RESULT: PASSED (all checks)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8095")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--audit-only", action="store_true",
                        help="only run the $0/keyless codebase audit (no server)")
    args = parser.parse_args()

    if args.audit_only:
        criterion_3(args.base, args.timeout, audit_only=True)
        return print_summary()

    status, body, _ = http_json(args.base, "/health", None, 15.0)
    if status != 200:
        print(f"FATAL: {args.base}/health returned {status}: {str(body)[:300]}")
        print("Start the service first (docker compose up -d) or pass the Nginx route.")
        return 2

    print(f"TARGET: {args.base}")
    print(f"HEALTH: {json.dumps(body, ensure_ascii=False)[:300]}")

    criterion_1(args.base, args.timeout)
    criterion_2(args.base, args.timeout)
    criterion_3(args.base, args.timeout)
    criterion_4(args.base, args.timeout)
    criterion_5(args.base, args.timeout)
    criterion_6(args.base, args.timeout)
    return print_summary()


if __name__ == "__main__":
    sys.exit(main())
