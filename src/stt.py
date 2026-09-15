import asyncio
from pathlib import Path
from typing import Optional
from faster_whisper import WhisperModel
from . import config

_model_instance: Optional[WhisperModel] = None
_model_lock = asyncio.Lock()

def _load_model() -> WhisperModel:
    global _model_instance
    if _model_instance is None:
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

def _transcribe_file(audio_path: str, language: Optional[str] = None) -> str:
    model = _load_model()
    segments, info = model.transcribe(audio_path, beam_size=5, language=language)
    text = " ".join([segment.text for segment in segments]).strip()
    return text

async def transcribe_audio(audio_path: str | Path, language: Optional[str] = None) -> str:
    """
    Transcribes an audio file asynchronously using local faster-whisper.
    """
    async with _model_lock:
        path_str = str(audio_path)
        return await asyncio.to_thread(_transcribe_file, path_str, language)
