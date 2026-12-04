-- ====================================================================
-- Slice: CARTERA
-- Transformación: stg_cartera -> int_cartera (Normalización, Deduplicación y Donaciones)
-- ====================================================================

TRUNCATE TABLE [int_cartera];

WITH ranked_cartera AS (
    SELECT 
        s.*,
        ROW_NUMBER() OVER(PARTITION BY s.cliente ORDER BY s.orden_origen ASC) AS rn
    FROM [stg_cartera] s
    WHERE s.cliente IS NOT NULL AND s.cliente > 0
),
ref_donacion AS (
    SELECT
        UPPER(LTRIM(RTRIM(nombre_cliente))) AS key_cliente,
        MAX(LTRIM(RTRIM(valor))) AS valor
    FROM [int_ref_donacion]
    WHERE nombre_cliente IS NOT NULL AND LTRIM(RTRIM(nombre_cliente)) <> ''
    GROUP BY UPPER(LTRIM(RTRIM(nombre_cliente)))
)
INSERT INTO [int_cartera] (
    orden_origen,
    cliente,
    nombre_cliente,
    attribute_10,
    poblacion,
    barrio,
    attribute_7,
    attribute_6,
    region,
    region_nombre,
    grupo_cuentas,
    sector,
    sector_desc,
    canal_distribucion,
    canal_distribucion_desc,
    organizacion_ventas,
    oficina_ventas,
    grupo_vendedores,
    equipo,
    vendedor,
    coordinador,
    canal,
    condicion_pago
)
SELECT 
    s.orden_origen,
    s.cliente,
    s.nombre_cliente,
    s.attribute_10,
    s.poblacion,
    s.barrio,
    s.attribute_7,
    s.attribute_6,
    s.region,
    REPLACE(REPLACE(UPPER(s.region_nombre), 'POTOSÍ', 'POTOSI'), 'BO/PT', 'POTOSI') AS region_nombre,
    s.grupo_cuentas,
    s.sector,
    s.sector_desc,
    s.canal_distribucion,
    s.canal_distribucion_desc,
    s.organizacion_ventas,
    s.oficina_ventas,
    s.grupo_vendedores,
    s.equipo,
    
    -- Macro ModificarDonaciones (desde int_ref_donacion)
    CASE 
        WHEN d.valor IS NOT NULL THEN d.valor
        ELSE COALESCE(s.vendedor, '0')
    END AS vendedor,
    
    CASE 
        WHEN d.valor IS NOT NULL THEN d.valor
        ELSE COALESCE(s.coordinador, '0')
    END AS coordinador,

    s.canal,
    s.condicion_pago
FROM ranked_cartera s
LEFT JOIN ref_donacion d
    ON d.key_cliente = UPPER(LTRIM(RTRIM(s.nombre_cliente)))
WHERE s.rn = 1;
