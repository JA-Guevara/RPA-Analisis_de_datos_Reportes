from __future__ import annotations

import logging
from datetime import datetime
from time import perf_counter
from sqlalchemy import text
from sqlalchemy.engine import Engine

from itacamba_reportes.core.audit.period_control import (
    infer_dominant_period,
    prepare_period_transition,
    update_open_period_metrics,
)
from itacamba_reportes.core.db.connection import engine, get_engine

logger = logging.getLogger(__name__)

# Columnas SAP de origen vs Columnas calculadas derivadas
SOURCE_COLS = (
    "ejercicio", "sociedad", "organizacion_ventas", "centro", "division", "oficina_ventas",
    "canal_distribucion", "sector", "numero_cuenta", "centro_beneficio", "material",
    "unidad_medida_base", "periodo_contable", "clave_pais", "region_sap", "poblacion_sap",
    "grupo_vendedores", "pagador", "emisor_solicitante", "customer_bill_to", "destinatario",
    "grupo_clientes_2", "atributo_6", "atributo_7", "atributo_10", "clase_factura",
    "nombre_usuario", "texto", "numero_documento", "cantidad", "moneda_sociedad",
    "fe_contabilizacion", "fecha_entrada", "fecha_valor", "documento_comercial",
    "hora_entrada", "moneda_transaccion", "clave_moneda_transaccion", "moneda_fuerte",
    "clave_moneda_fuerte", "numero_doc_referencia", "numero_documento_2", "incoterms",
    "incoterms_parte_2", "clase_documento", "cond_pago", "dias_1", "numero_transporte", "e",
)

DERIVED_COLS = (
    "tipo_embalaje", "nombre_producto", "volumen_toneladas", "nombre_pagador",
    "nombre_solicitante", "vendedor_sap", "vendedor", "vendedor_ok", "gerencia", "equipo",
    "canal", "sub_canal", "dia", "mes", "anio", "tipo_venta", "localidad", "provincia",
    "dpto", "region_m", "ingreso_bruto", "dpto_pagador", "localidad_pagador",
    "codigo_cliente", "bonificaciones", "centro_distribucion", "zona_entrega", "nombre_destinatario",
)

BUSINESS_COLS = SOURCE_COLS + DERIVED_COLS


def _infer_gd20_period(active_eng: Engine) -> tuple[int, int] | None:
    period = infer_dominant_period("int_gd20", eng=active_eng)
    if period is not None:
        return period
    with active_eng.connect() as conn:
        row = conn.execute(
            text(
                "SELECT ejercicio, periodo_contable, COUNT(*) AS cnt "
                "FROM [int_gd20] "
                "WHERE ejercicio IS NOT NULL AND periodo_contable IS NOT NULL "
                "GROUP BY ejercicio, periodo_contable "
                "ORDER BY cnt DESC, ejercicio DESC, periodo_contable DESC"
            )
        ).fetchone()
    if row and row[0] is not None and row[1] is not None:
        return int(row[0]), int(row[1])
    return None


def _insert_ventas_bi_sql(conn: object, valid_from: datetime) -> None:
    cols_sql = ", ".join(f"[{c}]" for c in BUSINESS_COLS)
    conn.execute(  # type: ignore[attr-defined]
        text(
            f"INSERT INTO [int_ventas_bi] ("
            f"{cols_sql}, [version], [is_current], [valid_from], [valid_to], [cd_status]"
            f") "
            f"SELECT {cols_sql}, 1, 1, :valid_from, NULL, 'PENDING' "
            f"FROM [int_gd20]"
        ),
        {"valid_from": valid_from},
    )


def transform_ventas_bi_month(force_rebuild: bool = False, is_closure: bool = False) -> int:
    _ = force_rebuild
    t0 = perf_counter()
    logger.info("Cargando capa mensual volátil en int_ventas_bi (SQL directo, mes en curso)...")
    active_eng = engine if isinstance(engine, Engine) else get_engine()

    with active_eng.connect() as conn:
        stats = conn.execute(
            text(
                "SELECT COUNT(*), "
                "COALESCE(SUM(volumen_toneladas), 0), "
                "COALESCE(SUM(ingreso_bruto), 0) "
                "FROM [int_gd20]"
            )
        ).fetchone()

    rows = int(stats[0]) if stats and stats[0] else 0
    if rows == 0:
        logger.warning("int_gd20 esta vacio, nada que cargar en int_ventas_bi")
        return 0

    tot_vol = float(stats[1] or 0.0) if stats else 0.0
    tot_ing = float(stats[2] or 0.0) if stats else 0.0

    period = _infer_gd20_period(active_eng)
    if period is not None:
        prepare_period_transition(period[0], period[1], is_closure=is_closure, eng=active_eng)

    now = datetime.now().replace(microsecond=0)
    is_sqlite = active_eng.dialect.name == "sqlite"

    with active_eng.begin() as conn:
        if is_sqlite:
            conn.execute(text("DELETE FROM [int_ventas_bi]"))
        else:
            conn.execute(text("TRUNCATE TABLE [int_ventas_bi]"))
        _insert_ventas_bi_sql(conn, now)

    if period is not None:
        update_open_period_metrics(period[0], period[1], eng=active_eng)

    logger.info(
        "VENTAS BI mes en curso actualizado: %d filas (SQL directo limpio) | vol_gd20=%.2f t | ingreso_bruto=%.2f en %.2fs",
        rows,
        tot_vol,
        tot_ing,
        perf_counter() - t0,
    )
    return rows


upsert_ventas_bi_scd2 = transform_ventas_bi_month
