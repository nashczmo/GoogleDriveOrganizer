"""Two-phase Google Drive organizer with content analysis and batched LLM sorting."""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import random
import re
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

import requests
from dotenv import load_dotenv
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

T = TypeVar("T")
ProgressCallback = Callable[[str, int, str], None]

SCOPES: list[str] = ["https://www.googleapis.com/auth/drive"]
CLOUD_BATCH_SIZE = 25
OLLAMA_BATCH_SIZE = 10
BATCH_SIZE = CLOUD_BATCH_SIZE
SNIPPET_LIMIT = 220
MAX_DRIVE_NAME_LENGTH = 200
ARCHIVE_AGE_DAYS = 365
OLLAMA_REQUEST_TIMEOUT = 600
GEMINI_BATCH_DELAY_SECONDS = 4.0
SUPPORTED_LLM_PROVIDERS: frozenset[str] = frozenset(
    {"ollama", "openrouter", "gemini", "groq"}
)
_MODELS_WITHOUT_THINK_SUPPORT: set[str] = set()

FOLDER_MIME_TYPE = "application/vnd.google-apps.folder"
GOOGLE_DOC_MIME = "application/vnd.google-apps.document"
GOOGLE_SHEET_MIME = "application/vnd.google-apps.spreadsheet"
GOOGLE_SLIDES_MIME = "application/vnd.google-apps.presentation"
EXPORTABLE_GOOGLE_MIMES = {
    GOOGLE_DOC_MIME,
    GOOGLE_SHEET_MIME,
    GOOGLE_SLIDES_MIME,
}

ALLOWED_TOP_FOLDERS: tuple[str, ...] = (
    "Active Projects",
    "University and Academics",
    "Work and Career",
    "Finance and Receipts",
    "Software and Drivers",
    "Photos and Media",
    "Personal and Admin",
    "Archive",
    "Needs Review",
)

CANONICAL_FOLDER_LOOKUP: dict[str, str] = {
    name.casefold(): name for name in ALLOWED_TOP_FOLDERS
}

MINOR_TITLE_WORDS: frozenset[str] = frozenset(
    {"and", "or", "of", "in", "on", "for", "to", "the", "a", "an", "at", "by", "with"}
)

TEXT_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/json",
        "application/ld+json",
        "application/xml",
        "application/javascript",
        "application/x-javascript",
        "application/typescript",
        "application/x-yaml",
        "application/yaml",
        "application/toml",
        "application/sql",
        "application/x-sh",
        "application/x-python-code",
        "application/csv",
    }
)

TEXT_CODE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".csv",
        ".tsv",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".py",
        ".pyi",
        ".ipynb",
        ".js",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".jsx",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".xml",
        ".sql",
        ".sh",
        ".ps1",
        ".bat",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
        ".cs",
        ".java",
        ".kt",
        ".go",
        ".rs",
        ".rb",
        ".php",
        ".lua",
        ".r",
        ".swift",
        ".tex",
        ".log",
    }
)

INSTALLER_DRIVER_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".exe",
        ".msi",
        ".msix",
        ".dmg",
        ".pkg",
        ".deb",
        ".rpm",
        ".apk",
        ".iso",
        ".img",
        ".inf",
        ".sys",
        ".dll",
        ".cab",
        ".bin",
        ".run",
        ".appimage",
    }
)

GAME_MINECRAFT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".jar",
        ".mcpack",
        ".mcworld",
        ".mcaddon",
        ".mctemplate",
        ".schematic",
        ".schem",
        ".litematic",
        ".nbt",
        ".dat",
        ".mca",
        ".mcr",
        ".pak",
        ".unitypackage",
        ".sav",
        ".wad",
        ".vpk",
    }
)

PROSE_DOCUMENT_EXTENSIONS: frozenset[str] = frozenset(
    {".txt", ".md", ".markdown", ".csv", ".tsv", ".log"}
)

CODE_ASSET_EXTENSIONS: frozenset[str] = (TEXT_CODE_EXTENSIONS - PROSE_DOCUMENT_EXTENSIONS) | frozenset(
    {
        ".svg",
        ".vue",
        ".svelte",
        ".gradle",
        ".lock",
        ".whl",
        ".tar.gz",
        ".tgz",
        ".dart",
    }
)

EXACT_CODE_FILENAMES: frozenset[str] = frozenset(
    {
        "makefile",
        "dockerfile",
        "cmakelists.txt",
        "requirements.txt",
        "package.json",
        "package-lock.json",
        "pyproject.toml",
        "cargo.toml",
        "cargo.lock",
        "go.mod",
        "go.sum",
        "readme.md",
        "license",
        ".gitignore",
        ".env.example",
    }
)

INSTALLER_DRIVER_KEYWORDS: tuple[str, ...] = (
    "setup",
    "installer",
    "driver",
    "firmware",
    "bios",
    "vcredist",
    "redist",
)

GAME_KEYWORDS: tuple[str, ...] = (
    "minecraft",
    "forge",
    "fabric",
    "neoforge",
    "quilt",
    "optifine",
    "sodium",
    "iris",
    "shader",
    "resourcepack",
    "modpack",
    "curseforge",
    "modrinth",
    "datapack",
)

COMPOUND_EXTENSIONS: tuple[str, ...] = (".tar.gz", ".tar.bz2", ".tar.xz")

RETRYABLE_HTTP_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})
RETRYABLE_403_REASONS: frozenset[str] = frozenset(
    {
        "rateLimitExceeded",
        "userRateLimitExceeded",
        "quotaExceeded",
        "sharingRateLimitExceeded",
        "backendError",
    }
)

CLEAN_DATED_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} [A-Za-z][A-Za-z ]*$")
LEADING_DATE_STAMP_RE = re.compile(r"^((?:19|20)\d{2}-\d{2}-\d{2})(?:\s+|$)(.*)$")
SEPARATOR_CHARS_RE = re.compile(r"[\/\\:*?\"<>|_\-\u2010-\u2015\u2212;,()\[\]]+")
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
SINGLE_EXTENSION_RE = re.compile(r"\.([A-Za-z0-9]{1,15})$")
MULTI_DOTS_RE = re.compile(r"\.{2,}")
BOUNDARY_DOTS_RE = re.compile(r"(?:^|\s)\.+(?=\s|$)")
MESSY_FILE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^(img|dsc|dcim|pxl|mvimg|vid|mov|gopr|dji)[_\-\s]?\d+", re.IGNORECASE),
    re.compile(
        r"^(screen\s?shot|screenshot)(?:$|[_\-\s]+(?:\d+|\(\d+\)))",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:whatsapp(?:[_\-\s]+(?:image|video|audio|doc))?|fb_img|received|photo|image)[_\-\s]+\d+",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(scan|scanned|camscanner|adobe\s?scan|genius\s?scan|doc|document|ccf|epson)[_\-\s]+\d+",
        re.IGNORECASE,
    ),
    re.compile(
        r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        re.IGNORECASE,
    ),
    re.compile(r"^\d{4}[-_]?\d{2}[-_]?\d{2}([_\-\s]+\d+)*$"),
    re.compile(r"^\d{8,}$"),
)

BATCH_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "i": {"type": "integer"},
                    "f": {
                        "type": "string",
                        "enum": list(ALLOWED_TOP_FOLDERS),
                    },
                    "s": {"type": "string"},
                    "n": {"type": "string"},
                },
                "required": ["i", "f", "s", "n"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}

GEMINI_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "items": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "i": {"type": "INTEGER"},
                    "f": {
                        "type": "STRING",
                        "enum": list(ALLOWED_TOP_FOLDERS),
                    },
                    "s": {"type": "STRING"},
                    "n": {"type": "STRING"},
                },
                "required": ["i", "f", "s", "n"],
            },
        }
    },
    "required": ["items"],
}

console = Console()
logger = logging.getLogger("drive_organizer")


def get_batch_size_for_provider(provider: str) -> int:
    """Return optimal LLM batch size: 10 for local Ollama, 25 for cloud APIs."""
    return OLLAMA_BATCH_SIZE if provider.strip().lower() == "ollama" else CLOUD_BATCH_SIZE


@dataclass(frozen=True)
class OrganizerConfig:
    """Runtime configuration loaded from environment variables and CLI flags."""

    dry_run: bool = True
    excluded_folders: frozenset[str] = frozenset({"colab notebooks"})
    llm_provider: str = "ollama"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:3b"
    openrouter_api_key: str = ""
    openrouter_model: str = "openai/gpt-4o-mini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_api_key: str = ""
    groq_model: str = "llama-3.3-70b-versatile"
    credentials_file: Path = Path("credentials.json")
    token_file: Path = Path("token.json")
    plan_csv_file: Path = Path("drive_cleanup_plan.csv")
    batch_size: int = 0

    def __post_init__(self) -> None:
        if self.batch_size <= 0:
            object.__setattr__(
                self,
                "batch_size",
                get_batch_size_for_provider(self.llm_provider),
            )


@dataclass
class DriveFolderNode:
    """Metadata for a folder inside My Drive."""

    folder_id: str
    name: str
    parent_ids: list[str]
    folder_path: str
    depth: int
    can_trash: bool = True


@dataclass
class DriveFileItem:
    """Metadata and extracted snippet for a file inside My Drive."""

    file_id: str
    original_name: str
    mime_type: str
    parent_ids: list[str]
    original_folder_hint: str
    is_in_root: bool
    created_time: str
    modified_time: str
    size_bytes: int
    can_move: bool = True
    can_rename: bool = True
    flattened_root_name: str = ""
    text_snippet: str = ""
    flatten_error: str = ""


@dataclass
class ScanResult:
    """Complete result of scanning My Drive from the root folder."""

    root_id: str
    root_existing_names: set[str] = field(default_factory=set)
    folders: list[DriveFolderNode] = field(default_factory=list)
    files: list[DriveFileItem] = field(default_factory=list)


@dataclass
class RawClassification:
    """Raw classification returned by the LLM for a single item."""

    index: int
    main_folder: str
    subfolder: str
    clean_filename: str


@dataclass
class PlannedFileAction:
    """Final validated move and rename plan for a single Drive file."""

    file_id: str
    original_filename: str
    original_folder_path: str
    flattened_root_filename: str
    proposed_main_folder: str
    proposed_subfolder: str
    proposed_full_folder_path: str
    proposed_filename: str
    renamed: bool
    mime_type: str
    created_date: str
    size_bytes: int
    status: str = "DRY_RUN_PROPOSED"
    can_move: bool = True
    can_rename: bool = True
    error_reason: str = ""


def _parse_bool(value: str | None, default: bool = True) -> bool:
    """Parse boolean environment strings safely."""
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def load_config(dry_run_override: bool | None = None) -> OrganizerConfig:
    """Load configuration from `.env` and process environment variables."""
    load_dotenv(override=False)
    raw_excluded = os.getenv("EXCLUDED_FOLDERS", "Colab Notebooks")
    excluded = {
        entry.strip().casefold()
        for entry in raw_excluded.split(",")
        if entry.strip()
    }
    excluded.add("colab notebooks")

    dry_run = _parse_bool(os.getenv("DRY_RUN"), default=True)
    if dry_run_override is not None:
        dry_run = dry_run_override

    provider = os.getenv("LLM_PROVIDER", "ollama").strip().lower()
    if provider not in SUPPORTED_LLM_PROVIDERS:
        raise ValueError(
            f"Unsupported LLM_PROVIDER '{provider}'. Expected 'ollama', 'openrouter', "
            "'gemini', or 'groq'."
        )

    return OrganizerConfig(
        dry_run=dry_run,
        excluded_folders=frozenset(excluded),
        llm_provider=provider,
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/"),
        ollama_model=os.getenv("OLLAMA_MODEL", "qwen2.5:3b").strip(),
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY", "").strip(),
        openrouter_model=os.getenv("OPENROUTER_MODEL", "openai/gpt-4o-mini").strip(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip(),
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_model=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip(),
        credentials_file=Path(os.getenv("CREDENTIALS_FILE", "credentials.json")),
        token_file=Path(os.getenv("TOKEN_FILE", "token.json")),
        plan_csv_file=Path(os.getenv("PLAN_CSV_FILE", "drive_cleanup_plan.csv")),
    )


def _extract_http_error_reason(error: HttpError) -> str:
    """Extract the Google Drive error reason string from an HttpError payload."""
    content = getattr(error, "content", b"")
    if isinstance(content, bytes):
        text = content.decode("utf-8", errors="ignore")
    else:
        text = str(content)
    try:
        payload = json.loads(text)
    except ValueError:
        return ""
    errors = payload.get("error", {}).get("errors", [])
    if isinstance(errors, list) and errors:
        reason = errors[0].get("reason", "")
        return str(reason)
    return ""


def is_retryable_drive_error(error: Exception) -> bool:
    """Determine whether a Drive API or network exception should be retried."""
    if isinstance(error, (TimeoutError, ConnectionError, OSError)):
        return True
    if not isinstance(error, HttpError):
        return False
    status = getattr(error.resp, "status", None)
    if status in RETRYABLE_HTTP_STATUS_CODES:
        return True
    if status == 403:
        return _extract_http_error_reason(error) in RETRYABLE_403_REASONS
    return False


def call_with_backoff(
    operation: Callable[[], T],
    *,
    max_retries: int = 6,
    base_delay: float = 1.0,
    max_delay: float = 64.0,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """Execute a callable with truncated exponential backoff and jitter."""
    attempt = 0
    while True:
        try:
            return operation()
        except Exception as exc:
            if attempt >= max_retries or not is_retryable_drive_error(exc):
                raise
            delay = min(max_delay, base_delay * (2**attempt)) + random.uniform(0.0, 1.0)
            logger.warning(
                "Transient Drive API error (%s). Retrying in %.2fs (attempt %d/%d)...",
                exc,
                delay,
                attempt + 1,
                max_retries,
            )
            sleep_fn(delay)
            attempt += 1


def execute_with_backoff(
    request: Any,
    *,
    max_retries: int = 6,
    base_delay: float = 1.0,
    max_delay: float = 64.0,
) -> Any:
    """Execute a Google API request object using exponential backoff retries."""
    return call_with_backoff(
        request.execute,
        max_retries=max_retries,
        base_delay=base_delay,
        max_delay=max_delay,
    )


def authenticate_drive(config: OrganizerConfig) -> Any:
    """Authenticate with Google Drive API v3 using OAuth desktop credentials."""
    creds: Credentials | None = None
    if config.token_file.exists():
        creds = Credentials.from_authorized_user_file(str(config.token_file), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except RefreshError:
                logger.info("Stored OAuth token expired or revoked; starting fresh sign-in.")
                creds = None
        if not creds or not creds.valid:
            if not config.credentials_file.exists():
                raise FileNotFoundError(
                    f"Missing '{config.credentials_file}'. Follow the Google Cloud Console "
                    "setup steps in README.md to download credentials.json first."
                )
            flow = InstalledAppFlow.from_client_secrets_file(
                str(config.credentials_file), SCOPES
            )
            creds = flow.run_local_server(port=0)

        config.token_file.write_text(creds.to_json(), encoding="utf-8")
        try:
            os.chmod(config.token_file, 0o600)
        except OSError:
            pass

    return build("drive", "v3", credentials=creds, cache_discovery=False)


def preflight_check_llm(config: OrganizerConfig) -> None:
    """Validate LLM provider connectivity/configuration before touching Drive."""
    if config.llm_provider == "ollama":
        url = f"{config.ollama_base_url}/api/tags"
        try:
            response = requests.get(url, timeout=10)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise RuntimeError(
                f"Cannot reach local Ollama at '{config.ollama_base_url}'. "
                "Start Ollama first (e.g., `ollama serve`) or switch LLM_PROVIDER in .env "
                "(openrouter, gemini, or groq)."
            ) from exc

        models_payload = response.json().get("models", [])
        available_names = {
            str(m.get("name", "")).strip()
            for m in models_payload
            if isinstance(m, dict)
        }
        base_matches = {name.split(":")[0] for name in available_names}
        target_base = config.ollama_model.split(":")[0]
        if (
            available_names
            and config.ollama_model not in available_names
            and target_base not in base_matches
        ):
            logger.warning(
                "Ollama model '%s' was not found in /api/tags (%s). "
                "Run `ollama pull %s` if requests fail.",
                config.ollama_model,
                ", ".join(sorted(available_names)),
                config.ollama_model,
            )
    elif config.llm_provider == "openrouter":
        if (
            not config.openrouter_api_key
            or config.openrouter_api_key == "your_openrouter_api_key_here"
        ):
            raise RuntimeError(
                "OPENROUTER_API_KEY is missing or still set to the placeholder value in .env."
            )
    elif config.llm_provider == "gemini":
        if (
            not config.gemini_api_key
            or config.gemini_api_key == "your_gemini_api_key_here"
        ):
            raise RuntimeError(
                "GEMINI_API_KEY is missing or still set to the placeholder value in .env."
            )
    elif config.llm_provider == "groq":
        if (
            not config.groq_api_key
            or config.groq_api_key == "your_groq_api_key_here"
        ):
            raise RuntimeError(
                "GROQ_API_KEY is missing or still set to the placeholder value in .env."
            )


def _paginate_drive_query(service: Any, query: str, fields: str) -> list[dict[str, Any]]:
    """List all matching My Drive resources across pages."""
    results: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        req = service.files().list(
            q=query,
            corpora="user",
            includeItemsFromAllDrives=False,
            supportsAllDrives=False,
            pageSize=1000,
            pageToken=page_token,
            fields=f"nextPageToken, files({fields})",
        )
        response = execute_with_backoff(req)
        results.extend(response.get("files", []))
        page_token = response.get("nextPageToken")
        if not page_token:
            break
    return results


def scan_my_drive(service: Any, excluded_folders: frozenset[str]) -> ScanResult:
    """Recursively scan non-trashed My Drive folders and files, skipping excluded trees."""
    root_meta = execute_with_backoff(service.files().get(fileId="root", fields="id, name"))
    root_id = str(root_meta["id"])

    raw_folders = _paginate_drive_query(
        service,
        query=f"mimeType = '{FOLDER_MIME_TYPE}' and trashed = false",
        fields="id, name, parents, createdTime, capabilities(canTrash)",
    )

    children_by_parent: dict[str, list[dict[str, Any]]] = {}
    for folder in raw_folders:
        for parent_id in folder.get("parents") or []:
            children_by_parent.setdefault(parent_id, []).append(folder)

    folder_nodes_by_id: dict[str, DriveFolderNode] = {}
    queue: deque[tuple[str, str, int]] = deque([(root_id, "", 0)])
    visited_folders: set[str] = {root_id}

    while queue:
        current_id, current_path, depth = queue.popleft()
        for child in children_by_parent.get(current_id, []):
            child_id = str(child["id"])
            child_name = str(child.get("name", "Untitled"))
            if child_id in visited_folders:
                continue
            if child_name.strip().casefold() in excluded_folders:
                logger.info("Skipping excluded folder subtree: %s", child_name)
                continue
            visited_folders.add(child_id)
            child_path = f"{current_path} / {child_name}" if current_path else child_name
            can_trash = bool(child.get("capabilities", {}).get("canTrash", True))
            node = DriveFolderNode(
                folder_id=child_id,
                name=child_name,
                parent_ids=list(child.get("parents") or []),
                folder_path=child_path,
                depth=depth + 1,
                can_trash=can_trash,
            )
            folder_nodes_by_id[child_id] = node
            queue.append((child_id, child_path, depth + 1))

    raw_files = _paginate_drive_query(
        service,
        query=f"mimeType != '{FOLDER_MIME_TYPE}' and trashed = false",
        fields=(
            "id, name, mimeType, parents, createdTime, modifiedTime, size, "
            "capabilities(canMoveItemWithinDrive, canRename)"
        ),
    )

    scan = ScanResult(root_id=root_id, folders=list(folder_nodes_by_id.values()))
    for raw_file in raw_files:
        parents = list(raw_file.get("parents") or [])
        if not parents:
            continue
        is_in_root = root_id in parents
        matched_folder_paths = [
            folder_nodes_by_id[p].folder_path for p in parents if p in folder_nodes_by_id
        ]
        if not is_in_root and not matched_folder_paths:
            # Skip "Shared with me" orphans or files living inside excluded folders.
            continue

        file_name = str(raw_file.get("name", "Untitled"))
        if is_in_root:
            scan.root_existing_names.add(file_name.casefold())

        size_raw = raw_file.get("size")
        size_bytes = int(size_raw) if size_raw is not None else 0
        caps = raw_file.get("capabilities", {})

        scan.files.append(
            DriveFileItem(
                file_id=str(raw_file["id"]),
                original_name=file_name,
                mime_type=str(raw_file.get("mimeType", "application/octet-stream")),
                parent_ids=parents,
                original_folder_hint="" if is_in_root else matched_folder_paths[0],
                is_in_root=is_in_root,
                created_time=str(raw_file.get("createdTime", "")),
                modified_time=str(raw_file.get("modifiedTime", "")),
                size_bytes=size_bytes,
                can_move=bool(caps.get("canMoveItemWithinDrive", True)),
                can_rename=bool(caps.get("canRename", True)),
            )
        )

    return scan


def _build_drive_file_item(
    raw_file: dict[str, Any],
    *,
    is_in_root: bool,
    original_folder_hint: str,
) -> DriveFileItem:
    """Construct a DriveFileItem from a Drive API file metadata dictionary."""
    size_raw = raw_file.get("size")
    size_bytes = int(size_raw) if size_raw is not None else 0
    caps = raw_file.get("capabilities", {})
    return DriveFileItem(
        file_id=str(raw_file["id"]),
        original_name=str(raw_file.get("name", "Untitled")),
        mime_type=str(raw_file.get("mimeType", "application/octet-stream")),
        parent_ids=list(raw_file.get("parents") or []),
        original_folder_hint=original_folder_hint,
        is_in_root=is_in_root,
        created_time=str(raw_file.get("createdTime", "")),
        modified_time=str(raw_file.get("modifiedTime", "")),
        size_bytes=size_bytes,
        can_move=bool(caps.get("canMoveItemWithinDrive", True)),
        can_rename=bool(caps.get("canRename", True)),
    )


def scan_selected_drive_items(
    service: Any,
    selected_ids: list[str],
    excluded_folders: frozenset[str],
) -> ScanResult:
    """Scan user-selected files and folder subtrees (used in drive.file Picker mode)."""
    try:
        root_meta = execute_with_backoff(service.files().get(fileId="root", fields="id"))
        root_id = str(root_meta.get("id") or "root")
    except HttpError:
        root_id = "root"

    known_root_file_ids: set[str] = set()
    if root_id == "root":
        try:
            root_files = _paginate_drive_query(
                service,
                query="'root' in parents and trashed = false",
                fields="id, parents",
            )
            for root_file in root_files:
                rf_id = str(root_file.get("id", "")).strip()
                if rf_id:
                    known_root_file_ids.add(rf_id)
                if root_id == "root":
                    rf_parents = list(root_file.get("parents") or [])
                    if len(rf_parents) == 1 and rf_parents[0]:
                        root_id = str(rf_parents[0])
        except Exception:
            pass

    unique_ids: list[str] = []
    seen_ids: set[str] = set()
    for raw_id in selected_ids:
        cleaned = str(raw_id).strip()
        if cleaned and cleaned not in seen_ids:
            seen_ids.add(cleaned)
            unique_ids.append(cleaned)

    item_fields = (
        "id, name, mimeType, trashed, parents, createdTime, modifiedTime, size, "
        "capabilities(canTrash, canMoveItemWithinDrive, canRename)"
    )
    folder_nodes_by_id: dict[str, DriveFolderNode] = {}
    queue: deque[tuple[str, str, int]] = deque()
    direct_files: list[dict[str, Any]] = []

    for item_id in unique_ids:
        try:
            meta = execute_with_backoff(
                service.files().get(fileId=item_id, fields=item_fields)
            )
        except HttpError as exc:
            if getattr(exc.resp, "status", None) in {403, 404}:
                logger.warning("Skipping inaccessible selected item '%s': %s", item_id, exc)
                continue
            raise

        if meta.get("trashed"):
            continue

        mime_type = str(meta.get("mimeType", ""))
        name = str(meta.get("name", "Untitled"))
        if mime_type == FOLDER_MIME_TYPE:
            if name.strip().casefold() in excluded_folders:
                logger.info("Skipping excluded selected folder: %s", name)
                continue
            if item_id not in folder_nodes_by_id:
                can_trash = bool(meta.get("capabilities", {}).get("canTrash", True))
                folder_nodes_by_id[item_id] = DriveFolderNode(
                    folder_id=item_id,
                    name=name,
                    parent_ids=list(meta.get("parents") or []),
                    folder_path=name,
                    depth=1,
                    can_trash=can_trash,
                )
                queue.append((item_id, name, 1))
        else:
            direct_files.append(meta)

    scan = ScanResult(root_id=root_id)
    seen_file_ids: set[str] = set()
    child_fields = (
        "id, name, mimeType, parents, createdTime, modifiedTime, size, "
        "capabilities(canTrash, canMoveItemWithinDrive, canRename)"
    )

    while queue:
        current_id, current_path, depth = queue.popleft()
        children = _paginate_drive_query(
            service,
            query=f"'{current_id}' in parents and trashed = false",
            fields=child_fields,
        )
        for child in children:
            child_id = str(child["id"])
            child_name = str(child.get("name", "Untitled"))
            child_mime = str(child.get("mimeType", "application/octet-stream"))
            if child_mime == FOLDER_MIME_TYPE:
                if child_name.strip().casefold() in excluded_folders:
                    logger.info("Skipping excluded folder subtree: %s", child_name)
                    continue
                if child_id in folder_nodes_by_id:
                    continue
                child_path = f"{current_path} / {child_name}"
                can_trash = bool(child.get("capabilities", {}).get("canTrash", True))
                folder_nodes_by_id[child_id] = DriveFolderNode(
                    folder_id=child_id,
                    name=child_name,
                    parent_ids=list(child.get("parents") or []),
                    folder_path=child_path,
                    depth=depth + 1,
                    can_trash=can_trash,
                )
                queue.append((child_id, child_path, depth + 1))
            elif child_id not in seen_file_ids:
                seen_file_ids.add(child_id)
                parents = list(child.get("parents") or [])
                is_in_root = root_id in parents
                if is_in_root:
                    scan.root_existing_names.add(child_name.casefold())
                scan.files.append(
                    _build_drive_file_item(
                        child,
                        is_in_root=is_in_root,
                        original_folder_hint=current_path,
                    )
                )

    for raw_file in direct_files:
        file_id = str(raw_file["id"])
        if file_id in seen_file_ids:
            continue
        seen_file_ids.add(file_id)
        parents = list(raw_file.get("parents") or [])
        is_in_root = (
            (root_id in parents)
            or (file_id in known_root_file_ids)
            or (not parents)
        )
        file_name = str(raw_file.get("name", "Untitled"))
        if is_in_root:
            scan.root_existing_names.add(file_name.casefold())
        matched_paths = [
            folder_nodes_by_id[p].folder_path for p in parents if p in folder_nodes_by_id
        ]
        hint = "" if is_in_root else (matched_paths[0] if matched_paths else "")
        scan.files.append(
            _build_drive_file_item(
                raw_file,
                is_in_root=is_in_root,
                original_folder_hint=hint,
            )
        )

    scan.folders = list(folder_nodes_by_id.values())
    return scan


def _format_drive_error(exc: Exception) -> str:
    """Extract a concise human-readable error message from a Drive API or runtime exception."""
    if isinstance(exc, HttpError):
        content = getattr(exc, "content", b"")
        text = content.decode("utf-8", errors="ignore") if isinstance(content, bytes) else str(content)
        try:
            payload = json.loads(text)
            msg = payload.get("error", {}).get("message", "")
            if msg:
                status = getattr(exc.resp, "status", "")
                return f"HTTP {status}: {msg}" if status else str(msg)
        except ValueError:
            pass
    return str(exc) or exc.__class__.__name__


def sanitize_drive_name(
    name: str,
    is_renamed: bool = False,
    *,
    is_folder: bool = False,
    mime_type: str = "",
) -> str:
    """Normalize a Drive file or folder name using space-only separators and length safety."""
    fallback = "General" if is_folder else "Untitled File"
    raw = CONTROL_CHARS_RE.sub(" ", str(name or "")).strip()
    if not raw:
        return fallback

    stem = raw
    ext = ""
    if not is_folder and not mime_type.startswith("application/vnd.google-apps."):
        if raw.endswith("."):
            working = raw.rstrip(" .")
            if not working:
                return fallback
            stem = working
        else:
            working = raw
            lower_working = working.lower()
            matched_compound = False
            for compound in COMPOUND_EXTENSIONS:
                if lower_working.endswith(compound) and len(working) > len(compound):
                    split_idx = len(working) - len(compound)
                    stem = working[:split_idx]
                    ext = working[split_idx:]
                    matched_compound = True
                    break
            if not matched_compound:
                ext_match = SINGLE_EXTENSION_RE.search(working)
                if (
                    ext_match
                    and any(ch.isalpha() for ch in ext_match.group(1))
                    and len(working) > len(ext_match.group(0))
                ):
                    ext = ext_match.group(0)
                    stem = working[: -len(ext)]

        while ext:
            stripped_stem = stem.rstrip(" .")
            if stripped_stem.lower().endswith(ext.lower()):
                stem = stripped_stem[: len(stripped_stem) - len(ext)]
            else:
                break

    stem = stem.lstrip(" .")
    date_prefix = ""
    if is_renamed and not is_folder:
        date_match = LEADING_DATE_STAMP_RE.match(stem)
        if date_match:
            date_prefix = date_match.group(1)
            stem = date_match.group(2)

    stem = SEPARATOR_CHARS_RE.sub(" ", stem)
    stem = MULTI_DOTS_RE.sub(" ", stem)
    stem = BOUNDARY_DOTS_RE.sub(" ", stem)
    stem = " ".join(stem.split()).strip(" .")
    stem = " ".join(stem.split())

    if date_prefix:
        full_stem = f"{date_prefix} {stem}" if stem else f"{date_prefix} {fallback}"
    else:
        full_stem = stem if stem else fallback

    max_stem = max(1, MAX_DRIVE_NAME_LENGTH - len(ext))
    if len(full_stem) > max_stem:
        full_stem = full_stem[:max_stem].rstrip(" .")
        if not full_stem:
            full_stem = fallback[:max_stem].rstrip(" .") or "File"

    return f"{full_stem}{ext}"


def split_name_and_extension(filename: str, mime_type: str = "") -> tuple[str, str]:
    """Split a filename into (stem, extension), preserving compound extensions."""
    if mime_type.startswith("application/vnd.google-apps."):
        return filename, ""

    lower_name = filename.lower()
    for compound in COMPOUND_EXTENSIONS:
        if lower_name.endswith(compound) and len(filename) > len(compound):
            split_idx = len(filename) - len(compound)
            return filename[:split_idx], filename[split_idx:]

    dot_idx = filename.rfind(".")
    if dot_idx > 0 and dot_idx < len(filename) - 1:
        return filename[:dot_idx], filename[dot_idx:]
    return filename, ""


def make_unique_filename(
    filename: str,
    mime_type: str,
    used_names_lower: set[str],
) -> str:
    """Return a collision-free filename by appending ' (1)', ' (2)', etc. when needed."""
    candidate = filename
    if candidate.casefold() not in used_names_lower:
        used_names_lower.add(candidate.casefold())
        return candidate

    stem, ext = split_name_and_extension(filename, mime_type)
    counter = 1
    while True:
        suffix = f" ({counter})"
        max_stem = max(1, MAX_DRIVE_NAME_LENGTH - len(ext) - len(suffix))
        trimmed_stem = stem[:max_stem].rstrip(" .") or "File"
        candidate = f"{trimmed_stem}{suffix}{ext}"
        if candidate.casefold() not in used_names_lower:
            used_names_lower.add(candidate.casefold())
            return candidate
        counter += 1


def _update_file_parents_resilient(
    service: Any,
    *,
    file_id: str,
    add_parent: str,
    remove_parents: str,
    body: dict[str, Any],
) -> None:
    """Move/rename a Drive file, retrying without removeParents if drive.file forbids it."""
    kwargs: dict[str, Any] = {
        "fileId": file_id,
        "addParents": add_parent,
        "body": body,
        "fields": "id, name, parents",
    }
    if remove_parents:
        kwargs["removeParents"] = remove_parents
    try:
        execute_with_backoff(service.files().update(**kwargs))
    except HttpError as exc:
        if remove_parents and getattr(exc.resp, "status", None) in {403, 404}:
            kwargs.pop("removeParents", None)
            execute_with_backoff(service.files().update(**kwargs))
        else:
            raise


def flatten_to_root(
    service: Any | None,
    scan: ScanResult,
    *,
    dry_run: bool,
    scope_mode: str = "testing",
) -> tuple[int, int]:
    """Phase 1: Move nested files to root Drive and trash emptied old folders."""
    used_names_lower = set(scan.root_existing_names)
    moved_count = 0
    trashed_folder_count = 0

    for item in scan.files:
        if item.is_in_root:
            item.flattened_root_name = item.original_name
            continue

        if not item.can_move:
            logger.warning(
                "Skipping flatten for '%s' (%s): Drive permission prevents moving.",
                item.original_name,
                item.file_id,
            )
            item.flattened_root_name = item.original_name
            continue

        target_root_name = make_unique_filename(
            item.original_name,
            item.mime_type,
            used_names_lower,
        )
        item.flattened_root_name = target_root_name

        if not dry_run and service is not None:
            old_parents = ",".join(item.parent_ids)
            body = (
                {"name": target_root_name}
                if target_root_name != item.original_name and item.can_rename
                else {}
            )
            try:
                _update_file_parents_resilient(
                    service,
                    file_id=item.file_id,
                    add_parent=scan.root_id,
                    remove_parents=old_parents,
                    body=body,
                )
                item.parent_ids = [scan.root_id]
                item.is_in_root = True
            except Exception as exc:
                item.flatten_error = _format_drive_error(exc)
                logger.warning(
                    "Failed to flatten '%s' (%s): %s",
                    item.original_name,
                    item.file_id,
                    item.flatten_error,
                )
                continue

        moved_count += 1

    if scope_mode == "public":
        return moved_count, 0

    # Trash empty folders bottom-up (deepest first).
    folders_bottom_up = sorted(scan.folders, key=lambda f: f.depth, reverse=True)
    if dry_run:
        return moved_count, len(folders_bottom_up)

    if service is not None:
        for folder in folders_bottom_up:
            if not folder.can_trash:
                continue
            try:
                check_req = service.files().list(
                    q=f"'{folder.folder_id}' in parents and trashed = false",
                    corpora="user",
                    includeItemsFromAllDrives=False,
                    supportsAllDrives=False,
                    pageSize=1,
                    fields="files(id)",
                )
                remaining = execute_with_backoff(check_req).get("files", [])
                if not remaining:
                    trash_req = service.files().update(
                        fileId=folder.folder_id,
                        body={"trashed": True},
                        fields="id, trashed",
                    )
                    execute_with_backoff(trash_req)
                    trashed_folder_count += 1
            except Exception as exc:
                logger.warning(
                    "Could not trash folder '%s' (%s): %s",
                    folder.name,
                    folder.folder_id,
                    _format_drive_error(exc),
                )

    return moved_count, trashed_folder_count


def _is_readable_text_file(item: DriveFileItem) -> bool:
    """Return True if a non-Google-Workspace file is a readable text/code/data file."""
    if item.mime_type.startswith("application/vnd.google-apps."):
        return False
    if item.size_bytes == 0:
        return False
    if item.mime_type.startswith("text/") or item.mime_type in TEXT_MIME_TYPES:
        return True
    _, ext = split_name_and_extension(item.original_name, item.mime_type)
    if ext.lower() in TEXT_CODE_EXTENSIONS:
        return True
    return item.original_name.lower() in EXACT_CODE_FILENAMES


def trim_snippet(raw_text: str, limit: int = SNIPPET_LIMIT) -> str:
    """Collapse whitespace and trim a document snippet to at most `limit` characters."""
    collapsed = " ".join(str(raw_text or "").split())
    return collapsed[:limit].strip()


def extract_content_snippet(service: Any, item: DriveFileItem) -> str:
    """Extract up to 220 collapsed-whitespace chars from Workspace docs or text/code files."""
    try:
        if item.mime_type in EXPORTABLE_GOOGLE_MIMES:
            try:
                req = service.files().export(fileId=item.file_id, mimeType="text/plain")
                raw = execute_with_backoff(req)
            except HttpError as exc:
                if item.mime_type == GOOGLE_SHEET_MIME and getattr(exc.resp, "status", 0) in {
                    400,
                    403,
                }:
                    req = service.files().export(fileId=item.file_id, mimeType="text/csv")
                    raw = execute_with_backoff(req)
                else:
                    raise
            text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
            return trim_snippet(text[:1024], SNIPPET_LIMIT)

        if _is_readable_text_file(item):
            req = service.files().get_media(fileId=item.file_id)
            req.headers["Range"] = "bytes=0-1023"
            raw = execute_with_backoff(req)
            raw_bytes = (
                raw if isinstance(raw, bytes) else str(raw).encode("utf-8", errors="replace")
            )
            text = raw_bytes[:1024].decode("utf-8", errors="replace")
            return trim_snippet(text, SNIPPET_LIMIT)
    except HttpError as exc:
        logger.debug("Could not extract snippet for '%s': %s", item.original_name, exc)
    except Exception as exc:
        logger.debug("Unexpected snippet read error for '%s': %s", item.original_name, exc)
    return ""


def parse_drive_datetime(raw_iso: str) -> datetime | None:
    """Parse an ISO-8601 Drive timestamp into a UTC-aware datetime."""
    if not raw_iso:
        return None
    normalized = raw_iso.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _format_created_date(item: DriveFileItem) -> str:
    """Return YYYY-MM-DD from createdTime (falling back to modifiedTime or today)."""
    dt = parse_drive_datetime(item.created_time) or parse_drive_datetime(item.modified_time)
    if dt is not None:
        return dt.strftime("%Y-%m-%d")
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _build_llm_messages(
    batch_items: list[DriveFileItem],
    known_subfolders: list[tuple[str, str]],
) -> list[dict[str, str]]:
    """Build compact token-efficient system and user messages for a batch of Drive files."""
    system_prompt = (
        "Classify each file into ONE folder: "
        + ", ".join(ALLOWED_TOP_FOLDERS)
        + ". Rules: "
        "s=Title Case topic subfolder using spaces only (no numbers, codes, _, -, /); '' if unsure; reuse sub pairs. "
        "n=short space-only Title Case phrase (no date/ext) ONLY for messy camera/scan names, else ''. "
        'Reply JSON only: {"items":[{"i":0,"f":"...","s":"...","n":""}]}.'
    )

    summaries: list[dict[str, Any]] = []
    for idx, item in enumerate(batch_items):
        entry: dict[str, Any] = {
            "i": idx,
            "n": item.original_name,
            "m": item.mime_type.removeprefix("application/vnd.google-apps."),
            "d": _format_created_date(item),
        }
        if item.original_folder_hint:
            entry["h"] = item.original_folder_hint
        snippet = trim_snippet(item.text_snippet, SNIPPET_LIMIT)
        if snippet:
            entry["t"] = snippet
        summaries.append(entry)

    user_payload: dict[str, Any] = {"files": summaries}
    if known_subfolders:
        user_payload["sub"] = [
            [main_f, sub_f] for main_f, sub_f in known_subfolders[-30:]
        ]

    return [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": json.dumps(user_payload, ensure_ascii=False, separators=(",", ":")),
        },
    ]


def _extract_json_object(raw_content: str) -> dict[str, Any]:
    """Parse JSON response content, stripping think tags or markdown fences if present."""
    cleaned = re.sub(r"<think>.*?</think>", "", raw_content, flags=re.DOTALL).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("LLM response JSON root must be an object.")
    return parsed


def _request_ollama_batch(
    messages: list[dict[str, str]],
    config: OrganizerConfig,
) -> dict[str, Any]:
    """Send a structured JSON chat request to local Ollama."""
    url = f"{config.ollama_base_url}/api/chat"
    payload: dict[str, Any] = {
        "model": config.ollama_model,
        "messages": messages,
        "stream": False,
        "format": BATCH_JSON_SCHEMA,
        "options": {
            "num_ctx": 4096,
            "temperature": 0.1,
        },
    }
    if config.ollama_model not in _MODELS_WITHOUT_THINK_SUPPORT:
        payload["think"] = False

    response = requests.post(url, json=payload, timeout=OLLAMA_REQUEST_TIMEOUT)
    if response.status_code == 400 and "think" in payload:
        _MODELS_WITHOUT_THINK_SUPPORT.add(config.ollama_model)
        payload = {k: v for k, v in payload.items() if k != "think"}
        response = requests.post(url, json=payload, timeout=OLLAMA_REQUEST_TIMEOUT)
    if response.status_code == 400:
        payload = {**payload, "format": "json"}
        response = requests.post(url, json=payload, timeout=OLLAMA_REQUEST_TIMEOUT)
    response.raise_for_status()
    content = response.json().get("message", {}).get("content", "")
    return _extract_json_object(content)


def _request_openrouter_batch(
    messages: list[dict[str, str]],
    config: OrganizerConfig,
) -> dict[str, Any]:
    """Send a structured JSON chat completion request to OpenRouter."""
    url = "https://openrouter.ai/api/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {config.openrouter_api_key}",
        "Content-Type": "application/json",
        "X-Title": "Google Drive Organizer",
    }
    payload: dict[str, Any] = {
        "model": config.openrouter_model,
        "messages": messages,
        "temperature": 0.1,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "drive_classification_batch",
                "strict": True,
                "schema": BATCH_JSON_SCHEMA,
            },
        },
    }
    response = requests.post(url, headers=headers, json=payload, timeout=180)
    if response.status_code == 400:
        payload["response_format"] = {"type": "json_object"}
        response = requests.post(url, headers=headers, json=payload, timeout=180)
    response.raise_for_status()
    choices = response.json().get("choices", [])
    content = choices[0].get("message", {}).get("content", "") if choices else ""
    return _extract_json_object(content)


def _request_gemini_batch(
    messages: list[dict[str, str]],
    config: OrganizerConfig,
) -> dict[str, Any]:
    """Send a structured JSON generateContent request to Google AI Studio (Gemini)."""
    model_id = config.gemini_model.removeprefix("models/")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent"
    headers = {
        "x-goog-api-key": config.gemini_api_key,
        "Content-Type": "application/json",
    }
    system_text = messages[0]["content"] if messages else ""
    user_text = messages[1]["content"] if len(messages) > 1 else ""
    payload: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system_text}]},
        "contents": [{"role": "user", "parts": [{"text": user_text}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": GEMINI_RESPONSE_SCHEMA,
            "temperature": 0.1,
        },
    }
    response = requests.post(url, headers=headers, json=payload, timeout=180)
    if response.status_code == 400:
        payload = {
            **payload,
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.1,
            },
        }
        response = requests.post(url, headers=headers, json=payload, timeout=180)
    response.raise_for_status()

    candidates = response.json().get("candidates", [])
    parts = (
        candidates[0].get("content", {}).get("parts", [])
        if candidates and isinstance(candidates[0], dict)
        else []
    )
    non_thought_texts = [
        str(part.get("text", ""))
        for part in parts
        if isinstance(part, dict) and not part.get("thought") and part.get("text")
    ]
    if not non_thought_texts:
        non_thought_texts = [
            str(part.get("text", ""))
            for part in parts
            if isinstance(part, dict) and part.get("text")
        ]
    return _extract_json_object("\n".join(non_thought_texts))


def _request_groq_batch(
    messages: list[dict[str, str]],
    config: OrganizerConfig,
) -> dict[str, Any]:
    """Send a structured JSON chat completion request to Groq's OpenAI-compatible API."""
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {config.groq_api_key}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": config.groq_model,
        "messages": messages,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
    }
    response = requests.post(url, headers=headers, json=payload, timeout=180)
    response.raise_for_status()
    choices = response.json().get("choices", [])
    content = choices[0].get("message", {}).get("content", "") if choices else ""
    return _extract_json_object(content)


def _invoke_llm_batch(
    batch_items: list[DriveFileItem],
    known_subfolders: list[tuple[str, str]],
    config: OrganizerConfig,
    *,
    max_retries: int = 4,
) -> dict[int, RawClassification]:
    """Classify one batch of <=15 items with retry and deterministic fallback."""
    messages = _build_llm_messages(batch_items, known_subfolders)
    last_error: Exception | None = None

    for attempt in range(max_retries):
        try:
            if config.llm_provider == "ollama":
                parsed = _request_ollama_batch(messages, config)
            elif config.llm_provider == "openrouter":
                parsed = _request_openrouter_batch(messages, config)
            elif config.llm_provider == "gemini":
                parsed = _request_gemini_batch(messages, config)
            else:
                parsed = _request_groq_batch(messages, config)

            raw_entries = parsed.get("items", [])
            if not isinstance(raw_entries, list):
                raise ValueError("LLM JSON missing 'items' array.")

            mapped: dict[int, RawClassification] = {}
            for entry in raw_entries:
                if not isinstance(entry, dict):
                    continue
                idx = entry.get("i", entry.get("index"))
                if isinstance(idx, int) and 0 <= idx < len(batch_items):
                    raw_main = entry.get("f", entry.get("main_folder", "Needs Review"))
                    raw_sub = entry.get("s", entry.get("subfolder", ""))
                    raw_clean = entry.get("n", entry.get("clean_filename", ""))
                    mapped[idx] = RawClassification(
                        index=idx,
                        main_folder=str(raw_main or "Needs Review").strip(),
                        subfolder=str(raw_sub or "").strip(),
                        clean_filename=str(raw_clean or "").strip(),
                    )
            return mapped
        except (requests.RequestException, ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt + 1 < max_retries:
                delay = min(32.0, 1.5 * (2**attempt)) + random.uniform(0.0, 0.5)
                logger.warning(
                    "LLM batch request failed (%s). Retrying in %.2fs...", exc, delay
                )
                time.sleep(delay)

    logger.error("LLM batch failed permanently (%s); assigning Needs Review fallback.", last_error)
    return {}


def classify_files_in_batches(
    items: list[DriveFileItem],
    config: OrganizerConfig,
    *,
    progress_callback: ProgressCallback | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> list[RawClassification]:
    """Classify all files in batches of 15 items via the configured LLM."""
    all_decisions: list[RawClassification] = []
    known_subfolders: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()

    total_batches = (len(items) + config.batch_size - 1) // config.batch_size
    for batch_num, start_idx in enumerate(range(0, len(items), config.batch_size), start=1):
        batch = items[start_idx : start_idx + config.batch_size]
        msg = (
            f"Classifying batch {batch_num}/{total_batches} ({len(batch)} items) "
            f"via {config.llm_provider}..."
        )
        logger.info(msg)
        if progress_callback is not None and total_batches > 0:
            pct = 50 + int(((batch_num - 1) / total_batches) * 32)
            progress_callback("Analyzing with LLM", pct, msg)
        batch_map = _invoke_llm_batch(batch, known_subfolders, config)

        for local_idx, item in enumerate(batch):
            decision = batch_map.get(
                local_idx,
                RawClassification(
                    index=local_idx,
                    main_folder="Needs Review",
                    subfolder="",
                    clean_filename=item.original_name,
                ),
            )
            all_decisions.append(decision)
            if decision.main_folder != "Archive" and decision.subfolder:
                cleaned_sub = format_clean_title_case(decision.subfolder)
                if cleaned_sub:
                    key = (decision.main_folder.casefold(), cleaned_sub.casefold())
                    if key not in seen_pairs:
                        seen_pairs.add(key)
                        known_subfolders.append((decision.main_folder, cleaned_sub))

        if config.llm_provider == "gemini" and batch_num < total_batches:
            logger.debug(
                "Pacing %.1fs before next Gemini batch to respect free-tier RPM...",
                GEMINI_BATCH_DELAY_SECONDS,
            )
            sleep_fn(GEMINI_BATCH_DELAY_SECONDS)

    return all_decisions


def format_clean_title_case(raw_text: str) -> str:
    """Format a folder or description in space-only Title Case without numbers or codes."""
    if not raw_text:
        return ""
    spaced = SEPARATOR_CHARS_RE.sub(" ", CONTROL_CHARS_RE.sub(" ", raw_text))
    spaced = MULTI_DOTS_RE.sub(" ", spaced)
    tokens = ["".join(ch for ch in tok if ch.isalnum()) for tok in spaced.split()]
    clean_tokens: list[str] = []
    for tok in tokens:
        if not tok:
            continue
        if any(ch.isdigit() for ch in tok):
            # Drop numeric/alphanumeric codes like CS101, 01, v2, 2025.
            continue
        clean_tokens.append(tok)

    if not clean_tokens:
        return ""

    input_all_upper = " ".join(clean_tokens).isupper()
    formatted: list[str] = []
    last_idx = len(clean_tokens) - 1
    for idx, tok in enumerate(clean_tokens):
        lower_tok = tok.lower()
        if 0 < idx < last_idx and lower_tok in MINOR_TITLE_WORDS:
            formatted.append(lower_tok)
        elif not input_all_upper and len(tok) >= 2 and tok.isupper():
            # Preserve intentional acronyms/project names such as DANILO or NASA.
            formatted.append(tok)
        else:
            formatted.append(tok.capitalize())

    return sanitize_drive_name(" ".join(formatted), is_folder=True)


def should_preserve_exact_filename(
    original_name: str,
    mime_type: str,
    folder_hint: str,
    main_folder: str,
) -> bool:
    """Return True for installers, drivers, Minecraft/game files, and code assets."""
    lower_name = original_name.lower()
    lower_hint = folder_hint.lower()
    _, ext = split_name_and_extension(original_name, mime_type)
    lower_ext = ext.lower()

    if lower_name in EXACT_CODE_FILENAMES:
        return True
    if lower_ext in INSTALLER_DRIVER_EXTENSIONS:
        return True
    if lower_ext in GAME_MINECRAFT_EXTENSIONS:
        return True
    if lower_ext in CODE_ASSET_EXTENSIONS:
        return True
    if any(kw in lower_name for kw in GAME_KEYWORDS) or any(
        kw in lower_hint for kw in GAME_KEYWORDS
    ):
        return True
    if any(kw in lower_name for kw in INSTALLER_DRIVER_KEYWORDS):
        return True
    if main_folder == "Software and Drivers" and not mime_type.startswith(("image/", "video/")):
        return True
    return False


def is_messy_camera_or_scan_file(original_name: str, mime_type: str) -> bool:
    """Return True if the filename looks like a raw camera photo, screenshot, or scan."""
    stem, _ = split_name_and_extension(original_name, mime_type)
    cleaned_stem = stem.strip()
    if not cleaned_stem:
        return False
    if CLEAN_DATED_NAME_RE.match(cleaned_stem):
        return False
    return any(pattern.match(cleaned_stem) for pattern in MESSY_FILE_PATTERNS)


def _extract_date_prefix(original_name: str, created_dt: datetime) -> str:
    """Extract a valid YYYY-MM-DD date from the filename if present, else use created_dt."""
    ymd_match = re.search(r"((?:19|20)\d{2})[-_/\s]?(\d{2})[-_/\s]?(\d{2})", original_name)
    if ymd_match:
        year, month, day = (
            int(ymd_match.group(1)),
            int(ymd_match.group(2)),
            int(ymd_match.group(3)),
        )
        try:
            return datetime(year, month, day, tzinfo=UTC).strftime("%Y-%m-%d")
        except ValueError:
            pass
    mdy_match = re.search(r"(?<!\d)(\d{2})[-_/](\d{2})[-_/]?((?:19|20)\d{2})(?!\d)", original_name)
    if mdy_match:
        month, day, year = (
            int(mdy_match.group(1)),
            int(mdy_match.group(2)),
            int(mdy_match.group(3)),
        )
        try:
            return datetime(year, month, day, tzinfo=UTC).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return created_dt.strftime("%Y-%m-%d")


def _build_clean_dated_filename(
    item: DriveFileItem,
    raw_clean_filename: str,
    clean_subfolder: str,
    created_dt: datetime,
) -> str:
    """Format a messy camera/scan file cleanly as `YYYY-MM-DD Description.ext`."""
    date_prefix = _extract_date_prefix(item.original_name, created_dt)
    _, ext = split_name_and_extension(item.original_name, item.mime_type)

    candidate_stem, _ = split_name_and_extension(raw_clean_filename, item.mime_type)
    candidate_stem = re.sub(
        r"^(?:19|20)\d{2}[-_]?\d{2}[-_]?\d{2}[_\-\s]*",
        "",
        candidate_stem.strip(),
    )
    description = format_clean_title_case(candidate_stem)

    if not description or is_messy_camera_or_scan_file(description, item.mime_type):
        fallback_sub = format_clean_title_case(clean_subfolder)
        if fallback_sub:
            description = fallback_sub
        elif item.mime_type.startswith("image/"):
            description = "Photo"
        elif item.mime_type.startswith("video/"):
            description = "Video Clip"
        else:
            description = "Scanned Document"

    return sanitize_drive_name(
        f"{date_prefix} {description}{ext}",
        is_renamed=True,
        mime_type=item.mime_type,
    )


def finalize_organization_plan(
    items: list[DriveFileItem],
    raw_decisions: list[RawClassification],
    *,
    now_utc: datetime | None = None,
    dry_run: bool = True,
) -> list[PlannedFileAction]:
    """Apply Archive age routing, >=2 subfolder grouping, clean naming, and deduplication."""
    reference_now = now_utc or datetime.now(UTC)
    archive_cutoff = reference_now - timedelta(days=ARCHIVE_AGE_DAYS)

    staged: list[dict[str, Any]] = []
    for item, decision in zip(items, raw_decisions, strict=True):
        try:
            created_dt = (
                parse_drive_datetime(item.created_time)
                or parse_drive_datetime(item.modified_time)
                or reference_now
            )

            if created_dt < archive_cutoff:
                main_folder = "Archive"
                subfolder = sanitize_drive_name(f"{created_dt.year:04d}", is_folder=True)
            else:
                sanitized_main = (
                    sanitize_drive_name(decision.main_folder, is_folder=True)
                    if str(decision.main_folder or "").strip()
                    else ""
                )
                canonical = CANONICAL_FOLDER_LOOKUP.get(sanitized_main.casefold())
                main_folder = canonical if canonical else "Needs Review"
                if main_folder == "Archive":
                    subfolder = sanitize_drive_name(f"{created_dt.year:04d}", is_folder=True)
                else:
                    clean_sub = format_clean_title_case(decision.subfolder)
                    subfolder = (
                        sanitize_drive_name(clean_sub, is_folder=True) if clean_sub else ""
                    )

            staged.append(
                {
                    "item": item,
                    "decision": decision,
                    "created_dt": created_dt,
                    "main_folder": main_folder,
                    "subfolder": subfolder,
                    "error_reason": "",
                }
            )
        except Exception as exc:
            staged.append(
                {
                    "item": item,
                    "decision": decision,
                    "created_dt": reference_now,
                    "main_folder": "Needs Review",
                    "subfolder": "",
                    "error_reason": str(exc) or exc.__class__.__name__,
                }
            )

    # Keep event/topic subfolders only when 2 or more non-Archive files share them.
    subfolder_counts = Counter(
        (entry["main_folder"], entry["subfolder"].casefold())
        for entry in staged
        if entry["main_folder"] != "Archive" and entry["subfolder"] and not entry["error_reason"]
    )

    canonical_subfolder_label: dict[tuple[str, str], str] = {}
    for entry in staged:
        if entry["main_folder"] != "Archive" and entry["subfolder"] and not entry["error_reason"]:
            key = (entry["main_folder"], entry["subfolder"].casefold())
            canonical_subfolder_label.setdefault(key, entry["subfolder"])

    used_names_per_folder: dict[tuple[str, str], set[str]] = {}
    planned_actions: list[PlannedFileAction] = []

    for entry in staged:
        item: DriveFileItem = entry["item"]
        decision: RawClassification = entry["decision"]
        created_dt: datetime = entry["created_dt"]
        main_folder: str = entry["main_folder"]
        subfolder: str = entry["subfolder"]
        stage_error: str = entry["error_reason"]

        if stage_error:
            current_name = item.flattened_root_name or item.original_name
            planned_actions.append(
                PlannedFileAction(
                    file_id=item.file_id,
                    original_filename=item.original_name,
                    original_folder_path=item.original_folder_hint or "(Root)",
                    flattened_root_filename=current_name,
                    proposed_main_folder="Needs Review",
                    proposed_subfolder="",
                    proposed_full_folder_path="Needs Review",
                    proposed_filename=item.original_name or "Untitled File",
                    renamed=False,
                    mime_type=item.mime_type,
                    created_date=created_dt.strftime("%Y-%m-%d"),
                    size_bytes=item.size_bytes,
                    status="NEEDS_REVIEW",
                    can_move=item.can_move,
                    can_rename=item.can_rename,
                    error_reason=stage_error,
                )
            )
            continue

        try:
            if main_folder != "Archive" and subfolder:
                key = (main_folder, subfolder.casefold())
                if subfolder_counts[key] < 2:
                    subfolder = ""
                else:
                    subfolder = canonical_subfolder_label[key]

            current_name = item.flattened_root_name or item.original_name
            if not item.can_rename:
                desired_name = current_name or item.original_name or "Untitled File"
                final_name = desired_name
                used_in_target = used_names_per_folder.setdefault((main_folder, subfolder), set())
                used_in_target.add(final_name.casefold())
            else:
                if should_preserve_exact_filename(
                    item.original_name,
                    item.mime_type,
                    item.original_folder_hint,
                    main_folder,
                ):
                    desired_name = item.original_name
                elif is_messy_camera_or_scan_file(item.original_name, item.mime_type):
                    desired_name = _build_clean_dated_filename(
                        item,
                        decision.clean_filename,
                        subfolder,
                        created_dt,
                    )
                else:
                    has_leading_date = bool(LEADING_DATE_STAMP_RE.match(item.original_name.strip()))
                    desired_name = sanitize_drive_name(
                        item.original_name,
                        is_renamed=has_leading_date,
                        mime_type=item.mime_type,
                    )

                folder_key = (main_folder, subfolder)
                used_in_target = used_names_per_folder.setdefault(folder_key, set())
                final_name = make_unique_filename(desired_name, item.mime_type, used_in_target)

            full_folder_path = f"{main_folder} / {subfolder}" if subfolder else main_folder
            planned_actions.append(
                PlannedFileAction(
                    file_id=item.file_id,
                    original_filename=item.original_name,
                    original_folder_path=item.original_folder_hint or "(Root)",
                    flattened_root_filename=current_name,
                    proposed_main_folder=main_folder,
                    proposed_subfolder=subfolder,
                    proposed_full_folder_path=full_folder_path,
                    proposed_filename=final_name,
                    renamed=(final_name != item.original_name),
                    mime_type=item.mime_type,
                    created_date=created_dt.strftime("%Y-%m-%d"),
                    size_bytes=item.size_bytes,
                    status="DRY_RUN_PROPOSED" if dry_run else "PENDING_MOVE",
                    can_move=item.can_move,
                    can_rename=item.can_rename,
                )
            )
        except Exception as exc:
            current_name = item.flattened_root_name or item.original_name
            planned_actions.append(
                PlannedFileAction(
                    file_id=item.file_id,
                    original_filename=item.original_name,
                    original_folder_path=item.original_folder_hint or "(Root)",
                    flattened_root_filename=current_name,
                    proposed_main_folder="Needs Review",
                    proposed_subfolder="",
                    proposed_full_folder_path="Needs Review",
                    proposed_filename=item.original_name or "Untitled File",
                    renamed=False,
                    mime_type=item.mime_type,
                    created_date=created_dt.strftime("%Y-%m-%d"),
                    size_bytes=item.size_bytes,
                    status="NEEDS_REVIEW",
                    can_move=item.can_move,
                    can_rename=item.can_rename,
                    error_reason=str(exc) or exc.__class__.__name__,
                )
            )

    return planned_actions


def export_plan_csv(plans: list[PlannedFileAction], csv_path: Path) -> None:
    """Export the complete move and rename plan to CSV for user review."""
    fieldnames = [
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
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for plan in plans:
            writer.writerow(
                {
                    "file_id": plan.file_id,
                    "original_filename": plan.original_filename,
                    "original_folder_path": plan.original_folder_path,
                    "flattened_root_filename": plan.flattened_root_filename,
                    "proposed_main_folder": plan.proposed_main_folder,
                    "proposed_subfolder": plan.proposed_subfolder,
                    "proposed_full_folder_path": plan.proposed_full_folder_path,
                    "proposed_filename": plan.proposed_filename,
                    "renamed": plan.renamed,
                    "mime_type": plan.mime_type,
                    "created_date": plan.created_date,
                    "size_bytes": plan.size_bytes,
                    "status": plan.status,
                }
            )


def _get_or_create_folder(
    service: Any,
    name: str,
    parent_id: str,
    folder_cache: dict[tuple[str, str], str],
) -> str:
    """Find an existing non-trashed folder under parent_id or create it."""
    cache_key = (parent_id, name.casefold())
    if cache_key in folder_cache:
        return folder_cache[cache_key]

    escaped_name = name.replace("\\", "\\\\").replace("'", "\\'")
    query = (
        f"name = '{escaped_name}' and '{parent_id}' in parents "
        f"and mimeType = '{FOLDER_MIME_TYPE}' and trashed = false"
    )
    req = service.files().list(
        q=query,
        corpora="user",
        includeItemsFromAllDrives=False,
        supportsAllDrives=False,
        pageSize=1,
        fields="files(id, name)",
    )
    existing = execute_with_backoff(req).get("files", [])
    if existing:
        folder_id = str(existing[0]["id"])
    else:
        create_req = service.files().create(
            body={
                "name": name,
                "mimeType": FOLDER_MIME_TYPE,
                "parents": [parent_id],
            },
            fields="id",
        )
        folder_id = str(execute_with_backoff(create_req)["id"])

    folder_cache[cache_key] = folder_id
    return folder_id


def apply_phase2_organization(
    service: Any,
    root_id: str,
    plans: list[PlannedFileAction],
) -> int:
    """Create clean Title Case folders and move/rename flattened files into them."""
    folder_cache: dict[tuple[str, str], str] = {}

    applied_count = 0
    for plan in plans:
        if plan.status == "FAILED":
            continue
        if not plan.can_move:
            plan.status = "SKIPPED_NO_PERMISSION"
            plan.error_reason = "Drive permission prevents moving this file."
            continue

        try:
            top_id = _get_or_create_folder(
                service, plan.proposed_main_folder, root_id, folder_cache
            )
            target_parent_id = (
                _get_or_create_folder(service, plan.proposed_subfolder, top_id, folder_cache)
                if plan.proposed_subfolder
                else top_id
            )

            body = (
                {"name": plan.proposed_filename}
                if plan.proposed_filename != plan.flattened_root_filename and plan.can_rename
                else {}
            )
            _update_file_parents_resilient(
                service,
                file_id=plan.file_id,
                add_parent=target_parent_id,
                remove_parents=root_id,
                body=body,
            )
            plan.status = "MOVED"
            plan.error_reason = ""
            applied_count += 1
        except Exception as exc:
            plan.status = "FAILED"
            plan.error_reason = _format_drive_error(exc)
            logger.warning(
                "Failed to apply organization for '%s' (%s): %s",
                plan.original_filename,
                plan.file_id,
                plan.error_reason,
            )

    return applied_count


def print_summary_table(plans: list[PlannedFileAction], dry_run: bool, csv_path: Path) -> None:
    """Display a Rich summary of proposed or applied Drive organization."""
    counts = Counter(plan.proposed_main_folder for plan in plans)
    table = Table(title="Google Drive Organization Summary")
    table.add_column("Top-Level Folder", style="cyan")
    table.add_column("Files", justify="right", style="green")

    for folder in ALLOWED_TOP_FOLDERS:
        table.add_row(folder, str(counts.get(folder, 0)))

    renamed_total = sum(1 for plan in plans if plan.renamed)
    console.print(table)
    console.print(
        f"[bold]Total files processed:[/bold] {len(plans)} | "
        f"[bold]Renames:[/bold] {renamed_total} | "
        f"[bold]Plan CSV:[/bold] {csv_path}"
    )
    if dry_run:
        console.print(
            "[yellow]DRY_RUN=true:[/yellow] No files or folders were modified in Google Drive. "
            f"Review '{csv_path}' before setting DRY_RUN=false or passing --live."
        )


def _emit_progress(
    progress_callback: ProgressCallback | None,
    phase: str,
    percent: int,
    message: str,
) -> None:
    """Safely invoke the optional progress callback."""
    if progress_callback is not None:
        progress_callback(phase, percent, message)


def run_organizer(
    config: OrganizerConfig,
    *,
    progress_callback: ProgressCallback | None = None,
) -> list[PlannedFileAction]:
    """Run the full two-phase Google Drive organization pipeline."""
    _emit_progress(
        progress_callback,
        "Flattening folders",
        5,
        "Checking LLM connection and Google Drive credentials...",
    )
    preflight_check_llm(config)
    service = authenticate_drive(config)

    _emit_progress(
        progress_callback,
        "Flattening folders",
        12,
        "Scanning My Drive folders and files...",
    )
    logger.info("Scanning My Drive (excluding %s)...", ", ".join(sorted(config.excluded_folders)))
    scan = scan_my_drive(service, config.excluded_folders)
    scan_msg = f"Found {len(scan.files)} files across {len(scan.folders)} folders."
    logger.info(
        "Found %d non-trashed files across %d scanned folders.",
        len(scan.files),
        len(scan.folders),
    )
    _emit_progress(progress_callback, "Flattening folders", 22, scan_msg)

    flattened_count, trashed_count = flatten_to_root(
        service,
        scan,
        dry_run=config.dry_run,
    )
    if config.dry_run:
        phase1_msg = (
            f"Phase 1 dry-run preview: {flattened_count} nested files flattened, "
            f"{trashed_count} empty folders would be trashed."
        )
        logger.info(
            "[DRY RUN] Phase 1 would flatten %d nested files to root and trash %d empty folders.",
            flattened_count,
            trashed_count,
        )
    else:
        phase1_msg = (
            f"Phase 1 complete: {flattened_count} nested files flattened, "
            f"{trashed_count} empty folders trashed."
        )
        logger.info(
            "Phase 1 complete: flattened %d nested files to root and trashed %d empty folders.",
            flattened_count,
            trashed_count,
        )
    _emit_progress(progress_callback, "Flattening folders", 32, phase1_msg)

    logger.info("Extracting content snippets (up to %d chars/bytes)...", SNIPPET_LIMIT)
    total_files = len(scan.files)
    for idx, item in enumerate(scan.files, start=1):
        item.text_snippet = extract_content_snippet(service, item)
        if progress_callback is not None and (idx % 5 == 0 or idx == total_files):
            pct = 35 + int((idx / total_files) * 13) if total_files > 0 else 48
            _emit_progress(
                progress_callback,
                "Analyzing with LLM",
                pct,
                f"Extracting content snippets ({idx}/{total_files})...",
            )

    raw_decisions = classify_files_in_batches(
        scan.files,
        config,
        progress_callback=progress_callback,
    )
    _emit_progress(
        progress_callback,
        "Sorting files",
        86,
        "Grouping event/topic subfolders and applying clean filename rules...",
    )
    plans = finalize_organization_plan(
        scan.files,
        raw_decisions,
        dry_run=config.dry_run,
    )

    if not config.dry_run:
        _emit_progress(
            progress_callback,
            "Sorting files",
            92,
            f"Applying clean folders and moving {len(plans)} files in Google Drive...",
        )
        applied = apply_phase2_organization(service, scan.root_id, plans)
        logger.info("Phase 2 complete: moved/organized %d files into clean folders.", applied)

    export_plan_csv(plans, config.plan_csv_file)
    print_summary_table(plans, config.dry_run, config.plan_csv_file)
    _emit_progress(
        progress_callback,
        "Completed",
        100,
        (
            f"{'Dry run' if config.dry_run else 'Live organization'} finished, "
            f"{len(plans)} files written to {config.plan_csv_file}."
        ),
    )
    return plans


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Organize Google My Drive in two phases: flatten to root, analyze content, "
            "and sort via batched LLM classification into clean Title Case folders."
        )
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate all changes and export drive_cleanup_plan.csv without modifying Drive.",
    )
    mode_group.add_argument(
        "--live",
        action="store_true",
        help="Override DRY_RUN=true and apply moves/renames directly in Google Drive.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(message)s",
        handlers=[RichHandler(console=console, rich_tracebacks=True)],
    )

    dry_run_override: bool | None = None
    if args.dry_run:
        dry_run_override = True
    elif args.live:
        dry_run_override = False

    try:
        config = load_config(dry_run_override=dry_run_override)
        run_organizer(config)
        return 0
    except Exception as exc:
        logger.error("Organizer failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
