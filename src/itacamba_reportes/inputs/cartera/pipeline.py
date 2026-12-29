from __future__ import annotations

import logging
from time import perf_counter

from itacamba_reportes.core.audit.tracker import record_execution
from itacamba_reportes.core.db.connection import engine
from itacamba_reportes.core.io.reader import FastExcelReader
from itacamba_reportes.core.settings import EnvConfig
from itacamba_reportes.core.state import cached_table_rows_if_unchanged, save_file_signature
from itacamba_reportes.inputs.cartera.ingest import CARTERA_SPEC, ingest_cartera
from itacamba_reportes.inputs.cartera.transform import transform_cartera

logger = logging.getLogger(__name__)


def run_pipeline(force: bool = False) -> dict[str, int]:
    t0 = perf_counter()
    logger.info("=== Iniciando pipeline CARTERA ===")
    try:
        reader = FastExcelReader(CARTERA_SPEC, EnvConfig.require_cartera_path())
        file_path = reader.resolve_path()

        cached_stg = cached_table_rows_if_unchanged("cartera", file_path, "stg_cartera", engine, force=force)
        if cached_stg is not None:
            logger.info("CARTERA sin cambios detectados (%s, %d filas en stg_cartera); ejecutando solo cruce SQL.", file_path.name, cached_stg)
            stg_rows = 0
        else:
            stg_rows = ingest_cartera()
            save_file_signature("cartera", file_path)

        int_rows = transform_cartera()
        duration = perf_counter() - t0
        record_execution("cartera", "SUCCESS", int_rows, duration, f"stg={stg_rows}, int={int_rows}")
        logger.info("=== Pipeline CARTERA completado: %d filas en %.2fs ===", int_rows, duration)
        return {"stg_cartera": stg_rows, "int_cartera": int_rows}
    except Exception as exc:
        duration = perf_counter() - t0
        record_execution("cartera", "FAILED", 0, duration, str(exc))
        logger.exception("Error en pipeline CARTERA: %s", exc)
        raise
