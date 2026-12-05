"""Terminal UI helpers with Rich support and a clean stdlib fallback."""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from gtnh_sync.storage import ProgressCallback

try:
    from rich.console import Console
    from rich.progress import (
        BarColumn,
        DownloadColumn,
        Progress,
        TextColumn,
        TimeRemainingColumn,
        TransferSpeedColumn,
    )
    from rich.table import Table

    HAS_RICH = True
except ImportError:  # pragma: no cover - fallback when rich is not installed
    HAS_RICH = False


def format_size(bytes_num: int | float | str | None) -> str:
    """Formats a byte count into a human-readable string."""
    if bytes_num is None:
        return "Unknown size"
    try:
        size = float(bytes_num)
    except (ValueError, TypeError):
        return "Unknown size"

    for unit in ["B", "KB", "MB", "GB"]:
        if size < 1024.0:
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def render_table(title: str, columns: list[str], rows: list[list[str]]) -> None:
    """Renders a formatted table using Rich if available, otherwise plain aligned text."""
    if HAS_RICH:
        console = Console()
        table = Table(title=title, show_lines=False)
        for col in columns:
            table.add_column(col)
        for row in rows:
            table.add_row(*row)
        console.print(table)
        return

    print(f"\n{title}\n")
    widths = [len(col) for col in columns]
    for row in rows:
        for idx, cell in enumerate(row):
            widths[idx] = max(widths[idx], len(cell))

    header = "  ".join(col.ljust(widths[idx]) for idx, col in enumerate(columns))
    print(header)
    print("-" * len(header))
    for row in rows:
        print("  ".join(cell.ljust(widths[idx]) for idx, cell in enumerate(row)))


@contextmanager
def transfer_progress(
    description: str,
    total_bytes: int | None = None,
) -> Iterator[ProgressCallback]:
    """Context manager yielding a ProgressCallback for uploads/downloads."""
    if HAS_RICH:
        progress = Progress(
            TextColumn("[bold blue]{task.description}"),
            BarColumn(),
            "[progress.percentage]{task.percentage:>3.0f}%",
            DownloadColumn(),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
        )
        with progress:
            task_id = progress.add_task(description, total=total_bytes or 100)

            def _update_rich(current: int, total: int | None) -> None:
                kwargs: dict[str, Any] = {"completed": current}
                if total is not None and total > 0:
                    kwargs["total"] = total
                progress.update(task_id, **kwargs)

            yield _update_rich
        return

    start_time = time.monotonic()
    last_pct = {"value": -1}

    def _update_plain(current: int, total: int | None) -> None:
        effective_total = total if total and total > 0 else (total_bytes or 0)
        if effective_total > 0:
            pct = min(100, int((current / effective_total) * 100))
            if pct == last_pct["value"] and pct < 100:
                return
            last_pct["value"] = pct
            elapsed = max(time.monotonic() - start_time, 0.001)
            speed = current / elapsed
            eta = int((effective_total - current) / speed) if speed > 0 else 0
            filled = int(20 * pct / 100)
            bar = "#" * filled + "-" * (20 - filled)
            sys.stdout.write(
                f"\r{description} [{bar}] {pct:3d}% "
                f"({format_size(current)}/{format_size(effective_total)}, "
                f"{format_size(speed)}/s, ETA {eta}s)"
            )
            if pct >= 100:
                sys.stdout.write("\n")
            sys.stdout.flush()

    yield _update_plain
