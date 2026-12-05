"""Tests for XDG configuration loading, multi-instance helpers, and validation."""

from __future__ import annotations

import pytest

from gtnh_sync.config import (
    DEFAULT_EXTRA_SYNC_PATHS,
    ConfigurationError,
    get_xdg_config_dir,
    get_xdg_state_dir,
    load_config,
    parse_extra_paths,
    resolve_config_file,
    write_env_file,
)


class TestXdgPaths:
    def test_respects_xdg_env_vars(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

        assert get_xdg_config_dir() == tmp_path / "cfg" / "gtnh-cloud-sync"
        assert get_xdg_state_dir() == tmp_path / "state" / "gtnh-cloud-sync"

    def test_resolve_config_file_prefers_xdg_over_fallback(self, monkeypatch, tmp_path):
        xdg_root = tmp_path / "xdg"
        fallback = tmp_path / "project"
        (xdg_root / "gtnh-cloud-sync").mkdir(parents=True)
        fallback.mkdir()

        xdg_file = xdg_root / "gtnh-cloud-sync" / ".env"
        local_file = fallback / ".env"
        xdg_file.write_text("DRIVE_FOLDER_ID=xdg_id\n")
        local_file.write_text("DRIVE_FOLDER_ID=local_id\n")

        monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_root))
        assert resolve_config_file(".env", fallback_dir=fallback) == xdg_file

    def test_resolve_config_file_falls_back_to_local_dir(self, monkeypatch, tmp_path):
        xdg_root = tmp_path / "xdg"
        fallback = tmp_path / "project"
        fallback.mkdir()
        local_file = fallback / "credentials.json"
        local_file.write_text("{}")

        monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_root))
        assert resolve_config_file("credentials.json", fallback_dir=fallback) == local_file

    def test_resolve_config_file_defaults_to_xdg_when_missing_everywhere(
        self, monkeypatch, tmp_path
    ):
        xdg_root = tmp_path / "xdg"
        fallback = tmp_path / "project"
        fallback.mkdir()

        monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_root))
        expected = xdg_root / "gtnh-cloud-sync" / "token.json"
        assert resolve_config_file("token.json", fallback_dir=fallback) == expected


class TestLoadAndValidateConfig:
    def test_validate_drive_folder_rejects_empty_or_placeholder(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        monkeypatch.delenv("DRIVE_FOLDER_ID", raising=False)

        cfg = load_config(fallback_dir=tmp_path)
        assert cfg.drive_folder_id == ""
        with pytest.raises(ConfigurationError, match="DRIVE_FOLDER_ID"):
            cfg.validate_drive_folder()

        monkeypatch.setenv("DRIVE_FOLDER_ID", "your_google_drive_folder_id_here")
        cfg_placeholder = load_config(fallback_dir=tmp_path)
        with pytest.raises(ConfigurationError, match="DRIVE_FOLDER_ID"):
            cfg_placeholder.validate_drive_folder()

    def test_validate_drive_folder_accepts_valid_id(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        monkeypatch.setenv("DRIVE_FOLDER_ID", "valid_folder_id_123")

        cfg = load_config(fallback_dir=tmp_path)
        assert cfg.validate_drive_folder() == "valid_folder_id_123"

    def test_invalid_max_remote_backups_raises_error(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        monkeypatch.setenv("MAX_REMOTE_BACKUPS", "not_a_number")

        with pytest.raises(ConfigurationError, match="MAX_REMOTE_BACKUPS"):
            load_config(fallback_dir=tmp_path)

    def test_with_instance_updates_backup_and_minecraft_dirs(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        monkeypatch.setenv("PRISM_INSTANCES_DIR", str(tmp_path / "instances"))
        cfg = load_config(fallback_dir=tmp_path)

        other = cfg.with_instance("OtherPack")
        assert other.instance_name == "OtherPack"
        assert other.backup_dir == tmp_path / "instances" / "OtherPack" / ".minecraft" / "backups"
        assert other.minecraft_dir == tmp_path / "instances" / "OtherPack" / ".minecraft"

    def test_parse_extra_paths_and_write_env_file(self, tmp_path):
        assert parse_extra_paths(None) == DEFAULT_EXTRA_SYNC_PATHS
        assert parse_extra_paths("journeymap, options.txt , ") == ("journeymap", "options.txt")

        env_file = tmp_path / "nested" / ".env"
        write_env_file(
            env_file,
            instance_name="GTNH 2.9",
            drive_folder_id="folder_xyz",
            max_remote_backups=7,
            extra_sync_paths=("journeymap", "options.txt"),
        )
        text = env_file.read_text(encoding="utf-8")
        assert 'INSTANCE_NAME="GTNH 2.9"' in text
        assert 'DRIVE_FOLDER_ID="folder_xyz"' in text
        assert "MAX_REMOTE_BACKUPS=7" in text
        assert 'EXTRA_SYNC_PATHS="journeymap,options.txt"' in text
