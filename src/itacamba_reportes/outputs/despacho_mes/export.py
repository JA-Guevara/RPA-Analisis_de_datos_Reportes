from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
import logging
from pathlib import Path
import pandas as pd
from sqlalchemy import text

from itacamba_reportes.core.db.connection import engine
from itacamba_reportes.core.io.column_mappings import DESPACHO_MES_MAPPING, map_export_columns
from itacamba_reportes.core.io.exporter import ExcelReportExporter
from itacamba_reportes.core.settings import EnvConfig

logger = logging.getLogger(__name__)


def export_despacho_mes(
    corte_fecha: date | str | None = None,
    target_month: tuple[int, int] | None = None,
    timestamped: bool = False,
    incluir_hasta: bool = False,
    is_fin_de_mes: bool = False,
) -> Path:
    logger.info("Exportando DESPACHO MES a Excel...")

    rep_month = None
    rep_year = None
    if target_month:
        rep_year, rep_month = int(target_month[0]), int(target_month[1])
    elif corte_fecha:
        try:
            c_dt = date.fromisoformat(str(corte_fecha)[:10]) if isinstance(corte_fecha, str) else corte_fecha
            eff_dt = c_dt if (incluir_hasta or is_fin_de_mes) else (c_dt - timedelta(days=1))
            rep_month, rep_year = int(eff_dt.month), int(eff_dt.year)
        except Exception as exc:
            logger.warning("corte_fecha inválido al exportar DESPACHO MES (%r): %s", corte_fecha, exc)

    if rep_month is None or rep_year is None:
        # Detectar el mes y año real del lote de datos procesados (int_query o int_gd20)
        with engine.connect() as conn:
            try:
                is_mssql = getattr(conn.dialect, "name", "") == "mssql"
                top_clause = "TOP 1 " if is_mssql else ""
                limit_clause = "" if is_mssql else " LIMIT 1"
                row_q = conn.execute(text(f"SELECT {top_clause}mes, anio FROM [int_query] WHERE mes IS NOT NULL AND anio IS NOT NULL ORDER BY id DESC{limit_clause}")).fetchone()
                row_g = None if row_q else conn.execute(text(f"SELECT {top_clause}mes, anio FROM [int_gd20] WHERE mes IS NOT NULL AND anio IS NOT NULL ORDER BY id DESC{limit_clause}")).fetchone()
                row = row_q or row_g
                rep_month = int(row[0]) if row and row[0] else datetime.now().month
                rep_year = int(row[1]) if row and row[1] else datetime.now().year
            except Exception as exc:
                logger.warning("No se pudo inferir período de DESPACHO MES desde BD (%s); usando mes calendario actual.", exc)
                rep_month = datetime.now().month
                rep_year = datetime.now().year

    query = f"""
    SELECT 
        gerencia, equipo, departamento, localidad, centro_distribucion,
        producto, incoterms,
        {rep_month} AS mes,
        dia, codigo_cliente,
        rf, despacho_t, rf_ajustado_im, proyeccion,
        nombre_cliente, vendedor, tipo_venta, canal, semana2
    FROM int_despacho_mes
    ORDER BY dia, gerencia, equipo;
    """
    with engine.connect() as conn:
        df = pd.read_sql(query, conn)

    _, max_day = calendar.monthrange(rep_year, rep_month)
    days_clean = pd.to_numeric(df["dia"], errors="coerce").fillna(1).astype(int).clip(1, max_day)
    df["fecha"] = pd.to_datetime(
        {"year": rep_year, "month": rep_month, "day": days_clean},
        errors="coerce",
    ).dt.date

    # Renombrar y ordenar columnas usando el mapeo oficial de negocio (20 columnas)
    df = map_export_columns(df, DESPACHO_MES_MAPPING)
    logger.info("DESPACHO MES generado para exportación con %d columnas (esperadas: %d)", len(df.columns), len(DESPACHO_MES_MAPPING))

    out_dir, out_name = EnvConfig.require_out_despacho_mes_target()
    exporter = ExcelReportExporter(out_dir)
    return exporter.export(df, Path(out_name).stem, timestamped=timestamped)
