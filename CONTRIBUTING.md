# Contributing to `agy-telemote`

Welcome! This guide helps developers set up, run, test, and contribute to Antigravity Telemote.

---

## 🛠️ Development Setup

### 1. Prerequisites
- **Python 3.10+** (Python 3.12 recommended)
- **Git**
- **FFmpeg** (optional, required if testing local voice transcription)
- **Google Antigravity CLI (`agy`)** installed on the local system or available in PATH.

### 2. Clone & Virtual Environment
```bash
git clone https://github.com/satriyabajuhitam/agy-telemote.git agy-telemote
cd agy-telemote

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
pip install -e ".[dev]"
```

### 3. Configure Environment
Copy `.env.example` to `.env`:
```bash
cp .env.example .env
chmod 600 .env
```
Edit `.env` and configure:
- `TELEGRAM_BOT_TOKEN`: Token obtained from [@BotFather](https://t.me/BotFather).
- `TELEGRAM_ALLOWED_USERS`: Your Telegram numeric User ID.
- `PROJECT_DIR`: Path to the targeted project workspace directory.

---

## 🧪 Testing & Code Quality

### Running Tests
Execute the full test suite with `pytest`:
```bash
pytest -v
```

### Linting & Code Style
We use **Ruff** for fast linting:
```bash
ruff check src tests
```
To auto-fix common lint warnings:
```bash
ruff check --fix src tests
```

---

## 📂 Architecture Overview

- **`manage.py`**: CLI tool for agent provisioning and fleet lifecycle management (`new`, `list`, `start`, `stop`).
- **`src/bot.py`**: Telegram Bot daemon entrypoint. Configures `ApplicationBuilder`, adds command/message handlers, and runs polling.
- **`src/identity.py`**: Passive agent identity parser and `.gateway` persona resolver.
- **`src/handlers/messages.py`**: Handles incoming text, audio, images, documents, and interactive feedback.
- **`src/handlers/commands.py`**: Handles `/start`, `/help`, `/new`, `/model`, `/clear`, `/stop`, `/status`, and legacy command stubs.
- **`src/agentapi.py`**: Spawns isolated `agy` CLI subprocesses, streams outputs (`stream-json`), captures tool events, and manages conversation storage.
- **`src/tasks.py`**: FIFO task queue per forum topic and global concurrency limiter (semaphore).
- **`src/stt.py`**: Local voice transcription using `faster-whisper` with automatic memory unloading.
- **`src/db.py`**: SQLite database interactions with automated schema migrations.

---

## 🚀 Running Locally

Direct execution:
```bash
source .venv/bin/activate
python -m src.bot
```

Or run via Docker:
```bash
docker compose up -d
```
