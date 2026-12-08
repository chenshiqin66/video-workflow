import threading

import pytest

from ai_video.config import Settings
from ai_video.media.concurrency import (
    MediaConcurrencyGate,
    get_media_concurrency_gate,
    reset_media_concurrency_gate,
)


@pytest.fixture(autouse=True)
def _reset_gate():
    reset_media_concurrency_gate()
    yield
    reset_media_concurrency_gate()


def test_gate_rejects_limit_below_one():
    with pytest.raises(ValueError):
        MediaConcurrencyGate(0)
    with pytest.raises(ValueError):
        MediaConcurrencyGate(-1)


def test_context_manager_releases_after_exception():
    gate = MediaConcurrencyGate(1)
    with pytest.raises(RuntimeError):
        with gate:
            raise RuntimeError("boom")

    entered = threading.Event()

    def try_enter() -> None:
        with gate:
            entered.set()

    worker = threading.Thread(target=try_enter)
    worker.start()
    assert entered.wait(1)
    worker.join(1)
    assert not worker.is_alive()


def test_limit_blocks_until_a_holder_releases():
    gate = MediaConcurrencyGate(1)
    first_holding = threading.Event()
    release_first = threading.Event()
    entered: list[str] = []

    def hold(name: str, *, wait_for_release: bool) -> None:
        with gate:
            entered.append(name)
            first_holding.set()
            if wait_for_release:
                assert release_first.wait(2)

    first = threading.Thread(target=hold, args=("a",), kwargs={"wait_for_release": True})
    first.start()
    assert first_holding.wait(1)

    second = threading.Thread(target=hold, args=("b",), kwargs={"wait_for_release": False})
    second.start()
    second.join(0.3)
    assert second.is_alive()
    assert entered == ["a"]

    release_first.set()
    second.join(1)
    first.join(1)
    assert entered == ["a", "b"]
    assert not second.is_alive()


def test_limit_allows_that_many_concurrent_holders():
    gate = MediaConcurrencyGate(2)
    inside = threading.Barrier(3)
    release = threading.Event()

    def worker() -> None:
        with gate:
            inside.wait(timeout=1)
            release.wait()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    inside.wait(timeout=1)
    release.set()
    for thread in threads:
        thread.join(1)
        assert not thread.is_alive()


def test_extra_release_is_rejected():
    gate = MediaConcurrencyGate(1)
    with pytest.raises(ValueError):
        gate.release()


def test_process_singleton_reads_settings(monkeypatch):
    monkeypatch.setattr(
        "ai_video.media.concurrency.get_settings",
        lambda: Settings(media_max_concurrency=3),
    )
    gate = get_media_concurrency_gate()
    assert gate.limit == 3
    assert get_media_concurrency_gate() is gate
