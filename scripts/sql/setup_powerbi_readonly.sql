-- ============================================================================
-- Script de preparacion SQL Server para conexion directa de Power BI
-- Base de datos objetivo: Reportes_Itacamba
-- Ejecutar una sola vez con permisos de DBA / sysadmin antes de conectar PBI.
-- ============================================================================

USE [master];
GO

-- 1. Lectura consistente sin bloqueos durante corridas diarias del bot
--    (evita que Power BI lea un mes abierto a mitad de DELETE + INSERT)
IF (SELECT is_read_committed_snapshot_on FROM sys.databases WHERE name = N'Reportes_Itacamba') = 0
BEGIN
    ALTER DATABASE [Reportes_Itacamba] SET READ_COMMITTED_SNAPSHOT ON WITH ROLLBACK IMMEDIATE;
END
GO

-- 2. Crear Login SQL de solo lectura dedicado para Power BI / Data Gateway
--    IMPORTANTE: Reemplazar la contraseña de ejemplo antes de ejecutar.
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = N'pbi_reportes_ro')
BEGIN
    CREATE LOGIN [pbi_reportes_ro]
        WITH PASSWORD = N'REEMPLAZAR_POR_CLAVE_SEGURA_2026!',
             CHECK_POLICY = ON,
             DEFAULT_DATABASE = [Reportes_Itacamba];
END
GO

USE [Reportes_Itacamba];
GO

-- 3. Crear usuario en la BD y otorgar SELECT unicamente sobre las vistas BI oficiales
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = N'pbi_reportes_ro')
BEGIN
    CREATE USER [pbi_reportes_ro] FOR LOGIN [pbi_reportes_ro];
END
GO

GRANT SELECT ON OBJECT::[dbo].[vw_ventas_bi]              TO [pbi_reportes_ro];
GRANT SELECT ON OBJECT::[dbo].[vw_despacho_bi]            TO [pbi_reportes_ro];
GRANT SELECT ON OBJECT::[dbo].[vw_despacho_mes]           TO [pbi_reportes_ro];
GRANT SELECT ON OBJECT::[dbo].[vw_despacho_mes2]          TO [pbi_reportes_ro];
GRANT SELECT ON OBJECT::[dbo].[vw_rf_inicial]             TO [pbi_reportes_ro];
GRANT SELECT ON OBJECT::[dbo].[vw_rf_proyeccion_cemento]  TO [pbi_reportes_ro];
GRANT SELECT ON OBJECT::[dbo].[vw_precio_cerrado]         TO [pbi_reportes_ro];
GO

-- ============================================================================
-- 4. Consultas rapidas de verificacion (ejecutar despues de load-historial + run-all)
-- ============================================================================

-- 4.1 Resumen anual VENTAS BI (comparar contra Excel anterior)
SELECT
    [AÑO],
    COUNT(*)                        AS filas,
    SUM([VOLUMEN TONELADAS])        AS total_ton,
    SUM([INGRESO BRUTO])            AS total_ingreso,
    SUM([Bonificaciones])           AS total_bonif,
    SUM(CASE WHEN [DPTO] = 'GENERIC' THEN 1 ELSE 0 END) AS residual_generic,
    SUM(CASE WHEN UPPER([TIPO DE VENTA]) LIKE '%AGENCIA%' THEN 1 ELSE 0 END) AS residual_agencia
FROM [dbo].[vw_ventas_bi]
GROUP BY [AÑO]
ORDER BY [AÑO];
GO

-- 4.2 Resumen anual DESPACHO BI (comparar contra Excel anterior)
SELECT
    [Año],
    COUNT(*)                        AS filas,
    SUM([Despacho(t)])              AS total_despacho_t,
    SUM([Traslados (t)])            AS total_traslados_t,
    SUM(CASE WHEN UPPER([Tipo de venta]) LIKE '%AGENCIA%' THEN 1 ELSE 0 END) AS residual_agencia
FROM [dbo].[vw_despacho_bi]
GROUP BY [Año]
ORDER BY [Año];
GO

-- 4.3 Verificacion de vistas parciales de Tablas de informe
SELECT 'vw_despacho_mes'          AS vista, COUNT(*) AS filas, SUM([PROYECCIÓN]) AS total_t FROM [dbo].[vw_despacho_mes]
UNION ALL
SELECT 'vw_despacho_mes2'         AS vista, COUNT(*) AS filas, SUM([PROYECCIÓN]) AS total_t FROM [dbo].[vw_despacho_mes2]
UNION ALL
SELECT 'vw_rf_inicial'            AS vista, COUNT(*) AS filas, SUM([RF])         AS total_t FROM [dbo].[vw_rf_inicial]
UNION ALL
SELECT 'vw_rf_proyeccion_cemento' AS vista, COUNT(*) AS filas, SUM([PROYECCIÓN CIERRE ]) AS total_t FROM [dbo].[vw_rf_proyeccion_cemento]
UNION ALL
SELECT 'vw_precio_cerrado'        AS vista, COUNT(*) AS filas, SUM([Volumen])    AS total_t FROM [dbo].[vw_precio_cerrado];
GO
