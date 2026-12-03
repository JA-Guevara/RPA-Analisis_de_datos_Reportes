from __future__ import annotations

import logging
import os
from datetime import datetime
from logging.handlers import RotatingFileHandler, TimedRotatingFileHandler
from pathlib import Path

from itacamba_reportes.core.settings import EnvConfig

_configured = False


def _daily_log_namer(default_name: str) -> str:
    path = Path(default_name)
    parts = path.name.split(".")
    if len(parts) >= 3 and len(parts[-1]) == 10:
        return str(path.with_name(f"ejecucion_{parts[-1]}.log"))
    return default_name


def _close_owned_handlers(logger_obj: logging.Logger) -> None:
    for h in list(logger_obj.handlers):
        logger_obj.removeHandler(h)
        if isinstance(h, logging.FileHandler):
            try:
                h.close()
            except Exception:
                pass


def reconfigure_logging(log_dir: Path | None = None, level: int = logging.INFO) -> logging.Logger:
    global _configured
    if log_dir is not None:
        EnvConfig.LOG_PATH = Path(log_dir)
    _close_owned_handlers(logging.getLogger("itacamba_reportes"))
    _close_owned_handlers(logging.getLogger("alembic"))
    _close_owned_handlers(logging.getLogger())
    _configured = False
    return setup_logging(level=level)


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    global _configured
    root_logger = logging.getLogger()
    app_logger = logging.getLogger("itacamba_reportes")

    if _configured:
        return app_logger

    log_dir = EnvConfig.LOG_PATH
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        print(f"[AVISO] No se pudo crear directorio de logs {log_dir}: {exc}")

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    handlers: list[logging.Handler] = []

    # Handler 1: Consola
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.setLevel(level)
    handlers.append(console_handler)

    # Handler 2 y 3: Archivo rotativo por tamaño + rotación diaria automática a medianoche
    file_handlers: list[logging.Handler] = []
    if not os.environ.get("ITACAMBA_DISABLE_FILE_LOGS"):
        try:
            main_log_file = log_dir / "itacamba_reportes.log"
            file_handler = RotatingFileHandler(
                str(main_log_file),
                maxBytes=10 * 1024 * 1024,
                backupCount=5,
                encoding="utf-8",
            )
            file_handler.setFormatter(formatter)
            file_handler.setLevel(level)
            handlers.append(file_handler)
            file_handlers.append(file_handler)

            daily_base_file = log_dir / f"ejecucion_{datetime.now().strftime('%Y-%m-%d')}.log"
            daily_handler = TimedRotatingFileHandler(
                str(log_dir / "ejecucion.log"),
                when="midnight",
                interval=1,
                backupCount=30,
                encoding="utf-8",
            )
            daily_handler.suffix = "%Y-%m-%d"
            daily_handler.namer = _daily_log_namer
            daily_handler.setFormatter(formatter)
            daily_handler.setLevel(level)
            handlers.append(daily_handler)
            file_handlers.append(daily_handler)
            _ = daily_base_file
        except Exception as exc:
            print(f"[AVISO] No se pudieron inicializar archivos de log en {log_dir}: {exc}")

    # Configurar app logger
    app_logger.setLevel(level)
    app_logger.handlers.clear()
    for h in handlers:
        app_logger.addHandler(h)
    app_logger.propagate = False

    # Configurar alembic logger para guardar migraciones en los archivos de log
    alembic_logger = logging.getLogger("alembic")
    for fh in file_handlers:
        alembic_logger.addHandler(fh)

    # Configurar root logger
    root_logger.setLevel(level)
    root_logger.handlers.clear()
    for h in handlers:
        root_logger.addHandler(h)

    _configured = True
    return app_logger
