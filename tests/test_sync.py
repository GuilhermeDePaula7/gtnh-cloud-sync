"""Tests for core backup sync, multi-instance filtering, extras packaging, dry-run, and checks."""

from __future__ import annotations

import hashlib
import os
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from gtnh_sync import sync
from gtnh_sync.config import ConfigurationError, SyncConfig
from gtnh_sync.storage import RemoteBackup, compute_md5


def _make_config(
    tmp_path: Path,
    *,
    instance_name: str = "GTNH 2.9-Beta2",
    folder_id: str = "folder_123",
    max_backups: int = 10,
):
    instances_dir = tmp_path / "instances"
    return SyncConfig(
        instance_name=instance_name,
        backup_dir=instances_dir / instance_name / ".minecraft" / "backups",
        drive_folder_id=folder_id,
        max_remote_backups=max_backups,
        credentials_path=tmp_path / "credentials.json",
        token_path=tmp_path / "token.json",
        env_path=tmp_path / ".env",
        log_path=tmp_path / "sync.log",
        prism_instances_dir=instances_dir,
    )


class TestGetLatestBackup:
    def test_returns_none_when_directory_missing(self, tmp_path):
        assert sync.get_latest_backup(tmp_path / "does_not_exist") is None

    def test_returns_none_when_directory_empty(self, tmp_path):
        assert sync.get_latest_backup(tmp_path) is None

    def test_ignores_non_zip_files(self, tmp_path):
        (tmp_path / "notes.txt").write_text("not a zip")
        (tmp_path / "backup.tar.gz").write_bytes(b"data")
        assert sync.get_latest_backup(tmp_path) is None

    def test_returns_most_recently_modified_zip_file(self, tmp_path):
        older = tmp_path / "older.zip"
        newer = tmp_path / "newer.zip"
        older.write_bytes(b"old_content")
        newer.write_bytes(b"new_content")

        with patch("os.path.getmtime") as mock_mtime:
            mock_mtime.side_effect = lambda p: 100.0 if str(p).endswith("older.zip") else 200.0
            result = sync.get_latest_backup(tmp_path)

        assert result == newer


class TestGenerateNewNameAndFiltering:
    def test_formats_sortable_timestamp_and_suffix(self):
        fixed_date = datetime(2026, 11, 10, 15, 30, 45)
        assert (
            sync.generate_new_name("GTNH 2.9 Beta2", now=fixed_date)
            == "2026-11-10_15-30-45-GTNH-2.9-Beta2.zip"
        )
        assert (
            sync.generate_new_name("GTNH 2.9 Beta2", now=fixed_date, suffix="-extras")
            == "2026-11-10_15-30-45-GTNH-2.9-Beta2-extras.zip"
        )

    def test_filters_backups_strictly_by_instance_and_type(self):
        backups = [
            RemoteBackup(id="1", name="2026-11-10_15-00-00-GTNH-2.9.zip"),
            RemoteBackup(id="2", name="2026-11-10_15-00-00-GTNH-2.9-extras.zip"),
            RemoteBackup(id="3", name="2026-11-10_15-00-00-Other-Pack.zip"),
        ]
        world_only = sync.filter_backups_for_instance(backups, "GTNH 2.9")
        extras_only = sync.filter_backups_for_instance(backups, "GTNH 2.9", only_extras=True)
        both = sync.filter_backups_for_instance(backups, "GTNH 2.9", include_extras=True)

        assert [b.id for b in world_only] == ["1"]
        assert [b.id for b in extras_only] == ["2"]
        assert [b.id for b in both] == ["1", "2"]


class TestPackageExtraData:
    def test_packages_existing_items_deterministically(self, tmp_path):
        mc_dir = tmp_path / ".minecraft"
        (mc_dir / "journeymap" / "waypoints").mkdir(parents=True)
        (mc_dir / "journeymap" / "waypoints" / "base.json").write_text('{"x": 10}')
        (mc_dir / "options.txt").write_text("fov:1.0\n")

        zip1 = tmp_path / "extras1.zip"
        zip2 = tmp_path / "extras2.zip"

        path1, included1 = sync.package_extra_data(
            mc_dir, ("journeymap", "missing_mod", "options.txt"), zip1
        )
        path2, included2 = sync.package_extra_data(
            mc_dir, ("journeymap", "missing_mod", "options.txt"), zip2
        )

        assert path1 == zip1
        assert included1 == ["journeymap", "options.txt"]
        assert included2 == included1
        assert compute_md5(zip1) == compute_md5(zip2)

        with zipfile.ZipFile(zip1, "r") as zf:
            assert sorted(zf.namelist()) == ["journeymap/waypoints/base.json", "options.txt"]

    def test_returns_none_when_no_extra_items_exist(self, tmp_path):
        mc_dir = tmp_path / ".minecraft"
        mc_dir.mkdir()
        path, included = sync.package_extra_data(mc_dir, ("journeymap",), tmp_path / "out.zip")
        assert path is None
        assert included == []


class TestRetentionPolicy:
    def test_skips_when_limit_zero_or_negative(self):
        mock_storage = MagicMock()
        assert sync.enforce_retention_policy(mock_storage, max_backups=0) == []
        mock_storage.list_backups.assert_not_called()

    def test_isolates_retention_per_instance(self):
        mock_storage = MagicMock()
        mock_storage.list_backups.return_value = [
            RemoteBackup(id="1", name="2026-11-12_10-00-00-GTNH.zip"),
            RemoteBackup(id="2", name="2026-11-11_10-00-00-GTNH.zip"),
            RemoteBackup(id="3", name="2026-11-10_10-00-00-GTNH.zip"),
            RemoteBackup(id="99", name="2026-11-01_10-00-00-OtherPack.zip"),
        ]

        deleted = sync.enforce_retention_policy(mock_storage, max_backups=2, instance_name="GTNH")

        assert [d.id for d in deleted] == ["3"]
        mock_storage.delete_backup.assert_called_once_with("3")

    def test_dry_run_does_not_delete(self):
        mock_storage = MagicMock()
        mock_storage.list_backups.return_value = [
            RemoteBackup(id="1", name="2026-11-12_10-00-00-GTNH.zip"),
            RemoteBackup(id="2", name="2026-11-11_10-00-00-GTNH.zip"),
            RemoteBackup(id="3", name="2026-11-10_10-00-00-GTNH.zip"),
        ]

        would_delete = sync.enforce_retention_policy(
            mock_storage, max_backups=1, instance_name="GTNH", dry_run=True
        )

        assert [d.id for d in would_delete] == ["2", "3"]
        mock_storage.delete_backup.assert_not_called()


class TestCheckRemoteStatus:
    @patch("gtnh_sync.sync.notify_desktop")
    def test_detects_up_to_date_by_md5(self, mock_notify, tmp_path):
        cfg = _make_config(tmp_path, instance_name="GTNH")
        cfg.backup_dir.mkdir(parents=True)
        local_zip = cfg.backup_dir / "world.zip"
        local_zip.write_bytes(b"same-world")
        md5_val = hashlib.md5(b"same-world").hexdigest()

        mock_storage = MagicMock()
        mock_storage.list_backups.return_value = [
            RemoteBackup(
                id="r1",
                name="2026-11-10_15-00-00-GTNH.zip",
                created_time="2026-11-10T15:00:00Z",
                md5_checksum=md5_val,
            )
        ]

        result = sync.check_remote_status(cfg, storage=mock_storage)
        assert result.status == "up_to_date"
        mock_notify.assert_not_called()

    @patch("gtnh_sync.sync.notify_desktop")
    def test_detects_remote_newer_and_notifies(self, mock_notify, tmp_path):
        cfg = _make_config(tmp_path, instance_name="GTNH")
        cfg.backup_dir.mkdir(parents=True)
        local_zip = cfg.backup_dir / "world.zip"
        local_zip.write_bytes(b"older-local-world")
        # Set local mtime to 2026-01-01
        os.utime(local_zip, (1767225600, 1767225600))

        mock_storage = MagicMock()
        mock_storage.list_backups.return_value = [
            RemoteBackup(
                id="r2",
                name="2026-11-10_15-00-00-GTNH.zip",
                created_time="2026-11-10T15:00:00Z",
                md5_checksum="different_md5",
            )
        ]

        result = sync.check_remote_status(cfg, storage=mock_storage, notify=True)
        assert result.status == "remote_newer"
        mock_notify.assert_called_once()


class TestRunBackupPush:
    @patch("gtnh_sync.sync.notify_desktop")
    def test_dry_run_skips_upload_and_notifications(self, mock_notify, tmp_path):
        cfg = _make_config(tmp_path, instance_name="GTNH", max_backups=1)
        cfg.backup_dir.mkdir(parents=True)
        (cfg.backup_dir / "latest.zip").write_bytes(b"fresh-backup")

        mock_storage = MagicMock()
        mock_storage.list_backups.return_value = [
            RemoteBackup(id="old1", name="2026-11-01_10-00-00-GTNH.zip", md5_checksum="other"),
            RemoteBackup(id="old2", name="2026-10-01_10-00-00-GTNH.zip", md5_checksum="other2"),
        ]

        assert sync.run_backup_push(config=cfg, storage=mock_storage, dry_run=True) is True
        mock_storage.upload_backup.assert_not_called()
        mock_storage.delete_backup.assert_not_called()
        mock_notify.assert_not_called()

    @patch("gtnh_sync.sync.notify_desktop")
    def test_push_with_extras_uploads_both_world_and_extras(self, mock_notify, tmp_path):
        cfg = _make_config(tmp_path, instance_name="GTNH", max_backups=5)
        cfg.backup_dir.mkdir(parents=True)
        (cfg.backup_dir / "latest.zip").write_bytes(b"world-data")
        (cfg.minecraft_dir / "options.txt").write_text("sound:0.5\n")

        mock_storage = MagicMock()
        mock_storage.list_backups.return_value = []
        mock_storage.upload_backup.side_effect = ["world_id", "extras_id"]

        assert (
            sync.run_backup_push(config=cfg, storage=mock_storage, include_extras=True) is True
        )
        assert mock_storage.upload_backup.call_count == 2
        uploaded_names = [call.args[1] for call in mock_storage.upload_backup.call_args_list]
        assert uploaded_names[0].endswith("-GTNH.zip")
        assert uploaded_names[1].endswith("-GTNH-extras.zip")

    @patch("gtnh_sync.sync.notify_desktop")
    @patch("gtnh_sync.sync.create_storage_backend", side_effect=ConfigurationError("missing id"))
    def test_notifies_on_configuration_error(self, mock_create, mock_notify, tmp_path):
        cfg = _make_config(tmp_path, folder_id="")
        cfg.backup_dir.mkdir(parents=True)
        (cfg.backup_dir / "latest.zip").write_bytes(b"data")

        assert sync.run_backup_push(config=cfg) is False
        mock_notify.assert_called_once_with("Backup Failed", "missing id", urgency="critical")
