from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any, Callable

from sqlalchemy import text

from itacamba_reportes.core.audit.period_control import (
    cycle_period_coordination,
    finalize_cycle_period_transitions,
    reset_pending_historial_export,
)
from itacamba_reportes.core.db.connection import get_engine, set_engine
from itacamba_reportes.core.db.schema import ensure_schema_current
from itacamba_reportes.core.settings import EnvConfig

logger = logging.getLogger(__name__)


def verify_db_connection_and_schema() -> None:
    try:
        eng = get_engine()
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as first_exc:
        logger.warning("Conexión SQL en caché expiró (%s). Reiniciando pool y reintentando...", first_exc)
        set_engine(None)
        eng = get_engine()
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
    ensure_schema_current()


def resolve_sap_period_bounds(
    fecha_desde: str | None = None,
    corte_fecha: str | None = None,
    incluir_hoy: bool = True,
) -> tuple[str, str, str, str, str]:
    dt_hasta = datetime.now()
    if corte_fecha:
        try:
            dt_hasta = datetime.fromisoformat(str(corte_fecha))
        except ValueError:
            pass

    dt_hasta_eff = dt_hasta if incluir_hoy else (dt_hasta - timedelta(days=1))
    dt_desde = dt_hasta_eff.replace(day=1)
    if fecha_desde:
        try:
            dt_desde = datetime.fromisoformat(str(fecha_desde))
            if not incluir_hoy:
                dt_hasta_eff = max(dt_desde, dt_hasta - timedelta(days=1))
        except ValueError:
            pass
    if dt_hasta_eff.year != dt_desde.year and dt_desde.month > dt_hasta_eff.month:
        logger.warning(
            "Rango SAP GD20 cruza cambio de año (%s -> %s); ajustando período GD20 al ejercicio %04d (1..%d) para evitar intervalo inválido LOW > HIGH.",
            dt_desde.strftime("%Y-%m-%d"),
            dt_hasta_eff.strftime("%Y-%m-%d"),
            dt_hasta_eff.year,
            dt_hasta_eff.month,
        )
        p_low = "1"
        p_high = str(dt_hasta_eff.month)
        y_low = str(dt_hasta_eff.year)
        y_high = str(dt_hasta_eff.year)
    else:
        p_low = str(dt_desde.month)
        p_high = str(dt_hasta_eff.month) if dt_hasta_eff >= dt_desde else p_low
        y_low = str(dt_desde.year)
        y_high = str(dt_hasta_eff.year) if dt_hasta_eff >= dt_desde else y_low

    date_to_sap = dt_hasta_eff.strftime("%d.%m.%Y")
    return p_low, p_high, y_low, y_high, date_to_sap


def download_all_sap_inputs(
    *,
    p_low: str,
    p_high: str,
    y_low: str,
    y_high: str,
    date_to_query: str,
    sap_lock: Any | None = None,
) -> dict[str, Any]:
    from itacamba_reportes.sap.actions import execute_download_all_sap

    gd20_dir, _ = EnvConfig.resolve_sap_gd20_target()
    query_dir, _ = EnvConfig.resolve_sap_query_target()
    for label_key, sap_dir in (("PATH_IN_GD20", gd20_dir), ("PATH_IN_QUERY", query_dir)):
        try:
            sap_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise PermissionError(
                f"No se pudo acceder o crear la carpeta de {label_key} ('{sap_dir}') para descargar SAP: {exc}."
            ) from exc

    logger.info(
        "Ejecutando descarga previa automatizada en SAP (GD20 Ejercicio %s..%s, Período %s..%s + Query hasta %s)...",
        y_low,
        y_high,
        p_low,
        p_high,
        date_to_query,
    )

    if sap_lock is not None:
        with sap_lock:
            return execute_download_all_sap(
                target_dir=None,
                period_gd20=p_low,
                period_high_gd20=p_high,
                year_gd20=y_low,
                year_high_gd20=y_high,
                date_to_query=date_to_query,
                close_at_end=True,
            )

    return execute_download_all_sap(
        target_dir=None,
        period_gd20=p_low,
        period_high_gd20=p_high,
        year_gd20=y_low,
        year_high_gd20=y_high,
        date_to_query=date_to_query,
        close_at_end=True,
    )


def run_elt_cycle(
    steps: list[tuple[int, str, Callable[[], None]]],
    *,
    should_stop: Callable[[], bool] | None = None,
    on_step_start: Callable[[int, str], None] | None = None,
    on_step_success: Callable[[int, str, float], None] | None = None,
    on_step_error: Callable[[int, str, float, Exception], None] | None = None,
    on_cancelled: Callable[[int, str], None] | None = None,
    is_closure: bool = False,
) -> bool:
    reset_pending_historial_export()
    finalized_transitions = False
    with cycle_period_coordination():
        for step_num, step_name, step_fn in steps:
            if should_stop is not None and should_stop():
                logger.warning("Ejecución cancelada antes de iniciar el paso %d (%s)", step_num, step_name)
                if on_cancelled is not None:
                    on_cancelled(step_num, step_name)
                return False

            if step_num >= 6 and not finalized_transitions:
                finalize_cycle_period_transitions(is_closure=is_closure)
                finalized_transitions = True

            if on_step_start is not None:
                on_step_start(step_num, step_name)
            logger.info("--> Iniciando Paso %d: %s...", step_num, step_name)

            t_start = time.perf_counter()
            try:
                step_fn()
                elapsed = time.perf_counter() - t_start
                logger.info("✓ Paso %d [%s] completado con éxito en %.2fs", step_num, step_name, elapsed)
                if on_step_success is not None:
                    on_step_success(step_num, step_name, elapsed)
            except Exception as exc:
                elapsed = time.perf_counter() - t_start
                logger.error("✕ FALLO CRÍTICO EN PASO %d (%s): %s", step_num, step_name, exc, exc_info=True)
                if on_step_error is not None:
                    on_step_error(step_num, step_name, elapsed, exc)
                return False

        if not finalized_transitions:
            finalize_cycle_period_transitions(is_closure=is_closure)

    return True
