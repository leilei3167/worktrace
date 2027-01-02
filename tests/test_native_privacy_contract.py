import json
from pathlib import Path

from worktrace.config import AppConfig
from worktrace.privacy import PrivacyGuard


def test_native_privacy_fixture_matches_legacy_guard():
    fixture = Path(__file__).parent / "fixtures" / "native_privacy_contract.json"
    cases = json.loads(fixture.read_text(encoding="utf-8"))
    guard = PrivacyGuard(AppConfig.model_validate({"privacy": cases["privacy"]}))

    for case in cases["blocking"]:
        blocked, reason = guard.is_blocked(**case["input"])
        assert blocked == (case["reason"] is not None)
        assert (reason.partition(":")[0] or None) == case["reason"]

    for case in cases["redaction"]:
        assert guard.redact("".join(case["input"])) == case["expected"]
