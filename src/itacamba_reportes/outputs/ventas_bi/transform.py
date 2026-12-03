from __future__ import annotations

import logging
from datetime import datetime
from time import perf_counter
import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Engine

from itacamba_reportes.core.audit.hashing import add_hashes_to_df
from itacamba_reportes.core.audit.period_control import (
    prepare_period_transition,
    update_open_period_metrics,
)
from itacamba_reportes.core.db.bulk import bulk_insert_df
from itacamba_reportes.core.db.connection import engine, get_engine
from itacamba_reportes.outputs.ventas_bi.models import SalesBiIntModel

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


def _infer_df_period(df: pd.DataFrame) -> tuple[int, int] | None:
    for y_col, m_col in (("anio", "mes"), ("ejercicio", "periodo_contable")):
        if y_col in df.columns and m_col in df.columns:
            sub = df[[y_col, m_col]].dropna()
            if not sub.empty:
                mode_pair = sub.value_counts().index[0]
                return int(float(mode_pair[0])), int(float(mode_pair[1]))
    return None


def transform_ventas_bi_month(force_rebuild: bool = False, is_closure: bool = False) -> int:
    _ = force_rebuild
    t0 = perf_counter()
    logger.info("Cargando capa mensual volátil en int_ventas_bi (mes en curso)...")
    active_eng = engine if isinstance(engine, Engine) else get_engine()

    with active_eng.connect() as conn:
        df_int = pd.read_sql("SELECT * FROM int_gd20", conn)

    if df_int.empty:
        logger.warning("int_gd20 esta vacio, nada que cargar en int_ventas_bi")
        return 0

    period = _infer_df_period(df_int)
    if period is not None:
        prepare_period_transition(period[0], period[1], is_closure=is_closure, eng=active_eng)

    df_int = add_hashes_to_df(df_int, SOURCE_COLS, DERIVED_COLS)
    now = datetime.now().replace(microsecond=0)

    df_int["version"] = 1
    df_int["is_current"] = True
    df_int["valid_from"] = now
    df_int["valid_to"] = None
    df_int["cd_status"] = "PENDING"
    df_int["full_row_hash"] = df_int["full_hash"]

    model_cols = [c.name for c in SalesBiIntModel.__table__.columns if c.name not in ("id", "created_at", "updated_at")]
    valid_cols = [c for c in model_cols if c in df_int.columns]

    with active_eng.begin() as conn:
        rows = bulk_insert_df(
            SalesBiIntModel,
            df_int[valid_cols],
            truncate_first=True,
            engine=active_eng,
            conn=conn,
        )

    if period is not None:
        update_open_period_metrics(period[0], period[1], eng=active_eng)

    tot_vol = float(pd.to_numeric(df_int["volumen_toneladas"], errors="coerce").sum()) if "volumen_toneladas" in df_int.columns else 0.0
    tot_ing = float(pd.to_numeric(df_int["ingreso_bruto"], errors="coerce").sum()) if "ingreso_bruto" in df_int.columns else 0.0
    logger.info(
        "VENTAS BI mes en curso actualizado: %d filas (reemplazo limpio) | vol_gd20=%.2f t | ingreso_bruto=%.2f en %.2fs",
        rows,
        tot_vol,
        tot_ing,
        perf_counter() - t0,
    )
    return rows


upsert_ventas_bi_scd2 = transform_ventas_bi_month
