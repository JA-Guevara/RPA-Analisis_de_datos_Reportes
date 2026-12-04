from __future__ import annotations

import logging
from time import perf_counter
from typing import Any

from itacamba_reportes.core.audit.tracker import record_execution
from itacamba_reportes.outputs.ventas_bi.transform import transform_ventas_bi_month
from itacamba_reportes.outputs.ventas_bi.export import export_ventas_bi

logger = logging.getLogger(__name__)


def run_pipeline(
    force_rebuild: bool = False,
    do_export: bool = True,
    return_df: bool = False,
    is_closure: bool = False,
    target_month: tuple[int, int] | None = None,
) -> dict[str, Any]:
    t0 = perf_counter()
    logger.info("=== Iniciando pipeline VENTAS BI (Mes en curso) ===")
    try:
        affected_rows = transform_ventas_bi_month(
            force_rebuild=force_rebuild,
            is_closure=is_closure,
            target_month=target_month,
        )
        export_file = None
        df = None
        if do_export:
            if return_df:
                export_file, df = export_ventas_bi(return_df=True)
            else:
                export_file = export_ventas_bi()
        duration = perf_counter() - t0
        record_execution("ventas_bi", "SUCCESS", affected_rows, duration, f"affected={affected_rows}, export={export_file}")
        logger.info("=== Pipeline VENTAS BI completado exitosamente: %d filas en %.2fs ===", affected_rows, duration)
        res: dict[str, Any] = {"int_ventas_bi": affected_rows}
        if return_df:
            res["df"] = df
        return res
    except Exception as exc:
        duration = perf_counter() - t0
        record_execution("ventas_bi", "FAILED", 0, duration, str(exc))
        logger.exception("Error en pipeline VENTAS BI: %s", exc)
        raise
