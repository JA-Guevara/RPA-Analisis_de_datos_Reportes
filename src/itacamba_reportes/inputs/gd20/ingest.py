from __future__ import annotations

import logging

import pandas as pd

from itacamba_reportes.core.db.bulk import bulk_insert_df
from itacamba_reportes.core.io.reader import FastExcelReader, ExcelSourceSpec, coerce_numeric_series
from itacamba_reportes.core.settings import EnvConfig
from itacamba_reportes.inputs.gd20.models import Gd20StgModel

logger = logging.getLogger(__name__)

GD20_SPEC = ExcelSourceSpec(
    name="gd20",
    file_pattern="GD20*.xlsx",
    sheet="Data",
    header_row=0,
    subdir="dinamicos",
    column_renames={
        "Ejercicio": "ejercicio",
        "Sociedad": "sociedad",
        "Organización ventas": "organizacion_ventas",
        "Centro": "centro",
        "División": "division",
        "Oficina de ventas": "oficina_ventas",
        "Canal distribución": "canal_distribucion",
        "Sector": "sector",
        "Número de cuenta": "numero_cuenta",
        "Centro de beneficio": "centro_beneficio",
        "Material": "material",
        "Unidad medida base": "unidad_medida_base",
        "Período contable": "periodo_contable",
        "Clave de país/región": "clave_pais_region",
        "Región": "region",
        "Población": "poblacion",
        "Grupo de vendedores": "grupo_vendedores",
        "Cliente": "cliente",
        "Emisor Orden": "emisor_orden",
        "Customer number (Bill-to": "customer_bill_to",
        "Customer number (rebate reci": "customer_rebate",
        "Grupo de clientes 2": "grupo_clientes_2",
        "Atributo 6": "atributo_6",
        "Atributo 7": "atributo_7",
        "Atributo 10": "atributo_10",
        "Clase de factura": "clase_factura",
        "Nombre del usuario": "nombre_usuario",
        "Texto": "texto",
        "Nº documento": "numero_documento",
        "N° documento": "numero_documento",
        "Cantidad": "cantidad",
        "Moneda de sociedad": "moneda_sociedad",
        "Fe.contabilización": "fe_contabilizacion",
        "Fe.contabilizacion": "fe_contabilizacion",
        "Fecha de entrada": "fecha_entrada",
        "Fecha valor": "fecha_valor",
        "Documento comercial": "documento_comercial",
        "Hora de entrada": "hora_entrada",
        "Moneda transacción": "moneda_transaccion",
        "Clave Moneda transacción": "clave_moneda_transaccion",
        "Moneda fuerte": "moneda_fuerte",
        "Clave Moneda fuerte": "clave_moneda_fuerte",
        "Nº doc.referencia": "numero_doc_referencia",
        "Nº documento.1": "numero_documento_2",
        "Incoterms": "incoterms",
        "Incoterms (parte 2)": "incoterms_parte_2",
        "Incoterms, parte 2": "incoterms_parte_2",
        "Clase de documento": "clase_documento",
        "Cond. pago": "cond_pago",
        "Cond. Pago": "cond_pago",
        "Unnamed: 45": "cond_pago",
        "Días 1": "dias_1",
        "Nº de transporte": "numero_transporte",
        "E": "e",
        "Unnamed: 48": "e",
    },
    required_columns=(
        "cliente",
        "numero_documento",
        "cantidad",
        "moneda_sociedad",
        "fe_contabilizacion",
    ),
)


def ingest_gd20() -> int:
    reader = FastExcelReader(GD20_SPEC, EnvConfig.require_gd20_path())
    df = reader.read_raw()

    # Coercion de identificadores SAP numericos (BigInteger) con alerta ante valores corruptos
    for col in (
        "cliente", "emisor_orden", "customer_bill_to", "customer_rebate",
        "numero_documento", "documento_comercial", "numero_doc_referencia",
        "numero_documento_2", "numero_cuenta", "material",
    ):
        if col in df.columns:
            df[col] = coerce_numeric_series(df[col], col, context="gd20", as_int=True, fill_zero=True)

    # numero_transporte opcional: preservar celdas vacias como NULL (Int64 nullable)
    if "numero_transporte" in df.columns:
        df["numero_transporte"] = coerce_numeric_series(df["numero_transporte"], "numero_transporte", context="gd20", as_int=True, fill_zero=False)

    if "dias_1" in df.columns:
        df["dias_1"] = coerce_numeric_series(df["dias_1"], "dias_1", context="gd20", as_int=True, fill_zero=False)

    # Normalizacion defensiva de fechas SAP si vinieron como texto (DD.MM.YYYY o YYYY-MM-DD)
    for dt_col in ("fe_contabilizacion", "fecha_entrada", "fecha_valor"):
        if dt_col in df.columns and not pd.api.types.is_datetime64_any_dtype(df[dt_col]):
            df[dt_col] = pd.to_datetime(df[dt_col], errors="coerce", dayfirst=True)

    # Coercion de importes monetarios y cantidades a float para Numeric(18, 4)
    for col in ("cantidad", "moneda_sociedad", "moneda_transaccion", "moneda_fuerte"):
        if col in df.columns:
            df[col] = coerce_numeric_series(df[col], col, context="gd20", as_int=False, fill_zero=True)

    # Limpieza de columnas enteras almacenadas como texto en stg_gd20 que Excel exporta como float (.0)
    int_str_cols = (
        "ejercicio",
        "sociedad",
        "organizacion_ventas",
        "canal_distribucion",
        "periodo_contable",
    )
    for col in int_str_cols:
        if col in df.columns:
            s = df[col].astype("string").str.replace(r"\.0$", "", regex=True).str.strip()
            s = s.mask(s.isin(["", "nan", "None", "<NA>"]))
            df[col] = s.astype(object).where(s.notna(), None)

    model_cols = [c.name for c in Gd20StgModel.__table__.columns if c.name not in ("id", "created_at", "updated_at")]
    valid_cols = [c for c in model_cols if c in df.columns]

    rows = bulk_insert_df(Gd20StgModel, df[valid_cols], truncate_first=True)
    logger.info("Ingesta GD20 a stg_gd20: %d filas", rows)
    return rows
