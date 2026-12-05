"""Logging configuration with rotating file handler and console output."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from gtnh_sync.config import get_xdg_state_dir

LOGGER_NAME = "gtnh_sync"
LOG_MAX_BYTES = 2 * 1024 * 1024  # 2 MB
LOG_BACKUP_COUNT = 3


def setup_logging(
    log_path: Path | None = None,
    console_level: int = logging.INFO,
    file_level: int = logging.DEBUG,
) -> logging.Logger:
    """Configures and returns the package logger with rotating file and console handlers."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    # Clear existing handlers to avoid duplicates when called multiple times
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(console_level)
    console_handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(console_handler)

    target_log_path = log_path if log_path is not None else get_xdg_state_dir() / "sync.log"
    try:
        target_log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            target_log_path,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setLevel(file_level)
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        logger.addHandler(file_handler)
    except OSError as exc:
        logger.warning("Could not initialize log file at %s: %s", target_log_path, exc)

    return logger


def get_logger(name: str = LOGGER_NAME) -> logging.Logger:
    """Returns a child logger under the gtnh_sync namespace."""
    return logging.getLogger(name)
