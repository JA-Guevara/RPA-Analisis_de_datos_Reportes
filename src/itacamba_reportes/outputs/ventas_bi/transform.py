from __future__ import annotations

import logging
from time import perf_counter
from sqlalchemy import text
from sqlalchemy.engine import Engine

from itacamba_reportes.core.audit.period_control import (
    ensure_period_writable,
    infer_dominant_period,
    mark_historial_export_needed,
    prepare_period_transition,
    update_open_period_metrics,
)
from itacamba_reportes.core.db.connection import engine, get_engine

logger = logging.getLogger(__name__)

# Columnas SAP de origen vs Columnas calculadas derivadas
SOURCE_COLS = (
    "ejercicio", "sociedad", "organizacion_ventas", "centro", "division", "oficina_ventas",
    "canal_distribucion", "sector", "numero_cuenta", "centro_beneficio", "material",
    "unidad_medida_base", "periodo_contable", "clave_pais", "region_sap", "poblacion_sap",
    "grupo_vendedores", "pagador", "emisor_solicitante", "customer_bill_to", "destinatario",
    "grupo_clientes_2", "atributo_6", "atributo_7", "atributo_10", "clase_factura",
    "nombre_usuario", "texto", "numero_documento", "cantidad", "moneda_sociedad",
    "fe_contabilizacion", "fecha_entrada", "fecha_valor", "documento_comercial",
    "hora_entrada", "moneda_transaccion", "clave_moneda_transaccion", "moneda_fuerte",
    "clave_moneda_fuerte", "numero_doc_referencia", "numero_documento_2", "incoterms",
    "incoterms_parte_2", "clase_documento", "cond_pago", "dias_1", "numero_transporte", "e",
)

DERIVED_COLS = (
    "tipo_embalaje", "nombre_producto", "volumen_toneladas", "nombre_pagador",
    "nombre_solicitante", "vendedor_sap", "vendedor", "vendedor_ok", "gerencia", "equipo",
    "canal", "sub_canal", "dia", "mes", "anio", "tipo_venta", "localidad", "provincia",
    "dpto", "region_m", "ingreso_bruto", "dpto_pagador", "localidad_pagador",
    "codigo_cliente", "bonificaciones", "centro_distribucion", "zona_entrega", "nombre_destinatario",
)

BUSINESS_COLS = SOURCE_COLS + DERIVED_COLS


def _infer_gd20_period(active_eng: Engine) -> tuple[int, int] | None:
    period = infer_dominant_period("int_gd20", eng=active_eng)
    if period is not None:
        return period
    with active_eng.connect() as conn:
        row = conn.execute(
            text(
                "SELECT ejercicio, periodo_contable, COUNT(*) AS cnt "
                "FROM [int_gd20] "
                "WHERE ejercicio IS NOT NULL AND periodo_contable IS NOT NULL "
                "GROUP BY ejercicio, periodo_contable "
                "ORDER BY cnt DESC, ejercicio DESC, periodo_contable DESC"
            )
        ).fetchone()
    if row and row[0] is not None and row[1] is not None:
        return int(row[0]), int(row[1])
    return None


def _insert_ventas_bi_sql(
    conn: object,
    target_anio: int | None = None,
    target_mes: int | None = None,
) -> None:
    cols_sql = ", ".join(f"[{c}]" for c in BUSINESS_COLS)
    if target_anio is not None and target_mes is not None:
        conn.execute(  # type: ignore[attr-defined]
            text(
                f"INSERT INTO [int_ventas_bi] ({cols_sql}) "
                f"SELECT {cols_sql} FROM [int_gd20] "
                f"WHERE anio = :anio AND mes = :mes"
            ),
            {"anio": int(target_anio), "mes": int(target_mes)},
        )
        return
    conn.execute(  # type: ignore[attr-defined]
        text(f"INSERT INTO [int_ventas_bi] ({cols_sql}) SELECT {cols_sql} FROM [int_gd20]")
    )


def transform_ventas_bi_month(
    force_rebuild: bool = False,
    is_closure: bool = False,
    target_month: tuple[int, int] | None = None,
) -> int:
    _ = force_rebuild
    t0 = perf_counter()
    logger.info("Actualizando VENTAS BI en tabla acumulativa int_ventas_bi (solo mes activo)...")
    active_eng = engine if isinstance(engine, Engine) else get_engine()

    if target_month is not None:
        target_anio, target_mes = int(target_month[0]), int(target_month[1])
        dominant = _infer_gd20_period(active_eng)
        if dominant is not None and dominant != (target_anio, target_mes):
            logger.warning(
                "VENTAS BI: int_gd20 domina %04d-%02d pero el período objetivo del ciclo es %04d-%02d.",
                dominant[0],
                dominant[1],
                target_anio,
                target_mes,
            )
    else:
        period = _infer_gd20_period(active_eng)
        if period is None:
            with active_eng.connect() as conn:
                cnt = conn.execute(text("SELECT COUNT(*) FROM [int_gd20]")).scalar() or 0
            if int(cnt) == 0:
                logger.warning("int_gd20 esta vacio, nada que cargar en int_ventas_bi")
                return 0
            raise ValueError("int_gd20 tiene registros sin periodo valido (anio/mes) para cargar int_ventas_bi.")
        target_anio, target_mes = period

    with active_eng.connect() as conn:
        distinct_periods = [
            (int(r[0]), int(r[1]))
            for r in conn.execute(
                text("SELECT DISTINCT anio, mes FROM [int_gd20] WHERE anio IS NOT NULL AND mes IS NOT NULL ORDER BY anio, mes")
            ).fetchall()
        ]
        other_periods = [(y, m) for (y, m) in distinct_periods if (y, m) != (target_anio, target_mes)]
        if other_periods:
            logger.warning(
                "int_gd20 contiene múltiples períodos (%s); se procesará solo el mes objetivo %04d-%02d.",
                ", ".join(f"{y:04d}-{m:02d}" for y, m in distinct_periods),
                target_anio,
                target_mes,
            )
        stats = conn.execute(
            text(
                "SELECT COUNT(*), "
                "COALESCE(SUM(volumen_toneladas), 0), "
                "COALESCE(SUM(ingreso_bruto), 0), "
                "SUM(CASE WHEN canal = 'OTROS' OR vendedor IN ('0', 'OTROS') OR equipo = 'No encontrado' THEN 1 ELSE 0 END) "
                "FROM [int_gd20] WHERE anio = :y AND mes = :m"
            ),
            {"y": target_anio, "m": target_mes},
        ).fetchone()

    rows = int(stats[0]) if stats and stats[0] else 0
    if rows == 0:
        logger.warning("int_gd20 no tiene registros para %04d-%02d, nada que cargar en int_ventas_bi", target_anio, target_mes)
        return 0

    tot_vol = float(stats[1] or 0.0) if stats else 0.0
    tot_ing = float(stats[2] or 0.0) if stats else 0.0
    fallback_cnt = int(stats[3] or 0) if stats and len(stats) > 3 else 0
    if fallback_cnt > 0:
        logger.warning(
            "VENTAS BI (%04d-%02d): %d fila(s) con campos sin homologar (canal=OTROS / vendedor=OTROS / equipo=No encontrado).",
            target_anio,
            target_mes,
            fallback_cnt,
        )

    # Verifica candado CLOSED y ejecuta reemplazo + promocion + metricas dentro de la misma transaccion
    ensure_period_writable(target_anio, target_mes, eng=active_eng)

    promoted_prev: tuple[int, int] | None = None
    with active_eng.begin() as conn:
        ensure_period_writable(target_anio, target_mes, conn=conn)
        conn.execute(
            text("DELETE FROM [int_ventas_bi] WHERE anio = :y AND mes = :m"),
            {"y": target_anio, "m": target_mes},
        )
        _insert_ventas_bi_sql(conn, target_anio, target_mes)
        promoted_prev = prepare_period_transition(
            target_anio,
            target_mes,
            is_closure=is_closure,
            conn=conn,
            defer_historial_mark=True,
        )
        update_open_period_metrics(target_anio, target_mes, conn=conn)

    if promoted_prev is not None:
        mark_historial_export_needed(promoted_prev)

    logger.info(
        "VENTAS BI (%04d-%02d) actualizado en int_ventas_bi: %d filas | vol_gd20=%.2f t | ingreso_bruto=%.2f en %.2fs",
        target_anio,
        target_mes,
        rows,
        tot_vol,
        tot_ing,
        perf_counter() - t0,
    )
    return rows
