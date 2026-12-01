"""Unit tests covering Phase 1 flattening, taxonomy rules, naming, retries, and dry runs."""

from __future__ import annotations

import csv
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from googleapiclient.errors import HttpError

import organize_drive as od


def _make_http_error(status: int, reason: str = "") -> HttpError:
    """Create a mock Google API HttpError with status and optional JSON reason."""
    resp = MagicMock()
    resp.status = status
    resp.reason = f"HTTP {status}"
    payload = f'{{"error": {{"errors": [{{"reason": "{reason}"}}]}}}}'.encode()
    return HttpError(resp=resp, content=payload)


class TestFlatteningAndExclusions(unittest.TestCase):
    """Tests for duplicate filename handling and excluded folder pruning."""

    def test_make_unique_filename_regular_and_google_native(self) -> None:
        used = {"report.pdf", "project budget"}
        self.assertEqual(
            od.make_unique_filename("report.pdf", "application/pdf", used),
            "report (1).pdf",
        )
        self.assertEqual(
            od.make_unique_filename("report.pdf", "application/pdf", used),
            "report (2).pdf",
        )
        self.assertEqual(
            od.make_unique_filename(
                "Project Budget",
                "application/vnd.google-apps.document",
                used,
            ),
            "Project Budget (1)",
        )
        self.assertEqual(
            od.make_unique_filename("archive.tar.gz", "application/gzip", used),
            "archive.tar.gz",
        )
        self.assertEqual(
            od.make_unique_filename("archive.tar.gz", "application/gzip", used),
            "archive (1).tar.gz",
        )

    def test_scan_skips_colab_and_custom_excluded_subtrees(self) -> None:
        service = MagicMock()
        service.files().get().execute.return_value = {"id": "root_id", "name": "My Drive"}

        folders = [
            {"id": "f_colab", "name": "Colab Notebooks", "parents": ["root_id"]},
            {"id": "f_colab_sub", "name": "Experiments", "parents": ["f_colab"]},
            {"id": "f_custom", "name": "Keep Private", "parents": ["root_id"]},
            {"id": "f_ok", "name": "Old Folder", "parents": ["root_id"]},
            {"id": "f_ok_sub", "name": "Graduation", "parents": ["f_ok"]},
        ]
        files = [
            {
                "id": "file_colab",
                "name": "train.ipynb",
                "mimeType": "application/json",
                "parents": ["f_colab_sub"],
                "createdTime": "2026-06-01T10:00:00Z",
                "size": "120",
            },
            {
                "id": "file_custom",
                "name": "secret.txt",
                "mimeType": "text/plain",
                "parents": ["f_custom"],
                "createdTime": "2026-06-01T10:00:00Z",
                "size": "50",
            },
            {
                "id": "file_shared_orphan",
                "name": "shared_with_me.pdf",
                "mimeType": "application/pdf",
                "parents": ["external_folder"],
                "createdTime": "2026-06-01T10:00:00Z",
                "size": "1000",
            },
            {
                "id": "file_keep",
                "name": "IMG_20260512_143022.jpg",
                "mimeType": "image/jpeg",
                "parents": ["f_ok_sub"],
                "createdTime": "2026-05-12T14:30:22Z",
                "size": "4096",
            },
        ]

        with patch.object(od, "_paginate_drive_query", side_effect=[folders, files]):
            scan = od.scan_my_drive(
                service,
                frozenset({"colab notebooks", "keep private"}),
            )

        self.assertEqual([f.file_id for f in scan.files], ["file_keep"])
        self.assertEqual(scan.files[0].original_folder_hint, "Old Folder / Graduation")
        self.assertEqual({f.folder_id for f in scan.folders}, {"f_ok", "f_ok_sub"})


class TestTaxonomyAndNamingRules(unittest.TestCase):
    """Tests for Archive routing, Title Case subfolders, >=2 grouping, and filename rules."""

    def test_format_clean_title_case_removes_numbers_codes_and_underscores(self) -> None:
        self.assertEqual(
            od.format_clean_title_case("01_CS101_computer_science"),
            "Computer Science",
        )
        self.assertEqual(
            od.format_clean_title_case("Project DANILO"),
            "Project DANILO",
        )
        self.assertEqual(
            od.format_clean_title_case("GRADUATION_PHOTOS"),
            "Graduation Photos",
        )

    def test_archive_grouping_and_clean_filename_rules(self) -> None:
        now_utc = datetime(2026, 12, 1, tzinfo=UTC)
        items = [
            # 1) Older than 1 year -> Archive / 2024
            od.DriveFileItem(
                file_id="1",
                original_name="tax_summary.pdf",
                mime_type="application/pdf",
                parent_ids=["root"],
                original_folder_hint="Taxes",
                is_in_root=True,
                created_time="2024-04-10T09:00:00Z",
                modified_time="2024-04-10T09:00:00Z",
                size_bytes=1024,
            ),
            # 2 & 3) Two related graduation photos -> Photos and Media / Graduation Photos
            od.DriveFileItem(
                file_id="2",
                original_name="IMG_20260512_143022.jpg",
                mime_type="image/jpeg",
                parent_ids=["root"],
                original_folder_hint="Old / Grad",
                is_in_root=True,
                created_time="2026-05-12T14:30:22Z",
                modified_time="2026-05-12T14:30:22Z",
                size_bytes=2048,
            ),
            od.DriveFileItem(
                file_id="3",
                original_name="DSC_0045.jpg",
                mime_type="image/jpeg",
                parent_ids=["root"],
                original_folder_hint="Old / Grad",
                is_in_root=True,
                created_time="2026-05-12T15:00:00Z",
                modified_time="2026-05-12T15:00:00Z",
                size_bytes=2048,
            ),
            # 4) Singleton subfolder -> collapsed into main folder
            od.DriveFileItem(
                file_id="4",
                original_name="Scan_0001.pdf",
                mime_type="application/pdf",
                parent_ids=["root"],
                original_folder_hint="Bills",
                is_in_root=True,
                created_time="2026-09-15T12:00:00Z",
                modified_time="2026-09-15T12:00:00Z",
                size_bytes=512,
            ),
            # 5) Minecraft mod -> exact filename preserved
            od.DriveFileItem(
                file_id="5",
                original_name="sodium-fabric-mc1.21-0.5.11.jar",
                mime_type="application/java-archive",
                parent_ids=["root"],
                original_folder_hint="Mods",
                is_in_root=True,
                created_time="2026-08-01T12:00:00Z",
                modified_time="2026-08-01T12:00:00Z",
                size_bytes=500000,
            ),
            # 6) Software driver -> exact filename preserved
            od.DriveFileItem(
                file_id="6",
                original_name="nvidia_driver_560.81_setup.exe",
                mime_type="application/octet-stream",
                parent_ids=["root"],
                original_folder_hint="Drivers",
                is_in_root=True,
                created_time="2026-08-02T12:00:00Z",
                modified_time="2026-08-02T12:00:00Z",
                size_bytes=900000,
            ),
            # 7) Code asset -> exact filename preserved
            od.DriveFileItem(
                file_id="7",
                original_name="20260805_api_client.py",
                mime_type="text/x-python",
                parent_ids=["root"],
                original_folder_hint="Scripts",
                is_in_root=True,
                created_time="2026-08-05T12:00:00Z",
                modified_time="2026-08-05T12:00:00Z",
                size_bytes=400,
            ),
            # 8) Normal clean document -> left intact
            od.DriveFileItem(
                file_id="8",
                original_name="Resume John Doe.pdf",
                mime_type="application/pdf",
                parent_ids=["root"],
                original_folder_hint="Career",
                is_in_root=True,
                created_time="2026-10-01T12:00:00Z",
                modified_time="2026-10-01T12:00:00Z",
                size_bytes=3000,
            ),
        ]

        raw_decisions = [
            od.RawClassification(0, "Finance and Receipts", "Taxes", "tax_summary.pdf"),
            od.RawClassification(1, "Photos and Media", "01_graduation_photos", "Ceremony Stage"),
            od.RawClassification(2, "Photos and Media", "Graduation Photos", "Family Portrait"),
            od.RawClassification(3, "Finance and Receipts", "Utility Bills", "Electric_Bill_2026"),
            od.RawClassification(4, "Software and Drivers", "Minecraft Mods", "Minecraft Mod"),
            od.RawClassification(5, "Software and Drivers", "GPU Drivers", "Nvidia Driver"),
            od.RawClassification(6, "Active Projects", "Project DANILO", "API Client"),
            od.RawClassification(7, "Work and Career", "Resumes", "Updated Resume"),
        ]

        plans = od.finalize_organization_plan(
            items, raw_decisions, now_utc=now_utc, dry_run=True
        )

        self.assertEqual(plans[0].proposed_full_folder_path, "Archive / 2024")
        self.assertEqual(plans[1].proposed_full_folder_path, "Photos and Media / Graduation Photos")
        self.assertEqual(plans[1].proposed_filename, "2026-05-12 Ceremony Stage.jpg")
        self.assertNotIn("_", plans[1].proposed_filename)

        self.assertEqual(plans[2].proposed_full_folder_path, "Photos and Media / Graduation Photos")
        self.assertEqual(plans[2].proposed_filename, "2026-05-12 Family Portrait.jpg")

        # Singleton subfolder removed
        self.assertEqual(plans[3].proposed_full_folder_path, "Finance and Receipts")
        self.assertEqual(plans[3].proposed_filename, "2026-09-15 Electric Bill.pdf")

        # Software, game, code, and clean files preserve exact original filenames
        self.assertEqual(plans[4].proposed_filename, "sodium-fabric-mc1.21-0.5.11.jar")
        self.assertEqual(plans[5].proposed_filename, "nvidia_driver_560.81_setup.exe")
        self.assertEqual(plans[6].proposed_filename, "20260805_api_client.py")
        self.assertEqual(plans[7].proposed_filename, "Resume John Doe.pdf")


class TestBackoffAndDryRunPipeline(unittest.TestCase):
    """Tests for exponential backoff retries and dry-run batch execution."""

    def test_backoff_retries_transient_429_and_rate_limit_403(self) -> None:
        calls = 0

        def flaky_op() -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise _make_http_error(429, "rateLimitExceeded")
            if calls == 2:
                raise _make_http_error(403, "userRateLimitExceeded")
            return "ok"

        sleep_calls: list[float] = []
        result = od.call_with_backoff(flaky_op, max_retries=4, sleep_fn=sleep_calls.append)
        self.assertEqual(result, "ok")
        self.assertEqual(calls, 3)
        self.assertEqual(len(sleep_calls), 2)

    def test_backoff_does_not_retry_permanent_403(self) -> None:
        def forbidden_op() -> None:
            raise _make_http_error(403, "insufficientFilePermissions")

        with self.assertRaises(HttpError):
            od.call_with_backoff(forbidden_op, max_retries=3, sleep_fn=lambda _: None)

    def test_dry_run_batches_15_and_exports_csv_without_drive_writes(self) -> None:
        items = [
            od.DriveFileItem(
                file_id=f"id_{i}",
                original_name=f"IMG_20260601_{i:04d}.jpg",
                mime_type="image/jpeg",
                parent_ids=["nested_folder"],
                original_folder_hint="Camera Roll",
                is_in_root=False,
                created_time="2026-06-01T10:00:00Z",
                modified_time="2026-06-01T10:00:00Z",
                size_bytes=1024,
            )
            for i in range(26)
        ]
        scan = od.ScanResult(
            root_id="root_id",
            folders=[
                od.DriveFolderNode(
                    folder_id="nested_folder",
                    name="Camera Roll",
                    parent_ids=["root_id"],
                    folder_path="Camera Roll",
                    depth=1,
                )
            ],
            files=items,
        )

        mock_service = MagicMock()
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "drive_cleanup_plan.csv"
            config = od.OrganizerConfig(dry_run=True, plan_csv_file=csv_path)

            batch_sizes: list[int] = []

            def fake_llm_batch(batch_items, known_subfolders, cfg):
                batch_sizes.append(len(batch_items))
                return {
                    idx: od.RawClassification(
                        index=idx,
                        main_folder="Photos and Media",
                        subfolder="Summer Trip",
                        clean_filename="Beach Sunset",
                    )
                    for idx in range(len(batch_items))
                }

            with (
                patch.object(od, "preflight_check_llm"),
                patch.object(od, "authenticate_drive", return_value=mock_service),
                patch.object(od, "scan_my_drive", return_value=scan),
                patch.object(od, "extract_content_snippet", return_value=""),
                patch.object(od, "_invoke_llm_batch", side_effect=fake_llm_batch),
            ):
                plans = od.run_organizer(config)

            self.assertEqual(batch_sizes, [15, 11])
            self.assertEqual(len(plans), 26)
            mock_service.files().update.assert_not_called()
            mock_service.files().create.assert_not_called()
            self.assertTrue(csv_path.exists())

            with csv_path.open("r", encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 26)
            self.assertEqual(rows[0]["status"], "DRY_RUN_PROPOSED")
            self.assertEqual(rows[0]["proposed_full_folder_path"], "Photos and Media / Summer Trip")

    def test_ollama_request_uses_600s_timeout_num_ctx_and_think_fallback(self) -> None:
        od._MODELS_WITHOUT_THINK_SUPPORT.discard("qwen2.5:3b")
        config = od.OrganizerConfig(llm_provider="ollama", ollama_model="qwen2.5:3b")
        messages = [{"role": "user", "content": "classify"}]

        resp_400 = MagicMock()
        resp_400.status_code = 400

        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.raise_for_status.return_value = None
        resp_200.json.return_value = {"message": {"content": '{"items": []}'}}

        with patch.object(od.requests, "post", side_effect=[resp_400, resp_200]) as mock_post:
            parsed = od._request_ollama_batch(messages, config)

        self.assertEqual(parsed, {"items": []})
        self.assertEqual(mock_post.call_count, 2)

        first_call = mock_post.call_args_list[0]
        self.assertEqual(first_call.kwargs["timeout"], 600)
        self.assertEqual(first_call.kwargs["json"]["think"], False)
        self.assertEqual(
            first_call.kwargs["json"]["options"],
            {"num_ctx": 4096, "temperature": 0.1},
        )
        self.assertEqual(first_call.kwargs["json"]["format"], od.BATCH_JSON_SCHEMA)

        second_call = mock_post.call_args_list[1]
        self.assertEqual(second_call.kwargs["timeout"], 600)
        self.assertNotIn("think", second_call.kwargs["json"])
        self.assertEqual(second_call.kwargs["json"]["format"], od.BATCH_JSON_SCHEMA)
        self.assertEqual(
            second_call.kwargs["json"]["options"],
            {"num_ctx": 4096, "temperature": 0.1},
        )
        self.assertIn("qwen2.5:3b", od._MODELS_WITHOUT_THINK_SUPPORT)

    def test_gemini_request_and_rate_limit_pacing(self) -> None:
        config = od.OrganizerConfig(
            llm_provider="gemini",
            gemini_api_key="test-gemini-key",
            gemini_model="gemini-3.5-flash-lite",
        )
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "usr"},
        ]
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    '{"items": [{"index": 0, '
                                    '"main_folder": "Personal and Admin", '
                                    '"subfolder": "", "clean_filename": "Note.txt"}]}'
                                )
                            }
                        ]
                    }
                }
            ]
        }

        with patch.object(od.requests, "post", return_value=mock_resp) as mock_post:
            parsed = od._request_gemini_batch(messages, config)

        self.assertEqual(parsed["items"][0]["main_folder"], "Personal and Admin")
        call = mock_post.call_args
        self.assertEqual(
            call.args[0],
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-3.5-flash-lite:generateContent",
        )
        self.assertEqual(call.kwargs["headers"]["x-goog-api-key"], "test-gemini-key")
        self.assertEqual(
            call.kwargs["json"]["generationConfig"]["responseMimeType"],
            "application/json",
        )

        # Verify 4s pacing delay happens between batches for gemini
        items = [
            od.DriveFileItem(
                file_id=f"id_{i}",
                original_name=f"doc_{i}.txt",
                mime_type="text/plain",
                parent_ids=["root"],
                original_folder_hint="",
                is_in_root=True,
                created_time="2026-06-01T10:00:00Z",
                modified_time="2026-06-01T10:00:00Z",
                size_bytes=100,
            )
            for i in range(16)
        ]
        sleep_calls: list[float] = []
        with patch.object(od, "_invoke_llm_batch", return_value={}):
            od.classify_files_in_batches(items, config, sleep_fn=sleep_calls.append)
        self.assertEqual(sleep_calls, [od.GEMINI_BATCH_DELAY_SECONDS])

    def test_groq_request_uses_openai_compatible_endpoint(self) -> None:
        config = od.OrganizerConfig(
            llm_provider="groq",
            groq_api_key="test-groq-key",
            groq_model="llama-3.3-70b-versatile",
        )
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "usr"},
        ]
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status.return_value = None
        mock_resp.json.return_value = {
            "choices": [{"message": {"content": '{"items": []}'}}]
        }

        with patch.object(od.requests, "post", return_value=mock_resp) as mock_post:
            parsed = od._request_groq_batch(messages, config)

        self.assertEqual(parsed, {"items": []})
        call = mock_post.call_args
        self.assertEqual(call.args[0], "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer test-groq-key")
        self.assertEqual(call.kwargs["json"]["model"], "llama-3.3-70b-versatile")
        self.assertEqual(call.kwargs["json"]["response_format"], {"type": "json_object"})


class TestPickerScanAndResilientMoves(unittest.TestCase):
    """Tests for Google Picker subtree scanning and drive.file parent fallback."""

    def test_scan_selected_drive_items_walks_folders_and_skips_excluded(self) -> None:
        service = MagicMock()
        service.files().get().execute.side_effect = [
            {"id": "root_id"},
            {
                "id": "fld_keep",
                "name": "Project Assets",
                "mimeType": od.FOLDER_MIME_TYPE,
                "parents": ["root_id"],
                "trashed": False,
                "capabilities": {"canTrash": True},
            },
            {
                "id": "fld_colab",
                "name": "Colab Notebooks",
                "mimeType": od.FOLDER_MIME_TYPE,
                "parents": ["root_id"],
                "trashed": False,
            },
            {
                "id": "file_direct",
                "name": "receipt.pdf",
                "mimeType": "application/pdf",
                "parents": ["root_id"],
                "createdTime": "2026-07-01T10:00:00Z",
                "size": "512",
                "trashed": False,
            },
        ]

        children = [
            {
                "id": "file_inside",
                "name": "notes.md",
                "mimeType": "text/markdown",
                "parents": ["fld_keep"],
                "createdTime": "2026-07-02T10:00:00Z",
                "size": "256",
            }
        ]

        with patch.object(od, "_paginate_drive_query", return_value=children):
            scan = od.scan_selected_drive_items(
                service,
                ["fld_keep", "fld_colab", "file_direct"],
                frozenset({"colab notebooks"}),
            )

        self.assertEqual([f.file_id for f in scan.files], ["file_inside", "file_direct"])
        self.assertEqual(scan.files[0].original_folder_hint, "Project Assets")
        self.assertTrue(scan.files[1].is_in_root)
        self.assertEqual([fld.folder_id for fld in scan.folders], ["fld_keep"])

    def test_resilient_parent_update_falls_back_on_403(self) -> None:
        service = MagicMock()
        service.files().update().execute.side_effect = [
            _make_http_error(403, "insufficientFilePermissions"),
            {"id": "file_1", "name": "file.txt", "parents": ["dest_id"]},
        ]

        od._update_file_parents_resilient(
            service,
            file_id="file_1",
            add_parent="dest_id",
            remove_parents="unselected_parent",
            body={"name": "file.txt"},
        )
        last_kwargs = service.files().update.call_args.kwargs
        self.assertEqual(last_kwargs["addParents"], "dest_id")
        self.assertNotIn("removeParents", last_kwargs)


if __name__ == "__main__":
    unittest.main()
