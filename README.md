# Antigravity Telemote (`agy-telemote`)

[![Python Version](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Native Telegram Remote Gateway bridging Google Antigravity AI Agent to Telegram DM and Supergroups via Telegram Forum Topics (Bot API 9.x).

---

## 📑 Table of Contents

- [⚡ Key Highlights](#-key-highlights)
- [⚡ 3-Minute Quickstart](#-3-minute-quickstart)
  - [Step 0: Prerequisites & Credentials](#step-0-prerequisites--credentials)
  - [3-Minute Interactive Installer](#3-minute-interactive-installer)
  - [Tier 1 (Beginner): Direct Run](#tier-1-beginner-direct-run)
  - [Tier 2 (VPS Standalone): Automated Linux Background Service](#tier-2-vps-standalone-automated-linux-background-service)
  - [Tier 3 (Advanced): Multi-Agent Fleet Coordinator](#tier-3-advanced-multi-agent-fleet-coordinator)
  - [Docker Compose (Container Deployment)](#docker-compose-container-deployment)
- [🧩 Antigravity Workspace Plugin Integration](#-antigravity-workspace-plugin-integration)
  - [Architecture & Data Flow](#architecture--data-flow)
  - [Workspace Plugin Bundle (`.agents/plugins/agy-telemote`)](#workspace-plugin-bundle-agentspluginsagy-telemote)
  - [Attaching an Existing Workspace](#attaching-an-existing-workspace)
- [📱 Telegram User Guide](#-telegram-user-guide)
  - [Dual-Interface Paradigm: 1-on-1 DM vs. Supergroup Topics](#dual-interface-paradigm-1-on-1-dm-vs-supergroup-topics)
  - [How Forum Topics Function in Single-Project Mode](#how-forum-topics-function-in-single-project-mode)
  - [Available Telegram Commands](#available-telegram-commands)
  - [Voice Notes & Audio Transcription](#voice-notes--audio-transcription)
  - [Milestone Bubbles & Action Streaming](#milestone-bubbles--action-streaming)
- [🔄 Updating & Maintenance](#-updating--maintenance)
  - [Automated Repository & Dependency Updates](#automated-repository--dependency-updates)
  - [Fleet Management & Service Control](#fleet-management--service-control)
- [🛑 Uninstall & Teardown](#-uninstall--teardown)
  - [Decommissioning an Agent Instance](#decommissioning-an-agent-instance)
  - [Resetting State Database & Uploads](#resetting-state-database--uploads)
  - [Complete Host Uninstallation](#complete-host-uninstallation)
- [🔧 Configuration & Troubleshooting](#-configuration--troubleshooting)
  - [Configuration Reference (`.env`)](#configuration-reference-env)
  - [Troubleshooting & FAQ](#troubleshooting--faq)
- [🧪 Testing & Contributing](#-testing--contributing)
- [📄 License](#-license)

---

## ⚡ Key Highlights

1. **Zero External AI Keys (Native Subprocess Streaming)**
   - Operates directly through the system-native `agy` CLI using `stream-json` execution.
   - Target Project Home Anchor: Dedicated to a primary directory (`PROJECT_DIR`) with automatic Antigravity Project ID caching, supporting per-topic workspace bindings or optional single-project locking (`LOCK_SINGLE_PROJECT=true`).
   - Complete process isolation with Linux `PR_SET_PDEATHSIG` process group tracking.

2. **Dual-Interface Forum Topics (Threaded Project Sessions)**
   - Supports Threaded 1-on-1 Private DMs (native topics via `@BotFather`), Flat 1-on-1 DMs (single continuous Session fallback), and Supergroups with Topics (multi-topic parallel Sessions).
   - Each Topic represents an independent task thread for the Target Project with isolated Session context and trajectory.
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
   - Integrated `faster-whisper` Voice Transcriber with automatic memory watchdog that releases model weights after 300 seconds (`STT_IDLE_TTL = 300`) of idle time.

7. **Flexible Deployment**
   - Direct Run (`python -m src.bot`), automated Linux background service (`install.sh`), multi-agent fleet coordinator (`manage.py`), or Docker Compose.

---

## ⚡ 3-Minute Quickstart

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
   > **Do NOT enter your @username** (e.g., `@johndoe`). The Gateway enforces strict fail-closed security and requires numeric User IDs (authorizing each sender in both DMs and Supergroups). Entering an `@username` will cause the Gateway to silently drop all incoming messages!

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

### 3-Minute Interactive Installer

The fastest way to deploy on Linux VPS. The automated installer checks preflight dependencies, creates a virtual environment, installs packages, sets up systemd user services, and launches the interactive agent setup wizard:

```bash
git clone https://github.com/satriyabajuhitam/agy-telemote.git agy-telemote
cd agy-telemote
./install.sh
```

The interactive wizard will guide you through:
1. Entering your Telegram Bot Token.
2. Entering your Telegram Numeric User ID.
3. Specifying your Target Project Directory (`PROJECT_DIR`).
4. Choosing the default model tier (`flash_lite`, `flash`, or `pro`).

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
   Configure the core variables:
   ```dotenv
   TELEGRAM_BOT_TOKEN="your_bot_token_here"
   TELEGRAM_ALLOWED_USERS="your_numeric_id_here"
   WORKSPACE_ROOT="~/agy-workspaces"
   PROJECT_DIR="~/agy-workspaces/default"
   ```

   > [!NOTE]
   > Workspaces default to user home (`WORKSPACE_ROOT=~/agy-workspaces`). Custom `/srv`-hosted deployments require explicit `WORKSPACE_ROOT` and `PROJECT_DIR` settings in `.env`.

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
   python3 manage.py new researcher \
     --token "123456789:ABCdefGHIjklMNOpqrsTUVwxyz" \
     --project-dir "~/agy-workspaces/deep-research" \
     --allowed-users "123456789" \
     --model "pro"
   ```
   *(Or run `python3 manage.py new researcher` interactively to input values step-by-step)*

   This command performs full pre-flight provisioning:
   - Validates the bot token format and checks it against Telegram's `getMe` API.
   - Validates that allowed user IDs are strictly numeric.
   - Verifies write permissions on `PROJECT_DIR` before creating configuration files.
   - Initializes the `.gateway/` directory (`state.db`, `uploads/`, and `.gitignore`) inside the Target Project.
   - Generates and registers the systemd user service (`agy-telemote@researcher`).

   > [!TIP]
   > Target Project paths default under `~/agy-workspaces/`. Custom `/srv`-hosted deployments require explicit `WORKSPACE_ROOT` and `PROJECT_DIR` settings in `.env`.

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

## 🧩 Antigravity Workspace Plugin Integration

Antigravity Telemote integrates natively with Google Antigravity by provisioning a workspace plugin into your target project directory. This enables bi-directional awareness: while Telemote drives the agent via the Antigravity CLI, the Antigravity agent itself possesses built-in tools and context to manage and inspect the Telegram gateway daemon.

### Architecture & Data Flow

Antigravity Telemote operates on a **Home Anchor + Per-Topic Binding Override** model:
- **Home Anchor (`PROJECT_DIR`):** The primary Target Project directory (defaulting to `~/agy-workspaces/default`) that hosts the agent's encapsulated `.gateway/state.db` SQLite database and default session context.
- **Per-Topic Binding Override:** In multi-topic environments, individual Telegram topics can bind to different workspace projects located within `WORKSPACE_ROOT` (default `~/agy-workspaces`), while persisting topic state in `.gateway/state.db` at the Home Anchor.
- **Single-Project Locking:** When `LOCK_SINGLE_PROJECT=true` is set, per-topic workspace binding overrides are disallowed, locking all topics and turns strictly to `PROJECT_DIR`.
- **Custom Deployments:** User environments default to `~/agy-workspaces`. Custom `/srv`-hosted deployments require explicit `WORKSPACE_ROOT` and `PROJECT_DIR` settings in `.env`.

```text
+-------------------------------------------------------------+
|                      Host VPS Environment                   |
|                                                             |
|  +--------------------+         +------------------------+  |
|  | Telegram Bot API   | <=====> | agy-telemote Gateway   |  |
|  | (DMs, Forum Topics)|         | (TurnRunner, FastSTT)  |  |
|  +--------------------+         +-----------+------------+  |
|                                             |               |
|                                  PR_SET_PDEATHSIG stream    |
|                                             |               |
|                                             v               |
|                             +----------------------------+  |
|                             | Google Antigravity CLI     |  |
|                             | (`agy` stream-json engine) |  |
|                             +---------------+------------+  |
|                                             |               |
+---------------------------------------------|---------------+
                                              |
       Directly mounted to Target Project     v
+-------------------------------------------------------------+
| TARGET PROJECT DIRECTORY (`PROJECT_DIR` - Home Anchor)      |
|                                                             |
|  ├── .agents/plugins/agy-telemote/                          |
|  │   ├── plugin.json       <-- Auto-discovered by agent     |
|  │   ├── skills/           <-- telemote-ops lifecycle tool  |
|  │   └── rules/            <-- Gateway operational rules    |
|  │                                                          |
|  ├── .gateway/                                              |
|  │   ├── state.db          <-- Isolated SQLite session store|
|  │   ├── uploads/          <-- User media & document files  |
|  │   └── .gitignore        <-- Protects state from git      |
|  │                                                          |
|  └── <Application Codebase Files & Tests>                   |
+-------------------------------------------------------------+
```

### Workspace Plugin Bundle (`.agents/plugins/agy-telemote`)

When an agent is provisioned or attached, `agy-telemote` installs the workspace plugin into `.agents/plugins/agy-telemote/` inside `PROJECT_DIR`. 

The plugin bundle contains:
- **`plugin.json`**: Manifest declaring the `agy-telemote` plugin and its capabilities. Antigravity automatically discovers plugins located at `.agents/plugins/*/plugin.json`.
- **`skills/telemote-ops/`**: Specialized Antigravity skill giving the agent capabilities to:
  - Check gateway daemon status and connection health.
  - Inspect journalctl service logs.
  - Trigger graceful background service restarts.
- **`rules/`**: Operational guidelines instructing the agent on gateway communication conventions, payload sizes, and formatting.

### Attaching an Existing Workspace

To connect an existing workspace directory to the host gateway engine and provision the workspace plugin, use the `attach` command:

```bash
python3 manage.py attach ~/agy-workspaces/my-app \
  --slug my-agent \
  --token "123456789:ABCdefGHIjklMNOpqrsTUVwxyz" \
  --allowed-users "123456789"
```

The `attach` command:
1. Validates write permissions and creates the target directory if needed (`--create-project-dir`).
2. Copies the workspace plugin template into `.agents/plugins/agy-telemote/` without overwriting existing customizations (use `--overwrite` to force refresh).
3. Initializes the encapsulated `.gateway/` directory with SQLite state database and upload storage.
4. Generates an environment configuration file and registers the systemd unit (`agy-telemote@my-agent`).

> [!NOTE]
> Custom `/srv`-hosted deployments require explicit `WORKSPACE_ROOT` and `PROJECT_DIR` settings in `.env`.

---

## 📱 Telegram User Guide

### Dual-Interface Paradigm: 1-on-1 DM vs. Supergroup Topics

`agy-telemote` adaptively supports three interaction environments across private DMs and groups:

| Feature | Threaded 1-on-1 DM (Recommended) | Flat 1-on-1 DM (Fallback) | Supergroup with Topics |
|---|---|---|---|
| **Chat Type** | Direct chat with bot | Direct chat with bot | Private Supergroup with bot as Admin |
| **Prerequisite** | `Threaded Mode` in `@BotFather` **+** `ALLOW_DM_TOPICS=true` in `.env` | Default (`ALLOW_DM_TOPICS=false`) | Supergroup with Topics enabled & Bot as Admin |
| **Session Model** | Multi-Topic Parallel Sessions | Single Continuous Session | Multi-Topic Parallel Sessions |
| **Topic Tabs** | Native Telegram topic tabs | Single chat timeline | Native Telegram topic tabs |
| **Starting New Tasks** | `/new [title]`, `/new [title] --dir <path>`, or Telegram "New Topic" | `/new [title]` or `/new [title] --dir <path>` resets Session | `/new [title]`, `/new [title] --dir <path>`, or Telegram "New Topic" |
| **Context Isolation** | Independent Session per Topic | One active context at a time | Independent Session per Topic |
| **Target Project** | Bound to `PROJECT_DIR` (or per-topic override via `/bind` / `--dir`) | Bound to `PROJECT_DIR` (or switched via `/bind` / `--dir`) | Bound to `PROJECT_DIR` (or per-topic override via `/bind` / `--dir`) |

#### 1. Threaded 1-on-1 DM (Recommended)
With **Telegram Bot API 9.3 & 9.4**, Telegram introduced native forum topic tabs directly inside 1-on-1 private direct messages when **Threaded Mode** is enabled for the bot.

- **Step 1 — Enable Threaded Mode in [@BotFather](https://t.me/BotFather):**
  1. Open [@BotFather](https://t.me/BotFather) in Telegram.
  2. Open the BotFather Mini App (or send `/mybots` → Select your bot → **Bot Settings**).
  3. Navigate to **Threaded Mode** and select **Enabled**.
  4. Navigate to **Allow users to create topics** and toggle it to **Enabled** (required for the client "New Topic" button).
- **Step 2 — Enable Opt-In Flag in `.env`:**
  ```dotenv
  TELEGRAM_ALLOWED_USERS="123456789"
  ALLOW_DM_TOPICS="true"
  ```
  > [!IMPORTANT]
  > Both `@BotFather` **Threaded Mode** and `ALLOW_DM_TOPICS="true"` in `.env` are required. If `ALLOW_DM_TOPICS` is unset or `false` (the default), private DMs stay in Flat DM fallback mode even when Threaded Mode is enabled in BotFather. Restart the Gateway after changing `.env`.
- **Topic Lifecycle & Workspace Binding:** Tap Telegram's native **"New Topic"** button or send `/new <title>` (or `/new <title> --dir <project>`) to spawn an isolated Topic session. Run `/bind <project>` inside any Topic tab to bind that specific thread to another workspace under `WORKSPACE_ROOT` (unless `LOCK_SINGLE_PROJECT=true`).
- **Topic Deletion:** Use `/delete` inside any topic to delete the thread from Telegram and permanently purge its session state from SQLite.

#### 2. Flat 1-on-1 DM (Single Continuous Session Fallback)
Out of the box (`ALLOW_DM_TOPICS=false`, or when Threaded Mode is disabled in `@BotFather`), the Gateway runs private DMs in flat DM mode:
- **Setup:** Only `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USERS="<your_numeric_user_id>"` are required in `.env`.
- Interaction operates as a **single continuous Session** within your Target Project.
- The `/new [title]` command cleanly resets the active Session context in-place (clearing active trajectory while preserving all Target Project files). Using `/new [title] --dir <path>` or `/bind <path>` switches the active DM Target Project and resets the trajectory for the new workspace.
- Commands like `/clear` reset session context, `/model` switches the active model tier, and `/effort` adjusts reasoning effort.
- Running `/delete` in flat DM mode provides friendly guidance directing to `/clear`, as flat chats cannot be deleted via Bot API.

#### 3. Supergroup with Topics (Multi-Topic Parallel Sessions)
For collaborative teams, desktop/mobile shared views, or multi-topic project workflows:
- **Step 1 — Create and Configure the Supergroup in Telegram:**
  1. Create a **Private Group** in Telegram.
  2. Enable **Topics** in Group Settings (*Group Info → Edit → Topics → Toggle On*), which upgrades the group to a Forum Supergroup.
  3. Add your bot to the Supergroup and promote it to **Administrator** with **Manage Topics** permission.
     - *Why Admin?* Being an Administrator grants topic creation/renaming/deletion permissions and lets the bot receive regular text messages in the group. (If you ever run a bot without Admin rights in a standard group, you must disable Group Privacy in `@BotFather` via `/setprivacy` → **Disable**).
- **Step 2 — Authorize Users in `.env`:**
  ```dotenv
  # Comma-separated numeric User IDs of every member allowed to interact in the group or DM
  TELEGRAM_ALLOWED_USERS="123456789,987654321"
  ```
  - The Gateway authorizes incoming updates by matching the **sender's numeric User ID** (`effective_user.id`) against `TELEGRAM_ALLOWED_USERS`. *(Only include a negative chat/channel ID like `-1001234567890` if posting as an anonymous group admin or linked channel).*
- **Step 3 — Using Topics & Workspace Binding:**
  - Create new Topics directly using Telegram's native **"New Topic"** button or via `/new <title>` (optionally `/new <title> --dir <path>` or `--create`).
  - Each Topic maintains an independent Session trajectory, model tier, and queue while operating on `PROJECT_DIR` (or its bound topic workspace under `WORKSPACE_ROOT`).
  - **Root / General Tab (`Overview / All`)**: In Forum Supergroups, normal prompts and `/bind` are rejected in the top-level Overview/General root tab to avoid mixing threads. Always open a specific Topic tab or run `/new [title]` first.

---

### How Forum Topics Function in Single-Project Mode

When strict Single-Project Mode is enabled via `LOCK_SINGLE_PROJECT=true` (or when operating on a dedicated single repository), the Gateway anchors entirely to `PROJECT_DIR`. Telegram forum topics provide thread-level separation for tasks and discussions within that single codebase:
- **Zero Configuration per Topic:** Every topic created (via `/new [title]` or Telegram's native "New Topic" button in Threaded DMs or Supergroups) is bound to `PROJECT_DIR`.
- **Isolated Session History:** Each Topic maintains its own Antigravity turn trajectory, Session context, and model settings.
- **Unified Target Project Files:** In Single-Project Mode, all Topics operate on the exact same Target Project directory, ensuring changes made in one session are directly visible to other threads.
- **Centralized Uploads:** Documents and photos sent in any Topic are placed in `PROJECT_DIR/.gateway/uploads/`, safely shielded by an auto-generated `.gitignore`.
- **Home Anchor & Per-Topic Binding Default:** By default (when `LOCK_SINGLE_PROJECT=false` or unset), the Gateway operates on the **Home Anchor + Per-Topic Binding Override** model: `PROJECT_DIR` acts as the Home Anchor hosting `.gateway/state.db`, while forum topics can bind to other workspaces located under `WORKSPACE_ROOT`. When `LOCK_SINGLE_PROJECT=true` is set, per-topic workspace bindings are disallowed and all topics remain locked to `PROJECT_DIR`. Custom `/srv`-hosted deployments require explicit `WORKSPACE_ROOT` and `PROJECT_DIR` settings in `.env`.

---

### Available Telegram Commands

#### ⚙️ Gateway & Session Management
- `/start`: Display bot welcome status, active Target Project details, and quick links.
- `/help`: Detailed operational guide and command reference.
- `/new [title]`: Start a new Topic session for this Target Project (or reset active Session in Flat 1-on-1 DM).
  - `/new [title] --dir <path>`: Start a Topic session bound to a specific workspace directory (shorthand relative to `WORKSPACE_ROOT`, `~/...`, or path inside `ALLOWED_WORKSPACE_ROOTS`).
  - `/new [title] --dir <path> --create`: Create the target directory if missing, bind it, and start the Topic session.
- `/bind`: Inspect the active Target Project, Home Anchor, and allowed containment roots for the current Topic or Flat DM (hidden/disabled when `LOCK_SINGLE_PROJECT=true`).
  - `/bind <target>`: Bind the current Topic (or Flat DM) to an existing workspace directory (prompts for confirmation if the directory does not exist yet).
  - `/bind <target> --create`: Provision a missing workspace directory under `WORKSPACE_ROOT` and bind immediately.
- `/model`: Select model tier (`flash_lite`, `flash`, `pro`) via interactive buttons.
- `/effort`: Configure reasoning effort (`low`, `medium`, `high`).
- `/title <name>`: Rename the current forum topic and synchronize its Session title.
- `/clear`: Reset active Session trajectory for the active Topic.
- `/stop`: Cancel currently active agent Turn or flush Topic Queue.
- `/status`: Comprehensive live dashboard monitoring:
  - **Target Project & Directory**: Project folder name, active bound path, `PROJECT_DIR` Home Anchor, and resolved Antigravity Project ID.
  - **Session & AI Model**: Topic ID/title, active model & CLI-mapped model tier, Conversation ID, and last synced step index.
  - **Host Resources & Voice Transcriber**: CPU usage (%), RAM usage (MB / %), free disk space (GB), active & queued background tasks, and Voice Transcriber memory state (`Loaded (active in RAM)` / `Idle (unloaded)`).
- `/delete`: Delete the current Topic and permanently purge Session memory from the State Database.

#### 🧠 Antigravity Slash Commands
- `/goal`: Autonomous long-running execution mode.
- `/schedule`: Schedule reminders or recurring cron jobs.
- `/plan`: Plan implementation strategy and generate Markdown plan before coding.
- `/boost`: Deep reasoning and multi-perspective verification.
- `/grill_me`: Interactive interview to refine requirements.
- `/browser`: Research and retrieve web pages via agent.
- `/teamwork`: Execute task with parallel subagents.
- `/learn`: Record and persist project-specific conventions.

---

### Voice Notes & Audio Transcription

You can interact with your Antigravity agent hands-free using Telegram voice notes:
- **Voice Message Processing:** Send a voice note in any Topic or DM. The Gateway downloads the audio and streams it through the local `faster-whisper` transcriber.
- **Seamless Prompting:** The transcribed text is automatically dispatched as a prompt to your agent with the transcription echoed in Telegram for confirmation.
- **Resource Watchdog (`STT_IDLE_TTL = 300`):** To avoid holding system memory continuously on VPS hosts, the Whisper model is automatically unloaded from RAM after 300 seconds (5 minutes) of inactivity, re-initializing transparently on the next voice message.

---

### Milestone Bubbles & Action Streaming

During long-running agent tasks, `agy-telemote` provides continuous real-time visual progress:
- **Immediate Reaction:** Incoming prompts are marked with a `⚡` reaction immediately upon receipt, switching to `✅` when execution finishes.
- **Typing Heartbeat:** Sends a typing action every 4.0s to keep the Telegram chat active during complex reasoning turns.
- **Live Action Status Bubble:** Shows debounced live updates (`⚙️ Running: run_command...`) without exceeding Telegram rate limits.
- **Sub-Goal Milestone Streaming:** Discrete goal completions and progress checkpoints are streamed as intermediate milestone bubbles in real-time.
- **Document & Artifact Auto-Delivery:** Generated plans, code files, patches, and diffs are automatically detected and delivered as downloadable Telegram document attachments.

---

## 🔄 Updating & Maintenance

### Automated Repository & Dependency Updates

Keep `agy-telemote` and its dependencies current using the deterministic `update` command:

```bash
# Update repository git checkout, upgrade pip packages, apply SQLite migrations, and restart active services
python3 manage.py update

# Update repository and restart a specific agent instance
python3 manage.py update --slug researcher
```

The update pipeline:
1. Performs `git pull` on the host repository (if running from a git checkout).
2. Upgrades dependencies according to `requirements.txt`.
3. Discovers all agent state databases and applies pending SQLite schema migrations safely.
4. Restarts affected background systemd user services.

---

### Fleet Management & Service Control

Manage all configured agent instances cleanly via `manage.py`:

```bash
# List all provisioned agent instances and service states
python3 manage.py list

# Inspect service status
python3 manage.py status researcher

# Stream live service logs
python3 manage.py logs researcher

# Start, stop, or restart an agent background service
python3 manage.py start researcher
python3 manage.py stop researcher
python3 manage.py restart researcher

# Run in foreground for debugging
python3 manage.py run researcher
```

---

## 🛑 Uninstall & Teardown

### Decommissioning an Agent Instance

To decommission an individual agent cleanly without affecting other agents or repository files:

```bash
# Decommission agent instance with interactive confirmation
python3 manage.py teardown researcher

# Decommission non-interactively and permanently purge .gateway/state.db and uploaded files
python3 manage.py teardown researcher --purge-data --non-interactive
```

The `teardown` subcommand:
- Gracefully stops and disables the agent's systemd user service (`agy-telemote@<slug>`).
- Removes the instance configuration file (`environments/<slug>.env`).
- When `--purge-data` is specified, permanently removes `.gateway/state.db` and uploaded artifacts from `PROJECT_DIR`.
- Unlinks or removes the `.agents/plugins/agy-telemote` plugin assets from `PROJECT_DIR`.
- Verifies that all runner subprocesses terminate cleanly.

---

### Resetting State Database & Uploads

To reset an agent's memory or uploads without removing the service configuration:

- **Via Telegram (Topic Session Purge):** Send `/delete` inside any Topic to purge that specific Topic and Session trajectory permanently from SQLite.
- **Via Filesystem (Hard Reset):**
  Remove runtime files inside your Target Project's `.gateway` folder:
  ```bash
  # Remove SQLite State Database
  rm -f /path/to/target/project/.gateway/state.db*

  # Remove uploaded user media and documents
  rm -rf /path/to/target/project/.gateway/uploads/*
  ```

---

### Complete Host Uninstallation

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

## 🔧 Configuration & Troubleshooting

### Configuration Reference (`.env`)

| Variable | Default | Description |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | *Required* | Telegram Bot API token from `@BotFather`. |
| `TELEGRAM_ALLOWED_USERS` | *Required* | Comma-separated allowed numeric Telegram user IDs (fail-closed authorization across DMs and Supergroups). |
| `WORKSPACE_ROOT` | `~/agy-workspaces` | Deterministic root directory hosting target projects and per-topic workspace bindings. |
| `PROJECT_DIR` | `~/agy-workspaces/default` | Default Target Project and Home Anchor hosting `.gateway/state.db` (locked strictly only when `LOCK_SINGLE_PROJECT=true`). |
| `ALLOWED_WORKSPACE_ROOTS` | *Empty* | Comma-separated allowed workspace root directories outside `WORKSPACE_ROOT`. |
| `LOCK_SINGLE_PROJECT` | `false` | When `true`, locks the agent strictly to `PROJECT_DIR` and disallows per-topic workspace binding overrides. |
| `ALLOW_DM_TOPICS` | `false` | When `true`, enables Threaded 1-on-1 DM topic tabs when `Threaded Mode` is also enabled in `@BotFather`. |
| `DEFAULT_MODEL` | `flash` | Default model tier (`flash_lite`, `flash`, `pro`). |
| `MAX_CONCURRENT_AGENTS` | `2` | Maximum concurrent agent execution turns across all topics. |
| `AGY_AGENT` | *None* | Active agent instance slug/name used in multi-agent fleet deployments and systemd service names (`agy-telemote@<slug>`). |
| `AGY_ENV_FILE` | *None* | Explicit path to an environment configuration file, overriding default resolution order. |
| `AGY_BIN` | `~/.local/bin/agy` | Custom path to Google Antigravity CLI executable. |
| `BRAIN_DIR` | `~/.gemini/antigravity-cli/brain` | Custom path to Antigravity CLI brain cache directory. |
| `ANTIGRAVITY_LS_ADDRESS` | *Auto-detected* | Explicit Language Server address (`host:port`) for Antigravity daemon process communication. |
| `ANTIGRAVITY_CSRF_TOKEN` | *Auto-detected* | CSRF authentication token for communicating with the Antigravity daemon RPC service. |
| `ENABLE_VOICE` | `True` | Toggle Voice Transcriber on (`True`) or off (`False`). |
| `WHISPER_MODEL` | `base` | Voice Transcriber model size (`tiny`, `base`, `small`, `medium`, `large-v3`). |
| `WHISPER_DEVICE` | `cpu` | Whisper inference device (`cpu`, `cuda`). |
| `WHISPER_COMPUTE_TYPE` | `int8` | Whisper quantization computation type (`int8`, `float16`, `float32`). |
| `STT_IDLE_TTL` | `300` | Voice Transcriber idle timeout (watchdog) in seconds before unloading model weights from RAM. |
| `DB_PATH` | `${PROJECT_DIR}/.gateway/state.db` | Custom path to agent SQLite state database. |
| `LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

---

### Troubleshooting & FAQ

#### 1. Bot is silent or non-responsive in DM or Supergroup
- **Cause A (Unauthorized User ID):** Non-numeric Telegram User ID (such as `@username`) or missing sender ID in `TELEGRAM_ALLOWED_USERS`. The Gateway enforces strict fail-closed security on `effective_user.id`.
  - **Fix:** Message [@userinfobot](https://t.me/userinfobot) on Telegram to get your numeric User ID (e.g. `123456789`). Update `TELEGRAM_ALLOWED_USERS="123456789"` (comma-separated if multiple users) in `.env` (or `environments/<slug>.env`) and restart the Gateway.
- **Cause B (Group Privacy / Missing Admin in Supergroup):** In groups, Telegram bots with Group Privacy enabled cannot see normal text messages unless they are promoted to Administrator.
  - **Fix:** Promote the bot to **Administrator** with **Manage Topics** permission in the Supergroup (recommended), or disable Group Privacy in `@BotFather` (`/setprivacy` → **Disable**).
- **Cause C (Threaded DM not activating):** `Threaded Mode` was enabled in `@BotFather`, but `ALLOW_DM_TOPICS="true"` is missing in `.env`.
  - **Fix:** Add `ALLOW_DM_TOPICS="true"` to `.env` and restart the Gateway.

#### 2. Voice notes fail to transcribe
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
  Ensure `ENABLE_VOICE="True"` in `.env`. Note that the Voice Transcriber automatically unloads after 300 seconds of inactivity (`STT_IDLE_TTL = 300`) to conserve RAM.

#### 3. Subprocess Runner fails with `FileNotFoundError: agy`
- **Cause:** Google Antigravity CLI binary (`agy`) is not installed or not in the system `$PATH`.
- **Fix:** Verify the Antigravity CLI installation by running `agy --version`. If installed in a custom location (e.g. `~/.local/bin/agy`), set the explicit path in `.env`:
  ```bash
  AGY_BIN="/home/youruser/.local/bin/agy"
  ```

#### 4. Background service stops when disconnecting from SSH (systemd session lingering)
- **Cause:** Linux systemd terminates user processes upon SSH logout when lingering is disabled.
- **Fix:** Enable user session lingering for your account so background systemd services continue running after disconnect:
  ```bash
  loginctl enable-linger $USER
  ```
  Verify lingering status with `loginctl show-user $USER --property=Linger`.

#### 5. Telegram `409 Conflict: Terminated by other getUpdates request`
- **Cause:** Multiple Gateway processes are polling Telegram using the same Bot Token concurrently (e.g., executing `python -m src.bot` or `python3 manage.py run researcher` while a systemd background service is already active).
- **Fix:** Check if a background service is active:
  ```bash
  systemctl --user status agy-telemote
  # or for multi-agent:
  python3 manage.py status researcher
  ```
  Stop the background service before running in the foreground:
  ```bash
  systemctl --user stop agy-telemote
  # or
  python3 manage.py stop researcher
  ```
  Or pass `--force` to `python3 manage.py run researcher` if you intentionally want to bypass the guard.

#### 6. Telegram `409 Conflict: can't use getUpdates method while webhook is active`
- **Cause:** The bot token was previously configured with a Telegram webhook (e.g., in a serverless deployment or another bot framework). Telegram's Bot API strictly forbids long-polling (`getUpdates`) while a webhook registration is active.
- **Fix:** Delete the active webhook from Telegram servers using `curl`:
  ```bash
  curl -s "https://api.telegram.org/bot<TELEGRAM_BOT_TOKEN>/deleteWebhook?drop_pending_updates=true"
  ```
  Once the webhook is deleted, restart `agy-telemote` or launch `manage.py run <slug>`.

#### 7. Network timeouts and retry connection tuning
- **Cause:** Transient network latency, packet loss, or firewall restrictions between your host VPS and Telegram's servers (`api.telegram.org:443`) causing `httpx.ConnectTimeout` or `httpx.ReadTimeout`.
- **Fix:** The gateway configures `HTTPXRequest` with automated connection pooling and resilient 3x retry handling with backoff. If your host VPS suffers from DNS resolution latency, verify DNS servers in `/etc/resolv.conf` (e.g., using Google `8.8.8.8` or Cloudflare `1.1.1.1`) and test outbound connectivity:
  ```bash
  curl -Iv https://api.telegram.org
  ```

#### 8. File permission sanitization and credential exposure security
- **Cause:** On multi-user systems or shared VPS environments, default umask may leave `.env` configuration files or SQLite databases readable by other unprivileged users.
- **Fix:** Sanitize file permissions so sensitive bot tokens and session state are restricted strictly to your user account:
  ```bash
  # Restrict permissions on environment files containing secrets
  chmod 600 .env environments/*.env 2>/dev/null || true
  chmod 700 ~/.config/agy-telemote 2>/dev/null || true

  # Restrict state database and user uploads directory
  chmod 700 /path/to/project/.gateway
  chmod 600 /path/to/project/.gateway/state.db* 2>/dev/null || true
  ```

---

## 🧪 Testing & Contributing

Run the automated test suite and linter:
```bash
.venv/bin/pytest
.venv/bin/ruff check src tests
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for full developer onboarding guidelines, [DECISIONS.md](DECISIONS.md) for architectural records, and [docs/ROADMAP.md](docs/ROADMAP.md) for planned feature evolutions and references.

---

## 📄 License
This project is licensed under the [MIT License](LICENSE).
