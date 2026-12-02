#!/usr/bin/env python3
"""Live end-to-end smoke test for the Aigameria ADK backend.

Uses only the Python standard library, so it runs on any VPS without installs:

    python3 scripts/smoke_test.py --base http://127.0.0.1:8095

Checks:
  1. /health returns HTTP 200.
  2. A Persian gaming question is answered (HTTP 200) with real steps and
     the answer language set to Persian.
  3. An English gaming question is answered with real steps in English.
  4. Repeating the English request hits the cache (no upstream calls).
  5. Repeating the Persian request hits the cache in Persian.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

PERSIAN_QUESTION = (
    "چطور بهترین تنظیمات حساسیت، لوداوت و متای جدید را در Call of Duty Warzone تنظیم کنم؟"
)
ENGLISH_QUESTION = "How do I beat Malenia in Elden Ring?"

PERSIAN_RANGE = (0x0600, 0x06FF)


def http_json(base: str, path: str, payload=None, timeout: float = 180.0):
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
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read().decode("utf-8")
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return response.status, json.loads(body), elapsed_ms


def has_persian(text: str) -> bool:
    return any(PERSIAN_RANGE[0] <= ord(char) <= PERSIAN_RANGE[1] for char in (text or ""))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8095")
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args()

    failures: list[str] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        status = "PASS" if condition else "FAIL"
        print(f"[{status}] {name}{(' - ' + detail) if detail and not condition else ''}")
        if not condition:
            failures.append(name)

    # 1. health --------------------------------------------------------
    try:
        status, body, elapsed = http_json(args.base, "/health", timeout=15)
        check("health 200", status == 200, f"status={status}")
        check(
            "health reports ok + redis",
            body.get("status") == "ok" and body.get("redis") in {"ok", "unavailable"},
            f"body={body}",
        )
    except Exception as exc:  # noqa: BLE001
        check("health 200", False, str(exc))

    # 2. Persian question ---------------------------------------------
    persian_payload = {"question": PERSIAN_QUESTION, "game": "Call of Duty Warzone"}
    try:
        status, body, elapsed = http_json(args.base, "/api/v1/ask", persian_payload, args.timeout)
        structured = body.get("structured") or {}
        steps = structured.get("steps") or []
        check("persian ask 200", status == 200, f"status={status}")
        check("persian answer language fa", body.get("answer_language") == "fa", f"language={body.get('answer_language')}")
        check("persian steps present", bool(steps), f"steps={steps}")
        check("persian markdown has Persian text", has_persian(body.get("markdown", "")))
        check("persian response under 90s", elapsed < 90_000, f"{elapsed:.0f}ms")
        print(f"       persian elapsed: {elapsed:.0f}ms, cache_tier={body.get('cache_tier')}")
    except Exception as exc:  # noqa: BLE001
        check("persian ask 200", False, str(exc))

    # 3. English question --------------------------------------------
    english_payload = {"question": ENGLISH_QUESTION, "game": "Elden Ring"}
    try:
        status, body, elapsed = http_json(args.base, "/api/v1/ask", english_payload, args.timeout)
        structured = body.get("structured") or {}
        steps = structured.get("steps") or []
        check("english ask 200", status == 200, f"status={status}")
        check("english answer language en", body.get("answer_language") == "en", f"language={body.get('answer_language')}")
        check("english steps present", bool(steps), f"steps={steps}")
        check("english has sources", bool(structured.get("sources")), f"sources={structured.get('sources')}")
        print(f"       english elapsed: {elapsed:.0f}ms, cache_tier={body.get('cache_tier')}")
    except Exception as exc:  # noqa: BLE001
        check("english ask 200", False, str(exc))

    # 4. English repeat must hit the cache ---------------------------
    try:
        status, body, elapsed = http_json(args.base, "/api/v1/ask", english_payload, args.timeout)
        check("english repeat cached", status == 200 and bool(body.get("cached")), f"tier={body.get('cache_tier')}")
        check("english repeat is fast", elapsed < 2_500, f"{elapsed:.0f}ms")
        print(f"       english repeat: {elapsed:.0f}ms, cache_tier={body.get('cache_tier')}")
    except Exception as exc:  # noqa: BLE001
        check("english repeat cached", False, str(exc))

    # 5. Persian repeat must hit the cache in Persian -----------------
    try:
        status, body, elapsed = http_json(args.base, "/api/v1/ask", persian_payload, args.timeout)
        check(
            "persian repeat cached in fa",
            status == 200 and bool(body.get("cached")) and body.get("answer_language") == "fa",
            f"tier={body.get('cache_tier')} language={body.get('answer_language')}",
        )
        print(f"       persian repeat: {elapsed:.0f}ms, cache_tier={body.get('cache_tier')}")
    except Exception as exc:  # noqa: BLE001
        check("persian repeat cached in fa", False, str(exc))

    if failures:
        print("\nSmoke test failed:", ", ".join(failures))
        return 1
    print("\nAll live smoke checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
