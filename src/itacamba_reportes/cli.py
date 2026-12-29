from __future__ import annotations

import argparse
import sys
from pathlib import Path
from time import perf_counter

src_path = str(Path(__file__).resolve().parents[1])
if src_path not in sys.path:
    sys.path.insert(0, src_path)

from itacamba_reportes.core.db.schema import ensure_schema_current, upgrade_db
from itacamba_reportes.core.orchestrator import (
    check_sap_inputs_freshness,
    download_all_sap_inputs,
    resolve_effective_target_month,
    resolve_reference_date,
    resolve_sap_period_bounds,
    run_elt_cycle,
    verify_db_connection_and_schema,
)
from itacamba_reportes.inputs.referencias.pipeline import run_pipeline as run_referencias
from itacamba_reportes.inputs.cartera.pipeline import run_pipeline as run_cartera
from itacamba_reportes.inputs.query.pipeline import run_pipeline as run_query
from itacamba_reportes.inputs.proyeccion.pipeline import run_pipeline as run_proyeccion
from itacamba_reportes.inputs.gd20.pipeline import run_pipeline as run_gd20
from itacamba_reportes.core.logging_config import setup_logging
from itacamba_reportes.outputs.ventas_bi.pipeline import run_pipeline as run_ventas_bi
from itacamba_reportes.outputs.despacho_bi.pipeline import run_pipeline as run_despacho_bi
from itacamba_reportes.outputs.despacho_mes.pipeline import run_pipeline as run_despacho_mes
from itacamba_reportes.core.audit.period_control import (
    consume_historial_export_periods,
    get_cycle_target_period,
    record_daily_snapshot,
)
from itacamba_reportes.outputs.historial_ventas.export import (
    close_month_and_export_historial,
    export_historial_ventas,
    export_ventas_mensual,
    load_historial_ventas_excel,
)

logger = setup_logging()


def export_all_reports_parallel(
    corte_fecha: str | None = None,
    is_fin_de_mes: bool = False,
    force_historial: bool = False,
    incluir_hasta: bool = False,
) -> None:
    from itacamba_reportes.core.settings import EnvConfig

    years_back = EnvConfig.VENTAS_EXCEL_ANIOS_ATRAS
    logger.info("--> Iniciando EXPORTACIONES en paralelo (VENTAS.xlsx + DESPACHO_MES.xlsx + TABLAS_INFORME_BOT.xlsx)...")
    t_exp = perf_counter()
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from itacamba_reportes.outputs.ventas_bi.export import get_ventas_bi_dataframe
    from itacamba_reportes.outputs.despacho_bi.export import get_despacho_bi_dataframe
    from itacamba_reportes.outputs.despacho_mes.export import export_despacho_mes, export_tablas_informe_parcial

    cycle_period = get_cycle_target_period()
    period_kw: dict[str, int] = {"anio": cycle_period[0], "mes": cycle_period[1]} if cycle_period is not None else {}
    window_kw: dict[str, object] = {
        "from_history": years_back is None,
        "years_back": years_back,
    }
    if cycle_period is not None:
        window_kw["anio"] = cycle_period[0]

    def _run_dmes() -> Path:
        if cycle_period is not None:
            return export_despacho_mes(
                corte_fecha=corte_fecha,
                target_month=cycle_period,
                incluir_hasta=incluir_hasta,
                is_fin_de_mes=is_fin_de_mes,
            )  # type: ignore[return-value]
        if corte_fecha or is_fin_de_mes or incluir_hasta:
            return export_despacho_mes(
                corte_fecha=corte_fecha,
                incluir_hasta=incluir_hasta,
                is_fin_de_mes=is_fin_de_mes,
            )  # type: ignore[return-value]
        return export_despacho_mes()  # type: ignore[return-value]

    tasks = {
        "VENTAS BI DF": lambda: get_ventas_bi_dataframe(**window_kw),  # type: ignore[arg-type]
        "DESPACHO BI DF": lambda: get_despacho_bi_dataframe(**window_kw),  # type: ignore[arg-type]
        "DESPACHO MES": _run_dmes,
    }

    results: dict[str, object] = {}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="ExportWorker") as executor:
        future_to_name = {executor.submit(fn): name for name, fn in tasks.items()}
        for future in as_completed(future_to_name):
            name = future_to_name[future]
            try:
                res = future.result()
                results[name] = res
                if name == "DESPACHO MES":
                    logger.info("Exportación completada: DESPACHO MES -> %s", getattr(res, "name", res))
            except Exception as exc:
                logger.error("Fallo crítico en exportación %s: %s", name, exc)
                raise

    df_ventas = results["VENTAS BI DF"]  # type: ignore[assignment]
    df_despachos = results["DESPACHO BI DF"]  # type: ignore[assignment]
    ventas_path = export_ventas_mensual(
        df_ventas=df_ventas,
        df_despachos=df_despachos,
        years_back=years_back,
        **({"anio": cycle_period[0]} if cycle_period is not None else {}),
    )
    logger.info("Exportación completada: %s (hojas VENTAS y DESPACHOS, ventana móvil)", getattr(ventas_path, "name", ventas_path))

    try:
        record_daily_snapshot(corte_fecha=corte_fecha, **period_kw)
    except Exception as exc:
        logger.warning("No se pudo registrar snapshot diario en etl_daily_control: %s", exc)

    if is_fin_de_mes:
        close_month_and_export_historial(**period_kw, export_excel=False)

    try:
        ti_kw: dict[str, object] = {}
        if cycle_period is not None:
            ti_kw["target_month"] = cycle_period
        if corte_fecha:
            ti_kw["corte_fecha"] = corte_fecha
        if incluir_hasta:
            ti_kw["incluir_hasta"] = incluir_hasta
        if is_fin_de_mes:
            ti_kw["is_fin_de_mes"] = is_fin_de_mes
        ti_path = export_tablas_informe_parcial(**ti_kw)  # type: ignore[arg-type]
        logger.info("Exportación completada: %s (hojas parciales Tablas de informe)", getattr(ti_path, "name", ti_path))
    except Exception as exc:
        logger.warning("No se pudo exportar TABLAS_INFORME_BOT.xlsx: %s", exc)

    pending_periods = consume_historial_export_periods()
    if force_historial or (EnvConfig.EXPORT_HISTORIAL_AUTOMATICO and (pending_periods or is_fin_de_mes)):
        hist_path = export_historial_ventas(from_history=True)
        logger.info("Actualización histórica completada: %s -> %s", getattr(hist_path, "name", hist_path), hist_path)
    elif pending_periods or is_fin_de_mes:
        logger.info(
            "Período(s) cerrados y disponibles en SQL Server (dbo.vw_ventas_bi / dbo.vw_despacho_bi); "
            "export automático de HISTORIAL VENTAS.xlsx omitido (EXPORT_HISTORIAL_AUTOMATICO=false)."
        )

    logger.info("Todas las exportaciones completadas exitosamente en %.2fs", perf_counter() - t_exp)


_CLI_ALERT_COMMANDS = frozenset({
    "download-sap",
    "run-referencias",
    "run-cartera",
    "run-query",
    "run-proyeccion",
    "run-gd20",
    "run-ventas-bi",
    "run-despacho-bi",
    "run-despacho-mes",
    "export-historial",
    "export-tablas-informe",
    "load-historial",
    "close-month",
    "sync-views",
    "run-all",
})


def _notify_cli_error_safe(stage: str, error_message: str) -> None:
    try:
        from itacamba_reportes.core.notifications import notify_error_alert_from_env
        notify_error_alert_from_env(stage=stage, error_message=error_message)
    except Exception as mail_exc:
        logger.warning("No se pudo despachar alerta de error CLI (%s): %s", stage, mail_exc)


def run_all(
    force: bool = False,
    force_cartera: bool = False,
    is_fin_de_mes: bool = False,
    corte_fecha: str | None = None,
    fecha_desde: str | None = None,
    incluir_hasta: bool = False,
    download_sap: bool = False,
) -> int:
    t0 = perf_counter()
    logger.info("==================================================")
    logger.info("=== EJECUCIÓN GENERAL DE TODOS LOS PIPELINES   ===")
    logger.info("==================================================")
    target_month = resolve_effective_target_month(
        corte_fecha=corte_fecha,
        is_fin_de_mes=is_fin_de_mes,
        incluir_hasta=incluir_hasta,
    )
    ref_date = resolve_reference_date(corte_fecha=corte_fecha)

    def _step1_db_and_sap() -> None:
        verify_db_connection_and_schema()
        p_low, p_high, y_low, y_high, date_to_q = resolve_sap_period_bounds(
            fecha_desde=fecha_desde,
            corte_fecha=corte_fecha,
            incluir_hoy=bool(incluir_hasta or is_fin_de_mes),
        )
        download_all_sap_inputs(
            p_low=p_low,
            p_high=p_high,
            y_low=y_low,
            y_high=y_high,
            date_to_query=date_to_q,
        )

    def _step2_fixed() -> None:
        run_referencias(force=force)
        run_proyeccion(force=force)

    def _step3_cartera() -> None:
        run_cartera(force=force or force_cartera)

    def _step4_query() -> None:
        q_kw: dict[str, object] = {}
        if incluir_hasta:
            q_kw["incluir_hasta"] = incluir_hasta
        if target_month is not None:
            q_kw["target_month"] = target_month
        run_query(corte_fecha=corte_fecha, is_fin_de_mes=is_fin_de_mes, force=force, **q_kw)  # type: ignore[arg-type]
        dbi_kw: dict[str, object] = {"do_export": False, "is_closure": is_fin_de_mes}
        if target_month is not None:
            dbi_kw["target_month"] = target_month
        run_despacho_bi(**dbi_kw)  # type: ignore[arg-type]
        dmes_kw: dict[str, object] = {}
        if incluir_hasta:
            dmes_kw["incluir_hasta"] = incluir_hasta
        run_despacho_mes(corte_fecha=corte_fecha, is_fin_de_mes=is_fin_de_mes, do_export=False, **dmes_kw)  # type: ignore[arg-type]

    def _step5_gd20() -> None:
        g_kw: dict[str, object] = {}
        if fecha_desde:
            g_kw["fecha_desde"] = fecha_desde
        if incluir_hasta:
            g_kw["incluir_hasta"] = incluir_hasta
        run_gd20(is_fin_de_mes=is_fin_de_mes, corte_fecha=corte_fecha, force=force, **g_kw)  # type: ignore[arg-type]
        vbi_kw: dict[str, object] = {"do_export": False, "is_closure": is_fin_de_mes}
        if target_month is not None:
            vbi_kw["target_month"] = target_month
        run_ventas_bi(**vbi_kw)  # type: ignore[arg-type]

    def _step6_exports() -> None:
        exp_kw: dict[str, object] = {}
        if incluir_hasta:
            exp_kw["incluir_hasta"] = incluir_hasta
        export_all_reports_parallel(corte_fecha=corte_fecha, is_fin_de_mes=is_fin_de_mes, **exp_kw)  # type: ignore[arg-type]

    steps: list[tuple[int, str, object]] = []
    if download_sap:
        steps.append((1, "Verificación SQL y Descarga SAP", _step1_db_and_sap))
    else:
        logger.info("Ejecutando run-all SIN descarga SAP (agrega --con-sap para descargar GD20 y QUERY desde SAP).")
        check_sap_inputs_freshness()
    steps.extend([
        (2, "REFERENCIAS y PROYECCIÓN", _step2_fixed),
        (3, "CARTERA", _step3_cartera),
        (4, "QUERY + DESPACHO BI + DESPACHO MES", _step4_query),
        (5, "GD20 + VENTAS BI", _step5_gd20),
        (6, "EXPORTACIONES (En Paralelo)", _step6_exports),
    ])

    failed_stage: list[tuple[str, Exception]] = []
    ok = run_elt_cycle(
        steps,  # type: ignore[arg-type]
        on_step_error=lambda _n, name, _el, exc: failed_stage.append((name, exc)),
        is_closure=is_fin_de_mes,
        reference_date=ref_date,
    )
    if not ok:
        if failed_stage:
            stage_name, exc = failed_stage[0]
            _notify_cli_error_safe(f"CLI run-all: {stage_name}", str(exc))
        return 1

    logger.info("==================================================")
    logger.info("=== TODOS LOS PIPELINES COMPLETADOS EN %.2fs ===", perf_counter() - t0)
    logger.info("==================================================")
    return 0


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = list(sys.argv[1:])
    if not argv:
        argv = ["run-all"]
    elif len(argv) >= 2 and argv[0] == "run" and argv[1] == "all":
        argv = ["run-all"] + argv[2:]
    elif len(argv) >= 2 and argv[0] == "clean" and argv[1] == "db":
        argv = ["clean-db"] + argv[2:]
    elif len(argv) >= 2 and argv[0] == "init" and argv[1] == "db":
        argv = ["init-db"] + argv[2:]
    elif len(argv) >= 2 and argv[0] == "reset" and argv[1] == "db":
        argv = ["reset-db"] + argv[2:]
    elif len(argv) >= 2 and argv[0] == "test" and argv[1] == "db":
        argv = ["test-db"] + argv[2:]
    elif len(argv) >= 2 and argv[0] == "test" and argv[1] == "sap":
        argv = ["test-sap"] + argv[2:]
    elif argv and argv[0] in ("run_all", "all"):
        argv = ["run-all"] + argv[1:]
    elif argv and argv[0] in ("clean_db", "cleandb"):
        argv = ["clean-db"] + argv[1:]
    elif argv and argv[0] in ("init_db", "initdb"):
        argv = ["init-db"] + argv[1:]
    elif argv and argv[0] in ("reset_db", "resetdb"):
        argv = ["reset-db"] + argv[1:]
    elif argv and argv[0] in ("test_db", "testdb"):
        argv = ["test-db"] + argv[1:]
    elif argv and argv[0] in ("test_sap", "testsap"):
        argv = ["test-sap"] + argv[1:]

    parser = argparse.ArgumentParser(
        prog="itacamba-reportes",
        description="Pipeline ETL Database-First Itacamba Reportes.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("test-db", help="Verifica la conexión a SQL Server y muestra diagnóstico detallado.")
    p_test_sap = subparsers.add_parser("test-sap", help="Verifica la conexión a SAP GUI y realiza diagnóstico o prueba de descarga.")
    p_test_sap.add_argument(
        "--action",
        choices=["diagnostic", "launch", "login", "logout", "full-auth", "kill", "download", "batch", "validate-config"],
        default=None,
        help="Acción específica a ejecutar.",
    )
    p_test_sap.add_argument("--check-only", action="store_true", help="Solo verifica la conexión sin descargar.")
    p_test_sap.add_argument("--task", choices=["gd20", "zbcs", "query", "all", "batch", "cartera"], default=None, help="Tarea a descargar (gd20, zbcs, query, all, cartera).")
    p_test_sap.add_argument("--out-dir", default=None, help="Carpeta de destino para el archivo descargado.")
    p_test_sap.add_argument("--period-low", "-p", default=None, help="Periodo/mes inicio para GD20.")
    p_test_sap.add_argument("--period-high", default=None, help="Periodo/mes fin para GD20.")
    p_test_sap.add_argument("--year", "-y", default=None, help="Ejercicio / Año contable para GD20.")
    p_test_sap.add_argument("--date-from", default=None, help="Fecha inicio para Query (DD.MM.YYYY o YYYY-MM-DD).")
    p_test_sap.add_argument("--date-to", default=None, help="Fecha fin para Query (DD.MM.YYYY o YYYY-MM-DD).")
    p_test_sap.add_argument("--keep-open", action="store_true", help="Deja la sesión SAP abierta en Easy Access al finalizar.")
    p_test_sap.add_argument("--kill", action="store_true", help="Cierra procesos de SAPGUI/SAP Logon activos.")
    p_test_sap.add_argument("--launch", action="store_true", help="Inicia SAP Logon y conecta al ambiente automáticamente.")
    p_clean = subparsers.add_parser("clean-db", help="Limpia/vacia todas las tablas de la base de datos y resetea firmas de estado.")
    p_clean.add_argument("--force", "-y", action="store_true", help="Omite la confirmación interactiva.")
    p_clean.add_argument("--drop", action="store_true", help="Elimina las tablas por completo (DROP) en lugar de solo vaciarlas (TRUNCATE/DELETE).")
    p_clean.add_argument("--allow-closed", action="store_true", help="Permite ejecutar aunque existan períodos CERRADOS (CLOSED) en etl_period_control.")
    p_init = subparsers.add_parser("init-db", help="Aplica las migraciones Alembic pendientes y asegura todas las tablas y vistas BI.")
    p_init.add_argument("--reset-alembic", action="store_true", help="Reinicia tabla de versiones de Alembic para forzar ejecución limpia.")
    subparsers.add_parser("sync-views", help="Crea o actualiza en BD las vistas SQL oficiales para Power BI y Tablas de informe.")
    p_reset = subparsers.add_parser("reset-db", help="Elimina todas las tablas y recrea el esquema completo desde cero (migración base).")
    p_reset.add_argument("--force", "-y", action="store_true", help="Omite la confirmación interactiva.")
    p_reset.add_argument("--allow-closed", action="store_true", help="Permite ejecutar aunque existan períodos CERRADOS (CLOSED) en etl_period_control.")
    p_ref = subparsers.add_parser("run-referencias", help="Pipeline REFERENCIAS -> tablas int_ref_*.")
    p_ref.add_argument("--force", action="store_true", help="Fuerza re-ingesta ignorando cache.")
    p_cartera = subparsers.add_parser("run-cartera", help="Pipeline CARTERA -> stg_cartera + int_cartera.")
    p_cartera.add_argument("--force", action="store_true", help="Fuerza re-ingesta aunque el archivo no haya cambiado.")
    p_qry = subparsers.add_parser("run-query", help="Pipeline QUERY ZVCSD381 -> stg_query + int_query.")
    p_qry.add_argument("--fin-de-mes", action="store_true", help="Conserva las filas del día de corte para cierre.")
    p_qry.add_argument("--corte-fecha", default=None, help="Fecha de corte YYYY-MM-DD.")
    p_qry.add_argument("--force", action="store_true", help="Fuerza re-ingesta ignorando cache.")
    p_proy = subparsers.add_parser("run-proyeccion", help="Pipeline PROYECCIÓN -> stg_proyeccion.")
    p_proy.add_argument("--force", action="store_true", help="Fuerza re-ingesta ignorando cache.")

    p_gd20 = subparsers.add_parser("run-gd20", help="Pipeline GD20 (BASE PANEL) -> int_gd20 + int_ventas_bi.")
    p_gd20.add_argument("--fin-de-mes", action="store_true", help="Conserva las filas de la fecha actual para cierre.")
    p_gd20.add_argument("--incluir-hoy", action="store_true", help="Incluye la fecha de corte sin marcar cierre mensual.")
    p_gd20.add_argument("--force", action="store_true", help="Fuerza la ejecución completa (compatibilidad).")
    p_gd20.add_argument("--corte-fecha", default=None, help="Fecha de corte YYYY-MM-DD para excluir filas de esa fecha en adelante.")

    subparsers.add_parser("run-ventas-bi", help="Pipeline VENTAS BI -> tabla acumulativa int_ventas_bi y exporta.")
    subparsers.add_parser("run-despacho-bi", help="Pipeline DESPACHO BI -> tabla acumulativa int_despacho_bi y exporta.")
    p_dmes = subparsers.add_parser("run-despacho-mes", help="Pipeline DESPACHO MES -> resumen mensual y proyección.")
    p_dmes.add_argument("--fin-de-mes", action="store_true", help="Incluye todos los días hasta el cierre.")
    p_dmes.add_argument("--corte-fecha", default=None, help="Fecha de corte YYYY-MM-DD.")
    subparsers.add_parser("export-historial", help="Exporta HISTORIAL VENTAS.xlsx (hojas VENTAS y DESPACHOS) desde tablas acumulativas.")
    p_ti = subparsers.add_parser("export-tablas-informe", help="Exporta TABLAS_INFORME_BOT.xlsx (DESPACHO_MES2, RF INICIAL, RF PROYECCION cemento, PRECIO cerrado).")
    p_ti.add_argument("--fin-de-mes", action="store_true", help="Usa el día de corte como cierre.")
    p_ti.add_argument("--corte-fecha", default=None, help="Fecha de corte YYYY-MM-DD.")
    p_load_hist = subparsers.add_parser("load-historial", help="Importa HISTORIAL VENTAS.xlsx inicial hacia int_ventas_bi e int_despacho_bi.")
    p_load_hist.add_argument("--file", default=None, help="Ruta manual de HISTORIAL VENTAS.xlsx (por defecto PATH_HISTORIAL_VENTAS).")
    p_load_hist.add_argument("--before", default=None, help="Importar solo períodos anteriores a YYYY-MM (ej: 2026-12).")
    p_load_hist.add_argument("--replace-all", action="store_true", help="Reemplaza todo el histórico existente en BD.")
    p_load_hist.add_argument("--force-closed", action="store_true", help="Permite reemplazar explícitamente períodos ya cerrados (CLOSED).")
    p_close_m = subparsers.add_parser("close-month", help="Sella el mes en curso como CLOSED en etl_period_control y regenera HISTORIAL VENTAS.xlsx.")
    p_close_m.add_argument("--year", type=int, default=None, help="Año del período a consolidar.")
    p_close_m.add_argument("--month", type=int, default=None, help="Mes del período a consolidar (1..12).")

    p_all = subparsers.add_parser("run-all", help="Ejecuta todos los pipelines y exporta VENTAS.xlsx + DESPACHO_MES.xlsx.")
    p_all.add_argument("--fin-de-mes", action="store_true", help="Conserva las filas de la fecha actual para cierre.")
    p_all.add_argument("--force", action="store_true", help="Fuerza la ejecución completa (compatibilidad).")
    p_all.add_argument("--force-cartera", action="store_true", help="Fuerza re-ingesta de cartera ignorando cache.")
    p_all.add_argument("--corte-fecha", default=None, help="Fecha de corte YYYY-MM-DD para excluir filas de esa fecha en adelante.")
    p_all.add_argument("--fecha-desde", default=None, help="Fecha inicio YYYY-MM-DD (opcional para GD20 / descarga SAP).")
    p_all.add_argument("--incluir-hoy", action="store_true", help="Incluye la fecha de corte sin fin de mes.")
    p_all.add_argument("--con-sap", "--download-sap", dest="download_sap", action="store_true", help="Descarga GD20 y Query desde SAP antes de correr el ETL.")

    p_sap = subparsers.add_parser("download-sap", help="Descarga un reporte parametrizado desde SAP GUI.")
    p_sap.add_argument("--transaction", "-t", required=True, help="Código de transacción SAP (ej: gd20, zbcs, sq01).")
    p_sap.add_argument("--variant", "-v", default=None, help="Nombre de la variante guardada en SAP.")
    p_sap.add_argument("--ledger", "-l", default=None, help="Ledger contable (ej: VC).")
    p_sap.add_argument("--period-low", "-p", default=None, help="Periodo/mes inicio (ej: 9).")
    p_sap.add_argument("--period-high", default=None, help="Periodo/mes fin (ej: 9).")
    p_sap.add_argument("--year", "-y", default=None, help="Año de ejercicio contable (ej: 2026).")
    p_sap.add_argument("--date-from", default=None, help="Fecha inicio para transacciones tipo query/despachos.")
    p_sap.add_argument("--date-to", default=None, help="Fecha fin para transacciones tipo query/despachos.")
    p_sap.add_argument("--layout", default=None, help="Nombre de layout ALV (ej: //AVRILGD20).")
    p_sap.add_argument("--layout-row", type=int, default=None, help="Fila de layout ALV a seleccionar.")
    p_sap.add_argument("--filename", "-f", default="EXPORT", help="Nombre base del archivo a exportar.")
    p_sap.add_argument("--target-dir", "-d", default=None, help="Directorio destino donde ubicar el archivo.")
    p_sap.add_argument("--keep-open", action="store_true", help="Mantiene abierta la sesión SAP en Easy Access sin ejecutar /nex ni cerrar saplogon.exe.")

    subparsers.add_parser("ui", help="Inicia la interfaz gráfica de usuario en ventana de escritorio.")

    args = parser.parse_args(argv)

    try:
        if args.command == "ui":
            from itacamba_reportes.ui import launch_gui
            return launch_gui()

        if args.command == "download-sap":
            from itacamba_reportes.core.settings import EnvConfig
            from itacamba_reportes.sap import SapDownloadConfig, SapSessionManager, CONFIG_CARTERA, CONFIG_GD20, CONFIG_QUERY
            from itacamba_reportes.sap.actions import (
                execute_download_all_sap,
                execute_download_report,
                finalize_sap_session,
            )

            session_mgr = SapSessionManager()
            tx = (args.transaction or "").strip().lower()
            close_at_end = not bool(args.keep_open)

            if tx == "cartera":
                logger.warning("CARTERA.xlsx no cuenta con script SAP GUI automatizado; llega por correo automático a dinamicos/.")
                resolved_target_dir = args.target_dir or EnvConfig.require_cartera_path()
                CONFIG_CARTERA.to_download_config(target_dir=resolved_target_dir)
                return 1

            if tx in ("all", "batch", "todos"):
                execute_download_all_sap(
                    session_manager=session_mgr,
                    target_dir=args.target_dir,
                    period_gd20=args.period_low,
                    period_high_gd20=args.period_high,
                    year_gd20=args.year,
                    date_from_query=args.date_from,
                    date_to_query=args.date_to,
                    close_at_end=close_at_end,
                )
                return 0

            if tx in ("zvcsd381", "zbcs", "query"):
                q_dir, q_name = (args.target_dir, None) if args.target_dir else EnvConfig.resolve_sap_query_target()
                cfg = CONFIG_QUERY.to_download_config(
                    target_dir=q_dir,
                    date_from_override=args.date_from,
                    date_to_override=args.date_to,
                    period_override=args.period_low,
                )
                if q_name and (not args.filename or args.filename == "EXPORT"):
                    cfg.export_filename = q_name
                if args.variant:
                    cfg.variant = args.variant
                if args.layout_row is not None:
                    cfg.layout_row = args.layout_row
                if args.filename and args.filename != "EXPORT":
                    cfg.export_filename = args.filename
            elif tx == "gd20":
                gd20_dir, gd20_name = (args.target_dir, None) if args.target_dir else EnvConfig.resolve_sap_gd20_target()
                cfg = CONFIG_GD20.to_download_config(
                    target_dir=gd20_dir,
                    period_override=args.period_low,
                    period_high_override=args.period_high,
                    year_override=args.year,
                )
                if gd20_name and (not args.filename or args.filename == "EXPORT"):
                    cfg.export_filename = gd20_name
                if args.variant:
                    cfg.variant = args.variant
                if args.ledger:
                    cfg.ledger = args.ledger
                if args.layout:
                    cfg.layout_name = args.layout
                if args.layout_row is not None:
                    cfg.layout_row = args.layout_row
                if args.filename and args.filename != "EXPORT":
                    cfg.export_filename = args.filename
            else:
                resolved_target_dir = args.target_dir or EnvConfig.resolve_sap_gd20_target()[0]
                cfg = SapDownloadConfig(
                    transaction=args.transaction,
                    variant=args.variant,
                    ledger=args.ledger,
                    period_low=args.period_low,
                    period_high=args.period_high,
                    year_low=args.year,
                    date_from=args.date_from,
                    date_to=args.date_to,
                    layout_name=args.layout,
                    layout_row=args.layout_row,
                    export_filename=args.filename,
                    target_dir=resolved_target_dir,
                )

            session_mgr.ensure_connected_and_ready(auto_launch=True)
            try:
                execute_download_report(session_mgr, cfg)
            finally:
                finalize_sap_session(session_mgr, close_at_end=close_at_end)
            return 0

        if args.command == "test-db":
            from itacamba_reportes.core.db.connection import get_engine
            from sqlalchemy import text
            eng = get_engine()
            with eng.connect() as conn:
                row = conn.execute(text("SELECT @@SERVERNAME, DB_NAME(), SUSER_SNAME(), @@VERSION")).fetchone()
                logger.info("==================================================")
                logger.info("=== CONEXIÓN A BASE DE DATOS EXITOSA           ===")
                logger.info("==================================================")
                logger.info("Servidor SQL      : %s", row[0])
                logger.info("Base de Datos     : %s", row[1])
                logger.info("Usuario Conectado : %s", row[2])
                v_str = str(row[3]).splitlines()[0] if row[3] else "Desconocida"
                logger.info("Versión           : %s", v_str)
                logger.info("==================================================")
            return 0

        if args.command == "test-sap":
            root_dir = Path(__file__).resolve().parents[2]
            scripts_dir = root_dir / "scripts"
            if str(scripts_dir) not in sys.path:
                sys.path.insert(0, str(scripts_dir))
            from test_sap import main as run_test_sap
            test_args = []
            if getattr(args, "action", None):
                test_args.extend(["--action", args.action])
            if getattr(args, "check_only", False):
                test_args.append("--check-only")
            if getattr(args, "task", None):
                test_args.extend(["--task", args.task])
            if getattr(args, "out_dir", None):
                test_args.extend(["--out-dir", args.out_dir])
            if getattr(args, "period_low", None):
                test_args.extend(["--period-low", args.period_low])
            if getattr(args, "period_high", None):
                test_args.extend(["--period-high", args.period_high])
            if getattr(args, "year", None):
                test_args.extend(["--year", args.year])
            if getattr(args, "date_from", None):
                test_args.extend(["--date-from", args.date_from])
            if getattr(args, "date_to", None):
                test_args.extend(["--date-to", args.date_to])
            if getattr(args, "keep_open", False):
                test_args.append("--keep-open")
            if getattr(args, "kill", False):
                test_args.append("--kill")
            if getattr(args, "launch", False):
                test_args.append("--launch")
            return run_test_sap(test_args)

        if args.command == "init-db":
            upgrade_db(reset_alembic=getattr(args, "reset_alembic", False))
            return 0

        if args.command == "sync-views":
            from itacamba_reportes.core.db.schema import sync_bi_views
            sync_bi_views()
            return 0

        if args.command == "reset-db":
            from itacamba_reportes.core.db.schema import reset_db_from_scratch
            allow_closed = bool(getattr(args, "allow_closed", False))
            if not getattr(args, "force", False):
                confirm = input("ADVERTENCIA: Se ELIMINARAN todas las tablas y se recreará la BD desde cero. ¿Continuar? (s/N): ").strip().lower()
                if confirm not in ("s", "si", "y", "yes"):
                    logger.info("Operación cancelada por el usuario.")
                    return 0
            res = reset_db_from_scratch(reset_state=True, allow_closed=allow_closed)
            logger.info("Base de datos recreada desde cero (%s): %d tablas previas eliminadas.", res["revision"], len(res["dropped_tables"]))  # type: ignore[arg-type]
            return 0

        if args.command == "clean-db":
            from itacamba_reportes.core.db.schema import truncate_all_tables, drop_all_tables
            allow_closed = bool(getattr(args, "allow_closed", False))
            if not getattr(args, "force", False):
                accion = "ELIMINAR" if getattr(args, "drop", False) else "VACIAR"
                confirm = input(f"ADVERTENCIA: Se van a {accion} todas las tablas en la Base de Datos. ¿Continuar? (s/N): ").strip().lower()
                if confirm not in ("s", "si", "y", "yes"):
                    logger.info("Operación cancelada por el usuario.")
                    return 0
            if getattr(args, "drop", False):
                dropped = drop_all_tables(reset_state=True, allow_closed=allow_closed)
                logger.info("Base de datos reseteada: %d tablas eliminadas.", len(dropped))
            else:
                cleared = truncate_all_tables(reset_state=True, allow_closed=allow_closed)
                logger.info("Base de datos limpiada: %d tablas vaciadas.", len(cleared))
            return 0

        ensure_schema_current()

        if args.command == "run-referencias":
            run_referencias(force=getattr(args, "force", False))
        elif args.command == "run-cartera":
            run_cartera(force=getattr(args, "force", False))
        elif args.command == "run-query":
            run_query(is_fin_de_mes=args.fin_de_mes, corte_fecha=args.corte_fecha, force=getattr(args, "force", False))
        elif args.command == "run-proyeccion":
            run_proyeccion(force=getattr(args, "force", False))
        elif args.command == "run-gd20":
            gd20_kw: dict[str, object] = {}
            if getattr(args, "incluir_hoy", False):
                gd20_kw["incluir_hasta"] = True
            run_gd20(is_fin_de_mes=args.fin_de_mes, corte_fecha=args.corte_fecha, force=getattr(args, "force", False), **gd20_kw)  # type: ignore[arg-type]
            run_ventas_bi(is_closure=args.fin_de_mes)
        elif args.command == "run-ventas-bi":
            run_ventas_bi()
        elif args.command == "run-despacho-bi":
            run_despacho_bi()
        elif args.command == "run-despacho-mes":
            run_despacho_mes(is_fin_de_mes=args.fin_de_mes, corte_fecha=args.corte_fecha)
        elif args.command == "export-historial":
            export_historial_ventas(from_history=True)
        elif args.command == "export-tablas-informe":
            from itacamba_reportes.outputs.despacho_mes.export import export_tablas_informe_parcial
            export_tablas_informe_parcial(
                corte_fecha=getattr(args, "corte_fecha", None),
                is_fin_de_mes=bool(getattr(args, "fin_de_mes", False)),
            )
        elif args.command == "load-historial":
            only_before = None
            if args.before:
                parts = str(args.before).strip().split("-")
                if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
                    raise ValueError(f"Formato inválido para --before (esperado YYYY-MM): {args.before}")
                only_before = (int(parts[0]), int(parts[1]))
            res = load_historial_ventas_excel(
                file_path=Path(args.file) if args.file else None,
                only_before_period=only_before,
                replace_all=bool(args.replace_all),
                force_closed=bool(args.force_closed),
            )
            logger.info("Histórico cargado exitosamente: %s", res)
        elif args.command == "close-month":
            res = close_month_and_export_historial(anio=args.year, mes=args.month, export_excel=True)
            logger.info("Cierre mensual consolidado exitosamente: %s", res)
        elif args.command == "run-all":
            force_all = getattr(args, "force", False)
            force_c = getattr(args, "force_cartera", False)
            extra_kw: dict[str, object] = {}
            if getattr(args, "fecha_desde", None):
                extra_kw["fecha_desde"] = args.fecha_desde
            if getattr(args, "incluir_hoy", False):
                extra_kw["incluir_hasta"] = True
            if getattr(args, "download_sap", False):
                extra_kw["download_sap"] = True
            return run_all(force=force_all, force_cartera=force_c, is_fin_de_mes=args.fin_de_mes, corte_fecha=args.corte_fecha, **extra_kw)  # type: ignore[arg-type]
        return 0
    except Exception as exc:
        logger.exception("Error en ejecución de %s: %s", args.command, exc)
        if args.command in _CLI_ALERT_COMMANDS:
            _notify_cli_error_safe(f"CLI {args.command}", str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
