"""Core backup synchronization workflow, multi-instance filtering, extras packaging, and checks."""

from __future__ import annotations

import os
import subprocess
import tempfile
import zipfile
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from gtnh_sync.config import ConfigurationError, SyncConfig, load_config
from gtnh_sync.logging_config import get_logger
from gtnh_sync.storage import (
    AuthenticationError,
    GoogleDriveStorage,
    ProgressCallback,
    RemoteBackup,
    StorageBackend,
    compute_md5,
)

logger = get_logger(__name__)

DETERMINISTIC_ZIP_TIMESTAMP = (2020, 1, 1, 0, 0, 0)
ProgressFactory = Callable[[str, int | None], AbstractContextManager[ProgressCallback]]


@dataclass(frozen=True)
class SyncCheckResult:
    """Result of comparing local and remote backup states for an instance."""

    status: str  # "up_to_date" | "remote_newer" | "local_unsynced" | "no_remote" | "no_local"
    instance_name: str
    local_backup: Path | None = None
    remote_backup: RemoteBackup | None = None
    message: str = ""


def sanitize_instance_name(instance_name: str) -> str:
    """Normalizes an instance name for use inside backup filenames."""
    return instance_name.strip().replace(" ", "-")


def get_latest_backup(directory: str | Path) -> Path | None:
    """Finds the most recently modified .zip file in the backup directory."""
    target_dir = Path(directory)
    if not target_dir.is_dir():
        logger.warning("Backup directory does not exist: %s", target_dir)
        return None

    zip_files = [path for path in target_dir.glob("*.zip") if path.is_file()]
    if not zip_files:
        logger.warning("No backups found in directory: %s", target_dir)
        return None

    return max(zip_files, key=lambda path: os.path.getmtime(path))


def generate_new_name(
    instance_name: str,
    now: datetime | None = None,
    *,
    suffix: str = "",
) -> str:
    """Generates a sortable filename: YYYY-MM-DD_HH-MM-SS-InstanceName[suffix].zip."""
    current_time = now if now is not None else datetime.now()
    timestamp = current_time.strftime("%Y-%m-%d_%H-%M-%S")
    clean_name = sanitize_instance_name(instance_name)
    return f"{timestamp}-{clean_name}{suffix}.zip"


def filter_backups_for_instance(
    backups: Sequence[RemoteBackup],
    instance_name: str,
    *,
    only_extras: bool = False,
    include_extras: bool = False,
) -> list[RemoteBackup]:
    """Filters remote backups belonging to a specific instance (world and/or extras)."""
    clean_name = sanitize_instance_name(instance_name)
    world_suffix = f"-{clean_name}.zip"
    extras_suffix = f"-{clean_name}-extras.zip"

    matched: list[RemoteBackup] = []
    for backup in backups:
        is_extras = backup.name.endswith(extras_suffix)
        is_world = backup.name.endswith(world_suffix)
        if only_extras:
            if is_extras:
                matched.append(backup)
        elif include_extras:
            if is_world or is_extras:
                matched.append(backup)
        elif is_world:
            matched.append(backup)
    return matched


def find_existing_backup(
    storage: StorageBackend,
    file_path: str | Path,
    *,
    remote_files: Sequence[RemoteBackup] | None = None,
) -> RemoteBackup | None:
    """Checks if a file with the exact same MD5 checksum already exists remotely."""
    local_md5 = compute_md5(file_path)
    candidates = remote_files if remote_files is not None else storage.list_backups()
    for remote in candidates:
        if remote.md5_checksum == local_md5:
            return remote
    return None


def package_extra_data(
    minecraft_dir: Path,
    extra_paths: Sequence[str],
    output_zip: Path,
) -> tuple[Path | None, list[str]]:
    """Packages existing extra GTNH files/directories into a deterministic zip archive.

    Uses sorted entry order and a fixed ZIP timestamp so identical file contents
    produce the same MD5 checksum across runs, enabling duplicate detection.
    """
    if not minecraft_dir.is_dir():
        return None, []

    entries: list[tuple[Path, str]] = []
    included_roots: list[str] = []

    for rel_item in extra_paths:
        target = minecraft_dir / rel_item
        if not target.exists():
            continue
        included_roots.append(rel_item)
        if target.is_file():
            entries.append((target, target.relative_to(minecraft_dir).as_posix()))
        elif target.is_dir():
            for child in sorted(target.rglob("*")):
                if child.is_file():
                    entries.append((child, child.relative_to(minecraft_dir).as_posix()))

    if not entries:
        return None, []

    entries.sort(key=lambda pair: pair[1])
    output_zip.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path, arcname in entries:
            zip_info = zipfile.ZipInfo(filename=arcname, date_time=DETERMINISTIC_ZIP_TIMESTAMP)
            zip_info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zip_info, file_path.read_bytes())

    return output_zip, included_roots


def notify_desktop(title: str, message: str, urgency: str = "normal") -> None:
    """Sends a native desktop notification via libnotify (notify-send)."""
    try:
        subprocess.run(
            [
                "notify-send",
                "-t",
                "5000",
                "-u",
                urgency,
                "-a",
                "GTNH Cloud Sync",
                title,
                message,
            ],
            check=False,
        )
    except Exception as exc:
        logger.warning("Error sending notification: %s", exc)


def enforce_retention_policy(
    storage: StorageBackend,
    max_backups: int,
    *,
    instance_name: str | None = None,
    only_extras: bool = False,
    dry_run: bool = False,
) -> list[RemoteBackup]:
    """Ensures at most max_backups remain remotely for the target instance; deletes older ones."""
    if max_backups <= 0:
        return []

    remote_files = storage.list_backups()
    if instance_name is not None:
        remote_files = filter_backups_for_instance(
            remote_files,
            instance_name,
            only_extras=only_extras,
        )

    if len(remote_files) <= max_backups:
        return []

    files_to_delete = remote_files[max_backups:]
    label = "extras" if only_extras else "world"

    if dry_run:
        logger.info(
            "[Dry-Run] Retention (%s): would delete %d old backup(s) (limit: %d):",
            label,
            len(files_to_delete),
            max_backups,
        )
        for item in files_to_delete:
            logger.info("[Dry-Run]   - Would delete: %s (ID: %s)", item.name, item.id)
        return list(files_to_delete)

    deleted: list[RemoteBackup] = []
    logger.info(
        "[Retention] Found %d %s backups (limit: %d). Cleaning up %d old backup(s)...",
        len(remote_files),
        label,
        max_backups,
        len(files_to_delete),
    )
    for item in files_to_delete:
        try:
            storage.delete_backup(item.id)
            deleted.append(item)
            logger.info("[Retention] Deleted old backup: %s (ID: %s)", item.name, item.id)
        except Exception as exc:
            logger.error(
                "[Retention] Error deleting old backup %s (%s): %s",
                item.name,
                item.id,
                exc,
            )

    return deleted


def create_storage_backend(config: SyncConfig) -> StorageBackend:
    """Creates the configured cloud storage backend after validating config."""
    folder_id = config.validate_drive_folder()
    return GoogleDriveStorage.from_credentials(
        folder_id=folder_id,
        token_path=config.token_path,
        creds_path=config.credentials_path,
    )


def _parse_iso_timestamp(timestamp_str: str | None) -> datetime | None:
    """Parses an RFC 3339 / ISO 8601 timestamp string into an aware UTC datetime."""
    if not timestamp_str:
        return None
    try:
        parsed = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def check_remote_status(
    config: SyncConfig,
    storage: StorageBackend | None = None,
    *,
    notify: bool = True,
) -> SyncCheckResult:
    """Compares local and remote backups for an instance (useful for multi-PC PreLaunch hooks)."""
    backend = storage if storage is not None else create_storage_backend(config)
    all_remote = backend.list_backups()
    instance_remote = filter_backups_for_instance(all_remote, config.instance_name)
    latest_remote = instance_remote[0] if instance_remote else None
    latest_local = get_latest_backup(config.backup_dir)

    if latest_remote is None:
        return SyncCheckResult(
            status="no_remote",
            instance_name=config.instance_name,
            local_backup=latest_local,
            remote_backup=None,
            message=f"No remote backups found on Drive for '{config.instance_name}'.",
        )

    if latest_local is None:
        msg = (
            f"No local backup found, but remote backup '{latest_remote.name}' exists on Drive. "
            "Consider running 'gtnh backup pull'."
        )
        if notify:
            notify_desktop("Remote Backup Available", msg, urgency="normal")
        return SyncCheckResult(
            status="no_local",
            instance_name=config.instance_name,
            local_backup=None,
            remote_backup=latest_remote,
            message=msg,
        )

    local_md5 = compute_md5(latest_local)
    if latest_remote.md5_checksum and latest_remote.md5_checksum == local_md5:
        return SyncCheckResult(
            status="up_to_date",
            instance_name=config.instance_name,
            local_backup=latest_local,
            remote_backup=latest_remote,
            message=f"Local backup is up to date with Google Drive ({latest_remote.name}).",
        )

    remote_time = _parse_iso_timestamp(latest_remote.created_time)
    local_time = datetime.fromtimestamp(os.path.getmtime(latest_local), tz=timezone.utc)

    if remote_time is not None and remote_time > local_time:
        msg = (
            f"A newer backup exists on Google Drive for '{config.instance_name}': "
            f"{latest_remote.name} (uploaded {latest_remote.created_time}). "
            "Run 'gtnh backup pull' before playing!"
        )
        if notify:
            notify_desktop("Newer Cloud Backup Available!", msg, urgency="critical")
        return SyncCheckResult(
            status="remote_newer",
            instance_name=config.instance_name,
            local_backup=latest_local,
            remote_backup=latest_remote,
            message=msg,
        )

    return SyncCheckResult(
        status="local_unsynced",
        instance_name=config.instance_name,
        local_backup=latest_local,
        remote_backup=latest_remote,
        message=(
            f"Local backup '{latest_local.name}' has changes not yet uploaded to Google Drive."
        ),
    )


def _upload_with_progress(
    backend: StorageBackend,
    local_path: Path,
    remote_name: str,
    progress_factory: ProgressFactory | None,
) -> str:
    """Uploads a file using the optional Rich/plain progress context manager."""
    if progress_factory is None:
        return backend.upload_backup(local_path, remote_name)
    total_size = local_path.stat().st_size if local_path.exists() else None
    with progress_factory(f"Uploading {remote_name}", total_size) as on_progress:
        return backend.upload_backup(local_path, remote_name, on_progress=on_progress)


def _sync_extras_bundle(
    cfg: SyncConfig,
    backend: StorageBackend,
    *,
    dry_run: bool,
    progress_factory: ProgressFactory | None,
) -> None:
    """Packages and syncs extra GTNH files (journeymap, visualprospecting, options, etc.)."""
    with tempfile.TemporaryDirectory(prefix="gtnh_extras_") as tmp_dir:
        extras_name = generate_new_name(instance_name=cfg.instance_name, suffix="-extras")
        bundle_path = Path(tmp_dir) / extras_name
        packaged, included = package_extra_data(
            cfg.minecraft_dir,
            cfg.extra_sync_paths,
            bundle_path,
        )

        if packaged is None:
            logger.info(
                "[Extras] No extra GTNH files found in %s (checked: %s).",
                cfg.minecraft_dir,
                ", ".join(cfg.extra_sync_paths),
            )
            return

        logger.info("[Extras] Packaged %d item(s): %s", len(included), ", ".join(included))
        existing_extras = filter_backups_for_instance(
            backend.list_backups(),
            cfg.instance_name,
            only_extras=True,
        )
        duplicate = find_existing_backup(backend, packaged, remote_files=existing_extras)

        if duplicate:
            logger.info(
                "[Extras] Skipping upload: extras bundle already synced as '%s' (ID: %s).",
                duplicate.name,
                duplicate.id,
            )
        elif dry_run:
            logger.info(
                "[Dry-Run] Would upload extras bundle '%s' (%d bytes).",
                extras_name,
                packaged.stat().st_size,
            )
        else:
            _upload_with_progress(backend, packaged, extras_name, progress_factory)

        enforce_retention_policy(
            backend,
            cfg.max_remote_backups,
            instance_name=cfg.instance_name,
            only_extras=True,
            dry_run=dry_run,
        )


def run_backup_push(
    config: SyncConfig | None = None,
    storage: StorageBackend | None = None,
    *,
    dry_run: bool = False,
    include_extras: bool = False,
    progress_factory: ProgressFactory | None = None,
) -> bool:
    """Main entry point for the backup synchronization workflow."""
    cfg = config if config is not None else load_config()

    try:
        logger.info("Starting local scan in %s...", cfg.backup_dir)
        latest_zip = get_latest_backup(cfg.backup_dir)

        if not latest_zip:
            if not dry_run:
                notify_desktop(
                    "Backup Failed",
                    "No .zip file found in the instance folder.",
                    urgency="critical",
                )
            return False

        new_filename = generate_new_name(instance_name=cfg.instance_name)
        logger.info("-> Latest local backup found: %s", latest_zip.name)

        backend = storage if storage is not None else create_storage_backend(cfg)

        instance_remote = filter_backups_for_instance(backend.list_backups(), cfg.instance_name)
        existing_file = find_existing_backup(backend, latest_zip, remote_files=instance_remote)

        if existing_file:
            logger.info(
                "[Cloud] Skipping upload: backup already exists remotely as '%s' (ID: %s).",
                existing_file.name,
                existing_file.id,
            )
            enforce_retention_policy(
                backend,
                cfg.max_remote_backups,
                instance_name=cfg.instance_name,
                dry_run=dry_run,
            )
            if include_extras:
                _sync_extras_bundle(
                    cfg, backend, dry_run=dry_run, progress_factory=progress_factory
                )
            if not dry_run:
                notify_desktop(
                    "Backup Already Synced",
                    f"Latest backup is already on Google Drive ({existing_file.name}).",
                )
            return True

        if dry_run:
            logger.info(
                "[Dry-Run] Would upload '%s' as '%s' (%d bytes).",
                latest_zip.name,
                new_filename,
                latest_zip.stat().st_size,
            )
            enforce_retention_policy(
                backend,
                cfg.max_remote_backups,
                instance_name=cfg.instance_name,
                dry_run=True,
            )
            if include_extras:
                _sync_extras_bundle(cfg, backend, dry_run=True, progress_factory=None)
            logger.info("[Dry-Run] No changes were made.")
            return True

        _upload_with_progress(backend, latest_zip, new_filename, progress_factory)
        enforce_retention_policy(
            backend,
            cfg.max_remote_backups,
            instance_name=cfg.instance_name,
        )

        if include_extras:
            _sync_extras_bundle(cfg, backend, dry_run=False, progress_factory=progress_factory)

        notify_desktop(
            "Backup Completed!",
            f"File {new_filename} successfully uploaded to Google Drive.",
        )
        logger.info("Process completed successfully!")
        return True

    except (ConfigurationError, AuthenticationError) as exc:
        logger.error("[Error] %s", exc)
        if not dry_run:
            notify_desktop("Backup Failed", str(exc), urgency="critical")
        return False
    except Exception as exc:
        logger.exception("[Error] Unexpected failure during backup sync: %s", exc)
        if not dry_run:
            notify_desktop(
                "Backup Failed",
                f"Sync error: {exc}. Check logs with 'gtnh logs'.",
                urgency="critical",
            )
        return False
