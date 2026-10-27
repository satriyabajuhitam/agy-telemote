# Antigravity Telemote Feature Roadmap & Evolution

Dokumen ini merangkum rencana pengembangan dan adaptasi fitur untuk **`agy-telemote`**, yang diinspirasi dan diadaptasi dari praktik terbaik serta arsitektur repository referensi [ardiannurcahya/antigravity-cli-telegram-bot](https://github.com/ardiannurcahya/antigravity-cli-telegram-bot) (package npm `agy-telegram`).

---

## 🧭 Visi & Prinsip Adaptasi

Adaptasi fitur ke dalam `agy-telemote` tetap mempertahankan prinsip inti desain arsitektur `agy-telemote`:
1. **Single-Project & Topic-First:** Tetap berfokus pada mode satu proyek (`PROJECT_DIR`) dengan pemetaan Telegram Forum Topics yang terisolasi.
2. **Process Group & OS Containment:** Menjaga isolasi proses Linux tingkat rendah (`PR_SET_PDEATHSIG` dan `os.setpgrp()`) agar proses subprocess tidak pernah menjadi zombie.
3. **Native Python & Low Overhead:** Memaksimalkan fitur bawaan Python Standard Library (seperti modul native `pty` untuk TUI) tanpa menambah dependensi berat yang tidak perlu.
4. **Resilient Delivery:** Melindungi Telegram rate limits melalui status debouncing, tag auto-repair, dan auto-upload dokumen/artefak.

---

## 🗺️ Roadmap Fase Pengembangan

```mermaid
flowchart TD
    subgraph Phase1["Fase 1: Quick Wins & Context Enrichment"]
        P1_A["Reply-to-Message Context<br/>(Kutipan pesan di prompt)"]
        P1_B["Directives Shortcut<br/>(/plan, /boost, /goal, /grill-me)"]
        P1_C["Git Codebase Inspector<br/>(/diff & git status)"]
    end

    subgraph Phase2["Fase 2: Native PTY & Parameter Controls"]
        P2_A["Native Python PTY Runner<br/>(/usage, /credits, /context)"]
        P2_B["Granular Topic Parameters<br/>(/effort, /mode, /sandbox)"]
        P2_C["Visual Progress Bar Token"]
    end

    subgraph Phase3["Fase 3: Two-Way Audio (TTS)"]
        P3_A["Edge-TTS Voice Responses<br/>(Neural Voice ID & EN)"]
        P3_B["Audio Idle Watchdog Extension<br/>(TTS & STT Resource Cleanup)"]
    end

    subgraph Phase4["Fase 4: Session Continuity & Advanced Security"]
        P4_A["Session Browser & Resume<br/>(/resume dari AGY DB)"]
        P4_B["Two-Step Confirmation Gate<br/>(/confirm untuk aksi berisiko)"]
    end

    Phase1 --> Phase2
    Phase2 --> Phase3
    Phase3 --> Phase4
```

---

## 📌 Rincian Fitur & Referensi Implementasi

### Fase 1: Quick Wins & Context Enrichment (Prioritas Tertinggi)

#### 1.1. Replied / Quoted Message Context Extraction
* **Deskripsi:**  
  Saat pengguna membalas (*reply*) pesan di Telegram (misalnya pesan error, saran solusi, atau potongan kode dari bot terdahulu), teks pesan yang dibalas diekstrak dan disematkan ke dalam prompt turn.
* **Format Prompt yang Dihasilkan:**
  ```text
  [In reply to message:
  "def calculate_total(): ... IndexError: list index out of range"]

  Tolong perbaiki bug ini di baris 42.
  ```
* **Komponen Terdampak:**  
  * `src/intake.py` (`MessageIntake` & `IngestedPrompt`)
  * `src/handlers/messages.py` (`message_router`)
* **Referensi Sumber:**  
  * Repository: [ardiannurcahya/antigravity-cli-telegram-bot](https://github.com/ardiannurcahya/antigravity-cli-telegram-bot)
  * Commit: [`72167a2`](https://github.com/ardiannurcahya/antigravity-cli-telegram-bot/commit/72167a2) (*"feat(prompt): include quoted and replied message context in prompt (#62)"*)
  * File Sumber: `src/router/updates.ts` (fungsi ekstraksi quote dan replied message block).

#### 1.2. Directive Command Shortcuts
* **Deskripsi:**  
  Menyediakan perintah pintas untuk menjalankan prompt dengan instruksi/direktif bawaan Antigravity tanpa mengetik manual di awal teks:
  * `/plan <prompt>`: Menjalankan perencanaan arsitektur terlebih dahulu sebelum eksekusi.
  * `/boost <prompt>`: Menjalankan dengan reasoning eksploratif tingkat tinggi.
  * `/goal <prompt>`: Menjalankan task otonom jangka panjang.
  * `/grill-me <prompt>`: Membuka sesi wawancara klarifikasi kebutuhan sistem secara interaktif.
* **Komponen Terdampak:**  
  * `src/handlers/commands.py`
  * `src/turn_runner.py`
* **Referensi Sumber:**  
  * File Sumber: `src/router/commands.ts` (penanganan switch directive pada `handleCommand`).

#### 1.3. Git Status & Unified Diff Inspector (`/diff`)
* **Deskripsi:**  
  Menyediakan perintah `/diff` untuk menampilkan ringkasan `git status -s` dan potongan perubahan kode `git diff` di `PROJECT_DIR` secara langsung di Telegram. Memudahkan pengguna meninjau pekerjaan agen sebelum melakukan commit atau merge.
* **Komponen Terdampak:**  
  * `src/handlers/commands.py`
  * `src/presentation.py` (chunking dan formatting output markdown/code block).
* **Referensi Sumber:**  
  * File Sumber: `src/usecases/diff-command.ts`.

---

### Fase 2: Telemetri Realtime & Kontrol Parameter Agen

#### 2.1. Native Python PTY Runner (`/usage`, `/credits`, `/context`)
* **Deskripsi:**  
  Google Antigravity CLI menyediakan perintah TUI interaktif untuk mengecek kuota model harian, saldo kredit, dan rincian token konteks.  
  Di `agy-telemote`, kita memanfaatkan modul standar bawaan Python: `pty`, `os.fork()`, `select.select`, dan `termios` untuk menjalankan pseudo-terminal, membersihkan ANSI escape codes, dan mengekstrak metrik kuota.
* **Fitur Telegram:**
  * `/usage` / `/quota`: Menampilkan status kuota model aktif dan waktu reset.
  * `/credits`: Menampilkan saldo kredit akun Google Antigravity.
  * `/context`: Menampilkan diagram progress bar kapasitas context window token:
    ```text
    📊 Active Context Usage:
    [████████░░░░░░░░] 42% (84.000 / 200.000 tokens)
    Model: Gemini 3.1 Pro (Limit: 200K)
    ```
* **Komponen Terdampak:**  
  * Modul baru: `src/pty_runner.py` (Native Python PTY subprocess)
  * `src/handlers/commands.py` (`usage_handler`, `credits_handler`, `context_handler`)
* **Referensi Sumber:**  
  * File Sumber: `src/pty-runner.ts`
  * Domain Parsers: `src/domain/quota-report.ts`, `src/domain/credits-report.ts`, `src/domain/context-report.ts`, `src/domain/report-text.ts` (regex pembersih ANSI dan parser durasi).

#### 2.2. Kontrol Parameter Model per Topik (`/effort`, `/mode`, `/sandbox`)
* **Deskripsi:**  
  Memungkinkan pengguna mengatur parameter eksekusi agen secara granular per Forum Topic:
  * `/effort <low|medium|high>`: Tingkat kedalaman pemikiran (reasoning effort).
  * `/mode <plan|accept-edits>`: Beralih cepat antara mode rancang atau eksekusi langsung.
  * `/sandbox <on|off>`: Mengaktifkan/menonaktifkan isolasi sandbox jika kebijakan server mengizinkan.
* **Penyimpanan:**  
  Disimpan di tabel `topics` dalam `.gateway/state.db` sehingga tiap topik/thread memiliki konfigurasi terpisah.
* **Komponen Terdampak:**  
  * `src/db.py` & migrasi skema SQL `migrations/`
  * `src/turn_runner.py` (melewatkan flag `--effort`, `--mode`, `--sandbox` ke proses `agy`)
  * `src/handlers/commands.py`
* **Referensi Sumber:**  
  * File Sumber: `src/router/commands.ts`, `src/router/callbacks.ts`, `src/usecases/model-selection.ts`.

---

### Fase 3: Audio Dua Arah (Text-to-Speech via `edge-tts`)

#### 3.1. Voice Responses via Microsoft Edge Neural TTS
* **Deskripsi:**  
  Menambahkan kemampuan membalas prompt berupa audio voice note Telegram menggunakan `edge-tts` (gratis, tanpa API key, dengan pilihan suara jernih Bahasa Indonesia seperti `id-ID-ArdiNeural` dan `id-ID-GadisNeural`, serta Bahasa Inggris).
* **Mode Pemutaran (`/tts`):**
  * `off`: Respons teks saja (default).
  * `auto`: Membalas audio hanya jika prompt yang masuk berupa voice note.
  * `voice-only`: Membalas hanya dengan audio voice note.
  * `voice-and-text`: Mengirim pesan teks sekaligus file audio.
* **Watchdog Lifecycle:**  
  Mengintegrasikan cleanup file audio sementara ke dalam siklus idle watchdog yang sudah ada di `src/stt.py`.
* **Komponen Terdampak:**  
  * `pyproject.toml` (tambahkan dependensi opsional: `voice = ["faster-whisper>=1.0.0", "edge-tts>=6.1.0"]`)
  * Modul baru: `src/tts.py`
  * `src/handlers/messages.py` & `src/presentation.py`
* **Referensi Sumber:**  
  * File Sumber: `src/tts/tts-service.ts`, `src/domain/tts.ts`.

---

### Fase 4: Kontinuitas Sesi & Keamanan Lanjutan

#### 4.1. Browser & Resume Sesi Antigravity (`/resume`)
* **Deskripsi:**  
  Menginspeksi database sesi lokal Google Antigravity di `~/.gemini/antigravity/` untuk menampilkan riwayat percakapan lama dan mengaitkannya (*attach*) ke Forum Topic yang sedang aktif menggunakan flag `--conversation <id>`.
* **Komponen Terdampak:**  
  * `src/agentapi.py`
  * `src/handlers/commands.py`
* **Referensi Sumber:**  
  * File Sumber: `src/db.ts` (query riwayat percakapan AGY SQLite) dan `src/router/commands.ts` (`/resume` & `/sessions`).

#### 4.2. Konfirmasi Ganda untuk Aksi Berisiko (*Two-Step Confirmation*)
* **Deskripsi:**  
  Perintah atau aksi yang berpotensi merusak atau mengubah konfigurasi kritis (seperti menghapus database topik, mematikan sandbox, atau menginstal ekstensi luar) memerlukan konfirmasi tombol inline (`Apakah Anda yakin? [Ya] / [Batal]`).
* **Komponen Terdampak:**  
  * `src/handlers/commands.py`
  * `src/handlers/callbacks.py`
* **Referensi Sumber:**  
  * File Sumber: `src/usecases/custom-agy.ts` (mekanisme `/agy-confirm`) dan `src/router/callbacks.ts`.

---

## 📚 Matriks Ringkasan & Sumber Referensi

| Fitur | Target Modul di `agy-telemote` | Modul Referensi di `ardiannurcahya/antigravity-cli-telegram-bot` | Status Prioritas |
| :--- | :--- | :--- | :--- |
| **Quoted Message Context** | `src/intake.py`, `src/handlers/messages.py` | `src/router/updates.ts` (Commit `72167a2`) | 🟢 Fase 1 |
| **Directives Shortcut** | `src/handlers/commands.py` | `src/router/commands.ts` | 🟢 Fase 1 |
| **Git /diff Inspector** | `src/handlers/commands.py` | `src/usecases/diff-command.ts` | 🟢 Fase 1 |
| **Native PTY Runner (/usage, /credits)** | `src/pty_runner.py` (baru) | `src/pty-runner.ts`, `src/domain/*-report.ts` | 🟡 Fase 2 |
| **Topic Parameter Controls (/effort, /mode)** | `src/db.py`, `src/turn_runner.py` | `src/router/commands.ts`, `src/domain/settings.ts` | 🟡 Fase 2 |
| **Context Window Bar Representation** | `src/presentation.py`, `src/handlers/commands.py` | `src/domain/context-report.ts`, `src/domain/usage-math.ts` | 🟡 Fase 2 |
| **Edge-TTS Voice Responses** | `src/tts.py` (baru), `pyproject.toml` | `src/tts/tts-service.ts`, `src/domain/tts.ts` | 🔵 Fase 3 |
| **AGY History Resume (/resume)** | `src/agentapi.py`, `src/handlers/commands.py` | `src/db.ts`, `src/router/commands.ts` | 🟣 Fase 4 |
| **Two-Step Action Confirmation** | `src/handlers/commands.py` | `src/router/commands.ts`, `src/usecases/custom-agy.ts` | 🟣 Fase 4 |
