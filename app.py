"""Minimalist local Flask web UI for the Google Drive Organizer."""

from __future__ import annotations

import argparse
import csv
import logging
import os
import shutil
import socket
import sys
import threading
import time
import webbrowser
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, render_template, request

import organize_drive as od

APP_DIR = Path(__file__).resolve().parent
app = Flask(__name__, template_folder=str(APP_DIR / "templates"))


class RunStateManager:
    """Thread-safe tracker for organizer execution state, progress, and live logs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._mode: str | None = None
        self._phase = "Idle"
        self._percent = 0
        self._message = "Ready to run."
        self._logs: deque[dict[str, str]] = deque(maxlen=150)
        self._error: str | None = None
        self._last_finished_at: str | None = None

    def try_start(self, mode: str) -> bool:
        """Atomically transition to running state if idle; return False if already running."""
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._mode = mode
            self._phase = "Flattening folders"
            self._percent = 2
            self._message = (
                "Starting dry run..." if mode == "dry_run" else "Starting live organization..."
            )
            self._error = None
            self._logs.clear()
            self._append_log_unlocked("INFO", self._message)
            return True

    def update_progress(self, phase: str, percent: int, message: str) -> None:
        """Update phase, percentage, and current message, logging milestone changes."""
        clamped = max(0, min(100, int(percent)))
        with self._lock:
            changed = message != self._message or phase != self._phase
            self._phase = phase
            self._percent = clamped
            self._message = message
            if changed and message:
                self._append_log_unlocked("INFO", f"[{phase}] {message}")

    def append_log(self, level: str, message: str) -> None:
        """Append a timestamped log line to the compact feed."""
        with self._lock:
            self._append_log_unlocked(level, message)

    def _append_log_unlocked(self, level: str, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        if self._logs and self._logs[-1]["message"] == message:
            return
        self._logs.append({"time": timestamp, "level": level, "message": message})

    def finish_success(self, final_message: str) -> None:
        """Mark the current run as completed."""
        with self._lock:
            self._running = False
            self._phase = "Completed"
            self._percent = 100
            self._message = final_message
            self._last_finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._append_log_unlocked("INFO", final_message)

    def finish_error(self, error_message: str) -> None:
        """Mark the current run as failed with an error message."""
        with self._lock:
            self._running = False
            self._phase = "Error"
            self._error = error_message
            self._message = error_message
            self._last_finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._append_log_unlocked("ERROR", error_message)

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-serializable copy of the current progress state."""
        with self._lock:
            return {
                "running": self._running,
                "mode": self._mode,
                "phase": self._phase,
                "percent": self._percent,
                "message": self._message,
                "logs": list(self._logs),
                "error": self._error,
                "last_finished_at": self._last_finished_at,
            }


class _OrganizerLogHandler(logging.Handler):
    """Forward drive_organizer logger records into RunStateManager."""

    def __init__(self, state_manager: RunStateManager) -> None:
        super().__init__()
        self._state = state_manager

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self._state.append_log(record.levelname, msg)
        except Exception:
            self.handleError(record)


run_state = RunStateManager()


def _find_chrome_executable() -> Path | None:
    """Locate the local Google Chrome executable if installed."""
    candidates: list[Path] = []
    if sys.platform.startswith("win"):
        for env_var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.getenv(env_var)
            if base:
                candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    elif sys.platform == "darwin":
        candidates.append(
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        )
    else:
        for binary in ("google-chrome", "google-chrome-stable", "chromium-browser", "chromium"):
            found = shutil.which(binary)
            if found:
                candidates.append(Path(found))

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def open_in_chrome(url: str) -> bool:
    """Open the local app URL in Google Chrome, falling back to the default browser."""
    chrome_path = _find_chrome_executable()
    if chrome_path is not None:
        try:
            webbrowser.register(
                "google-chrome-app",
                None,
                webbrowser.BackgroundBrowser(str(chrome_path)),
                preferred=False,
            )
            return bool(webbrowser.get("google-chrome-app").open(url, new=1))
        except webbrowser.Error:
            pass

    for browser_name in ("google-chrome", "chrome", "chromium"):
        try:
            return bool(webbrowser.get(browser_name).open(url, new=1))
        except webbrowser.Error:
            continue

    return bool(webbrowser.open(url, new=1))


def _launch_browser_when_ready(host: str, port: int, url: str) -> None:
    """Wait until the local HTTP server accepts connections, then open Chrome."""
    connect_host = "127.0.0.1" if host in {"0.0.0.0", ""} else host
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((connect_host, port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.1)
    open_in_chrome(url)


def _check_setup_status() -> dict[str, Any]:
    """Inspect credentials.json, token.json, and configured LLM readiness."""
    load_dotenv(override=True)
    config_error: str | None = None
    try:
        config = od.load_config()
    except ValueError as exc:
        config_error = str(exc)
        config = od.OrganizerConfig()

    credentials_ready = config.credentials_file.is_file()
    token_ready = config.token_file.is_file()
    if credentials_ready:
        credentials_label = (
            "credentials.json ready (signed in)"
            if token_ready
            else "credentials.json ready (OAuth on first run)"
        )
    else:
        credentials_label = f"Missing {config.credentials_file.name}"

    provider_display_map = {
        "ollama": "Ollama",
        "openrouter": "OpenRouter",
        "gemini": "Gemini",
        "groq": "Groq",
    }
    provider_model_map = {
        "ollama": config.ollama_model,
        "openrouter": config.openrouter_model,
        "gemini": config.gemini_model,
        "groq": config.groq_model,
    }
    llm_ready = False
    llm_provider_display = provider_display_map.get(config.llm_provider, config.llm_provider)
    llm_model = provider_model_map.get(config.llm_provider, "")
    llm_label = f"{llm_provider_display} · {llm_model}"

    if config_error:
        llm_label = config_error
    elif config.llm_provider == "ollama":
        try:
            resp = requests.get(f"{config.ollama_base_url}/api/tags", timeout=3)
            resp.raise_for_status()
            models_payload = resp.json().get("models", [])
            available = {
                str(m.get("name", "")).strip()
                for m in models_payload
                if isinstance(m, dict)
            }
            base_names = {name.split(":")[0] for name in available}
            target_base = config.ollama_model.split(":")[0]
            if config.ollama_model in available or target_base in base_names:
                llm_ready = True
                llm_label = f"Ollama ready · {config.ollama_model}"
            else:
                llm_ready = False
                llm_label = f"Ollama running — pull {config.ollama_model}"
        except requests.RequestException:
            llm_ready = False
            llm_label = f"Ollama offline ({config.ollama_base_url})"
    elif config.llm_provider == "openrouter":
        key = config.openrouter_api_key
        if key and key != "your_openrouter_api_key_here":
            llm_ready = True
            llm_label = f"OpenRouter ready · {config.openrouter_model}"
        else:
            llm_ready = False
            llm_label = "Missing OPENROUTER_API_KEY in .env"
    elif config.llm_provider == "gemini":
        key = config.gemini_api_key
        if key and key != "your_gemini_api_key_here":
            llm_ready = True
            llm_label = f"Gemini ready · {config.gemini_model}"
        else:
            llm_ready = False
            llm_label = "Missing GEMINI_API_KEY in .env"
    elif config.llm_provider == "groq":
        key = config.groq_api_key
        if key and key != "your_groq_api_key_here":
            llm_ready = True
            llm_label = f"Groq ready · {config.groq_model}"
        else:
            llm_ready = False
            llm_label = "Missing GROQ_API_KEY in .env"

    return {
        "credentials_ready": credentials_ready,
        "token_ready": token_ready,
        "credentials_label": credentials_label,
        "llm_ready": llm_ready,
        "llm_provider": llm_provider_display,
        "llm_model": llm_model,
        "llm_label": llm_label,
        "plan_exists": config.plan_csv_file.is_file(),
    }


def _run_organizer_worker(mode: str, config: od.OrganizerConfig) -> None:
    """Execute the two-phase Drive organizer in a background thread."""
    drive_logger = logging.getLogger("drive_organizer")
    handler = _OrganizerLogHandler(run_state)
    handler.setLevel(logging.INFO)
    drive_logger.addHandler(handler)
    try:
        plans = od.run_organizer(config, progress_callback=run_state.update_progress)
        summary_msg = (
            f"{'Dry run' if mode == 'dry_run' else 'Live organization'} finished — "
            f"{len(plans)} files written to {config.plan_csv_file.name}."
        )
        run_state.finish_success(summary_msg)
    except Exception as exc:
        drive_logger.error("Organizer failed: %s", exc)
        run_state.finish_error(str(exc))
    finally:
        drive_logger.removeHandler(handler)


@app.get("/")
def index() -> str:
    """Serve the minimalist single-page Google Drive Organizer interface."""
    return render_template("index.html")


@app.get("/api/setup-status")
def api_setup_status() -> Response:
    """Return readiness of credentials.json and the configured LLM provider."""
    return jsonify(_check_setup_status())


@app.get("/api/progress")
def api_progress() -> Response:
    """Return current organizer phase, progress percentage, and recent logs."""
    return jsonify(run_state.snapshot())


@app.post("/api/run")
def api_run() -> tuple[Response, int]:
    """Start a Dry Run or confirmed Live Changes job in the background."""
    payload = request.get_json(silent=True) or {}
    mode = str(payload.get("mode", "")).strip()
    confirmed = bool(payload.get("confirmed", False))

    if mode not in {"dry_run", "live"}:
        return jsonify({"error": "Invalid mode. Expected 'dry_run' or 'live'."}), 400
    if mode == "live" and not confirmed:
        return (
            jsonify({"error": "Live changes require explicit confirmation before running."}),
            400,
        )

    load_dotenv(override=True)
    try:
        config = od.load_config(dry_run_override=(mode == "dry_run"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not run_state.try_start(mode):
        return jsonify({"error": "An organizer run is already in progress."}), 409

    worker = threading.Thread(
        target=_run_organizer_worker,
        args=(mode, config),
        daemon=True,
    )
    worker.start()
    return jsonify({"started": True, "mode": mode}), 202


@app.get("/api/plan")
def api_plan() -> Response:
    """Read and return proposed or completed file moves from drive_cleanup_plan.csv."""
    load_dotenv(override=True)
    try:
        config = od.load_config()
    except ValueError:
        config = od.OrganizerConfig()

    csv_path = config.plan_csv_file
    if not csv_path.is_file():
        return jsonify(
            {
                "exists": False,
                "total": 0,
                "renamed_count": 0,
                "mode_status": "",
                "items": [],
            }
        )

    items: list[dict[str, Any]] = []
    renamed_count = 0
    mode_status = ""
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            renamed = str(row.get("renamed", "")).strip().lower() == "true"
            if renamed:
                renamed_count += 1
            status = str(row.get("status", "")).strip()
            if not mode_status and status:
                mode_status = status
            items.append(
                {
                    "file_id": row.get("file_id", ""),
                    "original_filename": row.get("original_filename", ""),
                    "original_folder_path": row.get("original_folder_path", ""),
                    "proposed_filename": row.get("proposed_filename", ""),
                    "proposed_full_folder_path": row.get("proposed_full_folder_path", ""),
                    "proposed_main_folder": row.get("proposed_main_folder", ""),
                    "renamed": renamed,
                    "status": status,
                }
            )

    return jsonify(
        {
            "exists": True,
            "total": len(items),
            "renamed_count": renamed_count,
            "mode_status": mode_status,
            "items": items,
        }
    )


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for the local web UI launcher."""
    parser = argparse.ArgumentParser(
        description="Launch the local Google Drive Organizer web interface in Google Chrome."
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host interface to bind (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port to bind the local web server (default: 8000).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Start the server without automatically opening Google Chrome.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Start the local Flask server and open Google Chrome."""
    args = build_arg_parser().parse_args(argv)
    url = f"http://{args.host}:{args.port}"

    should_open = (
        not args.no_browser
        and os.getenv("OPEN_BROWSER", "true").strip().lower() not in {"0", "false", "no"}
    )
    if should_open:
        threading.Thread(
            target=_launch_browser_when_ready,
            args=(args.host, args.port, url),
            daemon=True,
        ).start()

    print(f"Google Drive Organizer Web UI running at {url}")
    app.run(host=args.host, port=args.port, debug=False, use_reloader=False, threaded=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
