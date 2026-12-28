from __future__ import annotations

import logging
import os
import time
from datetime import date, datetime
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import pandas as pd

logger = logging.getLogger(__name__)

# Columnas tecnicas internas del bot a excluir de reportes finales de negocio
TECHNICAL_COLUMNS = frozenset({
    "id",
    "created_at",
    "updated_at",
})
EXCEL_MAX_DATA_ROWS = 1_048_575
EXCEL_WARNING_ROWS = int(EXCEL_MAX_DATA_ROWS * 0.80)


def _warn_if_near_excel_limit(sheet_name: str, row_count: int) -> None:
    if row_count >= EXCEL_WARNING_ROWS:
        pct = (row_count / EXCEL_MAX_DATA_ROWS) * 100.0
        logger.warning(
            "ALERTA CAPACIDAD EXCEL: la hoja '%s' tiene %d filas (%.1f%% del límite de %d).",
            sheet_name,
            row_count,
            pct,
            EXCEL_MAX_DATA_ROWS,
        )


def _excel_writer_kwargs(engine: str) -> dict:
    if engine == "xlsxwriter":
        return {"options": {"strings_to_formulas": False, "strings_to_urls": False}}
    return {}


def _atomic_write_target(target: Path, write_fn) -> None:
    tmp_target = target.with_name(f".~tmp_{uuid4().hex[:8]}_{target.name}")
    try:
        try:
            write_fn(tmp_target, "xlsxwriter")
        except Exception:
            if tmp_target.exists():
                tmp_target.unlink(missing_ok=True)
            write_fn(tmp_target, "openpyxl")

        last_perm_exc: PermissionError | None = None
        for attempt in range(3):
            try:
                os.replace(tmp_target, target)
                last_perm_exc = None
                break
            except PermissionError as exc:
                last_perm_exc = exc
                if attempt < 2:
                    time.sleep(0.35)
        if last_perm_exc is not None:
            raise PermissionError(
                f"No se pudo actualizar '{target.name}' porque está abierto o bloqueado (Excel/Power BI). Ciérralo e intenta nuevamente."
            ) from last_perm_exc
    finally:
        if tmp_target.exists():
            try:
                tmp_target.unlink()
            except Exception as exc:
                logger.debug("No se pudo eliminar temporal de exportacion '%s': %s", tmp_target.name, exc)


class ExcelReportExporter:
    def __init__(self, output_dir: Path) -> None:
        self.output_dir = Path(output_dir)

    def export(
        self,
        df: pd.DataFrame,
        report_name: str,
        control_info: dict | None = None,
        include_control_sheet: bool = False,
        timestamped: bool = False,
        sheet_name: str = "Data",
    ) -> Path:
        t0 = perf_counter()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        if timestamped:
            timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
            target = self.output_dir / f"{report_name}_{timestamp}.xlsx"
        else:
            target = self.output_dir / f"{report_name}.xlsx"

        # Paso 1: Filtrar columnas tecnicas de auditoria interna para entrega limpia a negocio
        business_cols = [c for c in df.columns if c not in TECHNICAL_COLUMNS]
        clean_df = df[business_cols]

        _atomic_write_target(
            target,
            lambda dest, eng: self._write(
                clean_df,
                dest,
                control_info,
                include_control_sheet=include_control_sheet,
                engine=eng,
                sheet_name=sheet_name,
            ),
        )

        logger.info("Export Excel exitoso: %s (%d filas, %d columnas, %.2fs)", target.name, len(clean_df), len(clean_df.columns), perf_counter() - t0)
        return target

    def export_multi_sheet(
        self,
        sheets: dict[str, pd.DataFrame],
        file_name: str,
        timestamped: bool = False,
    ) -> Path:
        t0 = perf_counter()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        stem = Path(file_name).stem
        if timestamped:
            timestamp = datetime.now().strftime("%Y-%m-%d_%H%M")
            target = self.output_dir / f"{stem}_{timestamp}.xlsx"
        else:
            target = self.output_dir / f"{stem}.xlsx"

        clean_sheets = {}
        for sname, df in sheets.items():
            business_cols = [c for c in df.columns if c not in TECHNICAL_COLUMNS]
            clean_sheets[sname] = df[business_cols]

        _atomic_write_target(
            target,
            lambda dest, eng: self._write_multi(clean_sheets, dest, engine=eng),
        )

        summary = ", ".join(f"{k}: {len(v)} filas" for k, v in clean_sheets.items())
        logger.info("Export Multi-Sheet Excel exitoso: %s (%s, %.2fs)", target.name, summary, perf_counter() - t0)
        return target

    @staticmethod
    def _write_multi(
        sheets: dict[str, pd.DataFrame],
        target: Path,
        engine: str,
    ) -> None:
        for sname, df in sheets.items():
            if len(df) > EXCEL_MAX_DATA_ROWS:
                raise ValueError(f"La hoja '{sname}' supera el límite de Excel ({len(df)} filas > {EXCEL_MAX_DATA_ROWS}).")
            _warn_if_near_excel_limit(sname, len(df))
        with pd.ExcelWriter(target, engine=engine, engine_kwargs=_excel_writer_kwargs(engine)) as writer:
            for sname, df in sheets.items():
                df.to_excel(writer, index=False, sheet_name=sname)

    @staticmethod
    def _write(
        df: pd.DataFrame,
        target: Path,
        control_info: dict | None,
        include_control_sheet: bool,
        engine: str,
        sheet_name: str = "Data",
    ) -> None:
        if len(df) > EXCEL_MAX_DATA_ROWS:
            raise ValueError(f"El reporte supera el límite de Excel ({len(df)} filas > {EXCEL_MAX_DATA_ROWS}).")
        _warn_if_near_excel_limit(sheet_name, len(df))
        with pd.ExcelWriter(target, engine=engine, engine_kwargs=_excel_writer_kwargs(engine)) as writer:
            df.to_excel(writer, index=False, sheet_name=sheet_name)
            if include_control_sheet and control_info:
                ctrl_df = pd.DataFrame(
                    [{"Metrica": k, "Valor": str(v)} for k, v in control_info.items()]
                )
                ctrl_df.to_excel(writer, index=False, sheet_name="CONTROL")
