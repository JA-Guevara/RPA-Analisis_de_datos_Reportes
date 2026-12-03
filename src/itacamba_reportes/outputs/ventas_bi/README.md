# Slice de Salida: VENTAS BI (Histórico Multianual Unificado)

## Descripción
Consolida el histórico acumulado de ventas y el mes en curso en una única tabla SQL (`int_ventas_bi`) para consumo analítico y Power BI.

## Reglas de Acumulación por Período (`etl_period_control`)
- **Partición Lógica**: `(anio, mes)`.
- **Mes activo (`OPEN`)**: En cada corrida se reemplaza únicamente `WHERE anio = :anio AND mes = :mes` desde `int_gd20`.
- **Meses anteriores (`CLOSED`)**: Quedan bloqueados contra sobrescritura (`ensure_period_writable`) y conviven en la misma tabla `int_ventas_bi`.
