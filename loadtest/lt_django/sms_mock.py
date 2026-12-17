"""Fake Fast2SMS for load tests: no SMS ever leaves the machine.

Replaces `notifications.fast2sms.post_bulk_v2` (the one function that makes
the HTTP call; the services call it as `fast2sms.post_bulk_v2(...)`). The
fake waits like the real API (LOADTEST_SMS_LATENCY_MS, default 300 +-100 ms,
so batch timing and throttles behave realistically), writes one JSON line per
"sent" SMS to <LOADTEST_RESULTS_DIR>/sms_mock.jsonl (number hashed, never the
number itself) and answers success.
"""

import hashlib
import json
import os
import random
import threading
import time

_lock = threading.Lock()


def _log_path() -> str:
    return os.path.join(os.environ["LOADTEST_RESULTS_DIR"], "sms_mock.jsonl")


def fake_post_bulk_v2(api_key: str, payload: dict) -> tuple[bool, dict, int]:
    latency_ms = int(os.environ.get("LOADTEST_SMS_LATENCY_MS", "300"))
    time.sleep(max(0.0, random.uniform(latency_ms - 100, latency_ms + 100)) / 1000)

    number = str(payload.get("numbers", ""))
    request_id = f"mock-{os.getpid()}-{time.time_ns()}"
    line = json.dumps(
        {
            "ts": time.time(),
            "pid": os.getpid(),
            "number": hashlib.sha256(number.encode()).hexdigest()[:16],
            "route": payload.get("route", ""),
            # DLT: "message" is the template id. The free-text route's
            # message holds a name and a link, so it is never written.
            "message_id": payload.get("message", "") if payload.get("route") == "dlt" else "",
            "request_id": request_id,
        }
    )
    with _lock, open(_log_path(), "a", encoding="utf-8") as handle:
        handle.write(line + "\n")

    return True, {"return": True, "request_id": request_id, "message": ["mock"]}, 200


fake_post_bulk_v2._loadtest_mock = True  # checked by guard.py


def install() -> None:
    from notifications import fast2sms

    fast2sms.post_bulk_v2 = fake_post_bulk_v2


def installed() -> bool:
    from notifications import fast2sms

    return bool(getattr(fast2sms.post_bulk_v2, "_loadtest_mock", False))
