# Antigravity Telegram Gateway (`tele-gateway`)

Gateway kontrol jarak jauh (*remote-control*) native untuk Google Antigravity AI Agent langsung dari Telegram DM menggunakan Telegram Forum Topics (Bot API 9.x).

---

## ⚡ Fitur Utama

1. **Zero External AI Keys (Native Runtime)**
   - Berkomunikasi langsung dengan daemon Antigravity Language Server (`localhost:43537`) melalui CLI `agentapi` dan Connect-RPC.
   - Manajemen project dinamis: otomatis membaca atau membuat Project ID di `~/.gemini/config/projects/` berdasarkan workspace.

2. **Telegram DM Forum Topics (Multi-Thread Sessions)**
   - Menggunakan mode forum di chat pribadi (1-on-1 private chat with topics).
   - Setiap forum topic mewakili satu sesi kerja mandiri dengan context history terisolasi.
   - **Sinkronisasi 2 Arah Penuh**:
     - **Auto Thread Creation**: Memanggil `/new <nama>` atau `/bind <nama>` otomatis membuat forum topic baru di Telegram.
     - **Native Button Adoption**: Tap tombol bawaan *New Topic* di Telegram untuk memilih dan menghubungkan workspace via inline buttons.
     - **Auto Rename Sync**: Mengubah nama topic di setting Telegram otomatis menyinkronkan nama ke database.
     - **Real-time Session Purging**: Menghapus thread di Telegram (via `/delete` atau swipe delete manual) otomatis memanggil RPC `DeleteCascadeTrajectory` untuk membersihkan sesi di Remote-Antigravity UI secara real-time.
     - **Periodic Auto-Pruner**: Background worker (setiap 30s) mendeteksi dan membersihkan thread yang dihapus.

3. **On-Device Speech-to-Text (Local CPU STT)**
   - Mendukung input suara (Voice Note) langsung di Telegram.
   - Transkripsi suara dilakukan secara lokal di CPU server menggunakan `faster-whisper` (`int8`), tanpa mengirim data audio ke server pihak ketiga.

4. **Heartbeat Typing Indicator**
   - Mengirim status `ChatAction.TYPING` secara periodik selama agent berpikir/mengeksekusi perintah, tanpa membocorkan raw tool output internal.

5. **Daemon Service (Systemd User Unit)**
   - Dikelola sebagai background service `agy-telegram.service` di bawah systemd user session dengan auto-restart on failure.

## 🚀 Instalasi & Quick Start

### Prasyarat
- Server Linux dengan instalasi **Google Antigravity CLI** (`agy`) yang sudah terkonfigurasi.
- Python 3.10+ & paket `python3-venv`.
- Token bot Telegram (dapatkan dari [@BotFather](https://t.me/BotFather)).

### Cara Install

1. **Clone repositori ini:**
   ```bash
   git clone <URL_REPO> tele-gateway
   cd tele-gateway
   ```

2. **Jalankan Script Instalasi Otomatis:**
   ```bash
   ./install.sh
   ```
   Script ini akan membuat *virtual environment*, mengunduh dependensi (termasuk model STT), dan membuat profil systemd yang disesuaikan dengan path direktori saat ini.

3. **Konfigurasi `.env`:**
   Buka file `.env` yang baru dibuat dan isi kredensial Telegram Anda:
   ```bash
   nano .env
   # Isi TELEGRAM_BOT_TOKEN="xxxx"
   # Isi TELEGRAM_ALLOWED_USERS="id_telegram_anda"
   ```

4. **Nyalakan Service Bot:**
   ```bash
   systemctl --user start agy-telegram
   systemctl --user status agy-telegram
   ```

---

## 📁 Struktur Direktori

```text
tele-gateway/
├── .env.example              # Template konfigurasi environment
├── .gitignore                # File gitignore (mengabaikan .env, DB, venv, dll)
├── gateway.db                # Database SQLite lokal (topic metadata & bindings)
├── README.md                 # Dokumentasi gateway
├── requirements.txt          # Dependensi Python
├── scratch/                  # Skrip verifikasi empiris & unit tests
├── src/
│   ├── __init__.py
│   ├── agentapi.py           # Wrapper runtime agentapi & RPC DeleteCascadeTrajectory
│   ├── bot.py                # Entrypoint Telegram application & job scheduler
│   ├── config.py             # Resolusi konfigurasi, path, project ID, dan env
│   ├── db.py                 # Abstraksi async SQLite database (aiosqlite)
│   ├── stt.py                # Engine Faster-Whisper untuk audio voice note
│   └── handlers/
│       ├── __init__.py
│       ├── commands.py       # Handler command (/start, /new, /bind, /delete, dll)
│       ├── messages.py       # Router pesan teks, voice note, & dokumen
│       └── topics.py         # Handler event native forum topic Telegram
└── systemd/
    └── agy-telegram.service  # Definisi service systemd user
```

---

## 🛠️ Konfigurasi Environment (`.env`)

```ini
# Telegram Bot Credentials
TELEGRAM_BOT_TOKEN="<bot_token_from_botfather>"
TELEGRAM_ALLOWED_USERS="<your_telegram_user_id>"

# Antigravity Settings
DEFAULT_WORKSPACE_ROOT="/srv/agy-workspaces"
DEFAULT_MODEL="flash"  # flash_lite, flash, pro

# Antigravity Daemon Auth
ANTIGRAVITY_LS_ADDRESS="localhost:43537"
ANTIGRAVITY_CSRF_TOKEN="<csrf_token>"

# Local Voice Note STT (faster-whisper)
WHISPER_MODEL="base"
WHISPER_DEVICE="cpu"
WHISPER_COMPUTE_TYPE="int8"

# Logging
LOG_LEVEL="INFO"
```

---

## 📜 Daftar Perintah Bot

| Perintah | Deskripsi |
|---|---|
| `/start` | Tampilkan overview bot dan ringkasan fitur |
| `/help` | Panduan lengkap gestur dan penggunaan Telegram gateway |
| `/new <nama>` | Buat folder workspace baru di VPS & buka topic baru di Telegram |
| `/bind <folder>` | Buka topic baru untuk folder workspace yang sudah ada |
| `/delete` | Hapus thread topic Telegram & bersihkan sesi di Remote-Antigravity |
| `/model` | Ganti tier model AI (`flash_lite`, `flash`, `pro`) via inline buttons |
| `/clear` | Reset riwayat percakapan di topic saat ini |
| `/stop` | Batalkan eksekusi task agent yang sedang aktif |
| `/list` | Tampilkan daftar workspace/topic aktif (auto-prune dead topics) |
| `/status` | Monitor beban resource VPS (CPU, RAM, Disk, Active Tasks) |

---

## 🚀 Pengelolaan Service (Systemd)

```bash
# Cek status service
systemctl --user status agy-telegram

# Restart service
systemctl --user restart agy-telegram

# Cek logs real-time
journalctl --user -u agy-telegram -f
```
