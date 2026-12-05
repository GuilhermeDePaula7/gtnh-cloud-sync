# 🚀 GTNH Cloud Sync

[![CI](https://github.com/GuilhermeDePaula7/gtnh-cloud-sync/actions/workflows/ci.yml/badge.svg)](https://github.com/GuilhermeDePaula7/gtnh-cloud-sync/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.10+-blue?style=for-the-badge&logo=python&logoColor=white)
![Google Drive](https://img.shields.io/badge/Google_Drive-API-1FA463?style=for-the-badge&logo=google-drive&logoColor=white)
![Linux](https://img.shields.io/badge/Linux-Arch%20%2F%20CachyOS-1793d1?style=for-the-badge&logo=arch-linux&logoColor=white)

A lightweight, automated Command Line Interface (CLI) tool designed to securely back up local Prism Launcher Minecraft instances (specifically **GregTech: New Horizons**) directly to Google Drive.

Built for Linux environments, it follows XDG Base Directory conventions and supports multiple instances, GTNH extra data bundling, multi-PC pre-launch sync checks, dry-run simulation, Rich terminal tables/progress bars, rotating logs, and native desktop notifications.

---

## ✨ Features

* **🔍 Automated Discovery:** Scans the Prism Launcher directory for the most recently modified `.zip` backup (`mtime`).
* **🏷️ Sortable Naming:** Formats uploaded backups as `YYYY-MM-DD_HH-MM-SS-InstanceName.zip` to avoid same-day collisions and keep backups chronologically sorted.
* **🧩 Multi-Instance Support:** Target any Prism instance with `--instance` (`-i`), with isolated per-instance duplicate checks and retention policies.
* **🗺️ GTNH Extra Data Sync (`--extras`):** Optionally packages `journeymap/`, `visualprospecting/`, `TCNodeTracker`, `options.txt`, and `optionsof.txt` into deterministic `.zip` bundles so unchanged extras are never re-uploaded.
* **💻 Multi-PC Pre-Launch Check (`gtnh backup check`):** Detects if a newer backup exists on Google Drive before launching Minecraft (via Prism `PreLaunchCommand`) and triggers a desktop alert.
* **🧪 Dry-Run Simulation (`--dry-run`):** Preview exactly what would be uploaded or pruned by retention without modifying anything.
* **🧙 Interactive Setup Wizard (`gtnh init`):** Detects Prism instances, generates `~/.config/gtnh-cloud-sync/.env`, tests Google Drive authentication, and configures Prism hooks interactively.
* **📊 Rich Terminal UX:** Formatted tables for `backup list` / `prism instances` and live transfer progress bars (MB/s + ETA) for uploads and downloads.
* **⚡ Duplicate Detection & 🛡️ Atomic Verified Downloads:** MD5 deduplication on upload; atomic `.part` download + MD5 verification on `pull` (leaving world restoration safely manual).
* **🔁 Resilient API Calls:** Automatic exponential-backoff retries on transient network/API errors, plus desktop alerts on failures.
* **📁 XDG Standard Paths & Rotating Logs:** Stores config/tokens in `~/.config/gtnh-cloud-sync/` (with local fallback) and rotating logs in `~/.local/state/gtnh-cloud-sync/sync.log`.

---

## 🛠️ Installation & Setup

### 1. Clone and install
Using `pipx` (recommended for global CLI usage):
```bash
git clone https://github.com/GuilhermeDePaula7/gtnh-cloud-sync.git
cd gtnh-cloud-sync
pipx install .
```
Or in editable mode inside a virtual environment for development:
```bash
python -m venv venv
source venv/bin/activate
pip install -e ".[dev]"
```

### 2. Configure Google Drive API
1. Go to the Google Cloud Console, create a project, and enable the **Google Drive API**.
2. Configure **OAuth consent screen** (External) and add your email as a **Test User**.
3. Go to **Credentials > Create Credentials > OAuth client ID > Desktop app**.
4. Download the JSON file, rename it to `credentials.json`, and place it in `~/.config/gtnh-cloud-sync/credentials.json` (or in the project root).

### 3. Run the Interactive Setup Wizard
```bash
gtnh init
```
This detects your Prism Launcher instances, writes `~/.config/gtnh-cloud-sync/.env`, tests your Google Drive connection, and offers to install Prism hooks automatically.

---

## ⚙️ Configuration & XDG Paths

| File | Default Location | Fallback |
| --- | --- | --- |
| `.env` | `~/.config/gtnh-cloud-sync/.env` | `./.env` |
| `credentials.json` | `~/.config/gtnh-cloud-sync/credentials.json` | `./credentials.json` |
| `token.json` | `~/.config/gtnh-cloud-sync/token.json` | `./token.json` |
| `sync.log` | `~/.local/state/gtnh-cloud-sync/sync.log` | — |

Environment variables supported in `.env` (see `.env.example`):
* `INSTANCE_NAME`: Default Prism Launcher instance folder name.
* `DRIVE_FOLDER_ID`: Target Google Drive folder ID (**required**).
* `MAX_REMOTE_BACKUPS`: Maximum number of backups to keep per instance (`0` = unlimited, default: `10`).
* `EXTRA_SYNC_PATHS`: Comma-separated list of files/directories inside `.minecraft/` bundled with `--extras` (default: `journeymap,visualprospecting,TCNodeTracker,options.txt,optionsof.txt`).
* `PRISM_INSTANCES_DIR` *(optional)*: Custom Prism Launcher instances root directory.
* `BACKUP_DIR` *(optional)*: Custom backup directory override.

---

## 💻 Usage

```bash
# Interactive setup wizard
gtnh init

# Upload the latest backup to Google Drive (with duplicate check & per-instance retention)
gtnh backup push
# (alias: gtnh backup start)

# Simulate push & retention without uploading or deleting anything
gtnh backup push --dry-run

# Also package & sync extra GTNH data (journeymap, visualprospecting, TCNodeTracker, options.txt)
gtnh backup push --extras

# Target a specific Prism Launcher instance
gtnh backup push --instance "My Other Pack" --extras

# Check if a newer backup exists on Drive (ideal for playing across desktop + laptop)
gtnh backup check
gtnh backup check --instance "GTNH 2.9-Beta2"
gtnh backup check --strict              # Exits with code 2 if remote backup is newer

# List all backups in Google Drive (or filter by instance)
gtnh backup list
gtnh backup list --instance "GTNH 2.9-Beta2"

# Download a backup (atomic + MD5 verified, for manual restoration)
gtnh backup pull
gtnh backup pull --instance "GTNH 2.9-Beta2" -o ~/Downloads
gtnh backup pull --id "<DRIVE_FILE_ID>"
gtnh backup pull --name "2026-11-10_15-30-00-GTNH-2.9-Beta2.zip"

# Prism Launcher integration
gtnh prism instances
gtnh prism status
gtnh prism install-hook                  # Auto-upload on game exit (PostExitCommand)
gtnh prism install-hook --extras         # Auto-upload world + GTNH extras on exit
gtnh prism uninstall-hook
gtnh prism install-prelaunch-hook        # Auto-check Drive before launching (PreLaunchCommand)
gtnh prism uninstall-prelaunch-hook

# Inspect recent sync logs
gtnh logs -n 50
gtnh logs --path
```

---

## 🎮 Prism Launcher Auto-Sync Hooks

* **On Exit (`PostExitCommand`):** `gtnh prism install-hook` configures `PostExitCommand=gtnh backup push` and `OverrideCommands=true` in `instance.cfg`.
* **Before Launch (`PreLaunchCommand`):** `gtnh prism install-prelaunch-hook` configures `PreLaunchCommand=gtnh backup check` so you receive a desktop alert if another PC uploaded a newer backup before you start playing.

---

## 🧱 Project Structure

```text
src/gtnh_sync/
├── cli.py             # CLI commands, subparsers, and interactive 'gtnh init' wizard
├── config.py          # XDG config resolution, SyncConfig dataclass, and validation
├── logging_config.py  # Rotating file logger (~/.local/state/gtnh-cloud-sync/sync.log)
├── prism.py           # Prism Launcher discovery & PreLaunch/PostExit hook management
├── storage.py         # StorageBackend abstraction & GoogleDriveStorage (retries, atomic MD5 pull)
├── sync.py            # Sync workflow, per-instance retention, extras bundler, and remote check
└── ui.py              # Rich tables & progress bars with clean stdlib fallback
```

---

## 🧪 Running Tests & Linting

```bash
pytest -v
ruff check .
```
