# Google Drive Organizer

A local Python tool and Chrome web dashboard that organizes your **My Drive** in two safe phases using content analysis and batched LLM sorting—while defaulting to a non-destructive `DRY_RUN=true` preview mode.

## Key Features & Safety Guarantees

- **Dry-Run First (`DRY_RUN=true`)**: By default, nothing in Google Drive is moved, renamed, or trashed. The complete proposed move/rename plan is exported to `drive_cleanup_plan.csv` for inspection in the web dashboard or a spreadsheet editor.
- **My Drive Isolation**: Operates strictly on your personal `My Drive` (`corpora="user"`, `includeItemsFromAllDrives=False`). Automatically skips Shared Drives, "Shared with me" orphans, `Colab Notebooks`, and any folder names listed in `EXCLUDED_FOLDERS`.
- **Two-Phase Organization Engine**:
  - **Phase 1 — Flatten Everything First**: Recursively scans folders and files, captures each file's original folder path as a context hint (e.g., `Old Folder / Graduation`), moves nested files back to `My Drive` root with collision-safe deduplication (`report (1).pdf`), and moves emptied folders to Trash bottom-up.
  - **Phase 2 — Content Analysis & Batched LLM Sorting**: Extracts up to 500 characters from Google Docs, Sheets, and Slides (with automatic CSV export fallback for Sheets) and up to 500 bytes via HTTP `Range` requests from text, Markdown, CSV, JSON, YAML, and source code files. Sends metadata + snippets in batches of **15 items** using structured JSON output.
- **Four LLM Providers Supported**: Works with **Ollama** (local & private), **OpenRouter**, **Google AI Studio (`gemini`)**, and **Groq (`groq`)**.
- **Chrome Web Dashboard (`app.py`)**: Minimalist single-page local web UI (`http://127.0.0.1:8000`) that auto-opens Google Chrome, displays setup readiness badges, streams live progress/logs, renders a searchable preview table of `drive_cleanup_plan.csv`, and guards live execution behind a confirmation modal.
- **Resilient API Handling**: Exponential backoff with jitter retries transient Google Drive API errors (`408`, `429`, `500`, `502`, `503`, `504`, and rate-limit `403`s) and network errors. Local OAuth credentials (`token.json`) stay strictly on your machine.

---

## Folder Taxonomy & Smart Naming Rules

Every file is sorted into one of **9 canonical Title Case top-level folders** (no numeric prefixes, course codes, or underscores):

| Top-Level Folder | Purpose |
| :--- | :--- |
| `Active Projects` | Ongoing personal, coding, or creative projects |
| `University and Academics` | Coursework, lecture notes, assignments, research papers |
| `Work and Career` | Resumes, job applications, professional work documents |
| `Finance and Receipts` | Invoices, tax records, bank statements, bills, receipts |
| `Software and Drivers` | Installers, drivers, firmware, game/Minecraft mods, executables |
| `Photos and Media` | Camera rolls, screenshots, videos, event albums |
| `Personal and Admin` | Identity documents, personal notes, travel, household admin |
| `Archive` | Files older than **365 days**, automatically subdivided by year (e.g., `Archive / 2024`) |
| `Needs Review` | Ambiguous files or items where an LLM batch falls back safely |

### Subfolder & Filename Rules

- **Clean Title Case Subfolders**: Numbers, course codes, and underscores are stripped (`01_CS101_computer_science` → `Computer Science`), while intentional uppercase acronyms/project names (e.g., `Project DANILO`) are preserved.
- **`>= 2` Subfolder Grouping**: Non-Archive event/topic subfolders (such as `Photos and Media / Graduation Photos` or `Active Projects / Project DANILO`) are kept only when **2 or more files** share them; singleton subfolders automatically collapse into their top-level folder.
- **Smart Filename Preservation**:
  - **Preserved verbatim**: Software installers/drivers (`.exe`, `.msi`, `.dmg`, `.iso`, etc.), Minecraft/game assets (`.jar`, `.mcpack`, `.mcworld`, `.schematic`, etc.), code/config files (`.py`, `.js`, `.ts`, `.json`, `.md`, `Dockerfile`, etc.), and already-clean filenames (e.g., `Resume John Doe.pdf`).
  - **Cleaned automatically**: Raw camera, screenshot, WhatsApp, and scanner names (`IMG_...`, `DSC_...`, `PXL_...`, `Screenshot...`, `Scan_...`, UUIDs) are renamed to `YYYY-MM-DD Description.ext` (spaces only, no underscores).

---

## Prerequisites

- **Python 3.11+**
- **Google Chrome** (optional; `app.py` prefers Chrome and falls back to your default browser)
- **One LLM backend**: Local [Ollama](https://ollama.com/) **or** an API key for OpenRouter, Google AI Studio (Gemini), or Groq

---

## Step 1: Set Up Google Cloud & Download `credentials.json`

Follow these steps once to let the script access your own Google Drive privately:

1. **Create a Google Cloud Project**
   - Open [Google Cloud Console](https://console.cloud.google.com/) and sign in with the Google account whose Drive you want to organize.
   - Click the project dropdown in the top bar and select **New Project**.
   - Name it something clear (e.g., `Drive Organizer`) and click **Create**, then select the new project.

2. **Enable the Google Drive API**
   - Go to **APIs & Services -> Library**.
   - Search for **Google Drive API**, click it, and click **Enable**.

3. **Configure the OAuth Consent Screen**
   - Go to **APIs & Services -> OAuth consent screen** (or **Google Auth platform -> Overview**).
   - Choose **External** as the User Type (unless you use a private Google Workspace org) and click **Create**.
   - Fill in **App name** (`Drive Organizer`), **User support email**, and **Developer contact email** (your email).
   - Click **Save and Continue** through **Scopes**.
   - Under **Test users**, click **+ Add Users**, enter **your own Gmail address**, and click **Save**.
     > **Important:** While your app is in *Testing* mode, Google blocks anyone who is not listed under **Test users** from signing in.

4. **Create Desktop OAuth Credentials**
   - Go to **APIs & Services -> Credentials**.
   - Click **+ Create Credentials -> OAuth client ID** and select **Desktop app**.
   - Click **Create**, then click **Download JSON**.
   - Rename the downloaded file to `credentials.json` and place it directly inside the project root (`credentials.json`).

---

## Step 2: Install Python Dependencies

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

---

## Step 3: Configure `.env`

Copy `.env.example` to `.env` if `.env` does not exist yet:

```powershell
# Windows (PowerShell)
Copy-Item .env.example .env
```

```bash
# macOS / Linux
cp .env.example .env
```

Edit `.env` to choose your LLM provider and optional exclusions:

### Option A — Local Ollama (default, free & private)

1. Install and start [Ollama](https://ollama.com/).
2. Pull a model (for example: `ollama pull qwen2.5:3b`).
3. Set in `.env`:
   ```env
   LLM_PROVIDER=ollama
   OLLAMA_BASE_URL=http://localhost:11434
   OLLAMA_MODEL=qwen2.5:3b
   ```

### Option B — OpenRouter (`openrouter`)

1. Create an API key at [OpenRouter](https://openrouter.ai/).
2. Set in `.env`:
   ```env
   LLM_PROVIDER=openrouter
   OPENROUTER_API_KEY=your_openrouter_api_key_here
   OPENROUTER_MODEL=openai/gpt-4o-mini
   ```

### Option C — Google AI Studio (`gemini`)

1. Create an API key at [Google AI Studio](https://aistudio.google.com/).
2. Set in `.env`:
   ```env
   LLM_PROVIDER=gemini
   GEMINI_API_KEY=your_gemini_api_key_here
   GEMINI_MODEL=gemini-3.5-flash-lite
   ```
   > **Note:** Gemini runs automatically add a 4-second delay between batches to respect free-tier RPM limits.

### Option D — Groq (`groq`)

1. Create an API key at [Groq Console](https://console.groq.com/).
2. Set in `.env`:
   ```env
   LLM_PROVIDER=groq
   GROQ_API_KEY=your_groq_api_key_here
   GROQ_MODEL=llama-3.3-70b-versatile
   ```

### Excluded Folders

`Colab Notebooks` is always excluded. Add any other folder names you want left completely untouched (comma-separated):

```env
EXCLUDED_FOLDERS=Colab Notebooks,Tax Vault,Shared Templates
```

---

## Step 4: Usage — Web Dashboard or CLI

### Option A — Chrome Web Dashboard (`app.py`, Recommended)

Start the local Flask web server:

```powershell
# Windows
.\.venv\Scripts\python.exe app.py

# macOS / Linux
python app.py
```

This starts a local server at `http://127.0.0.1:8000` and automatically opens Google Chrome (with fallback to your default browser). From the dashboard you can:

1. Verify `credentials.json` / `token.json` status and live readiness for your configured LLM (`Ollama`, `OpenRouter`, `Gemini`, or `Groq`).
2. Click **Run Dry Run** to preview every proposed move and rename while watching live progress and log output.
3. Search and filter `drive_cleanup_plan.csv` in the **File Plan Preview** table.
4. Click **Apply Live Changes** and confirm in the modal dialog once you are satisfied with the dry-run plan.

Optional flags for `app.py`:

```powershell
python app.py --host 127.0.0.1 --port 8000 --no-browser
```

(You can also set `OPEN_BROWSER=false` in `.env` to disable auto-opening Chrome.)

### Option B — Command Line (`organize_drive.py`)

#### Dry-Run Mode (Default)

With `DRY_RUN=true` in `.env` (or by passing `--dry-run`):

```powershell
# Windows
.\.venv\Scripts\python.exe organize_drive.py

# macOS / Linux
python organize_drive.py
```

1. On your first run, a browser window opens for Google OAuth sign-in.
2. Because your personal OAuth app is in *Testing* mode, click **Advanced -> Continue to Drive Organizer (unsafe)** and grant Drive access.
3. Your token is saved locally to `token.json` for subsequent runs.
4. Inspect **`drive_cleanup_plan.csv`** and the terminal summary table before applying changes.

#### Live Mode

Once you have reviewed `drive_cleanup_plan.csv`, run with `--live` (or set `DRY_RUN=false` in `.env`):

```powershell
python organize_drive.py --live
```

Pass `--verbose` to enable debug logging (`python organize_drive.py --dry-run --verbose`).

---

## Running Unit Tests

The test suite uses mocks and temporary directories—it never touches your Google Drive or requires live API keys:

```powershell
# Windows
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# macOS / Linux
python -m unittest discover -s tests -v
```

---

## Project Files

- `app.py` — Minimalist Flask web server and Chrome auto-launcher (`http://127.0.0.1:8000`)
- `templates/index.html` — Single-page dashboard UI for status checks, live progress/logs, and searching `drive_cleanup_plan.csv`
- `organize_drive.py` — Core two-phase Drive organizer engine and CLI
- `pyproject.toml` — Project metadata, script entrypoints, Ruff, and pytest configuration
- `requirements.txt` — Python package dependencies
- `.env.example` — Template environment configuration (with empty API key placeholders)
- `tests/test_organize_drive.py` — Unit tests for flattening, taxonomy, naming rules, LLM providers, and retries
- `tests/test_web_ui.py` — Unit tests for the Flask web UI and Chrome launcher
- `LICENSE` — MIT License
- `README.md` — Setup and usage guide

## License

This project is licensed under the [MIT License](LICENSE).
