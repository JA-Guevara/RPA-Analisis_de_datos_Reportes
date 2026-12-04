# Slice de Entrada: REFERENCIAS.xlsx

## Descripción
Lee las **13 hojas maestras y de reglas** del archivo `REFERENCIAS.xlsx` y las carga atómicamente en Base de Datos (`int_ref_*`) validando estructura y filas en memoria antes de truncar.

## Tablas Generadas
- `int_ref_almacen`: Relación de descripción SAP, Canal y Segmento (`segmento`: `String(100)`).
- `int_ref_centro`: Centros de distribución y clientes con tipo de venta (`VENTA DIRECTA`, `VENTA INDIRECTA`, `AGENCIA ITACAMBA`).
- `int_ref_equipo`: Vendedores, grupos de vendedores, equipo comercial y gerencia.
- `int_ref_localidad`: Mapeo de localidad de despacho a localidad IM.
- `int_ref_material`: Códigos y descripciones oficiales de materiales (`codigo`: `BigInteger`).
- `int_ref_semana`: Equivalencia de día a semana comercial (`dia`: `Integer` del 1 al 31).
- `int_ref_ruta`: Códigos de ruta, descripción, departamento y localidad (con deduplicación preventiva por `codigo_ruta`).
- `int_ref_traslado`: Pares `centro_proveedor` + `codigo_destinatario` clasificados como traslados en `query`.
- `int_ref_renombre_material`: Homologaciones de materiales SAP (`BRÓTER`) aplicadas en `query`.
- `int_ref_producto_despacho_mes`: Lista oficial de SKUs de cemento incluidos en `despacho_mes`.
- `int_ref_donacion`: Clientes especiales marcados como `DONACION` en `cartera`.
- `int_ref_vendedor_fijo`: Excepciones fijas de vendedor por `codigo_cliente` y `departamento` para `despacho_bi`.
- `int_ref_parametro`: Parámetros operativos (`CUENTA_BONIFICACION`, `FACTOR_IVA`, `FACTOR_M3_A_T`, `BOLSAS_POR_TONELADA`, y opcionalmente `DIAS_GRACIA_CIERRE`, `MES_PROYECCION`).

## Estrategia de Carga
Validación completa en memoria seguida de truncado y carga transaccional (`bulk_insert_df`) para asegurar que cualquier ajuste del área comercial o contable se propague sin ediciones de código. Si un libro de pruebas antiguo omitiera alguna de las 6 hojas de reglas, se aplican valores compatibles con advertencia explícita en bitácora.
