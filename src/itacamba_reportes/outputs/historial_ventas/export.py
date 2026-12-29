from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any
import pandas as pd
from sqlalchemy import BigInteger, DateTime, Integer, Numeric, String, text

from itacamba_reportes.core.audit.period_control import (
    _fetch_dispatch_metrics,
    _fetch_sales_metrics,
    _upsert_period_control_row,
    consolidate_month_to_history,
    ensure_period_writable,
    get_active_period,
    get_latest_period,
)
from itacamba_reportes.core.db.bulk import bulk_insert_df
from itacamba_reportes.core.db.connection import get_engine
from itacamba_reportes.core.io.column_mappings import (
    DESPACHO_BI_MAPPING,
    VENTAS_BI_MAPPING,
    map_import_columns,
)
from itacamba_reportes.core.io.exporter import ExcelReportExporter
from itacamba_reportes.core.io.reader import list_excel_sheets, read_excel_sheet, resolve_excel_input
from itacamba_reportes.core.settings import EnvConfig
from itacamba_reportes.outputs.despacho_bi.export import get_despacho_bi_dataframe
from itacamba_reportes.outputs.despacho_bi.models import DispatchBiIntModel
from itacamba_reportes.outputs.ventas_bi.export import get_ventas_bi_dataframe
from itacamba_reportes.outputs.ventas_bi.models import SalesBiIntModel

logger = logging.getLogger(__name__)


def export_ventas_mensual(
    df_ventas: pd.DataFrame | None = None,
    df_despachos: pd.DataFrame | None = None,
    anio: int | None = None,
    mes: int | None = None,
    target_dir: Path | None = None,
    file_name: str | None = None,
    years_back: int | None = None,
) -> Path:
    use_window = (anio is None and mes is None) or years_back is not None
    eff_years_back = EnvConfig.VENTAS_EXCEL_ANIOS_ATRAS if (years_back is None and use_window) else years_back
    scope_desc = (
        f"ventana móvil {eff_years_back} año(s) atrás"
        if use_window and eff_years_back is not None
        else ("histórico completo" if use_window else f"período {anio}-{mes}")
    )
    logger.info("Exportando VENTAS.xlsx de control (%s; hojas VENTAS y DESPACHOS)...", scope_desc)
    if df_ventas is None:
        df_ventas = get_ventas_bi_dataframe(
            anio=anio,
            mes=mes,
            from_history=(use_window and eff_years_back is None),
            years_back=eff_years_back if use_window else None,
        )
    else:
        logger.info("Reutilizando DataFrame de VENTAS en memoria")

    if df_despachos is None:
        df_despachos = get_despacho_bi_dataframe(
            anio=anio,
            mes=mes,
            from_history=(use_window and eff_years_back is None),
            years_back=eff_years_back if use_window else None,
        )
    else:
        logger.info("Reutilizando DataFrame de DESPACHOS en memoria")

    if target_dir is not None:
        out_dir = Path(target_dir)
        out_name = file_name or "VENTAS.xlsx"
    else:
        cfg_dir, cfg_name = EnvConfig.require_out_ventas_target()
        out_dir = cfg_dir
        out_name = file_name or cfg_name

    exporter = ExcelReportExporter(out_dir)
    return exporter.export_multi_sheet(
        sheets={
            "VENTAS": df_ventas,
            "DESPACHOS": df_despachos,
        },
        file_name=out_name,
        timestamped=False,
    )


def export_historial_ventas(
    df_ventas: pd.DataFrame | None = None,
    df_despachos: pd.DataFrame | None = None,
    target_dir: Path | None = None,
    file_name: str | None = None,
    from_history: bool = True,
) -> Path:
    logger.info("Exportando HISTORIAL VENTAS consolidado (hojas VENTAS y DESPACHOS) para Power BI...")
    if df_ventas is None:
        df_ventas = get_ventas_bi_dataframe(from_history=from_history)
    else:
        logger.info("Reutilizando DataFrame de VENTAS en memoria (0 consultas duplicadas a BD)")

    if df_despachos is None:
        df_despachos = get_despacho_bi_dataframe(from_history=from_history)
    else:
        logger.info("Reutilizando DataFrame de DESPACHOS en memoria (0 consultas duplicadas a BD)")

    if target_dir is not None:
        out_dir = Path(target_dir)
        out_name = file_name or "HISTORIAL VENTAS.xlsx"
    else:
        cfg_dir, cfg_name = EnvConfig.require_historial_ventas_target()
        out_dir = cfg_dir
        out_name = file_name or cfg_name

    existing_target = out_dir / f"{Path(out_name).stem}.xlsx"
    if existing_target.exists():
        try:
            existing_sheets = list_excel_sheets(existing_target)
            unmanaged = [s for s in existing_sheets if s not in ("VENTAS", "DESPACHOS")]
            if unmanaged:
                logger.warning(
                    "HISTORIAL VENTAS: '%s' contiene hoja(s) externa(s) no gestionadas por el bot %s que no se regeneran al sobrescribir.",
                    existing_target.name,
                    unmanaged,
                )
        except Exception as exc:
            logger.debug("No se pudieron inspeccionar hojas previas de '%s': %s", existing_target.name, exc)

    exporter = ExcelReportExporter(out_dir)
    return exporter.export_multi_sheet(
        sheets={
            "VENTAS": df_ventas,
            "DESPACHOS": df_despachos,
        },
        file_name=out_name,
        timestamped=False,
    )


def _coerce_dataframe_to_model(df: pd.DataFrame, model_cls: Any) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    for col in model_cls.__table__.columns:
        if col.name in ("id", "created_at", "updated_at") or col.name not in out.columns:
            continue
        series = out[col.name]
        if isinstance(col.type, (Integer, BigInteger)):
            cleaned = series.astype(str).str.strip().replace({"": None, "nan": None, "None": None, "<NA>": None, "#": None, "-": None})
            num = pd.to_numeric(cleaned, errors="coerce")
            out[col.name] = num.round(0).astype("Int64")
        elif isinstance(col.type, Numeric):
            cleaned = series.astype(str).str.strip().replace({"": None, "nan": None, "None": None, "<NA>": None, "#": None, "-": None})
            out[col.name] = pd.to_numeric(cleaned, errors="coerce")
        elif isinstance(col.type, DateTime):
            out[col.name] = pd.to_datetime(series, errors="coerce")
        elif isinstance(col.type, String):
            max_len = getattr(col.type, "length", None)
            s = series.astype("string").str.strip()
            s = s.mask(s.isin(["", "nan", "None", "<NA>"]))
            if max_len:
                s = s.str.slice(0, max_len)
            out[col.name] = s.astype(object).where(s.notna(), None)
    valid_cols = [c.name for c in model_cls.__table__.columns if c.name in out.columns and c.name not in ("id", "created_at", "updated_at")]
    return out[valid_cols]


def _resolve_historial_input_path(file_path: Path | None) -> Path:
    if file_path is not None:
        return resolve_excel_input(
            Path(file_path),
            ("HISTORIAL VENTAS.xlsx", "*HISTORIAL*VENTAS*.xlsx"),
            env_label="HISTORIAL VENTAS",
        )
    hist_dir, hist_name = EnvConfig.require_historial_ventas_target()
    return resolve_excel_input(
        hist_dir / hist_name,
        (hist_name, "HISTORIAL VENTAS.xlsx", "*HISTORIAL*VENTAS*.xlsx"),
        env_label="PATH_HISTORIAL_VENTAS",
    )


def _find_sheet_name(available: list[str], candidates: tuple[str, ...]) -> str | None:
    low_map = {s.strip().upper(): s for s in available}
    for cand in candidates:
        if cand.upper() in low_map:
            return low_map[cand.upper()]
    return None


def _upsert_imported_partitions(
    conn: Any,
    eng: Any,
    model_cls: Any,
    df_coerced: pd.DataFrame,
    date_fallback_col: str,
    only_before_period: tuple[int, int] | None,
    *,
    force_closed: bool = False,
) -> tuple[set[tuple[int, int]], int]:
    if df_coerced.empty:
        return set(), 0

    df_work = df_coerced.copy()
    if date_fallback_col in df_work.columns:
        dt_series = pd.to_datetime(df_work[date_fallback_col], errors="coerce")
        if "anio" not in df_work.columns:
            df_work["anio"] = pd.Series(pd.NA, index=df_work.index, dtype="Int64")
        if "mes" not in df_work.columns:
            df_work["mes"] = pd.Series(pd.NA, index=df_work.index, dtype="Int64")
        df_work["anio"] = df_work["anio"].fillna(dt_series.dt.year.astype("Int64"))
        df_work["mes"] = df_work["mes"].fillna(dt_series.dt.month.astype("Int64"))

    df_work = df_work.dropna(subset=["anio", "mes"])
    if df_work.empty:
        return set(), 0

    df_work["anio"] = df_work["anio"].astype(int)
    df_work["mes"] = df_work["mes"].astype(int)

    if only_before_period is not None:
        bound = int(only_before_period[0]) * 100 + int(only_before_period[1])
        mask = (df_work["anio"] * 100 + df_work["mes"]) < bound
        df_work = df_work.loc[mask]
        if df_work.empty:
            return set(), 0

    table_name = model_cls.__tablename__
    grouped = list(df_work.groupby(["anio", "mes"], sort=True))
    if not force_closed:
        for anio_val, mes_val in (g[0] for g in grouped):
            ensure_period_writable(int(anio_val), int(mes_val), conn=conn)

    imported_periods: set[tuple[int, int]] = set()
    inserted_total = 0
    for (anio_val, mes_val), grp in grouped:
        y, m = int(anio_val), int(mes_val)
        conn.execute(text(f"DELETE FROM [{table_name}] WHERE anio = :y AND mes = :m"), {"y": y, "m": m})
        inserted_total += bulk_insert_df(model_cls, grp, truncate_first=False, engine=eng, conn=conn)
        imported_periods.add((y, m))

    return imported_periods, inserted_total


def load_historial_ventas_excel(
    file_path: Path | None = None,
    *,
    only_before_period: tuple[int, int] | None = None,
    replace_all: bool = False,
    force_closed: bool = False,
) -> dict[str, Any]:
    target = _resolve_historial_input_path(file_path)
    sheets = list_excel_sheets(target)
    sales_sheet = _find_sheet_name(sheets, ("VENTAS", "VENTAS BI"))
    disp_sheet = _find_sheet_name(sheets, ("DESPACHOS", "DESPACHOS BI", "DESPACHO BI"))

    if not sales_sheet and not disp_sheet:
        raise ValueError(
            f"El archivo '{target.name}' no contiene hojas 'VENTAS' ni 'DESPACHOS'. Hojas detectadas: {sheets}"
        )

    sales_fields = {c.name for c in SalesBiIntModel.__table__.columns if c.name not in ("id", "created_at", "updated_at")}
    disp_fields = {c.name for c in DispatchBiIntModel.__table__.columns if c.name not in ("id", "created_at", "updated_at")}

    df_sales_ready = pd.DataFrame()
    if sales_sheet:
        raw_v = read_excel_sheet(target, sheet=sales_sheet, header_row=0).dropna(how="all")
        mapped_v = map_import_columns(raw_v, VENTAS_BI_MAPPING, allowed_fields=sales_fields)
        df_sales_ready = _coerce_dataframe_to_model(mapped_v, SalesBiIntModel)
        for geo_col in ("dpto", "region_m", "dpto_pagador"):
            if geo_col in df_sales_ready.columns:
                mask_gen = df_sales_ready[geo_col].astype("string").str.strip().str.upper() == "GENERIC"
                if mask_gen.any():
                    df_sales_ready.loc[mask_gen, geo_col] = "EXPORTACION"
        if "tipo_venta" in df_sales_ready.columns:
            mask_ag = df_sales_ready["tipo_venta"].astype("string").str.upper().str.contains("AGENCIA", na=False)
            if mask_ag.any():
                df_sales_ready.loc[mask_ag, "tipo_venta"] = "VENTA INDIRECTA"
        for vend_col in ("vendedor_sap", "vendedor", "vendedor_ok"):
            if vend_col in df_sales_ready.columns:
                mask_zero = df_sales_ready[vend_col].astype("string").str.strip().isin({"0", "0.0"})
                if mask_zero.any():
                    df_sales_ready.loc[mask_zero, vend_col] = "OTROS"
        if "bonificaciones" in df_sales_ready.columns:
            df_sales_ready["bonificaciones"] = pd.to_numeric(df_sales_ready["bonificaciones"], errors="coerce").fillna(0)

    df_disp_ready = pd.DataFrame()
    if disp_sheet:
        raw_d = read_excel_sheet(target, sheet=disp_sheet, header_row=0).dropna(how="all")
        ext_disp_map = {**DESPACHO_BI_MAPPING, "nombre_cliente": "NOMBRE CLIENTE"}
        mapped_d = map_import_columns(raw_d, ext_disp_map, allowed_fields=disp_fields)
        df_disp_ready = _coerce_dataframe_to_model(mapped_d, DispatchBiIntModel)
        if "tipo_venta" in df_disp_ready.columns:
            mask_ag_d = df_disp_ready["tipo_venta"].astype("string").str.upper().str.contains("AGENCIA", na=False)
            if mask_ag_d.any():
                df_disp_ready.loc[mask_ag_d, "tipo_venta"] = "VENTA INDIRECTA"
        if "vendedor" in df_disp_ready.columns:
            mask_zero_d = df_disp_ready["vendedor"].astype("string").str.strip().isin({"0", "0.0"})
            if mask_zero_d.any():
                df_disp_ready.loc[mask_zero_d, "vendedor"] = "OTROS"

    eng = get_engine()
    all_periods: set[tuple[int, int]] = set()
    now = datetime.now().replace(microsecond=0)

    with eng.begin() as conn:
        if replace_all:
            conn.execute(text("DELETE FROM [int_ventas_bi]"))
            conn.execute(text("DELETE FROM [int_despacho_bi]"))
            conn.execute(text("DELETE FROM [etl_period_control]"))

        v_periods, v_inserted = _upsert_imported_partitions(
            conn, eng, SalesBiIntModel, df_sales_ready, "fe_contabilizacion", only_before_period, force_closed=force_closed or replace_all
        )
        d_periods, d_inserted = _upsert_imported_partitions(
            conn, eng, DispatchBiIntModel, df_disp_ready, "fecha_salida", only_before_period, force_closed=force_closed or replace_all
        )
        all_periods = v_periods | d_periods

        for y, m in sorted(all_periods):
            v_m = _fetch_sales_metrics(conn, "int_ventas_bi", y, m)
            d_m = _fetch_dispatch_metrics(conn, "int_despacho_bi", y, m)
            _upsert_period_control_row(
                conn,
                y,
                m,
                status="CLOSED",
                is_active_month=False,
                ventas_metrics=v_m,
                despacho_metrics=d_m,
                closed_at=now,
                notes=f"Carga desde {target.name}",
            )

    logger.info(
        "Histórico importado directo a tablas acumulativas desde '%s': %d filas VENTAS, %d filas DESPACHOS en %d período(s)",
        target.name,
        v_inserted,
        d_inserted,
        len(all_periods),
    )
    return {
        "file": str(target),
        "ventas_rows": v_inserted,
        "despacho_rows": d_inserted,
        "periods": sorted(f"{y:04d}-{m:02d}" for y, m in all_periods),
    }


def close_month_and_export_historial(
    anio: int | None = None,
    mes: int | None = None,
    *,
    export_excel: bool = True,
) -> dict[str, Any]:
    eng = get_engine()
    if anio is None or mes is None:
        inferred = (
            get_active_period(eng)
            or get_latest_period("int_ventas_bi", eng=eng)
            or get_latest_period("int_despacho_bi", eng=eng)
        )
        if inferred is None:
            raise ValueError("No hay datos cargados en int_ventas_bi ni int_despacho_bi para cerrar/consolidar.")
        anio, mes = inferred

    summary = consolidate_month_to_history(
        int(anio),
        int(mes),
        close_period=True,
        notes=f"Cierre consolidado manual/programado {int(anio):04d}-{int(mes):02d}",
        eng=eng,
    )
    if export_excel:
        out_path = export_historial_ventas(from_history=True)
        summary["historial_path"] = str(out_path)
    return summary
