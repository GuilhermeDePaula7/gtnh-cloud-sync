"""Prism Launcher instance discovery and PreLaunch/PostExit hook management."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DEFAULT_PRISM_INSTANCES_DIR = Path("~/.local/share/PrismLauncher/instances").expanduser()


@dataclass(frozen=True)
class PrismHookStatus:
    """Represents the hook configuration state of a Prism Launcher instance."""

    instance_name: str
    cfg_path: Path
    post_exit_command: str
    pre_launch_command: str
    override_commands: bool


def discover_prism_instances(instances_dir: str | Path | None = None) -> list[str]:
    """Discovers available Prism Launcher instance folders."""
    base_dir = Path(instances_dir) if instances_dir is not None else DEFAULT_PRISM_INSTANCES_DIR
    if not base_dir.is_dir():
        return []

    instances: list[str] = []
    for entry in sorted(base_dir.iterdir(), key=lambda p: p.name):
        if entry.is_dir() and (entry / "instance.cfg").is_file():
            instances.append(entry.name)

    return instances


def _read_cfg_key(instance_cfg_path: Path, key: str) -> str | None:
    """Reads a key=value entry from an instance.cfg file."""
    if not instance_cfg_path.is_file():
        return None

    prefix = f"{key}="
    with open(instance_cfg_path, encoding="utf-8") as file_handle:
        for line in file_handle:
            if line.startswith(prefix):
                return line.rstrip("\r\n").split("=", 1)[1]
    return ""


def read_post_exit_command(instance_cfg_path: str | Path) -> str | None:
    """Reads the current PostExitCommand from an instance.cfg file."""
    return _read_cfg_key(Path(instance_cfg_path), "PostExitCommand")


def read_pre_launch_command(instance_cfg_path: str | Path) -> str | None:
    """Reads the current PreLaunchCommand from an instance.cfg file."""
    return _read_cfg_key(Path(instance_cfg_path), "PreLaunchCommand")


def is_override_commands_enabled(instance_cfg_path: str | Path) -> bool:
    """Returns True if OverrideCommands=true is set in instance.cfg."""
    val = _read_cfg_key(Path(instance_cfg_path), "OverrideCommands")
    return val is not None and val.strip().lower() == "true"


def read_hook_status(
    instance_name: str,
    instances_dir: str | Path | None = None,
) -> PrismHookStatus | None:
    """Reads the full hook status for an instance, or returns None if config is missing."""
    base_dir = Path(instances_dir) if instances_dir is not None else DEFAULT_PRISM_INSTANCES_DIR
    cfg_path = base_dir / instance_name / "instance.cfg"
    if not cfg_path.is_file():
        return None

    post_exit = read_post_exit_command(cfg_path) or ""
    pre_launch = read_pre_launch_command(cfg_path) or ""
    override_enabled = is_override_commands_enabled(cfg_path)
    return PrismHookStatus(
        instance_name=instance_name,
        cfg_path=cfg_path,
        post_exit_command=post_exit,
        pre_launch_command=pre_launch,
        override_commands=override_enabled,
    )


def _update_cfg_keys(instance_cfg_path: Path, updates: dict[str, str]) -> None:
    """Sets or replaces multiple key=value entries in an instance.cfg file."""
    if not instance_cfg_path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {instance_cfg_path}")

    with open(instance_cfg_path, encoding="utf-8") as file_handle:
        lines = file_handle.readlines()

    remaining = dict(updates)
    new_lines: list[str] = []

    for line in lines:
        matched_key = next((key for key in remaining if line.startswith(f"{key}=")), None)
        if matched_key is not None:
            new_lines.append(f"{matched_key}={remaining.pop(matched_key)}\n")
        else:
            new_lines.append(line)

    if remaining:
        if new_lines and not new_lines[-1].endswith("\n"):
            new_lines[-1] += "\n"
        for key, value in remaining.items():
            new_lines.append(f"{key}={value}\n")

    with open(instance_cfg_path, "w", encoding="utf-8") as file_handle:
        file_handle.writelines(new_lines)


def update_post_exit_command(
    instance_cfg_path: str | Path,
    command_str: str,
    *,
    enable_override: bool = True,
) -> bool:
    """Sets or replaces PostExitCommand (and enables OverrideCommands) in instance.cfg."""
    cfg_path = Path(instance_cfg_path)
    updates = {"PostExitCommand": command_str}
    if enable_override:
        updates["OverrideCommands"] = "true"
    _update_cfg_keys(cfg_path, updates)
    return True


def update_pre_launch_command(
    instance_cfg_path: str | Path,
    command_str: str,
    *,
    enable_override: bool = True,
) -> bool:
    """Sets or replaces PreLaunchCommand (and enables OverrideCommands) in instance.cfg."""
    cfg_path = Path(instance_cfg_path)
    updates = {"PreLaunchCommand": command_str}
    if enable_override:
        updates["OverrideCommands"] = "true"
    _update_cfg_keys(cfg_path, updates)
    return True


def remove_post_exit_command(instance_cfg_path: str | Path) -> bool:
    """Clears PostExitCommand and disables OverrideCommands if no other commands are set."""
    cfg_path = Path(instance_cfg_path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {cfg_path}")

    pre_launch = (_read_cfg_key(cfg_path, "PreLaunchCommand") or "").strip()
    wrapper = (_read_cfg_key(cfg_path, "WrapperCommand") or "").strip()

    updates = {"PostExitCommand": ""}
    if not pre_launch and not wrapper:
        updates["OverrideCommands"] = "false"

    _update_cfg_keys(cfg_path, updates)
    return True


def remove_pre_launch_command(instance_cfg_path: str | Path) -> bool:
    """Clears PreLaunchCommand and disables OverrideCommands if no other commands are set."""
    cfg_path = Path(instance_cfg_path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {cfg_path}")

    post_exit = (_read_cfg_key(cfg_path, "PostExitCommand") or "").strip()
    wrapper = (_read_cfg_key(cfg_path, "WrapperCommand") or "").strip()

    updates = {"PreLaunchCommand": ""}
    if not post_exit and not wrapper:
        updates["OverrideCommands"] = "false"

    _update_cfg_keys(cfg_path, updates)
    return True


def install_prism_hook(
    instance_name: str,
    instances_dir: str | Path | None = None,
    command_override: str | None = None,
) -> Path:
    """Installs PostExitCommand into instance.cfg of a Prism Launcher instance."""
    base_dir = Path(instances_dir) if instances_dir is not None else DEFAULT_PRISM_INSTANCES_DIR
    instance_cfg = base_dir / instance_name / "instance.cfg"
    hook_cmd = command_override if command_override is not None else "gtnh backup push"

    update_post_exit_command(instance_cfg, hook_cmd, enable_override=True)
    return instance_cfg


def uninstall_prism_hook(
    instance_name: str,
    instances_dir: str | Path | None = None,
) -> Path:
    """Removes the PostExitCommand hook from a Prism Launcher instance.cfg."""
    base_dir = Path(instances_dir) if instances_dir is not None else DEFAULT_PRISM_INSTANCES_DIR
    instance_cfg = base_dir / instance_name / "instance.cfg"

    remove_post_exit_command(instance_cfg)
    return instance_cfg


def install_prelaunch_hook(
    instance_name: str,
    instances_dir: str | Path | None = None,
    command_override: str | None = None,
) -> Path:
    """Installs PreLaunchCommand into instance.cfg of a Prism Launcher instance."""
    base_dir = Path(instances_dir) if instances_dir is not None else DEFAULT_PRISM_INSTANCES_DIR
    instance_cfg = base_dir / instance_name / "instance.cfg"
    hook_cmd = command_override if command_override is not None else "gtnh backup check"

    update_pre_launch_command(instance_cfg, hook_cmd, enable_override=True)
    return instance_cfg


def uninstall_prelaunch_hook(
    instance_name: str,
    instances_dir: str | Path | None = None,
) -> Path:
    """Removes the PreLaunchCommand hook from a Prism Launcher instance.cfg."""
    base_dir = Path(instances_dir) if instances_dir is not None else DEFAULT_PRISM_INSTANCES_DIR
    instance_cfg = base_dir / instance_name / "instance.cfg"

    remove_pre_launch_command(instance_cfg)
    return instance_cfg
