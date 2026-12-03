"""Comprehensive parameterized regression tests for universal name sanitization, fault isolation, and token optimization."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from googleapiclient.errors import HttpError

import app as web_app
import organize_drive as od

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_JS_PATH = REPO_ROOT / "static" / "app.js"


def _make_config(scope_mode: str = "testing") -> web_app.WebAppConfig:
    """Create a deterministic WebAppConfig for edge-case endpoint tests."""
    return web_app.WebAppConfig(
        google_client_id="1234567890-abc.apps.googleusercontent.com",
        google_client_secret="super-secret-oauth-client-secret",
        redirect_uri="https://drive-organizer.vercel.app/auth/callback",
        app_base_url="https://drive-organizer.vercel.app",
        secret_key="unit-test-session-secret-key-at-least-32-bytes",
        scope_mode=scope_mode,
        google_picker_api_key="",
        google_app_id="1234567890",
        excluded_folders=("Colab Notebooks",),
    )


def _sign_in_test_client(client: TestClient, cfg: web_app.WebAppConfig) -> None:
    """Attach a valid encrypted HttpOnly session cookie to TestClient."""
    creds = web_app.Credentials(
        token="raw-google-access-token",
        refresh_token="raw-google-refresh-token",
        token_uri="https://oauth2.googleapis.com/token",
        client_id=cfg.google_client_id,
        client_secret=cfg.google_client_secret,
        scopes=[cfg.oauth_scope],
        expiry=(datetime.now(UTC) + timedelta(hours=1)).replace(tzinfo=None),
    )
    sealed = web_app._serialize_session_cookie(creds, cfg, "edge@example.com")
    client.cookies.set(web_app.SESSION_COOKIE_NAME, sealed)


def _make_http_error(status: int, reason: str = "", message: str = "Forbidden") -> HttpError:
    """Create a mock Google API HttpError."""
    resp = MagicMock()
    resp.status = status
    resp.reason = f"HTTP {status}"
    payload = json.dumps(
        {"error": {"message": message, "errors": [{"reason": reason}]}}
    ).encode("utf-8")
    return HttpError(resp=resp, content=payload)


class TestUniversalSanitizerAndParity(unittest.TestCase):
    """Parameterized tests for sanitize_drive_name across 14 edge-case categories and JS parity."""

    SANITIZER_CASES: tuple[tuple[str, str, bool, bool, str, str], ...] = (
        # (label, raw_name, is_renamed, is_folder, mime_type, expected)
        (
            "1_meet_chat_log_unrenamed",
            "RFPH Meeting - 2025/10/23 20:45 PST - Chat 2",
            False,
            False,
            "application/vnd.google-apps.document",
            "RFPH Meeting 2025 10 23 20 45 PST Chat 2",
        ),
        (
            "1_meet_chat_log_with_leading_date_renamed",
            "2025-10-23 RFPH Meeting - 20:45 PST - Chat 2",
            True,
            False,
            "application/vnd.google-apps.document",
            "2025-10-23 RFPH Meeting 20 45 PST Chat 2",
        ),
        (
            "1_meet_chat_log_clean_dated",
            "2025-10-23 RFPH Meeting 2045 PST Chat 2",
            True,
            False,
            "application/vnd.google-apps.document",
            "2025-10-23 RFPH Meeting 2045 PST Chat 2",
        ),
        (
            "2_heavy_underscores_snake_case",
            "final_v2_capstone_draft_2026_edited.docx",
            False,
            False,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "final v2 capstone draft 2026 edited.docx",
        ),
        (
            "3_pipes_brackets_wildcards_colons",
            "[URGENT] Q4 Report | Final: Version *2*.pdf",
            False,
            False,
            "application/pdf",
            "URGENT Q4 Report Final Version 2.pdf",
        ),
        (
            "3_quotes_angles_question_parens",
            '<Draft> "Budget"? (Copy) [2026].xlsx',
            False,
            False,
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "Draft Budget Copy 2026.xlsx",
        ),
        (
            "4_camscanner_filename_sanitized",
            "CamScanner 12-03-2026 08.30.pdf",
            False,
            False,
            "application/pdf",
            "CamScanner 12 03 2026 08.30.pdf",
        ),
        (
            "6_unicode_accents_and_emoji",
            "Résumé_José_2026 🚀.pdf",
            False,
            False,
            "application/pdf",
            "Résumé José 2026 🚀.pdf",
        ),
        (
            "6_unicode_cjk_emoji",
            "東京_旅行_メモ_2026 ✨.docx",
            False,
            False,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "東京 旅行 メモ 2026 ✨.docx",
        ),
        (
            "7_multiple_dots_trailing_spaces",
            "...project..notes.. .txt",
            False,
            False,
            "text/plain",
            "project notes.txt",
        ),
        (
            "7_leading_trailing_dots_and_spaces",
            "  ..quarterly...summary..  .pdf  ",
            False,
            False,
            "application/pdf",
            "quarterly summary.pdf",
        ),
        (
            "9_extensionless_google_doc_title",
            "Meeting Notes: 10/23/2025 - Team Sync",
            False,
            False,
            "application/vnd.google-apps.document",
            "Meeting Notes 10 23 2025 Team Sync",
        ),
        (
            "10_only_symbols_with_extension",
            "---___///:::.txt",
            False,
            False,
            "text/plain",
            "Untitled File.txt",
        ),
        (
            "10_only_symbols_extensionless",
            "---___///:::",
            False,
            False,
            "",
            "Untitled File",
        ),
        (
            "10_only_symbols_folder",
            "---___///:::",
            False,
            True,
            "",
            "General",
        ),
        (
            "11_double_extension_deduped",
            "2026-10-23 Invoice.pdf.pdf",
            True,
            False,
            "application/pdf",
            "2026-10-23 Invoice.pdf",
        ),
        (
            "11_compound_double_extension",
            "backup_2026.tar.gz.tar.gz",
            False,
            False,
            "application/gzip",
            "backup 2026.tar.gz",
        ),
        (
            "12_dashes_semicolons_commas_backslash",
            "Client\\Proposal – Phase 1 — Revised; Oct, 2026 (Final).pptx",
            False,
            False,
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "Client Proposal Phase 1 Revised Oct 2026 Final.pptx",
        ),
        (
            "13_control_chars_stripped",
            "Notes\t\n2026\r\x00Final.txt",
            False,
            False,
            "text/plain",
            "Notes 2026 Final.txt",
        ),
        (
            "14_folder_separators_stripped",
            "Work_and-Career/2026:Q4",
            False,
            True,
            "",
            "Work and Career 2026 Q4",
        ),
    )

    def test_sanitize_drive_name_categories(self) -> None:
        for label, raw_name, is_renamed, is_folder, mime_type, expected in self.SANITIZER_CASES:
            with self.subTest(case=label):
                actual = od.sanitize_drive_name(
                    raw_name,
                    is_renamed,
                    is_folder=is_folder,
                    mime_type=mime_type,
                )
                self.assertEqual(actual, expected)
                self.assertLessEqual(len(actual), od.MAX_DRIVE_NAME_LENGTH)

    def test_extremely_long_filenames_capped_to_200_preserving_extension(self) -> None:
        long_stem = ("Quarterly_Financial_Review-" * 12) + "Final"
        long_pdf = f"{long_stem}.pdf"
        self.assertGreater(len(long_pdf), 250)

        sanitized_pdf = od.sanitize_drive_name(long_pdf, is_renamed=False, mime_type="application/pdf")
        self.assertLessEqual(len(sanitized_pdf), 200)
        self.assertTrue(sanitized_pdf.endswith(".pdf"))
        self.assertNotIn("_", sanitized_pdf)
        self.assertNotIn("-", sanitized_pdf)

        long_doc = "Project_Sync_Notes_" * 16
        self.assertGreater(len(long_doc), 250)
        sanitized_doc = od.sanitize_drive_name(
            long_doc,
            is_renamed=False,
            mime_type="application/vnd.google-apps.document",
        )
        self.assertLessEqual(len(sanitized_doc), 200)
        self.assertNotIn("_", sanitized_doc)

    def test_python_and_browser_js_sanitizer_exact_parity(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("Node.js not installed in PATH")

        cases = [
            {
                "label": label,
                "name": raw_name,
                "is_renamed": is_renamed,
                "isFolder": is_folder,
                "mimeType": mime_type,
            }
            for label, raw_name, is_renamed, is_folder, mime_type, _ in self.SANITIZER_CASES
        ] + [
            {
                "label": "long_pdf",
                "name": ("Quarterly_Financial_Review-" * 12) + "Final.pdf",
                "is_renamed": False,
                "isFolder": False,
                "mimeType": "application/pdf",
            },
            {
                "label": "long_emoji_filename",
                "name": ("🚀_Project_Update_" * 18) + ".pdf",
                "is_renamed": False,
                "isFolder": False,
                "mimeType": "application/pdf",
            },
        ]

        script = (
            "const app = require(process.argv[1]);\n"
            "const cases = JSON.parse(process.argv[2]);\n"
            "const out = cases.map(c => app.sanitize_drive_name(c.name, c.is_renamed, "
            "{ isFolder: c.isFolder, mimeType: c.mimeType }));\n"
            "process.stdout.write(JSON.stringify(out));\n"
        )
        proc = subprocess.run(
            [node_bin, "-e", script, str(APP_JS_PATH), json.dumps(cases)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        js_results = json.loads(proc.stdout)
        for case, js_actual in zip(cases, js_results, strict=True):
            with self.subTest(parity_case=case["label"]):
                py_actual = od.sanitize_drive_name(
                    case["name"],
                    case["is_renamed"],
                    is_folder=case["isFolder"],
                    mime_type=case["mimeType"],
                )
                self.assertEqual(js_actual, py_actual)


class TestPlanPipelineEdgeCasesAndTokenOptimization(unittest.TestCase):
    """Tests for real-world file preservation, folder sanitization, fault isolation, and token savings."""

    def test_real_world_edge_cases_through_finalize_plan(self) -> None:
        now_utc = datetime(2026, 12, 3, tzinfo=UTC)
        cases = [
            (
                "meet_chat",
                "RFPH Meeting - 2025/10/23 20:45 PST - Chat 2",
                "application/vnd.google-apps.document",
                "Work and Career",
                "Meeting_Logs/2025-Q4",
                "RFPH Meeting 2025 10 23 20 45 PST Chat 2",
            ),
            (
                "snake_case_doc",
                "final_v2_capstone_draft_2026_edited.docx",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "University and Academics",
                "Capstone_Project-2026",
                "final v2 capstone draft 2026 edited.docx",
            ),
            (
                "pipes_brackets_wildcards",
                "[URGENT] Q4 Report | Final: Version *2*.pdf",
                "application/pdf",
                "Work and Career",
                "Quarterly:Reports|2026",
                "URGENT Q4 Report Final Version 2.pdf",
            ),
            (
                "camera_img",
                "IMG_20261130_214500.jpg",
                "image/jpeg",
                "Photos and Media",
                "Holiday_Trip-2026",
                "2026-11-30 Family Dinner.jpg",
            ),
            (
                "camscanner_pdf",
                "CamScanner 12-03-2026 08.30.pdf",
                "application/pdf",
                "Finance and Receipts",
                "Utility_Bills",
                "2026-12-03 Water Receipt.pdf",
            ),
            (
                "preserved_jar",
                "fabric-api-0.100.4+1.21.jar",
                "application/java-archive",
                "Software and Drivers",
                "Minecraft_Mods",
                "fabric-api-0.100.4+1.21.jar",
            ),
            (
                "preserved_exe",
                "setup_driver_v2.1.exe",
                "application/octet-stream",
                "Software and Drivers",
                "Device_Drivers",
                "setup_driver_v2.1.exe",
            ),
            (
                "preserved_code",
                "app.py",
                "text/x-python",
                "Active Projects",
                "Drive_Organizer",
                "app.py",
            ),
            (
                "unicode_emoji",
                "Résumé_José_2026 🚀.pdf",
                "application/pdf",
                "Work and Career",
                "Resumes_2026",
                "Résumé José 2026 🚀.pdf",
            ),
            (
                "multi_dots_spaces",
                "...project..notes.. .txt",
                "text/plain",
                "Active Projects",
                "Project Notes",
                "project notes.txt",
            ),
            (
                "only_symbols",
                "---___///:::.txt",
                "text/plain",
                "Needs Review",
                "---___",
                "Untitled File.txt",
            ),
        ]

        items = [
            od.DriveFileItem(
                file_id=f"f_{idx}",
                original_name=name,
                mime_type=mime,
                parent_ids=["root"],
                original_folder_hint="",
                is_in_root=True,
                created_time="2026-11-30T10:00:00Z",
                modified_time="2026-11-30T10:00:00Z",
                size_bytes=1024,
            )
            for idx, (_, name, mime, _, _, _) in enumerate(cases)
        ]

        # Give each subfolder twice or inspect sanitized folder output for >=2 pairs
        decisions = [
            od.RawClassification(
                index=idx,
                main_folder=main_folder,
                subfolder=subfolder,
                clean_filename=(
                    "Family Dinner"
                    if key == "camera_img"
                    else "Water Receipt"
                    if key == "camscanner_pdf"
                    else name
                ),
            )
            for idx, (key, name, _, main_folder, subfolder, _) in enumerate(cases)
        ]

        # Duplicate a second item into Work and Career / Meeting Logs so >=2 subfolder grouping keeps it
        items.append(
            od.DriveFileItem(
                file_id="f_extra",
                original_name="Weekly Sync Notes: 10/24/2025.txt",
                mime_type="text/plain",
                parent_ids=["root"],
                original_folder_hint="",
                is_in_root=True,
                created_time="2026-11-30T10:00:00Z",
                modified_time="2026-11-30T10:00:00Z",
                size_bytes=512,
            )
        )
        decisions.append(
            od.RawClassification(
                index=len(cases),
                main_folder="Work and Career",
                subfolder="Meeting_Logs/2025-Q4",
                clean_filename="",
            )
        )

        plans = od.finalize_organization_plan(items, decisions, now_utc=now_utc, dry_run=True)
        for idx, (key, _, _, _, _, expected_name) in enumerate(cases):
            with self.subTest(plan_case=key):
                self.assertEqual(plans[idx].proposed_filename, expected_name)
                for forbidden in ("_", "-", "/", ":"):
                    self.assertNotIn(forbidden, plans[idx].proposed_main_folder)
                    self.assertNotIn(forbidden, plans[idx].proposed_subfolder)

        self.assertEqual(plans[0].proposed_full_folder_path, "Work and Career / Meeting Logs")

    def test_token_optimization_batch_sizes_snippets_and_compact_json(self) -> None:
        self.assertEqual(od.get_batch_size_for_provider("gemini"), 25)
        self.assertEqual(od.get_batch_size_for_provider("openrouter"), 25)
        self.assertEqual(od.get_batch_size_for_provider("ollama"), 10)
        self.assertEqual(od.OrganizerConfig(llm_provider="gemini").batch_size, 25)
        self.assertEqual(od.OrganizerConfig(llm_provider="openrouter").batch_size, 25)
        self.assertEqual(od.OrganizerConfig(llm_provider="ollama").batch_size, 10)

        long_snippet = "  Alpha   beta \n\t gamma " * 40
        trimmed = od.trim_snippet(long_snippet)
        self.assertLessEqual(len(trimmed), 220)
        self.assertNotIn("  ", trimmed)
        self.assertNotIn("\n", trimmed)

        item = od.DriveFileItem(
            file_id="f1",
            original_name="Notes.txt",
            mime_type="text/plain",
            parent_ids=["root"],
            original_folder_hint="Work",
            is_in_root=True,
            created_time="2026-11-01T10:00:00Z",
            modified_time="2026-11-01T10:00:00Z",
            size_bytes=100,
            text_snippet=long_snippet,
        )
        messages = od._build_llm_messages([item], [("Work and Career", "Meeting Notes")])
        user_json = json.loads(messages[1]["content"])
        self.assertEqual(set(user_json["files"][0].keys()), {"i", "n", "m", "d", "h", "t"})
        self.assertLessEqual(len(user_json["files"][0]["t"]), 220)
        self.assertEqual(user_json["sub"], [["Work and Career", "Meeting Notes"]])

        # Verify _invoke_llm_batch parses compact keys (i, f, s, n)
        compact_resp = {"items": [{"i": 0, "f": "Work and Career", "s": "Syncs", "n": ""}]}
        with patch.object(od, "_request_gemini_batch", return_value=compact_resp):
            mapped = od._invoke_llm_batch(
                [item],
                [],
                od.OrganizerConfig(llm_provider="gemini", gemini_api_key="key"),
            )
        self.assertEqual(mapped[0].main_folder, "Work and Career")
        self.assertEqual(mapped[0].subfolder, "Syncs")

        # Verify browser JS token optimization parity (batch sizes, 220-char snippet, compact keys)
        node_bin = shutil.which("node")
        if node_bin:
            script = (
                "const app = require(process.argv[1]);\n"
                "const msgs = app.buildLlmMessages([{\n"
                "  original_name: 'Notes.txt', mime_type: 'text/plain', created_date: '2026-11-01',\n"
                "  original_folder_hint: 'Work', text_snippet: '  Alpha   beta \\n\\t ' + 'x'.repeat(300)\n"
                "}], [['Work and Career', 'Meeting Notes']]);\n"
                "const usr = JSON.parse(msgs[1].content);\n"
                "const out = {\n"
                "  geminiBatch: app.getBatchSizeForProvider('gemini'),\n"
                "  openrouterBatch: app.getBatchSizeForProvider('openrouter'),\n"
                "  ollamaBatch: app.getBatchSizeForProvider('ollama'),\n"
                "  keys: Object.keys(usr.files[0]),\n"
                "  snippetLen: usr.files[0].t.length,\n"
                "  extracted: app.extractJsonObject(JSON.stringify({items:[{i:0,f:'Work and Career',s:'Notes',n:''}]})),\n"
                "};\n"
                "process.stdout.write(JSON.stringify(out));\n"
            )
            proc = subprocess.run(
                [node_bin, "-e", script, str(APP_JS_PATH)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            js_meta = json.loads(proc.stdout)
            self.assertEqual(js_meta["geminiBatch"], 25)
            self.assertEqual(js_meta["openrouterBatch"], 25)
            self.assertEqual(js_meta["ollamaBatch"], 10)
            self.assertEqual(set(js_meta["keys"]), {"i", "n", "m", "d", "h", "t"})
            self.assertEqual(js_meta["snippetLen"], 220)
            self.assertEqual(js_meta["extracted"]["items"][0]["f"], "Work and Career")

    def test_fault_isolation_and_untouched_drive_chars_in_web_endpoints(self) -> None:
        cfg = _make_config("testing")
        mock_service = MagicMock()

        def fail_on_bad_file(**kwargs):
            req = MagicMock()
            if kwargs.get("fileId") == "bad_file":
                req.execute.side_effect = _make_http_error(
                    403, "insufficientFilePermissions", "Cannot move bad_file"
                )
            else:
                req.execute.return_value = {"id": kwargs.get("fileId"), "parents": ["dest"]}
            return req

        mock_service.files().list().execute.return_value = {"files": []}
        mock_service.files().create().execute.return_value = {"id": "folder_id"}
        mock_service.files().update.side_effect = fail_on_bad_file

        # 1) /api/drive/plan per-file isolation when one item throws unexpectedly
        with (
            patch.object(web_app, "load_web_config", return_value=cfg),
            patch.object(od, "should_preserve_exact_filename", side_effect=[RuntimeError("boom"), False]),
        ):
            with TestClient(web_app.app) as client:
                _sign_in_test_client(client, cfg)
                plan_res = client.post(
                    "/api/drive/plan",
                    json={
                        "files": [
                            {
                                "file_id": "broken_plan",
                                "original_name": "bad.txt",
                                "mime_type": "text/plain",
                                "created_time": "2026-11-01T10:00:00Z",
                            },
                            {
                                "file_id": "good_plan",
                                "original_name": "RFPH Meeting - 2025/10/23 20:45 PST - Chat 2",
                                "mime_type": "application/vnd.google-apps.document",
                                "created_time": "2026-11-01T10:00:00Z",
                            },
                        ],
                        "decisions": [
                            {"index": 0, "main_folder": "Personal and Admin", "subfolder": "", "clean_filename": ""},
                            {"index": 1, "main_folder": "Work and Career", "subfolder": "Team_Sync", "clean_filename": ""},
                        ],
                    },
                )
                self.assertEqual(plan_res.status_code, 200)
                rows = plan_res.json()["items"]
                self.assertEqual(rows[0]["status"], "NEEDS_REVIEW")
                self.assertIn("boom", rows[0]["error_reason"])
                self.assertEqual(rows[1]["status"], "DRY_RUN_PROPOSED")
                self.assertEqual(
                    rows[1]["proposed_filename"],
                    "RFPH Meeting 2025 10 23 20 45 PST Chat 2",
                )

        # 2) /api/drive/apply isolates per-file API error and preserves untouched Drive filenames with slashes/colons
        with (
            patch.object(web_app, "load_web_config", return_value=cfg),
            patch.object(web_app, "_build_drive_service", return_value=mock_service),
        ):
            with TestClient(web_app.app) as client:
                _sign_in_test_client(client, cfg)
                apply_res = client.post(
                    "/api/drive/apply",
                    json={
                        "confirmed": True,
                        "root_id": "root_id",
                        "selected_items": [
                            {
                                "file_id": "bad_file",
                                "original_filename": "Locked.pdf",
                                "original_folder_path": "(Root)",
                                "flattened_root_filename": "Locked.pdf",
                                "proposed_main_folder": "Personal and Admin",
                                "proposed_subfolder": "",
                                "proposed_filename": "Locked.pdf",
                                "renamed": False,
                                "mime_type": "application/pdf",
                                "is_in_root": True,
                            },
                            {
                                "file_id": "untouched_messy",
                                "original_filename": "RFPH Meeting - 2025/10/23 20:45 PST - Chat 2",
                                "original_folder_path": "(Root)",
                                "flattened_root_filename": "RFPH Meeting - 2025/10/23 20:45 PST - Chat 2",
                                "proposed_main_folder": "Work and Career",
                                "proposed_subfolder": "Meeting_Logs",
                                "proposed_filename": "RFPH Meeting - 2025/10/23 20:45 PST - Chat 2",
                                "renamed": False,
                                "mime_type": "application/vnd.google-apps.document",
                                "is_in_root": True,
                            },
                        ],
                    },
                )
                self.assertEqual(apply_res.status_code, 200)
                body = apply_res.json()
                self.assertEqual(body["applied_count"], 1)
                self.assertEqual(body["failed_count"], 1)
                self.assertEqual(body["items"][0]["status"], "FAILED")
                self.assertIn("Cannot move bad_file", body["items"][0]["error_reason"])
                self.assertEqual(body["items"][1]["status"], "MOVED")
                self.assertEqual(body["items"][1]["proposed_full_folder_path"], "Work and Career / Meeting Logs")
                self.assertEqual(
                    body["items"][1]["proposed_filename"],
                    "RFPH Meeting - 2025/10/23 20:45 PST - Chat 2",
                )


if __name__ == "__main__":
    unittest.main()
