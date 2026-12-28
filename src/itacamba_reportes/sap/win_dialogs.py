from __future__ import annotations

import logging
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_SECURITY_TITLES = ("seguridad sap gui", "sap gui security")
_OVERWRITE_TITLES = ("confirmar guardar como", "confirm save as")
_REMEMBER_TOKENS = ("recordar", "remember")
_ALLOW_TOKENS = ("permitir", "allow", "si", "sí", "yes")
_DENY_TOKENS = ("rechazar", "deny", "denegar", "cancelar", "cancel", "no")
_OVERWRITE_ALLOW_TOKENS = ("si", "sí", "yes", "reemplazar", "replace")
_EXEC_POPUP_BODY_TOKENS = (
    "ejecutar el siguiente programa",
    "mostrar el siguiente fichero",
    "acceso a este programa/fichero",
    "start the following program",
    "display the following file",
    "execute the following",
    "open the following file",
    "iniciar el programa",
    "abrir el fichero",
    "abrir el archivo",
)
_FILE_WRITE_BODY_TOKENS = (
    "crear el fichero",
    "crear el archivo",
    "modificar el directorio",
    "escribir en el fichero",
    "create the file",
    "write to the file",
    "modify the directory",
)
_EXCEL_AUTH_TITLE_TOKENS = (
    "iniciar sesión",
    "iniciar sesion",
    "sign in",
    "microsoft 365",
    "microsoft office",
    "activar office",
    "activate office",
    "activación de producto",
    "activacion de producto",
    "product activation",
    "cuenta de microsoft",
    "microsoft account",
    "primera configuración",
    "primera configuracion",
    "first things first",
    "recuperación de documentos",
    "document recovery",
)
_EXCEL_DIALOG_CLASSES = (
    "nuidialog",
    "#32770",
    "bosa_sdm_xl",
    "credentialdialogxamlhost",
    "applicationframewindow",
)
_EXCEL_HELPER_CLASSES = frozenset({
    "tooltips_class32",
    "msctfime ui",
    "ime",
    "gdi+ hook window class",
})


@dataclass(frozen=True)
class _TopWindowInfo:
    hwnd: int
    title: str
    cls_name: str
    pid: int
    owner: int


def _clean_caption(text: str) -> str:
    return (text or "").replace("&", "").strip().lower()


def _has_excel_window() -> bool:
    try:
        import win32gui
    except ImportError:
        return False

    found = {"value": False}

    def _enum_cb(hwnd: int, _extra: Any) -> bool:
        try:
            if win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == "XLMAIN":
                found["value"] = True
                return False
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_enum_cb, None)
    except Exception:
        pass
    return found["value"]


def dismiss_sap_security_popup(
    remember_decision: bool = False,
    deny_program_execution: bool = True,
    file_already_created: bool = False,
) -> int:
    try:
        import win32con
        import win32gui
    except ImportError:
        return 0

    handled = 0
    candidate_windows: list[tuple[int, str, str]] = []

    def _enum_top(hwnd: int, _extra: Any) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            title_l = title.lower()
            if any(tok in title_l for tok in _SECURITY_TITLES):
                candidate_windows.append((hwnd, title, "security"))
            elif any(tok in title_l for tok in _OVERWRITE_TITLES):
                candidate_windows.append((hwnd, title, "overwrite"))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_enum_top, None)
    except Exception as exc:
        logger.debug("No se pudieron enumerar ventanas Win32: %s", exc)
        return 0

    for parent_hwnd, title, kind in candidate_windows:
        children: list[int] = []

        def _enum_child(child_hwnd: int, _extra: Any) -> bool:
            children.append(child_hwnd)
            return True

        try:
            win32gui.EnumChildWindows(parent_hwnd, _enum_child, None)
        except Exception:
            continue

        remember_hwnd: int | None = None
        allow_hwnd: int | None = None
        allow_caption = ""
        deny_hwnd: int | None = None
        deny_caption = ""
        body_parts: list[str] = []
        allowed_words = _ALLOW_TOKENS if kind == "security" else _OVERWRITE_ALLOW_TOKENS

        for ch in children:
            try:
                if not win32gui.IsWindowVisible(ch):
                    continue
                cls_name = (win32gui.GetClassName(ch) or "").lower()
                caption_raw = win32gui.GetWindowText(ch) or ""
                if "button" not in cls_name:
                    if caption_raw.strip():
                        body_parts.append(caption_raw.strip().lower())
                    continue
                if not win32gui.IsWindowEnabled(ch):
                    continue
                caption = _clean_caption(caption_raw)
                if not caption:
                    continue
                if kind == "security" and any(tok in caption for tok in _REMEMBER_TOKENS):
                    remember_hwnd = ch
                elif caption in allowed_words or any(caption.startswith(w) for w in allowed_words):
                    if allow_hwnd is None:
                        allow_hwnd = ch
                        allow_caption = caption_raw.replace("&", "").strip()
                elif kind == "security" and (caption in _DENY_TOKENS or any(caption.startswith(w) for w in _DENY_TOKENS)):
                    if deny_hwnd is None:
                        deny_hwnd = ch
                        deny_caption = caption_raw.replace("&", "").strip()
            except Exception:
                continue

        body_text = " ".join(body_parts)
        is_exec_popup = False
        if kind == "security" and deny_program_execution and deny_hwnd is not None:
            if any(tok in body_text for tok in _EXEC_POPUP_BODY_TOKENS):
                is_exec_popup = True
            elif file_already_created and not any(tok in body_text for tok in _FILE_WRITE_BODY_TOKENS):
                is_exec_popup = True

        target_btn = deny_hwnd if is_exec_popup else allow_hwnd
        target_caption = (deny_caption or "Rechazar") if is_exec_popup else (allow_caption or "Permitir")
        if target_btn is None:
            continue

        try:
            try:
                win32gui.SetForegroundWindow(parent_hwnd)
                time.sleep(0.05)
            except Exception:
                pass

            if not is_exec_popup and remember_decision and remember_hwnd is not None:
                try:
                    checked = win32gui.SendMessage(remember_hwnd, win32con.BM_GETCHECK, 0, 0)
                    if checked != win32con.BST_CHECKED:
                        win32gui.SendMessage(remember_hwnd, win32con.BM_CLICK, 0, 0)
                        time.sleep(0.05)
                except Exception:
                    pass

            win32gui.PostMessage(target_btn, win32con.BM_CLICK, 0, 0)
            handled += 1
            if is_exec_popup:
                logger.info(
                    "Popup Win32 '%s' rechazado automáticamente (%s) para impedir apertura de Excel.",
                    title,
                    target_caption,
                )
            else:
                logger.info("Popup Win32 '%s' aceptado automáticamente (%s).", title, target_caption)
        except Exception as exc:
            logger.debug("No se pudo gestionar popup '%s': %s", title, exc)

    return handled


class SapSecurityWatchdog:
    def __init__(
        self,
        remember_decision: bool = False,
        deny_program_execution: bool = True,
        poll_interval: float = 0.30,
        excel_pids_before: set[int] | None = None,
        expected_paths: list[Path] | tuple[Path, ...] | None = None,
        export_started_at: float | None = None,
    ) -> None:
        self.remember_decision = remember_decision
        self.deny_program_execution = deny_program_execution
        self.poll_interval = poll_interval
        self._excel_pids_before = set(excel_pids_before) if excel_pids_before is not None else None
        self._expected_paths = tuple(expected_paths or ())
        self._export_started_at = export_started_at
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.dismissed_count = 0

    def _is_expected_file_created(self) -> bool:
        if not self._expected_paths or self._export_started_at is None:
            return False
        for p in self._expected_paths:
            try:
                if p.exists() and p.is_file() and p.stat().st_size > 0 and p.stat().st_mtime >= (self._export_started_at - 2.0):
                    return True
            except OSError:
                continue
        return False

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.dismissed_count += dismiss_sap_security_popup(
                    remember_decision=self.remember_decision,
                    deny_program_execution=self.deny_program_execution,
                    file_already_created=self._is_expected_file_created(),
                )
                if self._excel_pids_before is not None:
                    spawned = get_running_excel_pids() - self._excel_pids_before
                    if spawned:
                        self.dismissed_count += dismiss_excel_blocking_dialogs(candidate_pids=spawned)
            except Exception:
                pass
            self._stop_event.wait(self.poll_interval)

    def __enter__(self) -> SapSecurityWatchdog:
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="SapSecurityWatchdog")
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)


def _matches_target(candidate_name: str, target_names: set[str], target_stems: set[str]) -> bool:
    if not candidate_name:
        return False
    p = Path(candidate_name)
    return p.name.lower() in target_names or p.stem.lower() in target_stems


def _close_matching_excel_once(target_names: set[str], target_stems: set[str]) -> int:
    result = {"closed": 0}

    def _worker() -> None:
        result["closed"] = _close_matching_excel_once_impl(target_names, target_stems)

    # Ejecuta COM de Excel en un hilo aislado para no alterar el apartamento COM de SAP GUI en el hilo principal
    t = threading.Thread(target=_worker, daemon=True, name="ExcelComCloser")
    t.start()
    t.join(timeout=8.0)
    return result["closed"]


def _close_matching_excel_once_impl(target_names: set[str], target_stems: set[str]) -> int:
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return 0

    closed = 0
    touched_apps: list[Any] = []
    seen_app_ids: set[int] = set()
    com_initialized = False

    try:
        pythoncom.CoInitialize()
        com_initialized = True
    except Exception:
        pass

    try:
        # 1. Revisar Running Object Table (cubre multiples instancias de Excel)
        try:
            rot = pythoncom.GetRunningObjectTable()
            ctx = pythoncom.CreateBindCtx(0)
            enum = rot.EnumRunning()
            while True:
                monikers = enum.Next(1)
                if not monikers:
                    break
                moniker = monikers[0]
                try:
                    disp_name = moniker.GetDisplayName(ctx, None) or ""
                except Exception:
                    continue
                if not _matches_target(disp_name, target_names, target_stems):
                    continue
                try:
                    obj = rot.GetObject(moniker)
                    wb = win32com.client.Dispatch(obj.QueryInterface(pythoncom.IID_IDispatch))
                    app = getattr(wb, "Application", None)
                    wb.Close(SaveChanges=False)
                    closed += 1
                    logger.info("Libro Excel abierto por SAP cerrado automáticamente: %s", disp_name)
                    if app is not None and id(app) not in seen_app_ids:
                        seen_app_ids.add(id(app))
                        touched_apps.append(app)
                except Exception as exc:
                    logger.debug("No se pudo cerrar workbook ROT '%s': %s", disp_name, exc)
        except Exception:
            pass

        # 2. Revisar instancia activa primaria de Excel
        try:
            app = win32com.client.GetActiveObject("Excel.Application")
            for wb in list(getattr(app, "Workbooks", ()) or ()):
                wb_name = str(getattr(wb, "Name", "") or "")
                wb_full = str(getattr(wb, "FullName", "") or "")
                if _matches_target(wb_name, target_names, target_stems) or _matches_target(wb_full, target_names, target_stems):
                    try:
                        wb.Close(SaveChanges=False)
                        closed += 1
                        logger.info("Libro Excel cerrado automáticamente: %s", wb_name or wb_full)
                        if id(app) not in seen_app_ids:
                            seen_app_ids.add(id(app))
                            touched_apps.append(app)
                    except Exception as exc:
                        logger.debug("No se pudo cerrar workbook activo '%s': %s", wb_name, exc)
        except Exception:
            pass

        for app in touched_apps:
            try:
                workbooks = getattr(app, "Workbooks", None)
                if workbooks is not None:
                    wb_count = getattr(workbooks, "Count", None)
                    remaining = int(wb_count) if wb_count is not None else len(workbooks)
                    if remaining == 0:
                        app.DisplayAlerts = False
                        app.Quit()
                        logger.info("Instancia de Microsoft Excel sin libros cerrándose limpiamente.")
            except Exception:
                pass
    finally:
        if com_initialized:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass

    return closed


def get_running_excel_pids() -> set[int]:
    try:
        import ctypes
        from ctypes import wintypes

        th32cs_snapprocess = 0x00000002
        invalid_handle = ctypes.c_void_p(-1).value

        class _ProcessEntry32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        snap = kernel32.CreateToolhelp32Snapshot(th32cs_snapprocess, 0)
        if not snap or snap == invalid_handle:
            return set()
        pids: set[int] = set()
        try:
            entry = _ProcessEntry32W()
            entry.dwSize = ctypes.sizeof(_ProcessEntry32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if (entry.szExeFile or "").strip().lower() == "excel.exe":
                    pids.add(int(entry.th32ProcessID))
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
        return pids
    except Exception:
        return set()


def _terminate_pid(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=creation_flags,
        )
        return res.returncode == 0
    except Exception as exc:
        logger.debug("No se pudo terminar proceso Excel PID=%s: %s", pid, exc)
        return False


def _collect_top_windows() -> list[_TopWindowInfo]:
    try:
        import win32con
        import win32gui
        import win32process
    except ImportError:
        return []

    items: list[_TopWindowInfo] = []

    def _enum_cb(hwnd: int, _extra: Any) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            cls_name = (win32gui.GetClassName(hwnd) or "").strip()
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            try:
                owner = int(win32gui.GetWindow(hwnd, win32con.GW_OWNER) or 0)
            except Exception:
                owner = 0
            items.append(_TopWindowInfo(hwnd=int(hwnd), title=title, cls_name=cls_name, pid=int(pid or 0), owner=owner))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_enum_cb, None)
    except Exception:
        return []
    return items


def _is_dialog_class(cls_l: str) -> bool:
    return any(cls_l == tok or cls_l.startswith(tok) for tok in _EXCEL_DIALOG_CLASSES)


def _is_owned_by_excel(
    win: _TopWindowInfo,
    win_by_hwnd: dict[int, _TopWindowInfo],
    excel_pids: set[int],
) -> bool:
    cur = win.owner
    for _ in range(6):
        if not cur:
            return False
        parent = win_by_hwnd.get(cur)
        if parent is None:
            return False
        if parent.cls_name.lower() == "xlmain" or parent.pid in excel_pids:
            return True
        cur = parent.owner
    return False


def _title_matches_target(title: str, target_names: set[str], target_stems: set[str]) -> bool:
    title_l = (title or "").strip().lower()
    if not title_l:
        return False
    for name in target_names:
        if title_l == name or title_l.startswith(f"{name} -") or title_l.startswith(f"{name} "):
            return True
    for stem in target_stems:
        if title_l == stem or title_l.startswith(f"{stem} -") or title_l.startswith(f"{stem}."):
            return True
    return False


def dismiss_excel_blocking_dialogs(candidate_pids: set[int] | None = None) -> int:
    try:
        import win32con
        import win32gui
    except ImportError:
        return 0

    windows = _collect_top_windows()
    if not windows:
        return 0

    xlmain_pids = {w.pid for w in windows if w.cls_name.lower() == "xlmain" and w.pid > 0}
    target_excel_pids = (
        set(candidate_pids)
        if candidate_pids is not None
        else (get_running_excel_pids() | xlmain_pids)
    )
    if not target_excel_pids:
        return 0

    win_by_hwnd = {w.hwnd: w for w in windows}
    dismissed = 0

    for w in windows:
        cls_l = w.cls_name.lower()
        if cls_l == "xlmain" or cls_l in _EXCEL_HELPER_CLASSES:
            continue
        title_l = w.title.lower()
        if any(tok in title_l for tok in (_SECURITY_TITLES + _OVERWRITE_TITLES)):
            continue

        is_owned = _is_owned_by_excel(w, win_by_hwnd, target_excel_pids)
        same_excel_pid = w.pid in target_excel_pids
        has_auth_token = any(tok in title_l for tok in _EXCEL_AUTH_TITLE_TOKENS)
        dialog_like = _is_dialog_class(cls_l)

        # Ignora ventanas auxiliares sin título ni relación modal real
        if not is_owned and not (same_excel_pid and (dialog_like or has_auth_token)):
            continue
        if is_owned and not (dialog_like or has_auth_token or w.title):
            continue

        try:
            win32gui.PostMessage(w.hwnd, win32con.WM_CLOSE, 0, 0)
            dismissed += 1
            logger.info(
                "Diálogo bloqueante/autenticación de Excel cerrado automáticamente (%s, class=%s, pid=%s).",
                w.title or "<sin título>",
                w.cls_name,
                w.pid,
            )
        except Exception as exc:
            logger.debug("No se pudo cerrar diálogo Excel '%s': %s", w.title, exc)

    return dismissed


def _force_close_blocked_excel(
    target_names: set[str],
    target_stems: set[str],
    spawned_pids: set[int] | None = None,
) -> int:
    try:
        import win32con
        import win32gui
    except ImportError:
        win32con = None
        win32gui = None

    dismiss_excel_blocking_dialogs(candidate_pids=spawned_pids if spawned_pids else None)

    windows = _collect_top_windows()
    xlmain_windows = [w for w in windows if w.cls_name.lower() == "xlmain"]
    spawned = set(spawned_pids or set())

    target_xlmain = [
        w
        for w in xlmain_windows
        if w.pid in spawned or _title_matches_target(w.title, target_names, target_stems)
    ]
    target_xlmain_hwnds = {w.hwnd for w in target_xlmain}
    non_target_pids = {
        w.pid
        for w in xlmain_windows
        if w.hwnd not in target_xlmain_hwnds and w.pid > 0 and w.pid not in spawned
    }

    closed = 0
    if win32gui is not None and win32con is not None:
        for w in target_xlmain:
            try:
                win32gui.PostMessage(w.hwnd, win32con.WM_CLOSE, 0, 0)
                closed += 1
                logger.info("Ventana Excel cerrada vía Win32 WM_CLOSE (%s, pid=%s).", w.title or "<sin título>", w.pid)
            except Exception as exc:
                logger.debug("No se pudo enviar WM_CLOSE a ventana Excel '%s': %s", w.title, exc)

    candidate_kill_pids = set(spawned) | {
        w.pid for w in target_xlmain if w.pid > 0 and w.pid not in non_target_pids
    }
    if not candidate_kill_pids:
        return closed

    if closed > 0 or candidate_kill_pids:
        time.sleep(0.4)
        dismiss_excel_blocking_dialogs(candidate_pids=candidate_kill_pids)

    alive_pids = get_running_excel_pids() & candidate_kill_pids
    for pid in sorted(alive_pids):
        if _terminate_pid(pid):
            closed += 1
            logger.warning(
                "Instancia bloqueada de Microsoft Excel finalizada forzosamente (PID=%s; posible modal de sesión Microsoft 365).",
                pid,
            )

    return closed


def close_excel_workbook_by_name(
    filenames: list[str] | tuple[str, ...],
    wait_timeout: float = 3.0,
    spawned_pids: set[int] | None = None,
    force_close_on_block: bool = True,
) -> int:
    target_names = {Path(name).name.lower() for name in filenames if name}
    target_stems = {Path(name).stem.lower() for name in filenames if name}
    if not target_names:
        return 0

    total_closed = 0
    elapsed = 0.0
    step = 0.5
    max_wait = max(0.0, float(wait_timeout))

    while True:
        closed_now = _close_matching_excel_once(target_names, target_stems)
        total_closed += closed_now
        if total_closed > 0:
            return total_closed

        dismissed = dismiss_excel_blocking_dialogs(candidate_pids=spawned_pids if spawned_pids else None)
        if dismissed > 0:
            time.sleep(0.25)
            closed_after_dismiss = _close_matching_excel_once(target_names, target_stems)
            total_closed += closed_after_dismiss
            if total_closed > 0:
                return total_closed

        if elapsed >= max_wait:
            break

        spawned_alive = bool(spawned_pids and (get_running_excel_pids() & spawned_pids))
        if not _has_excel_window() and not spawned_alive and elapsed >= min(max_wait, 1.5):
            return total_closed
        time.sleep(step)
        elapsed += step

    if total_closed == 0 and force_close_on_block and (max_wait > 0.0 or bool(spawned_pids)):
        total_closed += _force_close_blocked_excel(target_names, target_stems, spawned_pids=spawned_pids)

    return total_closed
