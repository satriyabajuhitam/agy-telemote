#!/bin/bash
set -e

echo "🚀 Memulai Instalasi Antigravity Telegram Gateway..."

# Pastikan berada di dalam direktori project
if [ ! -f "requirements.txt" ]; then
    echo "❌ Error: Harap jalankan script ini dari dalam direktori root project tele-gateway."
    exit 1
fi

# 1. Setup Virtual Environment
if [ ! -d ".venv" ]; then
    echo "📦 Membuat virtual environment (venv)..."
    python3 -m venv .venv
else
    echo "📦 Virtual environment sudah ada."
fi

# 2. Install Dependensi
echo "📥 Mengunduh dependensi (ini mungkin memakan waktu untuk mendownload faster-whisper)..."
./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt

# 3. Setup .env file
if [ ! -f ".env" ]; then
    echo "📝 Menyalin template .env.example ke .env..."
    cp .env.example .env
    echo "⚠️ PENTING: Silakan buka file .env dan isi TELEGRAM_BOT_TOKEN dan TELEGRAM_ALLOWED_USERS Anda sebelum menjalankan bot."
else
    echo "✅ File .env sudah ada."
fi

chmod 600 .env

# 4. Generate Systemd Service File Dinamis
echo "⚙️  Membuat file systemd service..."
mkdir -p systemd
cat > systemd/agy-telegram.service <<EOF
[Unit]
Description=Antigravity Telegram Gateway (tele-gateway)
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

# 5. Pasang Systemd User Service
echo "🔗 Mendaftarkan systemd user service..."
mkdir -p ~/.config/systemd/user/
cp systemd/agy-telegram.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable agy-telegram.service
loginctl enable-linger "$USER"

echo "=========================================================="
echo "🎉 Instalasi Selesai!"
echo ""
echo "👉 Langkah Berikutnya:"
echo "1. Edit konfigurasi bot Anda: nano .env"
echo "   (Pastikan TELEGRAM_BOT_TOKEN dan TELEGRAM_ALLOWED_USERS terisi)"
echo "2. Mulai bot: systemctl --user start agy-telegram"
echo "3. Cek log: journalctl --user -u agy-telegram -f"
echo "=========================================================="
