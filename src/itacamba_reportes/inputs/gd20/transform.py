from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from sqlalchemy import text

from itacamba_reportes.core.db.connection import engine, execute_sql_script

logger = logging.getLogger(__name__)

SQL_PATH = Path(__file__).parent / "transform.sql"


def transform_gd20(
    corte_fecha: date | str | None = None,
    is_fin_de_mes: bool = False,
    fecha_desde: date | str | None = None,
    incluir_hasta: bool = False,
) -> int:
    logger.info("Transformando stg_gd20 -> int_gd20 en Base de Datos...")
    sql_script = SQL_PATH.read_text(encoding="utf-8")

    start_iso: str | None = None
    if fecha_desde:
        start_str = fecha_desde if isinstance(fecha_desde, str) else fecha_desde.strftime("%Y-%m-%d")
        date.fromisoformat(start_str)
        start_iso = start_str

    end_excl_iso: str | None = None
    if corte_fecha:
        end_str = corte_fecha if isinstance(corte_fecha, str) else corte_fecha.strftime("%Y-%m-%d")
        end_date = date.fromisoformat(end_str)
        if incluir_hasta or is_fin_de_mes:
            end_date = end_date.fromordinal(end_date.toordinal() + 1)
        end_excl_iso = end_date.isoformat()

    if "/* DATE_FILTER */" in sql_script:
        # Compatibilidad con plantillas SQL externas de prueba
        date_parts = []
        if start_iso:
            date_parts.append(f"g.fe_contabilizacion >= '{start_iso}'")
        if end_excl_iso:
            date_parts.append(f"g.fe_contabilizacion < '{end_excl_iso}'")
        elif not is_fin_de_mes:
            date_parts.append("g.fe_contabilizacion < CAST(GETDATE() AS DATE)")
        date_filter = f"WHERE {' AND '.join(date_parts)}" if date_parts else ""
        sql_script = sql_script.replace("/* DATE_FILTER */", date_filter)
        params = {}
    else:
        params = {
            "has_fecha_desde": 1 if start_iso else 0,
            "fecha_desde": start_iso or "1900-01-01",
            "has_corte": 1 if end_excl_iso else 0,
            "fecha_corte_excl": end_excl_iso or "1900-01-01",
            "use_default_cutoff": 1 if (not end_excl_iso and not is_fin_de_mes) else 0,
        }

    with engine.begin() as conn:
        execute_sql_script(conn, sql_script, params)

    with engine.connect() as conn:
        rows = conn.execute(text("SELECT COUNT(*) FROM int_gd20")).scalar() or 0

    logger.info("Transformacion a int_gd20 completada: %d filas", rows)
    return rows
