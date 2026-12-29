import pytest

from tools.release import blocked_by


def test_release_is_allowed_when_every_check_passed():
    assert blocked_by([("Tests", "success"), ("Packages", "success"), ("Other", "skipped")]) is None


@pytest.mark.parametrize(
    ("checks", "reason"),
    [
        ([], "Tests workflow has not passed"),
        ([("Packages", "success")], "Tests workflow has not passed"),
        ([("Tests", "")], "Tests: not finished"),
        ([("Tests", "success"), ("Packages", "failure")], "Packages: failure"),
    ],
)
def test_release_is_blocked_by_missing_or_failed_checks(checks, reason):
    assert reason in blocked_by(checks)
