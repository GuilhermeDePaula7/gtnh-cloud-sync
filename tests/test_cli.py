"""Tests for the gtnh CLI subcommands, init wizard, multi-instance flags, and check command."""

from __future__ import annotations

import argparse
from pathlib import Path
from unittest.mock import MagicMock, patch

from gtnh_sync import cli
from gtnh_sync.config import SyncConfig
from gtnh_sync.prism import PrismHookStatus
from gtnh_sync.storage import ChecksumMismatchError, RemoteBackup
from gtnh_sync.sync import SyncCheckResult


def _make_config(tmp_path: Path) -> SyncConfig:
    instances_dir = tmp_path / "instances"
    return SyncConfig(
        instance_name="GTNH 2.9-Beta2",
        backup_dir=instances_dir / "GTNH 2.9-Beta2" / ".minecraft" / "backups",
        drive_folder_id="folder_123",
        max_remote_backups=10,
        credentials_path=tmp_path / "credentials.json",
        token_path=tmp_path / "token.json",
        env_path=tmp_path / ".env",
        log_path=tmp_path / "sync.log",
        prism_instances_dir=instances_dir,
    )


class TestFormatSize:
    def test_formats_various_byte_sizes(self):
        assert cli.format_size(None) == "Unknown size"
        assert cli.format_size("invalid") == "Unknown size"
        assert cli.format_size(500) == "500.0 B"
        assert cli.format_size(1024) == "1.0 KB"
        assert cli.format_size(1024 * 1024 * 5) == "5.0 MB"
        assert cli.format_size(1024 * 1024 * 1024 * 2.5) == "2.5 GB"


class TestCliBackupPush:
    def test_push_passes_instance_dry_run_and_extras(self, tmp_path):
        cfg = _make_config(tmp_path)
        with (
            patch("gtnh_sync.cli.load_config", return_value=cfg),
            patch("gtnh_sync.sync.run_backup_push", return_value=True) as mock_push,
        ):
            code = cli.cli_entrypoint(
                ["backup", "push", "-i", "OtherPack", "--dry-run", "--extras"]
            )
            assert code == 0
            passed_cfg = mock_push.call_args.kwargs["config"]
            assert passed_cfg.instance_name == "OtherPack"
            assert mock_push.call_args.kwargs["dry_run"] is True
            assert mock_push.call_args.kwargs["include_extras"] is True

    def test_start_alias_triggers_push(self, tmp_path):
        cfg = _make_config(tmp_path)
        with (
            patch("gtnh_sync.cli.load_config", return_value=cfg),
            patch("gtnh_sync.sync.run_backup_push", return_value=True) as mock_push,
        ):
            assert cli.cli_entrypoint(["backup", "start"]) == 0
            mock_push.assert_called_once()


class TestCliBackupListAndCheck:
    def test_list_filters_by_instance(self, tmp_path, capsys):
        cfg = _make_config(tmp_path)
        mock_storage = MagicMock()
        mock_storage.list_backups.return_value = [
            RemoteBackup(
                id="file_1",
                name="2026-11-10_15-00-00-GTNH.zip",
                size=10485760,
                created_time="2026-11-10T15:00:00Z",
            ),
            RemoteBackup(
                id="file_2",
                name="2026-11-10_15-00-00-Other.zip",
                size=2048,
                created_time="2026-11-10T15:00:00Z",
            ),
        ]
        with (
            patch("gtnh_sync.cli.load_config", return_value=cfg),
            patch("gtnh_sync.sync.create_storage_backend", return_value=mock_storage),
        ):
            assert cli.cli_entrypoint(["backup", "list", "-i", "GTNH"]) == 0
            out = capsys.readouterr().out
            assert "file_1" in out
            assert "file_2" not in out

    def test_check_returns_zero_normally_and_two_with_strict_when_remote_newer(
        self, tmp_path, capsys
    ):
        cfg = _make_config(tmp_path)
        newer_result = SyncCheckResult(
            status="remote_newer",
            instance_name="GTNH 2.9-Beta2",
            message="A newer backup exists on Drive.",
        )
        with (
            patch("gtnh_sync.cli.load_config", return_value=cfg),
            patch("gtnh_sync.sync.check_remote_status", return_value=newer_result),
        ):
            assert cli.cli_entrypoint(["backup", "check"]) == 0
            assert cli.cli_entrypoint(["backup", "check", "--strict", "--no-notify"]) == 2


class TestCliBackupPull:
    def test_pull_latest_passes_expected_md5_and_progress(self, tmp_path):
        cfg = _make_config(tmp_path)
        mock_storage = MagicMock()
        mock_storage.list_backups.return_value = [
            RemoteBackup(id="latest_id", name="latest.zip", size=100, md5_checksum="md5_latest"),
        ]
        out_dir = tmp_path / "downloads"

        with (
            patch("gtnh_sync.cli.load_config", return_value=cfg),
            patch("gtnh_sync.sync.create_storage_backend", return_value=mock_storage),
        ):
            assert cli.cli_entrypoint(["backup", "pull", "-o", str(out_dir)]) == 0
            kwargs = mock_storage.download_backup.call_args.kwargs
            assert kwargs["file_id"] == "latest_id"
            assert kwargs["destination_path"] == out_dir / "latest.zip"
            assert kwargs["expected_md5"] == "md5_latest"
            assert callable(kwargs["on_progress"])

    def test_pull_checksum_mismatch_returns_one(self, tmp_path, capsys):
        cfg = _make_config(tmp_path)
        mock_storage = MagicMock()
        mock_storage.list_backups.return_value = [
            RemoteBackup(id="id_1", name="b1.zip", md5_checksum="m1")
        ]
        mock_storage.download_backup.side_effect = ChecksumMismatchError("MD5 mismatch")

        with (
            patch("gtnh_sync.cli.load_config", return_value=cfg),
            patch("gtnh_sync.sync.create_storage_backend", return_value=mock_storage),
        ):
            assert cli.cli_entrypoint(["backup", "pull", "-o", str(tmp_path)]) == 1
            assert "MD5 mismatch" in capsys.readouterr().out


class TestCliPrismSubcommands:
    def test_prism_install_hook_with_instance_and_extras(self, tmp_path):
        cfg = _make_config(tmp_path)
        with (
            patch("gtnh_sync.cli.load_config", return_value=cfg),
            patch(
                "gtnh_sync.prism.install_prism_hook",
                return_value=tmp_path / "instance.cfg",
            ) as mock_install,
        ):
            assert (
                cli.cli_entrypoint(["prism", "install-hook", "-i", "CustomGTNH", "--extras"]) == 0
            )
            mock_install.assert_called_once_with(
                instance_name="CustomGTNH",
                instances_dir=cfg.prism_instances_dir,
                command_override='gtnh backup push --instance "CustomGTNH" --extras',
            )

    def test_prism_prelaunch_install_and_uninstall(self, tmp_path):
        cfg = _make_config(tmp_path)
        with (
            patch("gtnh_sync.cli.load_config", return_value=cfg),
            patch(
                "gtnh_sync.prism.install_prelaunch_hook",
                return_value=tmp_path / "instance.cfg",
            ) as mock_pre_install,
            patch(
                "gtnh_sync.prism.uninstall_prelaunch_hook",
                return_value=tmp_path / "instance.cfg",
            ) as mock_pre_uninstall,
        ):
            assert cli.cli_entrypoint(["prism", "install-prelaunch-hook", "-i", "MyPack"]) == 0
            mock_pre_install.assert_called_once_with(
                instance_name="MyPack",
                instances_dir=cfg.prism_instances_dir,
                command_override='gtnh backup check --instance "MyPack"',
            )

            assert cli.cli_entrypoint(["prism", "uninstall-prelaunch-hook", "-i", "MyPack"]) == 0
            mock_pre_uninstall.assert_called_once_with(
                instance_name="MyPack",
                instances_dir=cfg.prism_instances_dir,
            )

    def test_prism_status_shows_prelaunch_and_warns_override(self, tmp_path, capsys):
        cfg = _make_config(tmp_path)
        status = PrismHookStatus(
            instance_name="CustomGTNH",
            cfg_path=tmp_path / "instance.cfg",
            post_exit_command="gtnh backup push",
            pre_launch_command="gtnh backup check",
            override_commands=False,
        )
        with (
            patch("gtnh_sync.cli.load_config", return_value=cfg),
            patch("gtnh_sync.prism.read_hook_status", return_value=status),
        ):
            assert cli.cli_entrypoint(["prism", "status", "-i", "CustomGTNH"]) == 0
            out = capsys.readouterr().out
            assert "PreLaunchCommand: 'gtnh backup check'" in out
            assert "PostExitCommand: 'gtnh backup push'" in out
            assert "[Warning]" in out


class TestCliInitWizardAndLogs:
    def test_init_wizard_writes_env_and_installs_hooks(self, monkeypatch, tmp_path):
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        cfg = _make_config(tmp_path)
        inst_dir = cfg.prism_instances_dir / "GTNH 2.9-Beta2"
        inst_dir.mkdir(parents=True)
        cfg_file = inst_dir / "instance.cfg"
        cfg_file.write_text("name=GTNH 2.9-Beta2\n")

        answers = iter(
            [
                "1",  # select discovered instance #1
                "my_drive_folder_id",  # DRIVE_FOLDER_ID
                "15",  # MAX_REMOTE_BACKUPS
                "journeymap,options.txt",  # EXTRA_SYNC_PATHS
                "y",  # install PostExitCommand hook
                "y",  # include --extras
                "y",  # install PreLaunchCommand hook
            ]
        )

        exit_code = cli.handle_init(argparse.Namespace(), cfg, input_fn=lambda _: next(answers))
        assert exit_code == 0

        env_path = tmp_path / "xdg" / "gtnh-cloud-sync" / ".env"
        assert env_path.is_file()
        env_text = env_path.read_text(encoding="utf-8")
        assert 'INSTANCE_NAME="GTNH 2.9-Beta2"' in env_text
        assert 'DRIVE_FOLDER_ID="my_drive_folder_id"' in env_text
        assert "MAX_REMOTE_BACKUPS=15" in env_text

        cfg_text = cfg_file.read_text(encoding="utf-8")
        assert "PostExitCommand=gtnh backup push --extras" in cfg_text
        assert "PreLaunchCommand=gtnh backup check" in cfg_text
        assert "OverrideCommands=true" in cfg_text

    def test_logs_prints_path_and_tail(self, tmp_path, capsys):
        cfg = _make_config(tmp_path)
        cfg.log_path.write_text("line1\nline2\nline3\n", encoding="utf-8")

        with patch("gtnh_sync.cli.load_config", return_value=cfg):
            assert cli.cli_entrypoint(["logs", "--path"]) == 0
            assert str(cfg.log_path) in capsys.readouterr().out

            assert cli.cli_entrypoint(["logs", "-n", "2"]) == 0
            out = capsys.readouterr().out
            assert "line2" in out
            assert "line3" in out
            assert "line1" not in out

    def test_no_args_shows_help(self, tmp_path):
        cfg = _make_config(tmp_path)
        with patch("gtnh_sync.cli.load_config", return_value=cfg):
            assert cli.cli_entrypoint([]) == 1
