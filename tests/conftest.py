import json
import os
import re
import time

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://resume:resume@localhost:5434/resume")

RESULT_PATH = "logos/resources/verify/test-results.jsonl"
_initialized = False


def _ensure_result_file():
    global _initialized
    if not _initialized:
        os.makedirs(os.path.dirname(RESULT_PATH), exist_ok=True)
        open(RESULT_PATH, "w").close()
        _initialized = True


def _extract_test_id(nodeid: str) -> str | None:
    match = re.search(r"(UT|ST)_S\d{2}_\d{2,3}", nodeid)
    if match:
        return match.group().replace("_", "-")
    return None


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call":
        _ensure_result_file()
        test_id = _extract_test_id(item.nodeid)
        if not test_id:
            return
        record = {
            "id": test_id,
            "status": "pass" if report.passed else ("skip" if report.skipped else "fail"),
            "duration_ms": round(report.duration * 1000),
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        if report.failed:
            record["error"] = str(report.longrepr)[:500]
        with open(RESULT_PATH, "a") as f:
            f.write(json.dumps(record) + "\n")


@pytest.fixture(scope="session")
def dsn() -> str:
    return os.environ["DATABASE_URL"]


def sign_in(client, credentials):
    """Use an explicit takeover if a previous test left this demo account signed in."""
    response = client.post("/api/v1/auth/login", json=credentials)
    if response.status_code == 409 and response.json()["detail"]["code"] == "login_conflict":
        challenge = response.json()["detail"]["replace_login"]
        response = client.post("/api/v1/auth/login", json={**credentials,"replace_login":challenge})
    return response
