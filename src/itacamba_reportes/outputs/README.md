# Outputs - Slices Verticales de Salida y Reportes BI

Agrupa los módulos que producen los reportes consumidos por Power BI, la Gerencia Comercial y Operaciones.

## Slices de Salida

### 1. `ventas_bi` - Histórico Acumulativo de Ventas Multianual
- **Fuente:** `int_gd20` (BASE PANEL del mes) cargado directamente hacia `int_ventas_bi`.
- **Lógica:** Tabla acumulativa única multianual por `(anio, mes)` controlada por `etl_period_control`:
  - Solo reemplaza las filas del mes activo (`OPEN`) en `int_ventas_bi` (`DELETE/INSERT WHERE anio = :y AND mes = :m`).
  - Los períodos históricos o cerrados (`CLOSED`) quedan protegidos contra modificación accidental y conviven en la misma tabla.
- **Exportación:** Hoja `VENTAS BI` en `VENTAS.xlsx` (o `PATH_VENTAS`).

### 2. `despacho_bi` - Histórico Real de Despachos
- **Fuente:** `int_query` (Despachos operativos) enriquecidos con cruces a `int_ref_*` y `int_cartera`.
- **Lógica:** Tabla acumulativa única multianual por `(anio, mes)` en `int_despacho_bi`. Al ejecutarse, reemplaza **únicamente el mes activo** (`OPEN`), preservando intactos los períodos `CLOSED`.
- **Regla de Oro:** **Nunca** incluye proyecciones ni metas RF; solo despachos reales.
- **Exportación:** Hoja `DESPACHOS BI` en `VENTAS.xlsx` (o `PATH_VENTAS`).

### 3. `despacho_mes` - Resumen Mensual Operativo + Proyección
- **Fuente:** Unión vertical (`UNION ALL`) de:
  1. `int_query`: Despachos reales ejecutados hasta el día de ayer.
  2. `stg_proyeccion`: Proyección comercial semanal (`RF AJUSTADO SEMANAL`) desde el día de hoy hasta fin de mes.
- **Métrica Clave:** `PROYECCION = CASE WHEN dia < dia_corte THEN despacho_t ELSE rf_ajustado_im END`.
- **Exportación:** `storage/exports/DESPACHO_MES_YYYY-MM-DD_HHMM.xlsx`.
