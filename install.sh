#!/bin/bash
set -e

check_prerequisites() {
    local has_errors=0

    if [ ! -f "requirements.txt" ]; then
        echo "❌ Error: Harap jalankan script ini dari dalam direktori root project agy-telemote."
        has_errors=1
    fi

    # Portable redirection (POSIX sh & bash compatible): avoid &> backgrounding in dash
    if ! command -v python3 >/dev/null 2>&1; then
        echo "❌ Error: python3 tidak ditemukan."
        echo "   Harap pasang Python 3.10 atau lebih baru:"
        echo "   - Ubuntu / Debian: sudo apt update && sudo apt install -y python3 python3-venv python3-pip"
        echo "   - macOS:          brew install python@3.12"
        has_errors=1
    else
        local py_ver
        local py_ok
        py_ver=$(python3 -c 'import sys; print("%d.%d" % (sys.version_info.major, sys.version_info.minor))' 2>/dev/null || echo "0.0")
        py_ok=$(python3 -c 'import sys; print(int(sys.version_info >= (3, 10)))' 2>/dev/null || echo "0")
        # String comparison: shields against non-integer startup banners if python wrapper is instrumented
        if [ "$py_ok" != "1" ]; then
            echo "❌ Error: Python versi 3.10+ diperlukan (terdeteksi versi $py_ver)."
            echo "   Harap pasang / upgrade Python ke versi 3.10 atau lebih baru:"
            echo "   - Ubuntu / Debian: sudo apt update && sudo apt install -y python3 python3-venv python3-pip"
            echo "   - macOS:          brew install python@3.12"
            has_errors=1
        else
            echo "✅ Terdeteksi Python $py_ver (memenuhi syarat >= 3.10)."
        fi
    fi

    local agy_ok=0
    local agy_display=""
    if [ -n "${AGY_BIN:-}" ]; then
        # Expand tilde portably when callers provide unexpanded paths like AGY_BIN="~/bin/agy"
        local agy_expanded="$AGY_BIN"
        case "$AGY_BIN" in
            \~/*) agy_expanded="${HOME:-}${AGY_BIN#\~}" ;;
        esac
        agy_display="$AGY_BIN"
        if [ -x "$agy_expanded" ] || command -v "$AGY_BIN" >/dev/null 2>&1; then
            agy_ok=1
        fi
    else
        agy_display="${HOME:-~}/.local/bin/agy"
        if [ -x "${HOME:-}/.local/bin/agy" ] || command -v agy >/dev/null 2>&1; then
            agy_ok=1
        fi
    fi

    if [ "$agy_ok" -ne 1 ]; then
        echo "❌ Error: Antigravity CLI ('agy') tidak ditemukan di $agy_display atau \$PATH."
        echo "   Google Antigravity CLI wajib terpasang sebelum memulai bot."
        echo "   Instruksi instalasi Google Antigravity CLI:"
        echo "   - Ubuntu / Debian / Linux: curl -fsSL https://antigravity.google/install.sh | bash"
        echo "   - macOS:                   brew install antigravity || curl -fsSL https://antigravity.google/install.sh | bash"
        echo "   - Custom path:             export AGY_BIN=\"/path/to/agy\""
        has_errors=1
    else
        echo "✅ Antigravity CLI terdeteksi."
    fi

    if ! command -v ffmpeg >/dev/null 2>&1; then
        echo "⚠️  Peringatan: ffmpeg tidak ditemukan. Transkripsi voice-note membutuhkan ffmpeg."
        echo "   Instruksi instalasi ffmpeg (opsional):"
        echo "   - Ubuntu / Debian: sudo apt update && sudo apt install -y ffmpeg"
        echo "   - macOS:          brew install ffmpeg"
    else
        echo "✅ ffmpeg terdeteksi."
    fi

    if [ "$has_errors" -ne 0 ]; then
        return 1
    fi
    return 0
}

setup_env() {
    local env_file="${1:-.env}"
    local example_file="${2:-.env.example}"

    if [ ! -f "$env_file" ]; then
        echo "📝 Menyalin template $example_file ke $env_file..."
        cp "$example_file" "$env_file"
        echo "⚠️ PENTING: Silakan buka file $env_file dan konfigurasi TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_USERS, serta PROJECT_DIR Anda sebelum menjalankan bot."
    else
        echo "✅ File $env_file sudah ada."
        if ! grep -q "^PROJECT_DIR=" "$env_file"; then
            echo "⚠️  Peringatan: Variabel PROJECT_DIR belum ditemukan di $env_file. Pastikan untuk menambahkannya (contoh: PROJECT_DIR=~/agy-workspaces/default)."
        fi
    fi

    chmod 600 "$env_file"
}

# Sourcing guard: allow check_prerequisites and setup_env to be imported without executing install steps
if [ -z "${BASH_SOURCE:-}" ] || [ "${BASH_SOURCE:-}" = "${0}" ]; then
    echo "🚀 Memulai Instalasi Antigravity Telemote..."
    check_prerequisites "$@" || exit 1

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
setup_env ".env" ".env.example"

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

# 5. Pasang Systemd User Service (jika didukung)
SYSTEMD_AVAILABLE=false
if command -v systemctl >/dev/null 2>&1 && systemctl --user status >/dev/null 2>&1; then
    SYSTEMD_AVAILABLE=true
fi

if [ "$SYSTEMD_AVAILABLE" = true ]; then
    echo "🔗 Mendaftarkan template systemd user service..."
    mkdir -p ~/.config/systemd/user/
    cp systemd/agy-telemote.service ~/.config/systemd/user/
    sed -e "s|@REPO_DIR@|${REPO_DIR}|g" -e "s|@PYTHON_BIN@|${PYTHON_BIN}|g" systemd/agy-telemote@.service > ~/.config/systemd/user/agy-telemote@.service
    systemctl --user daemon-reload
    if command -v loginctl >/dev/null 2>&1; then
        loginctl enable-linger "$USER" 2>/dev/null || true
    fi
    echo "✅ Template systemd user service terpasang."
else
    echo "ℹ️  Lingkungan systemd user tidak aktif (e.g. Docker, container, atau non-systemd host)."
    echo "   File service disimpan di systemd/agy-telemote.service dan systemd/agy-telemote@.service."
fi

enable_standalone_service() {
    if [ "$SYSTEMD_AVAILABLE" = true ]; then
        systemctl --user enable agy-telemote.service
        echo "✅ Unit standalone agy-telemote.service diaktifkan."
    fi
}

print_tier2_next_steps() {
    echo "=========================================================="
    echo "🎉 Instalasi Selesai (Tier 2 Standalone)!"
    echo ""
    echo "👉 Langkah Berikutnya:"
    echo "1. Edit konfigurasi bot: nano .env"
    echo "   (Pastikan TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_USERS, dan PROJECT_DIR sudah sesuai)"
    if [ "$SYSTEMD_AVAILABLE" = true ]; then
        echo "2. Mulai bot (Systemd): systemctl --user start agy-telemote"
        echo "3. Cek log:             journalctl --user -u agy-telemote -f"
    else
        echo "2. Mulai bot secara langsung:"
        echo "   source .venv/bin/activate && python -m src.bot"
        echo "   (Atau gunakan Docker: docker compose up -d)"
    fi
    echo "=========================================================="
}

print_manual_tier3_next_steps() {
    echo "=========================================================="
    echo "🎉 Instalasi Dasar Selesai!"
    echo ""
    echo "👉 Langkah Berikutnya (Tier 3 Multi-Agent / Personal Assistant):"
    echo "1. Buat instance baru:   ./.venv/bin/python manage.py new <slug>"
    echo "   Atau attach workspace: ./.venv/bin/python manage.py attach <target_dir> --assistant --start"
    echo "2. Cek status fleet:     ./.venv/bin/python manage.py list"
    echo "=========================================================="
}

if [ "$#" -gt 0 ]; then
    echo "🧙 Menjalankan setup Tier 3 via manage.py new..."
    ./.venv/bin/python manage.py new "$@"
elif [ -t 0 ]; then
    echo ""
    echo "Pilih mode setup yang ingin digunakan:"
    echo "  1) Tier 2 Standalone (1 bot utama via .env -> agy-telemote.service) [default]"
    echo "  2) Tier 3 Multi-Agent / Personal Assistant (jalankan wizard manage.py new)"
    echo "  3) Selesai (saya akan menjalankan manage.py new / manage.py attach manual)"
    printf "Pilihan [1]: "
    read -r setup_choice || setup_choice="1"
    case "${setup_choice:-1}" in
        2)
            echo "🧙 Memulai interactive setup wizard (Tier 3)..."
            ./.venv/bin/python manage.py new
            ;;
        3)
            print_manual_tier3_next_steps
            ;;
        *)
            enable_standalone_service
            print_tier2_next_steps
            ;;
    esac
else
    enable_standalone_service
    print_tier2_next_steps
fi
fi

