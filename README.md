# Antigravity Telegram Gateway (`tele-gateway`)

Gateway kontrol jarak jauh (*remote-control*) native untuk Google Antigravity AI Agent langsung dari Telegram DM menggunakan Telegram Forum Topics (Bot API 9.x).

---

## ⚡ Fitur Utama

1. **Zero External AI Keys (Native Runtime)**
   - Berkomunikasi langsung dengan daemon Antigravity Language Server secara otomatis via penemuan rute (_log discovery_ & `/proc` scan).
   - Manajemen project dinamis: otomatis membaca atau membuat Project ID di `~/.gemini/config/projects/` berdasarkan workspace Anda.

2. **Telegram DM Forum Topics (Multi-Thread Sessions)**
   - Menggunakan mode forum di chat pribadi (*1-on-1 private chat with topics*).
   - Setiap *forum topic* mewakili satu sesi kerja mandiri dengan *context history* terisolasi dan *workspace* terpisah.
   - **Sinkronisasi 2 Arah Penuh**:
     - Memanggil `/create`, `/new`, atau `/bind` otomatis membuat *forum topic* baru.
     - Menghapus *thread* di Telegram (swipe hapus) otomatis membersihkan memori dan *trajectory* agen di sisi server (via *Periodic Auto-Pruner*).

3. **Live Action Streaming & Artifact Auto-Delivery (BARU)** 🚀
   - **Real-Time UX**: Tidak perlu menatap layar kosong! Telegram akan memperbarui pesan secara _live_ (`⏳ Agent sedang bekerja... 🛠️ Mengeksekusi: File edit`) setiap kali agen mengeksekusi *tool*.
   - **Artifact Delivery**: Jika agen membuat rencana (_Markdown_) atau skrip _Python_, Gateway otomatis menyedot file tersebut dari VPS dan mengirimkannya sebagai **File Lampiran Dokumen** langsung ke Telegram Anda.

4. **Stabilitas Kelas Produksi (Sequential Queuing & Lazy STT)** 🛡️
   - **Anti-Spam Queue**: Perintah beruntun (spam) akan dimasukkan ke dalam antrean (Queue) per-Topik secara sekuensial. Agen tidak akan *crash* atau *overlap*.
   - **Lazy-Unloading STT**: Sistem Voice-Note otomatis menggunakan `faster-whisper` (CPU int8). Model AI Suara akan dirilis dari RAM secara otomatis jika tidak ada _voice note_ selama 20 menit, menghemat ratusan Megabyte memori VPS Anda!

5. **Daemon Service (Systemd User Unit)**
   - Instalasi otomatis mendaftarkan `agy-telegram.service` agar bot hidup 24/7 di latar belakang.

---

## 🚀 Instalasi & Quick Start

### Prasyarat
- Server Linux dengan instalasi **Google Antigravity CLI** (`agy`) yang berjalan normal.
- Python 3.10+ & dependensi `python3-venv`.
- Token bot Telegram (dapatkan dari [@BotFather](https://t.me/BotFather)).

### Cara Install

1. **Clone repositori ini:**
   ```bash
   git clone https://github.com/satriyabajuhitam/agy-tele-gateway.git tele-gateway
   cd tele-gateway
   ```

2. **Jalankan Script Instalasi Otomatis:**
   ```bash
   ./install.sh
   ```
   *Script ini akan membuat virtual environment, mengunduh dependensi (termasuk model STT), dan meracik profil systemd yang disesuaikan dengan path server Anda.*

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

## 📜 Daftar Perintah (Global Menu)

Setelah bot menyala, menu _autocomplete_ Telegram Anda akan otomatis terisi dengan daftar berikut:

### ⚙️ Kontrol Sistem (Gateway)
| Perintah | Deskripsi |
|---|---|
| `/start` | Tampilkan overview bot dan ringkasan fitur |
| `/help` | Panduan lengkap gestur dan penggunaan Telegram gateway |
| `/create` | Buat folder project baru di VPS & buka topic baru di Telegram |
| `/new` | Buat sesi thread baru (ikut project aktif atau conversations) |
| `/bind` | Hubungkan topic baru ke folder workspace yang sudah ada |
| `/delete` | Hapus thread topic Telegram & bersihkan sesi agent |
| `/model` | Ganti tier model AI (`flash_lite`, `flash`, `pro`) via tombol |
| `/clear` | Reset riwayat memori percakapan di topic saat ini |
| `/stop` | Batalkan paksa antrean task agent yang sedang aktif |
| `/list` | Tampilkan daftar workspace/topic aktif |
| `/status` | Monitor beban resource VPS (CPU, RAM, antrean task) |

### 🧠 Prompt Cerdas Antigravity (Native Slash Commands)
| Perintah | Deskripsi |
|---|---|
| `/goal` | Eksekusi mandiri (Auto-GPT mode) tanpa henti sampai target tercapai |
| `/schedule`| Jadwalkan pekerjaan *background* atau buat pengingat |
| `/plan` | Riset, berpikir mendalam, dan buat proposal Markdown sebelum koding |
| `/browser` | Instruksikan agen untuk riset dan membaca dokumentasi dari internet |
| `/boost` | Aktifkan penalaran ketat & simulasi multivariat untuk *bug* sulit |
| `/grill_me`| Interogasi/wawancara pengguna satu per satu untuk mematangkan ide |
| `/teamwork`| Perintahkan agen utama memanggil banyak *subagent* paralel |
| `/learn` | Instruksikan agen untuk mempelajari dan mengingat pola di proyek ini |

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
