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
    classDef completed fill:#2e7d32,stroke:#1b5e20,stroke-width:2px,color:#fff;

    subgraph Phase1["Fase 1: Quick Wins & Context Enrichment"]
        P1_A["✅ Reply-to-Message Context<br/>(Selesai dikerjakan)"]:::completed
        P1_B["Directives Shortcut<br/>(/plan, /boost, /goal, /grill-me)"]
    end

    subgraph Phase2["Fase 2: Native PTY & Parameter Controls"]
        P2_A["Native Python PTY Runner<br/>(/usage, /credits)"]
        P2_B["Granular Topic Parameters<br/>(/effort, /mode, /sandbox)"]
    end

    subgraph Phase3["Fase 3: Keamanan & Proteksi Eksekusi"]
        P3_A["Two-Step Confirmation Gate<br/>(/confirm untuk aksi berisiko)"]
    end

    Phase1 --> Phase2
    Phase2 --> Phase3
```

---

## 📌 Rincian Fitur & Referensi Implementasi

### Fase 1: Quick Wins & Context Enrichment (Prioritas Tertinggi)

#### 1.1. Replied / Quoted Message Context Extraction (✅ Selesai Dikerjakan)
* **Status:** ✅ Selesai (Diimplementasikan via ADR-0011 dan PR #3, seluruh 9 tiket lolos uji TDD dan audit keamanan).
* **Deskripsi:**  
  Saat pengguna membalas (*reply*) pesan di Telegram (misalnya pesan error, saran solusi, atau potongan kode dari bot terdahulu), teks pesan yang dibalas diekstrak dan disematkan ke dalam prompt turn secara aman dengan isolasi XML (`<reply_context>`).
* **Format Prompt yang Dihasilkan:**
  ```text
  <context source="telegram" sender="@user" chat_type="private" topic="General" message_id="123" />
  <reply_context id="120" sender="assistant">def calculate_total(): ... IndexError: list index out of range</reply_context>
  Tolong perbaiki bug ini di baris 42.
  ```
* **Komponen Terdampak:**  
  * `src/intake.py` (`MessageIntake`, `IngestedPrompt`, `resolve_reply_context`)
  * `src/handlers/messages.py` (`message_router`)
  * `src/formatting.py` (`clean_agent_response` dengan echo sanitization)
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

---

### Fase 2: Telemetri Realtime & Kontrol Parameter Agen

#### 2.1. Native Python PTY Runner (`/usage`, `/credits`)
* **Deskripsi:**  
  Google Antigravity CLI menyediakan perintah TUI interaktif untuk mengecek kuota model harian dan saldo kredit akun.  
  Di `agy-telemote`, kita memanfaatkan modul standar bawaan Python: `pty`, `os.fork()`, `select.select`, dan `termios` untuk menjalankan pseudo-terminal, membersihkan ANSI escape codes, dan mengekstrak metrik kuota.
* **Fitur Telegram:**
  * `/usage` / `/quota`: Menampilkan status kuota model aktif dan waktu reset.
  * `/credits`: Menampilkan saldo kredit akun Google Antigravity.
* **Komponen Terdampak:**  
  * Modul baru: `src/pty_runner.py` (Native Python PTY subprocess)
  * `src/handlers/commands.py` (`usage_handler`, `credits_handler`)
* **Referensi Sumber:**  
  * File Sumber: `src/pty-runner.ts`
  * Domain Parsers: `src/domain/quota-report.ts`, `src/domain/credits-report.ts`, `src/domain/report-text.ts` (regex pembersih ANSI dan parser durasi).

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

### Fase 3: Keamanan & Proteksi Eksekusi

#### 3.1. Konfirmasi Ganda untuk Aksi Berisiko (*Two-Step Confirmation*)
* **Deskripsi:**  
  Perintah atau aksi yang berpotensi merusak atau mengubah konfigurasi kritis (seperti menghapus database topik, mematikan sandbox, atau perintah berisiko lainnya) memerlukan konfirmasi tombol inline (`Apakah Anda yakin? [Ya] / [Batal]`).
* **Komponen Terdampak:**  
  * `src/handlers/commands.py`
  * `src/handlers/callbacks.py`
* **Referensi Sumber:**  
  * File Sumber: `src/usecases/custom-agy.ts` (mekanisme `/agy-confirm`) dan `src/router/callbacks.ts`.

---

## 📚 Matriks Ringkasan & Sumber Referensi

| Fitur | Target Modul di `agy-telemote` | Modul Referensi di `ardiannurcahya/antigravity-cli-telegram-bot` | Status Prioritas |
| :--- | :--- | :--- | :--- |
| **Quoted Message Context** | `src/intake.py`, `src/handlers/messages.py`, `src/formatting.py` | `src/router/updates.ts` (Commit `72167a2`) | ✅ **Selesai** (PR #3) |
| **Directives Shortcut** | `src/handlers/commands.py` | `src/router/commands.ts` | 🟢 Fase 1 |
| **Native PTY Runner (/usage, /credits)** | `src/pty_runner.py` (baru) | `src/pty-runner.ts`, `src/domain/*-report.ts` | 🟡 Fase 2 |
| **Topic Parameter Controls (/effort, /mode)** | `src/db.py`, `src/turn_runner.py` | `src/router/commands.ts`, `src/domain/settings.ts` | 🟡 Fase 2 |
| **Two-Step Action Confirmation** | `src/handlers/commands.py` | `src/router/commands.ts`, `src/usecases/custom-agy.ts` | 🔵 Fase 3 |
