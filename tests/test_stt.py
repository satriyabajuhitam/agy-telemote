import asyncio
import time
import pytest
from src import config
from src import stt


def test_is_model_loaded_initially_false():
    # When no model is loaded, it should return False
    stt._model_instance = None
    assert stt.is_model_loaded() is False


def test_is_model_loaded_when_loaded():
    try:
        class DummyModel:
            pass

        stt._model_instance = DummyModel()
        assert stt.is_model_loaded() is True
    finally:
        stt._model_instance = None
        assert stt.is_model_loaded() is False


@pytest.fixture
def spy_gc_collect(monkeypatch):
    calls = []
    monkeypatch.setattr(stt.gc, "collect", lambda: calls.append(True))
    return calls


def test_unload_model_resets_loaded_flag(spy_gc_collect):
    class DummyModel:
        pass

    stt._model_instance = DummyModel()
    assert stt.is_model_loaded() is True
    stt._unload_model()
    assert stt.is_model_loaded() is False
    assert stt._model_instance is None
    assert len(spy_gc_collect) == 1


def test_unload_model_when_already_none(spy_gc_collect):
    stt._model_instance = None
    stt._unload_model()
    assert stt.is_model_loaded() is False
    assert len(spy_gc_collect) == 0


def test_load_model_raises_if_disabled():
    stt._model_instance = None
    config.ENABLE_VOICE = False
    try:
        with pytest.raises(RuntimeError, match="Voice Transcriber is disabled"):
            stt._load_model()
    finally:
        config.ENABLE_VOICE = True


@pytest.mark.asyncio
async def test_watchdog_unloads_deterministically(spy_gc_collect):
    class DummyModel:
        pass

    stt._model_instance = DummyModel()

    # Mock clock to simulate time passing immediately
    class MockClock:
        def __init__(self):
            self.time = 0.0

        def __call__(self):
            return self.time

    mock_clock = MockClock()
    stt._clock = mock_clock

    # Mock sleep to yield to event loop without waiting
    async def mock_sleep(delay):
        await asyncio.sleep(0)

    stt._sleep = mock_sleep
    stt._last_used = 0.0

    config.STT_IDLE_TTL = 300

    # Start watchdog
    task = asyncio.create_task(stt._idle_watchdog())

    # Give the watchdog a chance to run once
    await asyncio.sleep(0)

    # Model should still be loaded as time < TTL
    assert stt.is_model_loaded() is True
    assert len(spy_gc_collect) == 0

    # Fast-forward time past TTL
    mock_clock.time = 301.0

    # Yield to watchdog task to process the timeout
    # It should finish and exit
    await task

    assert stt.is_model_loaded() is False
    assert len(spy_gc_collect) == 1

    # Restore seams
    stt._clock = time.monotonic
    stt._sleep = asyncio.sleep
