from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path
from sqlalchemy import text
from sqlalchemy.engine import Engine

from itacamba_reportes.core.db.connection import engine, execute_sql_script, get_engine

logger = logging.getLogger(__name__)

SQL_PATH = Path(__file__).parent / "transform.sql"


def resolve_dia_corte(
    dia_corte: int | None = None,
    corte_fecha: date | str | None = None,
    is_fin_de_mes: bool = False,
    incluir_hasta: bool = False,
) -> int:
    if dia_corte is not None:
        return int(dia_corte)
    if corte_fecha:
        c_str = corte_fecha if isinstance(corte_fecha, str) else corte_fecha.strftime("%Y-%m-%d")
        c_dt = date.fromisoformat(c_str)
        if incluir_hasta or is_fin_de_mes:
            return c_dt.day + 1
        last_included = c_dt - timedelta(days=1)
        return last_included.day + 1
    if is_fin_de_mes:
        return 32
    last_included = date.today() - timedelta(days=1)
    return last_included.day + 1


def transform_despacho_mes(
    dia_corte: int | None = None,
    corte_fecha: date | str | None = None,
    is_fin_de_mes: bool = False,
    incluir_hasta: bool = False,
) -> int:
    from itacamba_reportes.core.audit.period_control import infer_dominant_period
    from itacamba_reportes.core.orchestrator import resolve_effective_target_month
    from itacamba_reportes.inputs.proyeccion.ingest import validate_proyeccion_period

    logger.info("Transformando DESPACHO MES con unión vertical (Real + Proyección)...")
    resolved_dia = resolve_dia_corte(
        dia_corte=dia_corte,
        corte_fecha=corte_fecha,
        is_fin_de_mes=is_fin_de_mes,
        incluir_hasta=incluir_hasta,
    )
    active_eng = engine if isinstance(engine, Engine) else get_engine()
    eff_period = resolve_effective_target_month(
        corte_fecha=corte_fecha,
        is_fin_de_mes=is_fin_de_mes,
        incluir_hasta=incluir_hasta,
    ) or infer_dominant_period("int_query", eng=active_eng)
    if eff_period is None:
        ref_dt = date.today() if is_fin_de_mes else (date.today() - timedelta(days=1))
        eff_period = (ref_dt.year, ref_dt.month)
    validate_proyeccion_period(eff_period[0], eff_period[1], eng=active_eng)

    sql_script = SQL_PATH.read_text(encoding="utf-8")
    if "/* DIA_CORTE */" in sql_script:
        sql_script = sql_script.replace("/* DIA_CORTE */", str(resolved_dia))
        sql_params = {}
    else:
        sql_params = {
            "dia_corte": int(resolved_dia),
            "anio_corte": int(eff_period[0]),
            "mes_corte": int(eff_period[1]),
        }

    with active_eng.begin() as conn:
        execute_sql_script(conn, sql_script, sql_params)

    with active_eng.connect() as conn:
        rows = conn.execute(text("SELECT COUNT(*) FROM int_despacho_mes")).scalar() or 0
        excluded_cement = conn.execute(text("""
            SELECT COUNT(*) FROM (
                SELECT DISTINCT UPPER(LTRIM(RTRIM(material))) AS prod FROM int_query WHERE UPPER(material) LIKE '%CEMENTO%'
                UNION
                SELECT DISTINCT UPPER(LTRIM(RTRIM(material))) AS prod FROM stg_proyeccion WHERE UPPER(material) LIKE '%CEMENTO%'
            ) u
            WHERE u.prod NOT IN (
                SELECT UPPER(LTRIM(RTRIM(producto)))
                FROM [int_ref_producto_despacho_mes]
                WHERE producto IS NOT NULL AND LTRIM(RTRIM(producto)) <> ''
            )
        """)).scalar() or 0
        if excluded_cement > 0:
            logger.warning(
                "DESPACHO MES: %d material(es) con 'CEMENTO' fuera de la hoja ProductosDespachoMes; revisar si ingresó un SKU nuevo.",
                excluded_cement,
            )
        fallback_rows = conn.execute(text(
            "SELECT COUNT(*) FROM [int_despacho_mes] "
            "WHERE gerencia = 'OTROS' OR canal = 'OTROS' OR equipo = 'No encontrado' OR vendedor = 'Prospecto'"
        )).scalar() or 0
        if fallback_rows > 0:
            logger.warning("DESPACHO MES: %d fila(s) con valores sin homologar (OTROS / No encontrado / Prospecto).", fallback_rows)

    logger.info("DESPACHO MES generado exitosamente (dia_corte=%d): %d filas agregadas", resolved_dia, rows)
    return rows
