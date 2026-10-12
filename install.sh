#!/bin/bash
set -e

echo "🚀 Memulai Instalasi Antigravity Telemote..."

# 0. Verifikasi direktori & dependensi dasar
if [ ! -f "requirements.txt" ]; then
    echo "❌ Error: Harap jalankan script ini dari dalam direktori root project agy-telemote."
    exit 1
fi

# Cek versi python
if ! command -v python3 &>/dev/null; then
    echo "❌ Error: python3 tidak ditemukan. Harap install Python 3.10 atau lebih baru."
    exit 1
fi

PY_VER=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
PY_OK=$(python3 -c 'import sys; print(int(sys.version_info >= (3, 10)))')
if [ "$PY_OK" -ne 1 ]; then
    echo "❌ Error: Python versi 3.10+ diperlukan (terdeteksi versi $PY_VER)."
    exit 1
fi
echo "✅ Terdeteksi Python $PY_VER (memenuhi syarat >= 3.10)."

# Cek ffmpeg opsional (untuk voice notes)
if ! command -v ffmpeg &>/dev/null; then
    echo "⚠️  Peringatan: ffmpeg tidak ditemukan. Transkripsi voice-note membutuhkan ffmpeg."
    echo "   (Anda bisa menginstallnya nanti: sudo apt install -y ffmpeg)"
else
    echo "✅ ffmpeg terdeteksi."
fi

# Cek Google Antigravity CLI binary
AGY_BIN_PATH="${AGY_BIN:-$HOME/.local/bin/agy}"
if [ ! -x "$AGY_BIN_PATH" ] && ! command -v agy &>/dev/null; then
    echo "⚠️  Peringatan: Antigravity CLI ('agy') tidak ditemukan di $AGY_BIN_PATH atau \$PATH."
    echo "   Pastikan Google Antigravity CLI telah terpasang sebelum memulai bot."
else
    echo "✅ Antigravity CLI terdeteksi."
fi

# 1. Setup Virtual Environment
if [ ! -d ".venv" ]; then
    echo "📦 Membuat virtual environment (.venv)..."
    python3 -m venv .venv
else
    echo "📦 Virtual environment (.venv) sudah ada."
fi

# 2. Install Dependensi
echo "📥 Mengunduh dependensi (termasuk faster-whisper)..."
./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt

# 3. Setup .env file
if [ ! -f ".env" ]; then
    echo "📝 Menyalin template .env.example ke .env..."
    cp .env.example .env
    echo "⚠️ PENTING: Silakan buka file .env dan konfigurasi TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_USERS, serta PROJECT_DIR Anda sebelum menjalankan bot."
else
    echo "✅ File .env sudah ada."
    if ! grep -q "^PROJECT_DIR=" .env; then
        echo "⚠️  Peringatan: Variabel PROJECT_DIR belum ditemukan di .env. Pastikan untuk menambahkannya (contoh: PROJECT_DIR=/srv/agy-workspaces/tele-space)."
    fi
fi

chmod 600 .env

# 4. Generate Systemd Service File Dinamis
echo "⚙️  Membuat template systemd service..."
mkdir -p systemd
cat > systemd/agy-telemote.service <<EOF
[Unit]
Description=Antigravity Telemote (agy-telemote)
After=network.target

[Service]
Type=simple
WorkingDirectory=$(pwd)
ExecStart=$(pwd)/.venv/bin/python -m src.bot
Restart=always
RestartSec=5
EnvironmentFile=$(pwd)/.env

[Install]
WantedBy=default.target
EOF

REPO_DIR="$(pwd)"
PYTHON_BIN="$(pwd)/.venv/bin/python"
cat > systemd/agy-telemote@.service <<EOF
[Unit]
Description=Antigravity Telemote Gateway - Agent: %I
After=network.target

[Service]
Type=simple
WorkingDirectory=${REPO_DIR}
Environment=AGY_AGENT=%I
EnvironmentFile=-%h/.config/agy-telemote/%I.env
EnvironmentFile=-${REPO_DIR}/environments/%I.env
ExecStart=${PYTHON_BIN} -m src.bot
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF

# 5. Pasang Systemd User Service (jika didukung)
SYSTEMD_AVAILABLE=false
if command -v systemctl &>/dev/null && systemctl --user status &>/dev/null; then
    SYSTEMD_AVAILABLE=true
fi

if [ "$SYSTEMD_AVAILABLE" = true ]; then
    echo "🔗 Mendaftarkan systemd user service..."
    mkdir -p ~/.config/systemd/user/
    cp systemd/agy-telemote.service ~/.config/systemd/user/
    cp systemd/agy-telemote@.service ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user enable agy-telemote.service
    if command -v loginctl &>/dev/null; then
        loginctl enable-linger "$USER" 2>/dev/null || true
    fi
    echo "✅ Service systemd berhasil dipasang."
else
    echo "ℹ️  Lingkungan systemd user tidak aktif (e.g. Docker, container, atau non-systemd host)."
    echo "   File service disimpan di systemd/agy-telemote.service dan systemd/agy-telemote@.service."
fi

echo "=========================================================="
echo "🎉 Instalasi Selesai!"
echo ""
echo "👉 Langkah Berikutnya:"
echo "1. Edit konfigurasi bot: nano .env"
echo "   (Pastikan TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_USERS, dan PROJECT_DIR sudah sesuai)"
if [ "$SYSTEMD_AVAILABLE" = true ]; then
    echo "2. Mulai bot (Systemd):"
    echo "   - Standalone:   systemctl --user start agy-telemote"
    echo "   - Multi-agent:  systemctl --user start agy-telemote@<agent-slug>"
    echo "3. Cek log:"
    echo "   - Standalone:   journalctl --user -u agy-telemote -f"
    echo "   - Multi-agent:  journalctl --user -u agy-telemote@<agent-slug> -f"
else
    echo "2. Mulai bot secara langsung:"
    echo "   source .venv/bin/activate && python -m src.bot"
    echo "   (Atau gunakan Docker: docker compose up -d)"
fi
echo "=========================================================="
