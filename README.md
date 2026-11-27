# Antigravity Telemote (`agy-telemote`)

[![Python Version](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Native Telegram Remote Gateway bridging Google Antigravity AI Agent to Telegram DMs and Supergroups via Forum Topics (Bot API 9.x).

---

## 🧭 Which Setup Should I Follow?

Before you start, pick **one deployment tier** and **one Telegram chat mode**:

| Decision | Option | Best For | Key Requirement |
|---|---|---|---|
| **1. Deployment Tier** *(Pick One)* | **Tier 1: Direct Run** | Quick local test in terminal | Run `python -m src.bot` |
| | **Tier 2: Standalone VPS** *(Most Users)* | Single always-on bot via `systemd` | Run `./install.sh` |
| | **Tier 3: Multi-Agent Fleet** | Multiple bots / projects on one VPS | Run `python3 manage.py new <slug>` |
| | **Docker Compose** | Containerized deployment | Run `docker compose up -d --build` |
| **2. Telegram Mode** *(Pick One)* | **Flat 1-on-1 DM** *(Default)* | Simple single-thread chat with bot | Works out-of-the-box (`ALLOW_DM_TOPICS=false`) |
| | **Threaded 1-on-1 DM** *(Recommended)* | Multiple topic tabs inside private DM | Enable **Threaded Mode** in `@BotFather` **+** `ALLOW_DM_TOPICS="true"` |
| | **Supergroup with Topics** | Team/shared parallel topic tabs | Private Supergroup + Topics ON + Bot as **Admin** |
| **3. Workspace Policy** | **Per-Topic Binding** *(Default)* | Switch folders per topic via `/bind` or `--dir` | `LOCK_SINGLE_PROJECT="false"` (default) |
| | **Locked Single-Project** | Lock every topic strictly to `PROJECT_DIR` | Set `LOCK_SINGLE_PROJECT="true"` |

---

## 📑 Table of Contents

- [⚡ Key Highlights](#-key-highlights)
- [⚡ 3-Minute Quickstart](#-3-minute-quickstart)
  - [Step 0: Prerequisites & Credentials](#step-0-prerequisites--credentials)
  - [Tier 1 (Beginner): Direct Run](#tier-1-beginner-direct-run)
  - [Tier 2 (VPS Standalone): Automated Linux Background Service](#tier-2-vps-standalone-automated-linux-background-service)
  - [Tier 3 (Advanced): Multi-Agent Fleet Coordinator](#tier-3-advanced-multi-agent-fleet-coordinator)
  - [Docker Compose (Container Deployment)](#docker-compose-container-deployment)
- [📱 Telegram User Guide](#-telegram-user-guide)
  - [Dual-Interface Paradigm: 1-on-1 DM vs. Supergroup Topics](#dual-interface-paradigm-1-on-1-dm-vs-supergroup-topics)
  - [Workspace Policy: Per-Topic Binding vs. Single-Project Lock](#workspace-policy-per-topic-binding-vs-single-project-lock)
  - [Available Telegram Commands](#available-telegram-commands)
  - [Voice Notes & Audio Transcription](#voice-notes--audio-transcription)
  - [Milestone Bubbles & Action Streaming](#milestone-bubbles--action-streaming)
- [🧩 Antigravity Workspace Plugin Integration](#-antigravity-workspace-plugin-integration)
- [🔄 Updating & Maintenance](#-updating--maintenance)
- [🛑 Uninstall & Teardown](#-uninstall--teardown)
- [🔧 Configuration & Troubleshooting](#-configuration--troubleshooting)
  - [Configuration Reference (`.env`)](#configuration-reference-env)
  - [Troubleshooting & FAQ](#troubleshooting--faq)
- [🧪 Testing & Contributing](#-testing--contributing)
- [📄 License](#-license)

---

## ⚡ Key Highlights

- **Native Antigravity CLI (`agy`) Execution**: Streams `agy` subprocesses directly (`stream-json`) with Linux `PR_SET_PDEATHSIG` process-group isolation — zero external LLM API keys needed.
- **Flexible DM & Group Topics**: Supports **Flat 1-on-1 DMs**, **Threaded 1-on-1 DMs** (Bot API 9.3+), and **Forum Supergroups** with isolated per-topic Sessions and queues.
- **Home Anchor + Per-Topic Workspace Binding**: Anchors state in `PROJECT_DIR/.gateway/state.db` while letting each topic bind to any folder under `WORKSPACE_ROOT` via `/bind` or `/new --dir` (or lock everything to one folder with `LOCK_SINGLE_PROJECT=true`).
- **Live Streaming & Auto-Artifacts**: Real-time `⚡`/`✅` reactions, 4s typing heartbeats, debounced action bubbles (`⚙️ Running: ...`), sub-goal milestone updates, block-aware Markdown chunking with HTML tag auto-repair, and automatic document/artifact uploads.
- **Voice Notes & Concurrency Guards**: Built-in `faster-whisper` Voice Transcriber (auto-unloads from RAM after `STT_IDLE_TTL=300` seconds), per-topic FIFO queues, global `MAX_CONCURRENT_AGENTS=2`, and `HTTPXRequest` retry resilience.

---

## ⚡ 3-Minute Quickstart

### Step 0: Prerequisites & Credentials

Every deployment tier needs these three things first:

1. **Telegram Bot Token from [@BotFather](https://t.me/BotFather)**:
   - Message [@BotFather](https://t.me/BotFather) → send `/newbot` → follow prompts to name your bot (username must end in `bot`).
   - Save the HTTP API token (e.g., `123456789:ABCdefGHIjklMNOpqrsTUVwxyz`).

2. **Numeric Telegram User ID from [@userinfobot](https://t.me/userinfobot)**:
   - Message [@userinfobot](https://t.me/userinfobot) → send `/start` → copy your numeric ID (e.g., `123456789`).
   > [!IMPORTANT]
   > **Do NOT enter your @username** (e.g., `@johndoe`). The Gateway enforces strict fail-closed security and requires numeric User IDs (authorizing each sender in both DMs and Supergroups). Entering an `@username` will cause the Gateway to silently ignore all incoming messages.

3. **Google Antigravity CLI (`agy`) & Python 3.10+**:
   ```bash
   agy --version
   python3 --version
   ```
   - *(Optional, if `agy` is not on `$PATH`)*: Set `AGY_BIN` in `.env` (e.g., `~/.local/bin/agy`).
   - *(Optional, for Voice Notes)*: Install `ffmpeg` (`sudo apt update && sudo apt install -y ffmpeg` on Ubuntu/Debian, or `brew install ffmpeg` on macOS).

---

### Tier 1 (Beginner): Direct Run

Best for trying `agy-telemote` locally in your terminal with live logs.

1. **Clone and install:**
   ```bash
   git clone https://github.com/satriyabajuhitam/agy-telemote.git agy-telemote
   cd agy-telemote
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e .
   ```
   *(For voice-note transcription, run `pip install -e ".[voice]"` instead.)*

2. **Create `.env`:**
   ```bash
   cp .env.example .env
   nano .env
   ```
   Minimal `.env` values:
   ```dotenv
   TELEGRAM_BOT_TOKEN="your_bot_token_here"
   TELEGRAM_ALLOWED_USERS="123456789"
   WORKSPACE_ROOT="~/agy-workspaces"
   PROJECT_DIR="~/agy-workspaces/default"
   ```
   > [!NOTE]
   > Workspaces default to `~/agy-workspaces`. Custom `/srv`-hosted deployments require explicit `WORKSPACE_ROOT` and `PROJECT_DIR` settings in `.env`.

3. **Start the Gateway:**
   ```bash
   python -m src.bot
   ```
   Open Telegram, send `/start` to your bot, and follow [Telegram User Guide](#-telegram-user-guide) to configure DM topics or a Supergroup if desired.

---

### Tier 2 (VPS Standalone): Automated Linux Background Service

Best for most single-bot Linux VPS setups running continuously under `systemd`.

1. **Run the interactive installer:**
   ```bash
   git clone https://github.com/satriyabajuhitam/agy-telemote.git agy-telemote
   cd agy-telemote
   ./install.sh
   ```
   The installer sets up `.venv`, installs dependencies, prompts for your Bot Token, Numeric User ID, `PROJECT_DIR`, and default model, writes `.env` (with `0600` permissions), and registers `agy-telemote.service`.

2. **Manage the service:**
   ```bash
   systemctl --user start agy-telemote
   systemctl --user status agy-telemote
   journalctl --user -u agy-telemote -f
   ```

   > [!TIP]
   > Enable user lingering on VPS hosts so the service keeps running after you close SSH:
   > ```bash
   > loginctl enable-linger $USER
   > ```

---

### Tier 3 (Advanced): Multi-Agent Fleet Coordinator

Use Tier 3 when you want **multiple independent Telegram bots** on one machine, each with its own `.env`, systemd unit (`agy-telemote@<slug>`), and `.gateway/state.db`.

1. **Provision a new agent with `manage.py`:**
   ```bash
   python3 manage.py new researcher \
     --token "123456789:ABCdefGHIjklMNOpqrsTUVwxyz" \
     --project-dir "~/agy-workspaces/deep-research" \
     --allowed-users "123456789" \
     --model "pro" \
     --create-project-dir
   ```
   *(Or run `python3 manage.py new researcher` without flags to answer interactively. `manage.py` automatically uses `.venv/bin/python` when `.venv` exists, or you can run `source .venv/bin/activate` first.)*

   What `manage.py new` does automatically:
   - Validates the bot token via Telegram `getMe` and checks that allowed user IDs are strictly numeric.
   - Verifies (or creates with `--create-project-dir`) the `PROJECT_DIR` and initializes `PROJECT_DIR/.gateway/` (`state.db`, `uploads/`, `.gitignore`).
   - Writes `environments/<slug>.env` (`ENABLE_VOICE=false` by default to conserve RAM) and enables/starts `agy-telemote@<slug>`.

   > [!NOTE]
   > - By default, each Tier 3 agent uses `--project-dir` as its **Home Anchor** (`LOCK_SINGLE_PROJECT=false`) and allows `/bind` or `/new --dir` inside `~/agy-workspaces`. Add `LOCK_SINGLE_PROJECT="true"` to `environments/<slug>.env` to lock an agent strictly to its own folder, or `ALLOW_DM_TOPICS="true"` if using Threaded 1-on-1 DM.
   > - Custom `/srv`-hosted deployments require explicit `WORKSPACE_ROOT` and `PROJECT_DIR` settings in `.env`.

2. **Lightweight Native Assistant Provisioning & Audit (Optional):**
   Use `--assistant` when provisioning a Git-backed Lightweight Native assistant workspace (defaulting `LOCK_SINGLE_PROJECT=true` unless `--no-lock-single-project` is passed, keeping `.env` in host configuration only, and auditing `.agents/rules/` compatibility). Pass `--strict` to fail closed on compatibility warnings, and inspect existing assistants read-only with `manage.py doctor <slug>`:
   ```bash
   python3 manage.py new researcher \
     --token "123456789:ABCdefGHIjklMNOpqrsTUVwxyz" \
     --project-dir "~/my-assistants/researcher" \
     --allowed-users "123456789" \
     --assistant \
     --lock-single-project \
     --strict

   python3 manage.py doctor <slug>
   python3 manage.py doctor <slug> --strict
   ```

3. **Fleet Lifecycle Commands:**
   ```bash
   ./manage.py list
   ./manage.py run <slug>
   ./manage.py start <slug>
   ./manage.py stop <slug>
   ./manage.py restart <slug>
   ./manage.py status <slug>
   ./manage.py logs <slug>
   ```

---

### Docker Compose (Container Deployment)

```bash
cp .env.example .env
nano .env
docker compose up -d --build
docker compose logs -f
```

---

## 📱 Telegram User Guide

### Dual-Interface Paradigm: 1-on-1 DM vs. Supergroup Topics

Once your Gateway is running, choose how you want to talk to the bot in Telegram:

| Mode | Where You Chat | Setup Needed in Telegram | Setup Needed in `.env` | Session Model |
|---|---|---|---|---|
| **Flat 1-on-1 DM (Fallback)** | Private DM with bot | None (default) | `TELEGRAM_ALLOWED_USERS="123456789"` | Single Continuous Session |
| **Threaded 1-on-1 DM (Recommended)** | Private DM with Topic tabs | `@BotFather`: enable **Threaded Mode** & **Allow users to create topics** | Add `ALLOW_DM_TOPICS="true"` | Multi-Topic Parallel Sessions |
| **Supergroup with Topics** | Private Group with Topics | Enable **Topics** + promote bot to **Admin** (*Manage Topics*) | `TELEGRAM_ALLOWED_USERS="123456789,..."` | Multi-Topic Parallel Sessions |

#### 1. Flat 1-on-1 DM (Fallback)
Works immediately out-of-the-box when `ALLOW_DM_TOPICS` is `false` (default) or Threaded Mode is disabled in `@BotFather`:
- Your entire DM acts as a **Single Continuous Session** anchored to `PROJECT_DIR`.
- Send `/new [title]` or `/clear` to reset the active Session in-place without touching project files.
- Send `/bind <target>` or `/new [title] --dir <target>` to switch the active DM Target Project to another folder under `WORKSPACE_ROOT` and start fresh.
- `/delete` is unavailable in flat DMs (Telegram Bot API cannot delete 1-on-1 chats); use `/clear` instead.

#### 2. Threaded 1-on-1 DM (Recommended)
With **Telegram Bot API 9.3 & 9.4**, you can get parallel Topic tabs directly inside your 1-on-1 DM with the bot. **Both** `@BotFather` and `.env` must be enabled:

1. **In [@BotFather](https://t.me/BotFather):**
   - Open `@BotFather` → `/mybots` → select your bot → **Bot Settings**.
   - Set **Threaded Mode** → **Enabled**.
   - Set **Allow users to create topics** → **Enabled** (needed for Telegram's **New Topic** button).
2. **In `.env` (or `environments/<slug>.env`):**
   ```dotenv
   TELEGRAM_ALLOWED_USERS="123456789"
   ALLOW_DM_TOPICS="true"
   ```
   > [!IMPORTANT]
   > Without `ALLOW_DM_TOPICS="true"` in `.env`, the Gateway intentionally keeps private DMs in Flat DM mode even if Threaded Mode is enabled in `@BotFather`. Restart the Gateway after updating `.env`.
3. **In Telegram DM:** Tap **New Topic** or run `/new <title>` (or `/new <title> --dir <project>`) to spawn isolated Topic Sessions. Use `/delete` inside a Topic to delete it and purge its Session from SQLite.

#### 3. Supergroup with Topics (Multi-Topic Parallel Sessions)
Best for team collaboration or managing parallel Topics in a dedicated private group:

1. **Create and configure the Telegram group:**
   - Create a **Private Group**.
   - Go to **Group Info → Edit → Topics** and toggle **Topics On** (this converts it into a Forum Supergroup).
   - Add your bot and promote it to **Administrator** with **Manage Topics** permission.
     - *Why Admin?* Admin rights allow the bot to create/rename/delete topics and read regular (non-slash) messages in the group. *(If you ever run the bot in a group without Admin rights, you must disable Group Privacy in `@BotFather` via `/setprivacy` → **Disable**).*
2. **Authorize users in `.env`:**
   ```dotenv
   # Comma-separated numeric User IDs of every member allowed to use the bot
   TELEGRAM_ALLOWED_USERS="123456789,987654321"
   ```
   - The Gateway checks each sender's numeric User ID (`effective_user.id`) in both DMs and Supergroups. *(Only add a negative chat/channel ID like `-1001234567890` if someone posts as an anonymous group admin or linked channel).*
3. **Important rule for the Root (`Overview / All` or `General`) tab:**
   - Prompts and `/bind` sent in the top-level Overview/General tab (`thread_id=0`) are blocked so tasks do not leak across threads. Open a specific Topic tab or run `/new [title]` first.

---

### Workspace Policy: Per-Topic Binding vs. Single-Project Lock

By default (`LOCK_SINGLE_PROJECT="false"`), `agy-telemote` uses the **Home Anchor + Per-Topic Binding** model:
- **`PROJECT_DIR`** (default `~/agy-workspaces/default`) is the **Home Anchor** storing `.gateway/state.db` and the default fallback workspace.
- **Per-Topic Binding**: Inside any Topic (or Flat DM), run `/bind <target>` or `/new [title] --dir <target>` to bind that thread to a different folder inside `WORKSPACE_ROOT` (`~/agy-workspaces`) or `ALLOWED_WORKSPACE_ROOTS`. Uploads in that topic go to `<bound_project>/.gateway/uploads/` with an auto-generated `.gitignore`.

#### How Forum Topics Function in Single-Project Mode
If you prefer every topic to work strictly inside one repository, set `LOCK_SINGLE_PROJECT="true"` in `.env`:
- **Zero Configuration per Topic:** Every topic created via `/new [title]` or Telegram's **New Topic** button is automatically bound to `PROJECT_DIR`.
- **Disabled Overrides:** `/bind` and `/new --dir` are disabled so topics cannot point outside `PROJECT_DIR`.
- **Shared Codebase, Isolated Sessions:** All topics edit the same `PROJECT_DIR` files and upload to `PROJECT_DIR/.gateway/uploads/`, while each Topic keeps its own isolated Session trajectory and model setting.

---

### Available Telegram Commands

#### ⚙️ Session & Workspace Management
- `/start`: Show bot welcome status, active Target Project, and quick tips.
- `/help`: Show operational guide and command reference.
- `/new [title]`: Start a new Topic Session (or reset the active Session in Flat 1-on-1 DM).
  - `/new [title] --dir <path>`: Start a Session bound to a target directory (relative shorthand under `WORKSPACE_ROOT`, `~/...`, or inside `ALLOWED_WORKSPACE_ROOTS`).
  - `/new [title] --dir <path> --create`: Create the directory if missing, bind it, and start the Session.
- `/bind`: Inspect the active Target Project, Home Anchor, and allowed containment roots (disabled when `LOCK_SINGLE_PROJECT=true`).
  - `/bind <target>`: Bind this Topic (or Flat DM) to an existing directory (prompts for confirmation if the directory does not exist yet).
  - `/bind <target> --create`: Create the directory under `WORKSPACE_ROOT` and bind immediately.
- `/model`: Choose AI model (`flash_lite`, `flash`, `pro`) via inline buttons.
- `/effort`: Configure reasoning effort (`low`, `medium`, `high`).
- `/title <name>`: Rename the current forum topic and sync its Session title.
- `/clear`: Reset the active Session trajectory in this Topic.
- `/stop`: Cancel the active agent Turn or flush the Topic Queue.
- `/status`: Show active Target Project, Home Anchor, Session ID/model, CPU/RAM/disk usage, queue state, and Voice Transcriber status.
- `/delete`: Delete the current Topic and permanently purge its Session memory from SQLite.

#### 🧠 Antigravity Slash Commands
- `/goal`: Autonomous long-running execution mode.
- `/schedule`: Schedule reminders or recurring cron jobs.
- `/plan`: Plan implementation strategy before coding.
- `/browser`: Research and retrieve web pages via agent.
- `/boost`: Deep reasoning and multi-perspective verification.
- `/grill_me`: Interactive interview to refine requirements.
- `/teamwork`: Execute task with parallel subagents.
- `/learn`: Record and persist project-specific conventions.

---

### Voice Notes & Audio Transcription

Send a voice note in any Topic or DM. The Gateway downloads the audio, transcribes it locally with `faster-whisper`, echoes the transcription, and dispatches it as a prompt. To save RAM on VPS hosts, the Voice Transcriber unloads model weights automatically after 300 seconds (`STT_IDLE_TTL = 300`) of idle time.

---

### Milestone Bubbles & Action Streaming

During execution, `agy-telemote` shows live feedback: `⚡` reaction on receipt → `✅` on completion, 4.0s typing heartbeat, debounced action status bubbles (`⚙️ Running: ...`), sub-goal milestone updates, block-aware message chunking with HTML tag auto-repair, and automatic Telegram document uploads for generated artifacts.

---

## 🧩 Antigravity Workspace Plugin Integration

When you run `manage.py attach`, `agy-telemote` installs a workspace plugin into `PROJECT_DIR/.agents/plugins/agy-telemote/` (`plugin.json`, `skills/telemote-ops/`, `rules/`) so the Antigravity agent can inspect gateway health, read logs, and restart its daemon.

```text
Telegram (DM / Forum Supergroup)
        │
        ▼
agy-telemote Gateway (TurnRunner + FastSTT)
        │  writes state to PROJECT_DIR/.gateway/state.db
        ▼
Target Project Workspace (PROJECT_DIR or per-topic bound dir)
  ├── .agents/plugins/agy-telemote/   (auto-discovered by agy)
  └── .gateway/                       (state.db, uploads/, .gitignore)
```

To attach an existing project directory to a dedicated agent instance:
```bash
python3 manage.py attach ~/agy-workspaces/my-app \
  --slug my-agent \
  --token "123456789:ABCdefGHIjklMNOpqrsTUVwxyz" \
  --allowed-users "123456789"
```

To attach a Lightweight Native personal assistant workspace (storing `.env` exclusively in `~/.config/agy-telemote/<slug>.env` or `environments/<slug>.env`, excluding Reserved Hub Directories `shared/` and `exchange/`, defaulting `LOCK_SINGLE_PROJECT=true`, and optionally enabling/starting `agy-telemote@<slug>` with `--start`):
```bash
python3 manage.py attach ~/my-assistants/researcher \
  --slug researcher \
  --token "123456789:ABCdefGHIjklMNOpqrsTUVwxyz" \
  --allowed-users "123456789" \
  --assistant \
  --lock-single-project \
  --strict \
  --start
```

---

## 🔄 Updating & Maintenance

Pull latest code, update dependencies, apply SQLite migrations, and restart services automatically:

```bash
# Update repository and restart active services
python3 manage.py update

# Update repository and restart a specific agent instance
python3 manage.py update --slug researcher
```

For standalone Tier 2 setups using `agy-telemote.service`:
```bash
git pull --ff-only origin main
systemctl --user restart agy-telemote
```

---

## 🛑 Uninstall & Teardown

### Decommissioning a Fleet Agent (`manage.py`)
```bash
# Remove systemd unit and env config (keeps project files)
python3 manage.py teardown researcher

# Also permanently purge .gateway/state.db and uploads
python3 manage.py teardown researcher --purge-data --non-interactive
```

### Resetting Session State Only
- **Single Topic:** Send `/delete` inside that Topic.
- **Full Agent Reset:**
  ```bash
  rm -f /path/to/target/project/.gateway/state.db*
  rm -rf /path/to/target/project/.gateway/uploads/*
  ```

### Complete Host Uninstallation
```bash
systemctl --user disable --now agy-telemote
rm -f ~/.config/systemd/user/agy-telemote.service ~/.config/systemd/user/agy-telemote@.service
systemctl --user daemon-reload
rm -rf ~/.config/agy-telemote
```

---

## 🔧 Configuration & Troubleshooting

### Configuration Reference (`.env`)

| Variable | Default | Description |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | *Required* | Telegram Bot API token from `@BotFather`. |
| `TELEGRAM_ALLOWED_USERS` | *Required* | Comma-separated allowed numeric Telegram User IDs (fail-closed authorization across DMs and Supergroups). |
| `WORKSPACE_ROOT` | `~/agy-workspaces` | Root directory hosting target projects and per-topic workspace bindings. |
| `PROJECT_DIR` | `~/agy-workspaces/default` | Default Target Project and Home Anchor hosting `.gateway/state.db` (locked strictly only when `LOCK_SINGLE_PROJECT=true`). |
| `ALLOWED_WORKSPACE_ROOTS` | *Empty* | Comma-separated allowed workspace root directories outside `WORKSPACE_ROOT`. |
| `LOCK_SINGLE_PROJECT` | `false` | When `true`, locks all topics strictly to `PROJECT_DIR` and disables `/bind` and `--dir`. |
| `ASSISTANT_HUB_ROOT` | *Empty* (auto-detected via `shared/USER.md`) | Root directory containing Lightweight Native assistant workspaces; enables Reserved Hub Directory guards (`shared/`, `exchange/`). |
| `EXCHANGE_DIR` | *Empty* (bounded sibling auto-discovery) | Explicit Exchange Directory for cross-agent Deliverable Artifacts; defaults to `<working_dir.parent>/exchange/` inside verified Assistant Hubs. |
| `ALLOW_DM_TOPICS` | `false` | When `true`, enables Threaded 1-on-1 DM topic tabs when **Threaded Mode** is also enabled in `@BotFather`. |
| `DEFAULT_MODEL` | `flash` | Default model tier (`flash_lite`, `flash`, `pro`). |
| `MAX_CONCURRENT_AGENTS` | `2` | Maximum concurrent agent execution turns across all topics. |
| `AGY_AGENT` | *None* | Active agent slug for multi-agent fleet deployments (`agy-telemote@<slug>`). |
| `AGY_ENV_FILE` | *None* | Explicit `.env` file path overriding default resolution order. |
| `AGY_BIN` | `~/.local/bin/agy` | Custom path to Google Antigravity CLI executable. |
| `BRAIN_DIR` | `~/.gemini/antigravity-cli/brain` | Custom path to Antigravity CLI brain cache directory. |
| `ANTIGRAVITY_LS_ADDRESS` | *Auto-detected* | Explicit Language Server address (`host:port`) for Antigravity RPC communication. |
| `ANTIGRAVITY_CSRF_TOKEN` | *Auto-detected* | CSRF token for Antigravity daemon RPC communication. |
| `ENABLE_VOICE` | `True` | Enable (`True`) or disable (`False`) local Voice Transcriber. |
| `WHISPER_MODEL` | `base` | Whisper model size (`tiny`, `base`, `small`, `medium`, `large-v3`). |
| `WHISPER_DEVICE` | `cpu` | Whisper inference device (`cpu`, `cuda`). |
| `WHISPER_COMPUTE_TYPE` | `int8` | Whisper quantization type (`int8`, `float16`, `float32`). |
| `STT_IDLE_TTL` | `300` | Voice Transcriber idle watchdog timeout in seconds before unloading RAM. |
| `DB_PATH` | `${PROJECT_DIR}/.gateway/state.db` | Custom path to agent SQLite state database. |
| `LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

---

### Troubleshooting & FAQ

#### 1. Bot is silent or ignores messages in DM or Supergroup
- **Unauthorized User ID:** You put `@username` instead of your numeric ID, or the sender's numeric User ID is missing from `TELEGRAM_ALLOWED_USERS`. Get your ID from [@userinfobot](https://t.me/userinfobot), set `TELEGRAM_ALLOWED_USERS="123456789"`, and restart the Gateway.
- **Supergroup messages ignored:** Ensure the bot is promoted to **Administrator** (with *Manage Topics*) in the Supergroup, or disable Group Privacy in `@BotFather` (`/setprivacy` → **Disable**).
- **Threaded DM tabs not appearing:** Enabling *Threaded Mode* in `@BotFather` alone is not enough — set `ALLOW_DM_TOPICS="true"` in `.env` and restart the Gateway.

#### 2. Voice notes fail to transcribe
- Install `ffmpeg` (`sudo apt install -y ffmpeg` or `brew install ffmpeg`), install voice extras (`pip install -e ".[voice]"`), and ensure `ENABLE_VOICE="True"` in `.env`.

#### 3. Subprocess Runner fails with `FileNotFoundError: agy`
- Check `agy --version` in your shell and set the explicit binary path in `.env`: `AGY_BIN="/home/youruser/.local/bin/agy"`.

#### 4. Background service stops after SSH logout
- Enable systemd user lingering and verify:
  ```bash
  loginctl enable-linger $USER
  loginctl show-user $USER --property=Linger
  ```

#### 5. Telegram `409 Conflict: Terminated by other getUpdates request`
- Two gateway processes are polling with the same Bot Token. Stop the background service before running in foreground:
  ```bash
  systemctl --user stop agy-telemote
  # or for Tier 3:
  python3 manage.py stop researcher
  ```

#### 6. Telegram `409 Conflict: can't use getUpdates method while webhook is active`
- Remove the old webhook first, then restart the Gateway:
  ```bash
  curl -s "https://api.telegram.org/bot<TELEGRAM_BOT_TOKEN>/deleteWebhook?drop_pending_updates=true"
  ```

#### 7. Network timeouts and retry connection tuning
- The Gateway uses `HTTPXRequest` connection pooling with 20s timeouts and 3x retries. If timeouts persist, check VPS DNS (`/etc/resolv.conf`) and test connectivity:
  ```bash
  curl -Iv https://api.telegram.org
  ```

#### 8. Restrict file permissions on secrets and state databases
```bash
chmod 600 .env environments/*.env 2>/dev/null || true
chmod 700 ~/.config/agy-telemote 2>/dev/null || true
chmod 700 /path/to/project/.gateway
chmod 600 /path/to/project/.gateway/state.db* 2>/dev/null || true
```

---

## 🧪 Testing & Contributing

```bash
.venv/bin/pytest
.venv/bin/ruff check src tests
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [DECISIONS.md](DECISIONS.md), and [docs/ROADMAP.md](docs/ROADMAP.md).

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).
