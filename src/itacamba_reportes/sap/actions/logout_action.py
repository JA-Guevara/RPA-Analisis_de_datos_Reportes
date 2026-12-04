from __future__ import annotations

import logging

from itacamba_reportes.sap.selectors import SELECTORES_SAP, SelectoresBarra
from itacamba_reportes.sap.session import SapSessionManager

logger = logging.getLogger(__name__)


def execute_logout(
    session_manager: SapSessionManager,
    selectors: SelectoresBarra | None = None,
) -> None:
    sel = selectors or SELECTORES_SAP.barra
    try:
        for _ in range(2):
            try:
                active_wnd = getattr(session_manager.session.ActiveWindow, "Name", "")
                if not active_wnd or active_wnd == "wnd[0]":
                    break
                session_manager.send_vkey(12, window_id=active_wnd)
            except Exception:
                break
        session_manager.set_text(sel.okcode, "/nex")
        session_manager.send_vkey(sel.btn_enter_key, window_id=SELECTORES_SAP.ventana.main)
        logger.info("Cierre de sesion SAP ejecutado (/nex)")
    except Exception as exc:
        logger.warning("No se pudo ejecutar el cierre forzado de sesion: %s", exc)
    finally:
        session_manager._session = None
        session_manager._connection = None
