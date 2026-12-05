"""Tests for Prism Launcher instance discovery and PreLaunch/PostExit hook management."""

from __future__ import annotations

import pytest

from gtnh_sync import prism


class TestDiscoverPrismInstances:
    def test_returns_empty_when_dir_missing(self, tmp_path):
        assert prism.discover_prism_instances(tmp_path / "missing") == []

    def test_discovers_valid_instances(self, tmp_path):
        inst1 = tmp_path / "GTNH 2.9-Beta2"
        inst1.mkdir()
        (inst1 / "instance.cfg").write_text("InstanceType=OneSix\n")

        inst2 = tmp_path / "Vanilla 1.20"
        inst2.mkdir()
        (inst2 / "instance.cfg").write_text("InstanceType=OneSix\n")

        (tmp_path / "random_folder").mkdir()
        (tmp_path / "some_file.txt").write_text("hello")

        assert prism.discover_prism_instances(tmp_path) == ["GTNH 2.9-Beta2", "Vanilla 1.20"]


class TestReadCommands:
    def test_returns_none_if_file_missing(self, tmp_path):
        assert prism.read_post_exit_command(tmp_path / "missing.cfg") is None
        assert prism.read_pre_launch_command(tmp_path / "missing.cfg") is None

    def test_returns_empty_string_when_not_set(self, tmp_path):
        cfg = tmp_path / "instance.cfg"
        cfg.write_text("InstanceType=OneSix\nname=GTNH\n")
        assert prism.read_post_exit_command(cfg) == ""
        assert prism.read_pre_launch_command(cfg) == ""

    def test_reads_existing_commands(self, tmp_path):
        cfg = tmp_path / "instance.cfg"
        cfg.write_text(
            "InstanceType=OneSix\n"
            "PreLaunchCommand=gtnh backup check\n"
            "PostExitCommand=gtnh backup push\n"
        )
        assert prism.read_pre_launch_command(cfg) == "gtnh backup check"
        assert prism.read_post_exit_command(cfg) == "gtnh backup push"


class TestUpdateAndRemoveHooks:
    def test_raises_error_if_cfg_not_found(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            prism.update_post_exit_command(tmp_path / "missing.cfg", "echo 1")

    def test_appends_command_and_enables_override(self, tmp_path):
        cfg = tmp_path / "instance.cfg"
        cfg.write_text("InstanceType=OneSix\nname=GTNH\n")

        prism.update_post_exit_command(cfg, "gtnh backup push")
        content = cfg.read_text()
        assert "PostExitCommand=gtnh backup push\n" in content
        assert "OverrideCommands=true\n" in content
        assert prism.is_override_commands_enabled(cfg) is True

    def test_replaces_existing_entry_and_updates_override(self, tmp_path):
        cfg = tmp_path / "instance.cfg"
        cfg.write_text(
            "InstanceType=OneSix\nOverrideCommands=false\nPostExitCommand=old_command\nname=GTNH\n"
        )

        prism.update_post_exit_command(cfg, "gtnh backup push")
        content = cfg.read_text()
        assert "PostExitCommand=gtnh backup push\n" in content
        assert "OverrideCommands=true\n" in content
        assert "OverrideCommands=false" not in content
        assert "old_command" not in content

    def test_remove_clears_command_and_disables_override_when_no_other_commands(self, tmp_path):
        cfg = tmp_path / "instance.cfg"
        cfg.write_text(
            "InstanceType=OneSix\nOverrideCommands=true\nPostExitCommand=gtnh backup push\n"
        )

        prism.remove_post_exit_command(cfg)
        assert prism.read_post_exit_command(cfg) == ""
        assert prism.is_override_commands_enabled(cfg) is False

    def test_remove_keeps_override_true_when_pre_launch_command_exists(self, tmp_path):
        cfg = tmp_path / "instance.cfg"
        cfg.write_text(
            "InstanceType=OneSix\n"
            "OverrideCommands=true\n"
            "PreLaunchCommand=gtnh backup check\n"
            "PostExitCommand=gtnh backup push\n"
        )

        prism.remove_post_exit_command(cfg)
        assert prism.read_post_exit_command(cfg) == ""
        assert prism.is_override_commands_enabled(cfg) is True


class TestInstallAndUninstallPrismHooks:
    def test_installs_and_uninstalls_both_hooks(self, tmp_path):
        inst_dir = tmp_path / "MyInstance"
        inst_dir.mkdir()
        cfg = inst_dir / "instance.cfg"
        cfg.write_text("name=MyInstance\n")

        prism.install_prism_hook(
            instance_name="MyInstance",
            instances_dir=tmp_path,
            command_override="gtnh backup push",
        )
        prism.install_prelaunch_hook(
            instance_name="MyInstance",
            instances_dir=tmp_path,
            command_override="gtnh backup check",
        )

        status = prism.read_hook_status("MyInstance", instances_dir=tmp_path)
        assert status is not None
        assert status.post_exit_command == "gtnh backup push"
        assert status.pre_launch_command == "gtnh backup check"
        assert status.override_commands is True

        prism.uninstall_prelaunch_hook(instance_name="MyInstance", instances_dir=tmp_path)
        status_mid = prism.read_hook_status("MyInstance", instances_dir=tmp_path)
        assert status_mid is not None
        assert status_mid.pre_launch_command == ""
        assert status_mid.post_exit_command == "gtnh backup push"
        assert status_mid.override_commands is True

        prism.uninstall_prism_hook(instance_name="MyInstance", instances_dir=tmp_path)
        status_after = prism.read_hook_status("MyInstance", instances_dir=tmp_path)
        assert status_after is not None
        assert status_after.post_exit_command == ""
        assert status_after.override_commands is False
