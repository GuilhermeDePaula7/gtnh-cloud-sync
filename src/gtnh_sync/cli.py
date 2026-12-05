"""Command-line interface for GTNH Cloud Sync."""

from __future__ import annotations

import argparse
import sys
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path

from gtnh_sync import __version__, prism, sync, ui
from gtnh_sync.config import (
    DEFAULT_EXTRA_SYNC_PATHS,
    DEFAULT_MAX_REMOTE_BACKUPS,
    ConfigurationError,
    SyncConfig,
    get_xdg_config_dir,
    load_config,
    parse_extra_paths,
    write_env_file,
)
from gtnh_sync.logging_config import get_logger, setup_logging
from gtnh_sync.storage import AuthenticationError, ChecksumMismatchError, StorageError

logger = get_logger(__name__)

# Re-export format_size for convenience
format_size = ui.format_size


def _resolve_target_config(config: SyncConfig, instance_name: str | None) -> SyncConfig:
    """Returns a SyncConfig targeted at the requested instance (or the default one)."""
    if instance_name:
        return config.with_instance(instance_name)
    return config


def handle_backup_push(args: argparse.Namespace, config: SyncConfig) -> int:
    """Triggers the backup upload workflow."""
    target_cfg = _resolve_target_config(config, args.instance_name)
    success = sync.run_backup_push(
        config=target_cfg,
        dry_run=args.dry_run,
        include_extras=args.include_extras,
        progress_factory=ui.transfer_progress,
    )
    return 0 if success else 1


def handle_backup_list(args: argparse.Namespace, config: SyncConfig) -> int:
    """Lists backups stored in the configured cloud backend."""
    logger.info("[Cloud] Fetching remote backups list...")
    storage = sync.create_storage_backend(config)
    backups = storage.list_backups()

    if args.instance_name:
        backups = sync.filter_backups_for_instance(
            backups,
            args.instance_name,
            include_extras=True,
        )

    if not backups:
        if args.instance_name:
            logger.info(
                "[Cloud] No backups found in Google Drive for instance '%s'.",
                args.instance_name,
            )
        else:
            logger.info("[Cloud] No backups found in the Google Drive folder.")
        return 0

    rows = [
        [
            str(idx),
            item.name,
            "Extras" if item.name.endswith("-extras.zip") else "World",
            format_size(item.size),
            item.created_time or "N/A",
            item.id,
        ]
        for idx, item in enumerate(backups, 1)
    ]
    title = f"Google Drive Backups ({len(backups)} found | Folder: {config.drive_folder_id})"
    ui.render_table(
        title=title,
        columns=["#", "Name", "Type", "Size", "Created At", "ID"],
        rows=rows,
    )
    return 0


def handle_backup_pull(args: argparse.Namespace, config: SyncConfig) -> int:
    """Downloads a backup from Google Drive with atomic write, progress bar, and MD5 check."""
    target_cfg = _resolve_target_config(config, args.instance_name)
    storage = sync.create_storage_backend(target_cfg)
    backups = storage.list_backups()

    if args.instance_name and not args.file_id and not args.file_name:
        backups = sync.filter_backups_for_instance(
            backups,
            args.instance_name,
            include_extras=True,
        )

    if not backups:
        logger.info("[Cloud] No backups available to download.")
        return 1

    target_file = None
    if args.file_id:
        for backup in backups:
            if backup.id == args.file_id:
                target_file = backup
                break
        if not target_file:
            logger.error(
                "[Error] File with ID '%s' not found in Drive backup folder.",
                args.file_id,
            )
            return 1
    elif args.file_name:
        for backup in backups:
            if backup.name == args.file_name:
                target_file = backup
                break
        if not target_file:
            logger.error(
                "[Error] File named '%s' not found in Drive backup folder.", args.file_name
            )
            return 1
    else:
        target_file = backups[0]
        logger.info(
            "[Cloud] No specific file provided. Selecting latest backup: '%s'.",
            target_file.name,
        )

    dest_dir = Path(args.output_dir).expanduser() if args.output_dir else target_cfg.backup_dir
    dest_path = dest_dir / target_file.name

    logger.info("[Cloud] Downloading '%s' to '%s'...", target_file.name, dest_path)
    with ui.transfer_progress(f"Downloading {target_file.name}", target_file.size) as on_progress:
        storage.download_backup(
            file_id=target_file.id,
            destination_path=dest_path,
            expected_md5=target_file.md5_checksum,
            on_progress=on_progress,
        )
    logger.info("[Success] Backup downloaded successfully to: %s", dest_path)
    return 0


def handle_backup_check(args: argparse.Namespace, config: SyncConfig) -> int:
    """Checks whether a newer backup exists on Google Drive (for multi-PC PreLaunch checks)."""
    target_cfg = _resolve_target_config(config, args.instance_name)
    result = sync.check_remote_status(target_cfg, notify=not args.no_notify)
    logger.info("[Check] (%s) %s", result.status, result.message)
    if args.strict and result.status in {"remote_newer", "no_local"}:
        return 2
    return 0


def handle_prism_instances(args: argparse.Namespace, config: SyncConfig) -> int:
    """Lists Prism Launcher instances."""
    instances = prism.discover_prism_instances(config.prism_instances_dir)
    if not instances:
        print(f"[Prism] No instances found in: {config.prism_instances_dir}")
        return 0

    rows = []
    for name in instances:
        status = prism.read_hook_status(name, instances_dir=config.prism_instances_dir)
        active = "Yes" if name == config.instance_name else ""
        post_exit = status.post_exit_command if status and status.post_exit_command else "-"
        pre_launch = status.pre_launch_command if status and status.pre_launch_command else "-"
        rows.append([name, active, pre_launch, post_exit])

    ui.render_table(
        title=f"Prism Launcher Instances ({config.prism_instances_dir})",
        columns=["Instance", "Active (.env)", "PreLaunchCommand", "PostExitCommand"],
        rows=rows,
    )
    return 0


def handle_prism_install_hook(args: argparse.Namespace, config: SyncConfig) -> int:
    """Installs PostExitCommand and enables OverrideCommands in Prism Launcher instance.cfg."""
    instance = args.instance_name if args.instance_name else config.instance_name

    if args.command:
        hook_cmd = args.command
    else:
        cmd_parts = ["gtnh", "backup", "push"]
        if args.instance_name:
            cmd_parts.extend(["--instance", f'"{instance}"'])
        if args.include_extras:
            cmd_parts.append("--extras")
        hook_cmd = " ".join(cmd_parts)

    try:
        cfg_path = prism.install_prism_hook(
            instance_name=instance,
            instances_dir=config.prism_instances_dir,
            command_override=hook_cmd,
        )
        print(f"[Prism] Successfully configured post-exit hook for '{instance}'!")
        print(f"[Prism] Updated config: {cfg_path}")
        print(f"[Prism] Configured command: '{hook_cmd}' (OverrideCommands=true)")
        return 0
    except FileNotFoundError as exc:
        print(f"[Error] {exc}")
        print(f"[Tip] Verify that the instance '{instance}' exists in {config.prism_instances_dir}")
        return 1


def handle_prism_uninstall_hook(args: argparse.Namespace, config: SyncConfig) -> int:
    """Removes PostExitCommand from Prism Launcher instance.cfg."""
    instance = args.instance_name if args.instance_name else config.instance_name

    try:
        cfg_path = prism.uninstall_prism_hook(
            instance_name=instance,
            instances_dir=config.prism_instances_dir,
        )
        print(f"[Prism] Successfully removed post-exit hook for '{instance}'.")
        print(f"[Prism] Updated config: {cfg_path}")
        return 0
    except FileNotFoundError as exc:
        print(f"[Error] {exc}")
        print(f"[Tip] Verify that the instance '{instance}' exists in {config.prism_instances_dir}")
        return 1


def handle_prism_install_prelaunch_hook(args: argparse.Namespace, config: SyncConfig) -> int:
    """Installs PreLaunchCommand to check for newer cloud backups before starting the game."""
    instance = args.instance_name if args.instance_name else config.instance_name

    if args.command:
        hook_cmd = args.command
    elif args.instance_name:
        hook_cmd = f'gtnh backup check --instance "{instance}"'
    else:
        hook_cmd = "gtnh backup check"

    try:
        cfg_path = prism.install_prelaunch_hook(
            instance_name=instance,
            instances_dir=config.prism_instances_dir,
            command_override=hook_cmd,
        )
        print(f"[Prism] Successfully configured pre-launch hook for '{instance}'!")
        print(f"[Prism] Updated config: {cfg_path}")
        print(f"[Prism] Configured command: '{hook_cmd}' (OverrideCommands=true)")
        return 0
    except FileNotFoundError as exc:
        print(f"[Error] {exc}")
        print(f"[Tip] Verify that the instance '{instance}' exists in {config.prism_instances_dir}")
        return 1


def handle_prism_uninstall_prelaunch_hook(args: argparse.Namespace, config: SyncConfig) -> int:
    """Removes PreLaunchCommand from Prism Launcher instance.cfg."""
    instance = args.instance_name if args.instance_name else config.instance_name

    try:
        cfg_path = prism.uninstall_prelaunch_hook(
            instance_name=instance,
            instances_dir=config.prism_instances_dir,
        )
        print(f"[Prism] Successfully removed pre-launch hook for '{instance}'.")
        print(f"[Prism] Updated config: {cfg_path}")
        return 0
    except FileNotFoundError as exc:
        print(f"[Error] {exc}")
        print(f"[Tip] Verify that the instance '{instance}' exists in {config.prism_instances_dir}")
        return 1


def handle_prism_status(args: argparse.Namespace, config: SyncConfig) -> int:
    """Checks PreLaunchCommand and PostExitCommand status in Prism Launcher instance.cfg."""
    instance = args.instance_name if args.instance_name else config.instance_name
    status = prism.read_hook_status(instance, instances_dir=config.prism_instances_dir)

    if status is None:
        cfg_path = config.prism_instances_dir / instance / "instance.cfg"
        print(f"[Prism] Config not found for instance '{instance}' at: {cfg_path}")
        return 1

    print(f"[Prism] Instance: {status.instance_name}")
    print(f"[Prism] Config file: {status.cfg_path}")
    print(f"[Prism] OverrideCommands: {'true' if status.override_commands else 'false'}")
    print(
        f"[Prism] PreLaunchCommand: '{status.pre_launch_command}'"
        if status.pre_launch_command
        else "[Prism] PreLaunchCommand: None (Not configured)"
    )
    print(
        f"[Prism] PostExitCommand: '{status.post_exit_command}'"
        if status.post_exit_command
        else "[Prism] PostExitCommand: None (Not configured)"
    )
    if (status.post_exit_command or status.pre_launch_command) and not status.override_commands:
        print(
            "[Warning] OverrideCommands is false! Prism Launcher will ignore custom commands. "
            "Run 'gtnh prism install-hook' to enable it."
        )
    return 0


def handle_logs(args: argparse.Namespace, config: SyncConfig) -> int:
    """Displays recent lines from the rotating sync log file."""
    if args.show_path:
        print(config.log_path)
        return 0

    if not config.log_path.is_file():
        print(f"[Logs] No log file found yet at: {config.log_path}")
        return 0

    with open(config.log_path, encoding="utf-8", errors="replace") as file_handle:
        tail = deque(file_handle, maxlen=args.lines)

    for line in tail:
        print(line, end="")
    return 0


def _prompt(
    prompt_text: str,
    *,
    default: str = "",
    input_fn: Callable[[str], str] = input,
) -> str:
    """Prompts the user for text input with an optional default value."""
    suffix = f" [{default}]" if default else ""
    raw = input_fn(f"{prompt_text}{suffix}: ").strip()
    return raw if raw else default


def _confirm(
    prompt_text: str,
    *,
    default: bool = True,
    input_fn: Callable[[str], str] = input,
) -> bool:
    """Prompts the user for a yes/no confirmation."""
    hint = "Y/n" if default else "y/N"
    raw = input_fn(f"{prompt_text} ({hint}): ").strip().lower()
    if not raw:
        return default
    return raw in {"y", "yes", "s", "sim"}


def handle_init(
    args: argparse.Namespace,
    config: SyncConfig,
    *,
    input_fn: Callable[[str], str] = input,
) -> int:
    """Interactive setup wizard to configure .env, test Google Drive auth, and install hooks."""
    print("\n=== GTNH Cloud Sync — Interactive Setup Wizard ===\n")

    instances = prism.discover_prism_instances(config.prism_instances_dir)
    selected_instance = config.instance_name

    if instances:
        print(f"Discovered Prism Launcher instances in {config.prism_instances_dir}:")
        for idx, name in enumerate(instances, 1):
            print(f"  {idx}. {name}")
        choice = _prompt(
            "Select an instance number or type a custom name",
            default="1" if config.instance_name not in instances else config.instance_name,
            input_fn=input_fn,
        )
        if choice.isdigit() and 1 <= int(choice) <= len(instances):
            selected_instance = instances[int(choice) - 1]
        else:
            selected_instance = choice
    else:
        print(f"No Prism Launcher instances detected in {config.prism_instances_dir}.")
        selected_instance = _prompt(
            "Prism Launcher instance name",
            default=config.instance_name,
            input_fn=input_fn,
        )

    drive_folder_id = _prompt(
        "Google Drive target folder ID",
        default=config.drive_folder_id,
        input_fn=input_fn,
    )

    raw_max = _prompt(
        "Maximum remote backups to keep (0 = unlimited)",
        default=str(config.max_remote_backups or DEFAULT_MAX_REMOTE_BACKUPS),
        input_fn=input_fn,
    )
    try:
        max_backups = int(raw_max)
    except ValueError:
        print(f"[Error] Invalid integer '{raw_max}', using default {DEFAULT_MAX_REMOTE_BACKUPS}.")
        max_backups = DEFAULT_MAX_REMOTE_BACKUPS

    raw_extras = _prompt(
        "Extra GTNH paths inside .minecraft/ to sync with --extras (comma-separated)",
        default=",".join(config.extra_sync_paths or DEFAULT_EXTRA_SYNC_PATHS),
        input_fn=input_fn,
    )
    extra_paths = parse_extra_paths(raw_extras)

    target_env = get_xdg_config_dir() / ".env"
    write_env_file(
        target_env,
        instance_name=selected_instance,
        drive_folder_id=drive_folder_id,
        max_remote_backups=max_backups,
        extra_sync_paths=extra_paths,
    )
    print(f"\n[Init] Configuration saved to: {target_env}")

    creds_path = config.credentials_path
    if creds_path.exists():
        if drive_folder_id and _confirm(
            "Test Google Drive authentication now?",
            default=True,
            input_fn=input_fn,
        ):
            test_cfg = SyncConfig(
                instance_name=selected_instance,
                backup_dir=config.prism_instances_dir
                / selected_instance
                / ".minecraft"
                / "backups",
                drive_folder_id=drive_folder_id,
                max_remote_backups=max_backups,
                credentials_path=creds_path,
                token_path=config.token_path,
                env_path=target_env,
                log_path=config.log_path,
                prism_instances_dir=config.prism_instances_dir,
                extra_sync_paths=extra_paths,
            )
            storage = sync.create_storage_backend(test_cfg)
            remote_count = len(storage.list_backups())
            print(f"[Init] Google Drive connection OK! ({remote_count} backup(s) found in folder)")
    else:
        print(
            f"[Tip] Place your Google OAuth 'credentials.json' at '{creds_path}' "
            "before running 'gtnh backup push'."
        )

    instance_cfg = config.prism_instances_dir / selected_instance / "instance.cfg"
    if instance_cfg.is_file():
        if _confirm(
            f"Install Prism PostExitCommand hook for '{selected_instance}'?",
            default=True,
            input_fn=input_fn,
        ):
            include_extras_hook = _confirm(
                "Include GTNH extra files (--extras) in the automatic hook?",
                default=False,
                input_fn=input_fn,
            )
            cmd = "gtnh backup push --extras" if include_extras_hook else "gtnh backup push"
            prism.install_prism_hook(
                instance_name=selected_instance,
                instances_dir=config.prism_instances_dir,
                command_override=cmd,
            )
            print(f"[Init] Installed PostExitCommand: '{cmd}'")

        if _confirm(
            f"Install Prism PreLaunchCommand sync check hook for '{selected_instance}'?",
            default=False,
            input_fn=input_fn,
        ):
            prism.install_prelaunch_hook(
                instance_name=selected_instance,
                instances_dir=config.prism_instances_dir,
                command_override="gtnh backup check",
            )
            print("[Init] Installed PreLaunchCommand: 'gtnh backup check'")

    print("\n[Init] Setup complete! Try running: gtnh backup push --dry-run")
    return 0


def build_parser(config: SyncConfig | None = None) -> argparse.ArgumentParser:
    """Builds and returns the argparse CLI parser."""
    default_backup_dir = str(config.backup_dir) if config is not None else "<instance backups dir>"

    parser = argparse.ArgumentParser(
        prog="gtnh",
        description="GTNH Cloud Sync: Manage Prism Launcher Minecraft backups with Google Drive",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    subparsers = parser.add_subparsers(dest="subcommand", help="Available commands")

    # init wizard subcommand
    init_parser = subparsers.add_parser(
        "init",
        help="Interactive setup wizard for .env, Google Drive auth, and Prism hooks",
    )
    init_parser.set_defaults(func=handle_init)

    # backup subcommand
    backup_parser = subparsers.add_parser("backup", help="Manage backups")
    backup_sub = backup_parser.add_subparsers(dest="action", help="Backup action")

    push_parser = backup_sub.add_parser(
        "push",
        aliases=["start"],
        help="Upload the latest local backup to Drive",
    )
    push_parser.add_argument(
        "--instance",
        "-i",
        dest="instance_name",
        help="Target Prism Launcher instance name (overrides INSTANCE_NAME in .env)",
    )
    push_parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="Simulate sync and retention without uploading or deleting anything",
    )
    push_parser.add_argument(
        "--extras",
        dest="include_extras",
        action="store_true",
        help="Also package and sync extra GTNH data (journeymap, visualprospecting, options, etc.)",
    )
    push_parser.set_defaults(func=handle_backup_push)

    list_parser = backup_sub.add_parser("list", help="List remote backups in Drive")
    list_parser.add_argument(
        "--instance",
        "-i",
        dest="instance_name",
        help="Filter backups for a specific Prism Launcher instance",
    )
    list_parser.set_defaults(func=handle_backup_list)

    pull_parser = backup_sub.add_parser(
        "pull",
        help="Download a backup from Drive (for manual restoration)",
    )
    pull_parser.add_argument(
        "--instance",
        "-i",
        dest="instance_name",
        help="Target Prism Launcher instance name",
    )
    pull_parser.add_argument("--id", dest="file_id", help="Drive file ID to download")
    pull_parser.add_argument("--name", dest="file_name", help="Filename in Drive to download")
    pull_parser.add_argument(
        "--output-dir",
        "-o",
        dest="output_dir",
        help=f"Destination directory (defaults to instance backup dir: {default_backup_dir})",
    )
    pull_parser.set_defaults(func=handle_backup_pull)

    check_parser = backup_sub.add_parser(
        "check",
        help="Check if a newer backup exists on Drive (ideal for Prism PreLaunchCommand)",
    )
    check_parser.add_argument(
        "--instance",
        "-i",
        dest="instance_name",
        help="Target Prism Launcher instance name",
    )
    check_parser.add_argument(
        "--no-notify",
        dest="no_notify",
        action="store_true",
        help="Disable desktop notifications for this check",
    )
    check_parser.add_argument(
        "--strict",
        dest="strict",
        action="store_true",
        help="Exit with code 2 if a newer remote backup is detected",
    )
    check_parser.set_defaults(func=handle_backup_check)

    # prism subcommand
    prism_parser = subparsers.add_parser("prism", help="Prism Launcher integration")
    prism_sub = prism_parser.add_subparsers(dest="action", help="Prism actions")

    instances_parser = prism_sub.add_parser(
        "instances",
        help="List discovered Prism Launcher instances",
    )
    instances_parser.set_defaults(func=handle_prism_instances)

    hook_parser = prism_sub.add_parser(
        "install-hook",
        help="Configure automatic backup on Prism Launcher game exit (PostExitCommand)",
    )
    hook_parser.add_argument("--instance", "-i", dest="instance_name", help="Target instance name")
    hook_parser.add_argument(
        "--command",
        "-c",
        dest="command",
        help="Custom command (defaults to 'gtnh backup push')",
    )
    hook_parser.add_argument(
        "--extras",
        dest="include_extras",
        action="store_true",
        help="Include --extras in the installed PostExitCommand",
    )
    hook_parser.set_defaults(func=handle_prism_install_hook)

    uninstall_parser = prism_sub.add_parser(
        "uninstall-hook",
        help="Remove the automatic post-exit backup hook from Prism Launcher",
    )
    uninstall_parser.add_argument(
        "--instance",
        "-i",
        dest="instance_name",
        help="Target instance name",
    )
    uninstall_parser.set_defaults(func=handle_prism_uninstall_hook)

    prelaunch_parser = prism_sub.add_parser(
        "install-prelaunch-hook",
        help="Configure automatic cloud check before launching Minecraft (PreLaunchCommand)",
    )
    prelaunch_parser.add_argument(
        "--instance",
        "-i",
        dest="instance_name",
        help="Target instance name",
    )
    prelaunch_parser.add_argument(
        "--command",
        "-c",
        dest="command",
        help="Custom command (defaults to 'gtnh backup check')",
    )
    prelaunch_parser.set_defaults(func=handle_prism_install_prelaunch_hook)

    uninstall_prelaunch_parser = prism_sub.add_parser(
        "uninstall-prelaunch-hook",
        help="Remove the PreLaunchCommand hook from Prism Launcher",
    )
    uninstall_prelaunch_parser.add_argument(
        "--instance",
        "-i",
        dest="instance_name",
        help="Target instance name",
    )
    uninstall_prelaunch_parser.set_defaults(func=handle_prism_uninstall_prelaunch_hook)

    status_parser = prism_sub.add_parser(
        "status",
        help="Show current PreLaunchCommand and PostExitCommand status for an instance",
    )
    status_parser.add_argument(
        "--instance",
        "-i",
        dest="instance_name",
        help="Target instance name",
    )
    status_parser.set_defaults(func=handle_prism_status)

    # logs subcommand
    logs_parser = subparsers.add_parser("logs", help="View recent sync logs")
    logs_parser.add_argument(
        "-n",
        "--lines",
        type=int,
        default=50,
        help="Number of recent log lines to display (default: 50)",
    )
    logs_parser.add_argument(
        "--path",
        dest="show_path",
        action="store_true",
        help="Print the log file path and exit",
    )
    logs_parser.set_defaults(func=handle_logs)

    return parser


def cli_entrypoint(argv: Sequence[str] | None = None) -> int:
    """Main CLI entrypoint function."""
    try:
        config = load_config()
    except ConfigurationError as exc:
        print(f"[Error] {exc}")
        return 1

    setup_logging(log_path=config.log_path)

    parser = build_parser(config)
    args = parser.parse_args(argv)

    if not hasattr(args, "func"):
        parser.print_help()
        return 1

    try:
        return int(args.func(args, config))
    except (ConfigurationError, AuthenticationError, ChecksumMismatchError, StorageError) as exc:
        logger.error("[Error] %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(cli_entrypoint())
