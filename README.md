# Antigravity Telegram Gateway (`tele-gateway`)

[![CI](https://github.com/satriyabajuhitam/agy-tele-gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/satriyabajuhitam/agy-tele-gateway/actions/workflows/ci.yml)
[![Python Version](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Native Telegram Remote Gateway bridging Google Antigravity AI Agent to Telegram DM via Telegram Forum Topics (Bot API 9.x).

---

## ⚡ Key Highlights / Fitur Utama

1. **Zero External AI Keys (Native Subprocess Streaming)**
   - Operates directly through the system-native `agy` CLI using `stream-json` execution.
   - Dynamic workspace project management: automatically maps workspace paths to Antigravity Project IDs in `~/.gemini/config/projects/`.
   - Complete process isolation with Linux `PR_SET_PDEATHSIG` process group tracking.

2. **Telegram DM Forum Topics (Multi-Thread Sessions)**
   - Uses Telegram private forum mode (*1-on-1 private chat with forum topics enabled*).
   - Each forum topic represents an independent workspace session with isolated conversation context.
   - Built-in session lifecycle: `/create` or `/bind` creates linked topics; topic deletion cleans server-side trajectory logs.

3. **Live Action Streaming & Artifact Auto-Delivery**
   - Real-time tool execution status updates in Telegram (`⏳ Agent is working... 🛠️ Executing: File edit`).
   - Automatically detects generated artifacts (Markdown plans, Python scripts, diffs) and sends them directly as Telegram document attachments.

4. **Production-Grade Concurrency & STT Memory Management**
   - Per-topic FIFO queue prevents overlapping agent prompts.
   - Global concurrency semaphore (`MAX_CONCURRENT_AGENTS = 2`) shields VPS CPU/RAM from starvation.
   - Integrated `faster-whisper` voice-note transcription with automatic memory watchdog that releases model weights after 20 minutes of idle time.

5. **Flexible Deployment**
   - Systemd user service (`install.sh`), standard Docker / Docker Compose, or manual virtualenv execution.

---

## 🚀 Quick Start & Installation

### Prerequisites
- Linux / macOS / WSL with Python **3.10+** (Python 3.12 recommended).
- Installed **Google Antigravity CLI (`agy`)**.
- Telegram Bot Token obtained from [@BotFather](https://t.me/BotFather).
- Optional: `ffmpeg` for voice-note audio transcription.

---

### Option A: Automatic Host Setup (Systemd / Linux VPS)

1. **Clone the repository:**
   ```bash
   git clone https://github.com/satriyabajuhitam/agy-tele-gateway.git tele-gateway
   cd tele-gateway
   ```

2. **Run Installer:**
   ```bash
   ./install.sh
   ```
   *Creates `.venv`, installs dependencies, and configures `systemd/agy-telegram.service`.*

3. **Configure `.env`:**
   ```bash
   nano .env
   # Set TELEGRAM_BOT_TOKEN="your_token"
   # Set TELEGRAM_ALLOWED_USERS="your_telegram_user_id"
   ```

4. **Start Service:**
   ```bash
   systemctl --user start agy-telegram
   systemctl --user status agy-telegram
   ```

---

### Option B: Docker Compose

1. **Copy configuration:**
   ```bash
   cp .env.example .env
   nano .env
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
# Edit .env credentials
python -m src.bot
```

---

## ⚙️ Configuration Reference (`.env`)

| Variable | Default | Description |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | *Required* | Telegram Bot API token from `@BotFather`. |
| `TELEGRAM_ALLOWED_USERS` | *Required* | Comma-separated allowed Telegram user IDs (fail-closed security). |
| `DEFAULT_WORKSPACE_ROOT` | `~/agy-workspaces` | Default root folder for `/create` and workspace binding. |
| `DEFAULT_MODEL` | `flash` | Default model tier (`flash_lite`, `flash`, `pro`). |
| `WHISPER_MODEL` | `base` | STT model size (`tiny`, `base`, `small`, `medium`). |
| `STT_IDLE_TTL` | `1200` | STT idle timeout in seconds before unloading from RAM. |
| `LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

---

## 📜 Available Telegram Commands

### ⚙️ Gateway & Session Management
- `/start`: Display bot welcome status and quick links.
- `/help`: Detailed operational guide and usage instructions.
- `/create`: Create a new project workspace directory and linked topic.
- `/new`: Start a new conversation thread inside current workspace.
- `/bind`: Bind a new Telegram topic to an existing workspace folder.
- `/delete`: Delete topic and prune server-side session memory.
- `/model`: Select model tier (`flash_lite`, `flash`, `pro`) via interactive buttons.
- `/clear`: Clear conversation context history for the active topic.
- `/stop`: Cancel currently active agent task or flush topic queue.
- `/list`: List all active workspace topics and bound directories.
- `/status`: Monitor VPS resources (CPU %, RAM %, active tasks).

### 🧠 Antigravity Slash Commands
- `/goal`: Autonomous long-running execution mode.
- `/plan`: Deep analysis, research, and Markdown plan generation before coding.
- `/boost`: Strict reasoning and multi-perspective verification.
- `/grill_me`: Interactive user interview to refine requirements.
- `/browser`: Internet search and web documentation retrieval.
- `/teamwork`: Multi-subagent parallel orchestration.
- `/learn`: Record and persist project-specific conventions.

---

## 🧪 Testing & Contributing

Run the automated test suite and linter:
```bash
pytest -v
ruff check src tests
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for full developer onboarding guidelines and [DECISIONS.md](DECISIONS.md) for architectural records.

---

## 📄 License
This project is licensed under the [MIT License](LICENSE).
