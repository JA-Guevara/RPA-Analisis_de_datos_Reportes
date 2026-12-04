from __future__ import annotations

import logging
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any
import pandas as pd

from itacamba_reportes.core.db.bulk import bulk_insert_df
from itacamba_reportes.core.io.reader import (
    MissingColumnsError,
    SheetNotFoundError,
    list_excel_sheets,
    read_excel_sheet,
    resolve_excel_input,
)
from itacamba_reportes.core.settings import EnvConfig
from itacamba_reportes.inputs.proyeccion.models import ProyeccionStgModel

logger = logging.getLogger(__name__)


def resolve_proyeccion_path() -> Path:
    return resolve_excel_input(
        EnvConfig.require_proyeccion_path(),
        ("PROYECCION-SEMANAL.xlsx", "*PROYECCION*SEMANAL*.xlsx"),
        env_label="PROYECCION-SEMANAL",
    )


def find_target_sheet(path: Path) -> str:
    sheets = list_excel_sheets(path)
    for sheet in sheets:
        if re.search(r"^RF\s*AJUSTADO\s*SEMANAL", sheet, re.IGNORECASE):
            return sheet
    raise SheetNotFoundError(
        f"No se encontró una hoja que inicie con 'RF AJUSTADO SEMANAL' en '{path.name}'. Hojas disponibles: {sheets}"
    )


def _parse_year_month(raw: str | None, source_label: str) -> tuple[int, int] | None:
    if raw is None:
        return None
    text_val = str(raw).strip()
    if not text_val or text_val.upper() in ("AUTO", "NONE", "NULL"):
        return None
    m = re.fullmatch(r"(\d{4})[-/](\d{1,2})", text_val)
    if not m:
        raise ValueError(f"Formato inválido para {source_label} ('{text_val}'); se esperaba YYYY-MM (ej: 2026-12).")
    anio, mes = int(m.group(1)), int(m.group(2))
    if not 1 <= mes <= 12:
        raise ValueError(f"Mes fuera de rango en {source_label}: {text_val}")
    return anio, mes


def validate_proyeccion_period(
    target_anio: int,
    target_mes: int,
    *,
    conn: Any | None = None,
    eng: Any | None = None,
) -> None:
    from itacamba_reportes.inputs.referencias.ingest import get_ref_parametro

    param_raw = get_ref_parametro("MES_PROYECCION", conn=conn, eng=eng)
    expected = _parse_year_month(param_raw, "REFERENCIAS[Parametros].MES_PROYECCION")
    if expected is None:
        expected = _parse_year_month(EnvConfig.PROYECCION_MES, "PROYECCION_MES (.env)")

    target_ym = (int(target_anio), int(target_mes))
    if expected is not None and expected != target_ym:
        raise ValueError(
            f"Desfase en PROYECCION-SEMANAL: la configuración indica {expected[0]:04d}-{expected[1]:02d}, "
            f"pero DESPACHO MES está procesando {target_ym[0]:04d}-{target_ym[1]:02d}. "
            "Actualiza PROYECCION-SEMANAL.xlsx y MES_PROYECCION antes de continuar."
        )

    try:
        proy_path = resolve_proyeccion_path()
        if proy_path.exists():
            mtime_dt = datetime.fromtimestamp(proy_path.stat().st_mtime)
            if (mtime_dt.year, mtime_dt.month) < target_ym and date.today().day > 2:
                logger.warning(
                    "ATENCIÓN PROYECCIÓN: '%s' tiene última modificación %s, anterior al período procesado %04d-%02d. "
                    "Configura MES_PROYECCION en REFERENCIAS[Parametros] para validación estricta.",
                    proy_path.name,
                    mtime_dt.strftime("%Y-%m-%d"),
                    target_ym[0],
                    target_ym[1],
                )
    except FileNotFoundError:
        pass


def ingest_proyeccion() -> int:
    path = resolve_proyeccion_path()
    sheet_name = find_target_sheet(path)
    logger.info("Leyendo Proyección desde %s (hoja=%s)", path.name, sheet_name)

    df = read_excel_sheet(path, sheet=sheet_name, header_row=0)

    renames = {
        "GERENCIA": "gerencia",
        "EQUIPO": "equipo",
        "DEPARTAMENTO": "departamento",
        "INCOTERMS": "incoterms",
        "CENTRO DISTRIBUCIÓN": "centro_distribucion",
        "CENTRO DISTRIBUCION": "centro_distribucion",
        "MATERIAL": "material",
        "LOCALIDAD IM": "localidad_im",
        "CODIGO CLIENTE": "codigo_cliente",
        "DIA": "dia",
        "RF": "rf",
        "RF AJUSTADO _ IM": "rf_ajustado_im",
        "RF AJUSTADO_IM": "rf_ajustado_im",
    }
    df.columns = [str(c).strip().upper() for c in df.columns]
    df = df.rename(columns=renames)
    df = df.loc[:, ~df.columns.duplicated()]

    # Validacion defensiva de columnas obligatorias
    required = ("dia", "rf_ajustado_im", "material")
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise MissingColumnsError(f"El archivo '{path.name}' (hoja '{sheet_name}') no contiene las columnas requeridas: {missing}")

    model_cols = [c.name for c in ProyeccionStgModel.__table__.columns if c.name not in ("id", "created_at", "updated_at")]
    valid_cols = [c for c in model_cols if c in df.columns]
    df_clean = df[valid_cols].dropna(how="all").copy()
    if "material" in df_clean.columns:
        mat_s = df_clean["material"].astype("string").str.strip()
        df_clean = df_clean.loc[mat_s.notna() & mat_s.ne("") & ~mat_s.isin(["nan", "None", "<NA>"])].copy()
    if df_clean.empty:
        raise ValueError(
            f"El archivo '{path.name}' (hoja '{sheet_name}') no contiene filas válidas; se conserva stg_proyeccion intacta."
        )

    # Columna codigo_cliente: normalizacion numerica int64
    if "codigo_cliente" in df_clean.columns:
        df_clean["codigo_cliente"] = pd.to_numeric(df_clean["codigo_cliente"], errors="coerce").fillna(0).astype("int64")

    if "dia" in df_clean.columns:
        df_clean["dia"] = pd.to_numeric(df_clean["dia"], errors="coerce").fillna(0).astype(int)

    if "rf" in df_clean.columns:
        df_clean["rf"] = pd.to_numeric(df_clean["rf"], errors="coerce").fillna(0)

    if "rf_ajustado_im" in df_clean.columns:
        df_clean["rf_ajustado_im"] = pd.to_numeric(df_clean["rf_ajustado_im"], errors="coerce").fillna(0)

    rows = bulk_insert_df(ProyeccionStgModel, df_clean, truncate_first=True)
    logger.info("Ingesta de Proyección a stg_proyeccion: %d filas", rows)
    return rows
