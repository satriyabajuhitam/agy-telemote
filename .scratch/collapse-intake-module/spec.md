Status: ready-for-agent

# Specification: Collapse Multi-Part Media & Voice Ingestion into an Intake Module

## Primary Sources & Context References

- **Architecture Review**: [architecture-review-20261009-192500.html#candidate-2](file:///srv/agy-workspaces/booster/agy-telemote/.scratch/architecture-review-20261009-192500.html)
- **Governing ADRs**:
  - [ADR-0003: Lock Gateway to Single-Project Mode](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0003-lock-gateway-to-single-project-mode.md)
  - [ADR-0004: Multi-Agent Isolation Architecture (Colocated State)](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0004-multi-agent-colocated-state-and-passive-soul-awareness.md)
  - [ADR-0006: Collapse Multi-Part Media & Voice Ingestion into an Intake Module](file:///srv/agy-workspaces/booster/agy-telemote/docs/adr/0006-collapse-multipart-media-and-voice-into-intake-module.md)
- **Domain Glossary**: [CONTEXT.md](file:///srv/agy-workspaces/booster/agy-telemote/CONTEXT.md) (`Gateway`, `Topic`, `Topic Queue`, `Voice Transcriber`, `Intake`, `Ingested Prompt`)

---

## Problem Statement

In `agy-telemote`, the Telegram message router ([src/handlers/messages.py](file:///srv/agy-workspaces/booster/agy-telemote/src/handlers/messages.py)) mixes top-level update routing with over 250 lines of complex media intake plumbing:
1. **Leaked Debouncing & Global State**: Global dictionaries (`_media_group_buffers`, `_media_group_tasks`) and fixed-window polling sleep loops (`for _ in range(10): await asyncio.sleep(0.6)`) manage Telegram media group (album) aggregation directly in the router module.
2. **Scattered Storage & Security Logic**: Manual path traversal checks (`is_relative_to`), `.gitignore` file initialization, filename collision deduplication (`_{file_id[:8]}`), and file downloading are implemented procedurally across multiple `if/elif` branches.
3. **Coupled Voice Transcriber Plumbing**: Audio file downloading, Voice Transcriber execution (`stt.transcribe_audio`), temporary file cleanup, and status message edits are intertwined directly with message routing.
4. **Router Bloat & Testing Friction**: The router bloats to over 537 lines. Testing album debouncing, voice notes, single attachments, or path traversal attacks currently requires instantiating mock Telegram `Application` infrastructure and database topics rather than asserting on clean ingestion inputs and outputs.

---

## Solution

Consolidate media group debouncing, upload storage security, single document/photo ingestion, and Voice Transcriber coordination behind a deep, isolated Intake module (`src/intake.py`) centered on `MessageIntake`.

The message router delegates ingestion via a single call: `await intake.handle_message(message, bot)`. Ingestion outcomes are yielded asynchronously to an `on_ingested(prompt: IngestedPrompt)` callback that enqueues the work into the Topic Queue. File storage invariants are strictly encapsulated inside an `UploadStorage` collaborator anchored at `PROJECT_DIR/.gateway/uploads/` per ADR-0003 and ADR-0004. Album debouncing uses a trailing-edge timer with active download tracking, supporting safe flush during Gateway shutdown (`await intake.shutdown(timeout=2.0)`).

---

## User Stories

1. As a Gateway operator, I want incoming text messages to be ingested immediately into an `IngestedPrompt` without debouncing delay, so that conversational turns begin promptly.
2. As a Gateway operator, I want `/grill_me` and `/teamwork` slash commands in text messages to be normalized to Antigravity CLI format (`/grill-me` and `/teamwork-preview`), so that agent slash commands trigger correctly regardless of Telegram bot command menu syntax.
3. As a user uploading a single photo with a caption, I want the photo to be downloaded to `PROJECT_DIR/.gateway/uploads/photo_<file_id>.jpg` and synthesized into a prompt indicating the photo path and caption, so that the agent can inspect the image.
4. As a user uploading a single document with a caption, I want the document to be saved with its sanitized filename under `PROJECT_DIR/.gateway/uploads/` and synthesized into a prompt, so that the agent has access to the uploaded document.
5. As a user uploading a document without a filename, I want the storage layer to assign a deterministic fallback name `doc_<file_id>.bin`, so that the file is stored safely without raising runtime errors.
6. As a security-conscious administrator, I want documents with path traversal payloads (e.g. `../../etc/passwd` or hidden null bytes) to be rejected with `PathTraversalError`, so that malicious filenames cannot escape `PROJECT_DIR/.gateway/uploads/`.
7. As a user uploading two documents with identical filenames, I want the second file to be safely deduplicated by appending `_{file_id[:8]}` to its stem, so that earlier files are never overwritten.
8. As a user sending an album of multiple photos and documents in Telegram, I want the Intake module to debounce the incoming updates over a 0.6s trailing-edge window, so that all media items are grouped into a single unified Turn prompt.
9. As a user sending an album with captions on multiple items, I want duplicate captions to be pruned and unique captions combined cleanly, so that the agent prompt contains clear instructions without repetitive noise.
10. As a Gateway operator, I want the album debouncer to track in-flight download coroutines and only trigger prompt synthesis when the debounce timer expires AND all downloads for that album complete, so that incomplete files are never forwarded to the agent.
11. As a Gateway operator, I want file downloads to enforce a bounded timeout (e.g. 30s) and catch network errors, so that if an individual download fails, Intake proceeds with successfully downloaded files and appends a warning note (`[Catatan: Gagal mengunduh {count} lampiran]`) to the prompt rather than stalling or discarding the album.
12. As a mobile Telegram user sending a voice note, I want the Intake module to download the voice note, transcribe it via the local Voice Transcriber (`faster-whisper`), and forward the transcribed text as the agent prompt.
13. As a voice note user, I want the bot to display a temporary listening status (`🎧 _Mendengarkan rekaman suaramu sebentar..._`) and edit it to a permanent transcription quote (`🗣️ "..."`), so that I can verify what Whisper heard even after the turn completes.
14. As a Gateway operator, I want voice note `.oga` audio files to be unlinked from disk in a `try...finally` block immediately after transcription, so that temporary audio files do not consume project disk space.
15. As an operator running an agent with `ENABLE_VOICE=false`, I want voice note uploads to be rejected with an informative reply message without downloading the audio or invoking the Voice Transcriber.
16. As a user whose voice note fails transcription due to a Voice Transcriber error, I want an error notification sent to the topic and the temporary audio file cleaned up, so that the topic does not stall silently.
17. As a Gateway operator shutting down the process (`on_shutdown`), I want `intake.shutdown(timeout=2.0)` to flush pending albums and finish active downloads, so that user uploads in-flight are not discarded on daemon restart.
18. As a Gateway operator whose shutdown grace period expires, I want active debouncing and download tasks cancelled cleanly and partial scratch files unlinked, so that no orphaned tasks or corrupt files persist.
19. As a test engineer, I want to instantiate `MessageIntake` with temporary directories, fast debounce timers, and in-memory callbacks, so that album debouncing, security guards, and voice notes can be tested deterministically in sub-second test runs without running a Telegram bot.


---

## Implementation Decisions

### Target Directory & Module Layout

```
src/
├── intake.py              # NEW: Deep Intake module (MessageIntake, UploadStorage, AlbumDebouncer, IngestedPrompt)
├── handlers/
│   ├── messages.py        # SLIMMED: Thin Telegram update adapter delegating to MessageIntake
│   ├── commands.py        # Unchanged: Bot slash command handlers
│   └── topics.py          # Unchanged: Forum topic management handlers
├── bot.py                 # UPDATED: Wire MessageIntake lifecycle and shutdown hook
└── stt.py                 # Unchanged: Voice Transcriber engine
tests/
├── test_intake.py         # NEW: Exhaustive headless unit test suite for MessageIntake
└── test_messages.py       # SLIMMED: High-level router integration tests
```

### Interfaces & Public Contracts

#### 1. `IngestedPrompt` Dataclass (`src/intake.py`)

```python
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

@dataclass(frozen=True)
class IngestedPrompt:
    """Immutable prompt payload yielded by MessageIntake for Topic Queue enqueuing."""
    chat_id: int
    thread_id: int
    user_message_id: Optional[int]
    prompt: str
    files: tuple[Path, ...]
    status_msg_id: Optional[int] = None
```

#### 2. `PathTraversalError` Exception (`src/intake.py`)

```python
class PathTraversalError(ValueError):
    """Raised when an uploaded file path attempts to escape uploads_dir."""
```

#### 3. `UploadStorage` Collaborator (`src/intake.py`)

```python
class UploadStorage:
    """Manages file persistence, collision deduplication, and traversal safety under uploads_dir."""

    def __init__(self, uploads_dir: Path) -> None:
        self.uploads_dir = uploads_dir.resolve()
        self._ensure_storage_dir()

    def _ensure_storage_dir(self) -> None:
        """Ensures uploads directory and automated .gitignore exist."""
        ...

    def resolve_safe_path(self, raw_filename: Optional[str], file_id: str, existing_in_batch: set[Path] = set()) -> Path:
        """
        Validates path traversal safety and deduplicates filename collisions.
        Raises PathTraversalError if the path escapes uploads_dir.
        """
        ...

    def get_photo_path(self, file_id: str) -> Path:
        """Returns deterministic path for photos: uploads_dir / f"photo_{file_id}.jpg"."""
        ...

    def get_voice_path(self, file_id: str) -> Path:
        """Returns deterministic path for temporary voice notes: uploads_dir / f"voice_{file_id}.oga"."""
        ...
```

#### 4. `MessageIntake` Class (`src/intake.py`)

```python
class MessageIntake:
    """Deep module consolidating media group debouncing, file safety, voice transcription, and prompt intake."""

    def __init__(
        self,
        uploads_dir: Path,
        on_ingested: Callable[[IngestedPrompt], Awaitable[None]],
        transcriber: Optional[Callable[[Path], Awaitable[str]]] = None,
        debounce_window: float = 0.6,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        ...

    async def handle_message(self, message: Any, bot: Any) -> None:
        """
        Main entry point for incoming Telegram messages.
        Processes text, single documents/photos, voice notes, and media groups.
        Dispatches completed IngestedPrompt to on_ingested.
        """
        ...

    async def shutdown(self, timeout: float = 2.0) -> None:
        """
        Gracefully flushes in-flight album debouncing and awaits downloads within timeout.
        Cancels straggling tasks and unlinks partial files if timeout expires.
        """
        ...
```

### Architectural Invariants & Prohibitions (What NOT to do)

1. **NO Global State Dictionaries in Router**: `_media_group_buffers` and `_media_group_tasks` MUST NOT exist as module-level globals in `src/handlers/messages.py`. All buffering state belongs strictly inside `MessageIntake` (or its private `AlbumDebouncer` helper).
2. **NO Fixed-Window Sleep-Polling Loops**: Replace `for _ in range(10): await asyncio.sleep(0.6)` with a trailing-edge timer reset (`debounce_window`) combined with `asyncio.gather` on tracked download tasks.
3. **NO Uploads Outside `PROJECT_DIR/.gateway/uploads/`**: Every document, photo, and temporary audio file MUST resolve within `uploads_dir`. Any path that does not satisfy `test_path.is_relative_to(uploads_dir)` MUST be blocked before downloading.
4. **NO Silent Overwrites**: When an uploaded filename already exists on disk or in the current album batch, append `_{file_id[:8]}` (with an incremental numeric suffix fallback if needed).
5. **NO Uncleaned Voice Files**: Voice note `.oga` files MUST be deleted in a `try...finally` block immediately following transcription, whether transcription succeeded or failed.
6. **NO Deletion of Voice Transcription Previews**: The `🗣️ "{transcribed_text}"` status message MUST remain permanent in the Telegram topic. The ephemeral Turn progress bubble managed by `TelegramProgressSink` must be distinct or decoupled so that completing a turn does not delete the user's transcription record.
7. **NO Subprocess Runner or Database Coupling**: `src/intake.py` MUST NOT import `src/turn_runner.py` or `src/db.py`. Topic registration and Turn execution belong to the router and Topic Queue, leaving Intake purely focused on ingestion.
8. **NO Live Telegram Bot in Unit Tests**: `tests/test_intake.py` MUST NOT start a live Telegram `Application` or connect to the network. It must exercise `MessageIntake` through mock messages and constructor dependency injection.
9. **Synchronous Album Registration**: `MessageIntake` MUST initialize and register a new `_MediaGroupBuffer` in the tracking dictionary synchronously upon receiving the first item of a `media_group_id` before any `await` expressions, preventing race conditions where concurrent updates split a single album into multiple buffers.
10. **Safe Presentation Decoupling**: Voice listening status and transcription quote editing in `MessageIntake` MUST be implemented as best-effort operations (safely checking method callability), ensuring headless unit tests can execute with minimal mock message objects without constructing complex Telegram reply trees.

### Data Models & Storage Schemas

#### Album Buffer State (`AlbumDebouncer`)

```python
@dataclass
class _MediaGroupBuffer:
    chat_id: int
    thread_id: int
    user_message_id: int
    bot: Any
    files: list[Path] = field(default_factory=list)
    captions: list[str] = field(default_factory=list)
    download_tasks: list[asyncio.Task] = field(default_factory=list)
    timer_task: Optional[asyncio.Task] = None
    created_at: float = field(default_factory=time.monotonic)
```

#### Upload Directory Structure

```
PROJECT_DIR/
└── .gateway/
    ├── state.db          # Topic and Session SQLite database
    └── uploads/          # Managed by UploadStorage
        ├── .gitignore    # Invariant: Contains "*\n!.gitignore\n"
        ├── photo_101.jpg
        ├── doc_readme.txt
        └── doc_readme_8f1a2b3c.txt  # Deduplicated collision
```

### Security & Validation Rules

1. **Path Traversal Shield**:
   - Strip directory separators and extract basename via `Path(raw_filename).name`.
   - Resolve absolute candidate path: `candidate = (uploads_dir / safe_name).resolve()`.
   - Assert `candidate.is_relative_to(uploads_dir)`. If false, raise `PathTraversalError`.
2. **Automated `.gitignore` Protection**:
   - `UploadStorage._ensure_storage_dir()` creates `.gateway/uploads/.gitignore` containing `*\n!.gitignore\n` whenever the directory is initialized, ensuring user files are never inadvertently tracked in the project's git repository.
3. **Voice Transcriber Guard**:
   - Verify `config.ENABLE_VOICE` before downloading voice audio. If disabled, reply with `"⚠️ Fitur Voice Note dinonaktifkan..."` without allocating audio buffers or calling Whisper.
4. **Extreme Inputs & Buffer Boundaries**:
   - `UploadStorage` MUST reject or prune empty (0-byte) files.
   - `AlbumDebouncer` MUST enforce a maximum album size limit (10 items per `media_group_id`), ignoring or rejecting subsequent items to prevent unbounded memory consumption and prompt bloat.


---

## Testing Decisions

### The Seam

All ingestion capabilities are tested at the **`MessageIntake` public interface**:
- `await intake.handle_message(mock_message, mock_bot)`
- `await intake.shutdown(timeout=...)`

Testing at this seam verifies debouncing, download completion, collision renaming, path traversal blocking, and voice note transcription end-to-end without coupling to Telegram polling or SQLite database tables.

### Modules Under Test

1. **`src/intake.py`**:
   - `UploadStorage`: Path traversal attacks, collisions, `.gitignore` creation.
   - `MessageIntake`: Text prompt normalization, photo/document ingestion, album debouncing, voice transcription, shutdown flushing.
2. **`src/handlers/messages.py`**:
   - Slimmed message router integration verifying delegation to `intake.handle_message` and `task_registry.enqueue`.

### Behavioral Invariants

1. **Album Debounce Invariant**: Sending $N$ photo updates with identical `media_group_id` within the debounce window results in exactly **one** `IngestedPrompt` containing $N$ file paths.
2. **Download Synchronization Invariant**: In an album where download 1 takes 50ms and download 2 takes 200ms, prompt synthesis occurs only after **both** downloads finish.
3. **Traversal Blocking Invariant**: Passing `file_name="../../secret.txt"` triggers `PathTraversalError`, sends an alert reply, and writes **zero** files to disk.
4. **Collision Deduplication Invariant**: Uploading two files named `plan.md` yields `plan.md` and `plan_<file_id[:8]>.md`.
5. **Voice Cleanup Invariant**: Voice transcription completes, yields prompt, and guarantees `voice_path.exists() is False` immediately afterwards.
6. **Shutdown Grace Invariant**: Calling `shutdown(timeout=2.0)` while an album download is in-flight allows the download to complete and dispatches the buffered prompt before returning.
7. **Partial Album Resilience Invariant**: If 1 of 3 file downloads in an album fails with a network error or timeout, Intake yields an `IngestedPrompt` with the 2 successful files and an error annotation in the prompt text.


### Prior Art

- `tests/test_messages.py`: Historical router integration tests.
- `tests/test_turn_runner.py`: Pattern for headless dependency injection using `InMemoryProgressSink` and mock process factories.

---

## Out of Scope

- **Presentation & Outbound Delivery**: HTML chunking, Telegram rate-limit backoff (`RetryAfter`), and live progress editing (Candidate 3).
- **Concurrency Semaphore Management**: Topic Queue worker pool concurrency and semaphore release (Candidate 4).
- **Dynamic Multi-Project Directory Switching**: Dynamic workspace binding was eliminated in ADR-0003; all uploads anchor to `PROJECT_DIR`.
- **In-Memory Audio Streaming**: Direct memory buffer streaming to `faster-whisper` without temporary disk files is deferred because Whisper's CLI/C++ bindings natively require a filesystem path.

---

## Further Notes

- After this specification is reviewed and approved, transition to `/to-tickets` to generate atomic implementation tickets.
- The user may optionally invoke `/spec-review` to stress-test this specification against secondary edge cases before ticket generation.
