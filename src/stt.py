import gc
import time
import asyncio
from pathlib import Path
from typing import Optional
from . import config

_model_instance = None
_model_lock = asyncio.Lock()
_last_used: float = 0.0
_unload_task: Optional[asyncio.Task] = None

# Testing seams
_clock = time.monotonic
_sleep = asyncio.sleep

def is_model_loaded() -> bool:
    """Returns True if the Voice Transcriber Whisper model is currently loaded in memory."""
    return _model_instance is not None


def _load_model():
    global _model_instance
    if not config.ENABLE_VOICE:
        raise RuntimeError("Voice Transcriber is disabled (ENABLE_VOICE=false)")
    if _model_instance is None:
        from faster_whisper import WhisperModel
        config.logger.info(
            "Loading faster-whisper model: %s (%s, %s)",
            config.WHISPER_MODEL, config.WHISPER_DEVICE, config.WHISPER_COMPUTE_TYPE
        )
        _model_instance = WhisperModel(
            config.WHISPER_MODEL,
            device=config.WHISPER_DEVICE,
            compute_type=config.WHISPER_COMPUTE_TYPE
        )
    return _model_instance


def _unload_model() -> None:
    global _model_instance
    if _model_instance is not None:
        config.logger.info("Unloading Voice Transcriber Whisper model after idle timeout (%ds)", config.STT_IDLE_TTL)
        del _model_instance
        _model_instance = None
        gc.collect()


async def _idle_watchdog() -> None:
    """Background coroutine that unloads the model after STT_IDLE_TTL seconds of inactivity."""
    global _last_used
    while True:
        await _sleep(60)  # check every minute
        if _model_instance is not None and (_clock() - _last_used) > config.STT_IDLE_TTL:
            async with _model_lock:
                # Double-check after acquiring lock
                if _model_instance is not None and (_clock() - _last_used) > config.STT_IDLE_TTL:
                    _unload_model()
                    return  # Watchdog exits; will be restarted on next transcription


def _transcribe_file(audio_path: str, language: Optional[str] = None) -> str:
    model = _load_model()
    segments, info = model.transcribe(audio_path, beam_size=5, language=language)
    text = " ".join([segment.text for segment in segments]).strip()
    return text


async def transcribe_audio(audio_path: str | Path, language: Optional[str] = None) -> str:
    """Transcribes an audio file asynchronously using local faster-whisper."""
    global _last_used, _unload_task

    async with _model_lock:
        _last_used = time.monotonic()
        result = await asyncio.to_thread(_transcribe_file, str(audio_path), language)
        _last_used = time.monotonic()

        # Start idle watchdog if not running
        if _unload_task is None or _unload_task.done():
            _unload_task = asyncio.create_task(_idle_watchdog())

        return result
