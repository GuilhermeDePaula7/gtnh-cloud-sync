"""Tests for cloud storage backend, retry logic, atomic downloads, and MD5 verification."""

from __future__ import annotations

import hashlib
from unittest.mock import MagicMock, patch

import pytest
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError

from gtnh_sync.storage import (
    SCOPES,
    AuthenticationError,
    ChecksumMismatchError,
    GoogleDriveStorage,
    authenticate_gdrive,
    compute_md5,
    retry_operation,
)


class TestComputeMd5:
    def test_computes_correct_md5_checksum(self, tmp_path):
        sample_file = tmp_path / "sample.zip"
        payload = b"gtnh-world-backup-payload" * 1024
        sample_file.write_bytes(payload)

        expected_md5 = hashlib.md5(payload).hexdigest()
        assert compute_md5(sample_file) == expected_md5


class TestRetryOperation:
    def test_retries_on_transient_error_and_succeeds(self):
        attempts = {"count": 0}
        sleeps: list[float] = []

        def flaky():
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise ConnectionError("network blip")
            return "ok"

        result = retry_operation(
            flaky,
            max_retries=3,
            backoff_seconds=0.5,
            sleep_fn=sleeps.append,
        )
        assert result == "ok"
        assert attempts["count"] == 3
        assert sleeps == [0.5, 1.0]

    def test_does_not_retry_non_retryable_http_error(self):
        resp = MagicMock(status=404, reason="Not Found")
        err = HttpError(resp, b"not found")
        calls = {"count": 0}

        def fail_404():
            calls["count"] += 1
            raise err

        with pytest.raises(HttpError):
            retry_operation(fail_404, max_retries=3, sleep_fn=lambda _: None)

        assert calls["count"] == 1

    def test_retries_on_http_429_and_503(self):
        resp = MagicMock(status=503, reason="Service Unavailable")
        err = HttpError(resp, b"unavailable")
        calls = {"count": 0}

        def fail_once():
            calls["count"] += 1
            if calls["count"] == 1:
                raise err
            return "recovered"

        assert retry_operation(fail_once, max_retries=2, sleep_fn=lambda _: None) == "recovered"
        assert calls["count"] == 2


class TestAuthenticateGdrive:
    @patch("gtnh_sync.storage.build")
    @patch("gtnh_sync.storage.Credentials.from_authorized_user_file")
    def test_uses_existing_valid_token(self, mock_from_file, mock_build, tmp_path):
        token_file = tmp_path / "token.json"
        token_file.write_text("{}")

        mock_creds = MagicMock(valid=True)
        mock_from_file.return_value = mock_creds

        authenticate_gdrive(token_path=token_file, creds_path=tmp_path / "creds.json")

        mock_from_file.assert_called_once_with(str(token_file), SCOPES)
        mock_build.assert_called_once_with("drive", "v3", credentials=mock_creds)

    @patch("gtnh_sync.storage.build")
    @patch("gtnh_sync.storage.Request")
    @patch("gtnh_sync.storage.Credentials.from_authorized_user_file")
    def test_refreshes_expired_token(self, mock_from_file, mock_request, mock_build, tmp_path):
        token_file = tmp_path / "token.json"
        token_file.write_text("{}")

        mock_creds = MagicMock(valid=False, expired=True, refresh_token="refresh_tok")
        mock_creds.to_json.return_value = '{"refreshed": true}'
        mock_from_file.return_value = mock_creds

        authenticate_gdrive(token_path=token_file, creds_path=tmp_path / "creds.json")

        mock_creds.refresh.assert_called_once_with(mock_request.return_value)
        assert token_file.read_text() == '{"refreshed": true}'
        mock_build.assert_called_once_with("drive", "v3", credentials=mock_creds)

    @patch("gtnh_sync.storage.Credentials.from_authorized_user_file")
    def test_raises_authentication_error_on_refresh_failure(self, mock_from_file, tmp_path):
        token_file = tmp_path / "token.json"
        token_file.write_text("{}")

        mock_creds = MagicMock(valid=False, expired=True, refresh_token="revoked")
        mock_creds.refresh.side_effect = RefreshError("invalid_grant")
        mock_from_file.return_value = mock_creds

        with pytest.raises(AuthenticationError, match="expired or was revoked"):
            authenticate_gdrive(token_path=token_file, creds_path=tmp_path / "creds.json")

    def test_raises_authentication_error_when_creds_missing(self, tmp_path):
        with pytest.raises(AuthenticationError, match="credentials file not found"):
            authenticate_gdrive(
                token_path=tmp_path / "token.json",
                creds_path=tmp_path / "missing_creds.json",
            )

    @patch("gtnh_sync.storage.build")
    @patch("gtnh_sync.storage.InstalledAppFlow.from_client_secrets_file")
    def test_runs_oauth_flow_when_no_token_exists(self, mock_flow_cls, mock_build, tmp_path):
        token_file = tmp_path / "nested" / "token.json"
        creds_file = tmp_path / "credentials.json"
        creds_file.write_text("{}")

        mock_creds = MagicMock()
        mock_creds.to_json.return_value = '{"new_token": true}'
        mock_flow_cls.return_value.run_local_server.return_value = mock_creds

        authenticate_gdrive(token_path=token_file, creds_path=creds_file)

        mock_flow_cls.assert_called_once_with(str(creds_file), SCOPES)
        assert token_file.read_text() == '{"new_token": true}'
        mock_build.assert_called_once_with("drive", "v3", credentials=mock_creds)


class TestGoogleDriveStorage:
    def test_list_backups_paginates_and_parses_metadata(self):
        mock_service = MagicMock()
        mock_list = mock_service.files.return_value.list

        page1 = {
            "files": [
                {
                    "id": "1",
                    "name": "newest.zip",
                    "createdTime": "2026-11-10T12:00:00Z",
                    "size": "1048576",
                    "md5Checksum": "abc123",
                }
            ],
            "nextPageToken": "token_page2",
        }
        page2 = {
            "files": [
                {
                    "id": "2",
                    "name": "older.zip",
                    "createdTime": "2026-11-09T12:00:00Z",
                }
            ]
        }
        mock_list.return_value.execute.side_effect = [page1, page2]

        storage = GoogleDriveStorage(mock_service, folder_id="folder_123")
        backups = storage.list_backups()

        assert len(backups) == 2
        assert backups[0].id == "1"
        assert backups[0].size == 1048576
        assert backups[0].md5_checksum == "abc123"
        assert backups[1].id == "2"
        assert backups[1].size is None
        assert mock_list.call_count == 2
        assert mock_list.call_args_list[0].kwargs["pageToken"] is None
        assert mock_list.call_args_list[1].kwargs["pageToken"] == "token_page2"

    @patch("gtnh_sync.storage.MediaFileUpload")
    def test_upload_backup_chunks_and_returns_id(self, mock_media_cls, tmp_path):
        backup_file = tmp_path / "world.zip"
        backup_file.write_bytes(b"zipdata")

        mock_status = MagicMock()
        mock_status.progress.return_value = 0.5

        mock_request = MagicMock()
        mock_request.next_chunk.side_effect = [
            (mock_status, None),
            (None, {"id": "uploaded_id_999"}),
        ]

        mock_service = MagicMock()
        mock_service.files.return_value.create.return_value = mock_request

        storage = GoogleDriveStorage(mock_service, folder_id="folder_xyz")
        file_id = storage.upload_backup(backup_file, "2026-11-10_15-30-00-GTNH.zip")

        assert file_id == "uploaded_id_999"
        mock_service.files.return_value.create.assert_called_once_with(
            body={"name": "2026-11-10_15-30-00-GTNH.zip", "parents": ["folder_xyz"]},
            media_body=mock_media_cls.return_value,
            fields="id",
        )

    @patch("gtnh_sync.storage.MediaIoBaseDownload")
    def test_download_backup_atomic_and_verifies_md5(self, mock_downloader_cls, tmp_path):
        payload = b"valid-world-zip-bytes"
        expected_md5 = hashlib.md5(payload).hexdigest()
        dest = tmp_path / "downloads" / "recovered.zip"

        def fake_downloader(fh, request, chunksize):
            mock_dl = MagicMock()

            def next_chunk():
                fh.write(payload)
                status = MagicMock()
                status.progress.return_value = 1.0
                return status, True

            mock_dl.next_chunk.side_effect = next_chunk
            return mock_dl

        mock_downloader_cls.side_effect = fake_downloader
        mock_service = MagicMock()

        storage = GoogleDriveStorage(mock_service, folder_id="folder_xyz")
        result_path = storage.download_backup("remote_id_123", dest, expected_md5=expected_md5)

        assert result_path == dest
        assert dest.read_bytes() == payload
        assert not dest.with_name("recovered.zip.part").exists()

    @patch("gtnh_sync.storage.MediaIoBaseDownload")
    def test_download_backup_cleans_up_part_file_on_md5_mismatch(
        self, mock_downloader_cls, tmp_path
    ):
        dest = tmp_path / "downloads" / "corrupted.zip"

        def fake_downloader(fh, request, chunksize):
            mock_dl = MagicMock()

            def next_chunk():
                fh.write(b"corrupted-bytes")
                return MagicMock(progress=lambda: 1.0), True

            mock_dl.next_chunk.side_effect = next_chunk
            return mock_dl

        mock_downloader_cls.side_effect = fake_downloader
        mock_service = MagicMock()

        storage = GoogleDriveStorage(mock_service, folder_id="folder_xyz")
        with pytest.raises(ChecksumMismatchError, match="MD5 mismatch"):
            storage.download_backup("remote_id_123", dest, expected_md5="0000000000000000")

        assert not dest.exists()
        assert not dest.with_name("corrupted.zip.part").exists()
