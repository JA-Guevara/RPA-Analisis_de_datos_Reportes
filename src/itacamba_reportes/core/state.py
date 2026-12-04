from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import uuid
from pathlib import Path
from typing import Any

from itacamba_reportes.core.settings import EnvConfig, STATE_PATH

logger = logging.getLogger(__name__)
_STATE_LOCK = threading.Lock()


def _current_db_fingerprint() -> str:
    raw = "|".join([
        str(EnvConfig.DB_SERVER or ""),
        str(EnvConfig.DB_NAME or ""),
        str(bool(EnvConfig.DATABASE_URL)),
    ])
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]


def compute_file_signature(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    stat = path.stat()
    try:
        with open(path, "rb") as f:
            head = f.read(1024 * 1024)
            if stat.st_size > 1024 * 1024:
                f.seek(max(0, stat.st_size - 1024 * 1024))
                tail = f.read(1024 * 1024)
            else:
                tail = b""
        quick_hash = hashlib.md5(head + tail).hexdigest()
    except Exception:
        quick_hash = ""

    return {
        "path": str(path),
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "hash": quick_hash,
        "db": _current_db_fingerprint(),
    }


def cached_table_rows_if_unchanged(
    key: str,
    file_path: Path | None,
    table_name: str,
    engine_obj: Any,
    force: bool = False,
) -> int | None:
    counts = cached_tables_if_unchanged(key, file_path, (table_name,), engine_obj, force=force)
    if counts is None:
        return None
    return counts.get(table_name)


def cached_tables_if_unchanged(
    key: str,
    file_path: Path | None,
    table_names: tuple[str, ...] | list[str],
    engine_obj: Any,
    force: bool = False,
) -> dict[str, int] | None:
    if force or file_path is None or not table_names or has_file_changed(key, file_path):
        return None
    from sqlalchemy import text

    counts: dict[str, int] = {}
    try:
        with engine_obj.connect() as conn:
            for tbl in table_names:
                cnt = conn.execute(text(f"SELECT COUNT(*) FROM [{tbl}]")).scalar() or 0
                if int(cnt) <= 0:
                    return None
                counts[tbl] = int(cnt)
        return counts
    except Exception:
        return None


def load_pipeline_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {}
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as exc:
        logger.warning("No se pudo leer pipeline_state.json: %s", exc)
        return {}


def save_pipeline_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = STATE_PATH.with_name(f".~{uuid.uuid4().hex[:8]}_{STATE_PATH.name}")
    try:
        with _STATE_LOCK:
            tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
            os.replace(tmp_path, STATE_PATH)
    except Exception as exc:
        logger.warning("No se pudo guardar pipeline_state.json: %s", exc)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass


def has_file_changed(key: str, file_path: Path) -> bool:
    if not file_path.exists():
        return True
    with _STATE_LOCK:
        state = load_pipeline_state()
    stored_sig = state.get("files", {}).get(key)
    if not stored_sig:
        return True
    current_sig = compute_file_signature(file_path)
    return current_sig != stored_sig


def save_file_signature(key: str, file_path: Path) -> None:
    if not file_path.exists():
        return
    sig = compute_file_signature(file_path)
    with _STATE_LOCK:
        state = load_pipeline_state()
        if "files" not in state:
            state["files"] = {}
        state["files"][key] = sig
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = STATE_PATH.with_name(f".~{uuid.uuid4().hex[:8]}_{STATE_PATH.name}")
        try:
            tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
            os.replace(tmp_path, STATE_PATH)
        except Exception as exc:
            logger.warning("No se pudo guardar pipeline_state.json: %s", exc)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except Exception as exc:
                    logger.debug("No se pudo limpiar archivo temporal '%s': %s", tmp_path.name, exc)


def clear_pipeline_state() -> None:
    if STATE_PATH.exists():
        try:
            STATE_PATH.unlink()
            logger.info("Estado de pipeline_state.json reseteado exitosamente.")
        except Exception as exc:
            logger.warning("No se pudo eliminar pipeline_state.json: %s", exc)

