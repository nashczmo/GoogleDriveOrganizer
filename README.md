# Google Drive Organizer

A deployable, stateless multi-user **FastAPI** web application and local CLI that organizes **Google Drive** in two safe phases—using **100% client-side AI** (your own Gemini/OpenRouter key or local Ollama) and clean Title Case taxonomy rules.

## Key Features & Privacy Architecture

- **Zero Server Database & Zero Server LLM Keys**:
  - User OAuth 2.0 tokens are encrypted and stored solely inside a signed `HttpOnly` session cookie (`gdo_session`).
  - All LLM classification requests (`Google Gemini`, `OpenRouter`, `Local Ollama`) run directly in the visitor's browser via JavaScript `fetch()` using keys saved only in browser `localStorage`.
  - File metadata and 500-character content snippets are processed transiently and never persisted on the server (see `/privacy` and `/terms`).
- **Dual OAuth Scope Mode (`SCOPE_MODE`)**:
  - `testing` (default): Requests `https://www.googleapis.com/auth/drive` for full My Drive organization for up to 100 Google Cloud Test Users.
  - `public`: Requests non-sensitive `https://www.googleapis.com/auth/drive.file` paired with an embedded **Google Picker** button so any user can pick specific files or folders without requiring a paid CASA security audit.
- **Interactive Dry Run Preview & Selective Apply**:
  - A **Dry Run Preview** is required before **Apply Live Changes** is enabled.
  - Users can search, filter by destination folder or renamed files, and check/uncheck individual files before confirming live changes.
- **Preserved Two-Phase Taxonomy & Smart Naming Rules**:
  - **Phase 1 — Flatten**: Moves nested files to root with collision-safe deduplication (`report (1).pdf`) and trashes emptied folders bottom-up.
  - **Phase 2 — Clean Title Case Sorting**: Routes files older than 365 days into `Archive / YYYY`, groups `>= 2` related files into clean Title Case event/topic subfolders (zero numbers, course codes, or underscores), preserves exact filenames for installers/drivers/Minecraft/game/code assets and clean documents, and renames messy camera/scan files to `YYYY-MM-DD Description.ext`.

---

## Folder Taxonomy

| Top-Level Folder | Purpose |
| :--- | :--- |
| `Active Projects` | Ongoing personal, coding, or creative projects |
| `University and Academics` | Coursework, lecture notes, assignments, research papers |
| `Work and Career` | Resumes, job applications, professional work documents |
| `Finance and Receipts` | Invoices, tax records, bank statements, bills, receipts |
| `Software and Drivers` | Installers, drivers, firmware, game/Minecraft mods, executables |
| `Photos and Media` | Camera rolls, screenshots, videos, event albums |
| `Personal and Admin` | Identity documents, personal notes, travel, household admin |
| `Archive` | Files older than 365 days, subdivided by year (e.g., `Archive / 2024`) |
| `Needs Review` | Ambiguous files or safe fallback items |

---

## Step 1: Configure Google Cloud Web Application OAuth

1. **Create a Google Cloud Project** at [Google Cloud Console](https://console.cloud.google.com/).
2. **Enable APIs**:
   - Enable **Google Drive API**.
   - If using `SCOPE_MODE=public`, also enable **Google Picker API** and create an **API Key** restricted to Google Picker (`GOOGLE_PICKER_API_KEY`).
3. **Configure OAuth Consent Screen**:
   - Choose **External** user type.
   - Set **App name** (`Google Drive Organizer`), **User support email**, and **Developer contact email**.
   - Add your **Privacy Policy** (`https://your-domain.com/privacy`) and **Terms of Service** (`https://your-domain.com/terms`) links when publishing.
   - In `SCOPE_MODE=testing`, add up to 100 Gmail accounts under **Test users**.
4. **Create Web Application OAuth Credentials**:
   - Go to **APIs & Services -> Credentials -> + Create Credentials -> OAuth client ID**.
   - Select **Web application** (not Desktop app).
   - Under **Authorized JavaScript origins**, add:
     - `http://localhost:8000` (local development)
     - `https://your-domain.com` (production deployment)
   - Under **Authorized redirect URIs**, add:
     - `http://localhost:8000/auth/callback` (local development)
     - `https://your-domain.com/auth/callback` (production deployment)
   - Copy the **Client ID** and **Client Secret** into `.env` (or your hosting provider's environment variables).

---

## Step 2: Local Setup & Running the Web App

### 1. Install Dependencies

```powershell
# Windows (PowerShell)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

```bash
# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure `.env`

```powershell
Copy-Item .env.example .env
```

Set at minimum:

```env
GOOGLE_CLIENT_ID=your-web-client-id.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=your-web-client-secret
REDIRECT_URI=http://localhost:8000/auth/callback
APP_BASE_URL=http://localhost:8000
SECRET_KEY=replace-with-random-64-char-hex-string
SCOPE_MODE=testing
EXCLUDED_FOLDERS=Colab Notebooks
```

Generate a strong `SECRET_KEY`:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

### 3. Start the FastAPI Server

```bash
uvicorn app:app --host 127.0.0.1 --port 8000 --reload
```

Or run `python app.py`, then open `http://localhost:8000`.

---

## Client-Side AI Providers (Browser-Only)

All classification runs directly in your browser:

1. **Google Gemini (BYOK)**: Enter your own key from [Google AI Studio](https://aistudio.google.com/) and select `gemini-3.5-flash-lite` or `gemini-3.8-flash`.
2. **OpenRouter (BYOK)**: Enter your own key from [OpenRouter](https://openrouter.ai/) and any model ID (default: `openai/gpt-4o-mini`).
3. **Local Ollama**: Defaults to `http://localhost:11434` with a **Test Connection** button to load installed models. If your browser blocks direct requests to `localhost`:
   - Set `OLLAMA_ORIGINS="*"` (or your deployed site's origin) and restart Ollama.
   - In Google Chrome, click **Allow** on the Local Network Access prompt (or enable **Local network access** in Site Settings).

---

## Deploying Free on Vercel & Google Search Indexing

Because all OAuth sessions live in signed, encrypted `HttpOnly` cookies (`itsdangerous` + Fernet) and all LLM calls run in the browser, you can host this app completely free on **Vercel's Hobby plan** with **zero external database**.

### 1. Push to GitHub & Import into Vercel (Hobby Free Tier)

1. Commit and push this repository (including `vercel.json`, `.vercelignore`, and pinned `requirements.txt`) to GitHub.
2. Sign in to [Vercel](https://vercel.com/) with GitHub, click **Add New -> Project**, and import your `google-drive-organizer` repository.
3. Keep the default settings (`vercel.json` automatically routes all requests to FastAPI's `app` in `app.py`) and click **Deploy**.

### 2. Configure Environment Variables in Vercel

In your Vercel project, go to **Settings -> Environment Variables** and add:

| Variable | Value |
| :--- | :--- |
| `GOOGLE_CLIENT_ID` | Your Web Application OAuth Client ID |
| `GOOGLE_CLIENT_SECRET` | Your Web Application OAuth Client Secret |
| `APP_BASE_URL` | `https://your-project.vercel.app` (no trailing slash) |
| `REDIRECT_URI` | `https://your-project.vercel.app/auth/callback` |
| `SECRET_KEY` | Output of `python -c "import secrets; print(secrets.token_hex(32))"` |
| `SCOPE_MODE` | `testing` (up to 100 Test Users) or `public` (`drive.file` + Google Picker) |
| `GOOGLE_PICKER_API_KEY` | *(Optional, recommended if `SCOPE_MODE=public`)* Google Picker API key |

Trigger a **Redeploy** after saving environment variables so the live deployment picks them up.

### 3. Add the Live Callback URL in Google Cloud Console

1. Open **APIs & Services -> Credentials** in [Google Cloud Console](https://console.cloud.google.com/) and edit your **Web application** OAuth Client ID.
2. Under **Authorized JavaScript origins**, add `https://your-project.vercel.app`.
3. Under **Authorized redirect URIs**, add `https://your-project.vercel.app/auth/callback` and click **Save**.
4. In **OAuth consent screen**, verify your **Application home page** (`https://your-project.vercel.app`), **Privacy policy link** (`https://your-project.vercel.app/privacy`), and **Terms of service link** (`https://your-project.vercel.app/terms`).

### 4. Submit `sitemap.xml` to Google Search Console

1. Visit `https://your-project.vercel.app/robots.txt` and `https://your-project.vercel.app/sitemap.xml` to confirm both return cleanly with your live domain.
2. Open [Google Search Console](https://search.google.com/search-console/) and click **Add property** (enter `https://your-project.vercel.app` under **URL prefix**).
3. Verify ownership using the **HTML tag** or **DNS record** method.
4. In the left sidebar, open **Sitemaps**, enter `sitemap.xml`, and click **Submit**.
5. Optionally use **URL Inspection** on `https://your-project.vercel.app/` and click **Request Indexing** to accelerate discovery on Google Search.

---

## Alternative Deployment Options

Ready-to-use container/PaaS configs are also included:

### Option A — Render (`render.yaml`)
1. Push this repository to GitHub.
2. Create a new **Blueprint** or **Web Service** on [Render](https://render.com/) using `render.yaml`.
3. Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `APP_BASE_URL=https://<your-app>.onrender.com`, and `REDIRECT_URI=https://<your-app>.onrender.com/auth/callback` in Render's Environment tab (`SECRET_KEY` is auto-generated).
4. Add `https://<your-app>.onrender.com/auth/callback` to your Google Cloud OAuth **Authorized redirect URIs**.

### Option B — Docker (`Dockerfile`)

```bash
docker build -t google-drive-organizer .
docker run -p 8000:8000 --env-file .env google-drive-organizer
```

### Option C — Railway / Heroku (`Procfile`)
- Uses `web: uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips=*`.
- Configure `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `REDIRECT_URI`, `APP_BASE_URL`, `SECRET_KEY`, and `SCOPE_MODE` in your platform's environment settings.

---

## Standalone CLI Mode (`organize_drive.py`)

The original desktop CLI remains available for local terminal runs (`credentials.json` + `token.json`):

```bash
python organize_drive.py --dry-run
python organize_drive.py --live
```

---

## Running Unit Tests

```powershell
# Windows
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# macOS / Linux
python -m unittest discover -s tests -v
```

---

## Project Files

- `app.py` — Multi-user stateless FastAPI backend, SEO routes (`/robots.txt`, `/sitemap.xml`), and OAuth cookie handler
- `vercel.json` & `.vercelignore` — Serverless Vercel Python routing and bundle exclusions
- `organize_drive.py` — Core two-phase Drive organizer engine, Picker subtree scanner, and CLI
- `templates/index.html` — Minimalist pure-white single-page web dashboard with SEO/Open Graph metadata
- `templates/privacy.html` & `templates/terms.html` — Static legal pages (`/privacy`, `/terms`)
- `static/styles.css` & `static/app.js` — Minimalist styles and 100% client-side LLM + Picker logic
- `Dockerfile`, `render.yaml`, `Procfile` — Container and PaaS deployment configurations
- `tests/test_organize_drive.py` & `tests/test_web_ui.py` — Automated unit test suite
- `LICENSE` — MIT License

## License

This project is licensed under the [MIT License](LICENSE).
