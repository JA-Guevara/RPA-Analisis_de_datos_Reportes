from __future__ import annotations

import logging
import unicodedata
from pathlib import Path
from typing import Any
import pandas as pd

from sqlalchemy import inspect, text

from itacamba_reportes.core.db.bulk import bulk_insert_df
from itacamba_reportes.core.db.connection import get_engine
from itacamba_reportes.core.io.reader import (
    MissingColumnsError,
    SheetNotFoundError,
    list_excel_sheets,
    read_excel_sheet,
    resolve_excel_input,
)
from itacamba_reportes.core.settings import EnvConfig
from itacamba_reportes.inputs.referencias.models import (
    CenterRefModel,
    ChannelRefModel,
    DispatchMonthProductRefModel,
    DonationRefModel,
    FixedSellerRefModel,
    LocalityRefModel,
    MaterialRefModel,
    MaterialRenameRefModel,
    ParameterRefModel,
    RouteRefModel,
    SalesTeamRefModel,
    TransferRefModel,
    WeekRefModel,
)

logger = logging.getLogger(__name__)


def _norm(text: str) -> str:
    if not text:
        return ""
    nfkd = unicodedata.normalize("NFKD", str(text))
    ascii_text = "".join([c for c in nfkd if not unicodedata.combining(c)])
    return ascii_text.upper().strip()


SHEET_CONFIG = (
    ("Almacen", ChannelRefModel, {
        "DESCRIPCION SAP": "descripcion_sap",
        "CANAL": "canal",
        "SEGMENTO": "segmento",
    }),
    ("Centros", CenterRefModel, {
        "CENTRO": "centro",
        "NOMBRE": "nombre",
        "CENTRO NOMBRE": "nombre",
        "CODIGO SAP CLIENTE": "codigo_sap_cliente",
        "TIPO": "tipo",
    }),
    ("Material", MaterialRefModel, {
        "CODIGO": "codigo",
        "COD": "codigo",
        "DESCRIPCION": "descripcion",
    }),
    ("Equipo", SalesTeamRefModel, {
        "VENDEDOR SAP": "vendedor_sap",
        "VENDEDOR": "vendedor",
        "VENDEDOR OK": "vendedor_ok",
        "GRUPO VENDEDORES": "grupo_vendedores",
        "EQUIPO": "equipo",
        "GERENCIA": "gerencia",
    }),
    ("Localidades", LocalityRefModel, {
        "LOCALIDAD DESPACHO": "localidad_despacho",
        "LOCALIDAD IM": "localidad_im",
    }),
    ("Semanas", WeekRefModel, {
        "DIAS": "dia",
        "DIA": "dia",
        "SEMANA": "semana",
    }),
    ("Rutas", RouteRefModel, {
        "CODIGO RUTA": "codigo_ruta",
        "COD RUTA": "codigo_ruta",
        "RUTA": "ruta",
        "DPTO.": "departamento",
        "DPTO": "departamento",
        "DEPARTAMENTO": "departamento",
        "LOCALIDAD/MUNICIPIO": "localidad",
        "LOCALIDAD": "localidad",
    }),
    ("Traslados", TransferRefModel, {
        "CENTRO PROVEEDOR": "centro_proveedor",
        "COD. DESTINATARIO": "codigo_destinatario",
        "COD DESTINATARIO": "codigo_destinatario",
        "CODIGO DESTINATARIO": "codigo_destinatario",
    }),
    ("RenombresMaterial", MaterialRenameRefModel, {
        "DESCRIPCION SAP": "descripcion_sap",
        "DESCRIPCION REPORTE": "descripcion_reporte",
    }),
    ("ProductosDespachoMes", DispatchMonthProductRefModel, {
        "PRODUCTO": "producto",
    }),
    ("Donaciones", DonationRefModel, {
        "NOMBRE CLIENTE": "nombre_cliente",
        "VALOR": "valor",
    }),
    ("VendedorFijo", FixedSellerRefModel, {
        "CODIGO CLIENTE": "codigo_cliente",
        "DEPARTAMENTO": "departamento",
        "VENDEDOR": "vendedor",
    }),
    ("Parametros", ParameterRefModel, {
        "PARAMETRO": "parametro",
        "VALOR": "valor",
        "DESCRIPCION": "descripcion",
    }),
)

BASE_REQUIRED_SHEETS: frozenset[str] = frozenset({
    "Almacen",
    "Centros",
    "Material",
    "Equipo",
    "Localidades",
    "Semanas",
    "Rutas",
})

COMPAT_EXTRA_SHEET_DEFAULTS: dict[str, list[dict[str, Any]]] = {
    "Traslados": [
        {"centro_proveedor": cp, "codigo_destinatario": cd}
        for cp, cd in (
            ("4B06", 4495), ("4B06", 4689), ("4B05", 4689), ("4B04", 4495),
            ("4B06", 5181), ("4B05", 5181), ("4B05", 5217), ("4B09", 5217),
            ("4B06", 5217), ("4B63", 5217), ("4B06", 4496), ("4B05", 4496),
            ("4B60", 4689), ("4B60", 4495), ("4B05", 4495), ("4B1A", 4495),
            ("4B1A", 6497),
        )
    ],
    "RenombresMaterial": [
        {"descripcion_sap": "CALCÁREO CORRECTIVO DE SUELO BRÓTER M30%", "descripcion_reporte": "BRÓTER MIX AZCALMAG 30+"},
        {"descripcion_sap": "CALCÁREO CORRECTIVO DE SUELO BRÓTER DOLO", "descripcion_reporte": "BRÓTER DOLOMITA 86+"},
    ],
    "ProductosDespachoMes": [
        {"producto": prod}
        for prod in (
            "CEMENTO IM-40 (BIG-BAG )",
            "CEMENTO IM-40 (BOLSAS 50KG.)",
            "CEMENTO IM-40 (GRANEL TN.)",
            "CEMENTO PORTLAND IF-30 50 KG",
            "CEMENTO PORTLAND IF-30 BIG BAG",
            "CEMENTO PORTLAND IF-30 GRANEL",
            "CEMENTO PORTLAND IF-40 50 KG",
            "CEMENTO PORTLAND IF-40 50 KG-MQL",
            "CEMENTO PORTLAND IP-30 PRO 50 KG-MQL",
            "CEMENTO PORTLAND TIPO CPII-C40 BIG BAG",
        )
    ],
    "Donaciones": [
        {"nombre_cliente": "Cliente Donaciones", "valor": "DONACION"},
        {"nombre_cliente": "DONACIONES DTM", "valor": "DONACION"},
        {"nombre_cliente": "CLIENTE GENERICO SIN FACTURA", "valor": "DONACION"},
        {"nombre_cliente": "DONACIONES COMERCIAL", "valor": "DONACION"},
    ],
    "VendedorFijo": [
        {"codigo_cliente": 5281728, "departamento": "LA PAZ", "vendedor": "VIVIAN JANETH ARZABE CALZADILLA"},
        {"codigo_cliente": 5281728, "departamento": "COCHABAMBA", "vendedor": "SALUSTIA CONDORI VELA"},
        {"codigo_cliente": 5281728, "departamento": "(OTRO)", "vendedor": "No encontrado"},
    ],
    "Parametros": [
        {"parametro": "CUENTA_BONIFICACION", "valor": "33111020", "descripcion": "Cuenta contable de bonificaciones"},
        {"parametro": "FACTOR_IVA", "valor": "0.87", "descripcion": "Factor para cálculo de ingreso bruto"},
        {"parametro": "FACTOR_M3_A_T", "valor": "1.42", "descripcion": "Conversión granel m3 a toneladas"},
        {"parametro": "BOLSAS_POR_TONELADA", "valor": "20", "descripcion": "Bolsas de 50kg por tonelada"},
    ],
}


def resolve_referencias_path() -> Path:
    return resolve_excel_input(
        EnvConfig.require_referencias_path(),
        ("REFERENCIAS.xlsx", "*REFERENCIAS*.xlsx"),
        env_label="REFERENCIAS",
    )


def _coerce_reference_df(sheet_name: str, model: Any, df: pd.DataFrame) -> pd.DataFrame:
    if model == WeekRefModel and "dia" in df.columns:
        df["dia"] = pd.to_numeric(df["dia"], errors="coerce").fillna(0).astype(int)
    elif model == MaterialRefModel and "codigo" in df.columns:
        df["codigo"] = pd.to_numeric(df["codigo"], errors="coerce").fillna(0).astype("int64")
    elif model == CenterRefModel and "codigo_sap_cliente" in df.columns:
        df["codigo_sap_cliente"] = pd.to_numeric(df["codigo_sap_cliente"], errors="coerce").round(0).astype("Int64")
    elif model == RouteRefModel and "codigo_ruta" in df.columns:
        df["codigo_ruta"] = df["codigo_ruta"].where(df["codigo_ruta"].notna(), None)
        df["_norm_ruta"] = df["codigo_ruta"].fillna("").astype(str).str.strip().str.upper()
        df = df.loc[df["_norm_ruta"].ne("")].copy()
        dup_count = int(df.duplicated(subset=["_norm_ruta"], keep="first").sum())
        if dup_count > 0:
            logger.warning(
                "REFERENCIAS (%s): se eliminaron %d registro(s) duplicado(s) por codigo_ruta para evitar fan-out en int_query.",
                sheet_name,
                dup_count,
            )
            df = df.drop_duplicates(subset=["_norm_ruta"], keep="first")
        df = df.drop(columns=["_norm_ruta"])
    elif model == TransferRefModel and {"centro_proveedor", "codigo_destinatario"}.issubset(df.columns):
        df["centro_proveedor"] = df["centro_proveedor"].fillna("").astype(str).str.strip().str.upper()
        df["codigo_destinatario"] = pd.to_numeric(df["codigo_destinatario"], errors="coerce").round(0).astype("Int64")
        df = df.loc[df["centro_proveedor"].ne("") & df["codigo_destinatario"].notna()].copy()
        df = df.drop_duplicates(subset=["centro_proveedor", "codigo_destinatario"], keep="first")
    elif model == MaterialRenameRefModel and "descripcion_sap" in df.columns:
        df["descripcion_sap"] = df["descripcion_sap"].fillna("").astype(str).str.strip()
        if "descripcion_reporte" in df.columns:
            df["descripcion_reporte"] = df["descripcion_reporte"].fillna("").astype(str).str.strip()
        df["_norm_sap"] = df["descripcion_sap"].str.upper()
        df = df.loc[df["_norm_sap"].ne("")].drop_duplicates(subset=["_norm_sap"], keep="first").drop(columns=["_norm_sap"])
    elif model == DispatchMonthProductRefModel and "producto" in df.columns:
        df["producto"] = df["producto"].fillna("").astype(str).str.strip()
        df["_norm_prod"] = df["producto"].str.upper()
        df = df.loc[df["_norm_prod"].ne("")].drop_duplicates(subset=["_norm_prod"], keep="first").drop(columns=["_norm_prod"])
    elif model == DonationRefModel and "nombre_cliente" in df.columns:
        df["nombre_cliente"] = df["nombre_cliente"].fillna("").astype(str).str.strip()
        df["valor"] = df["valor"].fillna("DONACION").astype(str).str.strip() if "valor" in df.columns else "DONACION"
        df["_norm_cli"] = df["nombre_cliente"].str.upper()
        df = df.loc[df["_norm_cli"].ne("")].drop_duplicates(subset=["_norm_cli"], keep="first").drop(columns=["_norm_cli"])
    elif model == FixedSellerRefModel and {"codigo_cliente", "departamento"}.issubset(df.columns):
        df["codigo_cliente"] = pd.to_numeric(df["codigo_cliente"], errors="coerce").round(0).astype("Int64")
        df["departamento"] = df["departamento"].fillna("").astype(str).str.strip().str.upper()
        if "vendedor" in df.columns:
            df["vendedor"] = df["vendedor"].fillna("").astype(str).str.strip()
        df = df.loc[df["codigo_cliente"].notna() & df["departamento"].ne("")].copy()
        df = df.drop_duplicates(subset=["codigo_cliente", "departamento"], keep="first")
    elif model == ParameterRefModel and "parametro" in df.columns:
        df["parametro"] = df["parametro"].fillna("").astype(str).str.strip().str.upper()
        if "valor" in df.columns:
            df["valor"] = df["valor"].where(df["valor"].notna(), "").astype(str).str.strip()
        if "descripcion" in df.columns:
            df["descripcion"] = df["descripcion"].where(df["descripcion"].notna(), None)
        df = df.loc[df["parametro"].ne("")].drop_duplicates(subset=["parametro"], keep="first")
    return df


def ingest_referencias() -> dict[str, int]:
    path = resolve_referencias_path()
    logger.info("Cargando catalogos de REFERENCIAS desde %s", path)

    available_sheets = set(list_excel_sheets(path))
    missing_required = [sheet_name for sheet_name, _model, _map in SHEET_CONFIG if sheet_name in BASE_REQUIRED_SHEETS and sheet_name not in available_sheets]
    if missing_required:
        raise SheetNotFoundError(
            f"Faltan hojas requeridas en REFERENCIAS ({missing_required}). Disponibles: {list(available_sheets)}"
        )

    # Leer y validar todas las hojas en memoria ANTES de truncar ninguna tabla en BD
    prepared_batches: list[tuple[Any, pd.DataFrame]] = []
    for sheet_name, model, rename_map in SHEET_CONFIG:
        if sheet_name not in available_sheets and sheet_name in COMPAT_EXTRA_SHEET_DEFAULTS:
            logger.warning(
                "REFERENCIAS (%s) no contiene la hoja '%s'; usando catálogo de compatibilidad por defecto (%d fila(s)).",
                path.name,
                sheet_name,
                len(COMPAT_EXTRA_SHEET_DEFAULTS[sheet_name]),
            )
            df = pd.DataFrame(COMPAT_EXTRA_SHEET_DEFAULTS[sheet_name])
            df = _coerce_reference_df(sheet_name, model, df)
            prepared_batches.append((model, df))
            continue

        df = read_excel_sheet(path, sheet=sheet_name, header_row=0)

        norm_map = {}
        for c in df.columns:
            nc = _norm(c)
            if nc in rename_map:
                norm_map[c] = rename_map[nc]

        df = df.rename(columns=norm_map)
        df = df.loc[:, ~df.columns.duplicated()]
        valid_cols = list(dict.fromkeys(c for c in rename_map.values() if c in df.columns))
        primary_col = next(iter(rename_map.values()))
        if primary_col not in valid_cols:
            raise MissingColumnsError(
                f"La hoja '{sheet_name}' de REFERENCIAS.xlsx no contiene la columna clave '{primary_col}'."
            )

        df = df[valid_cols].dropna(how="all")
        df = _coerce_reference_df(sheet_name, model, df)
        if df.empty:
            raise ValueError(
                f"La hoja '{sheet_name}' de REFERENCIAS.xlsx no contiene filas válidas; se conservan los catálogos actuales en BD."
            )

        prepared_batches.append((model, df))

    results: dict[str, int] = {}
    eng = get_engine()
    with eng.begin() as conn:
        for model, df in prepared_batches:
            rows = bulk_insert_df(model, df, truncate_first=True, engine=eng, conn=conn)
            results[model.__tablename__] = rows

    return results


def get_ref_parametro(
    name: str,
    default: str | None = None,
    *,
    conn: Any | None = None,
    eng: Any | None = None,
) -> str | None:
    target = str(name or "").strip().upper()
    if not target:
        return default

    def _query(active_conn: Any) -> str | None:
        insp = inspect(active_conn)
        if not insp.has_table("int_ref_parametro"):
            return default
        row = active_conn.execute(
            text(
                "SELECT valor FROM [int_ref_parametro] "
                "WHERE UPPER(LTRIM(RTRIM(parametro))) = :p"
            ),
            {"p": target},
        ).fetchone()
        if row and row[0] is not None and str(row[0]).strip() != "":
            return str(row[0]).strip()
        return default

    if conn is not None:
        return _query(conn)
    db_eng = eng or get_engine()
    with db_eng.connect() as owned_conn:
        return _query(owned_conn)
