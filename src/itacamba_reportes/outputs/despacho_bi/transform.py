from __future__ import annotations

import logging
from pathlib import Path
from sqlalchemy import text
from sqlalchemy.engine import Engine

from itacamba_reportes.core.audit.period_control import (
    ensure_period_writable,
    infer_dominant_period,
    mark_historial_export_needed,
    prepare_period_transition,
    update_open_period_metrics,
)
from itacamba_reportes.core.db.connection import engine, execute_sql_script, get_engine

logger = logging.getLogger(__name__)

SQL_PATH = Path(__file__).parent / "transform.sql"


def transform_despacho_bi(
    is_closure: bool = False,
    target_month: tuple[int, int] | None = None,
) -> int:
    logger.info("Actualizando DESPACHO BI en tabla acumulativa int_despacho_bi (solo mes activo)...")
    active_eng = engine if isinstance(engine, Engine) else get_engine()

    if target_month is not None:
        target_anio, target_mes = int(target_month[0]), int(target_month[1])
        dominant = infer_dominant_period("int_query", eng=active_eng)
        if dominant is not None and dominant != (target_anio, target_mes):
            logger.warning(
                "DESPACHO BI: int_query domina %04d-%02d pero el período objetivo del ciclo es %04d-%02d.",
                dominant[0],
                dominant[1],
                target_anio,
                target_mes,
            )
    else:
        period = infer_dominant_period("int_query", eng=active_eng)
        if period is None:
            logger.warning("int_query esta vacio o sin periodo valido; omitiendo int_despacho_bi.")
            return 0
        target_anio, target_mes = period

    ensure_period_writable(target_anio, target_mes, eng=active_eng)

    sql_script = SQL_PATH.read_text(encoding="utf-8")
    if "/* ANIO_CORTE */" in sql_script or "/* MES_CORTE */" in sql_script:
        sql_script = (
            sql_script
            .replace("/* ANIO_CORTE */", str(int(target_anio)))
            .replace("/* MES_CORTE */", str(int(target_mes)))
        )
        sql_params = {}
    else:
        sql_params = {"anio_corte": int(target_anio), "mes_corte": int(target_mes)}

    promoted_prev: tuple[int, int] | None = None
    with active_eng.begin() as conn:
        ensure_period_writable(target_anio, target_mes, conn=conn)
        execute_sql_script(conn, sql_script, sql_params)
        promoted_prev = prepare_period_transition(
            target_anio,
            target_mes,
            is_closure=is_closure,
            conn=conn,
            defer_historial_mark=True,
        )
        update_open_period_metrics(target_anio, target_mes, conn=conn)

    if promoted_prev is not None:
        mark_historial_export_needed(promoted_prev)

    with active_eng.connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT COUNT(*),
                       COALESCE(SUM(despacho_t), 0),
                       COALESCE(SUM(traslados_t), 0),
                       SUM(CASE WHEN canal = 'OTROS' OR vendedor = 'OTROS' OR equipo = 'OTROS' THEN 1 ELSE 0 END)
                FROM [int_despacho_bi]
                WHERE anio = :y AND mes = :m
                """
            ),
            {"y": target_anio, "m": target_mes},
        ).fetchone()
        rows = int(row[0]) if row and row[0] else 0
        tot_desp = float(row[1]) if row and row[1] else 0.0
        tot_tras = float(row[2]) if row and row[2] else 0.0
        otros_cnt = int(row[3]) if row and row[3] else 0

    logger.info(
        "DESPACHO BI (%04d-%02d) actualizado en int_despacho_bi: %d filas | despacho_t=%.2f | traslados_t=%.2f | sin_homologar(OTROS)=%d",
        target_anio,
        target_mes,
        rows,
        tot_desp,
        tot_tras,
        otros_cnt,
    )
    return rows
