from __future__ import annotations

from contextlib import contextmanager
import ctypes
import logging
import sys
import threading
from typing import Iterator

logger = logging.getLogger(__name__)

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

_POWER_LOCK = threading.Lock()
_SYSTEM_REFS = 0
_DISPLAY_REFS = 0


def _apply_execution_state(system_active: bool, display_active: bool) -> bool:
    if sys.platform != "win32":
        return False
    flags = ES_CONTINUOUS
    if system_active:
        flags |= ES_SYSTEM_REQUIRED
    if display_active:
        flags |= ES_DISPLAY_REQUIRED
    try:
        res = ctypes.windll.kernel32.SetThreadExecutionState(flags)
        return bool(res)
    except Exception as exc:
        logger.debug("No se pudo actualizar SetThreadExecutionState(0x%X): %s", flags, exc)
        return False


@contextmanager
def prevent_windows_sleep(keep_display: bool = False) -> Iterator[None]:
    global _SYSTEM_REFS, _DISPLAY_REFS
    with _POWER_LOCK:
        _SYSTEM_REFS += 1
        if keep_display:
            _DISPLAY_REFS += 1
        _apply_execution_state(_SYSTEM_REFS > 0, _DISPLAY_REFS > 0)
    try:
        yield
    finally:
        with _POWER_LOCK:
            _SYSTEM_REFS = max(0, _SYSTEM_REFS - 1)
            if keep_display:
                _DISPLAY_REFS = max(0, _DISPLAY_REFS - 1)
            _apply_execution_state(_SYSTEM_REFS > 0, _DISPLAY_REFS > 0)
