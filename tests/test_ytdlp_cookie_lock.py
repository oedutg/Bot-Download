"""Concurrent downloads must not rewrite the same cookie file at the same time."""
import threading
import time

from services.platforms.ytdlp_helpers import cookie_file_guard


def _use_jar(name, path, hold, events):
    with cookie_file_guard({"cookiefile": path}):
        events.append(f"{name}-enter")
        time.sleep(hold)
        events.append(f"{name}-exit")


def test_runs_sharing_a_cookie_file_are_serialised():
    events: list[str] = []
    threads = [
        threading.Thread(target=_use_jar, args=("a", "/tmp/shared-jar.txt", 0.2, events)),
        threading.Thread(target=_use_jar, args=("b", "/tmp/shared-jar.txt", 0.0, events)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)

    # Whoever starts first finishes before the other starts: no interleaved writes.
    assert events in (
        ["a-enter", "a-exit", "b-enter", "b-exit"],
        ["b-enter", "b-exit", "a-enter", "a-exit"],
    )


def test_different_cookie_files_do_not_block_each_other():
    acquired = threading.Event()

    def use_other_jar():
        with cookie_file_guard({"cookiefile": "/tmp/jar-two.txt"}):
            acquired.set()

    with cookie_file_guard({"cookiefile": "/tmp/jar-one.txt"}):
        thread = threading.Thread(target=use_other_jar)
        thread.start()
        assert acquired.wait(5) is True
        thread.join(5)


def test_without_a_cookie_file_nothing_is_locked():
    with cookie_file_guard(None):
        pass
    with cookie_file_guard({}):
        pass
