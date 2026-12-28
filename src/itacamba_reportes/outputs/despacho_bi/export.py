from __future__ import annotations

import logging
from pathlib import Path
import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Engine

from itacamba_reportes.core.audit.period_control import resolve_export_period_clause
from itacamba_reportes.core.db.connection import engine, get_engine
from itacamba_reportes.core.io.column_mappings import DESPACHO_BI_MAPPING, map_export_columns
from itacamba_reportes.core.io.exporter import ExcelReportExporter
from itacamba_reportes.core.settings import EnvConfig

logger = logging.getLogger(__name__)


def get_despacho_bi_dataframe(
    anio: int | None = None,
    mes: int | None = None,
    from_history: bool = False,
    years_back: int | None = None,
) -> pd.DataFrame:
    active_eng = engine if isinstance(engine, Engine) else get_engine()
    where_sql, params = resolve_export_period_clause(
        "int_despacho_bi",
        anio=anio,
        mes=mes,
        include_all_history=from_history,
        years_back=years_back,
        eng=active_eng,
    )

    query = f"""
    SELECT 
        centro_origen, ds_centro_origen, cod_material, material,
        fecha_salida, nro_pedido, cod_destinatario, nom_destinatario,
        poblacion, incoterm, clase_doc_ventas, centro_destino,
        ds_centro_destino, atributo_7, departamento_facturacion,
        clase_expedicion, vc_embalaje, cod_transportista, transportista,
        nombre_transportista, telefono_1, tipo_servicio_transporte,
        placa, tipo_vehiculo, cod_ruta, nom_ruta, distancia_km,
        numero_transporte, distancia, cantidad, despacho_t,
        departamento, traslados_t, mes, anio, grupo_producto,
        tipo_traslado, producto, centro_distribucion, link,
        provincia, semana_anio, traslados, zona_descarga, cd,
        localidad, tipo_venta, vendedor, desarrollador,
        codigo_cliente, equipo, localidad_im, incoterms_im,
        gerencia, semana, dia,
        NULL AS xx,
        NULL AS columna1, NULL AS columna2, NULL AS columna3, NULL AS columna4,
        NULL AS columna5, NULL AS columna6, NULL AS columna7, NULL AS columna8,
        NULL AS columna9, NULL AS columna10, NULL AS columna11, NULL AS columna12,
        cod_pagador, pagador, precio_pedido, unidad_entrega,
        fecha_facturacion, nro_factura, tipo_pos_pedido,
        documento_referencia, codigo_ferretero, rt
    FROM [int_despacho_bi]
    {where_sql}
    ORDER BY anio DESC, mes DESC, dia DESC, nro_pedido;
    """
    with active_eng.connect() as conn:
        df = pd.read_sql(text(query), conn, params=params)

    if "tipo_venta" in df.columns:
        mask_ag = df["tipo_venta"].astype("string").str.upper().str.contains("AGENCIA", na=False)
        if mask_ag.any():
            df.loc[mask_ag, "tipo_venta"] = "VENTA INDIRECTA"

    mapped = map_export_columns(df, DESPACHO_BI_MAPPING)
    scope_label = (
        "histórico completo"
        if from_history
        else (f"ventana {years_back} año(s) atrás" if years_back is not None else "mes en curso")
    )
    logger.info(
        "DESPACHO BI (%s) generado para exportación con %d filas x %d columnas (esperadas: %d)",
        scope_label,
        len(mapped),
        len(mapped.columns),
        len(DESPACHO_BI_MAPPING),
    )
    return mapped


def export_despacho_bi(
    return_df: bool = False,
    timestamped: bool = False,
    anio: int | None = None,
    mes: int | None = None,
) -> Path | tuple[Path, pd.DataFrame]:
    logger.info("Exportando DESPACHO BI a Excel (79 columnas oficiales)...")
    df = get_despacho_bi_dataframe(anio=anio, mes=mes, from_history=False)
    out_dir, _ = EnvConfig.require_out_ventas_target()
    exporter = ExcelReportExporter(out_dir)
    path = exporter.export(df, "DESPACHO_BI", timestamped=timestamped)
    if return_df:
        return path, df
    return path
