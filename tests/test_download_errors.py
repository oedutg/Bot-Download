"""The failure codes that gate retries: an authentication failure must not be retried."""
import pytest

from utils.download_errors import (
    best_failure,
    close_failure_context,
    failure_context,
    note_failure,
    should_retry_download,
)


@pytest.fixture(autouse=True)
def _isolated_failure_context():
    token = failure_context()
    yield
    close_failure_context(token)


@pytest.mark.parametrize(
    "error",
    [
        "ERROR: [youtube] x: Sign in to confirm you're not a bot. This helps protect our community.",
        "ERROR: [youtube] x: The provided cookies are no longer valid.",
        "ERROR: [youtube] x: Sign in to confirm your age",
    ],
)
def test_authentication_failures_are_not_retried(error):
    note_failure(error)

    assert best_failure().reason == "authentication"
    assert should_retry_download() is False


@pytest.mark.parametrize(
    "error",
    [
        "ERROR: unable to download video data: HTTP Error 503",
        "ERROR: [youtube] x: unable to download API page: HTTP Error 403: Forbidden",
    ],
)
def test_transient_failures_are_still_retried(error):
    note_failure(error)

    assert should_retry_download() is True


def test_a_missing_video_is_not_retried():
    note_failure("ERROR: [youtube] x: Video unavailable")

    assert best_failure().reason == "not_found"
    assert should_retry_download() is False


def test_authentication_wins_over_other_failures():
    note_failure("ERROR: [youtube] x: Requested format is not available")
    note_failure("ERROR: [youtube] x: Sign in to confirm you're not a bot")

    assert best_failure().reason == "authentication"
    assert should_retry_download() is False
