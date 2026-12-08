import threading

import pytest

from ai_video.config import Settings
from ai_video.audio.concurrency import (
    AudioConcurrencyGate,
    get_audio_concurrency_gate,
    reset_audio_concurrency_gate,
)
from ai_video.media.concurrency import (
    get_media_concurrency_gate,
    reset_media_concurrency_gate,
)


@pytest.fixture(autouse=True)
def _reset_gate():
    reset_audio_concurrency_gate()
    reset_media_concurrency_gate()
    yield
    reset_audio_concurrency_gate()
    reset_media_concurrency_gate()


def test_gate_rejects_limit_below_one():
    with pytest.raises(ValueError):
        AudioConcurrencyGate(0)
    with pytest.raises(ValueError):
        AudioConcurrencyGate(-1)


def test_context_manager_releases_after_exception():
    gate = AudioConcurrencyGate(1)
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
    gate = AudioConcurrencyGate(1)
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
    gate = AudioConcurrencyGate(2)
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
    gate = AudioConcurrencyGate(1)
    with pytest.raises(ValueError):
        gate.release()


def test_process_singleton_reads_audio_max_concurrency(monkeypatch):
    monkeypatch.setattr(
        "ai_video.audio.concurrency.get_settings",
        lambda: Settings(audio_max_concurrency=1),
    )
    gate = get_audio_concurrency_gate()
    assert gate.limit == 1
    assert get_audio_concurrency_gate() is gate


def test_audio_gate_is_not_media_gate_singleton():
    audio = get_audio_concurrency_gate()
    media = get_media_concurrency_gate()
    assert audio is not media
    assert type(audio) is not type(media)
