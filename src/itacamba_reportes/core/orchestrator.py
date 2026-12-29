from __future__ import annotations

from contextlib import contextmanager
import logging
import os
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Iterator

from sqlalchemy import text

from itacamba_reportes.core.audit.period_control import (
    cycle_period_coordination,
    finalize_cycle_period_transitions,
    reset_pending_historial_export,
)
from itacamba_reportes.core.db.connection import get_engine, set_engine
from itacamba_reportes.core.db.schema import ensure_schema_current
from itacamba_reportes.core.power import prevent_windows_sleep
from itacamba_reportes.core.settings import EnvConfig

logger = logging.getLogger(__name__)


def check_sap_inputs_freshness() -> dict[str, Any]:
    from itacamba_reportes.core.io.reader import FastExcelReader
    from itacamba_reportes.inputs.gd20.ingest import GD20_SPEC
    from itacamba_reportes.inputs.query.ingest import QUERY_SPEC

    info: dict[str, Any] = {
        "gd20": None,
        "query": None,
        "date_mismatch": False,
        "stale": False,
    }
    today = date.today()

    for key, spec, path_getter in (
        ("gd20", GD20_SPEC, EnvConfig.require_gd20_path),
        ("query", QUERY_SPEC, EnvConfig.require_query_path),
    ):
        try:
            resolved = FastExcelReader(spec, path_getter()).resolve_path()
            st = resolved.stat()
            mod_dt = datetime.fromtimestamp(st.st_mtime)
            info[key] = {
                "path": str(resolved),
                "name": resolved.name,
                "modified": mod_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "date": mod_dt.date().isoformat(),
                "size": int(st.st_size),
            }
            if mod_dt.date() < today:
                info["stale"] = True
        except Exception as exc:
            logger.debug("No se pudo inspeccionar frescura de insumo local %s: %s", key, exc)

    gd = info["gd20"]
    qr = info["query"]
    if gd and qr:
        logger.info(
            "Insumos SAP locales detectados: %s (mod. %s) | %s (mod. %s)",
            gd["name"],
            gd["modified"],
            qr["name"],
            qr["modified"],
        )
        if gd["date"] != qr["date"]:
            info["date_mismatch"] = True
            logger.warning(
                "DESFASE DE INSUMOS SAP LOCALES: %s (%s) y %s (%s) son de días distintos. "
                "Activa la descarga SAP (--con-sap o 'Descargar insumos desde SAP') para evitar cruzar ventas de un día con despachos de otro.",
                gd["name"],
                gd["modified"],
                qr["name"],
                qr["modified"],
            )
    elif gd or qr:
        present = gd or qr
        missing_lbl = "QUERY.xlsx" if gd else "GD20.xlsx"
        logger.warning(
            "Solo se encontró %s (mod. %s) localmente; falta %s.",
            present["name"],
            present["modified"],
            missing_lbl,
        )

    if info["stale"]:
        logger.warning(
            "Al menos un insumo SAP local (GD20/QUERY) tiene fecha anterior a hoy (%s). "
            "Si esperabas datos frescos del día, ejecuta con descarga SAP habilitada.",
            today.isoformat(),
        )
    return info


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
        except ValueError as exc:
            logger.warning("corte_fecha inválido (%r) al resolver período SAP: %s", corte_fecha, exc)

    dt_hasta_eff = dt_hasta if incluir_hoy else (dt_hasta - timedelta(days=1))
    dt_desde = dt_hasta_eff.replace(day=1)
    if fecha_desde:
        try:
            dt_desde = datetime.fromisoformat(str(fecha_desde))
            if not incluir_hoy:
                dt_hasta_eff = max(dt_desde, dt_hasta - timedelta(days=1))
        except ValueError as exc:
            logger.warning("fecha_desde inválido (%r) al resolver período SAP: %s", fecha_desde, exc)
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


def resolve_effective_target_month(
    *,
    corte_fecha: date | str | None = None,
    is_fin_de_mes: bool = False,
    incluir_hasta: bool = False,
) -> tuple[int, int] | None:
    if not corte_fecha:
        return None
    raw = str(corte_fecha).strip()[:10]
    try:
        dt = date.fromisoformat(raw)
    except ValueError as exc:
        logger.warning("corte_fecha inválido (%r) al calcular período objetivo: %s", corte_fecha, exc)
        return None
    eff_dt = dt if (incluir_hasta or is_fin_de_mes) else (dt - timedelta(days=1))
    return int(eff_dt.year), int(eff_dt.month)


def resolve_reference_date(
    *,
    corte_fecha: date | str | None = None,
) -> date | None:
    if not corte_fecha:
        return None
    try:
        return date.fromisoformat(str(corte_fecha).strip()[:10])
    except ValueError:
        return None


@contextmanager
def _local_cycle_file_lock() -> Iterator[None]:
    lock_path = EnvConfig.PROJECT_ROOT / "storage" / "state" / "elt_cycle.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+", encoding="utf-8")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError as exc:
                raise RuntimeError(
                    "Ya existe otra ejecución del bot en curso en este equipo (bloqueo local activo)."
                ) from exc
        else:
            import fcntl
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError as exc:
                raise RuntimeError(
                    "Ya existe otra ejecución del bot en curso en este equipo (bloqueo local activo)."
                ) from exc
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception as exc:
                logger.debug("No se pudo liberar archivo lock local: %s", exc)
        fh.close()


@contextmanager
def pipeline_cycle_lock(
    lock_name: str = "Itacamba_Reportes_ELT_Cycle",
    *,
    eng: Any | None = None,
) -> Iterator[None]:
    import itacamba_reportes.core.db.connection as conn_mod

    with _local_cycle_file_lock():
        target_eng = eng or conn_mod._engine
        if target_eng is None and EnvConfig.DATABASE_URL:
            try:
                target_eng = get_engine()
            except Exception as exc:
                logger.debug("Omitiendo sp_getapplock previo al Paso 1 por error de conexión: %s", exc)
                target_eng = None

        is_mssql = target_eng is not None and getattr(getattr(target_eng, "dialect", None), "name", "") == "mssql"
        if not is_mssql:
            yield
            return

        lock_conn = None
        lock_acquired = False
        try:
            auto_eng = target_eng.execution_options(isolation_level="AUTOCOMMIT")
            lock_conn = auto_eng.connect()
            rc = lock_conn.execute(
                text(
                    "DECLARE @rc INT; "
                    "EXEC @rc = sp_getapplock @Resource = :res, @LockMode = 'Exclusive', "
                    "@LockOwner = 'Session', @LockTimeout = 0; "
                    "SELECT @rc;"
                ),
                {"res": lock_name},
            ).scalar()
            if rc is not None and int(rc) < 0:
                raise RuntimeError(
                    f"Ya existe otra ejecución del bot en curso sobre SQL Server (sp_getapplock rc={rc})."
                )
            lock_acquired = True
        except RuntimeError:
            if lock_conn is not None:
                lock_conn.close()
            raise
        except Exception as exc:
            logger.debug("No se pudo adquirir sp_getapplock previo al Paso 1 (%s); se continuará bajo lock local.", exc)
            if lock_conn is not None:
                try:
                    lock_conn.close()
                except Exception as close_exc:
                    logger.debug("Error cerrando conexión fallida de sp_getapplock: %s", close_exc)
                lock_conn = None

        try:
            yield
        finally:
            if lock_conn is not None:
                if lock_acquired:
                    try:
                        lock_conn.execute(
                            text("EXEC sp_releaseapplock @Resource = :res, @LockOwner = 'Session';"),
                            {"res": lock_name},
                        )
                    except Exception as exc:
                        logger.warning("No se pudo liberar sp_releaseapplock (%s): %s", lock_name, exc)
                try:
                    lock_conn.close()
                except Exception as exc:
                    logger.debug("Error cerrando conexión de lock SQL: %s", exc)


def run_elt_cycle(
    steps: list[tuple[int, str, Callable[[], None]]],
    *,
    should_stop: Callable[[], bool] | None = None,
    on_step_start: Callable[[int, str], None] | None = None,
    on_step_success: Callable[[int, str, float], None] | None = None,
    on_step_error: Callable[[int, str, float, Exception], None] | None = None,
    on_cancelled: Callable[[int, str], None] | None = None,
    is_closure: bool = False,
    reference_date: date | None = None,
    grace_days: int | None = None,
) -> bool:
    reset_pending_historial_export()
    finalized_transitions = False
    with prevent_windows_sleep(keep_display=True), pipeline_cycle_lock(), cycle_period_coordination():
        for step_num, step_name, step_fn in steps:
            if should_stop is not None and should_stop():
                logger.warning("Ejecución cancelada antes de iniciar el paso %d (%s)", step_num, step_name)
                if on_cancelled is not None:
                    on_cancelled(step_num, step_name)
                return False

            if step_num >= 6 and not finalized_transitions:
                finalize_cycle_period_transitions(
                    is_closure=is_closure,
                    grace_days=grace_days,
                    reference_date=reference_date,
                )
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
            finalize_cycle_period_transitions(
                is_closure=is_closure,
                grace_days=grace_days,
                reference_date=reference_date,
            )

    return True
