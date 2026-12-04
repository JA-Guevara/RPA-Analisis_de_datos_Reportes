from __future__ import annotations

import logging
from pathlib import Path
import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Engine

from itacamba_reportes.core.audit.period_control import resolve_export_period_clause
from itacamba_reportes.core.db.connection import engine, get_engine
from itacamba_reportes.core.io.column_mappings import VENTAS_BI_MAPPING, map_export_columns
from itacamba_reportes.core.io.exporter import ExcelReportExporter
from itacamba_reportes.core.settings import EnvConfig

logger = logging.getLogger(__name__)


def get_ventas_bi_dataframe(
    anio: int | None = None,
    mes: int | None = None,
    from_history: bool = False,
) -> pd.DataFrame:
    active_eng = engine if isinstance(engine, Engine) else get_engine()
    where_sql, params = resolve_export_period_clause(
        "int_ventas_bi",
        anio=anio,
        mes=mes,
        include_all_history=from_history,
        eng=active_eng,
    )

    query = f"""
    SELECT 
        ejercicio, sociedad, organizacion_ventas, centro, division, oficina_ventas,
        canal_distribucion, sector, numero_cuenta, centro_beneficio, material,
        unidad_medida_base, periodo_contable, clave_pais, region_sap, poblacion_sap,
        grupo_vendedores, pagador, emisor_solicitante, customer_bill_to, destinatario,
        grupo_clientes_2, atributo_6, atributo_7, atributo_10, clase_factura,
        nombre_usuario, texto, numero_documento, cantidad, moneda_sociedad,
        fe_contabilizacion, fecha_entrada, fecha_valor, documento_comercial,
        hora_entrada, moneda_transaccion, clave_moneda_transaccion, moneda_fuerte,
        clave_moneda_fuerte, numero_doc_referencia, numero_documento_2, incoterms,
        incoterms_parte_2, clase_documento, cond_pago, dias_1, numero_transporte, e,
        tipo_embalaje, nombre_producto, volumen_toneladas, nombre_pagador,
        nombre_solicitante, vendedor_sap, vendedor, vendedor_ok, gerencia, equipo,
        canal, sub_canal, dia, mes, anio, tipo_venta, localidad, provincia,
        dpto, region_m, ingreso_bruto, dpto_pagador, localidad_pagador,
        codigo_cliente, bonificaciones, centro_distribucion, zona_entrega,
        nombre_destinatario
    FROM [int_ventas_bi]
    {where_sql}
    ORDER BY fe_contabilizacion DESC, documento_comercial;
    """
    with active_eng.connect() as conn:
        df = pd.read_sql(text(query), conn, params=params)

    # Reemplazo de regla Power Query: GENERIC -> EXPORTACION, AGENCIA -> VENTA INDIRECTA, null -> 0 en Bonificaciones
    if "dpto" in df.columns:
        df["dpto"] = df["dpto"].replace({"GENERIC": "EXPORTACION"})
    if "region_m" in df.columns:
        df["region_m"] = df["region_m"].replace({"GENERIC": "EXPORTACION"})
    if "dpto_pagador" in df.columns:
        df["dpto_pagador"] = df["dpto_pagador"].replace({"GENERIC": "EXPORTACION"})
    if "tipo_venta" in df.columns:
        mask_ag = df["tipo_venta"].astype("string").str.upper().str.contains("AGENCIA", na=False)
        if mask_ag.any():
            df.loc[mask_ag, "tipo_venta"] = "VENTA INDIRECTA"
    if "bonificaciones" in df.columns:
        df["bonificaciones"] = pd.to_numeric(df["bonificaciones"], errors="coerce").fillna(0)

    mapped = map_export_columns(df, VENTAS_BI_MAPPING)
    logger.info(
        "VENTAS BI (%s) generado para exportación con %d filas x %d columnas (esperadas: %d)",
        "histórico" if from_history else "mes en curso",
        len(mapped),
        len(mapped.columns),
        len(VENTAS_BI_MAPPING),
    )
    return mapped


def export_ventas_bi(
    return_df: bool = False,
    timestamped: bool = False,
    anio: int | None = None,
    mes: int | None = None,
) -> Path | tuple[Path, pd.DataFrame]:
    logger.info("Exportando VENTAS BI a Excel...")
    df = get_ventas_bi_dataframe(anio=anio, mes=mes, from_history=False)
    out_dir, _ = EnvConfig.require_out_ventas_target()
    exporter = ExcelReportExporter(out_dir)
    path = exporter.export(df, "VENTAS_BI", timestamped=timestamped)
    if return_df:
        return path, df
    return path
