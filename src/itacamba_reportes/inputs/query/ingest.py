from __future__ import annotations

import logging

from itacamba_reportes.core.db.bulk import bulk_insert_df
from itacamba_reportes.core.io.reader import FastExcelReader, ExcelSourceSpec, coerce_numeric_series
from itacamba_reportes.core.settings import EnvConfig
from itacamba_reportes.inputs.query.models import QueryStgModel

logger = logging.getLogger(__name__)

QUERY_SPEC = ExcelSourceSpec(
    name="query",
    file_pattern="QUERY*.xlsx",
    sheet="Data",
    header_row=0,
    subdir="dinamicos",
    column_renames={
        "FECHA SALIDA": "fecha_salida",
        "FECHA CREAC. ENTREGA": "fecha_creacion_entrega",
        "Nº PEDIDO": "nro_pedido",
        "N° PEDIDO": "nro_pedido",
        "INCOTERM": "incoterm",
        "CENTRO OR.": "centro_origen",
        "CENTRO DEST.": "centro_destino",
        "COD. MATERIAL": "cod_material",
        "MATERIAL": "material",
        "COD. RUTA": "cod_ruta",
        "NOM. RUTA": "nom_ruta",
        "COD. DEST. MERCANCÍA": "cod_destinatario",
        "COD. DEST. MERCANCIA": "cod_destinatario",
        "DESTINATARIO MERCANC": "nom_destinatario",
        "COD. PAGADOR": "cod_pagador",
        "PAGADOR": "pagador",
        "CANTIDAD TON.": "cantidad_ton",
        "PRECIO PEDIDO": "precio_pedido",
        "UNID. ENT.": "unidad_entrega",
        "NOM. CENTRO OR.": "nom_centro_origen",
        "NOM. CENTRO DEST.": "nom_centro_destino",
        "FECHA FACTURACIÓN": "fecha_facturacion",
        "FECHA FACTURACION": "fecha_facturacion",
        "NRO FACTURA": "nro_factura",
        "TIPO POS. PED.": "tipo_pos_pedido",
        "Documento Referencia": "documento_referencia",
        "Código Ferretero": "codigo_ferretero",
        "Codigo Ferretero": "codigo_ferretero",
    },
    required_columns=(
        "nro_pedido",
        "material",
        "cod_destinatario",
        "cantidad_ton",
    ),
)


def ingest_query() -> int:
    reader = FastExcelReader(QUERY_SPEC, EnvConfig.require_query_path())
    df = reader.read_raw()

    # Columnas centro_origen / centro_destino: normalizacion de centros SAP preservando vacios como NULL
    for col in ("centro_origen", "centro_destino"):
        if col in df.columns:
            s = df[col].astype("string").str.replace("#", "0", regex=False).str.strip()
            s = s.mask(s.isin(["", "nan", "None", "<NA>"]))
            df[col] = s.astype(object).where(s.notna(), None)

    # Identificadores numericos SAP (BigInteger) con alerta ante valores corruptos
    for col in ("nro_pedido", "cod_material", "cod_destinatario", "cod_pagador"):
        if col in df.columns:
            df[col] = coerce_numeric_series(df[col], col, context="query", as_int=True, fill_zero=True)

    if "nro_factura" in df.columns:
        df["nro_factura"] = coerce_numeric_series(df["nro_factura"], "nro_factura", context="query", as_int=True, fill_zero=False)

    # Metricas decimales (Numeric(18, 4))
    for col in ("cantidad_ton", "precio_pedido"):
        if col in df.columns:
            df[col] = coerce_numeric_series(df[col], col, context="query", as_int=False, fill_zero=True)

    model_cols = [c.name for c in QueryStgModel.__table__.columns if c.name not in ("id", "created_at", "updated_at")]
    valid_cols = [c for c in model_cols if c in df.columns]

    rows = bulk_insert_df(QueryStgModel, df[valid_cols], truncate_first=True)
    logger.info("Ingesta Query ZBCS a stg_query: %d filas", rows)
    return rows
