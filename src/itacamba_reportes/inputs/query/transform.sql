-- ====================================================================
-- Slice: QUERY (SAP ZBCS)
-- Transformación: stg_query -> int_query (Filtro mes y clasificación)
-- ====================================================================

TRUNCATE TABLE [int_query];

WITH ref_ruta AS (
    SELECT
        codigo_ruta,
        localidad,
        departamento,
        ROW_NUMBER() OVER (PARTITION BY UPPER(LTRIM(RTRIM(codigo_ruta))) ORDER BY id) AS rn
    FROM [int_ref_ruta]
    WHERE codigo_ruta IS NOT NULL AND LTRIM(RTRIM(codigo_ruta)) <> ''
),
ref_traslado AS (
    SELECT DISTINCT
        UPPER(LTRIM(RTRIM(centro_proveedor))) AS centro_proveedor,
        codigo_destinatario
    FROM [int_ref_traslado]
    WHERE centro_proveedor IS NOT NULL
      AND LTRIM(RTRIM(centro_proveedor)) <> ''
      AND codigo_destinatario IS NOT NULL
),
ref_cen_orig AS (
    SELECT
        UPPER(LTRIM(RTRIM(centro))) AS key_centro,
        nombre,
        ROW_NUMBER() OVER (PARTITION BY UPPER(LTRIM(RTRIM(centro))) ORDER BY id) AS rn
    FROM [int_ref_centro]
    WHERE centro IS NOT NULL AND LTRIM(RTRIM(centro)) <> ''
)
INSERT INTO [int_query] (
    fecha_salida,
    dia,
    mes,
    anio,
    nro_pedido,
    incoterm,
    centro_origen,
    nom_centro_origen,
    centro_destino,
    nom_centro_destino,
    cod_material,
    material,
    cod_ruta,
    nom_ruta,
    cod_destinatario,
    nom_destinatario,
    cod_pagador,
    pagador,
    precio_pedido,
    unidad_entrega,
    fecha_facturacion,
    nro_factura,
    tipo_pos_pedido,
    documento_referencia,
    codigo_ferretero,
    despacho_t,
    traslados_t,
    centro_distribucion,
    localidad,
    departamento
)
SELECT 
    f_calc.fecha_efectiva AS fecha_salida,
    DAY(f_calc.fecha_efectiva) AS dia,
    MONTH(f_calc.fecha_efectiva) AS mes,
    YEAR(f_calc.fecha_efectiva) AS anio,
    q.nro_pedido,
    COALESCE(q.incoterm, 'OTROS') AS incoterm,
    q.centro_origen,
    q.nom_centro_origen,
    q.centro_destino,
    q.nom_centro_destino,
    q.cod_material,
    COALESCE(rm.descripcion_reporte, q.material) AS material,
    q.cod_ruta,
    q.nom_ruta,
    q.cod_destinatario,
    q.nom_destinatario,
    q.cod_pagador,
    q.pagador,
    q.precio_pedido,
    q.unidad_entrega,
    q.fecha_facturacion,
    q.nro_factura,
    q.tipo_pos_pedido,
    q.documento_referencia,
    q.codigo_ferretero,
    CASE
        WHEN tr.codigo_destinatario IS NOT NULL THEN 0
        ELSE COALESCE(q.cantidad_ton, 0)
    END AS despacho_t,
    CASE
        WHEN tr.codigo_destinatario IS NOT NULL THEN COALESCE(q.cantidad_ton, 0)
        ELSE 0
    END AS traslados_t,
    COALESCE(
        NULLIF(LTRIM(RTRIM(cen_orig.nombre)), ''),
        CASE q.centro_origen
            WHEN '4B09' THEN 'CD COCHABAMBA'
            WHEN '4B06' THEN 'FABRICA YACUSES'
            WHEN '4B05' THEN 'CD GUARACACHI'
            WHEN '4B01' THEN 'FAB. GB MINERALES'
            WHEN '4B03' THEN 'VCBO - CD SANTA CRUZ'
            WHEN '4B04' THEN 'VCBO - MOLIENDA'
            WHEN '4B60' THEN 'CD EL ALTO'
            WHEN '4B63' THEN 'CD MONTERO'
            WHEN '4B94' THEN 'CHACHI'
            WHEN '4B1A' THEN 'CENTRO INSUMOS'
            WHEN '4B3A' THEN 'CD INSUMOS'
            WHEN '4B12' THEN 'TERMINAL DE CARGA'
            ELSE 'OTROS'
        END
    ) AS centro_distribucion,
    COALESCE(r.localidad, NULLIF(c_dest.poblacion, '0'), q.nom_ruta, 'OTROS') AS localidad,
    COALESCE(r.departamento, NULLIF(c_dest.region_nombre, '0'), 'SANTA CRUZ') AS departamento
FROM [stg_query] q
CROSS APPLY (
    SELECT CASE 
        WHEN q.material = 'CLINQUER' AND q.fecha_salida IS NULL THEN q.fecha_creacion_entrega
        ELSE q.fecha_salida 
    END AS fecha_efectiva
) f_calc
LEFT JOIN ref_traslado tr
    ON tr.centro_proveedor = UPPER(LTRIM(RTRIM(q.centro_origen)))
   AND tr.codigo_destinatario = q.cod_destinatario
OUTER APPLY (
    SELECT TOP 1 rm_src.descripcion_reporte
    FROM [int_ref_renombre_material] rm_src
    WHERE rm_src.descripcion_sap IS NOT NULL
      AND LTRIM(RTRIM(rm_src.descripcion_sap)) <> ''
      AND CHARINDEX(UPPER(LTRIM(RTRIM(rm_src.descripcion_sap))), UPPER(LTRIM(RTRIM(q.material)))) > 0
    ORDER BY LEN(LTRIM(RTRIM(rm_src.descripcion_sap))) DESC, rm_src.id ASC
) rm
LEFT JOIN ref_cen_orig cen_orig
    ON cen_orig.key_centro = UPPER(LTRIM(RTRIM(q.centro_origen)))
   AND cen_orig.rn = 1
LEFT JOIN ref_ruta r ON UPPER(LTRIM(RTRIM(r.codigo_ruta))) = UPPER(LTRIM(RTRIM(q.cod_ruta))) AND r.rn = 1
LEFT JOIN [int_cartera] c_dest ON c_dest.cliente = q.cod_destinatario
WHERE f_calc.fecha_efectiva IS NOT NULL
  AND (:has_cutoff = 0 OR f_calc.fecha_efectiva < CAST(:cutoff_date AS DATE))
  AND (
      (:has_target_month = 1 AND YEAR(f_calc.fecha_efectiva) = :target_year AND MONTH(f_calc.fecha_efectiva) = :target_month)
      OR (
          :has_target_month = 0
          AND DATEFROMPARTS(YEAR(f_calc.fecha_efectiva), MONTH(f_calc.fecha_efectiva), 1) = (
              SELECT MAX(DATEFROMPARTS(
                  YEAR(CASE WHEN material = 'CLINQUER' AND fecha_salida IS NULL THEN fecha_creacion_entrega ELSE fecha_salida END),
                  MONTH(CASE WHEN material = 'CLINQUER' AND fecha_salida IS NULL THEN fecha_creacion_entrega ELSE fecha_salida END),
                  1
              ))
              FROM [stg_query]
              WHERE (CASE WHEN material = 'CLINQUER' AND fecha_salida IS NULL THEN fecha_creacion_entrega ELSE fecha_salida END) IS NOT NULL
                AND (:has_cutoff = 0 OR (CASE WHEN material = 'CLINQUER' AND fecha_salida IS NULL THEN fecha_creacion_entrega ELSE fecha_salida END) < CAST(:cutoff_date AS DATE))
          )
      )
  );
