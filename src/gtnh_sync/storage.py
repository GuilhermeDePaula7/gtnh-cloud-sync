"""Cloud storage abstraction and Google Drive backend implementation."""

from __future__ import annotations

import hashlib
import os
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

from gtnh_sync.logging_config import get_logger

logger = get_logger(__name__)

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
CHUNK_SIZE = 5 * 1024 * 1024  # 5 MB chunks for progress tracking
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF = 1.0
RETRYABLE_HTTP_STATUS_CODES = {408, 429, 500, 502, 503, 504}

T = TypeVar("T")
ProgressCallback = Callable[[int, int | None], None]


class StorageError(RuntimeError):
    """Base error for cloud storage operations."""


class AuthenticationError(StorageError):
    """Raised when cloud authentication fails or credentials/tokens are invalid."""


class ChecksumMismatchError(StorageError):
    """Raised when a downloaded file's checksum does not match the expected value."""


@dataclass(frozen=True)
class RemoteBackup:
    """Represents a backup file stored in a remote storage backend."""

    id: str
    name: str
    created_time: str | None = None
    size: int | None = None
    md5_checksum: str | None = None


def compute_md5(file_path: str | Path) -> str:
    """Computes the MD5 checksum of a local file."""
    hash_md5 = hashlib.md5()
    with open(file_path, "rb") as file_handle:
        for chunk in iter(lambda: file_handle.read(65536), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()


def _is_retryable_exception(exc: Exception) -> bool:
    """Determines whether an exception represents a transient network or API error."""
    if isinstance(exc, HttpError):
        status = getattr(exc.resp, "status", None)
        return status in RETRYABLE_HTTP_STATUS_CODES
    return isinstance(exc, (ConnectionError, TimeoutError, OSError))


def retry_operation(
    operation: Callable[[], T],
    *,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff_seconds: float = DEFAULT_RETRY_BACKOFF,
    operation_name: str = "operation",
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """Executes an operation with exponential backoff on transient failures."""
    attempt = 0
    while True:
        try:
            return operation()
        except Exception as exc:
            attempt += 1
            if not _is_retryable_exception(exc) or attempt > max_retries:
                raise
            delay = backoff_seconds * (2 ** (attempt - 1))
            logger.warning(
                "[Retry] %s failed (%s). Retrying in %.1fs (attempt %d/%d)...",
                operation_name,
                exc,
                delay,
                attempt,
                max_retries,
            )
            sleep_fn(delay)


class StorageBackend(ABC):
    """Abstract interface for remote backup storage providers."""

    @abstractmethod
    def list_backups(self) -> list[RemoteBackup]:
        """Lists remote backups sorted newest first."""

    @abstractmethod
    def upload_backup(
        self,
        local_path: Path,
        remote_name: str,
        on_progress: ProgressCallback | None = None,
    ) -> str:
        """Uploads a local backup file and returns its remote identifier."""

    @abstractmethod
    def download_backup(
        self,
        file_id: str,
        destination_path: Path,
        expected_md5: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> Path:
        """Downloads a remote backup atomically and optionally verifies its MD5 checksum."""

    @abstractmethod
    def delete_backup(self, file_id: str) -> None:
        """Deletes a remote backup by its identifier."""


def authenticate_gdrive(
    token_path: str | Path,
    creds_path: str | Path,
) -> Any:
    """Handles Google Drive OAuth2 authentication and returns a Drive API service."""
    target_token = Path(token_path)
    target_creds = Path(creds_path)
    creds: Credentials | None = None

    if target_token.exists():
        creds = Credentials.from_authorized_user_file(str(target_token), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except RefreshError as exc:
                raise AuthenticationError(
                    f"Google Drive token expired or was revoked ({exc}). "
                    f"Delete '{target_token}' and run the command again to re-authenticate."
                ) from exc
        else:
            if not target_creds.exists():
                raise AuthenticationError(
                    f"Google OAuth credentials file not found at '{target_creds}'. "
                    "Download credentials.json from Google Cloud Console and place it there."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(target_creds), SCOPES)
            creds = flow.run_local_server(port=0)

        target_token.parent.mkdir(parents=True, exist_ok=True)
        target_token.write_text(creds.to_json(), encoding="utf-8")

    return build("drive", "v3", credentials=creds)


class GoogleDriveStorage(StorageBackend):
    """Google Drive implementation of StorageBackend."""

    def __init__(
        self,
        service: Any,
        folder_id: str,
        *,
        chunk_size: int = CHUNK_SIZE,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_seconds: float = DEFAULT_RETRY_BACKOFF,
    ) -> None:
        self.service = service
        self.folder_id = folder_id
        self.chunk_size = chunk_size
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds

    @classmethod
    def from_credentials(
        cls,
        folder_id: str,
        token_path: str | Path,
        creds_path: str | Path,
    ) -> GoogleDriveStorage:
        """Authenticates with Google Drive and creates a storage backend instance."""
        service = authenticate_gdrive(token_path=token_path, creds_path=creds_path)
        return cls(service=service, folder_id=folder_id)

    def list_backups(self) -> list[RemoteBackup]:
        """Lists non-trashed zip backups in the configured Drive folder, newest first."""
        query = (
            f"'{self.folder_id}' in parents and "
            "mimeType = 'application/zip' and "
            "trashed = false"
        )
        results: list[RemoteBackup] = []
        page_token: str | None = None

        while True:
            current_token = page_token
            response = retry_operation(
                lambda tok=current_token: self.service.files()
                .list(
                    q=query,
                    spaces="drive",
                    fields="nextPageToken, files(id, name, createdTime, size, md5Checksum)",
                    orderBy="createdTime desc",
                    pageSize=100,
                    pageToken=tok,
                )
                .execute(),
                max_retries=self.max_retries,
                backoff_seconds=self.backoff_seconds,
                operation_name="list_backups",
            )

            for item in response.get("files", []):
                raw_size = item.get("size")
                try:
                    size_int = int(raw_size) if raw_size is not None else None
                except (ValueError, TypeError):
                    size_int = None

                results.append(
                    RemoteBackup(
                        id=item["id"],
                        name=item.get("name", "unnamed"),
                        created_time=item.get("createdTime"),
                        size=size_int,
                        md5_checksum=item.get("md5Checksum"),
                    )
                )

            page_token = response.get("nextPageToken")
            if not page_token:
                break

        return results

    def upload_backup(
        self,
        local_path: Path,
        remote_name: str,
        on_progress: ProgressCallback | None = None,
    ) -> str:
        """Uploads a local zip file to Google Drive with chunked progress and retries."""
        total_size = local_path.stat().st_size if local_path.exists() else None
        file_metadata = {
            "name": remote_name,
            "parents": [self.folder_id],
        }
        media = MediaFileUpload(
            str(local_path),
            mimetype="application/zip",
            chunksize=self.chunk_size,
            resumable=True,
        )

        logger.info("[Cloud] Starting upload of %s...", remote_name)
        request = self.service.files().create(
            body=file_metadata,
            media_body=media,
            fields="id",
        )

        response = None
        while response is None:
            status, response = retry_operation(
                request.next_chunk,
                max_retries=self.max_retries,
                backoff_seconds=self.backoff_seconds,
                operation_name=f"upload chunk ({remote_name})",
            )
            if status:
                if on_progress is not None:
                    current = getattr(status, "resumable_progress", None)
                    if not isinstance(current, int):
                        current = int(status.progress() * (total_size or 100))
                    on_progress(current, total_size)
                else:
                    progress = int(status.progress() * 100)
                    logger.info("[Cloud] Upload progress: %d%%", progress)

        if on_progress is not None and total_size is not None:
            on_progress(total_size, total_size)

        file_id: str = response.get("id", "")
        logger.info("[Cloud] Success! Drive ID: %s", file_id)
        return file_id

    def download_backup(
        self,
        file_id: str,
        destination_path: Path,
        expected_md5: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> Path:
        """Downloads a file atomically via a .part file and verifies its MD5 checksum."""
        dest = Path(destination_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part_path = dest.with_name(f"{dest.name}.part")

        request = self.service.files().get_media(fileId=file_id)

        try:
            with open(part_path, "wb") as fh:
                downloader = MediaIoBaseDownload(fh, request, chunksize=self.chunk_size)
                done = False
                while not done:
                    status, done = retry_operation(
                        downloader.next_chunk,
                        max_retries=self.max_retries,
                        backoff_seconds=self.backoff_seconds,
                        operation_name=f"download chunk ({file_id})",
                    )
                    if status:
                        if on_progress is not None:
                            current = getattr(status, "resumable_progress", None)
                            total = getattr(status, "total_size", None)
                            if not isinstance(current, int) or not isinstance(total, int):
                                current = int(status.progress() * 100)
                                total = 100
                            on_progress(current, total)
                        else:
                            progress = int(status.progress() * 100)
                            logger.info("[Download] Progress: %d%%", progress)

            if expected_md5:
                actual_md5 = compute_md5(part_path)
                if actual_md5 != expected_md5:
                    raise ChecksumMismatchError(
                        f"MD5 mismatch for downloaded file '{dest.name}': "
                        f"expected {expected_md5}, got {actual_md5}."
                    )
                logger.info("[Download] MD5 checksum verified (%s).", actual_md5)

            os.replace(part_path, dest)
        except Exception:
            if part_path.exists():
                part_path.unlink(missing_ok=True)
            raise

        logger.info("[Download] Finished saving to %s", dest)
        return dest

    def delete_backup(self, file_id: str) -> None:
        """Deletes a file from Google Drive with retry support."""
        retry_operation(
            lambda: self.service.files().delete(fileId=file_id).execute(),
            max_retries=self.max_retries,
            backoff_seconds=self.backoff_seconds,
            operation_name=f"delete_backup ({file_id})",
        )
