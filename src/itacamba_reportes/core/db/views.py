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
    "vw_despacho_mes",
    "vw_despacho_mes2",
    "vw_rf_inicial",
    "vw_rf_proyeccion_cemento",
    "vw_precio_cerrado",
)


def _table_ref(name: str, is_mssql: bool) -> str:
    return f"[dbo].[{name}]" if is_mssql else f"[{name}]"


def _ventas_bi_select_sql(is_mssql: bool) -> str:
    tbl = _table_ref("int_ventas_bi", is_mssql)
    date_fields = {"fe_contabilizacion", "fecha_entrada", "fecha_valor"}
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
        elif field in date_fields:
            expr = f"CAST(d.[{field}] AS DATE)" if is_mssql else f"date(d.[{field}])"
        else:
            expr = f"d.[{field}]"
        exprs.append(f"    {expr} AS [{alias}]")
    return "SELECT\n" + ",\n".join(exprs) + f"\nFROM {tbl} d"


def _despacho_mes_select_sql(is_mssql: bool) -> str:
    tbl_dm = _table_ref("int_despacho_mes", is_mssql)
    tbl_pc = _table_ref("etl_period_control", is_mssql)
    tbl_q = _table_ref("int_query", is_mssql)
    if is_mssql:
        eff_anio = (
            f"COALESCE(dm.anio, "
            f"(SELECT TOP 1 anio FROM {tbl_pc} WHERE is_active_month = 1 ORDER BY anio DESC, mes DESC), "
            f"(SELECT TOP 1 anio FROM {tbl_q} WHERE anio IS NOT NULL ORDER BY id DESC), "
            f"YEAR(GETDATE()))"
        )
        eff_mes = (
            f"COALESCE(dm.mes, "
            f"(SELECT TOP 1 mes FROM {tbl_pc} WHERE is_active_month = 1 ORDER BY anio DESC, mes DESC), "
            f"(SELECT TOP 1 mes FROM {tbl_q} WHERE mes IS NOT NULL ORDER BY id DESC), "
            f"MONTH(GETDATE()))"
        )
        fecha_expr = (
            "DATEFROMPARTS(p.eff_anio, p.eff_mes, "
            "CASE WHEN COALESCE(p.dia, 1) < 1 THEN 1 "
            "WHEN COALESCE(p.dia, 1) > DAY(EOMONTH(DATEFROMPARTS(p.eff_anio, p.eff_mes, 1))) "
            "THEN DAY(EOMONTH(DATEFROMPARTS(p.eff_anio, p.eff_mes, 1))) "
            "ELSE COALESCE(p.dia, 1) END)"
        )
    else:
        eff_anio = (
            f"COALESCE(dm.anio, "
            f"(SELECT anio FROM {tbl_pc} WHERE is_active_month = 1 ORDER BY anio DESC, mes DESC LIMIT 1), "
            f"(SELECT anio FROM {tbl_q} WHERE anio IS NOT NULL ORDER BY id DESC LIMIT 1), "
            f"CAST(strftime('%Y', 'now') AS INTEGER))"
        )
        eff_mes = (
            f"COALESCE(dm.mes, "
            f"(SELECT mes FROM {tbl_pc} WHERE is_active_month = 1 ORDER BY anio DESC, mes DESC LIMIT 1), "
            f"(SELECT mes FROM {tbl_q} WHERE mes IS NOT NULL ORDER BY id DESC LIMIT 1), "
            f"CAST(strftime('%m', 'now') AS INTEGER))"
        )
        max_day_expr = (
            "CAST(strftime('%d', date(printf('%04d-%02d-01', p.eff_anio, p.eff_mes), '+1 month', '-1 day')) AS INTEGER)"
        )
        fecha_expr = (
            f"date(printf('%04d-%02d-%02d', p.eff_anio, p.eff_mes, "
            f"CASE WHEN COALESCE(p.dia, 1) < 1 THEN 1 "
            f"WHEN COALESCE(p.dia, 1) > {max_day_expr} THEN {max_day_expr} "
            f"ELSE COALESCE(p.dia, 1) END))"
        )
    return (
        "SELECT\n"
        "    p.gerencia AS [GERENCIA],\n"
        "    p.equipo AS [EQUIPO],\n"
        "    p.departamento AS [Departamento],\n"
        "    p.localidad AS [Localidad],\n"
        "    p.centro_distribucion AS [Centro de Distribución],\n"
        "    p.producto AS [Producto],\n"
        "    p.incoterms AS [Incoterms],\n"
        f"    {fecha_expr} AS [Fecha],\n"
        "    p.eff_mes AS [Mes],\n"
        "    p.dia AS [Día],\n"
        "    p.codigo_cliente AS [CODIGO CLIENTE],\n"
        "    p.rf AS [RF],\n"
        "    p.despacho_t AS [Despacho(t)],\n"
        "    p.rf_ajustado_im AS [RF AJUSTADO _ IM],\n"
        "    p.proyeccion AS [PROYECCIÓN],\n"
        "    p.nombre_cliente AS [NOMBRE CLIENTE],\n"
        "    p.vendedor AS [VENDEDOR],\n"
        "    CASE WHEN UPPER(COALESCE(p.tipo_venta, '')) LIKE '%AGENCIA%' THEN 'VENTA INDIRECTA' ELSE p.tipo_venta END AS [TIPO DE VENTA],\n"
        "    p.canal AS [CANAL],\n"
        "    p.semana2 AS [SEMANA2]\n"
        "FROM (\n"
        "    SELECT\n"
        "        dm.*,\n"
        f"        {eff_anio} AS eff_anio,\n"
        f"        {eff_mes} AS eff_mes\n"
        f"    FROM {tbl_dm} dm\n"
        ") p"
    )


def _despacho_mes2_select_sql(is_mssql: bool) -> str:
    vw = _table_ref("vw_despacho_mes", is_mssql)
    return (
        "SELECT\n"
        "    [GERENCIA],\n"
        "    [EQUIPO],\n"
        "    [Departamento],\n"
        "    [Localidad],\n"
        "    [Producto],\n"
        "    [CODIGO CLIENTE],\n"
        "    [TIPO DE VENTA],\n"
        "    [Fecha],\n"
        "    [Día],\n"
        "    [VENDEDOR],\n"
        "    [PROYECCIÓN]\n"
        f"FROM {vw}\n"
        "WHERE [PROYECCIÓN] IS NOT NULL AND [PROYECCIÓN] <> 0"
    )


def _rf_inicial_select_sql(is_mssql: bool) -> str:
    vw = _table_ref("vw_despacho_mes", is_mssql)
    return (
        "SELECT\n"
        "    [Incoterms],\n"
        "    [CODIGO CLIENTE],\n"
        "    [VENDEDOR],\n"
        "    [CANAL],\n"
        "    [GERENCIA],\n"
        "    [EQUIPO],\n"
        "    [Departamento],\n"
        "    [Localidad],\n"
        "    [Producto],\n"
        "    [TIPO DE VENTA],\n"
        "    [RF],\n"
        "    [Fecha]\n"
        f"FROM {vw}\n"
        "WHERE [RF] IS NOT NULL AND [RF] <> 0"
    )


def _rf_proyeccion_cemento_select_sql(is_mssql: bool) -> str:
    vw = _table_ref("vw_despacho_mes2", is_mssql)
    return (
        "SELECT\n"
        "    [GERENCIA],\n"
        "    [EQUIPO],\n"
        "    [Departamento] AS [DPTO],\n"
        "    [Localidad] AS [LOCALIDAD],\n"
        "    [Producto] AS [NOM CEMENTO],\n"
        "    [CODIGO CLIENTE] AS [PAGADOR],\n"
        "    [TIPO DE VENTA],\n"
        "    [Fecha] AS [DATE],\n"
        "    [Día] AS [DIA],\n"
        "    [VENDEDOR],\n"
        "    [PROYECCIÓN] AS [PROYECCIÓN CIERRE ]\n"
        f"FROM {vw}"
    )


def _precio_cerrado_select_sql(is_mssql: bool) -> str:
    tbl_v = _table_ref("int_ventas_bi", is_mssql)
    tbl_pc = _table_ref("etl_period_control", is_mssql)
    dpto_expr = "CASE WHEN UPPER(LTRIM(RTRIM(COALESCE(v.dpto, '')))) = 'GENERIC' THEN 'EXPORTACION' ELSE v.dpto END"
    date_expr = (
        "DATEFROMPARTS(v.anio, v.mes, 1)"
        if is_mssql
        else "date(printf('%04d-%02d-01', v.anio, v.mes))"
    )
    gerencia_expr = "CAST('' AS VARCHAR(150))" if is_mssql else "''"
    vol_expr = (
        "CAST(SUM(COALESCE(v.volumen_toneladas, 0)) AS DECIMAL(18, 4))"
        if is_mssql
        else "SUM(COALESCE(v.volumen_toneladas, 0))"
    )
    ing_expr = (
        "CAST(SUM(COALESCE(v.ingreso_bruto, 0)) AS DECIMAL(18, 4))"
        if is_mssql
        else "SUM(COALESCE(v.ingreso_bruto, 0))"
    )
    return (
        "SELECT\n"
        f"    {gerencia_expr} AS [GERENCIA],\n"
        f"    {gerencia_expr} AS [EQUIPO],\n"
        "    v.nombre_producto AS [MATERIAL],\n"
        f"    {dpto_expr} AS [DPTO],\n"
        f"    {vol_expr} AS [Volumen],\n"
        f"    {ing_expr} AS [Ingreso],\n"
        "    v.mes AS [MES],\n"
        f"    {date_expr} AS [DATE],\n"
        "    v.anio AS [AÑO]\n"
        f"FROM {tbl_v} v\n"
        f"INNER JOIN {tbl_pc} pc ON pc.anio = v.anio AND pc.mes = v.mes\n"
        "WHERE UPPER(pc.status) = 'CLOSED'\n"
        "  AND v.anio IS NOT NULL\n"
        "  AND v.mes IS NOT NULL\n"
        f"GROUP BY v.nombre_producto, {dpto_expr}, v.anio, v.mes"
    )


def get_view_select_sql(view_name: str, dialect_name: str = "mssql") -> str:
    is_mssql = str(dialect_name or "").lower().startswith("mssql")
    builders = {
        "vw_ventas_bi": _ventas_bi_select_sql,
        "vw_despacho_bi": _despacho_bi_select_sql,
        "vw_despacho_mes": _despacho_mes_select_sql,
        "vw_despacho_mes2": _despacho_mes2_select_sql,
        "vw_rf_inicial": _rf_inicial_select_sql,
        "vw_rf_proyeccion_cemento": _rf_proyeccion_cemento_select_sql,
        "vw_precio_cerrado": _precio_cerrado_select_sql,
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


def create_all_bi_views(executor: Any, dialect_name: str | None = None) -> list[str]:
    dname = _infer_dialect_name(executor, dialect_name)
    is_mssql = dname.lower().startswith("mssql")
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
    for view_name in reversed(BI_VIEW_NAMES):
        vref = _table_ref(view_name, is_mssql)
        if is_mssql:
            _exec_ddl(executor, f"IF OBJECT_ID('dbo.{view_name}', 'V') IS NOT NULL DROP VIEW {vref}")
        else:
            _exec_ddl(executor, f"DROP VIEW IF EXISTS {vref}")
        dropped.append(view_name)
    return dropped
