# Antigravity Telemote (`agy-telemote`)

[![CI](https://github.com/satriyabajuhitam/agy-telemote/actions/workflows/ci.yml/badge.svg)](https://github.com/satriyabajuhitam/agy-telemote/actions/workflows/ci.yml)
[![Python Version](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Native Telegram Remote Gateway bridging Google Antigravity AI Agent to Telegram DM via Telegram Forum Topics (Bot API 9.x).

---

## ⚡ Key Highlights / Fitur Utama

1. **Zero External AI Keys (Native Subprocess Streaming)**
   - Operates directly through the system-native `agy` CLI using `stream-json` execution.
   - 100% Single-Project Mode: Dedicated to a target project directory (`PROJECT_DIR`) with automatic Antigravity Project ID caching.
   - Complete process isolation with Linux `PR_SET_PDEATHSIG` process group tracking.

2. **Telegram DM Forum Topics (Threaded Project Sessions)**
   - Uses Telegram private forum mode (*1-on-1 private chat with forum topics enabled*).
   - Each forum topic represents an independent conversation thread / task for the project with isolated conversation context and trajectory history.
   - Built-in session lifecycle: create new project threads on the fly via `/new [title]` or Telegram's native "New Topic" button; deleting a topic cleans server-side trajectory logs.

3. **Headless Turn Runner Engine & Live Action Streaming**
   - Decoupled turn execution architecture (`TurnRunner`) managing stream decoding, heartbeats, and session persistence behind a transport-agnostic `ProgressSink` protocol.
   - Live status bubble updates (`⚙️ Running: action_name...`) with automated 0.8s interval debouncing to strictly prevent Telegram Flood Control limits.
   - Periodic typing heartbeat every 4.0s keeping Telegram active during multi-minute CLI tool calls.
   - Instant visual feedback: Telegram message reactions set to `⚡` on arrival and `✅` upon turn completion.

4. **Progressive Milestone Streaming & Artifact Auto-Delivery**
   - Progressive milestone streaming: discrete sub-goal completions are delivered immediately during long-running tasks, with automatic deduplication against final response text.
   - Deliverable artifacts (Markdown plans, Python scripts, diffs, images) are automatically detected and uploaded as native Telegram document attachments.
   - User uploads (photos & documents) are saved directly into the project's `.gateway/uploads/` directory with automated `.gitignore` safeguards.

5. **Consolidated Markdown Delivery & Auto-Repair Tag Balancing**
   - Block-aware message chunking (`split_markdown_chunks`) splits responses cleanly across paragraph (`\n\n`) and code fence boundaries without exceeding Telegram's 4096-character limit.
   - Built-in HTML tag auto-repair (`repair_telegram_html`) prevents Telegram parse errors by strictly balancing unclosed formatting tags (`<pre>`, `<code>`, `<b>`, `<i>`).
   - Automatic plain-text fallback gracefully recovers if Telegram API rejects formatted HTML payloads.

6. **Production Concurrency, Network Resilience & STT Management**
   - Per-topic FIFO queue prevents overlapping agent prompts.
   - Global concurrency semaphore (`MAX_CONCURRENT_AGENTS = 2`) shields VPS CPU/RAM from starvation.
   - Hardened Telegram HTTP transport via `HTTPXRequest` with automated connection pooling, 20s timeouts, and 3x retries against network jitter.
   - Integrated `faster-whisper` voice-note transcription with automatic memory watchdog that releases model weights after 20 minutes of idle time.

7. **Flexible Deployment**
   - Systemd user service (`install.sh`), standard Docker / Docker Compose, or manual virtualenv execution.

---

## 🚀 Quick Start & Installation

### Prerequisites
- Linux / macOS / WSL with Python **3.10+** (Python 3.12 recommended).
- Installed **Google Antigravity CLI (`agy`)**.
- Telegram Bot Token obtained from [@BotFather](https://t.me/BotFather).
- Optional: `ffmpeg` for voice-note audio transcription.

---

### Option A: Multi-Agent Fleet Architecture (Recommended)

Antigravity Telemote supports running a fleet of multiple autonomous agents on a single server, each bound to a specific Target Project.

1. **Clone the repository & setup environment:**
   ```bash
   git clone https://github.com/satriyabajuhitam/agy-telemote.git agy-telemote
   cd agy-telemote
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Provision a new agent using `manage.py`:**
   ```bash
   ./manage.py new my-agent-slug
   ```
   Follow the prompts to configure the bot token, target project directory, and allowed users.
   This provisions the environment and starts the systemd template service (`agy-telemote@my-agent-slug`).

3. **Lifecycle Commands (`manage.py`):**
   - `./manage.py list` - List all provisioned agents and their status
   - `./manage.py start <slug>` - Start an agent service
   - `./manage.py stop <slug>` - Stop an agent service
   - `./manage.py status <slug>` - Check service status
   - `./manage.py logs <slug>` - View agent logs via journalctl

**The `.gateway/` Encapsulated Directory:**
Every provisioned agent creates and owns a `.gateway/` directory inside its target project (`PROJECT_DIR/.gateway`). This folder securely stores:
- `state.db`: The isolated SQLite database for that specific agent.
- `uploads/`: Downloaded Telegram photos and documents.
An automatic `.gitignore` is generated inside `.gateway/` to prevent committing agent state or uploads to the project repository.

#### 💡 Example: Activating a Dedicated Agent Gateway (e.g. `researcher`)

To integrate and activate a dedicated agent for a specific Target Project (for instance, a `researcher` agent bound to `/srv/workspaces/deep-research`):

1. **Provision the Gateway Instance (`manage.py`):**
   Run `./manage.py` from your **`agy-telemote` repository directory** (do not `cd` into the target project; specify its absolute path via `--project-dir`):
   ```bash
   cd /path/to/agy-telemote
   ./manage.py new researcher \
     --token "123456789:ABCdefGHIjklMNOpqrsTUVwxyz" \
     --project-dir "/srv/workspaces/deep-research" \
     --allowed-users "12345678" \
     --model "pro"
   ```
   *(Or run `./manage.py new researcher` interactively to input values step-by-step)*

   This command performs the complete setup:
   - Creates the isolated configuration file at `environments/researcher.env`.
   - Initializes the `.gateway/` directory (`state.db`, `uploads/`, and `.gitignore`) inside the Target Project directory (`/srv/workspaces/deep-research/.gateway`).
   - Automatically enables and starts the systemd user service (`agy-telemote@researcher`).

2. **Verify Service & Fleet Status:**
   ```bash
   # Check service state and Target Project path across your agent fleet
   ./manage.py list

   # Check unit status or stream live logs
   ./manage.py status researcher
   ./manage.py logs researcher
   ```

3. **Activate & Interact in Telegram:**
   - Open Telegram and message the bot dedicated to `researcher`.
   - Send `/start` to verify the connection and confirm the active Target Project path.
   - Create a dedicated Topic (e.g., via `/new Market Analysis` or Telegram's native "New Topic" button).
   - Send prompts directly in the topic. The Subprocess Runner executes turns strictly within `/srv/workspaces/deep-research`, with isolated Sessions and trajectories per topic.

*(For manual execution without systemd, launch directly with: `python -m src.bot --env environments/researcher.env`)*

---

### Option B: Docker Compose

1. **Copy configuration & initialize database file:**
   ```bash
   cp .env.example .env
   nano .env
   # Ensure TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_USERS, and PROJECT_DIR are set
   touch gateway.db
   ```

2. **Launch container:**
   ```bash
   docker compose up -d --build
   ```

3. **View logs:**
   ```bash
   docker compose logs -f
   ```

---

### Option C: Manual Virtualenv Run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env credentials and PROJECT_DIR
python -m src.bot
```

---

## ⚙️ Configuration Reference (`.env`)

| Variable | Default | Description |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | *Required* | Telegram Bot API token from `@BotFather`. |
| `TELEGRAM_ALLOWED_USERS` | *Required* | Comma-separated allowed Telegram user IDs (fail-closed security). |
| `PROJECT_DIR` | `~/agy-workspaces/default` | Target project workspace root directory locked for all agent tasks and sessions. |
| `DEFAULT_MODEL` | `flash` | Default model tier (`flash_lite`, `flash`, `pro`). |
| `ENABLE_VOICE` | `True` | Toggle Voice Transcriber on (`True`) or off (`False`). |
| `WHISPER_MODEL` | `base` | Voice Transcriber model size (`tiny`, `base`, `small`, `medium`). |
| `STT_IDLE_TTL` | `300` | STT idle timeout (watchdog) in seconds before unloading from RAM (defaults to 300s). |
| `LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

---

## 📜 Available Telegram Commands

### ⚙️ Gateway & Session Management
- `/start`: Display bot welcome status, active project details, and quick links.
- `/help`: Detailed operational guide and usage instructions.
- `/new [title]`: Start a new conversation thread/topic dedicated to the project (defaults to `<project_name> (New Session)`).
- `/model`: Select model tier (`flash_lite`, `flash`, `pro`) via interactive buttons.
- `/clear`: Clear conversation context history for the active topic.
- `/stop`: Cancel currently active agent task or flush topic queue.
- `/status`: Comprehensive live dashboard monitoring:
  - **Project & Workspace**: Project folder name, absolute `PROJECT_DIR` path, and resolved Antigravity Project ID.
  - **Session & AI Model**: Thread ID/label, active topic model & CLI-mapped model, Conversation ID, and last synced step index.
  - **Server Resources & STT**: CPU usage (%), RAM usage (MB / %), free disk space (GB), active & queued background tasks, and Whisper STT memory state (`Loaded (active in RAM)` / `Idle (unloaded)`).
- `/delete`: Delete the current topic and permanently purge server-side session memory.

> **💡 Note on Legacy Commands:**
> In 100% Single-Project Mode, multi-workspace routing commands (`/create`, `/bind`, `/list`) are deprecated and removed from the command menu. If typed, they provide friendly guidance redirecting to `PROJECT_DIR` configuration and `/status`.

### 🧠 Antigravity Slash Commands
- `/goal`: Autonomous long-running execution mode.
- `/schedule`: Schedule background jobs or create reminders.
- `/plan`: Deep analysis, research, and Markdown plan generation before coding.
- `/boost`: Strict reasoning and multi-perspective verification.
- `/grill-me`: Interactive user interview to refine requirements.
- `/browser`: Internet search and web documentation retrieval.
- `/teamwork-preview`: Multi-subagent parallel orchestration.
- `/learn`: Record and persist project-specific conventions.

---

## 🧵 How Forum Topics Function in Single-Project Mode

Under 100% Single-Project Mode, the gateway anchors entirely to `PROJECT_DIR`. Telegram forum topics provide thread-level separation for tasks and discussions within that single codebase:
- **Zero Configuration per Topic:** Every topic created (via `/new [title]` or Telegram's native "New Topic" button) is immediately bound to `PROJECT_DIR`.
- **Isolated Conversation History:** Each topic maintains its own Antigravity conversation trajectory, context, and model settings.
- **Unified Workspace Files:** All topics operate on the exact same project directory, ensuring changes made in one session are directly visible to other threads.
- **Centralized Uploads:** Documents and photos sent in any topic are placed in `PROJECT_DIR/.gateway/uploads/`, safely shielded by an auto-generated `.gitignore`.

---

## 🧪 Testing & Contributing

Run the automated test suite and linter:
```bash
.venv/bin/pytest
.venv/bin/ruff check src tests
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for full developer onboarding guidelines and [DECISIONS.md](DECISIONS.md) for architectural records.

---

## 📄 License
This project is licensed under the [MIT License](LICENSE).
