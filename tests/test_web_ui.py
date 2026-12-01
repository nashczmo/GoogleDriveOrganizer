"""Unit tests for the minimalist Flask web UI and Chrome launcher."""

from __future__ import annotations

import csv
import tempfile
import threading
import unittest
import webbrowser
from pathlib import Path
from unittest.mock import MagicMock, patch

import app as web_app
import organize_drive as od


class TestWebUI(unittest.TestCase):
    """Tests for Flask routes, progress tracking, CSV plan preview, and Chrome launch."""

    def setUp(self) -> None:
        web_app.run_state = web_app.RunStateManager()
        self.client = web_app.app.test_client()

    def test_index_renders_minimalist_ui(self) -> None:
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Google Drive Organizer", html)
        self.assertIn("Run Dry Run", html)
        self.assertIn("Apply Live Changes", html)
        self.assertIn("<svg", html)

    def test_setup_status_reports_credentials_and_ollama(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            cred_path = tmp_path / "credentials.json"
            cred_path.write_text("{}", encoding="utf-8")
            cfg = od.OrganizerConfig(
                llm_provider="ollama",
                ollama_model="qwen3:4b",
                credentials_file=cred_path,
                token_file=tmp_path / "token.json",
                plan_csv_file=tmp_path / "drive_cleanup_plan.csv",
            )
            mock_resp = MagicMock()
            mock_resp.json.return_value = {"models": [{"name": "qwen3:4b"}]}
            mock_resp.raise_for_status.return_value = None

            with (
                patch.object(web_app, "load_dotenv"),
                patch.object(od, "load_config", return_value=cfg),
                patch.object(web_app.requests, "get", return_value=mock_resp),
            ):
                resp = self.client.get("/api/setup-status")

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["credentials_ready"])
        self.assertTrue(data["llm_ready"])
        self.assertIn("qwen3:4b", data["llm_label"])

    def test_setup_status_reports_gemini_and_groq(self) -> None:
        gemini_cfg = od.OrganizerConfig(
            llm_provider="gemini",
            gemini_api_key="g-key",
            gemini_model="gemini-3.5-flash-lite",
        )
        with (
            patch.object(web_app, "load_dotenv"),
            patch.object(od, "load_config", return_value=gemini_cfg),
        ):
            g_data = self.client.get("/api/setup-status").get_json()
        self.assertTrue(g_data["llm_ready"])
        self.assertEqual(g_data["llm_label"], "Gemini ready · gemini-3.5-flash-lite")

        groq_cfg = od.OrganizerConfig(
            llm_provider="groq",
            groq_api_key="your_groq_api_key_here",
            groq_model="llama-3.3-70b-versatile",
        )
        with (
            patch.object(web_app, "load_dotenv"),
            patch.object(od, "load_config", return_value=groq_cfg),
        ):
            q_data = self.client.get("/api/setup-status").get_json()
        self.assertFalse(q_data["llm_ready"])
        self.assertEqual(q_data["llm_label"], "Missing GROQ_API_KEY in .env")

    def test_plan_endpoint_reads_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "drive_cleanup_plan.csv"
            with csv_path.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=[
                        "file_id",
                        "original_filename",
                        "original_folder_path",
                        "flattened_root_filename",
                        "proposed_main_folder",
                        "proposed_subfolder",
                        "proposed_full_folder_path",
                        "proposed_filename",
                        "renamed",
                        "mime_type",
                        "created_date",
                        "size_bytes",
                        "status",
                    ],
                )
                writer.writeheader()
                writer.writerow(
                    {
                        "file_id": "f1",
                        "original_filename": "IMG_20260512_143022.jpg",
                        "original_folder_path": "Old / Grad",
                        "flattened_root_filename": "IMG_20260512_143022.jpg",
                        "proposed_main_folder": "Photos and Media",
                        "proposed_subfolder": "Graduation Photos",
                        "proposed_full_folder_path": "Photos and Media / Graduation Photos",
                        "proposed_filename": "2026-05-12 Ceremony Stage.jpg",
                        "renamed": "True",
                        "mime_type": "image/jpeg",
                        "created_date": "2026-05-12",
                        "size_bytes": "2048",
                        "status": "DRY_RUN_PROPOSED",
                    }
                )

            cfg = od.OrganizerConfig(plan_csv_file=csv_path)
            with (
                patch.object(web_app, "load_dotenv"),
                patch.object(od, "load_config", return_value=cfg),
            ):
                resp = self.client.get("/api/plan")

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["exists"])
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["renamed_count"], 1)
        self.assertEqual(
            data["items"][0]["proposed_filename"],
            "2026-05-12 Ceremony Stage.jpg",
        )

    def test_run_requires_confirmation_for_live_and_tracks_dry_run(self) -> None:
        # Unconfirmed live run must be rejected
        resp_unconfirmed = self.client.post(
            "/api/run", json={"mode": "live", "confirmed": False}
        )
        self.assertEqual(resp_unconfirmed.status_code, 400)

        done_event = threading.Event()

        def fake_run(config, *, progress_callback=None):
            if progress_callback:
                progress_callback("Flattening folders", 25, "Scanning Drive...")
                progress_callback("Analyzing with LLM", 65, "Classifying batch 1/1...")
                progress_callback("Sorting files", 90, "Preparing plan...")
            done_event.set()
            return []

        cfg = od.OrganizerConfig(dry_run=True, plan_csv_file=Path("drive_cleanup_plan.csv"))
        with (
            patch.object(web_app, "load_dotenv"),
            patch.object(od, "load_config", return_value=cfg),
            patch.object(od, "run_organizer", side_effect=fake_run),
        ):
            resp_start = self.client.post("/api/run", json={"mode": "dry_run"})
            self.assertEqual(resp_start.status_code, 202)
            self.assertTrue(done_event.wait(timeout=2.0))

        # Wait briefly for worker thread to invoke finish_success
        for _ in range(20):
            prog = self.client.get("/api/progress").get_json()
            if not prog["running"]:
                break
            threading.Event().wait(0.02)

        self.assertEqual(prog["phase"], "Completed")
        self.assertEqual(prog["percent"], 100)
        self.assertFalse(prog["running"])

    def test_run_blocks_concurrent_jobs(self) -> None:
        self.assertTrue(web_app.run_state.try_start("dry_run"))
        with (
            patch.object(web_app, "load_dotenv"),
            patch.object(od, "load_config", return_value=od.OrganizerConfig()),
        ):
            resp = self.client.post("/api/run", json={"mode": "dry_run"})
        self.assertEqual(resp.status_code, 409)

    def test_open_in_chrome_prefers_chrome_and_falls_back(self) -> None:
        mock_browser = MagicMock()
        mock_browser.open.return_value = True
        with (
            patch.object(
                web_app, "_find_chrome_executable", return_value=Path("C:/Chrome/chrome.exe")
            ),
            patch.object(web_app.webbrowser, "register") as mock_register,
            patch.object(web_app.webbrowser, "get", return_value=mock_browser),
        ):
            opened = web_app.open_in_chrome("http://127.0.0.1:8000")

        self.assertTrue(opened)
        mock_register.assert_called_once()
        mock_browser.open.assert_called_once_with("http://127.0.0.1:8000", new=1)

        with (
            patch.object(web_app, "_find_chrome_executable", return_value=None),
            patch.object(web_app.webbrowser, "get", side_effect=webbrowser.Error),
            patch.object(web_app.webbrowser, "open", return_value=True) as mock_fallback,
        ):
            opened_fallback = web_app.open_in_chrome("http://127.0.0.1:8000")

        self.assertTrue(opened_fallback)
        mock_fallback.assert_called_once_with("http://127.0.0.1:8000", new=1)


if __name__ == "__main__":
    unittest.main()
