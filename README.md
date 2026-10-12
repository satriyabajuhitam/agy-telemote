# Antigravity Telemote (`agy-telemote`)

[![CI](https://github.com/satriyabajuhitam/agy-telemote/actions/workflows/ci.yml/badge.svg)](https://github.com/satriyabajuhitam/agy-telemote/actions/workflows/ci.yml)
[![Python Version](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Native Telegram Remote Gateway bridging Google Antigravity AI Agent to Telegram DM and Supergroups via Telegram Forum Topics (Bot API 9.x).

---

## 📑 Table of Contents

- [⚡ Key Highlights](#-key-highlights)
- [🚀 Quick Start & Installation](#-quick-start--installation)
  - [Step 0: Prerequisites & Credentials](#step-0-prerequisites--credentials)
  - [Tier 1 (Beginner): Direct Run](#tier-1-beginner-direct-run)
  - [Tier 2 (VPS Standalone): Automated Linux Background Service](#tier-2-vps-standalone-automated-linux-background-service)
  - [Tier 3 (Advanced): Multi-Agent Fleet Coordinator](#tier-3-advanced-multi-agent-fleet-coordinator)
  - [Docker Compose (Container Deployment)](#docker-compose-container-deployment)
- [🧵 Dual-Interface Paradigm: 1-on-1 DM vs. Supergroup Topics](#-dual-interface-paradigm-1-on-1-dm-vs-supergroup-topics)
- [⚙️ Configuration Reference (`.env`)](#️-configuration-reference-env)
- [📜 Available Telegram Commands](#-available-telegram-commands)
- [🧵 How Forum Topics Function in Single-Project Mode](#-how-forum-topics-function-in-single-project-mode)
- [🛑 Stopping, Disabling & Uninstalling (Teardown)](#-stopping-disabling--uninstalling-teardown)
- [🔧 Troubleshooting & FAQ](#-troubleshooting--faq)
- [🧪 Testing & Contributing](#-testing--contributing)
- [📄 License](#-license)

---

## ⚡ Key Highlights

1. **Zero External AI Keys (Native Subprocess Streaming)**
   - Operates directly through the system-native `agy` CLI using `stream-json` execution.
   - 100% Single-Project Mode: Dedicated to a Target Project directory (`PROJECT_DIR`) with automatic Antigravity Project ID caching.
   - Complete process isolation with Linux `PR_SET_PDEATHSIG` process group tracking.

2. **Dual-Interface Forum Topics (Threaded Project Sessions)**
   - Supports Threaded 1-on-1 Private DMs (native topics via `@BotFather`), Flat 1-on-1 DMs (single continuous Session fallback), and Supergroups with Topics (multi-topic parallel Sessions).
   - Each Topic represents an independent task thread for the Target Project with isolated Session context and trajectory history.
   - Built-in session lifecycle: start fresh Sessions or create new Topics via `/new [title]`; deleting a Topic permanently purges Session memory from the State Database.

3. **Headless Turn Runner Engine & Live Action Streaming**
   - Decoupled turn execution architecture (`TurnRunner`) managing stream decoding, heartbeats, and session persistence behind a transport-agnostic `ProgressSink` protocol.
   - Live status bubble updates (`⚙️ Running: action_name...`) with automated 0.8s interval debouncing to strictly prevent Telegram Flood Control limits.
   - Periodic typing heartbeat every 4.0s keeping Telegram active during multi-minute CLI tool calls.
   - Instant visual feedback: Telegram message reactions set to `⚡` on arrival and `✅` upon turn completion.

4. **Progressive Milestone Streaming & Artifact Auto-Delivery**
   - Progressive milestone streaming: discrete sub-goal completions are delivered immediately during long-running tasks, with automatic deduplication against final response text.
   - Deliverable Artifacts (Markdown plans, Python scripts, diffs, images) are automatically detected and uploaded as native Telegram document attachments.
   - User uploads (photos & documents) are saved directly into the Target Project's `.gateway/uploads/` directory with automated `.gitignore` safeguards.

5. **Consolidated Markdown Delivery & Auto-Repair Tag Balancing**
   - Block-aware message chunking (`split_markdown_chunks`) splits responses cleanly across paragraph (`\n\n`) and code fence boundaries without exceeding Telegram's 4096-character limit.
   - Built-in HTML tag auto-repair (`repair_telegram_html`) prevents Telegram parse errors by strictly balancing unclosed formatting tags (`<pre>`, `<code>`, `<b>`, `<i>`).
   - Automatic plain-text fallback gracefully recovers if Telegram API rejects formatted HTML payloads.

6. **Production Concurrency, Network Resilience & Voice Transcriber Watchdog**
   - Per-topic FIFO Topic Queue prevents overlapping agent prompts.
   - Global concurrency semaphore (`MAX_CONCURRENT_AGENTS = 2`) shields host CPU/RAM from starvation.
   - Hardened Telegram HTTP transport via `HTTPXRequest` with automated connection pooling, 20s timeouts, and 3x retries against network jitter.
   - Integrated `faster-whisper` Voice Transcriber with automatic memory watchdog that releases model weights after 300 seconds (5 minutes) of idle time.

7. **Flexible Deployment**
   - Direct Run (`python -m src.bot`), automated Linux background service (`install.sh`), multi-agent fleet coordinator (`manage.py`), or Docker Compose.

---

## 🚀 Quick Start & Installation

### Step 0: Prerequisites & Credentials

Before launching the Gateway, obtain your credentials and verify host requirements:

1. **Telegram Bot Token from [@BotFather](https://t.me/BotFather):**
   - Open Telegram and message [@BotFather](https://t.me/BotFather).
   - Send `/newbot` and follow the prompts to choose a bot name and username (must end in `bot`).
   - Copy the HTTP API token (format: `123456789:ABCdefGHIjklMNOpqrsTUVwxyz`).

2. **Numeric Telegram User ID from [@userinfobot](https://t.me/userinfobot):**
   - Open Telegram and message [@userinfobot](https://t.me/userinfobot).
   - Send `/start` to retrieve your numeric user ID (e.g., `123456789`).
   > [!IMPORTANT]
   > **Do NOT enter your @username** (e.g., `@johndoe`). The Gateway enforces strict fail-closed security and requires numeric IDs (or negative numeric IDs for Supergroups). Entering an `@username` will cause the Gateway to silently drop all incoming messages!

3. **Google Antigravity CLI (`agy`):**
   - Ensure the Google Antigravity CLI executable is installed and available in your shell:
     ```bash
     agy --version
     ```
   - If `agy` is installed in a non-standard path (e.g., `~/.local/bin/agy`), configure its path in `.env` via `AGY_BIN`.

4. **System Dependencies & Optional Voice Support:**
   - **Python:** Python 3.10 or newer (Python 3.12 recommended).
   - **Voice Notes (Optional):** Requires `ffmpeg` on the host system:
     - Ubuntu / Debian: `sudo apt update && sudo apt install -y ffmpeg`
     - macOS: `brew install ffmpeg`
     - Install optional voice dependencies: `pip install -e ".[voice]"`

---

### Tier 1 (Beginner): Direct Run

The recommended first step for beginners. Runs the Gateway directly in your terminal with real-time interactive logs so you can verify connectivity instantly:

1. **Clone the repository & create a virtual environment:**
   ```bash
   git clone https://github.com/satriyabajuhitam/agy-telemote.git agy-telemote
   cd agy-telemote
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e .
   ```
   *(For voice-note transcription, run `pip install -e ".[voice]"` instead)*

2. **Configure environment settings:**
   ```bash
   cp .env.example .env
   nano .env
   ```
   Configure the three core variables:
   ```dotenv
   TELEGRAM_BOT_TOKEN="your_bot_token_here"
   TELEGRAM_ALLOWED_USERS="your_numeric_id_here"
   PROJECT_DIR="/path/to/your/target/project"
   ```

3. **Start the Gateway:**
   ```bash
   python -m src.bot
   ```
   You will see startup and database initialization logs directly in the terminal. Open Telegram, send `/start` to your bot, and begin interacting!

---

### Tier 2 (VPS Standalone): Automated Linux Background Service

For unattended VPS deployments where the Gateway should run continuously in the background under `systemd`:

1. **Run the automated installer:**
   ```bash
   git clone https://github.com/satriyabajuhitam/agy-telemote.git agy-telemote
   cd agy-telemote
   ./install.sh
   ```
   The installer verifies system dependencies, sets up `.venv`, installs requirements, generates dynamic systemd service files matching your repository location, and enables the systemd user service.

2. **Configure credentials:**
   ```bash
   nano .env
   ```
   Set `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USERS`, and `PROJECT_DIR`.

3. **Manage the background service:**
   ```bash
   # Start the Gateway background service
   systemctl --user start agy-telemote

   # Inspect service status
   systemctl --user status agy-telemote

   # Stream live logs
   journalctl --user -u agy-telemote -f
   ```

   > [!TIP]
   > On Linux VPS hosts, enable user lingering so systemd services persist after closing your SSH connection:
   > ```bash
   > loginctl enable-linger $USER
   > ```

---

### Tier 3 (Advanced): Multi-Agent Fleet Coordinator

Antigravity Telemote supports coordinating a fleet of multiple isolated agents on a single host, each running as a dedicated Gateway instance anchored to its own Target Project:

1. **Provision a new agent using `manage.py`:**
   ```bash
   ./manage.py new researcher \
     --token "123456789:ABCdefGHIjklMNOpqrsTUVwxyz" \
     --project-dir "/srv/workspaces/deep-research" \
     --allowed-users "123456789" \
     --model "pro"
   ```
   *(Or run `./manage.py new researcher` interactively to input values step-by-step)*

   This command performs full pre-flight provisioning:
   - Validates the bot token format and checks it against Telegram's `getMe` API.
   - Validates that allowed user IDs are strictly numeric.
   - Verifies write permissions on `PROJECT_DIR` before creating configuration files.
   - Initializes the `.gateway/` directory (`state.db`, `uploads/`, and `.gitignore`) inside the Target Project.
   - Generates and registers the systemd user service (`agy-telemote@researcher`).

2. **Fleet Lifecycle Commands (`manage.py`):**
   - `./manage.py list` — List all provisioned agents and their service status.
   - `./manage.py run <slug>` — Run an agent directly in the foreground (ideal for debugging, macOS, or non-systemd hosts).
   - `./manage.py start <slug>` — Start the background service (`agy-telemote@<slug>`).
   - `./manage.py stop <slug>` — Stop the background service.
   - `./manage.py restart <slug>` — Restart the background service.
   - `./manage.py status <slug>` — Inspect systemd service status.
   - `./manage.py logs <slug>` — Stream live journalctl logs.

**The `.gateway/` Encapsulated Directory:**
Every provisioned agent creates and owns a `.gateway/` directory inside its Target Project (`PROJECT_DIR/.gateway`). This folder securely stores:
- `state.db`: The isolated SQLite State Database for that specific agent.
- `uploads/`: Downloaded Telegram photos and documents.
An automatic `.gitignore` is generated inside `.gateway/` to prevent committing agent state or uploads to the Target Project codebase.

---

### Docker Compose (Container Deployment)

1. **Configure environment:**
   ```bash
   cp .env.example .env
   nano .env
   # Configure TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_USERS, and PROJECT_DIR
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

## 🧵 Dual-Interface Paradigm: 1-on-1 DM vs. Supergroup Topics

`agy-telemote` adaptively supports three interaction environments across private DMs and groups:

| Feature | Threaded 1-on-1 DM (Recommended) | Flat 1-on-1 DM (Fallback) | Supergroup with Topics |
|---|---|---|---|
| **Chat Type** | Direct chat with bot | Direct chat with bot | Private Supergroup with bot as Admin |
| **Prerequisite** | Threaded Mode enabled in `@BotFather` | Default out-of-the-box | Supergroup with Topics enabled |
| **Session Model** | Multi-Topic Parallel Sessions | Single Continuous Session | Multi-Topic Parallel Sessions |
| **Topic Tabs** | Native Telegram topic tabs | Single chat timeline | Native Telegram topic tabs |
| **Starting New Tasks** | `/new [title]` or Telegram "New Topic" button | `/new [title]` resets Session context | `/new [title]` or Telegram "New Topic" button |
| **Context Isolation** | Independent Session per Topic | One active context at a time | Independent Session per Topic |
| **Target Project** | Bound to `PROJECT_DIR` | Bound to `PROJECT_DIR` | Bound to `PROJECT_DIR` |

### 1. Threaded 1-on-1 DM (Recommended)
With **Telegram Bot API 9.3 & 9.4**, Telegram introduced native forum topic tabs directly inside 1-on-1 private direct messages when **Threaded Mode** is enabled for the bot.

- **Enabling Threaded Mode in [@BotFather](https://t.me/BotFather):**
  1. Open [@BotFather](https://t.me/BotFather) in Telegram.
  2. Open the BotFather Mini App (or send `/mybots` → Select your bot → **Bot Settings**).
  3. Navigate to **Threaded Mode** and select **Enabled**.
  4. Navigate to **Allow users to create topics** and toggle it to **Enabled** (required for the client "New Topic" button).
- **Topic Lifecycle:** Tap Telegram's native **"New Topic"** button or send `/new <title>` to spawn an isolated Topic session.
- **Independent Task Threads:** Each Topic maintains isolated Session trajectory, model configuration, and turn queues while operating on the shared `PROJECT_DIR`.
- **Topic Deletion:** Use `/delete` inside any topic to delete the thread from Telegram and permanently purge its session state from SQLite.

### 2. Flat 1-on-1 DM (Single Continuous Session Fallback)
If Threaded Mode is disabled in `@BotFather`, the Gateway gracefully falls back to flat DM mode:
- Interaction operates as a **single continuous Session** within your Target Project.
- The `/new [title]` command cleanly resets the active Session context in-place (clearing active trajectory while preserving all Target Project files).
- Commands like `/clear` reset session context, and `/model` switches the active model tier.
- Running `/delete` in flat DM mode provides friendly guidance directing to `/clear`, as flat chats cannot be deleted via Bot API.

### 3. Supergroup with Topics (Multi-Topic Parallel Sessions)
For collaborative teams or shared group environments:
- Create a **Private Supergroup** in Telegram.
- Enable **Topics** in Group Settings (*Group Info → Edit → Topics → Toggle On*).
- Add your bot to the Supergroup and promote it to **Administrator** with "Manage Topics" permission.
- Create new Topics directly using Telegram's native **"New Topic"** button or via `/new <title>`.
- Each Topic functions as an independent task thread with its own isolated Session trajectory, model tier, and queue, while sharing access to the underlying `PROJECT_DIR`.
- To authorize group interactions, include both your numeric user ID and the Supergroup ID (negative number, e.g. `-1001234567890`) in `TELEGRAM_ALLOWED_USERS`.

---

## ⚙️ Configuration Reference (`.env`)

| Variable | Default | Description |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | *Required* | Telegram Bot API token from `@BotFather`. |
| `TELEGRAM_ALLOWED_USERS` | *Required* | Comma-separated allowed numeric Telegram user IDs and negative Supergroup IDs (fail-closed security). |
| `PROJECT_DIR` | `~/agy-workspaces/default` | Target Project directory locked for all agent tasks and sessions. |
| `DEFAULT_MODEL` | `flash` | Default model tier (`flash_lite`, `flash`, `pro`). |
| `ENABLE_VOICE` | `True` | Toggle Voice Transcriber on (`True`) or off (`False`). |
| `WHISPER_MODEL` | `base` | Voice Transcriber model size (`tiny`, `base`, `small`, `medium`). |
| `STT_IDLE_TTL` | `300` | Voice Transcriber idle timeout (watchdog) in seconds before unloading from RAM (defaults to 300s). |
| `LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |
| `AGY_BIN` | `~/.local/bin/agy` | Optional custom path to Google Antigravity CLI executable. |

---

## 📜 Available Telegram Commands

### ⚙️ Gateway & Session Management
- `/start`: Display bot welcome status, active Target Project details, and quick links.
- `/help`: Detailed operational guide and command reference.
- `/new [title]`: Start a new Topic session for this Target Project (or reset active Session in 1-on-1 DM).
- `/model`: Select model tier (`flash_lite`, `flash`, `pro`) via interactive buttons.
- `/clear`: Reset active Session trajectory for the active Topic.
- `/stop`: Cancel currently active agent Turn or flush Topic Queue.
- `/status`: Comprehensive live dashboard monitoring:
  - **Target Project & Directory**: Project folder name, absolute `PROJECT_DIR` path, and resolved Antigravity Project ID.
  - **Session & AI Model**: Topic ID/title, active model & CLI-mapped model tier, Conversation ID, and last synced step index.
  - **Host Resources & Voice Transcriber**: CPU usage (%), RAM usage (MB / %), free disk space (GB), active & queued background tasks, and Voice Transcriber memory state (`Loaded (active in RAM)` / `Idle (unloaded)`).
- `/delete`: Delete the current Topic and permanently purge Session memory from the State Database.

> **💡 Note on Legacy Commands:**
> In 100% Single-Project Mode, legacy multi-project routing commands (`/create`, `/bind`, `/list`) are deprecated and removed from the command menu. If typed, they provide friendly guidance redirecting to `PROJECT_DIR` configuration and `/status`.

### 🧠 Antigravity Slash Commands
- `/goal`: Autonomous long-running execution mode.
- `/schedule`: Schedule reminders or recurring cron jobs.
- `/plan`: Plan implementation strategy and generate Markdown plan before coding.
- `/boost`: Deep reasoning and multi-perspective verification.
- `/grill_me`: Interactive interview to refine requirements.
- `/browser`: Research and retrieve web pages via agent.
- `/teamwork`: Execute task with parallel subagents.
- `/learn`: Record and persist project-specific conventions.

---

## 🧵 How Forum Topics Function in Single-Project Mode

Under 100% Single-Project Mode, the Gateway anchors entirely to `PROJECT_DIR`. Telegram forum topics provide thread-level separation for tasks and discussions within that single codebase:
- **Zero Configuration per Topic:** Every topic created (via `/new [title]` or Telegram's native "New Topic" button in Threaded DMs or Supergroups) is immediately bound to `PROJECT_DIR`.
- **Isolated Session History:** Each Topic maintains its own Antigravity turn trajectory, Session context, and model settings.
- **Unified Target Project Files:** All Topics operate on the exact same Target Project directory, ensuring changes made in one session are directly visible to other threads.
- **Centralized Uploads:** Documents and photos sent in any Topic are placed in `PROJECT_DIR/.gateway/uploads/`, safely shielded by an auto-generated `.gitignore`.

---

## 🛑 Stopping, Disabling & Uninstalling (Teardown)

### 1. Graceful Shutdown & Stopping Services
Halt active Gateway instances cleanly according to your deployment tier:

- **Tier 1 (Direct Run):** Press `Ctrl+C` in the running terminal. The Gateway traps `SIGINT`/`SIGTERM`, safely completes or terminates active Subprocess Runner turns, flushes pending state, and exits.
- **Tier 2 (Linux Background Service):**
  ```bash
  systemctl --user stop agy-telemote
  ```
- **Tier 3 (Multi-Agent Fleet):**
  ```bash
  ./manage.py stop <slug>
  ```
- **Docker Compose:**
  ```bash
  docker compose down
  ```

---

### 2. Disabling Autostart
Prevent the Gateway service from starting automatically upon system boot:

```bash
# Disable standalone background service:
systemctl --user disable agy-telemote

# Disable specific fleet agent service:
systemctl --user disable agy-telemote@<slug>

# (Optional) Disable user lingering if the host no longer runs background services:
loginctl disable-linger $USER
```

---

### 3. De-provisioning a Fleet Agent (`manage.py`)
To decommission an individual agent instance from your fleet:

```bash
# 1. Stop and disable the agent's systemd user service
systemctl --user disable --now agy-telemote@<slug>

# 2. Remove the agent's environment configuration file
rm environments/<slug>.env
# Or if stored in the global configuration path:
# rm ~/.config/agy-telemote/<slug>.env

# 3. Reload systemd daemon to unregister the instance
systemctl --user daemon-reload
```

---

### 4. Resetting State Database & Uploads
To purge Session history and uploaded media for a fresh start:

- **Via Telegram (Session Purge):** Send `/delete` inside any Topic to purge that specific Topic and Session trajectory permanently from the State Database.
- **Via Filesystem (Hard Reset):**
  Remove the `.gateway/` runtime files inside your Target Project directory:
  ```bash
  # Remove SQLite State Database
  rm -f /path/to/target/project/.gateway/state.db*

  # Remove uploaded user media and documents
  rm -rf /path/to/target/project/.gateway/uploads/*
  ```

---

### 5. Complete Uninstallation (Total Teardown)
To completely remove `agy-telemote` and all associated system artifacts from your machine:

1. **Stop and remove all systemd service units:**
   ```bash
   systemctl --user disable --now agy-telemote
   rm -f ~/.config/systemd/user/agy-telemote.service
   rm -f ~/.config/systemd/user/agy-telemote@.service
   systemctl --user daemon-reload
   ```

2. **Remove virtual environment, build artifacts, and configurations:**
   ```bash
   cd agy-telemote
   rm -rf .venv build dist *.egg-info
   rm -f .env environments/*.env
   rm -rf ~/.config/agy-telemote
   ```

3. **(Optional) Decommission Bot on Telegram:**
   Open [@BotFather](https://t.me/BotFather), send `/deletebot`, and select your bot to permanently revoke the token and delete the bot from Telegram's servers.

---

## 🔧 Troubleshooting & FAQ

### 1. Bot is silent or non-responsive after sending messages
- **Cause:** Non-numeric Telegram User ID in `TELEGRAM_ALLOWED_USERS`. The Gateway enforces strict fail-closed security. If you entered your `@username` (e.g. `@johndoe`) instead of your numeric ID, the Gateway filters it out and silently ignores all messages.
- **Fix:** Message [@userinfobot](https://t.me/userinfobot) on Telegram to get your numeric ID (e.g. `123456789`). Update `TELEGRAM_ALLOWED_USERS="123456789"` in `.env` (or `environments/<slug>.env`) and restart the Gateway. For Supergroups, add both your numeric user ID and the negative Supergroup ID (e.g. `123456789, -1001234567890`).

### 2. Voice notes fail to transcribe
- **Cause:** Missing system `ffmpeg` binary or missing voice extra package.
- **Fix:** Install `ffmpeg` on your host system:
  ```bash
  # Ubuntu / Debian
  sudo apt update && sudo apt install -y ffmpeg
  # macOS
  brew install ffmpeg
  ```
  Install the optional voice package:
  ```bash
  pip install -e ".[voice]"
  ```
  Ensure `ENABLE_VOICE="True"` in `.env`. Note that the Voice Transcriber automatically unloads after 300 seconds of inactivity to conserve RAM.

### 3. Subprocess Runner fails with `FileNotFoundError: agy`
- **Cause:** Google Antigravity CLI binary (`agy`) is not installed or not in the system `$PATH`.
- **Fix:** Verify the Antigravity CLI installation by running `agy --version`. If installed in a custom location (e.g. `~/.local/bin/agy`), set the explicit path in `.env`:
  ```bash
  AGY_BIN="/home/youruser/.local/bin/agy"
  ```

### 4. Background service stops when disconnecting from SSH
- **Cause:** Linux systemd terminates user processes upon SSH logout when lingering is disabled.
- **Fix:** Enable user lingering for your account:
  ```bash
  loginctl enable-linger $USER
  ```
  Verify status with `loginctl show-user $USER --property=Linger`.

### 5. Telegram `409 Conflict: Terminated by other getUpdates request`
- **Cause:** Multiple Gateway processes are polling Telegram using the same Bot Token concurrently (e.g., executing `python -m src.bot` or `./manage.py run <slug>` while a systemd background service is already active).
- **Fix:** Check if a background service is active:
  ```bash
  systemctl --user status agy-telemote
  # or for multi-agent:
  ./manage.py status <slug>
  ```
  Stop the background service before running in the foreground:
  ```bash
  systemctl --user stop agy-telemote
  # or
  ./manage.py stop <slug>
  ```
  Or pass `--force` to `./manage.py run <slug>` if you intentionally want to bypass the guard.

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
