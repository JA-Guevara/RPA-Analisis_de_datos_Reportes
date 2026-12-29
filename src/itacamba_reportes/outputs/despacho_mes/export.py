from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta
import logging
from pathlib import Path
import pandas as pd
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from itacamba_reportes.core.db.connection import engine, get_engine
from itacamba_reportes.core.io.column_mappings import DESPACHO_MES_MAPPING, map_export_columns
from itacamba_reportes.core.io.exporter import ExcelReportExporter
from itacamba_reportes.core.settings import EnvConfig

logger = logging.getLogger(__name__)


def _resolve_despacho_mes_period(
    active_eng: Engine,
    corte_fecha: date | str | None = None,
    target_month: tuple[int, int] | None = None,
    incluir_hasta: bool = False,
    is_fin_de_mes: bool = False,
) -> tuple[int, int]:
    if target_month:
        return int(target_month[0]), int(target_month[1])
    if corte_fecha:
        try:
            c_dt = date.fromisoformat(str(corte_fecha)[:10]) if isinstance(corte_fecha, str) else corte_fecha
            eff_dt = c_dt if (incluir_hasta or is_fin_de_mes) else (c_dt - timedelta(days=1))
            return int(eff_dt.year), int(eff_dt.month)
        except Exception as exc:
            logger.warning("corte_fecha inválido al exportar DESPACHO MES (%r): %s", corte_fecha, exc)

    with active_eng.connect() as conn:
        try:
            is_mssql = getattr(conn.dialect, "name", "") == "mssql"
            top_clause = "TOP 1 " if is_mssql else ""
            limit_clause = "" if is_mssql else " LIMIT 1"
            insp = inspect(conn)
            dm_cols = {c["name"].lower() for c in insp.get_columns("int_despacho_mes")} if insp.has_table("int_despacho_mes") else set()
            row = None
            if {"anio", "mes"}.issubset(dm_cols):
                row = conn.execute(
                    text(f"SELECT {top_clause}mes, anio FROM [int_despacho_mes] WHERE mes IS NOT NULL AND anio IS NOT NULL ORDER BY id DESC{limit_clause}")
                ).fetchone()
            if not row:
                row = conn.execute(
                    text(f"SELECT {top_clause}mes, anio FROM [int_query] WHERE mes IS NOT NULL AND anio IS NOT NULL ORDER BY id DESC{limit_clause}")
                ).fetchone()
            if not row:
                row = conn.execute(
                    text(f"SELECT {top_clause}mes, anio FROM [int_gd20] WHERE mes IS NOT NULL AND anio IS NOT NULL ORDER BY id DESC{limit_clause}")
                ).fetchone()
            rep_month = int(row[0]) if row and row[0] else datetime.now().month
            rep_year = int(row[1]) if row and row[1] else datetime.now().year
            return rep_year, rep_month
        except Exception as exc:
            logger.warning("No se pudo inferir período de DESPACHO MES desde BD (%s); usando mes calendario actual.", exc)
            now = datetime.now()
            return now.year, now.month


def get_despacho_mes_dataframe(
    corte_fecha: date | str | None = None,
    target_month: tuple[int, int] | None = None,
    incluir_hasta: bool = False,
    is_fin_de_mes: bool = False,
) -> pd.DataFrame:
    active_eng = engine if isinstance(engine, Engine) else get_engine()
    rep_year, rep_month = _resolve_despacho_mes_period(
        active_eng,
        corte_fecha=corte_fecha,
        target_month=target_month,
        incluir_hasta=incluir_hasta,
        is_fin_de_mes=is_fin_de_mes,
    )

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
    with active_eng.connect() as conn:
        df = pd.read_sql(query, conn)

    if "tipo_venta" in df.columns:
        mask_ag = df["tipo_venta"].astype("string").str.upper().str.contains("AGENCIA", na=False)
        if mask_ag.any():
            df.loc[mask_ag, "tipo_venta"] = "VENTA INDIRECTA"

    _, max_day = calendar.monthrange(rep_year, rep_month)
    days_clean = pd.to_numeric(df["dia"], errors="coerce").fillna(1).astype(int).clip(1, max_day)
    df["fecha"] = pd.to_datetime(
        {"year": rep_year, "month": rep_month, "day": days_clean},
        errors="coerce",
    ).dt.date

    return map_export_columns(df, DESPACHO_MES_MAPPING)


def export_despacho_mes(
    corte_fecha: date | str | None = None,
    target_month: tuple[int, int] | None = None,
    timestamped: bool = False,
    incluir_hasta: bool = False,
    is_fin_de_mes: bool = False,
    return_df: bool = False,
) -> Path | tuple[Path, pd.DataFrame]:
    logger.info("Exportando DESPACHO MES a Excel (hoja DESPACHO_MES)...")
    df = get_despacho_mes_dataframe(
        corte_fecha=corte_fecha,
        target_month=target_month,
        incluir_hasta=incluir_hasta,
        is_fin_de_mes=is_fin_de_mes,
    )
    logger.info("DESPACHO MES generado para exportación con %d columnas (esperadas: %d)", len(df.columns), len(DESPACHO_MES_MAPPING))

    out_dir, out_name = EnvConfig.require_out_despacho_mes_target()
    exporter = ExcelReportExporter(out_dir)
    path = exporter.export(df, Path(out_name).stem, timestamped=timestamped, sheet_name="DESPACHO_MES")
    if return_df:
        return path, df
    return path
