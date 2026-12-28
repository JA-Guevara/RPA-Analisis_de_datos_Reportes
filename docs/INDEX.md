# Bot - Itacamba_Reportes

Bot que reemplaza el proceso manual del `basepanel.xlsm`: lee los Excel que se descargan de SAP o que entrega el área, los limpia, calcula las columnas y genera los reportes VENTAS BI, DESPACHO BI y DESPACHO MES en SQL Server y en Excel.

## Mapa general

| Excel que entra | Módulo | Tablas que escribe | Lo usan |
|---|---|---|---|
| REFERENCIAS.xlsx (área, 13 hojas) | `referencias/` | `int_ref_almacen`, `int_ref_centro`, `int_ref_equipo`, `int_ref_material`, `int_ref_localidad`, `int_ref_semana`, `int_ref_ruta`, `int_ref_traslado`, `int_ref_renombre_material`, `int_ref_producto_despacho_mes`, `int_ref_donacion`, `int_ref_vendedor_fijo`, `int_ref_parametro` | cartera, query, gd20, despacho_bi, despacho_mes |
| CARTERA*.xlsx (correo automático) | `cartera/` | `stg_cartera`, `int_cartera` | gd20, despacho_bi, despacho_mes |
| GD20*.xlsx (SAP GD20) | `gd20/` | `stg_gd20`, `int_gd20` | ventas_bi |
| QUERY*.xlsx (SAP ZVCSD381) | `query/` | `stg_query`, `int_query` | despacho_bi, despacho_mes |
| PROYECCION-SEMANAL.xlsx (área) | `proyeccion/` | `stg_proyeccion` | despacho_mes |

| Reporte que sale | Módulo | Combina | Tabla / Vista BI | Excel exportado |
|---|---|---|---|---|
| VENTAS BI | `ventas_bi/` | `int_gd20` + histórico | `int_ventas_bi` / `dbo.vw_ventas_bi` (74 cols) | `VENTAS.xlsx` (hoja `VENTAS`, ventana móvil `VENTAS_EXCEL_ANIOS_ATRAS=1`) |
| DESPACHO BI | `despacho_bi/` | `int_query` + referencias + cartera + histórico | `int_despacho_bi` / `dbo.vw_despacho_bi` (79 cols) | `VENTAS.xlsx` (hoja `DESPACHOS`, ventana móvil `VENTAS_EXCEL_ANIOS_ATRAS=1`) |
| DESPACHO MES | `despacho_mes/` | `int_query` + `stg_proyeccion` + referencias + cartera | `int_despacho_mes` / `dbo.vw_despacho_mes` (20 cols) | `DESPACHO_MES.xlsx` (hoja `DESPACHO_MES`) |
| TABLAS DE INFORME (parcial) | `despacho_mes/` | `int_despacho_mes` + `int_ventas_bi` (meses `CLOSED`) | `dbo.vw_despacho_mes2`, `dbo.vw_rf_inicial`, `dbo.vw_rf_proyeccion_cemento`, `dbo.vw_precio_cerrado` | `TABLAS_INFORME_BOT.xlsx` (`DESPACHO_MES2`, `RF INICIAL`, `RF PROYECCION` cemento, `PRECIO` cerrado) |

## Proceso

| Nivel | Qué es | Periodo | En el Excel | En el bot |
|---|---|---|---|---|
| Crudo | Excel tal como sale de SAP o del área | Lo que traiga la descarga | Archivos de `archivos\` | Tablas `stg_*` |
| Compuesto del mes | Crudo + columnas calculadas con REFERENCIAS y CARTERA | Solo el mes en curso, hasta ayer | Hojas BASE PANEL (GD20) y QUERY | `int_gd20`, `int_query` |
| BI | Compuesto del mes acumulado con el histórico | Todos los meses | VENTAS BI = HISTORIAL VENTAS (hoja VENTAS) + BASE PANEL; DESPACHOS BI = HISTORIAL VENTAS (hoja DESPACHOS) + QUERY | `int_ventas_bi`, `int_despacho_bi` |
| Resumen del mes | Despacho real hasta ayer + proyección desde hoy | Solo el mes en curso | DESPACHO_MES = QUERY + RF AJUSTADO SEMANAL | `int_despacho_mes` |

En resumen: **VENTAS BI es el GD20 compuesto de cada día acumulado con su histórico**, y **DESPACHO BI es la QUERY compuesta acumulada con su histórico**. Al cerrar el mes, el compuesto del mes pasa al histórico y el siguiente mes empieza vacío.

Estado actual del bot frente a ese proceso:

| Reporte | Acumula histórico | Detalle |
|---|---|---|
| `VENTAS BI` | `Sí` | `int_ventas_bi` acumula todos los períodos (`anio`, `mes`) y solo recalcula el mes abierto (`OPEN`) |
| `DESPACHO BI` | `Sí` | `int_despacho_bi` acumula todos los períodos (`anio`, `mes`) y solo recalcula el mes abierto (`OPEN`) |
| `Histórico anterior` | Importable | Se importa a `int_ventas_bi` e `int_despacho_bi` con `load-historial --before YYYY-MM` |

## Documentos de Arquitectura y Flujo

- **`DECISIONES_ARQUITECTURA_ELT.md`**: Registro exhaustivo de decisiones (ADRs), diagramas del flujo ELT, justificación técnica del enfoque *Database-First*, purga de emuladores en RAM y traducción de macros VBA a SQL nativo.
- **`FLUJO.md`**: Paso a paso del Excel y del bot hasta VENTAS BI y DESPACHO BI, puntos de control para calibrar y qué falta para coincidir al 100 %.

## Estructura oficial (Database-First ELT & Vertical Slicing)

```
main.py                         entrada: python main.py <comando>
src/itacamba_reportes/
  core/                         motor compartido (agnóstico al negocio): db, io, audit, settings
  inputs/                       vertical slices de entrada (un módulo por cada Excel entrante)
    referencias/                catálogos maestros (almacén, centros, equipos, materiales, rutas)
    cartera/                    catastro de clientes y donaciones
    query/                      despachos operativos SAP ZBCS (layout IM de 24 columnas)
    gd20/                       movimientos contables SAP GD20 (BASE PANEL del mes)
    proyeccion/                 metas comerciales PROYECCION-SEMANAL.xlsx (RF y RF ajustado)
  outputs/                      vertical slices de salida (reportes y acumulados BI)
    ventas_bi/                  histórico acumulado multianual de ventas (int_ventas_bi)
    despacho_bi/                histórico acumulado multianual de despachos (int_despacho_bi)
    despacho_mes/               cierre y proyección del mes en curso (Query real + RF ajustado)
  sap/                          módulo RPA para automatización de descargas SAP GUI (selectors, session, actions)
  cli.py                        punto de entrada CLI con comandos run-* y run-all
docs/                           INDEX.md, FLUJO.md, DECISIONES_ARQUITECTURA_ELT.md
tests/                          pruebas automatizadas
alembic/                        migraciones de base de datos
storage/                        logs, estado de corridas y huellas de archivos
```
```

## Arquitectura del Sistema (Database-First ELT)

El flujo operativo se basa en la separación estricta entre ingestión, transformación SQL y consumo:

```
[Archivos Excel Crudos / SAP RPA]
       │
       ▼  (Lectura ultrarrápida Rust Calamine)
[Tablas Staging stg_*]
       │
       ▼  (transform.sql nativo en SQL Server)
[Tablas Intermedias int_*]
       │
       ▼  (Acumulación por (anio, mes) + bloqueo CLOSED)
[Salidas Analíticas int_ventas_bi / int_despacho_bi / int_despacho_mes]
       │
       ├──► Power BI (DirectQuery / Import)
       └──► Exportador Excel sin columnas técnicas
```

Dentro de cada slice de entrada u objetivo (`inputs/` y `outputs/`):
- `ingest.py`: Carga el archivo crudo a tablas `stg_*`.
- `transform.sql`: Consulta T-SQL con la lógica de negocio, cruces y macros.
- `models.py`: Declaración de esquemas DDL SQLAlchemy.
- `pipeline.py`: Orquestador del slice.
- `README.md`: Diccionario de datos y especificación técnica.

## Comandos CLI Disponibles

| Comando | Acción Ejecutada |
|---|---|
| `python main.py run-referencias` | Ingesta atómica de las 13 hojas de REFERENCIAS a `int_ref_*` |
| `python main.py run-cartera` | Ingesta de cartera y macro `ModificarDonaciones` (`int_ref_donacion`) a `int_cartera` |
| `python main.py run-query` | Ingesta de ZVCSD381 y filtrado del mes a `int_query` |
| `python main.py run-proyeccion` | Ingesta de metas RF ajustado a `stg_proyeccion` |
| `python main.py run-gd20 [--fin-de-mes]` | Ingesta y transformación de GD20 |
| `python main.py run-ventas-bi` | Actualización del mes activo en tabla acumulativa `int_ventas_bi` |
| `python main.py run-despacho-bi` | Actualización del mes activo en tabla acumulativa `int_despacho_bi` |
| `python main.py run-despacho-mes` | Resumen mensual Real + Proyección y exportación de `DESPACHO_MES.xlsx` |
| `python main.py run-all [--fin-de-mes] [--con-sap]` | Ejecución integral secuencial con bloqueo exclusivo (`sp_getapplock` + lock local) |
| `python main.py download-sap -t <tx> ...` | Descarga parametrizada de reportes desde SAP GUI (RPA) |
| `python main.py init-db` | Aplica las migraciones Alembic pendientes y sincroniza las 7 vistas SQL BI (`dbo.vw_*`). Los demás comandos verifican la revisión y fallan sin DDL automático si la BD está desactualizada (`SCHEMA_AUTO_MIGRATE=false`) |
| `python main.py sync-views` | Crea o actualiza en BD las 7 vistas SQL oficiales para Power BI y `Tablas de informe` sin tocar datos |
| `python main.py export-tablas-informe` | Exporta `TABLAS_INFORME_BOT.xlsx` (`DESPACHO_MES2`, `RF INICIAL`, `RF PROYECCION` cemento y `PRECIO` cerrado) |
| `python main.py clean-db [--drop] [--allow-closed]` | Vacía o elimina tablas (bloqueado si existen meses `CLOSED` salvo `--allow-closed`) |
| `python main.py reset-db [--allow-closed]` | Recreación limpia de esquema + vistas BI desde `0001_baseline` (bloqueado si existen meses `CLOSED` salvo `--allow-closed`) |

## Convenciones

- Código en inglés (carpetas, archivos, clases, funciones).
- Datos de negocio en español, igual que en SAP y en el Excel: nombres de tablas, columnas, claves de configuración y hojas.
- Sin docstrings ni comentarios en los `.py`. Si algo necesita explicación, va al `README.md` del módulo.
- Datos que cambia el área (listas, asignaciones, ajustes) van en REFERENCIAS.xlsx o como constantes en MAYÚSCULAS al inicio del `transform.py` del reporte.
- Configuración en Python, no en YAML: si un valor está mal escrito, el bot falla al arrancar con el nombre exacto.
- `ruff check .` y `ruff format .` antes de guardar cambios (configuración en `ruff.toml`).
- `python -m pytest -q` debe pasar antes de usar una versión en producción.

## Nombres en código vs tablas

| Clase | Tabla |
|---|---|
| `ChannelRefModel` | `int_ref_almacen` |
| `CenterRefModel` | `int_ref_centro` |
| `SalesTeamRefModel` | `int_ref_equipo` |
| `LocalityRefModel` | `int_ref_localidad` |
| `MaterialRefModel` | `int_ref_material` |
| `ParameterRefModel` | `int_ref_parametro` |
| `DonationRefModel` | `int_ref_donacion` |
| `TransferRefModel` | `int_ref_traslado` |
| `MaterialRenameRefModel` | `int_ref_renombre_material` |
| `DispatchMonthProductRefModel` | `int_ref_producto_despacho_mes` |
| `FixedSellerRefModel` | `int_ref_vendedor_fijo` |
| `WeekRefModel` | `int_ref_semana` |
| `RouteRefModel` | `int_ref_ruta` |
| `CustomerStgModel` / `CustomerIntModel` | `stg_cartera` / `int_cartera` |
| `Gd20StgModel` / `Gd20IntModel` | `stg_gd20` / `int_gd20` |
| `QueryStgModel` / `QueryIntModel` | `stg_query` / `int_query` |
| `SalesBiIntModel` | `int_ventas_bi` |
| `DispatchBiIntModel` | `int_despacho_bi` |
| `DispatchMonthIntModel` | `int_despacho_mes` |
| `PipelineExecutionModel` | `pipeline_executions` |

## Instalación

1. Python 3.12 y ODBC Driver 17 o 18 for SQL Server (poner el nombre exacto en `DB_DRIVER` del `.env`; el valor por defecto `SQL Server` es el driver antiguo de Windows).
2. Crear el entorno virtual **fuera de OneDrive**: `python -m venv C:\venvs\itacamba_reportes`.
3. `pip install -r requirements.txt` y, para desarrollo, `pip install pytest ruff`.
4. Copiar `.env` con `DATABASE_URL` (o `DB_*`), `DATA_PATH` y `EXPORT_PATH`.
5. `python main.py init-db` para crear o actualizar el esquema con Alembic, y `alembic check` para confirmar que no hay diferencias con los modelos (ver `alembic/README`).

## Historial de cambios

- **Integración directa Power BI + ventana móvil Excel (`28-12-2026`)**: normalización `GENERIC -> EXPORTACION` llevada a SQL (`gd20/transform.sql` y `load-historial`), 7 vistas SQL oficiales (`dbo.vw_ventas_bi`, `dbo.vw_despacho_bi`, `dbo.vw_despacho_mes`, `dbo.vw_despacho_mes2`, `dbo.vw_rf_inicial`, `dbo.vw_rf_proyeccion_cemento`, `dbo.vw_precio_cerrado`), script DBA `scripts/sql/setup_powerbi_readonly.sql`, `VENTAS.xlsx` de control con ventana móvil configurable (`VENTAS_EXCEL_ANIOS_ATRAS=1`, hojas `VENTAS` 74 cols y `DESPACHOS` 79 cols), retiro del export automático redundante de `HISTORIAL VENTAS.xlsx`, hoja `DESPACHO_MES` en `DESPACHO_MES.xlsx` y exportación parcial `TABLAS_INFORME_BOT.xlsx`.
- **Alineación histórica y actual (`04-12-2026`)**: la tabla `int_ref_*` ingiere las 13 hojas reales de `REFERENCIAS.xlsx`; `ensure_schema_current()` solo valida sin DDL automático por defecto (`init-db` / `reset-db`), `run_elt_cycle` usa `sp_getapplock` + bloqueo local, `clean-db`/`reset-db` protegen períodos `CLOSED`, y `period_control` soporta `DIAS_GRACIA_CIERRE`.

| Fecha | Cambio | Motivo |
|---|---|---|
| 22-10-2026 | **Alembic como única fuente del esquema y BD nueva**: se borran las migraciones 0001/0002 (412 diferencias con los modelos) y se genera `0001_baseline` desde los modelos. `init-db` ejecuta `alembic upgrade head`; las corridas verifican la versión en vez de hacer `create_all`. `sector` y `grupo_clientes_2` pasan a texto en `int_gd20` e `int_ventas_bi` (los valores `4A` y `7G9` hacían fallar la carga en SQL Server). Verificado en SQL Server 2022: `alembic check` sin diferencias, `run-all` completo en ~21 s y sin duplicar en una segunda corrida. Respaldo previo: rama `reset-alembic`, etiqueta `antes-reset-alembic`. | El esquema de la BD no coincidía con el código y GD20 no cargaba en SQL Server |
| 22-10-2026 | **Arquitectura Database-First ELT & Vertical Slicing**: Ingesta cruda directa a staging (`stg_*`) y transformaciones/cruces masivos resueltos directamente en la Base de Datos (SQL Server). Purga del emulador de Excel en memoria RAM (`ColumnEngine`, specs y lookups en Python). Soporte de la nueva QUERY (24 cols) e integración de `PROYECCION-SEMANAL.xlsx` mediante unión vertical para `despacho_mes`. Documentado en `docs/DECISIONES_ARQUITECTURA_ELT.md`. | Rendimiento masivo, eliminar cuello de botella de red/RAM y garantizar mantenibilidad |
| 22-10-2026 | Arquitectura limpia: `domain/` (fichas, puertos, cruces), `application/` (un pipeline genérico en lugar de 6), `reports/` (`definition.py` + `transform.py` + `contracts.py` por reporte), `infrastructure/` (SQL Server, Excel, estado, modo local), `interfaces/` (cli). Nuevo `--sin-bd` y `tools/calibrate_gd20.py`. Mismos resultados (comparación sobre octubre-2026: todas las tablas, controles y DDL idénticos; única diferencia, la opción nueva `--sin-bd`). | Escalar y mantener |
| 22-10-2026 | Estructura por capas: un módulo por Excel en la raíz de `src/itacamba_reportes/` con `source.py` + `calculations.py` + `pipeline.py`; todo lo de la BD en `persistence/`; herramientas en `shared/` (desaparecen `core/`, `inputs/`, `outputs/`). Reglas de dependencias verificadas por pruebas. Corregido `tools/check_db_connection.py`, que fallaba al importar desde la v2. Misma salida (25 de 25 elementos idénticos sobre octubre-2026). | Todo lo del Excel en una carpeta y lo de la BD en otra |
| 22-10-2026 | Configuración de YAML a Python: 9 archivos `.yaml` → `config.py` + `columns.py` por módulo, con los mismos valores (48 valores de configuración y 44 columnas comparados uno a uno) y la misma salida (25 de 25 elementos idénticos sobre octubre-2026). Se quitan PyYAML y Pydantic. Pruebas nuevas: motor de columnas, cruces apuntan a tablas/columnas reales, tablas de columnas de los README al día. | Errores detectados al arrancar, autocompletado, una sola fuente por valor |
| 22-10-2026 | Reestructuración v2: módulos por Excel (`inputs/`) y por reporte (`outputs/`), motor en `core/`, nombres en inglés, sin docstrings ni comentarios, README por módulo. Mismos resultados que la versión anterior (prueba de equivalencia sobre octubre-2026: 24 de 24 elementos idénticos). | Orden y mantenimiento |
| 22-10-2026 | Carpetas de módulos en español: `referencias`, `cartera`, `gd20`, `query`, `proyeccion`, `ventas_bi`, `despacho_bi`, `despacho_mes`. | Acordado con el equipo |
| 22-10-2026 | `cli.main()` completado: ahora devuelve código 1 cuando un pipeline falla (antes devolvía 0) e imprime el resumen final. | Bug: el fallo no llegaba al programador de tareas |
| 22-10-2026 | Eliminado código sin uso: `NombreDestQueryRule` (apagada por configuración), `_rule_codigo_cliente_zero_fill` (no se llamaba), `manifest.py` y los `manifest.yaml`, `load_all_excel_sources`, `load_column_catalog`, `get_lookup`. | Limpieza |
| 22-10-2026 | `requirements.txt` con las dependencias reales del proyecto. | El anterior listaba paquetes de otro proyecto |
