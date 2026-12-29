from __future__ import annotations

from typing import Any

from sqlalchemy import text

from itacamba_reportes.core.io.column_mappings import (
    DESPACHO_BI_MAPPING,
    VENTAS_BI_EXPORT_MAPPING,
)

BI_VIEW_NAMES: tuple[str, ...] = (
    "vw_ventas_bi",
    "vw_despacho_bi",
)

OBSOLETE_BI_VIEW_NAMES: tuple[str, ...] = (
    "vw_precio_cerrado",
    "vw_rf_proyeccion_cemento",
    "vw_rf_inicial",
    "vw_despacho_mes2",
    "vw_despacho_mes",
)


def _table_ref(name: str, is_mssql: bool) -> str:
    return f"[dbo].[{name}]" if is_mssql else f"[{name}]"


def _ventas_bi_select_sql(is_mssql: bool) -> str:
    tbl = _table_ref("int_ventas_bi", is_mssql)
    date_fields = {"fe_contabilizacion", "fecha_entrada", "fecha_valor"}
    seller_fields = {"vendedor_sap", "vendedor", "vendedor_ok"}
    exprs: list[str] = []
    for field, alias in VENTAS_BI_EXPORT_MAPPING.items():
        if field == "dpto":
            expr = "CASE WHEN UPPER(LTRIM(RTRIM(COALESCE(v.dpto, '')))) = 'GENERIC' THEN 'EXPORTACION' ELSE v.dpto END"
        elif field == "region_m":
            expr = "CASE WHEN UPPER(LTRIM(RTRIM(COALESCE(v.region_m, '')))) = 'GENERIC' THEN 'EXPORTACION' ELSE v.region_m END"
        elif field == "dpto_pagador":
            expr = "CASE WHEN UPPER(LTRIM(RTRIM(COALESCE(v.dpto_pagador, '')))) = 'GENERIC' THEN 'EXPORTACION' ELSE v.dpto_pagador END"
        elif field == "tipo_venta":
            expr = "CASE WHEN UPPER(COALESCE(v.tipo_venta, '')) LIKE '%AGENCIA%' THEN 'VENTA INDIRECTA' ELSE v.tipo_venta END"
        elif field in seller_fields:
            expr = f"CASE WHEN LTRIM(RTRIM(COALESCE(v.[{field}], ''))) = '0' THEN 'OTROS' ELSE v.[{field}] END"
        elif field == "bonificaciones":
            expr = "CAST(COALESCE(v.bonificaciones, 0) AS DECIMAL(18, 4))" if is_mssql else "COALESCE(v.bonificaciones, 0)"
        elif field in date_fields:
            expr = f"CAST(v.[{field}] AS DATE)" if is_mssql else f"date(v.[{field}])"
        else:
            expr = f"v.[{field}]"
        exprs.append(f"    {expr} AS [{alias}]")
    return "SELECT\n" + ",\n".join(exprs) + f"\nFROM {tbl} v"


def _despacho_bi_select_sql(is_mssql: bool) -> str:
    tbl = _table_ref("int_despacho_bi", is_mssql)
    null_fields = {"xx"} | {f"columna{i}" for i in range(1, 13)}
    date_fields = {"fecha_salida", "fecha_facturacion"}
    exprs: list[str] = []
    for field, alias in DESPACHO_BI_MAPPING.items():
        if field in null_fields:
            expr = "CAST(NULL AS VARCHAR(1))"
        elif field == "tipo_venta":
            expr = "CASE WHEN UPPER(COALESCE(d.tipo_venta, '')) LIKE '%AGENCIA%' THEN 'VENTA INDIRECTA' ELSE d.tipo_venta END"
        elif field == "vendedor":
            expr = "CASE WHEN LTRIM(RTRIM(COALESCE(d.vendedor, ''))) = '0' THEN 'OTROS' ELSE d.vendedor END"
        elif field in date_fields:
            expr = f"CAST(d.[{field}] AS DATE)" if is_mssql else f"date(d.[{field}])"
        else:
            expr = f"d.[{field}]"
        exprs.append(f"    {expr} AS [{alias}]")
    return "SELECT\n" + ",\n".join(exprs) + f"\nFROM {tbl} d"


def get_view_select_sql(view_name: str, dialect_name: str = "mssql") -> str:
    is_mssql = str(dialect_name or "").lower().startswith("mssql")
    builders = {
        "vw_ventas_bi": _ventas_bi_select_sql,
        "vw_despacho_bi": _despacho_bi_select_sql,
    }
    if view_name not in builders:
        raise ValueError(f"Vista BI desconocida: {view_name}")
    return builders[view_name](is_mssql)


def _exec_ddl(executor: Any, sql: str) -> None:
    if hasattr(executor, "get_context"):
        executor.execute(sql)
    else:
        executor.execute(text(sql))


def _infer_dialect_name(executor: Any, dialect_name: str | None) -> str:
    if dialect_name:
        return dialect_name
    if hasattr(executor, "dialect") and getattr(executor.dialect, "name", None):
        return str(executor.dialect.name)
    if hasattr(executor, "get_context"):
        return str(executor.get_context().dialect.name)
    return "mssql"


def _drop_view_if_exists(executor: Any, view_name: str, is_mssql: bool) -> None:
    vref = _table_ref(view_name, is_mssql)
    if is_mssql:
        _exec_ddl(executor, f"IF OBJECT_ID('dbo.{view_name}', 'V') IS NOT NULL DROP VIEW {vref}")
    else:
        _exec_ddl(executor, f"DROP VIEW IF EXISTS {vref}")


def create_all_bi_views(executor: Any, dialect_name: str | None = None) -> list[str]:
    dname = _infer_dialect_name(executor, dialect_name)
    is_mssql = dname.lower().startswith("mssql")
    for obsolete_name in OBSOLETE_BI_VIEW_NAMES:
        _drop_view_if_exists(executor, obsolete_name, is_mssql)

    created: list[str] = []
    for view_name in BI_VIEW_NAMES:
        select_sql = get_view_select_sql(view_name, dname)
        vref = _table_ref(view_name, is_mssql)
        if is_mssql:
            _exec_ddl(executor, f"CREATE OR ALTER VIEW {vref} AS\n{select_sql}")
        else:
            _exec_ddl(executor, f"DROP VIEW IF EXISTS {vref}")
            _exec_ddl(executor, f"CREATE VIEW {vref} AS\n{select_sql}")
        created.append(view_name)
    return created


def drop_all_bi_views(executor: Any, dialect_name: str | None = None) -> list[str]:
    dname = _infer_dialect_name(executor, dialect_name)
    is_mssql = dname.lower().startswith("mssql")
    dropped: list[str] = []
    for view_name in (*OBSOLETE_BI_VIEW_NAMES, *reversed(BI_VIEW_NAMES)):
        _drop_view_if_exists(executor, view_name, is_mssql)
        dropped.append(view_name)
    return dropped
