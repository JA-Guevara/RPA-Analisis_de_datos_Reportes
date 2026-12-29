from __future__ import annotations

import logging
import shutil
import threading
import time
from pathlib import Path

from itacamba_reportes.sap.config import SapDownloadConfig
from itacamba_reportes.sap.exceptions import SapExportError
from itacamba_reportes.sap.selectors import (
    SELECTORES_SAP,
    SelectoresSAP,
)
from itacamba_reportes.sap.session import SapSessionManager
from itacamba_reportes.sap.win_dialogs import (
    SapSecurityWatchdog,
    close_excel_workbook_by_name,
    get_running_excel_pids,
)

logger = logging.getLogger(__name__)


def _wait_for_alv_after_f8(
    session_manager: SapSessionManager,
    sel: SelectoresSAP,
    transaction: str,
    timeout: float = 360.0,
) -> None:
    logger.info("Esperando respuesta de %s en SAP tras F8 (timeout=%.0fs)...", transaction, float(timeout))
    timeout_s = max(0.05, float(timeout))
    wall_deadline = time.time() + timeout_s
    mono_deadline = time.monotonic() + timeout_s
    step = min(0.5, max(0.01, timeout_s / 10.0))
    consecutive_session_errors = 0
    no_data_tokens = ("no se han seleccionado datos", "no data selected", "no items selected", "sin datos")
    while time.monotonic() < mono_deadline and time.time() < wall_deadline:
        try:
            _ = getattr(session_manager.session, "Info", None)
            consecutive_session_errors = 0
        except Exception as exc:
            consecutive_session_errors += 1
            if consecutive_session_errors >= 6:
                raise SapExportError(
                    f"Se perdió la conexión con la sesión SAP ejecutando {transaction} tras F8: {exc}"
                ) from exc

        msg = session_manager.get_status_message()
        if isinstance(msg, tuple) and len(msg) == 2:
            msg_type, msg_text = msg
            if msg_type in ("E", "A") and msg_text:
                raise SapExportError(f"SAP rechazó la ejecución de {transaction}: {msg_text}")
            if msg_type == "S" and any(tok in str(msg_text or "").lower() for tok in no_data_tokens):
                raise SapExportError(f"SAP no devolvió datos en {transaction}: {msg_text}")

        if session_manager.element_exists(sel.gd20.btn_choose_layout, timeout=0.0) or \
           session_manager.element_exists(sel.gd20.menu_export_excel, timeout=0.0):
            return

        time.sleep(step)

    raise SapExportError(
        f"Tiempo de espera agotado ({timeout_s:.0f}s) esperando respuesta ALV en {transaction} tras ejecutar F8."
    )


def finalize_sap_session(
    session_manager: SapSessionManager,
    close_at_end: bool = True,
) -> None:
    if close_at_end:
        logger.info("Finalizando sesión SAP en 2 niveles (/nex + cierre de proceso)...")
        try:
            from itacamba_reportes.sap.actions.logout_action import execute_logout
            execute_logout(session_manager)
        except Exception as exc:
            logger.warning("Aviso durante logout (/nex): %s", exc)
        time.sleep(1.0)
        session_manager.kill_sap_processes()
    else:
        session_manager.return_to_main_menu()


def _prepare_report_selection_screen(
    session_manager: SapSessionManager,
    config: SapDownloadConfig,
    sel: SelectoresSAP,
) -> None:
    tcode_lower = config.transaction.strip().lower()
    is_query = tcode_lower in ("zvcsd381", "zbcs", "query")
    is_gd20 = tcode_lower == "gd20"

    logger.info(
        "Iniciando descarga parametrizada en SAP (Tx: %s, Variante: %s, Ejercicio: %s, Periodo: %s, Fechas: %s a %s, Archivo: %s)",
        config.transaction,
        config.variant,
        config.year_low,
        config.period_low,
        config.date_from,
        config.date_to,
        config.export_filename,
    )

    # Paso 1: Navegacion dinamica a la transaccion solicitada
    session_manager.set_text(sel.barra.okcode, config.transaction)
    session_manager.send_vkey(sel.barra.btn_enter_key, window_id=sel.ventana.main)
    time.sleep(1.0)

    if is_query:
        # Formulario ZVCSD381 (Query de Despachos de 3 meses)
        soc = config.sociedad or "4253"
        if session_manager.element_exists(sel.query.sociedad, timeout=3.0):
            session_manager.set_text(sel.query.sociedad, str(soc))

        date_from_set = True
        if config.date_from:
            if session_manager.element_exists(sel.query.fecha_desde, timeout=2.0):
                session_manager.set_text(sel.query.fecha_desde, str(config.date_from))
            elif session_manager.element_exists(sel.query.fecha_desde_legacy, timeout=1.0):
                session_manager.set_text(sel.query.fecha_desde_legacy, str(config.date_from))
            else:
                date_from_set = False

        date_to_set = True
        if config.date_to:
            if session_manager.element_exists(sel.query.fecha_hasta, timeout=2.0):
                session_manager.set_text(sel.query.fecha_hasta, str(config.date_to))
            elif session_manager.element_exists(sel.query.fecha_hasta_legacy, timeout=1.0):
                session_manager.set_text(sel.query.fecha_hasta_legacy, str(config.date_to))
            else:
                date_to_set = False

        if (config.date_from and not date_from_set) or (config.date_to and not date_to_set):
            fallback_ok = session_manager.set_selection_field_by_label(
                labels=("fecha salida", "fecha", "fecha contabilización", "date"),
                value_low=str(config.date_from or config.date_to),
                value_high=str(config.date_to) if config.date_to else None,
                field_hint_tokens=("budat", "erdat", "wadat"),
            )
            if not fallback_ok and config.date_to:
                raise SapExportError(
                    "No se encontró el campo de rango de fechas en ZVCSD381/Query; se aborta para evitar descarga sin filtro."
                )

        disp = config.variant or "/IM"
        if session_manager.element_exists(sel.query.disposicion, timeout=2.0):
            session_manager.set_text(sel.query.disposicion, str(disp))

    elif is_gd20:
        if (
            config.period_low is not None
            and config.period_high is not None
            and str(config.period_low).isdigit()
            and str(config.period_high).isdigit()
            and int(config.period_low) > int(config.period_high)
        ):
            raise SapExportError(
                f"Rango de períodos inválido para GD20 ({config.period_low}..{config.period_high}): LOW no puede ser mayor que HIGH en SAP."
            )

        # Paso 2: Ledger si aplica
        if config.ledger and session_manager.element_exists(sel.gd20.ledger, timeout=5.0):
            session_manager.set_text(sel.gd20.ledger, str(config.ledger))
            session_manager.send_vkey(sel.barra.btn_enter_key, window_id=sel.ventana.main)
            time.sleep(0.5)

        # Paso 3: Carga dinamica de variante si se especifica
        if config.variant and session_manager.element_exists(sel.gd20.btn_get_variant, timeout=5.0):
            session_manager.press_button(sel.gd20.btn_get_variant)
            session_manager.set_text(sel.gd20.popup_variant_name, str(config.variant), timeout=5.0)
            if session_manager.element_exists(sel.gd20.popup_variant_created_by, timeout=1.0):
                try:
                    session_manager.set_text(sel.gd20.popup_variant_created_by, "")
                except Exception:
                    pass
            session_manager.press_button(sel.gd20.popup_btn_find_variant, timeout=5.0)
            time.sleep(0.5)
            # Si aparecen multiples variantes en lista modal, seleccionar la fila activa
            if getattr(session_manager.session.ActiveWindow, "Name", "") == "wnd[1]" and \
               session_manager.element_exists(sel.gd20.popup_variant_grid, timeout=1.0):
                try:
                    v_grid = session_manager.find_element(sel.gd20.popup_variant_grid, timeout=2.0)
                    v_grid.doubleClickCurrentCell()
                    time.sleep(0.5)
                except Exception:
                    pass

        # Paso 4: Parametrizacion dinamica de ejercicio (ano) y periodos
        if config.year_low is not None:
            year_updated = session_manager.set_selection_field_by_label(
                labels=("ejercicio", "fiscal year", "año", "year"),
                value_low=str(config.year_low),
                value_high=str(config.year_high) if config.year_high is not None else None,
                field_hint_tokens=("ryear", "gjahr"),
            )
            if not year_updated:
                logger.warning(
                    "No se pudo ubicar dinámicamente el campo 'Ejercicio' en GD20; se usará el año guardado en la variante (%s).",
                    config.variant or "default",
                )

        if config.period_low is not None:
            if session_manager.element_exists(sel.gd20.period_low, timeout=5.0):
                session_manager.set_text(sel.gd20.period_low, str(config.period_low))
                if config.period_high is not None and session_manager.element_exists(sel.gd20.period_high, timeout=2.0):
                    session_manager.set_text(sel.gd20.period_high, str(config.period_high))
            else:
                per_updated = session_manager.set_selection_field_by_label(
                    labels=("período contable", "periodo contable", "posting period", "período", "periodo"),
                    value_low=str(config.period_low),
                    value_high=str(config.period_high) if config.period_high is not None else str(config.period_low),
                    field_hint_tokens=("poper", "rpmax"),
                )
                if not per_updated:
                    raise SapExportError(
                        "No se encontró el campo 'Período contable' en GD20; se aborta para evitar descargar el mes equivocado."
                    )
        elif config.period_high is not None and session_manager.element_exists(sel.gd20.period_high, timeout=2.0):
            session_manager.set_text(sel.gd20.period_high, str(config.period_high))


def _export_ready_alv(
    session_manager: SapSessionManager,
    config: SapDownloadConfig,
    sel: SelectoresSAP,
    return_to_menu: bool = True,
) -> Path:
    if hasattr(session_manager, "refresh_session"):
        session_manager.refresh_session()
    session_manager.maximize(sel.ventana.main)
    try:
        session_manager.session.findById(sel.ventana.main).setFocus()
    except Exception as exc:
        logger.warning("Aviso enfocando ventana SAP para %s: %s", config.transaction, exc)
    try:
        act_wnd = getattr(session_manager.session, "ActiveWindow", None)
        tx_live = str(getattr(getattr(session_manager.session, "Info", None), "Transaction", "") or "")
        logger.info(
            "Estado ventana SAP antes de exportar %s: tx=%s, active=%s (%s)",
            config.transaction,
            tx_live or "?",
            getattr(act_wnd, "Name", "?"),
            getattr(act_wnd, "Text", ""),
        )
    except Exception:
        pass

    # Paso 6: Seleccion de layout ALV (por nombre o por fila, tipico en GD20)
    needs_layout = bool(config.layout_name or config.layout_row is not None)

    if needs_layout:
        logger.info("Esperando visualización del reporte ALV en SAP (botón btn[33])...")
        if session_manager.element_exists(sel.gd20.btn_choose_layout, timeout=240.0):
            try:
                logger.info("Abriendo selector de disposición ALV (btn[33])...")
                session_manager.press_button(sel.gd20.btn_choose_layout)
                time.sleep(1.0)

                grid = session_manager.find_element(sel.gd20.layout_grid, timeout=15.0)

                if session_manager.element_exists(sel.gd20.layout_combo, timeout=2.0):
                    try:
                        session_manager.session.findById(sel.gd20.layout_combo).setFocus()
                    except Exception:
                        pass

                chosen_row = config.layout_row

                # Busqueda dinamica por nombre si fue provisto (evita falso positivo cuando val_var es "")
                target_name_layout = (config.layout_name or "").strip().lower()
                if target_name_layout:
                    try:
                        row_count = int(getattr(grid, "RowCount", 0))
                        for r in range(row_count):
                            val_var = str(grid.GetCellValue(r, "VARIANT") or "").strip().lower()
                            val_txt = str(grid.GetCellValue(r, "TEXT") or "").strip().lower()
                            if (val_var and (target_name_layout in val_var or val_var in target_name_layout)) or (val_txt and target_name_layout in val_txt):
                                chosen_row = r
                                logger.info("Layout '%s' encontrado dinámicamente en fila %d (%s)", config.layout_name, r, val_txt)
                                break
                    except Exception as exc:
                        logger.debug("Búsqueda por nombre de layout: %s", exc)

                if chosen_row is None:
                    if target_name_layout:
                        raise SapExportError(f"Layout ALV requerido '{config.layout_name}' no encontrado en la grilla SAP.")
                    chosen_row = 0

                logger.info("Seleccionando disposición ALV en fila %d...", chosen_row)
                try:
                    grid.setCurrentCell(chosen_row, "TEXT")
                except Exception:
                    pass
                try:
                    grid.currentCellRow = chosen_row
                except Exception:
                    pass
                try:
                    grid.firstVisibleRow = max(0, chosen_row - 7)
                except Exception:
                    pass
                grid.selectedRows = str(chosen_row)
                try:
                    grid.clickCurrentCell()
                except Exception:
                    pass
                time.sleep(1.0)

                if getattr(session_manager.session.ActiveWindow, "Name", "") == "wnd[1]":
                    try:
                        grid.doubleClickCurrentCell()
                        time.sleep(1.0)
                    except Exception:
                        pass

                if getattr(session_manager.session.ActiveWindow, "Name", "") == "wnd[1]":
                    try:
                        session_manager.session.findById("wnd[1]/tbar[0]/btn[0]").press()
                    except Exception:
                        session_manager.send_vkey(sel.barra.btn_enter_key, window_id=sel.ventana.modal_1)
                    time.sleep(1.0)

                logger.info("Disposición ALV aplicada exitosamente.")
            except SapExportError:
                raise
            except Exception as exc:
                logger.warning("No se pudo seleccionar disposición ALV: %s", exc)
        else:
            logger.warning("No se detectó el botón de disposición ALV (btn[33]) tras ejecutar reporte.")

    # Paso 7: Exportacion a archivo Excel / Hoja de Calculo (1er popup Permitir, 2do popup Rechazar -> no abre Excel)
    export_started_at = time.time()
    target_name = Path(config.export_filename).name
    name_variants = list(dict.fromkeys([
        target_name,
        f"{Path(target_name).stem}.xlsx",
        f"{Path(target_name).stem}.XLSX",
    ]))
    search_dirs = [
        Path.home() / "Documents" / "SAP" / "SAP GUI",
        Path.home() / "Documents",
        Path.home() / "Downloads",
        Path(config.target_dir or "."),
        Path.cwd(),
    ]
    candidate_paths = [d / name for d in search_dirs for name in name_variants] + [Path(config.export_filename)]
    found_file: Path | None = None
    pre_export_excel_pids = get_running_excel_pids()

    with SapSecurityWatchdog(
        remember_decision=False,
        deny_program_execution=True,
        excel_pids_before=pre_export_excel_pids,
        expected_paths=candidate_paths,
        export_started_at=export_started_at,
    ):
        try:
            logger.info("Iniciando exportación a Excel en SAP (sendVKey 43 / Menú)...")
            filename_base = Path(config.export_filename).stem

            exported_dialog_opened = False
            try:
                # Probar atajo rapido sendVKey 43 de ALV segun Script5.vbs y Script6 qyery.vbs
                session_manager.send_vkey(43, window_id=sel.ventana.main)
                time.sleep(1.5)
                if session_manager.element_exists(sel.gd20.export_filename, timeout=3.0) or \
                   session_manager.element_exists(sel.gd20.export_btn_generate, timeout=3.0) or \
                   session_manager.element_exists(sel.gd20.export_dir_path, timeout=1.0):
                    exported_dialog_opened = True
            except Exception as exc:
                logger.warning("Aviso enviando sendVKey(43) en %s: %s", config.transaction, exc)

            if not exported_dialog_opened:
                if session_manager.element_exists(sel.gd20.menu_export_excel, timeout=5.0):
                    session_manager.session.findById(sel.gd20.menu_export_excel).select()
                    time.sleep(1.5)
                    exported_dialog_opened = True
                else:
                    try:
                        act_wnd = getattr(session_manager.session, "ActiveWindow", None)
                        logger.warning(
                            "No se abrió diálogo de exportación tras sendVKey(43) ni menú en %s (active=%s, title=%s).",
                            config.transaction,
                            getattr(act_wnd, "Name", "?"),
                            getattr(act_wnd, "Text", ""),
                        )
                    except Exception:
                        pass

            # Si SAP solicita primero formato de hoja de calculo (modal wnd[1] con btn[0] sin DY_PATH ni FILE_NAME)
            if (
                not session_manager.element_exists(sel.gd20.export_filename, timeout=0.0)
                and not session_manager.element_exists(sel.gd20.export_dir_path, timeout=0.0)
                and not session_manager.element_exists(sel.gd20.export_btn_generate, timeout=0.0)
                and getattr(session_manager.session.ActiveWindow, "Name", "") == "wnd[1]"
                and session_manager.element_exists("wnd[1]/tbar[0]/btn[0]", timeout=0.5)
            ):
                logger.info("Confirmando diálogo intermedio de formato de hoja de cálculo en %s (btn[0])...", config.transaction)
                session_manager.press_button("wnd[1]/tbar[0]/btn[0]", timeout=2.0)
                time.sleep(1.2)

            # Diálogo de exportación
            if session_manager.element_exists(sel.gd20.export_filename, timeout=3.0):
                session_manager.set_text(sel.gd20.export_filename, filename_base)
                logger.info("Nombre base de archivo configurado: %s", filename_base)

            if session_manager.element_exists(sel.gd20.export_btn_generate, timeout=5.0):
                session_manager.press_button(sel.gd20.export_btn_generate)
                time.sleep(1.5)

            # Diálogo de ruta y nombre directo si aparece (DY_PATH / DY_FILENAME)
            if session_manager.element_exists(sel.gd20.export_dir_path, timeout=3.0):
                dest_dir = str(Path(config.target_dir).resolve()) if config.target_dir else str(Path.cwd().resolve())
                session_manager.set_text(sel.gd20.export_dir_path, dest_dir)
                if session_manager.element_exists(sel.gd20.export_file_name_direct, timeout=2.0):
                    session_manager.set_text(sel.gd20.export_file_name_direct, target_name)
                logger.info("Ruta de exportación directa asignada en SAP: %s\\%s", dest_dir, target_name)

            if session_manager.element_exists(sel.gd20.export_btn_replace, timeout=5.0):
                session_manager.press_button(sel.gd20.export_btn_replace)
                time.sleep(1.0)

            # Confirmar el modal SAP 'Información: La aplicación no se puede iniciar automáticamente' (✓)
            if hasattr(session_manager, "dismiss_info_modal"):
                session_manager.dismiss_info_modal(timeout=2.5)
        except Exception as exc:
            raise SapExportError(f"Fallo durante la exportacion en transaccion {config.transaction}: {exc}") from exc

        # Paso 8: Retorno limpio al menu principal de SAP (SIN desloguear ni matar procesos)
        if return_to_menu:
            session_manager.return_to_main_menu()

        # Paso 11: Resolucion del archivo recien exportado y espera breve de estabilidad de tamano
        deadline = time.time() + 30.0
        while time.time() <= deadline:
            fresh_matches = [
                p for p in candidate_paths
                if p.exists() and p.is_file() and p.stat().st_mtime >= (export_started_at - 2.0)
            ]
            if fresh_matches:
                found_file = max(fresh_matches, key=lambda p: p.stat().st_mtime)
                break
            time.sleep(0.5)

        if found_file is not None:
            try:
                prev_sz = found_file.stat().st_size
                for _ in range(6):
                    time.sleep(0.2)
                    cur_sz = found_file.stat().st_size
                    if cur_sz > 0 and cur_sz == prev_sz:
                        break
                    prev_sz = cur_sz
            except OSError:
                pass

    if found_file is None:
        raise SapExportError(
            f"No se detectó un archivo recién exportado para '{target_name}' tras la exportación en {config.transaction}."
        )

    # Respaldo silencioso: solo cerrar Excel si alguna regla previa de SAP llego a abrir un proceso nuevo
    spawned_excel_pids = get_running_excel_pids() - pre_export_excel_pids
    if spawned_excel_pids:
        close_excel_workbook_by_name(
            [found_file.name, target_name, *name_variants],
            wait_timeout=4.5,
            spawned_pids=spawned_excel_pids,
        )

    if config.target_dir:
        target_dir = Path(config.target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        dest = target_dir / target_name
        if found_file.resolve() != dest.resolve():
            for attempt in range(3):
                try:
                    shutil.move(str(found_file), str(dest))
                    break
                except PermissionError:
                    if attempt == 2:
                        raise
                    spawned_excel_pids = get_running_excel_pids() - pre_export_excel_pids
                    close_excel_workbook_by_name(
                        [found_file.name, target_name, *name_variants],
                        wait_timeout=1.5,
                        spawned_pids=spawned_excel_pids,
                    )
                    time.sleep(0.5)
        out_path = dest
    else:
        out_path = found_file

    spawned_excel_pids = get_running_excel_pids() - pre_export_excel_pids
    if spawned_excel_pids:
        close_excel_workbook_by_name([out_path.name, target_name], wait_timeout=0.0, spawned_pids=spawned_excel_pids)
    logger.info("Descarga parametrizada de %s finalizada: %s", config.transaction, out_path)
    return out_path


def execute_download_report(
    session_manager: SapSessionManager,
    config: SapDownloadConfig,
    selectors: SelectoresSAP | None = None,
    f8_timeout: float | None = None,
) -> Path:
    from itacamba_reportes.core.settings import EnvConfig

    sel = selectors or SELECTORES_SAP
    wait_timeout = float(f8_timeout if f8_timeout is not None else EnvConfig.SAP_F8_TIMEOUT_SECONDS)
    _prepare_report_selection_screen(session_manager, config, sel)
    logger.info("Ejecutando reporte en SAP con F8...")
    session_manager.press_button(sel.barra.btn_execute_f8)
    _wait_for_alv_after_f8(session_manager, sel, config.transaction, timeout=wait_timeout)
    return _export_ready_alv(session_manager, config, sel, return_to_menu=True)


def _run_f8_in_session_thread(
    connection_index: int,
    session_index: int,
    transaction: str,
    sel: SelectoresSAP,
    errors: dict[str, Exception],
    key: str,
    fallback_mgr: SapSessionManager | None = None,
    wait_timeout: float = 360.0,
) -> None:
    com_init = False
    try:
        try:
            import pythoncom
            pythoncom.CoInitialize()
            com_init = True
        except Exception:
            pass

        thread_mgr = fallback_mgr
        if com_init:
            try:
                import win32com.client
                sap_gui = win32com.client.GetObject("SAPGUI")
                app = sap_gui.GetScriptingEngine
                conn = app.Children(connection_index)
                sess = conn.Children(session_index)
                thread_mgr = SapSessionManager(connection_index=connection_index, session_index=session_index)
                thread_mgr._application = app
                thread_mgr._connection = conn
                thread_mgr._session = sess
            except Exception:
                thread_mgr = fallback_mgr

        if thread_mgr is None:
            raise SapExportError(f"No se pudo vincular sesión SAP ({session_index}) para ejecutar {transaction}.")

        logger.info("Ejecutando %s en paralelo (sesión SAP #%d -> F8)...", transaction, session_index)
        thread_mgr.press_button(sel.barra.btn_execute_f8)
        _wait_for_alv_after_f8(thread_mgr, sel, transaction, timeout=wait_timeout)
        logger.info("ALV listo en paralelo para %s (sesión SAP #%d).", transaction, session_index)
    except Exception as exc:
        errors[key] = exc
    finally:
        if com_init:
            try:
                import pythoncom
                pythoncom.CoUninitialize()
            except Exception:
                pass


def execute_download_all_sap(
    session_manager: SapSessionManager | None = None,
    target_dir: Path | str | None = None,
    period_gd20: str | int | None = None,
    period_high_gd20: str | int | None = None,
    year_gd20: str | int | None = None,
    year_high_gd20: str | int | None = None,
    date_from_query: str | None = None,
    date_to_query: str | None = None,
    close_at_end: bool = True,
    parallel_sessions: bool = True,
    f8_timeout_seconds: float | None = None,
) -> dict[str, Path]:
    from itacamba_reportes.core.settings import EnvConfig
    from itacamba_reportes.sap.config import CONFIG_GD20, CONFIG_QUERY

    mgr = session_manager or SapSessionManager()
    sel = SELECTORES_SAP
    f8_timeout = float(f8_timeout_seconds if f8_timeout_seconds is not None else EnvConfig.SAP_F8_TIMEOUT_SECONDS)
    cycle_started_at = time.time()
    logger.info("Iniciando ciclo unificado de descargas SAP (GD20 y Query; timeout F8=%.0fs)...", f8_timeout)

    if target_dir is not None:
        gd20_dir = Path(target_dir)
        gd20_name: str | None = None
        query_dir = Path(target_dir)
        query_name: str | None = None
    else:
        gd20_dir, gd20_name = EnvConfig.resolve_sap_gd20_target()
        query_dir, query_name = EnvConfig.resolve_sap_query_target()

    gd20_dir.mkdir(parents=True, exist_ok=True)
    query_dir.mkdir(parents=True, exist_ok=True)

    # 1. Asegurar conexion y login una sola vez
    mgr.ensure_connected_and_ready(auto_launch=True)

    cfg_gd20 = CONFIG_GD20.to_download_config(
        target_dir=gd20_dir,
        period_override=period_gd20,
        period_high_override=period_high_gd20,
        year_override=year_gd20,
        year_high_override=year_high_gd20,
    )
    if gd20_name:
        cfg_gd20.export_filename = gd20_name

    cfg_query = CONFIG_QUERY.to_download_config(
        target_dir=query_dir,
        date_from_override=date_from_query,
        date_to_override=date_to_query,
    )
    if query_name:
        cfg_query.export_filename = query_name

    results: dict[str, Path] = {}
    mgr_query: SapSessionManager | None = None

    try:
        if parallel_sessions and hasattr(mgr, "create_child_session"):
            cand_child = mgr.create_child_session(timeout=10.0)
            if isinstance(cand_child, SapSessionManager):
                mgr_query = cand_child

        if mgr_query is not None:
            logger.info("Modo paralelo activo: preparando GD20 (sesión #%d) y ZVCSD381 (sesión #%d)...", mgr.session_index, mgr_query.session_index)
            _prepare_report_selection_screen(mgr, cfg_gd20, sel)
            _prepare_report_selection_screen(mgr_query, cfg_query, sel)

            errors: dict[str, Exception] = {}
            t_gd20 = threading.Thread(
                target=_run_f8_in_session_thread,
                args=(mgr.connection_index, mgr.session_index, cfg_gd20.transaction, sel, errors, "gd20", mgr),
                kwargs={"wait_timeout": f8_timeout},
                daemon=True,
                name="SapF8-GD20",
            )
            t_query = threading.Thread(
                target=_run_f8_in_session_thread,
                args=(mgr_query.connection_index, mgr_query.session_index, cfg_query.transaction, sel, errors, "query", mgr_query),
                kwargs={"wait_timeout": f8_timeout},
                daemon=True,
                name="SapF8-QUERY",
            )
            t_gd20.start()
            t_query.start()

            # Exportar GD20 apenas termine su F8 (~2s) mientras ZVCSD381 sigue calculando en SAP
            t_gd20.join(timeout=f8_timeout)
            if t_gd20.is_alive():
                logger.error("TIMEOUT en ejecución paralela SAP (GD20 superó %.0fs en F8). Cerrando SAP...", f8_timeout)
                mgr.kill_sap_processes()
                raise SapExportError(
                    f"Tiempo de espera agotado ({f8_timeout:.0f}s) ejecutando GD20 en SAP (F8); sesión SAP terminada."
                )
            if "gd20" in errors:
                t_query.join(timeout=5.0)
                raise SapExportError(f"Error en ejecución paralela SAP (gd20): {errors['gd20']}") from errors["gd20"]

            logger.info("--> [1/2] Exportando ALV de GD20 (sesión #%d) mientras Query sigue ejecutándose...", mgr.session_index)
            results["gd20"] = _export_ready_alv(mgr, cfg_gd20, sel, return_to_menu=True)
            logger.info("[OK] GD20 descargado exitosamente: %s", results["gd20"])

            t_query.join(timeout=f8_timeout)
            if t_query.is_alive():
                logger.error("TIMEOUT en ejecución paralela SAP (ZVCSD381 superó %.0fs en F8). Cerrando SAP...", f8_timeout)
                mgr.kill_sap_processes()
                raise SapExportError(
                    f"Tiempo de espera agotado ({f8_timeout:.0f}s) ejecutando ZVCSD381 en SAP (F8); sesión SAP terminada."
                )
            if "query" in errors:
                raise SapExportError(f"Error en ejecución paralela SAP (query): {errors['query']}") from errors["query"]

            logger.info("--> [2/2] Exportando ALV de Query ZVCSD381 (sesión #%d)...", mgr_query.session_index)
            results["query"] = _export_ready_alv(mgr_query, cfg_query, sel, return_to_menu=False)
            logger.info("[OK] Query ZVCSD381 descargado exitosamente: %s", results["query"])
        else:
            # Respaldo secuencial automatico si SAP no permite abrir una 2da pestaña
            logger.info(
                "--> [1/2] Ejecutando descarga GD20 (Ejercicio: %s%s, Períodos: %s a %s)...",
                cfg_gd20.year_low,
                f"..{cfg_gd20.year_high}" if cfg_gd20.year_high else "",
                cfg_gd20.period_low,
                cfg_gd20.period_high,
            )
            results["gd20"] = execute_download_report(mgr, cfg_gd20, sel, f8_timeout=f8_timeout)
            logger.info("[OK] GD20 descargado exitosamente: %s", results["gd20"])

            logger.info("--> [2/2] Ejecutando descarga Query ZVCSD381 (Rango: %s a %s)...", cfg_query.date_from, cfg_query.date_to)
            results["query"] = execute_download_report(mgr, cfg_query, sel, f8_timeout=f8_timeout)
            logger.info("[OK] Query ZVCSD381 descargado exitosamente: %s", results["query"])

    finally:
        if mgr_query is not None:
            try:
                if hasattr(mgr_query, "refresh_session"):
                    mgr_query.refresh_session()
                mgr_query.close_session_window()
            except Exception:
                pass
        if hasattr(mgr, "refresh_session"):
            mgr.refresh_session()
        # 4. Cierre en 2 niveles si se solicita (o retorno limpio a Easy Access)
        finalize_sap_session(mgr, close_at_end=close_at_end)

    for key_name, expected_label in (("gd20", "GD20.xlsx"), ("query", "QUERY.xlsx")):
        file_out = results.get(key_name)
        if file_out is None:
            raise SapExportError(f"Descarga SAP incompleta: falta '{expected_label}'.")
        p_out = Path(file_out)
        if p_out.exists():
            st = p_out.stat()
            if st.st_size <= 0:
                raise SapExportError(f"Archivo descargado desde SAP está vacío: '{p_out.name}'.")
            if st.st_mtime < (cycle_started_at - 5.0):
                raise SapExportError(
                    f"Archivo '{p_out.name}' no se actualizó en esta corrida SAP (última modificación previa al inicio del ciclo)."
                )

    return results
