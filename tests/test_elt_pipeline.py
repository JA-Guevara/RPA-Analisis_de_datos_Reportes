from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import pandas as pd
from sqlalchemy import create_engine, text

from itacamba_reportes.core.db.base import Base
from itacamba_reportes.core.db.bulk import bulk_insert_df
from itacamba_reportes.inputs.referencias.models import ChannelRefModel, RouteRefModel


class TestEltPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from itacamba_reportes.core.logging_config import reconfigure_logging
        from itacamba_reportes.core.settings import EnvConfig

        cls._orig_log_path = EnvConfig.LOG_PATH
        cls._test_log_tmp = tempfile.TemporaryDirectory()
        reconfigure_logging(Path(cls._test_log_tmp.name))
        cls._live_db_blocker = patch(
            "itacamba_reportes.core.db.connection.create_app_engine",
            side_effect=RuntimeError("Conexión SQL Server real bloqueada en pruebas unitarias."),
        )
        cls._live_db_blocker.start()

    @classmethod
    def tearDownClass(cls):
        from itacamba_reportes.core.logging_config import reconfigure_logging

        cls._live_db_blocker.stop()
        reconfigure_logging(cls._orig_log_path)
        cls._test_log_tmp.cleanup()

    def test_bulk_insert_with_engine(self):
        mem_engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(bind=mem_engine)

        df = pd.DataFrame([
            {"descripcion_sap": "TEST_ALMACEN_1", "canal": "DIRECTO", "segmento": "RETAIL"},
            {"descripcion_sap": "TEST_ALMACEN_2", "canal": "DISTRIB", "segmento": "MAYORISTA"},
        ])
        rows = bulk_insert_df(ChannelRefModel, df, truncate_first=True, engine=mem_engine)
        self.assertEqual(rows, 2)

        with mem_engine.connect() as conn:
            count = conn.execute(
                text("SELECT count(*) FROM int_ref_almacen WHERE descripcion_sap LIKE 'TEST_ALMACEN_%'")
            ).scalar()
            self.assertEqual(count, 2)

    def test_route_ref_model_bulk_insert(self):
        mem_engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(bind=mem_engine)

        df = pd.DataFrame([
            {"codigo_ruta": "4B2910", "ruta": "RUTA_1", "departamento": "SANTA CRUZ", "localidad": "YANAIGUA"},
            {"codigo_ruta": "4B2911", "ruta": "RUTA_2", "departamento": "SANTA CRUZ", "localidad": "VILLA ESPERANZA"},
        ])
        rows = bulk_insert_df(RouteRefModel, df, truncate_first=True, engine=mem_engine)
        self.assertEqual(rows, 2)

        with mem_engine.connect() as conn:
            count = conn.execute(
                text("SELECT count(*) FROM int_ref_ruta WHERE codigo_ruta LIKE '4B291%'")
            ).scalar()
            self.assertEqual(count, 2)

    def test_sql_transformation_files_exist(self):
        src_root = Path(__file__).resolve().parents[1] / "src" / "itacamba_reportes"
        expected_sql = [
            src_root / "inputs" / "cartera" / "transform.sql",
            src_root / "inputs" / "query" / "transform.sql",
            src_root / "inputs" / "gd20" / "transform.sql",
            src_root / "outputs" / "despacho_bi" / "transform.sql",
            src_root / "outputs" / "despacho_mes" / "transform.sql",
        ]
        for p in expected_sql:
            self.assertTrue(p.exists(), f"Falta archivo SQL: {p}")
            content = p.read_text(encoding="utf-8").strip()
            self.assertGreater(len(content), 50, f"El archivo SQL {p.name} está vacío")

    def test_model_field_types(self):
        from itacamba_reportes.inputs.cartera.models import CustomerIntModel, CustomerStgModel
        from itacamba_reportes.inputs.query.models import QueryIntModel
        from itacamba_reportes.inputs.referencias.models import ChannelRefModel, RouteRefModel

        self.assertEqual(ChannelRefModel.segmento.type.length, 100)
        self.assertEqual(QueryIntModel.dia.type.python_type, int)
        self.assertEqual(QueryIntModel.despacho_t.type.precision, 18)

        stg_cols = {c.name for c in CustomerStgModel.__table__.columns}
        self.assertTrue({"nombre_cliente", "vendedor", "equipo", "region_nombre"}.issubset(stg_cols))

        unique_indexes = [idx for idx in CustomerIntModel.__table__.indexes if idx.unique]
        self.assertTrue(any("cliente" in [c.name for c in idx.columns] for idx in unique_indexes))

    def test_sap_rpa_module(self):
        from dataclasses import FrozenInstanceError

        from itacamba_reportes.sap import (
            SELECTORES_SAP,
            SapConnectionError,
            SapDownloadConfig,
            SapSessionManager,
            SelectoresGD20,
            SelectoresSAP,
            selectors,
        )
        from itacamba_reportes.sap.actions import (
            execute_download_gd20,
            execute_download_query,
            execute_download_report,
            execute_login,
        )

        self.assertTrue(hasattr(selectors, "OKCODE"))
        self.assertTrue(hasattr(selectors, "GD20_LEDGER"))
        self.assertTrue(hasattr(selectors, "GD20_MENU_EXPORT_EXCEL"))

        # Verificacion de Selectores Estructurados e Inmutables (Dependency Injection)
        self.assertEqual(SELECTORES_SAP.ventana.main, "wnd[0]")
        self.assertEqual(SELECTORES_SAP.barra.okcode, "wnd[0]/tbar[0]/okcd")
        self.assertEqual(SELECTORES_SAP.login.usuario, "wnd[0]/usr/txtRSYST-BNAME")
        self.assertEqual(SELECTORES_SAP.gd20.ledger, "wnd[0]/usr/ctxtRGUD0-LEDGER")
        self.assertEqual(SELECTORES_SAP.zbcs.okcode, "zbcs")

        # Inmutabilidad estricta (frozen=True)
        with self.assertRaises(FrozenInstanceError):
            SELECTORES_SAP.gd20.ledger = "MODIFICADO"

        # Inyeccion de dependencias con selectores customizados
        custom_selectors = SelectoresSAP(gd20=SelectoresGD20(ledger="CUSTOM_LEDGER_LOCATOR"))
        self.assertEqual(custom_selectors.gd20.ledger, "CUSTOM_LEDGER_LOCATOR")
        self.assertEqual(custom_selectors.barra.okcode, "wnd[0]/tbar[0]/okcd")

        mgr = SapSessionManager(connection_index=0, session_index=0)
        self.assertEqual(mgr.connection_index, 0)
        self.assertEqual(mgr.session_index, 0)

        cfg_dynamic = SapDownloadConfig(
            transaction="gd20",
            ledger="VC",
            variant="Variante_Cierre",
            period_low=10,
            period_high=10,
            export_filename="GD20_OCTUBRE",
        )
        self.assertEqual(cfg_dynamic.transaction, "gd20")
        self.assertEqual(cfg_dynamic.period_low, 10)
        self.assertEqual(cfg_dynamic.export_filename, "GD20_OCTUBRE")

        cfg_gd20 = SapDownloadConfig.for_gd20(transaction="gd20", period=9)
        self.assertEqual(cfg_gd20.period_low, 9)
        self.assertEqual(cfg_gd20.period_high, 9)
        self.assertEqual(cfg_gd20.ledger, "VC")

        cfg_query = SapDownloadConfig.for_query(transaction="zbcs", date_from="01.10.2026", date_to="15.10.2026")
        self.assertEqual(cfg_query.transaction, "zbcs")
        self.assertEqual(cfg_query.date_from, "01.10.2026")

    def test_defensive_reader_validation(self):
        import tempfile
        from itacamba_reportes.core.io.reader import (
            ExcelSourceSpec,
            FastExcelReader,
            MissingColumnsError,
            SheetNotFoundError,
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            test_file = tmp_path / "TEST_DATA.xlsx"
            df = pd.DataFrame({"col_a": [1, 2], "col_b": ["x", "y"]})
            with pd.ExcelWriter(test_file) as writer:
                df.to_excel(writer, sheet_name="HOJA_REAL", index=False)

            # Caso 1: Hoja inexistente lanza SheetNotFoundError de inmediato
            spec_bad_sheet = ExcelSourceSpec(
                name="test",
                file_pattern="TEST_DATA.xlsx",
                sheet="HOJA_INEXISTENTE",
            )
            reader_bad_sheet = FastExcelReader(spec_bad_sheet, tmp_path)
            with self.assertRaises(SheetNotFoundError):
                reader_bad_sheet.read_raw()

            # Caso 2: Columna requerida faltante lanza MissingColumnsError de inmediato
            spec_missing_col = ExcelSourceSpec(
                name="test",
                file_pattern="TEST_DATA.xlsx",
                sheet="HOJA_REAL",
                required_columns=("col_a", "col_c_obligatoria"),
            )
            reader_missing_col = FastExcelReader(spec_missing_col, tmp_path)
            with self.assertRaises(MissingColumnsError):
                reader_missing_col.read_raw()

            # Caso 3: Lectura exitosa con validacion aprobada
            spec_ok = ExcelSourceSpec(
                name="test",
                file_pattern="TEST_DATA.xlsx",
                sheet="HOJA_REAL",
                required_columns=("col_a", "col_b"),
            )
            reader_ok = FastExcelReader(spec_ok, tmp_path)
            df_read = reader_ok.read_raw()
            self.assertEqual(len(df_read), 2)
            self.assertIn("col_a", df_read.columns)

    def test_clean_exporter_excludes_technical_columns(self):
        import tempfile
        import openpyxl
        from itacamba_reportes.core.io.exporter import ExcelReportExporter

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            exporter = ExcelReportExporter(tmp_path)

            df_with_tech = pd.DataFrame({
                "cliente": [101, 102],
                "volumen": [15.5, 20.0],
                "id": [1, 2],
                "created_at": ["2026-10-22", "2026-10-22"],
                "updated_at": ["2026-10-22", "2026-10-22"],
            })

            target = exporter.export(df_with_tech, "REPORTE_TEST")
            wb = openpyxl.load_workbook(target)

            # Verificacion 1: No existe la hoja de CONTROL por defecto
            self.assertNotIn("CONTROL", wb.sheetnames)
            self.assertIn("Data", wb.sheetnames)

            # Verificacion 2: No se exportan columnas tecnicas
            sheet = wb["Data"]
            headers = [cell.value for cell in sheet[1]]
            self.assertIn("cliente", headers)
            self.assertIn("volumen", headers)
            self.assertNotIn("id", headers)
            self.assertNotIn("created_at", headers)
            self.assertNotIn("updated_at", headers)

    def test_exporter_multi_sheet_historial_ventas(self):
        import tempfile
        import openpyxl
        from itacamba_reportes.core.io.exporter import ExcelReportExporter

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            exporter = ExcelReportExporter(tmp_path)

            df_ventas = pd.DataFrame({
                "Nº documento": [1001, 1002],
                "Cantidad": [10.5, 20.0],
                "id": [1, 2],
                "updated_at": ["2026-10-26", "2026-10-26"],
            })
            df_despachos = pd.DataFrame({
                "Documento venta": [5001, 5002],
                "x": [15, 16],
                "created_at": ["2026-10-26", "2026-10-26"],
            })

            target = exporter.export_multi_sheet(
                sheets={
                    "VENTAS": df_ventas,
                    "DESPACHOS": df_despachos,
                },
                file_name="HISTORIAL VENTAS.xlsx",
                timestamped=False,
            )

            self.assertEqual(target.name, "HISTORIAL VENTAS.xlsx")
            wb = openpyxl.load_workbook(target)
            self.assertEqual(wb.sheetnames, ["VENTAS", "DESPACHOS"])

            ws_v = wb["VENTAS"]
            headers_v = [cell.value for cell in ws_v[1]]
            self.assertIn("Nº documento", headers_v)
            self.assertNotIn("id", headers_v)
            self.assertNotIn("updated_at", headers_v)
            self.assertEqual(ws_v.cell(2, headers_v.index("Nº documento") + 1).value, 1001)
            self.assertEqual(ws_v.cell(2, headers_v.index("Cantidad") + 1).value, 10.5)

            ws_d = wb["DESPACHOS"]
            headers_d = [cell.value for cell in ws_d[1]]
            self.assertIn("Documento venta", headers_d)
            self.assertIn("x", headers_d)
            self.assertNotIn("created_at", headers_d)
            self.assertEqual(ws_d.cell(2, headers_d.index("Documento venta") + 1).value, 5001)
            self.assertEqual(ws_d.cell(2, headers_d.index("x") + 1).value, 15)
            wb.close()

    def test_exporter_single_sheet_values_not_blank(self):
        import tempfile
        import openpyxl
        from itacamba_reportes.core.io.exporter import ExcelReportExporter

        with tempfile.TemporaryDirectory() as tmp:
            exporter = ExcelReportExporter(Path(tmp))
            df = pd.DataFrame({
                "Nº documento": [1001, 1002],
                "Cantidad": [10.5, 20.0],
                "id": [1, 2],
            })
            target = exporter.export(df, "TEST_SINGLE")
            wb = openpyxl.load_workbook(target)
            ws = wb["Data"]
            headers = [cell.value for cell in ws[1]]
            self.assertEqual(ws.cell(2, headers.index("Nº documento") + 1).value, 1001)
            self.assertEqual(ws.cell(2, headers.index("Cantidad") + 1).value, 10.5)
            wb.close()

    def test_export_historial_ventas_in_memory_reuse(self):
        import tempfile
        import openpyxl
        from itacamba_reportes.outputs.historial_ventas.export import export_historial_ventas

        with tempfile.TemporaryDirectory() as tmp:
            df_v = pd.DataFrame({"Nº documento": [999], "Cantidad": [50.0]})
            df_d = pd.DataFrame({"Documento venta": [888], "x": [25]})
            target = export_historial_ventas(
                df_ventas=df_v,
                df_despachos=df_d,
                target_dir=Path(tmp),
            )
            wb = openpyxl.load_workbook(target)
            self.assertEqual(wb.sheetnames, ["VENTAS", "DESPACHOS"])
            self.assertEqual(wb["VENTAS"].cell(2, 1).value, 999)
            self.assertEqual(wb["DESPACHOS"].cell(2, 1).value, 888)
            wb.close()

    def test_state_file_signature_and_change_detection(self):
        import tempfile
        from itacamba_reportes.core import state

        with tempfile.TemporaryDirectory() as tmp:
            tmp_state_file = Path(tmp) / "test_pipeline_state.json"
            orig_state_path = state.STATE_PATH
            state.STATE_PATH = tmp_state_file
            try:
                test_file = Path(tmp) / "test_cartera.xlsx"
                test_file.write_bytes(b"CONTENIDO INICIAL CARTERA 123")

                self.assertTrue(state.has_file_changed("cartera", test_file))
                state.save_file_signature("cartera", test_file)
                self.assertFalse(state.has_file_changed("cartera", test_file))

                test_file.write_bytes(b"CONTENIDO MODIFICADO NUEVA CARTERA 456789")
                self.assertTrue(state.has_file_changed("cartera", test_file))
                state.save_file_signature("cartera", test_file)
                self.assertFalse(state.has_file_changed("cartera", test_file))
            finally:
                state.STATE_PATH = orig_state_path

    def test_alembic_single_baseline_schema(self):
        from alembic.config import Config
        from alembic.script import ScriptDirectory
        from itacamba_reportes.core.settings import EnvConfig
        import subprocess

        alembic_versions_dir = EnvConfig.PROJECT_ROOT / "alembic" / "versions"
        py_files = sorted(f.name for f in alembic_versions_dir.glob("*.py") if not f.name.startswith("__"))
        self.assertEqual(
            py_files,
            ["0001_baseline_esquema_inicial_elt.py"],
            f"Debe existir una unica migracion baseline consolidada: {py_files}",
        )

        cfg = Config(str(EnvConfig.PROJECT_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(EnvConfig.PROJECT_ROOT / "alembic"))
        script_dir = ScriptDirectory.from_config(cfg)
        heads = script_dir.get_heads()
        self.assertEqual(len(heads), 1)
        self.assertEqual(heads[0], "0001_baseline")

        # Verificar que la generacion offline de SQL para upgrade head funciona sin errores
        res = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
            cwd=str(EnvConfig.PROJECT_ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, f"alembic upgrade head --sql fallo: {res.stderr}")
        self.assertIn("CREATE TABLE int_cartera", res.stdout)
        self.assertIn("CREATE TABLE int_ref_ruta", res.stdout)
        self.assertIn("CREATE TABLE int_ref_traslado", res.stdout)
        self.assertIn("CREATE TABLE int_ref_renombre_material", res.stdout)
        self.assertIn("CREATE TABLE int_ref_producto_despacho_mes", res.stdout)
        self.assertIn("CREATE TABLE int_ref_donacion", res.stdout)
        self.assertIn("CREATE TABLE int_ref_vendedor_fijo", res.stdout)
        self.assertIn("CREATE TABLE int_ref_parametro", res.stdout)
        self.assertIn("CREATE TABLE int_ventas_bi", res.stdout)
        self.assertIn("CREATE TABLE int_despacho_bi", res.stdout)
        self.assertIn("CREATE TABLE etl_period_control", res.stdout)
        self.assertIn("CREATE TABLE etl_daily_control", res.stdout)
        self.assertIn("CREATE TABLE pipeline_executions", res.stdout)
        self.assertIn("CREATE OR ALTER VIEW [dbo].[vw_ventas_bi]", res.stdout)
        self.assertIn("CREATE OR ALTER VIEW [dbo].[vw_despacho_bi]", res.stdout)
        self.assertIn("CREATE OR ALTER VIEW [dbo].[vw_despacho_mes]", res.stdout)
        self.assertIn("CREATE OR ALTER VIEW [dbo].[vw_despacho_mes2]", res.stdout)
        self.assertIn("CREATE OR ALTER VIEW [dbo].[vw_rf_inicial]", res.stdout)
        self.assertIn("CREATE OR ALTER VIEW [dbo].[vw_rf_proyeccion_cemento]", res.stdout)
        self.assertIn("CREATE OR ALTER VIEW [dbo].[vw_precio_cerrado]", res.stdout)
        self.assertIn("ix_int_despacho_bi_fecha_salida", res.stdout)
        self.assertIn("ix_int_query_anio_mes", res.stdout)
        self.assertIn("ix_int_gd20_anio_mes", res.stdout)
        self.assertIn("ix_stg_gd20_fe_contabilizacion", res.stdout)
        self.assertNotIn("hist_ventas_bi", res.stdout)
        self.assertNotIn("hist_despacho_bi", res.stdout)
        self.assertNotIn("is_current", res.stdout)
        self.assertIn("0001_baseline", res.stdout)

    def test_column_mappings_export(self):
        from itacamba_reportes.core.io.column_mappings import (
            VENTAS_BI_MAPPING,
            DESPACHO_MES_MAPPING,
            DESPACHO_BI_MAPPING,
            map_export_columns,
        )
        self.assertEqual(len(VENTAS_BI_MAPPING), 77)
        self.assertEqual(len(DESPACHO_MES_MAPPING), 20)
        self.assertEqual(len(DESPACHO_BI_MAPPING), 79)
        self.assertIn("Fecha", DESPACHO_MES_MAPPING.values())
        self.assertIn("Mes", DESPACHO_MES_MAPPING.values())
        self.assertIn("x", DESPACHO_BI_MAPPING.values())
        self.assertEqual(DESPACHO_BI_MAPPING["dia"], "x")
        self.assertEqual(list(DESPACHO_BI_MAPPING.values())[0], "Centro Proveedor")
        self.assertEqual(list(DESPACHO_BI_MAPPING.values())[55], "x")
        self.assertEqual(list(DESPACHO_BI_MAPPING.values())[56], "XX")
        self.assertEqual(list(DESPACHO_BI_MAPPING.values())[68], "Columna12")
        self.assertEqual(list(DESPACHO_BI_MAPPING.values())[69], "Cod. Pagador mcía.")
        self.assertEqual(list(DESPACHO_BI_MAPPING.values())[-1], "RT")

        df_dummy = pd.DataFrame({
            "gerencia": ["SCZ"],
            "equipo": ["EQ1"],
            "fecha": ["2026-10-01"],
            "mes": [10],
            "dia": [1],
        })
        mapped = map_export_columns(df_dummy, DESPACHO_MES_MAPPING)
        self.assertEqual(list(mapped.columns), ["GERENCIA", "EQUIPO", "Fecha", "Mes", "Día"])

        df_bi_dummy = pd.DataFrame({
            "centro_origen": ["4B05"],
            "dia": [20],
        })
        mapped_bi = map_export_columns(df_bi_dummy, DESPACHO_BI_MAPPING)
        self.assertEqual(list(mapped_bi.columns), ["Centro Proveedor", "x"])
        self.assertEqual(mapped_bi["x"].iloc[0], 20)

        # Validar que un DataFrame completo produce exactamente las 79 columnas oficiales en orden
        full_dummy = pd.DataFrame({k: [None] for k in DESPACHO_BI_MAPPING.keys()})
        mapped_full = map_export_columns(full_dummy, DESPACHO_BI_MAPPING)
        self.assertEqual(len(mapped_full.columns), 79)
        self.assertEqual(list(mapped_full.columns), list(DESPACHO_BI_MAPPING.values()))

    def test_migration_matches_all_models_exactly(self):
        import importlib.util
        from itacamba_reportes.core.db.base import Base
        import itacamba_reportes.core.db.schema

        created_tables = {}
        class MockOp:
            @staticmethod
            def create_table(name, *columns, **kwargs):
                created_tables[name] = [c.name for c in columns if getattr(c, "name", None)]
            @staticmethod
            def create_index(*args, **kwargs): pass
            @staticmethod
            def drop_table(*args, **kwargs): pass
            @staticmethod
            def drop_index(*args, **kwargs): pass
            @staticmethod
            def f(x): return x

        baseline_path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0001_baseline_esquema_inicial_elt.py"
        spec = importlib.util.spec_from_file_location("baseline", str(baseline_path))
        mig_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mig_mod)
        mig_mod.op = MockOp()
        mig_mod.upgrade()

        self.assertEqual(len(created_tables), 26)
        self.assertEqual(len(Base.metadata.tables), 26)
        self.assertIn("etl_daily_control", created_tables)
        self.assertNotIn("hist_ventas_bi", created_tables)
        self.assertNotIn("hist_despacho_bi", created_tables)
        for tname, mtable in Base.metadata.tables.items():
            self.assertIn(tname, created_tables)
            m_cols = set(c.name for c in mtable.columns)
            mig_cols = set(created_tables[tname])
            self.assertEqual(m_cols, mig_cols, f"Discrepancia de columnas en tabla {tname}: {m_cols ^ mig_cols}")

    def test_ensure_all_tables_exist_creates_missing_table(self):
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.db.schema import ensure_all_tables_exist
        import itacamba_reportes.core.db.connection as conn_mod
        from sqlalchemy import create_engine, inspect

        mem_eng = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(mem_eng, tables=[t for n, t in Base.metadata.tables.items() if n != "int_despacho_bi"])
        insp = inspect(mem_eng)
        self.assertFalse(insp.has_table("int_despacho_bi"))

        orig_engine = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            ensure_all_tables_exist()
            insp2 = inspect(mem_eng)
            self.assertTrue(insp2.has_table("int_despacho_bi"))
            self.assertEqual(len(insp2.get_columns("int_despacho_bi")), 71)
        finally:
            conn_mod.set_engine(orig_engine)

    def test_despacho_bi_dataframe_exports_79_columns(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import StaticPool
        import itacamba_reportes.core.db.connection as conn_mod
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.io.column_mappings import DESPACHO_BI_MAPPING
        import itacamba_reportes.outputs.despacho_bi.export as export_mod

        mem_eng = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(mem_eng)
        orig_engine = conn_mod._engine
        orig_export_engine = export_mod.engine
        conn_mod.set_engine(mem_eng)
        export_mod.engine = mem_eng

        try:
            with mem_eng.begin() as conn:
                conn.execute(text("""
                    INSERT INTO int_despacho_bi (
                        centro_origen, nro_pedido, cod_ruta, dia,
                        cod_pagador, pagador, precio_pedido, unidad_entrega,
                        fecha_facturacion, nro_factura, tipo_pos_pedido,
                        documento_referencia, codigo_ferretero, rt
                    ) VALUES (
                        '4B05', 2053424533, '4B0501', 15,
                        5123456, 'PAGADOR TEST', 120.5, 'T',
                        '2026-10-15 00:00:00', 987654, 'TAN',
                        'REF-01', 'FERR-99', '4B0501'
                    )
                """))

            df = export_mod.get_despacho_bi_dataframe()
            self.assertEqual(len(df), 1)
            self.assertEqual(len(df.columns), 79)
            self.assertEqual(list(df.columns), list(DESPACHO_BI_MAPPING.values()))
            self.assertIsNone(df["XX"].iloc[0])
            self.assertIsNone(df["Columna12"].iloc[0])
            self.assertEqual(df["Cod. Pagador mcía."].iloc[0], 5123456)
            self.assertEqual(df["Pagador mcía."].iloc[0], "PAGADOR TEST")
            self.assertEqual(float(df["Precio pedido"].iloc[0]), 120.5)
            self.assertEqual(df["Unid. Venta"].iloc[0], "T")
            self.assertEqual(df["Nro de factura"].iloc[0], 987654)
            self.assertEqual(df["Tipo pos. ped."].iloc[0], "TAN")
            self.assertEqual(df["Documento Referencia"].iloc[0], "REF-01")
            self.assertEqual(df["Código Ferretero"].iloc[0], "FERR-99")
            self.assertEqual(df["RT"].iloc[0], "4B0501")
        finally:
            conn_mod.set_engine(orig_engine)
            export_mod.engine = orig_export_engine

    def test_sync_table_columns_adds_new_columns(self):
        from sqlalchemy import create_engine, inspect, text
        import itacamba_reportes.core.db.connection as conn_mod
        from itacamba_reportes.core.db.schema import sync_table_columns

        mem_eng = create_engine("sqlite:///:memory:")
        with mem_eng.begin() as conn:
            conn.execute(text("CREATE TABLE int_query (id INTEGER PRIMARY KEY, dia INTEGER)"))
            conn.execute(text("CREATE TABLE int_despacho_bi (id INTEGER PRIMARY KEY, dia INTEGER)"))

        orig_engine = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            sync_table_columns()
            insp = inspect(mem_eng)
            q_cols = {c["name"] for c in insp.get_columns("int_query")}
            d_cols = {c["name"] for c in insp.get_columns("int_despacho_bi")}
            expected_new = {
                "precio_pedido", "unidad_entrega", "fecha_facturacion",
                "nro_factura", "tipo_pos_pedido", "documento_referencia",
                "codigo_ferretero",
            }
            self.assertTrue(expected_new.issubset(q_cols))
            self.assertTrue((expected_new | {"rt"}).issubset(d_cols))
        finally:
            conn_mod.set_engine(orig_engine)

    def test_clean_and_truncate_all_tables(self):
        from sqlalchemy import create_engine, inspect, text
        from sqlalchemy.pool import StaticPool
        import itacamba_reportes.core.db.connection as conn_mod
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.db.schema import current_revision, drop_all_tables, truncate_all_tables
        from itacamba_reportes.cli import main

        mem_eng = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(mem_eng)
        orig_engine = conn_mod._engine
        conn_mod.set_engine(mem_eng)

        try:
            # 1. Insertar un registro en una tabla
            with mem_eng.begin() as conn:
                conn.execute(text("INSERT INTO int_ref_centro (centro, nombre) VALUES ('C1', 'TEST')"))
            
            with mem_eng.connect() as conn:
                count = conn.execute(text("SELECT COUNT(*) FROM int_ref_centro")).scalar()
                self.assertEqual(count, 1)

            # 2. Ejecutar truncate_all_tables
            cleared = truncate_all_tables(reset_state=True)
            self.assertIn("int_ref_centro", cleared)
            with mem_eng.connect() as conn:
                count_after = conn.execute(text("SELECT COUNT(*) FROM int_ref_centro")).scalar()
                self.assertEqual(count_after, 0)

            # 3. Probar CLI clean-db --force
            res = main(["clean-db", "--force"])
            self.assertEqual(res, 0)

            # 4. Probar drop_all_tables + CLI reset-db --force desde cero
            dropped = drop_all_tables(reset_state=True)
            self.assertIn("int_ref_centro", dropped)
            insp = inspect(mem_eng)
            self.assertFalse(insp.has_table("int_ref_centro"))

            res_reset = main(["reset-db", "--force"])
            self.assertEqual(res_reset, 0)
            self.assertEqual(current_revision(), "0001_baseline")
            insp_after = inspect(mem_eng)
            self.assertTrue(insp_after.has_table("int_ref_centro"))
            self.assertTrue(insp_after.has_table("int_query"))
            q_cols = {c["name"]: c["type"] for c in insp_after.get_columns("int_query")}
            self.assertEqual(getattr(q_cols["localidad"], "length", None), 200)
        finally:
            conn_mod.set_engine(orig_engine)

    def test_zero_docstrings_in_src(self):
        import ast
        import glob
        src_path = Path(__file__).resolve().parents[1] / "src"
        docstring_findings = []
        for py_file in src_path.rglob("*.py"):
            with open(py_file, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.Module)):
                    ds = ast.get_docstring(node)
                    if ds:
                        docstring_findings.append(f"{py_file.name}:{node.name if hasattr(node, 'name') else 'module'}")
        self.assertEqual(docstring_findings, [])

    def test_cli_default_to_run_all(self):
        from unittest.mock import patch
        from itacamba_reportes.cli import main

        with patch("itacamba_reportes.cli.run_all", return_value=0) as mock_run_all, \
             patch("itacamba_reportes.cli.ensure_schema_current"):
            result = main([])
            self.assertEqual(result, 0)
            mock_run_all.assert_called_once_with(force=False, force_cartera=False, is_fin_de_mes=False, corte_fecha=None)

    def test_ventas_bi_scd2_update_with_expire(self):
        from sqlalchemy import create_engine, text
        import itacamba_reportes.core.db.connection as conn_mod
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.outputs.ventas_bi.transform import transform_ventas_bi_month

        mem_eng = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(mem_eng)
        orig_engine = conn_mod._engine
        conn_mod.set_engine(mem_eng)

        try:
            # 1. Poblar int_gd20 con 1 registro del mes en curso
            with mem_eng.begin() as conn:
                conn.execute(text("""
                    INSERT INTO int_gd20 (
                        ejercicio, periodo_contable, anio, mes,
                        documento_comercial, numero_documento, material,
                        sociedad, organizacion_ventas, centro, cantidad
                    ) VALUES (
                        2026, 12, 2026, 12,
                        'DOC1', 'NUM1', 'MAT1',
                        'SOC1', 'ORG1', 'C1', 10.0
                    )
                """))

            # 2. Carga inicial de capa mensual volátil
            inserted = transform_ventas_bi_month()
            self.assertEqual(inserted, 1)

            # 3. Modificar dato acumulado en int_gd20 (corrida siguiente del mismo mes)
            with mem_eng.begin() as conn:
                conn.execute(text("UPDATE int_gd20 SET cantidad = 20.0 WHERE documento_comercial = 'DOC1'"))

            # 4. Segunda corrida: reemplaza limpio solo el mes actual sin duplicados
            updated = transform_ventas_bi_month()
            self.assertEqual(updated, 1)

            with mem_eng.connect() as conn:
                rows = conn.execute(text("SELECT id, cantidad, anio, mes FROM int_ventas_bi")).fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(float(rows[0][1]), 20.0)
                self.assertEqual((rows[0][2], rows[0][3]), (2026, 12))
        finally:
            conn_mod.set_engine(orig_engine)

    def test_cli_argument_normalization(self):
        from unittest.mock import patch
        from itacamba_reportes.cli import main

        with patch("itacamba_reportes.cli.run_all", return_value=0) as mock_run_all, \
             patch("itacamba_reportes.cli.ensure_schema_current"):
            # Probar 'run all' con espacio
            res = main(["run", "all"])
            self.assertEqual(res, 0)
            mock_run_all.assert_called_once()

            # Probar 'run_all' con guion bajo
            mock_run_all.reset_mock()
            res2 = main(["run_all"])
            self.assertEqual(res2, 0)
            mock_run_all.assert_called_once()

            # Probar sin argumentos (default)
            mock_run_all.reset_mock()
            res3 = main([])
            self.assertEqual(res3, 0)
            mock_run_all.assert_called_once()

    def test_sap_query_3_months_and_flow(self):
        from itacamba_reportes.sap.config import CONFIG_QUERY, CONFIG_GD20
        from itacamba_reportes.sap.session import SapSessionManager
        from itacamba_reportes.sap.actions import execute_download_all_sap

        cfg_q = CONFIG_QUERY.to_download_config(date_to_override="08.11.2026")
        self.assertEqual(cfg_q.transaction, "ZVCSD381")
        self.assertEqual(cfg_q.sociedad, "4253")
        self.assertEqual(cfg_q.variant, "/IM")
        self.assertEqual(cfg_q.date_to, "08.11.2026")
        self.assertEqual(cfg_q.date_from, "08.08.2026")

        cfg_gd20 = CONFIG_GD20.to_download_config()
        self.assertEqual(cfg_gd20.layout_name, "//AVRILGD20")
        self.assertEqual(cfg_gd20.variant, "BOT_GD20")
        self.assertEqual(cfg_gd20.ledger, "VC")

        self.assertTrue(hasattr(SapSessionManager, "return_to_main_menu"))
        self.assertTrue(callable(execute_download_all_sap))

    def test_export_all_reports_parallel_reuses_in_memory_dfs(self):
        from unittest.mock import patch
        from itacamba_reportes.cli import export_all_reports_parallel
        from itacamba_reportes.core.audit.period_control import reset_pending_historial_export
        from itacamba_reportes.core.settings import EnvConfig

        df_v = pd.DataFrame({"Nº documento": [1]})
        df_d = pd.DataFrame({"Documento venta": [2]})

        reset_pending_historial_export()
        with patch.object(EnvConfig, "VENTAS_EXCEL_ANIOS_ATRAS", 1), \
             patch.object(EnvConfig, "EXPORT_HISTORIAL_AUTOMATICO", False), \
             patch("itacamba_reportes.outputs.ventas_bi.export.get_ventas_bi_dataframe", return_value=df_v) as mock_v, \
             patch("itacamba_reportes.outputs.despacho_bi.export.get_despacho_bi_dataframe", return_value=df_d) as mock_d, \
             patch("itacamba_reportes.outputs.despacho_mes.export.export_despacho_mes", return_value=Path("DESPACHO_MES.xlsx")) as mock_m, \
             patch("itacamba_reportes.outputs.despacho_mes.export.export_tablas_informe_parcial", return_value=Path("TABLAS_INFORME_BOT.xlsx")) as mock_ti, \
             patch("itacamba_reportes.cli.export_ventas_mensual", return_value=Path("VENTAS.xlsx")) as mock_vm, \
             patch("itacamba_reportes.cli.export_historial_ventas", return_value=Path("HISTORIAL VENTAS.xlsx")) as mock_h, \
             patch("itacamba_reportes.cli.close_month_and_export_historial") as mock_close, \
             patch("itacamba_reportes.cli.record_daily_snapshot"):
            export_all_reports_parallel()

            mock_v.assert_called_once_with(from_history=False, years_back=1)
            mock_d.assert_called_once_with(from_history=False, years_back=1)
            mock_m.assert_called_once_with()
            mock_ti.assert_called_once_with()
            mock_vm.assert_called_once_with(df_ventas=df_v, df_despachos=df_d, years_back=1)
            mock_close.assert_not_called()
            mock_h.assert_not_called()

            # Con is_fin_de_mes=True sella el período en BD; sin EXPORT_HISTORIAL_AUTOMATICO no reescribe HISTORIAL VENTAS.xlsx
            export_all_reports_parallel(is_fin_de_mes=True)
            mock_close.assert_called_once_with(export_excel=False)
            mock_h.assert_not_called()

            # Con force_historial=True sí genera HISTORIAL VENTAS.xlsx bajo demanda
            export_all_reports_parallel(force_historial=True)
            mock_h.assert_called_once_with(from_history=True)

    def test_bridge_steps_include_proyeccion_despacho_bi_and_mes(self):
        from unittest.mock import patch
        from itacamba_reportes.ui.bridge import BotBridge

        bridge = BotBridge()
        with patch("itacamba_reportes.inputs.referencias.pipeline.run_pipeline") as mock_ref, \
             patch("itacamba_reportes.inputs.proyeccion.pipeline.run_pipeline") as mock_proy:
            bridge._step_referencias()
            mock_ref.assert_called_once_with()
            mock_proy.assert_called_once_with()

        with patch("itacamba_reportes.inputs.query.pipeline.run_pipeline") as mock_q, \
             patch("itacamba_reportes.outputs.despacho_bi.pipeline.run_pipeline") as mock_dbi, \
             patch("itacamba_reportes.outputs.despacho_mes.pipeline.run_pipeline") as mock_dmes:
            bridge._step_query(is_fin_de_mes=True, corte_fecha="2026-10-31", incluir_hasta=True)
            mock_q.assert_called_once_with(corte_fecha="2026-10-31", is_fin_de_mes=True, incluir_hasta=True)
            mock_dbi.assert_called_once_with(do_export=False, is_closure=True)
            mock_dmes.assert_called_once_with(
                corte_fecha="2026-10-31",
                is_fin_de_mes=True,
                incluir_hasta=True,
                do_export=False,
            )

    def test_resolve_dia_corte_and_download_query_non_mutating(self):
        from unittest.mock import patch
        from itacamba_reportes.outputs.despacho_mes.transform import resolve_dia_corte
        from itacamba_reportes.sap.config import CONFIG_QUERY
        from itacamba_reportes.sap.actions.download_query_action import execute_download_query
        from itacamba_reportes.sap.session import SapSessionManager

        self.assertEqual(resolve_dia_corte(dia_corte=15), 15)
        self.assertEqual(resolve_dia_corte(corte_fecha="2026-10-31", incluir_hasta=False, is_fin_de_mes=False), 31)
        self.assertEqual(resolve_dia_corte(corte_fecha="2026-10-31", incluir_hasta=True, is_fin_de_mes=True), 32)
        self.assertEqual(resolve_dia_corte(is_fin_de_mes=True), 32)

        orig_variant = CONFIG_QUERY.variant
        orig_soc = CONFIG_QUERY.sociedad
        with patch("itacamba_reportes.sap.actions.download_query_action.execute_download_report", return_value=Path("Q.xlsx")):
            execute_download_query(SapSessionManager(), variant="/CUSTOM", sociedad="9999")
        self.assertEqual(CONFIG_QUERY.variant, orig_variant)
        self.assertEqual(CONFIG_QUERY.sociedad, orig_soc)

    def test_env_config_reload_updates_paths_and_settings(self):
        import os
        import tempfile
        from itacamba_reportes.core.settings import EnvConfig, SEPARATED_ROUTE_KEYS

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_empty = root / ".env.empty"
            env_empty.write_text("", encoding="utf-8")
            env_path = root / ".env"
            fijos_dir = root / "fijos_env"
            din_dir = root / "dinamicos_env"
            exp_dir = root / "no_creada_aun" / "reports"
            fijos_dir.mkdir()
            din_dir.mkdir()
            env_path.write_text(
                "\n".join([
                    f"PATH_INSUMOS_FIJOS={fijos_dir}",
                    f"PATH_INSUMOS_DINAMICOS={din_dir}",
                    f"PATH_REPORTES_SALIDA={exp_dir}",
                    "SAP_SISTEMA=QAS",
                ]),
                encoding="utf-8",
            )
            env_clean = {
                k: v for k, v in os.environ.items()
                if k not in (
                    *SEPARATED_ROUTE_KEYS,
                    "PATH_INSUMOS_FIJOS",
                    "PATH_INSUMOS_DINAMICOS",
                    "PATH_REPORTES_SALIDA",
                    "EXPORT_PATH",
                    "DATA_PATH",
                    "SAP_SISTEMA",
                    "SAP_SYSTEM",
                )
            }
            try:
                with patch.dict(os.environ, env_clean, clear=True):
                    EnvConfig.sync_from_env_file(env_empty)
                    self.assertIsNone(EnvConfig.FIXED_INPUTS_PATH)
                    self.assertIsNone(EnvConfig.DYNAMIC_INPUTS_PATH)
                    self.assertIsNone(EnvConfig.REPORTS_OUTPUT_PATH)
                    self.assertIsNone(EnvConfig.DATA_PATH)
                    with self.assertRaises(ValueError):
                        EnvConfig.require_fixed_inputs_path()
                    with self.assertRaises(ValueError):
                        EnvConfig.require_dynamic_inputs_path()
                    with self.assertRaises(ValueError):
                        EnvConfig.require_reports_output_path()

                    EnvConfig.sync_from_env_file(env_path)
                    self.assertEqual(EnvConfig.FIXED_INPUTS_PATH, fijos_dir)
                    self.assertEqual(EnvConfig.DYNAMIC_INPUTS_PATH, din_dir)
                    self.assertEqual(EnvConfig.REPORTS_OUTPUT_PATH, exp_dir)
                    self.assertEqual(EnvConfig.EXPORT_PATH, exp_dir)
                    self.assertEqual(EnvConfig.SAP_SISTEMA, "QAS")
            finally:
                EnvConfig.sync_from_env_file()

    def test_transform_query_sql_placeholders(self):
        from unittest.mock import MagicMock, patch
        import itacamba_reportes.inputs.query.transform as qry_mod

        executed: list[tuple[str, dict]] = []
        mock_conn = MagicMock()
        mock_conn.execute.side_effect = (
            lambda stmt, params=None, *a, **kw: executed.append((str(stmt), dict(params or {})))
            or MagicMock(scalar=lambda: 5)
        )
        mock_eng = MagicMock()
        mock_eng.begin.return_value.__enter__.return_value = mock_conn
        mock_eng.connect.return_value.__enter__.return_value = mock_conn

        with patch.object(qry_mod, "engine", mock_eng), \
             patch("itacamba_reportes.core.db.schema.sync_table_columns"):
            qry_mod.transform_query(target_month=(2026, 10), corte_fecha="2026-10-31", incluir_hasta=True)

        full_sql = "\n".join(sql for sql, _ in executed)
        insert_params = next((p for sql, p in executed if "INSERT INTO [int_query]" in sql), {})
        self.assertIn(":cutoff_date", full_sql)
        self.assertIn(":target_year", full_sql)
        self.assertIn(":target_month", full_sql)
        self.assertEqual(insert_params.get("cutoff_date"), "2026-11-01")
        self.assertEqual(insert_params.get("has_cutoff"), 1)
        self.assertEqual(insert_params.get("target_year"), 2026)
        self.assertEqual(insert_params.get("target_month"), 10)
        self.assertEqual(insert_params.get("has_target_month"), 1)
        self.assertNotIn("/* OUTER_CUTOFF_FILTER */", full_sql)
        self.assertNotIn("/* MONTH_SELECTOR */", full_sql)

    def test_cartera_sap_guard_and_ui_tasks(self):
        from itacamba_reportes.sap.config import CONFIG_CARTERA
        from itacamba_reportes.sap.exceptions import SapAutomationError
        from itacamba_reportes.ui.bridge import BotBridge, SAP_TASKS_PATH

        with self.assertRaises(SapAutomationError) as ctx:
            CONFIG_CARTERA.to_download_config()
        self.assertIn("CARTERA", str(ctx.exception))

        bridge = BotBridge()
        with patch.object(bridge, "test_sap_logon", side_effect=AssertionError("SAP GUI no debe abrirse para cartera")):
            res = bridge.download_sap("cartera")
        self.assertEqual(res.get("status"), "error")
        self.assertIn("CARTERA.xlsx", res.get("message", ""))

        default_ids = {item["id"] for item in bridge._default_sap_tasks()}
        self.assertEqual(default_ids, {"gd20", "zbcs", "all"})
        stored_tasks = json.loads(SAP_TASKS_PATH.read_text(encoding="utf-8"))
        self.assertEqual({item["id"] for item in stored_tasks}, {"gd20", "zbcs", "all"})

    def test_bridge_resolve_sap_period_from_config(self):
        from itacamba_reportes.sap.config import CONFIG_QUERY
        from itacamba_reportes.ui.bridge import BotBridge

        bridge = BotBridge()
        profiles = [
            {
                "id": "diaria",
                "activa": True,
                "mesEjecucion": "2026-11",
                "fechaDesde": "2026-11-01",
                "fechaHasta": "2026-11-25",
            },
            {
                "id": "cierre",
                "activa": False,
                "mesEjecucion": "2026-10",
                "fechaDesde": "2026-10-01",
                "fechaHasta": "2026-10-31",
            },
            {
                "id": "solo_mes",
                "activa": False,
                "mesEjecucion": "2026-09",
                "fechaDesde": "",
                "fechaHasta": "",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            prof_file = Path(tmp_dir) / "execution_profiles.json"
            prof_file.write_text(json.dumps(profiles), encoding="utf-8")
            with patch("itacamba_reportes.ui.bridge.PROFILES_PATH", prof_file):
                self.assertEqual(
                    bridge._resolve_sap_period_from_config(),
                    ("11", "11", "25.11.2026"),
                )
                self.assertEqual(
                    bridge._resolve_sap_period_from_config(profile_id="cierre:2026-11-01"),
                    ("10", "10", "31.10.2026"),
                )
                self.assertEqual(
                    bridge._resolve_sap_period_from_config(
                        fecha_desde="2026-10-01",
                        corte_fecha="2026-11-15",
                    ),
                    ("10", "11", "15.11.2026"),
                )
                self.assertEqual(
                    bridge._resolve_sap_period_from_config(
                        corte_fecha="2026-09-30",
                        profile_id="solo_mes",
                    ),
                    ("9", "9", "30.09.2026"),
                )

        q_cfg = CONFIG_QUERY.to_download_config(date_to_override="2026-11-25")
        self.assertEqual(q_cfg.date_from, "25.08.2026")
        self.assertEqual(q_cfg.date_to, "25.11.2026")

        from itacamba_reportes.sap.config import CONFIG_GD20

        gd20_cfg = CONFIG_GD20.to_download_config(
            period_override="10",
            period_high_override="11",
            year_override="2027",
        )
        self.assertEqual(gd20_cfg.period_low, "10")
        self.assertEqual(gd20_cfg.period_high, "11")
        self.assertEqual(gd20_cfg.year_low, "2027")
        self.assertIsNone(gd20_cfg.year_high)
        self.assertEqual(gd20_cfg.variant, "BOT_GD20")
        self.assertEqual(gd20_cfg.layout_name, "//AVRILGD20")

        gd20_cross = CONFIG_GD20.to_download_config(
            period_override="12",
            period_high_override="1",
            year_override="2026",
            year_high_override="2027",
        )
        self.assertEqual(gd20_cross.year_low, "2026")
        self.assertEqual(gd20_cross.year_high, "2027")

        self.assertEqual(
            bridge._resolve_sap_config_dates(
                fecha_desde="2026-12-01",
                corte_fecha="2026-12-31",
            ),
            ("12", "12", "2026", "2026", "31.12.2026"),
        )
        self.assertEqual(
            bridge._resolve_sap_config_dates(
                fecha_desde="2027-01-01",
                corte_fecha="2027-01-15",
            ),
            ("1", "1", "2027", "2027", "15.01.2027"),
        )
        self.assertEqual(
            bridge._resolve_sap_config_dates(
                fecha_desde="2026-12-01",
                corte_fecha="2027-01-10",
            ),
            ("1", "1", "2027", "2027", "10.01.2027"),
        )
        self.assertEqual(
            bridge._resolve_sap_config_dates(
                fecha_desde="2026-12-01",
                corte_fecha="2027-01-01",
                incluir_hoy=False,
            ),
            ("12", "12", "2026", "2026", "31.12.2026"),
        )
        from itacamba_reportes.core.orchestrator import resolve_sap_period_bounds
        self.assertEqual(
            resolve_sap_period_bounds(corte_fecha="2027-01-01", incluir_hoy=False),
            ("12", "12", "2026", "2026", "31.12.2026"),
        )

    def test_return_to_main_menu_avoids_logoff_confirm(self):
        from itacamba_reportes.sap.session import SapSessionManager

        def _build_mgr(active_wnd_name: str, window_title: str, tx: str):
            pressed: list[str] = []
            mgr = SapSessionManager()
            session = MagicMock()
            session.Info = SimpleNamespace(Transaction=tx)
            session.ActiveWindow = SimpleNamespace(Name=active_wnd_name, Text=window_title)
            mgr._session = session
            mgr.maximize = MagicMock()

            def fake_press(selector: str, timeout: float = 5.0):
                pressed.append(selector)
                if selector == "wnd[0]/tbar[0]/btn[15]":
                    session.ActiveWindow = SimpleNamespace(
                        Name="wnd[1]",
                        Text="¿Desea salir del sistema SAP?",
                    )
                elif selector == "wnd[1]/usr/btnSPOP-OPTION2":
                    session.Info.Transaction = "SESSION_MANAGER"
                    session.ActiveWindow = SimpleNamespace(
                        Name="wnd[0]",
                        Text="SAP Easy Access",
                    )

            def fake_exists(selector: str, timeout: float = 1.0) -> bool:
                wnd_name = session.ActiveWindow.Name
                if wnd_name == "wnd[1]" and selector in (
                    "wnd[1]/usr/btnSPOP-OPTION1",
                    "wnd[1]/usr/btnSPOP-OPTION2",
                ):
                    return True
                return selector == "wnd[0]/tbar[0]/okcd"

            mgr.press_button = MagicMock(side_effect=fake_press)
            mgr.element_exists = MagicMock(side_effect=fake_exists)
            mgr.set_text = MagicMock()
            mgr.send_vkey = MagicMock()
            return mgr, pressed

        # Caso A: popup de cierre de sesion ya abierto en wnd[1]
        mgr_a, pressed_a = _build_mgr("wnd[1]", "Salir del sistema", "SESSION_MANAGER")
        mgr_a.return_to_main_menu()
        self.assertIn("wnd[1]/usr/btnSPOP-OPTION2", pressed_a)
        self.assertNotIn("wnd[1]/usr/btnSPOP-OPTION1", pressed_a)

        # Caso B: dentro de transaccion, btn[15] dispara confirmacion de logoff
        mgr_b, pressed_b = _build_mgr("wnd[0]", "GD20", "GD20")
        mgr_b.return_to_main_menu()
        self.assertIn("wnd[0]/tbar[0]/btn[15]", pressed_b)
        self.assertIn("wnd[1]/usr/btnSPOP-OPTION2", pressed_b)
        self.assertNotIn("wnd[1]/usr/btnSPOP-OPTION1", pressed_b)

        # Caso C: popup de salida de lista en ZVCSD381 SI debe confirmar SPOP-OPTION1
        mgr_c = SapSessionManager()
        pressed_c: list[str] = []
        sess_c = MagicMock()
        sess_c.Info = SimpleNamespace(Transaction="ZVCSD381")
        sess_c.ActiveWindow = SimpleNamespace(Name="wnd[0]", Text="Lista ZVCSD381")
        mgr_c._session = sess_c
        mgr_c.maximize = MagicMock()
        mgr_c.set_text = MagicMock()
        mgr_c.send_vkey = MagicMock()

        def press_c(selector: str, timeout: float = 5.0):
            pressed_c.append(selector)
            if selector == "wnd[0]/tbar[0]/btn[15]":
                sess_c.ActiveWindow = SimpleNamespace(Name="wnd[1]", Text="Salir de la lista")
            elif selector == "wnd[1]/usr/btnSPOP-OPTION1":
                sess_c.Info.Transaction = "SESSION_MANAGER"
                sess_c.ActiveWindow = SimpleNamespace(Name="wnd[0]", Text="SAP Easy Access")

        mgr_c.press_button = MagicMock(side_effect=press_c)
        mgr_c.element_exists = MagicMock(
            side_effect=lambda s, timeout=1.0: sess_c.ActiveWindow.Name == "wnd[1]"
            and s in ("wnd[1]/usr/btnSPOP-OPTION1", "wnd[1]/usr/btnSPOP-OPTION2")
        )
        mgr_c.return_to_main_menu()
        self.assertIn("wnd[1]/usr/btnSPOP-OPTION1", pressed_c)

    def test_execute_download_report_freshness_check(self):
        from itacamba_reportes.sap.actions.download_action import execute_download_report
        from itacamba_reportes.sap.config import SapDownloadConfig
        from itacamba_reportes.sap.exceptions import SapExportError

        def _make_mgr():
            mgr = MagicMock()
            mgr.session.ActiveWindow = SimpleNamespace(Name="wnd[0]", Text="SAP")
            mgr.element_exists.side_effect = lambda s, timeout=0.0: s == "wnd[0]/mbar/menu[0]/menu[3]/menu[1]"
            return mgr

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_home = Path(tmp_dir) / "home"
            sap_gui_dir = tmp_home / "Documents" / "SAP" / "SAP GUI"
            sap_gui_dir.mkdir(parents=True, exist_ok=True)
            target_dir = Path(tmp_dir) / "target"
            target_dir.mkdir(parents=True, exist_ok=True)

            exported_name = "TEST_FRESH_EXPORT_9129.xlsx"
            exported_file = sap_gui_dir / exported_name
            exported_file.write_bytes(b"stale-content")
            os.utime(exported_file, (900.0, 900.0))

            cfg = SapDownloadConfig(
                transaction="gd20",
                export_filename=exported_name,
                target_dir=target_dir,
            )

            now_ts = {"val": 1000.0}

            def fake_time() -> float:
                return now_ts["val"]

            def fake_sleep(seconds: float) -> None:
                if seconds == 0.5:
                    now_ts["val"] += 35.0

            with patch("pathlib.Path.home", return_value=tmp_home), \
                 patch("itacamba_reportes.sap.actions.download_action.SapSecurityWatchdog") as _m_wd, \
                 patch("itacamba_reportes.sap.actions.download_action.close_excel_workbook_by_name", return_value=0), \
                 patch("itacamba_reportes.sap.actions.download_action.time.sleep", side_effect=fake_sleep), \
                 patch("itacamba_reportes.sap.actions.download_action.time.time", side_effect=fake_time):
                with self.assertRaises(SapExportError):
                    execute_download_report(_make_mgr(), cfg)

            now_ts["val"] = 1000.0
            os.utime(exported_file, (1001.0, 1001.0))
            with patch("pathlib.Path.home", return_value=tmp_home), \
                 patch("itacamba_reportes.sap.actions.download_action.SapSecurityWatchdog") as _m_wd, \
                 patch("itacamba_reportes.sap.actions.download_action.close_excel_workbook_by_name", return_value=0), \
                 patch("itacamba_reportes.sap.actions.download_action.time.sleep", side_effect=fake_sleep), \
                 patch("itacamba_reportes.sap.actions.download_action.time.time", side_effect=fake_time):
                out_path = execute_download_report(_make_mgr(), cfg)

            self.assertEqual(out_path, target_dir / exported_name)
            self.assertTrue(out_path.exists())
            self.assertFalse(exported_file.exists())

    def test_gd20_dynamic_fiscal_year_by_label(self):
        from itacamba_reportes.sap.actions.download_action import execute_download_report
        from itacamba_reportes.sap.config import SapDownloadConfig
        from itacamba_reportes.sap.session import SapSessionManager

        f_reg = SimpleNamespace(Type="GuiCTextField", Name="F9008005-LOW", text="0", Changeable=True, Top=80, Left=120)
        f_year_low = SimpleNamespace(Type="GuiTextField", Name="F9008007-LOW", text="2026", Changeable=True, Top=120, Left=120)
        f_year_high = SimpleNamespace(Type="GuiTextField", Name="F9008007-HIGH", text="", Changeable=True, Top=120, Left=240)
        f_soc = SimpleNamespace(Type="GuiTextField", Name="F9008008-LOW", text="4253", Changeable=True, Top=140, Left=120)

        usr_area = SimpleNamespace(
            Children=[
                SimpleNamespace(Type="GuiLabel", Name="%_F9008005_%_APP_%-TEXT", Text="Clase de registro:", Top=80, Left=10),
                f_reg,
                SimpleNamespace(Type="GuiLabel", Name="%_F9008007_%_APP_%-TEXT", Text="Ejercicio:", Top=120, Left=10),
                f_year_low,
                f_year_high,
                SimpleNamespace(Type="GuiLabel", Name="%_F9008008_%_APP_%-TEXT", Text="Sociedad:", Top=140, Left=10),
                f_soc,
            ]
        )

        mgr = SapSessionManager()
        mgr.find_element = MagicMock(return_value=usr_area)

        ok = mgr.set_selection_field_by_label(("ejercicio", "fiscal year"), value_low="2027")
        self.assertTrue(ok)
        self.assertEqual(f_year_low.text, "2027")
        self.assertEqual(f_year_high.text, "")
        self.assertEqual(f_soc.text, "4253")
        self.assertEqual(f_reg.text, "0")

        # Cruce de anio seguido de retorno a anio unico limpia el campo HIGH
        self.assertTrue(mgr.set_selection_field_by_label(("ejercicio",), value_low="2026", value_high="2027"))
        self.assertEqual((f_year_low.text, f_year_high.text), ("2026", "2027"))
        self.assertTrue(mgr.set_selection_field_by_label(("ejercicio",), value_low="2027", value_high=None))
        self.assertEqual((f_year_low.text, f_year_high.text), ("2027", ""))

        # Fallback por alineacion vertical (Top) sin nombre %-STEM-%
        f_alt = SimpleNamespace(Type="GuiTextField", Name="TXT_ANIO-LOW", text="2025", Changeable=True, Top=200, Left=150)
        usr_top = SimpleNamespace(
            Children=[
                SimpleNamespace(Type="GuiLabel", Name="LBL_EJ", Text="Ejercicio", Top=200, Left=20),
                f_alt,
            ]
        )
        mgr.find_element = MagicMock(return_value=usr_top)
        self.assertTrue(mgr.set_selection_field_by_label(("ejercicio",), value_low="2027"))
        self.assertEqual(f_alt.text, "2027")

        # Si no existe el campo Ejercicio, devuelve False sin romper
        mgr.find_element = MagicMock(return_value=SimpleNamespace(Children=[]))
        self.assertFalse(mgr.set_selection_field_by_label(("ejercicio",), value_low="2027"))

        # Verificar que execute_download_report invoca set_selection_field_by_label tras cargar variante y antes de F8
        call_order: list[str] = []
        fake_mgr = MagicMock()
        fake_mgr.session.ActiveWindow = SimpleNamespace(Name="wnd[0]", Text="GD20")

        def fake_exists(selector: str, timeout: float = 0.0) -> bool:
            if selector in (
                "wnd[0]/tbar[1]/btn[17]",
                "wnd[0]/usr/ctxtF9008025-LOW",
                "wnd[0]/usr/ctxtF9008025-HIGH",
            ):
                return True
            if "press:wnd[0]/tbar[1]/btn[8]" in call_order and selector == "wnd[0]/mbar/menu[0]/menu[3]/menu[1]":
                return True
            return False

        def fake_press(selector: str, timeout: float = 5.0) -> None:
            call_order.append(f"press:{selector}")

        def fake_set_label(**kwargs) -> bool:
            call_order.append(f"year:{kwargs.get('value_low')}")
            return True

        fake_mgr.element_exists.side_effect = fake_exists
        fake_mgr.press_button.side_effect = fake_press
        fake_mgr.set_selection_field_by_label.side_effect = fake_set_label

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_home = Path(tmp_dir) / "home"
            sap_dir = tmp_home / "Documents" / "SAP" / "SAP GUI"
            sap_dir.mkdir(parents=True, exist_ok=True)
            target_dir = Path(tmp_dir) / "target"
            target_dir.mkdir(parents=True, exist_ok=True)
            fname = "TEST_GD20_YEAR_9129.xlsx"
            exported = sap_dir / fname
            exported.write_bytes(b"ok")
            os.utime(exported, (1001.0, 1001.0))

            cfg = SapDownloadConfig.for_gd20(
                period="1",
                year="2027",
                layout_name=None,
                export_filename=fname,
                target_dir=target_dir,
            )
            now_box = {"val": 1000.0}
            with patch("pathlib.Path.home", return_value=tmp_home), \
                 patch("itacamba_reportes.sap.actions.download_action.SapSecurityWatchdog"), \
                 patch("itacamba_reportes.sap.actions.download_action.close_excel_workbook_by_name", return_value=0), \
                 patch("itacamba_reportes.sap.actions.download_action.time.sleep", return_value=None), \
                 patch("itacamba_reportes.sap.actions.download_action.time.time", side_effect=lambda: now_box["val"]):
                execute_download_report(fake_mgr, cfg)

        self.assertLess(call_order.index("press:wnd[0]/tbar[1]/btn[17]"), call_order.index("year:2027"))
        self.assertLess(call_order.index("year:2027"), call_order.index("press:wnd[0]/tbar[1]/btn[8]"))

    def test_sap_wait_for_alv_and_separate_lifecycles(self):
        from itacamba_reportes.sap.actions import execute_download_gd20, execute_download_query
        from itacamba_reportes.sap.actions.download_action import _wait_for_alv_after_f8
        from itacamba_reportes.sap.exceptions import SapExportError
        from itacamba_reportes.sap.selectors import SELECTORES_SAP

        # 1. _wait_for_alv_after_f8 detecta menu_export_excel cuando Query carga sin btn[33]
        mgr_ok = MagicMock()
        mgr_ok.get_status_message.return_value = ("", "")
        calls = {"n": 0}

        def exists_after_two(selector: str, timeout: float = 0.0) -> bool:
            if selector == SELECTORES_SAP.gd20.menu_export_excel:
                calls["n"] += 1
                return calls["n"] >= 2
            return False

        mgr_ok.element_exists.side_effect = exists_after_two
        with patch("itacamba_reportes.sap.actions.download_action.time.sleep", return_value=None):
            _wait_for_alv_after_f8(mgr_ok, SELECTORES_SAP, "ZVCSD381", timeout=5.0)
        self.assertEqual(calls["n"], 2)

        # 2. Error en sbar aborta de inmediato sin esperar timeout completo
        mgr_err = MagicMock()
        mgr_err.get_status_message.return_value = ("E", "No existen partidas")
        with self.assertRaises(SapExportError):
            _wait_for_alv_after_f8(mgr_err, SELECTORES_SAP, "ZVCSD381", timeout=45.0)

        # 3. Flujo separado GD20 y Query con ensure_ready + close_at_end garantizado en finally
        mgr_gd = MagicMock()
        with patch("itacamba_reportes.sap.actions.download_gd20_action.execute_download_report", return_value=Path("GD20.xlsx")) as m_dl, \
             patch("itacamba_reportes.sap.actions.download_gd20_action.finalize_sap_session") as m_fin:
            out = execute_download_gd20(mgr_gd, period_low=11, year=2026, ensure_ready=True, close_at_end=True)
        self.assertEqual(out, Path("GD20.xlsx"))
        mgr_gd.ensure_connected_and_ready.assert_called_once_with(auto_launch=True)
        m_dl.assert_called_once()
        m_fin.assert_called_once_with(mgr_gd, close_at_end=True)

        mgr_q = MagicMock()
        with patch("itacamba_reportes.sap.actions.download_query_action.execute_download_report", side_effect=SapExportError("boom")), \
             patch("itacamba_reportes.sap.actions.download_query_action.finalize_sap_session") as m_fin_q:
            with self.assertRaises(SapExportError):
                execute_download_query(mgr_q, date_to="26.11.2026", ensure_ready=True, close_at_end=True)
        mgr_q.ensure_connected_and_ready.assert_called_once_with(auto_launch=True)
        m_fin_q.assert_called_once_with(mgr_q, close_at_end=True)

    def test_cli_download_sap_separate_gd20_and_query_flags(self):
        from itacamba_reportes import cli

        captured_cfgs: list[object] = []
        fake_mgr = MagicMock()

        def fake_dl(_mgr, cfg):
            captured_cfgs.append(cfg)
            return Path(cfg.export_filename)

        with patch("itacamba_reportes.sap.SapSessionManager", return_value=fake_mgr), \
             patch("itacamba_reportes.sap.actions.execute_download_report", side_effect=fake_dl), \
             patch("itacamba_reportes.sap.actions.finalize_sap_session") as m_fin:
            rc1 = cli.main(["download-sap", "-t", "gd20", "-y", "2027", "-p", "1", "--period-high", "2", "--layout", "//AVRILGD20"])
            rc2 = cli.main(["download-sap", "-t", "query", "--date-to", "26.11.2026", "--keep-open"])

        self.assertEqual(rc1, 0)
        self.assertEqual(rc2, 0)
        self.assertEqual(len(captured_cfgs), 2)
        gd_cfg, q_cfg = captured_cfgs
        self.assertEqual(gd_cfg.year_low, "2027")
        self.assertEqual(gd_cfg.period_low, "1")
        self.assertEqual(gd_cfg.period_high, "2")
        self.assertEqual(gd_cfg.layout_name, "//AVRILGD20")
        self.assertEqual(q_cfg.transaction, "ZVCSD381")
        self.assertEqual(q_cfg.date_from, "26.08.2026")
        self.assertEqual(q_cfg.date_to, "26.11.2026")
        self.assertEqual(m_fin.call_args_list[0].kwargs["close_at_end"], True)
        self.assertEqual(m_fin.call_args_list[1].kwargs["close_at_end"], False)

    def test_bridge_validate_web_configuration_and_zbcs_layout(self):
        from itacamba_reportes.ui.bridge import BotBridge, SAP_TASKS_PATH

        bridge = BotBridge()
        stored = json.loads(SAP_TASKS_PATH.read_text(encoding="utf-8"))
        zbcs_stored = next(t for t in stored if t["id"] == "zbcs")
        zbcs_default = next(t for t in bridge._default_sap_tasks() if t["id"] == "zbcs")
        self.assertEqual(zbcs_stored["layout"], "")
        self.assertEqual(zbcs_default["layout"], "")

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            fijos = root / "fijos"
            din = root / "dinamicos"
            rep = root / "reports"
            for d in (fijos, din, rep):
                d.mkdir(parents=True, exist_ok=True)
            (fijos / "REFERENCIAS.xlsx").write_bytes(b"ok")
            (fijos / "PROYECCION-SEMANAL.xlsx").write_bytes(b"ok")
            (din / "CARTERA.xlsx").write_bytes(b"ok")
            (din / "GD20.xlsx").write_bytes(b"ok")
            (din / "QUERY.xlsx").write_bytes(b"ok")
            sap_exe = root / "saplogon.exe"
            sap_exe.write_bytes(b"exe")

            env_file = root / ".env"
            env_file.write_text(
                "\n".join([
                    f"SAP_LOGON_PATH={sap_exe}",
                    "SAP_AMBIENT=PRD",
                    "SAP_SYSTEM=E05",
                    "SAP_MANDANTE=300",
                    "SAP_USER=bot_user",
                    "SAP_PASSWORD=test_pass",
                    "DB_SERVER=127.0.0.1",
                    "DB_NAME=ItacambaTest",
                    "DB_USER=sa",
                    "DB_PASSWORD=db_pass",
                    f"PATH_INSUMOS_FIJOS={fijos}",
                    f"PATH_INSUMOS_DINAMICOS={din}",
                    f"PATH_REPORTES_SALIDA={rep}",
                ]),
                encoding="utf-8",
            )
            prof_json = json.dumps({
                "id": "diaria",
                "nombre": "Corrida Diaria",
                "mesEjecucion": "2026-11",
                "fechaDesde": "2026-11-01",
                "fechaHasta": "2026-11-26",
            })
            with patch.dict(os.environ, {}, clear=False), \
                 patch("itacamba_reportes.ui.bridge.ENV_FILE_PATH", env_file), \
                 patch.object(bridge, "test_sql_connection", return_value={"ok": True, "message": "SQL OK"}), \
                 patch.object(bridge, "test_sap_logon", return_value={"ok": True, "message": "SAP OK"}):
                res = bridge.validate_web_configuration(profile_id="diaria", profile_json=prof_json)

            self.assertTrue(res["ok"])
            self.assertEqual(res["errors"], 0)
            self.assertEqual(res["sap_resolved"]["gd20_year"], "2026")
            self.assertEqual(res["sap_resolved"]["gd20_period"], "11")
            self.assertEqual(res["sap_resolved"]["query_date_from"], "26.08.2026")
            self.assertEqual(res["sap_resolved"]["query_date_to"], "26.11.2026")

            bad_prof = json.dumps({
                "id": "bad",
                "nombre": "Rango malo",
                "fechaDesde": "2026-11-28",
                "fechaHasta": "2026-11-10",
            })
            with patch.dict(os.environ, {}, clear=False), \
                 patch("itacamba_reportes.ui.bridge.ENV_FILE_PATH", env_file), \
                 patch.object(bridge, "test_sql_connection", return_value={"ok": False, "message": "VPN off"}), \
                 patch.object(bridge, "test_sap_logon", return_value={"ok": True, "message": "SAP OK"}):
                res_bad = bridge.validate_web_configuration(profile_json=bad_prof)
            self.assertFalse(res_bad["ok"])
            self.assertGreaterEqual(res_bad["errors"], 2)

            # Si .env solo define DATA_PATH + EXPORT_PATH sin las 3 rutas segmentadas, debe exigirlas con error
            env_alt = root / ".env.alt"
            env_alt.write_text(
                "\n".join([
                    f"SAP_LOGON_PATH={sap_exe}",
                    "SAP_AMBIENT=PRD",
                    "SAP_USER=bot_user",
                    "SAP_PASSWORD=test_pass",
                    "DATABASE_URL=mssql+pyodbc://sa:x@localhost/db",
                    f"DATA_PATH={root}",
                    f"EXPORT_PATH={rep}",
                ]),
                encoding="utf-8",
            )
            from itacamba_reportes.core.settings import EnvConfig, SEPARATED_ROUTE_KEYS
            env_clean = {
                k: v for k, v in os.environ.items()
                if k not in (*SEPARATED_ROUTE_KEYS, "PATH_INSUMOS_FIJOS", "PATH_INSUMOS_DINAMICOS", "PATH_REPORTES_SALIDA", "PATH_LOGS_STORAGE")
            }
            try:
                with patch.dict(os.environ, env_clean, clear=True), \
                     patch("itacamba_reportes.ui.bridge.ENV_FILE_PATH", env_alt), \
                     patch.object(bridge, "test_sql_connection", return_value={"ok": True, "message": "SQL OK"}), \
                     patch.object(bridge, "test_sap_logon", return_value={"ok": True, "message": "SAP OK"}):
                    res_alt = bridge.validate_web_configuration(profile_id="diaria")
                self.assertFalse(res_alt["ok"])
                seg_err = next(c for c in res_alt["checks"] if c["id"] == "routes_segmentation")
                self.assertEqual(seg_err["status"], "error")
                self.assertTrue(all(rt["origin"] == "no configurada" and rt["status"] == "error" for rt in res_alt["routes_summary"]))
            finally:
                EnvConfig.sync_from_env_file()

    def test_win_dialogs_security_popup_and_excel_closer(self):
        from itacamba_reportes.sap.win_dialogs import (
            SapSecurityWatchdog,
            close_excel_workbook_by_name,
            dismiss_sap_security_popup,
        )

        # 1. Simular dialogo Win32 "Seguridad SAP GUI" con Recordar + Permitir + Rechazar
        posted: list[tuple[int, int]] = []
        sent: list[tuple[int, int]] = []

        titles = {
            100: "Seguridad SAP GUI",
            101: "&Recordar mi decisión",
            102: "&Permitir",
            103: "&Rechazar",
            200: "Otra ventana cualquiera",
            201: "Permitir",
        }
        classes = {101: "Button", 102: "Button", 103: "Button", 201: "Button"}

        fake_win32con = SimpleNamespace(BM_GETCHECK=0x00F0, BM_CLICK=0x00F5, BST_CHECKED=1)

        class _FakeWin32Gui:
            @staticmethod
            def IsWindowVisible(hwnd):
                return True

            @staticmethod
            def IsWindowEnabled(hwnd):
                return True

            @staticmethod
            def GetWindowText(hwnd):
                return titles.get(hwnd, "")

            @staticmethod
            def GetClassName(hwnd):
                return classes.get(hwnd, "#32770")

            @staticmethod
            def EnumWindows(cb, extra):
                for top in (100, 200):
                    cb(top, extra)

            @staticmethod
            def EnumChildWindows(parent, cb, extra):
                for ch in ({100: (101, 102, 103), 200: (201,)}[parent]):
                    cb(ch, extra)

            @staticmethod
            def SetForegroundWindow(hwnd):
                pass

            @staticmethod
            def SendMessage(hwnd, msg, wparam, lparam):
                sent.append((hwnd, msg))
                if hwnd == 101 and msg == 0x00F0:
                    return 0  # desmarcado inicialmente
                return 0

            @staticmethod
            def PostMessage(hwnd, msg, wparam, lparam):
                posted.append((hwnd, msg))

        with patch.dict(sys.modules, {"win32gui": _FakeWin32Gui, "win32con": fake_win32con}), \
             patch("itacamba_reportes.sap.win_dialogs.time.sleep", return_value=None):
            count = dismiss_sap_security_popup(remember_decision=True)

        self.assertEqual(count, 1)
        self.assertIn((101, fake_win32con.BM_CLICK), sent)
        self.assertEqual(posted, [(102, fake_win32con.BM_CLICK)])

        # 2. Watchdog ejecuta y detiene hilo limpiamente
        with patch("itacamba_reportes.sap.win_dialogs.dismiss_sap_security_popup", return_value=1):
            with SapSecurityWatchdog(poll_interval=0.01) as wd:
                import time as _t
                _t.sleep(0.03)
        self.assertGreaterEqual(wd.dismissed_count, 1)

        # 3. close_excel_workbook_by_name solo cierra libros exportados y respeta libros del usuario
        class _FakeWorkbooks(list):
            @property
            def Count(self) -> int:
                return len(self)

        wb_query = MagicMock()
        wb_query.Name = "QUERY.xlsx"
        wb_query.FullName = r"C:\tmp\QUERY.xlsx"
        wb_user = MagicMock()
        wb_user.Name = "Presupuesto.xlsx"
        wb_user.FullName = r"C:\tmp\Presupuesto.xlsx"

        books_mixed = _FakeWorkbooks([wb_query, wb_user])
        wb_query.Close.side_effect = lambda SaveChanges=False: books_mixed.remove(wb_query)
        app_mixed = MagicMock()
        app_mixed.Workbooks = books_mixed

        wb_gd20 = MagicMock()
        wb_gd20.Name = "GD20.xlsx"
        wb_gd20.FullName = r"C:\tmp\GD20.xlsx"
        books_only = _FakeWorkbooks([wb_gd20])
        wb_gd20.Close.side_effect = lambda SaveChanges=False: books_only.remove(wb_gd20)
        app_only = MagicMock()
        app_only.Workbooks = books_only

        class _FakeEnum:
            def Next(self, _n):
                return []

        class _FakeRot:
            def EnumRunning(self):
                return _FakeEnum()

        active_holder = {"app": app_mixed}
        fake_pythoncom = SimpleNamespace(
            CoInitialize=MagicMock(),
            CoUninitialize=MagicMock(),
            GetRunningObjectTable=lambda: _FakeRot(),
            CreateBindCtx=lambda _x: None,
            IID_IDispatch=0,
        )
        fake_win32com_client = SimpleNamespace(
            GetActiveObject=lambda prog_id: active_holder["app"],
            Dispatch=lambda obj: obj,
        )
        fake_win32com = SimpleNamespace(client=fake_win32com_client)

        with patch.dict(sys.modules, {"pythoncom": fake_pythoncom, "win32com": fake_win32com, "win32com.client": fake_win32com_client}), \
             patch("itacamba_reportes.sap.win_dialogs._has_excel_window", return_value=True):
            closed_n = close_excel_workbook_by_name(["QUERY.xlsx"], wait_timeout=0.0)
            active_holder["app"] = app_only
            closed_gd = close_excel_workbook_by_name(["GD20.xlsx"], wait_timeout=0.0)

        self.assertEqual(closed_n, 1)
        wb_query.Close.assert_called_once_with(SaveChanges=False)
        wb_user.Close.assert_not_called()
        app_mixed.Quit.assert_not_called()

        self.assertEqual(closed_gd, 1)
        wb_gd20.Close.assert_called_once_with(SaveChanges=False)
        app_only.Quit.assert_called_once()

    def test_win_dialogs_closes_m365_auth_modal_and_blocked_spawned_excel(self):
        from itacamba_reportes.sap.win_dialogs import (
            close_excel_workbook_by_name,
            dismiss_excel_blocking_dialogs,
        )

        # 1. Cierra modal M365 en proceso (NUIDialog) y diálogo externo WAM con GW_OWNER -> XLMAIN, sin tocar Chrome
        posted_closes: list[int] = []
        win_specs = {
            501: ("GD20.xlsx - Excel", "XLMAIN", 2222, 0),
            502: ("Iniciar sesión", "NUIDialog", 2222, 501),
            503: ("Cuenta de Microsoft", "CredentialDialogXamlHost", 8888, 501),
            504: ("Sign in - Google Chrome", "Chrome_WidgetWin_1", 9999, 0),
            505: ("Presupuesto.xlsx - Excel", "XLMAIN", 1111, 0),
        }
        fake_w32con = SimpleNamespace(GW_OWNER=4, WM_CLOSE=0x0010)
        fake_w32gui = SimpleNamespace(
            IsWindowVisible=lambda h: h in win_specs,
            GetWindowText=lambda h: win_specs[h][0],
            GetClassName=lambda h: win_specs[h][1],
            GetWindow=lambda h, cmd: win_specs[h][3] if cmd == fake_w32con.GW_OWNER else 0,
            EnumWindows=lambda cb, extra: [cb(h, extra) for h in win_specs],
            PostMessage=lambda h, msg, w, l: posted_closes.append(h) if msg == fake_w32con.WM_CLOSE else None,
        )
        fake_w32proc = SimpleNamespace(GetWindowThreadProcessId=lambda h: (1, win_specs[h][2]))

        with patch.dict(
            sys.modules,
            {"win32con": fake_w32con, "win32gui": fake_w32gui, "win32process": fake_w32proc},
        ), patch("itacamba_reportes.sap.win_dialogs.get_running_excel_pids", return_value={1111, 2222}):
            dismissed = dismiss_excel_blocking_dialogs(candidate_pids={2222})

        self.assertEqual(dismissed, 2)
        self.assertEqual(set(posted_closes), {502, 503})
        self.assertNotIn(504, posted_closes)
        self.assertNotIn(501, posted_closes)

        # 2. Si COM falla por modal y tras cerrarlo COM responde, cierra por COM sin matar el proceso
        com_calls = {"n": 0}

        def _com_after_dismiss(_names, _stems):
            com_calls["n"] += 1
            return 0 if com_calls["n"] == 1 else 1

        with patch("itacamba_reportes.sap.win_dialogs._close_matching_excel_once", side_effect=_com_after_dismiss), \
             patch("itacamba_reportes.sap.win_dialogs.dismiss_excel_blocking_dialogs", return_value=1) as m_dismiss, \
             patch("itacamba_reportes.sap.win_dialogs._terminate_pid") as m_kill, \
             patch("itacamba_reportes.sap.win_dialogs.time.sleep", return_value=None):
            res_com = close_excel_workbook_by_name(["GD20.xlsx"], wait_timeout=1.0, spawned_pids={2222})

        self.assertEqual(res_com, 1)
        m_dismiss.assert_called()
        m_kill.assert_not_called()

        # 3. Si COM sigue colgado en auth M365, envia WM_CLOSE y termina SOLO el PID recién lanzado (2222), nunca 1111
        posted_closes.clear()
        with patch.dict(
            sys.modules,
            {"win32con": fake_w32con, "win32gui": fake_w32gui, "win32process": fake_w32proc},
        ), \
             patch("itacamba_reportes.sap.win_dialogs._close_matching_excel_once", return_value=0), \
             patch("itacamba_reportes.sap.win_dialogs._has_excel_window", return_value=True), \
             patch("itacamba_reportes.sap.win_dialogs.get_running_excel_pids", return_value={1111, 2222}), \
             patch("itacamba_reportes.sap.win_dialogs._terminate_pid", return_value=True) as m_kill2, \
             patch("itacamba_reportes.sap.win_dialogs.time.sleep", return_value=None):
            res_forced = close_excel_workbook_by_name(["GD20.xlsx"], wait_timeout=0.5, spawned_pids={2222})

        self.assertGreaterEqual(res_forced, 1)
        self.assertIn(501, posted_closes)
        self.assertNotIn(505, posted_closes)
        m_kill2.assert_called_once_with(2222)

    def test_segmented_routes_env_reader_and_io_resolution(self):
        from itacamba_reportes.core.io.reader import FastExcelReader
        from itacamba_reportes.core.settings import EnvConfig, SEPARATED_ROUTE_KEYS
        from itacamba_reportes.inputs.cartera.ingest import CARTERA_SPEC
        from itacamba_reportes.inputs.gd20.ingest import GD20_SPEC
        from itacamba_reportes.inputs.proyeccion.ingest import resolve_proyeccion_path
        from itacamba_reportes.inputs.query.ingest import QUERY_SPEC
        from itacamba_reportes.inputs.referencias.ingest import resolve_referencias_path
        from itacamba_reportes.outputs.historial_ventas.export import export_historial_ventas, export_ventas_mensual

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fijos_dir = root / "custom_fixed_area"
            din_dir = root / "custom_daily_sap"
            rep_dir = root / "custom_bi_delivery"
            for d in (fijos_dir, din_dir, rep_dir):
                d.mkdir(parents=True, exist_ok=True)

            (fijos_dir / "REFERENCIAS.xlsx").write_bytes(b"ref")
            (fijos_dir / "PROYECCION-SEMANAL.xlsx").write_bytes(b"proy")
            (din_dir / "GD20.xlsx").write_bytes(b"gd20")
            (din_dir / "QUERY.xlsx").write_bytes(b"query")
            (din_dir / "CARTERA.xlsx").write_bytes(b"cartera")

            env_path = root / ".env"
            env_path.write_text(
                "\n".join([
                    f"PATH_IN_REFERENCIAS={fijos_dir / 'REFERENCIAS.xlsx'}",
                    f"PATH_IN_PROYECCION={fijos_dir / 'PROYECCION-SEMANAL.xlsx'}",
                    f"PATH_IN_CARTERA={din_dir}",
                    f"PATH_IN_GD20={din_dir / 'GD20.xlsx'}",
                    f"PATH_IN_QUERY={din_dir / 'QUERY.xlsx'}",
                    f"PATH_HISTORIAL_VENTAS={fijos_dir / 'HISTORIAL VENTAS.xlsx'}",
                    f"PATH_OUT_VENTAS={rep_dir / 'VENTAS.xlsx'}",
                    f"PATH_OUT_DESPACHO_MES={rep_dir / 'DESPACHO_MES.xlsx'}",
                ]),
                encoding="utf-8",
            )
            env_clean = {
                k: v for k, v in os.environ.items()
                if k not in (*SEPARATED_ROUTE_KEYS, "PATH_INSUMOS_FIJOS", "PATH_INSUMOS_DINAMICOS", "PATH_REPORTES_SALIDA", "DATA_PATH", "EXPORT_PATH")
            }
            try:
                with patch.dict(os.environ, env_clean, clear=True):
                    EnvConfig.sync_from_env_file(env_path)
                    self.assertEqual(resolve_referencias_path(), fijos_dir / "REFERENCIAS.xlsx")
                    self.assertEqual(resolve_proyeccion_path(), fijos_dir / "PROYECCION-SEMANAL.xlsx")
                    self.assertEqual(FastExcelReader(GD20_SPEC, EnvConfig.require_gd20_path()).resolve_path(), din_dir / "GD20.xlsx")
                    self.assertEqual(FastExcelReader(QUERY_SPEC, EnvConfig.require_query_path()).resolve_path(), din_dir / "QUERY.xlsx")
                    self.assertEqual(FastExcelReader(CARTERA_SPEC, EnvConfig.require_cartera_path()).resolve_path(), din_dir / "CARTERA.xlsx")
                    self.assertEqual(EnvConfig.resolve_sap_gd20_target(), (din_dir, "GD20.xlsx"))
                    self.assertEqual(EnvConfig.resolve_sap_query_target(), (din_dir, "QUERY.xlsx"))

                    df_dummy = pd.DataFrame([{"col": 1}])
                    out_v = export_ventas_mensual(df_ventas=df_dummy, df_despachos=df_dummy)
                    self.assertEqual(out_v, rep_dir / "VENTAS.xlsx")
                    self.assertTrue(out_v.exists())

                    out_hist = export_historial_ventas(df_ventas=df_dummy, df_despachos=df_dummy)
                    self.assertEqual(out_hist, fijos_dir / "HISTORIAL VENTAS.xlsx")
                    self.assertTrue(out_hist.exists())
            finally:
                EnvConfig.sync_from_env_file()

    def test_bridge_segmented_routes_save_seed_and_validation(self):
        from itacamba_reportes.ui.bridge import BotBridge
        from itacamba_reportes.core.settings import EnvConfig, SEPARATED_ROUTE_KEYS

        bridge = BotBridge()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fijos_dir = root / "fijos_seg"
            din_dir = root / "din_seg"
            rep_dir = root / "rep_seg"
            for d in (fijos_dir, din_dir, rep_dir):
                d.mkdir(parents=True, exist_ok=True)
            (fijos_dir / "REFERENCIAS.xlsx").write_bytes(b"ok")
            (fijos_dir / "PROYECCION-SEMANAL.xlsx").write_bytes(b"ok")
            sap_exe = root / "saplogon.exe"
            sap_exe.write_bytes(b"exe")

            env_file = root / ".env"
            env_file.write_text("SAP_AMBIENT=PRD\n", encoding="utf-8")

            env_clean = {
                k: v for k, v in os.environ.items()
                if k not in (*SEPARATED_ROUTE_KEYS, "PATH_INSUMOS_FIJOS", "PATH_INSUMOS_DINAMICOS", "PATH_REPORTES_SALIDA", "DATA_PATH", "EXPORT_PATH")
            }
            try:
                with patch.dict(os.environ, env_clean, clear=True), \
                     patch("itacamba_reportes.ui.bridge.ENV_FILE_PATH", env_file), \
                     patch("itacamba_reportes.core.db.connection.set_engine"):
                    # 1. _read_env_file expone las 8 rutas separadas aunque aun no esten escritas en .env
                    items = bridge._read_env_file()
                    keys = [it["clave"] for it in items]
                    for expected_key in SEPARATED_ROUTE_KEYS:
                        self.assertIn(expected_key, keys)

                    # 2. Guardar variables separadas desde UI y verificar resumen de rutas
                    vars_payload = [
                        {"clave": "SAP_LOGON_PATH", "valor": str(sap_exe), "categoria": "sap", "activa": True},
                        {"clave": "SAP_AMBIENT", "valor": "PRD", "categoria": "sap", "activa": True},
                        {"clave": "SAP_USER", "valor": "bot", "categoria": "sap", "activa": True},
                        {"clave": "SAP_PASSWORD", "valor": "secret", "categoria": "sap", "activa": True},
                        {"clave": "DATABASE_URL", "valor": "mssql+pyodbc://sa:x@localhost/db", "categoria": "db", "activa": True},
                        {"clave": "PATH_IN_REFERENCIAS", "valor": str(fijos_dir / "REFERENCIAS.xlsx"), "categoria": "rutas", "activa": True},
                        {"clave": "PATH_IN_PROYECCION", "valor": str(fijos_dir / "PROYECCION-SEMANAL.xlsx"), "categoria": "rutas", "activa": True},
                        {"clave": "PATH_IN_CARTERA", "valor": str(din_dir), "categoria": "rutas", "activa": True},
                        {"clave": "PATH_IN_GD20", "valor": str(din_dir / "GD20.xlsx"), "categoria": "rutas", "activa": True},
                        {"clave": "PATH_IN_QUERY", "valor": str(din_dir / "QUERY.xlsx"), "categoria": "rutas", "activa": True},
                        {"clave": "PATH_HISTORIAL_VENTAS", "valor": str(fijos_dir / "HISTORIAL VENTAS.xlsx"), "categoria": "rutas", "activa": True},
                        {"clave": "PATH_OUT_VENTAS", "valor": str(rep_dir / "VENTAS.xlsx"), "categoria": "rutas", "activa": True},
                        {"clave": "PATH_OUT_DESPACHO_MES", "valor": str(rep_dir / "DESPACHO_MES.xlsx"), "categoria": "rutas", "activa": True},
                    ]
                    save_res = bridge.save_env_variables(json.dumps(vars_payload))
                    self.assertEqual(save_res["status"], "ok")

                    with patch.object(bridge, "test_sql_connection", return_value={"ok": True, "message": "SQL OK"}), \
                         patch.object(bridge, "test_sap_logon", return_value={"ok": True, "message": "SAP OK"}):
                        val_res = bridge.validate_web_configuration(profile_json=json.dumps({
                            "id": "diaria",
                            "nombre": "Diaria",
                            "fechaDesde": "2026-11-01",
                            "fechaHasta": "2026-11-26",
                        }))

                    self.assertTrue(val_res["ok"], val_res["checks"])
                    self.assertEqual(len(val_res["routes_summary"]), 8)
                    seg_check = next(c for c in val_res["checks"] if c["id"] == "routes_segmentation")
                    self.assertEqual(seg_check["status"], "ok")

                    # 3. Colision entre rutas de salida debe reportar error
                    vars_payload[-1]["valor"] = str(rep_dir / "VENTAS.xlsx")
                    bridge.save_env_variables(json.dumps(vars_payload))
                    with patch.object(bridge, "test_sql_connection", return_value={"ok": True, "message": "SQL OK"}), \
                         patch.object(bridge, "test_sap_logon", return_value={"ok": True, "message": "SAP OK"}):
                        coll_res = bridge.validate_web_configuration(profile_json=json.dumps({
                            "id": "diaria",
                            "nombre": "Diaria",
                            "fechaDesde": "2026-11-01",
                            "fechaHasta": "2026-11-26",
                        }))
                    self.assertFalse(coll_res["ok"])
                    self.assertTrue(any(c["id"] == "routes_collision" and c["status"] == "error" for c in coll_res["checks"]))
            finally:
                EnvConfig.reload()

    def test_blank_profiles_and_monthly_day1_schedule_lifecycle(self):
        from itacamba_reportes.ui.bridge import BotBridge

        bridge = BotBridge()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_profiles = root / "missing_profiles.json"
            with patch("itacamba_reportes.ui.bridge.PROFILES_PATH", missing_profiles):
                self.assertEqual(bridge.get_execution_profiles(), [])

            # Schedule de 30 dias incluyendo dia 1 con mes_actual (hasta ayer) y descargarSap activo
            perfil = {
                "id": "mensual_real",
                "nombre": "Rutina Mensual 30 Ciclos",
                "frecuencia": "diaria",
                "horaFija": "06:00",
                "mesEjecucion": "2027-01",
                "descargarSap": True,
            }
            asignaciones = {
                f"2027-01-{day:02d}": {"tipo": "mes_actual", "incluirDia": False, "hora": "06:00"}
                for day in range(1, 31)
            }
            cal = {"id": "mensual_real", "mes": "2027-01", "asignaciones": asignaciones}

            with patch.object(bridge, "_activate_schedule_jobs", return_value={"status": "started", "total": 30}) as mock_act:
                res = bridge.start_profile_schedule(perfil, cal)
            self.assertEqual(res["status"], "started")
            jobs_arg = mock_act.call_args[0][0]
            self.assertEqual(len(jobs_arg), 30)
            self.assertEqual(jobs_arg[0]["fecha"], "2027-01-01")
            self.assertEqual(jobs_arg[0]["params"]["fechaDesde"], "2026-12-01")
            self.assertTrue(jobs_arg[0]["params"]["descargarSap"])

            # Al detener programacion mientras una corrida esta en curso, tambien solicita parada cooperativa
            bridge._scheduler_active = True
            bridge._is_running = True
            bridge._stop_requested = False
            stop_res = bridge.stop_schedule()
            self.assertEqual(stop_res["status"], "ok")
            self.assertFalse(stop_res["active"])
            self.assertTrue(bridge._stop_requested)
            bridge._is_running = False
            bridge._stop_requested = False

    def test_cached_file_change_detection_and_cartera_dynamic_path(self):
        from unittest.mock import MagicMock
        from itacamba_reportes.core import state
        from itacamba_reportes.core.settings import EnvConfig
        import itacamba_reportes.inputs.cartera.pipeline as cartera_pl
        import itacamba_reportes.inputs.gd20.pipeline as gd20_pl
        import itacamba_reportes.inputs.proyeccion.pipeline as proy_pl
        import itacamba_reportes.inputs.query.pipeline as query_pl
        import itacamba_reportes.inputs.referencias.pipeline as ref_pl

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fijos_dir = root / "fijos"
            din_dir = root / "dinamicos"
            data_legacy = root / "legacy"
            fijos_dir.mkdir()
            din_dir.mkdir()
            data_legacy.mkdir()

            (fijos_dir / "REFERENCIAS.xlsx").write_bytes(b"ref_v1")
            (fijos_dir / "PROYECCION-SEMANAL.xlsx").write_bytes(b"proy_v1")
            (din_dir / "CARTERA.xlsx").write_bytes(b"cart_v1")
            (din_dir / "QUERY.xlsx").write_bytes(b"qry_v1")
            (din_dir / "GD20.xlsx").write_bytes(b"gd20_v1")

            state_file = root / "state.json"
            mock_conn = MagicMock()
            mock_conn.execute.return_value.scalar.return_value = 10
            mock_eng = MagicMock()
            mock_eng.connect.return_value.__enter__.return_value = mock_conn

            from contextlib import ExitStack
            with ExitStack() as stack:
                for ctx in (
                    patch.object(state, "STATE_PATH", state_file),
                    patch.object(EnvConfig, "FIXED_INPUTS_PATH", fijos_dir),
                    patch.object(EnvConfig, "DYNAMIC_INPUTS_PATH", din_dir),
                    patch.object(EnvConfig, "IN_CARTERA_PATH", None),
                    patch.object(EnvConfig, "IN_REFERENCIAS_PATH", None),
                    patch.object(EnvConfig, "IN_PROYECCION_PATH", None),
                    patch.object(EnvConfig, "IN_QUERY_PATH", None),
                    patch.object(EnvConfig, "IN_GD20_PATH", None),
                    patch.object(cartera_pl, "engine", mock_eng),
                    patch.object(ref_pl, "engine", mock_eng),
                    patch.object(proy_pl, "engine", mock_eng),
                    patch.object(query_pl, "engine", mock_eng),
                    patch.object(gd20_pl, "engine", mock_eng),
                    patch.object(cartera_pl, "record_execution"),
                    patch.object(ref_pl, "record_execution"),
                    patch.object(proy_pl, "record_execution"),
                    patch.object(query_pl, "record_execution"),
                    patch.object(gd20_pl, "record_execution"),
                    patch("itacamba_reportes.core.audit.tracker.record_execution"),
                ):
                    stack.enter_context(ctx)

                # 1. CARTERA usa DYNAMIC_INPUTS_PATH y omite segunda pasada si no cambio
                with patch.object(cartera_pl, "ingest_cartera", return_value=10) as m_ing_c, \
                     patch.object(cartera_pl, "transform_cartera", return_value=10) as m_trn_c:
                    cartera_pl.run_pipeline()
                    cartera_pl.run_pipeline()
                    self.assertEqual(m_ing_c.call_count, 1)
                    self.assertEqual(m_trn_c.call_count, 1)

                # 2. REFERENCIAS y PROYECCION omiten re-ingesta si el archivo no cambio
                with patch.object(ref_pl, "ingest_referencias", return_value={"int_ref_material": 5}) as m_ing_r:
                    ref_pl.run_pipeline()
                    ref_pl.run_pipeline()
                    self.assertEqual(m_ing_r.call_count, 1)

                with patch.object(proy_pl, "ingest_proyeccion", return_value=8) as m_ing_p:
                    proy_pl.run_pipeline()
                    proy_pl.run_pipeline()
                    self.assertEqual(m_ing_p.call_count, 1)

                # 3. QUERY y GD20 omiten lectura Excel si no cambio, pero SIEMPRE ejecutan transformacion SQL
                with patch.object(query_pl, "ingest_query", return_value=20) as m_ing_q, \
                     patch.object(query_pl, "transform_query", return_value=15) as m_trn_q:
                    query_pl.run_pipeline(corte_fecha="2026-11-26")
                    query_pl.run_pipeline(corte_fecha="2026-11-27")
                    self.assertEqual(m_ing_q.call_count, 1)
                    self.assertEqual(m_trn_q.call_count, 2)

                with patch.object(gd20_pl, "ingest_gd20", return_value=30) as m_ing_g, \
                     patch.object(gd20_pl, "transform_gd20", return_value=25) as m_trn_g:
                    gd20_pl.run_pipeline(corte_fecha="2026-11-26")
                    gd20_pl.run_pipeline(corte_fecha="2026-11-27")
                    self.assertEqual(m_ing_g.call_count, 1)
                    self.assertEqual(m_trn_g.call_count, 2)

                # Al cambiar GD20.xlsx (nueva descarga SAP), vuelve a ingestar
                (din_dir / "GD20.xlsx").write_bytes(b"gd20_v2_updated_by_sap")
                with patch.object(gd20_pl, "ingest_gd20", return_value=32) as m_ing_g2, \
                     patch.object(gd20_pl, "transform_gd20", return_value=27):
                    gd20_pl.run_pipeline(corte_fecha="2026-11-28")
                    self.assertEqual(m_ing_g2.call_count, 1)

    def test_exports_no_timestamp_and_atomic_replace(self):
        import openpyxl
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import StaticPool
        import itacamba_reportes.core.db.connection as conn_mod
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.settings import EnvConfig
        import itacamba_reportes.outputs.ventas_bi.export as v_exp
        import itacamba_reportes.outputs.despacho_bi.export as d_exp
        import itacamba_reportes.outputs.despacho_mes.export as m_exp
        from itacamba_reportes.outputs.historial_ventas.export import export_ventas_mensual

        mem_eng = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)

        try:
            with mem_eng.begin() as conn:
                conn.execute(text("INSERT INTO int_ventas_bi (ejercicio, documento_comercial, numero_documento, material, anio, mes) VALUES (2026, 1, 1, 1, 2026, 11)"))
                conn.execute(text("INSERT INTO int_despacho_bi (nro_pedido, cod_destinatario, codigo_cliente, dia, mes, anio) VALUES (1, 1, 1, 15, 11, 2026)"))
                conn.execute(text("INSERT INTO int_despacho_mes (dia, codigo_cliente, despacho_t, rf, rf_ajustado_im, proyeccion) VALUES (15, 1, 10.0, 5.0, 5.0, 10.0)"))

            with tempfile.TemporaryDirectory() as tmp:
                rep_dir = Path(tmp) / "reports"
                rep_dir.mkdir()
                with patch.object(EnvConfig, "OUT_VENTAS_PATH", rep_dir / "VENTAS.xlsx"), \
                     patch.object(EnvConfig, "OUT_DESPACHO_MES_PATH", rep_dir / "DESPACHO_MES.xlsx"), \
                     patch.object(v_exp, "engine", mem_eng), \
                     patch.object(d_exp, "engine", mem_eng), \
                     patch.object(m_exp, "engine", mem_eng):
                    p_v = export_ventas_mensual()
                    p_m = m_exp.export_despacho_mes(corte_fecha="2026-11-27")
                    # Segunda corrida debe sobrescribir exactamente los mismos nombres sin marca de fecha
                    p_v2 = export_ventas_mensual()

                    self.assertEqual(p_v.name, "VENTAS.xlsx")
                    self.assertEqual(p_v2, p_v)
                    self.assertEqual(p_m.name, "DESPACHO_MES.xlsx")
                    self.assertEqual(sorted(f.name for f in rep_dir.iterdir()), ["DESPACHO_MES.xlsx", "VENTAS.xlsx"])
                    wb = openpyxl.load_workbook(p_v)
                    try:
                        self.assertEqual(wb.sheetnames, ["VENTAS", "DESPACHOS"])
                    finally:
                        wb.close()
                    wb_m = openpyxl.load_workbook(p_m)
                    try:
                        self.assertEqual(wb_m.sheetnames, ["DESPACHO_MES"])
                    finally:
                        wb_m.close()
        finally:
            conn_mod.set_engine(orig_eng)

    def test_scd2_multi_line_document_no_collision_and_atomic_tx(self):
        from sqlalchemy import create_engine, text
        import itacamba_reportes.core.db.connection as conn_mod
        import itacamba_reportes.core.db.schema  # noqa: F401
        from itacamba_reportes.core.db.base import Base
        import itacamba_reportes.outputs.ventas_bi.transform as v_tr

        mem_eng = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)

        try:
            with mem_eng.begin() as conn:
                conn.execute(text("""
                    INSERT INTO int_gd20 (ejercicio, periodo_contable, anio, mes, documento_comercial, numero_documento, material, numero_cuenta, destinatario, cantidad)
                    VALUES
                        (2026, 11, 2026, 11, 1001, 5001, 20001, 33111010, 7001, -10.0),
                        (2026, 11, 2026, 11, 1001, 5001, 20001, 33111020, 7001, -2.0)
                """))

            with patch.object(v_tr, "engine", mem_eng):
                inserted = v_tr.transform_ventas_bi_month()
                self.assertEqual(inserted, 2)

                with mem_eng.begin() as conn:
                    conn.execute(text("UPDATE int_gd20 SET cantidad = -12.0 WHERE numero_cuenta = 33111010"))

                # Atomicidad ante fallo de insercion: si falla _insert_ventas_bi_sql, NO se pierden las filas previas
                with patch.object(v_tr, "_insert_ventas_bi_sql", side_effect=RuntimeError("Fallo simulado VPN")):
                    with self.assertRaises(RuntimeError):
                        v_tr.transform_ventas_bi_month()
                with mem_eng.connect() as conn:
                    live_before = conn.execute(text("SELECT COUNT(*) FROM int_ventas_bi")).scalar()
                    self.assertEqual(live_before, 2)

                updated = v_tr.transform_ventas_bi_month()
                self.assertEqual(updated, 2)

            with mem_eng.connect() as conn:
                active_rows = conn.execute(text(
                    "SELECT numero_cuenta, cantidad FROM int_ventas_bi ORDER BY numero_cuenta"
                )).fetchall()
                self.assertEqual(len(active_rows), 2)
                self.assertEqual((active_rows[0][0], float(active_rows[0][1])), (33111010, -12.0))
                self.assertEqual((active_rows[1][0], float(active_rows[1][1])), (33111020, -2.0))
        finally:
            conn_mod.set_engine(orig_eng)

    def test_coerce_numeric_warns_and_sync_table_indexes(self):
        import logging
        from sqlalchemy import create_engine, inspect
        from itacamba_reportes.core.db.base import Base
        import itacamba_reportes.core.db.connection as conn_mod
        from itacamba_reportes.core.db.schema import sync_table_indexes
        from itacamba_reportes.core.io.reader import coerce_numeric_series

        s = pd.Series(["10.5", "#", "", "1.250,50", "texto_malo"])
        with self.assertLogs("itacamba_reportes.core.io.reader", level=logging.WARNING) as cm:
            out = coerce_numeric_series(s, "cantidad", context="gd20", fill_zero=True)
        self.assertEqual(float(out.iloc[0]), 10.5)
        self.assertEqual(float(out.iloc[1]), 0.0)
        self.assertEqual(float(out.iloc[3]), 0.0)
        self.assertIn("2 valor(es) no numérico(s)", "\n".join(cm.output))

        mem_eng = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            with mem_eng.begin() as conn:
                conn.exec_driver_sql("DROP INDEX IF EXISTS ix_int_ventas_bi_anio_mes")
                conn.exec_driver_sql("DROP INDEX IF EXISTS ix_int_despacho_bi_fecha_salida")
            sync_table_indexes()
            insp = inspect(mem_eng)
            v_idx = {ix["name"] for ix in insp.get_indexes("int_ventas_bi")}
            d_idx = {ix["name"] for ix in insp.get_indexes("int_despacho_bi")}
            self.assertIn("ix_int_ventas_bi_anio_mes", v_idx)
            self.assertIn("ix_int_despacho_bi_fecha_salida", d_idx)
        finally:
            conn_mod.set_engine(orig_eng)

    def test_bridge_obsolete_env_classification_and_cleanup(self):
        from itacamba_reportes.ui.bridge import BotBridge
        from itacamba_reportes.core.settings import EnvConfig

        bridge = BotBridge()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_file = root / ".env"
            env_file.write_text(
                "\n".join([
                    "SAP_AMBIENT=PRD",
                    "SAP_USER=bot_sap",
                    "MAIL_HOST=smtp.office365.com",
                    "MAIL_PASSWORD=old_mail_pwd",
                    "CLICK_CONFIDENCE=0.8",
                    "CLICK_TIMEOUT=10",
                    "SAP_PROCESS=saplogon.exe",
                    "SAP_WINDOW_TITLE=SAP Logon 770",
                    "DATA_PATH=C:\\legacy\\data",
                    "EXPORT_PATH=C:\\legacy\\exports",
                    f"PATH_INSUMOS_FIJOS={root}",
                ]),
                encoding="utf-8",
            )
            try:
                with patch("itacamba_reportes.ui.bridge.ENV_FILE_PATH", env_file), \
                     patch("itacamba_reportes.core.db.connection.set_engine"):
                    items = bridge._read_env_file()
                    obs = [it["clave"] for it in items if it["categoria"] == "obsoletas"]
                    self.assertEqual(
                        set(obs),
                        {"MAIL_HOST", "MAIL_PASSWORD", "CLICK_CONFIDENCE", "CLICK_TIMEOUT", "SAP_PROCESS", "SAP_WINDOW_TITLE", "DATA_PATH", "EXPORT_PATH"},
                    )

                    clean_res = bridge.clean_obsolete_env_variables()
                    self.assertEqual(clean_res["status"], "ok")
                    self.assertEqual(clean_res["removed"], 8)

                    saved_txt = env_file.read_text(encoding="utf-8")
                    self.assertIn("SAP_AMBIENT=PRD", saved_txt)
                    self.assertIn("SAP_USER=bot_sap", saved_txt)
                    self.assertNotIn("CLICK_CONFIDENCE", saved_txt)
                    self.assertNotIn("MAIL_HOST", saved_txt)
                    self.assertNotIn("DATA_PATH", saved_txt)
                    self.assertNotIn("EXPORT_PATH", saved_txt)
            finally:
                EnvConfig.sync_from_env_file()

    def test_bulk_insert_mssql_fast_executemany_direct(self):
        from unittest.mock import MagicMock
        import numpy as np
        from itacamba_reportes.core.db.bulk import bulk_insert_df
        from itacamba_reportes.inputs.query.models import QueryStgModel

        captured = {}
        fake_cursor = MagicMock()
        fake_cursor.fast_executemany = False
        fake_cursor.executemany.side_effect = lambda sql, params: captured.update({"sql": sql, "params": params, "fast": fake_cursor.fast_executemany})
        fake_driver = MagicMock()
        fake_driver.cursor.return_value = fake_cursor
        fake_raw = MagicMock()
        fake_raw.driver_connection = fake_driver
        fake_conn = MagicMock()
        fake_conn.connection = fake_raw
        fake_eng = MagicMock()
        fake_eng.dialect.name = "mssql"
        fake_conn.engine = fake_eng

        df = pd.DataFrame({
            "nro_pedido": [101, 102],
            "material": ["CEMENTO", "CLINKER"],
            "cantidad_ton": [10.5, np.nan],
            "fecha_salida": [pd.Timestamp("2026-11-27"), pd.NaT],
        })
        rows = bulk_insert_df(QueryStgModel, df, truncate_first=False, engine=fake_eng, conn=fake_conn)
        self.assertEqual(rows, 2)
        self.assertTrue(captured["fast"])
        self.assertIn("INSERT INTO [stg_query]", captured["sql"])
        self.assertIsNone(captured["params"][1][2])
        self.assertIsNone(captured["params"][1][3])
        fake_cursor.close.assert_called_once()

    def test_webhook_mail_service_and_bridge_notifications(self):
        from itacamba_reportes.core.notifications.webhook_mail import (
            WebhookMailService,
            classify_alert_category,
            notify_error_alert_from_env,
        )
        from itacamba_reportes.ui.bridge import BotBridge
        from itacamba_reportes.core.settings import EnvConfig

        sent_reqs = []

        class _Resp:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def _fake_urlopen(req, timeout=30):
            sent_reqs.append({
                "url": req.full_url,
                "headers": dict(req.header_items()),
                "body": json.loads(req.data.decode("utf-8")),
                "timeout": timeout,
            })
            return _Resp()

        cat_auth, act_auth = classify_alert_category("[AUTH_SAP] Contraseña SAP vencida")
        self.assertIn("SAP", cat_auth)
        self.assertIn("SAP_PASSWORD", act_auth)

        cat_dir, _ = classify_alert_category("[WinError 5] Acceso denegado: 'C:\\Users\\joseg_iog5jdg'")
        self.assertIn("OneDrive", cat_dir)

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "\n".join([
                    "MAIL_WEBHOOK_URL=https://example.powerplatform.com/webhook",
                    "MAIL_WEBHOOK_KEY=secret_key_123",
                    "MAIL_SOPORTE=soporte@itacamba.com, ti@conecta.com.bo",
                    "MAIL_COPIA_SOPORTE=copia@conecta.com.bo",
                    "MAIL_ALERT_ON_ERROR=yes",
                    "MAIL_HOST=smtp.office365.com",
                ]),
                encoding="utf-8",
            )
            try:
                bridge = BotBridge()
                with patch("itacamba_reportes.ui.bridge.ENV_FILE_PATH", env_file), \
                     patch("urllib.request.urlopen", side_effect=_fake_urlopen):
                    items = bridge._read_env_file()
                    cat_map = {it["clave"]: it["categoria"] for it in items}
                    self.assertEqual(cat_map["MAIL_WEBHOOK_URL"], "notificaciones")
                    self.assertEqual(cat_map["MAIL_SOPORTE"], "notificaciones")
                    self.assertEqual(cat_map["MAIL_HOST"], "obsoletas")

                    res_test = bridge.test_mail_webhook()
                    self.assertTrue(res_test["ok"], res_test)

                    res_alert = notify_error_alert_from_env(
                        stage="Paso 1: SAP",
                        error_message="[AUTH_SAP] Usuario bloqueado",
                        profile_name="Diaria",
                    )
                    self.assertTrue(res_alert["sent"])

                self.assertEqual(len(sent_reqs), 2)
                self.assertEqual(sent_reqs[0]["body"]["destinatarios"], "soporte@itacamba.com;ti@conecta.com.bo")
                self.assertEqual(sent_reqs[0]["body"]["copia"], "copia@conecta.com.bo")
                headers_lower = {k.lower(): v for k, v in sent_reqs[0]["headers"].items()}
                self.assertEqual(headers_lower.get("x-api-key"), "secret_key_123")
                self.assertIn("[ALERTA BOT REPORTES]", sent_reqs[1]["body"]["asunto"])
                self.assertIn("Usuario bloqueado", sent_reqs[1]["body"]["cuerpo_html"])
            finally:
                EnvConfig.sync_from_env_file()

    def test_referencias_atomic_replace_and_validation_on_file_update(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import StaticPool
        import itacamba_reportes.core.db.connection as conn_mod
        import itacamba_reportes.core.state as state_mod
        import itacamba_reportes.inputs.referencias.ingest as ref_ing
        import itacamba_reportes.inputs.referencias.pipeline as ref_pl
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.settings import EnvConfig

        mem_eng = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)

        def _write_ref_book(path: Path, material_code: int, bad_material_sheet: bool = False) -> None:
            with pd.ExcelWriter(path, engine="openpyxl") as writer:
                pd.DataFrame([{"DESCRIPCION SAP": "ALM1", "CANAL": "C1", "SEGMENTO": "S1"}]).to_excel(writer, sheet_name="Almacen", index=False)
                pd.DataFrame([{"CENTRO": "C001", "NOMBRE": "Planta", "CODIGO SAP CLIENTE": 10, "TIPO": "P"}]).to_excel(writer, sheet_name="Centros", index=False)
                if bad_material_sheet:
                    pd.DataFrame([{"COL_INCORRECTA": 1}]).to_excel(writer, sheet_name="Material", index=False)
                else:
                    pd.DataFrame([{"CODIGO": material_code, "DESCRIPCION": f"Cemento {material_code}"}]).to_excel(writer, sheet_name="Material", index=False)
                pd.DataFrame([{"VENDEDOR SAP": "V1", "VENDEDOR": "Juan", "VENDEDOR OK": "Juan", "GRUPO VENDEDORES": "G1", "EQUIPO": "E1", "GERENCIA": "SCZ"}]).to_excel(writer, sheet_name="Equipo", index=False)
                pd.DataFrame([{"LOCALIDAD DESPACHO": "LD1", "LOCALIDAD IM": "SCZ"}]).to_excel(writer, sheet_name="Localidades", index=False)
                pd.DataFrame([{"DIA": 1, "SEMANA": "S1"}]).to_excel(writer, sheet_name="Semanas", index=False)
                pd.DataFrame([{"CODIGO RUTA": "R1", "RUTA": "Ruta 1", "DEPARTAMENTO": "SCZ", "LOCALIDAD": "Cotoca"}]).to_excel(writer, sheet_name="Rutas", index=False)

        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                fijos = root / "fijos"
                fijos.mkdir()
                ref_file = fijos / "REFERENCIAS.xlsx"
                _write_ref_book(ref_file, material_code=1001)

                state_file = root / "state.json"
                with patch.object(state_mod, "STATE_PATH", state_file), \
                     patch.object(EnvConfig, "FIXED_INPUTS_PATH", fijos), \
                     patch.object(EnvConfig, "IN_REFERENCIAS_PATH", None), \
                     patch.object(ref_pl, "engine", mem_eng), \
                     patch("itacamba_reportes.core.audit.tracker.record_execution"):
                    # 1. Carga inicial
                    res1 = ref_pl.run_pipeline()
                    self.assertEqual(res1["int_ref_material"], 1)

                    # 2. Segunda corrida sin cambios usa cache (todas las 7 tablas existen con filas)
                    res2 = ref_pl.run_pipeline()
                    self.assertEqual(res2["int_ref_material"], 1)

                    # 3. Modificacion con hoja corrupta: debe fallar SIN truncar ni borrar lo que ya existia en BD
                    _write_ref_book(ref_file, material_code=1001, bad_material_sheet=True)
                    with self.assertRaises(Exception):
                        ref_pl.run_pipeline()
                    with mem_eng.connect() as conn:
                        code_before = conn.execute(text("SELECT codigo FROM int_ref_material")).scalar()
                        alm_before = conn.execute(text("SELECT COUNT(*) FROM int_ref_almacen")).scalar()
                    self.assertEqual(code_before, 1001)
                    self.assertEqual(alm_before, 1)

                    # 4. Modificacion valida del archivo fijo: reemplaza atomicamente los datos nuevos en BD
                    _write_ref_book(ref_file, material_code=2002, bad_material_sheet=False)
                    res3 = ref_pl.run_pipeline()
                    self.assertEqual(res3["int_ref_material"], 1)
                    with mem_eng.connect() as conn:
                        code_after = conn.execute(text("SELECT codigo FROM int_ref_material")).scalar()
                    self.assertEqual(code_after, 2002)
        finally:
            conn_mod.set_engine(orig_eng)

    def test_sap_expired_password_modal_raises_auth_alert(self):
        from itacamba_reportes.sap.actions.login_action import execute_login
        from itacamba_reportes.sap.exceptions import SapLoginError

        mgr = MagicMock()
        mgr.element_exists.return_value = True
        wnd1 = MagicMock()
        wnd1.Name = "wnd[1]"
        wnd1.Text = "Modificar clave de acceso"
        mgr.session.ActiveWindow = wnd1

        with self.assertRaises(SapLoginError) as ctx:
            execute_login(mgr, user="CRPACOM09", password="old_password")
        self.assertIn("[AUTH_SAP]", str(ctx.exception))

    def test_cartera_xls_formats_and_cli_run_all_force(self):
        from itacamba_reportes.core.io.reader import FastExcelReader, find_matching_excel_files
        from itacamba_reportes.inputs.cartera.ingest import CARTERA_SPEC
        from itacamba_reportes import cli

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Archivo .xls (contenido OOXML guardado como CARTERA.xls)
            cartera_xls = root / "CARTERA.xls"
            tmp_xlsx = root / "_tmp.xlsx"
            with pd.ExcelWriter(tmp_xlsx, engine="openpyxl") as writer:
                pad = pd.DataFrame([[""] * 5] * 6)
                pad.to_excel(writer, sheet_name="Q_VCBO_ZSDI_I03_CAD_CLIENTE_000", index=False, header=False)
                df_data = pd.DataFrame([{
                    "Cliente": 1001,
                    "Unnamed: 1": "FERRETERIA TEST",
                    "Vendedor": "JUAN",
                    "Unnamed: 32": "JUAN",
                    "Equipo": "EQ1",
                    "Unnamed: 30": "EQ1",
                    "Región": "SCZ",
                    "Unnamed: 8": "SANTA CRUZ",
                }])
                df_data.to_excel(writer, sheet_name="Q_VCBO_ZSDI_I03_CAD_CLIENTE_000", index=False, startrow=6)
            cartera_xls.write_bytes(tmp_xlsx.read_bytes())
            tmp_xlsx.unlink()

            resolved = FastExcelReader(CARTERA_SPEC, root).resolve_path()
            self.assertEqual(resolved, cartera_xls)
            df_read = FastExcelReader(CARTERA_SPEC, root).read_raw()
            self.assertEqual(len(df_read), 1)
            self.assertEqual(int(df_read.iloc[0]["cliente"]), 1001)

            # 2. Archivo .xls en formato SpreadsheetML XML 2003
            xml_xls = root / "CARTERA_XML.xls"
            cartera_xls.unlink()
            xml_xls.write_text(
                """<?xml version="1.0"?>
<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">
 <Worksheet ss:Name="Q_VCBO_ZSDI_I03_CAD_CLIENTE_000">
  <Table>
   <Row ss:Index="7">
    <Cell><Data ss:Type="String">Cliente</Data></Cell>
    <Cell><Data ss:Type="String">Unnamed: 1</Data></Cell>
    <Cell><Data ss:Type="String">Unnamed: 32</Data></Cell>
    <Cell><Data ss:Type="String">Unnamed: 30</Data></Cell>
    <Cell><Data ss:Type="String">Unnamed: 8</Data></Cell>
   </Row>
   <Row>
    <Cell><Data ss:Type="Number">2002</Data></Cell>
    <Cell><Data ss:Type="String">CONSTRUCTORA XML</Data></Cell>
    <Cell><Data ss:Type="String">ANA</Data></Cell>
    <Cell><Data ss:Type="String">EQ2</Data></Cell>
    <Cell><Data ss:Type="String">LA PAZ</Data></Cell>
   </Row>
  </Table>
 </Worksheet>
</Workbook>""",
                encoding="utf-8",
            )
            df_xml = FastExcelReader(CARTERA_SPEC, root).read_raw()
            self.assertEqual(len(df_xml), 1)
            self.assertEqual(int(df_xml.iloc[0]["cliente"]), 2002)

            # 3. Preferencia por archivo mas reciente entre .xls y .xlsx
            newer_xlsx = root / "CARTERA_NUEVA.xlsx"
            newer_xlsx.write_bytes(b"placeholder")
            matches = find_matching_excel_files(root, "CARTERA*.xlsx")
            self.assertEqual(matches[0], newer_xlsx)

            # 3b. Archivo MHTML SAP .xls con colspan=2, quoted-printable y nombre de hoja CARTERA
            mhtml_xls = root / "CARTERA.xls"
            newer_xlsx.unlink()
            # Ajustar colspan segun posicion esperada de columnas Unnamed: 1, 8, 30, 32, 34, 36
            spacer_cells = "".join(f"<td>COL_{i}</td>" for i in range(9, 29))
            spacer_vals = "".join(f"<td>V_{i}</td>" for i in range(9, 29))
            mhtml_payload = (
                "MIME-Version: 1.0\r\n"
                "X-Document-Type: Worksheet\r\n"
                "Content-Type: multipart/related; boundary=\"NEXTMIME\"\r\n\r\n"
                "--NEXTMIME\r\n"
                "Content-Type: text/html; charset=\"UTF-8\"\r\n"
                "Content-Transfer-Encoding: quoted-printable\r\n\r\n"
                "<html><body><table>"
                "<tr><td>VCBO</td></tr><tr><td></td></tr><tr><td>Fec</td></tr>"
                "<tr><td></td></tr><tr><td></td></tr><tr><td></td></tr>"
                "<tr>"
                "<td colspan=3D2>Cliente</td>"
                "<td>Attribute 10</td><td>Poblaci=C3=B3n</td><td>Barrio</td><td>Attribute 7</td><td>Attribute 6</td>"
                "<td colspan=3D2>Regi=C3=B3n</td>"
                f"{spacer_cells}"
                "<td colspan=3D2>Grupo de vendedores</td>"
                "<td colspan=3D2>Representante ventas</td>"
                "<td colspan=3D2>Coordenador Ventas</td>"
                "<td colspan=3D2>Trilha</td>"
                "</tr>"
                "<tr>"
                "<td>4492</td><td>EMPRESA MHTML S.A.</td>"
                "<td>A10</td><td>SCZ</td><td>SN</td><td>A7</td><td>A6</td>"
                "<td>SC</td><td>Santa Cruz</td>"
                f"{spacer_vals}"
                "<td>4B2</td><td>Desarrolladores SCZ</td>"
                "<td>#</td><td>Carlos Ruiz</td>"
                "<td>#</td><td>Coord Test</td>"
                "<td>400</td><td>AC</td>"
                "</tr>"
                "</table></body></html>\r\n"
                "--NEXTMIME--\r\n"
            )
            mhtml_xls.write_bytes(mhtml_payload.encode("utf-8"))
            df_mhtml = FastExcelReader(CARTERA_SPEC, root).read_raw()
            self.assertEqual(len(df_mhtml), 1)
            self.assertEqual(int(df_mhtml.iloc[0]["cliente"]), 4492)
            self.assertEqual(df_mhtml.iloc[0]["nombre_cliente"], "EMPRESA MHTML S.A.")
            self.assertEqual(df_mhtml.iloc[0]["region_nombre"], "Santa Cruz")
            self.assertEqual(df_mhtml.iloc[0]["equipo"], "Desarrolladores SCZ")
            self.assertEqual(df_mhtml.iloc[0]["vendedor"], "Carlos Ruiz")
            self.assertEqual(df_mhtml.iloc[0]["coordinador"], "Coord Test")
            self.assertEqual(df_mhtml.iloc[0]["canal"], "AC")

        # 4. Verificar que run-all --force propague force=True a todas las etapas
        with patch.object(cli, "ensure_schema_current"), \
             patch.object(cli, "run_referencias") as m_ref, \
             patch.object(cli, "run_cartera") as m_cart, \
             patch.object(cli, "run_query") as m_qry, \
             patch.object(cli, "run_proyeccion") as m_proy, \
             patch.object(cli, "run_gd20") as m_gd20, \
             patch.object(cli, "run_ventas_bi"), \
             patch.object(cli, "run_despacho_bi"), \
             patch.object(cli, "run_despacho_mes"), \
             patch.object(cli, "export_all_reports_parallel"):
            rc = cli.main(["run-all", "--force"])
        self.assertEqual(rc, 0)
        m_ref.assert_called_once_with(force=True)
        m_cart.assert_called_once_with(force=True)
        m_qry.assert_called_once_with(corte_fecha=None, is_fin_de_mes=False, force=True)
        m_proy.assert_called_once_with(force=True)
        m_gd20.assert_called_once_with(is_fin_de_mes=False, corte_fecha=None, force=True)

    def test_audit_mhtml_blank_rows_download_env_and_cli_error_alerts(self):
        from itacamba_reportes.cli import main as cli_main
        from itacamba_reportes.core.settings import EnvConfig
        from itacamba_reportes.core.io.reader import ExcelSourceSpec, FastExcelReader
        from itacamba_reportes.sap.actions.download_action import execute_download_all_sap

        # 1. Filas completamente vacias o con espacios en MHTML (.xls) se descartan limpiamente
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            mhtml = (
                "MIME-Version: 1.0\r\n"
                "X-Document-Type: Worksheet\r\n"
                "Content-Type: multipart/related; boundary=\"NEXTMIME\"\r\n\r\n"
                "--NEXTMIME\r\n"
                "Content-Type: text/html; charset=\"UTF-8\"\r\n"
                "Content-Transfer-Encoding: quoted-printable\r\n\r\n"
                "<html><body><table>"
                "<tr><td>Cliente</td><td>Nombre</td><td>Div</td></tr>"
                "<tr><td>1001</td><td>CLI UNO</td><td>LP</td></tr>"
                "<tr><td></td><td>   </td><td></td></tr>"
                "<tr><td>1002</td><td>CLI DOS</td><td>SC</td></tr>"
                "</table></body></html>\r\n"
                "--NEXTMIME--\r\n"
            )
            (base / "TEST_MHTML.xls").write_bytes(mhtml.encode("utf-8"))
            spec = ExcelSourceSpec(
                name="TEST_MHTML",
                file_pattern="TEST_MHTML*.xls",
                sheet=0,
                header_row=0,
                required_columns=("Cliente", "Nombre"),
            )
            df = FastExcelReader(spec, base).read_raw()
            self.assertEqual(len(df), 2)
            self.assertEqual(list(df["Cliente"].astype(str)), ["1001", "1002"])

        # 2. execute_download_all_sap exige PATH_IN_GD20/PATH_IN_QUERY (o respaldo) sin fallar con TypeError
        fake_mgr = MagicMock()
        with patch.object(EnvConfig, "IN_GD20_PATH", None), \
             patch.object(EnvConfig, "IN_QUERY_PATH", None), \
             patch.object(EnvConfig, "DYNAMIC_INPUTS_PATH", None):
            with self.assertRaises(ValueError):
                execute_download_all_sap(fake_mgr, target_dir=None)

        # 3. Comandos CLI individuales alertan via webhook cuando fallan
        with patch("itacamba_reportes.cli.ensure_schema_current"), patch(
            "itacamba_reportes.cli.run_cartera",
            side_effect=RuntimeError("Fallo simulado CARTERA CLI"),
        ), patch(
            "itacamba_reportes.core.notifications.notify_error_alert_from_env",
            return_value={"status": "sent"},
        ) as m_alert:
            rc = cli_main(["run-cartera"])

        self.assertEqual(rc, 1)
        m_alert.assert_called_once_with(
            stage="CLI run-cartera",
            error_message="Fallo simulado CARTERA CLI",
        )

    def test_monthly_layer_auto_promotion_closure_load_historial_and_separated_paths(self):
        import openpyxl
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import StaticPool
        import itacamba_reportes.core.db.connection as conn_mod
        from itacamba_reportes.core.audit.period_control import (
            consume_historial_export_periods,
            record_daily_snapshot,
            reset_pending_historial_export,
        )
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.settings import EnvConfig
        from itacamba_reportes.cli import export_all_reports_parallel
        from itacamba_reportes.outputs.despacho_bi import transform as d_tr
        from itacamba_reportes.outputs.historial_ventas.export import (
            close_month_and_export_historial,
            load_historial_ventas_excel,
        )
        from itacamba_reportes.outputs.ventas_bi.transform import transform_ventas_bi_month

        mem_eng = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        reset_pending_historial_export()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                in_dir = root / "in"
                hist_dir = root / "hist"
                out_v_dir = root / "out_ventas"
                out_d_dir = root / "out_desp"
                for d in (in_dir, hist_dir, out_v_dir, out_d_dir):
                    d.mkdir(parents=True, exist_ok=True)

                sqlite_disp_sql = root / "disp_sqlite.sql"
                sqlite_disp_sql.write_text(
                    "DELETE FROM [int_despacho_bi] WHERE anio = /* ANIO_CORTE */ AND mes = /* MES_CORTE */;\n"
                    "INSERT INTO [int_despacho_bi] (centro_origen, cod_material, material, fecha_salida, nro_pedido, cod_destinatario, despacho_t, traslados_t, dia, mes, anio, codigo_cliente) "
                    "SELECT centro_origen, cod_material, material, fecha_salida, nro_pedido, cod_destinatario, despacho_t, traslados_t, dia, mes, anio, cod_destinatario FROM [int_query] "
                    "WHERE anio = /* ANIO_CORTE */ AND mes = /* MES_CORTE */;\n",
                    encoding="utf-8",
                )

                hist_xlsx = hist_dir / "HISTORIAL VENTAS.xlsx"
                ventas_xlsx = out_v_dir / "VENTAS.xlsx"
                dmes_xlsx = out_d_dir / "DESPACHO_MES.xlsx"

                # 1. Crear HISTORIAL VENTAS.xlsx legado de octubre 2026
                df_hist_v = pd.DataFrame([{
                    "Ejercicio": 2026,
                    "Período contable": 10,
                    "Fe.contabilización": pd.Timestamp("2026-10-15"),
                    "Documento comercial": 10001,
                    "Nº documento": 50001,
                    "Material": 3001,
                    "VOLUMEN TONELADAS": 12.5,
                    "INGRESO BRUTO": 9500.0,
                    "MES": 10,
                    "AÑO": 2026,
                    "DPTO": "SANTA CRUZ",
                }])
                df_hist_d = pd.DataFrame([{
                    "Centro Proveedor": "4B05",
                    "Día natural": pd.Timestamp("2026-10-15"),
                    "Documento venta": 80001,
                    "Material": 3001,
                    "Ds Material": "CEMENTO PORTLAND IF-40 50 KG",
                    "Despacho(t)": 10.0,
                    "Traslados (t)": 0.0,
                    "Mes": 10,
                    "Año": 2026,
                    "CODIGO CLIENTE": 9001,
                    "x": 15,
                }])
                with pd.ExcelWriter(hist_xlsx, engine="openpyxl") as writer:
                    df_hist_v.to_excel(writer, sheet_name="VENTAS", index=False)
                    df_hist_d.to_excel(writer, sheet_name="DESPACHOS", index=False)

                with patch.object(EnvConfig, "HISTORIAL_VENTAS_PATH", hist_xlsx), \
                     patch.object(EnvConfig, "OUT_VENTAS_PATH", ventas_xlsx), \
                     patch.object(EnvConfig, "OUT_DESPACHO_MES_PATH", dmes_xlsx), \
                     patch.object(d_tr, "SQL_PATH", sqlite_disp_sql):
                    # 2. Carga inicial idempotente hacia int_ventas_bi / int_despacho_bi (sin --force-closed protege CLOSED; con force_closed=True no duplica)
                    load_res_1 = load_historial_ventas_excel()
                    with self.assertRaises(RuntimeError):
                        load_historial_ventas_excel()
                    load_res_2 = load_historial_ventas_excel(force_closed=True)
                    self.assertEqual(load_res_1["periods"], ["2026-10"])
                    self.assertEqual(load_res_2["periods"], ["2026-10"])
                    with mem_eng.connect() as conn:
                        self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM int_ventas_bi")).scalar(), 1)
                        self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM int_despacho_bi")).scalar(), 1)

                    # 3. Corrida diaria noviembre 2026: acumula en int_* manteniendo 2026-10 intacto; VENTAS.xlsx solo lleva 2026-11
                    with mem_eng.begin() as conn:
                        conn.execute(text(
                            "INSERT INTO int_query (fecha_salida, dia, mes, anio, nro_pedido, centro_origen, cod_destinatario, cod_material, material, despacho_t, traslados_t) "
                            "VALUES ('2026-11-10', 10, 11, 2026, 80002, '4B05', 9002, 3001, 'CEMENTO IF-40', 22.0, 1.0)"
                        ))
                        conn.execute(text(
                            "INSERT INTO int_gd20 (ejercicio, periodo_contable, fe_contabilizacion, dia, mes, anio, documento_comercial, numero_documento, material, volumen_toneladas, ingreso_bruto, dpto) "
                            "VALUES (2026, 11, '2026-11-10', 10, 11, 2026, 10002, 50002, 3001, 22.0, 15000.0, 'GENERIC')"
                        ))
                        conn.execute(text(
                            "INSERT INTO int_despacho_mes (dia, codigo_cliente, despacho_t, rf, rf_ajustado_im, proyeccion) "
                            "VALUES (10, 9002, 22.0, 20.0, 20.0, 22.0)"
                        ))

                    d_tr.transform_despacho_bi()
                    transform_ventas_bi_month()
                    hist_mtime_before = hist_xlsx.stat().st_mtime_ns
                    export_all_reports_parallel(corte_fecha="2026-11-10")
                    hist_mtime_after = hist_xlsx.stat().st_mtime_ns

                    # En corrida diaria del mismo mes NO reescribe HISTORIAL VENTAS.xlsx
                    self.assertEqual(hist_mtime_before, hist_mtime_after)
                    self.assertTrue(ventas_xlsx.exists())
                    self.assertTrue(dmes_xlsx.exists())
                    wb_v = openpyxl.load_workbook(ventas_xlsx)
                    try:
                        self.assertEqual(wb_v.sheetnames, ["VENTAS", "DESPACHOS"])
                        # Ventana móvil (1 año atrás) incluye oct + nov 2026 = 2 filas + encabezado = 3
                        self.assertEqual(wb_v["VENTAS"].max_row, 3)
                        self.assertEqual(wb_v["DESPACHOS"].max_row, 3)
                    finally:
                        wb_v.close()

                    with mem_eng.connect() as conn:
                        self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM int_ventas_bi")).scalar(), 2)
                        self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM int_despacho_bi")).scalar(), 2)
                        self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM etl_daily_control")).scalar(), 1)

                    # 4. Cambio automatico de mes: llega diciembre 2026 -> noviembre pasa a CLOSED sin mover filas
                    with mem_eng.begin() as conn:
                        conn.execute(text("DELETE FROM int_query"))
                        conn.execute(text("DELETE FROM int_gd20"))
                        conn.execute(text(
                            "INSERT INTO int_query (fecha_salida, dia, mes, anio, nro_pedido, centro_origen, cod_destinatario, cod_material, material, despacho_t, traslados_t) "
                            "VALUES ('2026-12-03', 3, 12, 2026, 80003, '4B05', 9003, 3001, 'CEMENTO IF-40', 30.0, 0.0)"
                        ))
                        conn.execute(text(
                            "INSERT INTO int_gd20 (ejercicio, periodo_contable, fe_contabilizacion, dia, mes, anio, documento_comercial, numero_documento, material, volumen_toneladas, ingreso_bruto, dpto) "
                            "VALUES (2026, 12, '2026-12-03', 3, 12, 2026, 10003, 50003, 3001, 30.0, 21000.0, 'SANTA CRUZ')"
                        ))

                    d_tr.transform_despacho_bi()
                    transform_ventas_bi_month()
                    export_all_reports_parallel(corte_fecha="2026-12-03")

                    with mem_eng.connect() as conn:
                        self.assertEqual(
                            [(r[0], r[1]) for r in conn.execute(text("SELECT anio, mes FROM int_ventas_bi ORDER BY anio, mes")).fetchall()],
                            [(2026, 10), (2026, 11), (2026, 12)],
                        )
                        self.assertEqual(
                            [(r[0], r[1]) for r in conn.execute(text("SELECT anio, mes FROM int_despacho_bi ORDER BY anio, mes")).fetchall()],
                            [(2026, 10), (2026, 11), (2026, 12)],
                        )
                        self.assertEqual(
                            [(r[0], r[1], r[2], r[3]) for r in conn.execute(text("SELECT anio, mes, status, is_active_month FROM etl_period_control ORDER BY anio, mes")).fetchall()],
                            [(2026, 10, "CLOSED", 0), (2026, 11, "CLOSED", 0), (2026, 12, "OPEN", 1)],
                        )

                    # VENTAS.xlsx lleva la ventana móvil (oct+nov+dic 2026 = 3 filas + header); HISTORIAL no se reescribe automáticamente
                    wb_v2 = openpyxl.load_workbook(ventas_xlsx)
                    try:
                        self.assertEqual(wb_v2.sheetnames, ["VENTAS", "DESPACHOS"])
                        self.assertEqual(wb_v2["VENTAS"].max_row, 4)
                        self.assertEqual(wb_v2["DESPACHOS"].max_row, 4)
                    finally:
                        wb_v2.close()
                    self.assertEqual(hist_mtime_before, hist_xlsx.stat().st_mtime_ns)

                    # 5. Candado CLOSED: intentar reprocesar noviembre cerrado debe fallar sin alterar datos
                    with mem_eng.begin() as conn:
                        conn.execute(text("DELETE FROM int_query"))
                        conn.execute(text("DELETE FROM int_gd20"))
                        conn.execute(text(
                            "INSERT INTO int_query (fecha_salida, dia, mes, anio, nro_pedido, centro_origen, cod_destinatario, cod_material, material, despacho_t, traslados_t) "
                            "VALUES ('2026-11-15', 15, 11, 2026, 89999, '4B05', 9999, 3001, 'CEMENTO IF-40', 999.0, 0.0)"
                        ))
                        conn.execute(text(
                            "INSERT INTO int_gd20 (ejercicio, periodo_contable, fe_contabilizacion, dia, mes, anio, documento_comercial, numero_documento, material, volumen_toneladas, ingreso_bruto, dpto) "
                            "VALUES (2026, 11, '2026-11-15', 15, 11, 2026, 19999, 59999, 3001, 999.0, 999.0, 'SANTA CRUZ')"
                        ))
                    with self.assertRaises(RuntimeError):
                        transform_ventas_bi_month()
                    with self.assertRaises(RuntimeError):
                        d_tr.transform_despacho_bi()
                    with mem_eng.connect() as conn:
                        nov_vol = conn.execute(text("SELECT volumen_toneladas FROM int_ventas_bi WHERE anio = 2026 AND mes = 11")).scalar()
                        self.assertEqual(float(nov_vol), 22.0)

                    # 6. Snapshot diario idempotente por fecha de corte + cierre explicito de diciembre
                    record_daily_snapshot("2026-12-03")
                    record_daily_snapshot("2026-12-04")
                    with mem_eng.connect() as conn:
                        daily = conn.execute(text("SELECT anio, mes, ventas_rows, despacho_rows FROM etl_daily_control ORDER BY fecha_corte")).fetchall()
                        self.assertEqual(len(daily), 3)

                    close_res = close_month_and_export_historial(2026, 12)
                    self.assertTrue(close_res["consolidated"])
                    consume_historial_export_periods()
                    with mem_eng.connect() as conn:
                        self.assertEqual(
                            [(r[0], r[1], r[2]) for r in conn.execute(text("SELECT anio, mes, status FROM etl_period_control ORDER BY anio, mes")).fetchall()],
                            [(2026, 10, "CLOSED"), (2026, 11, "CLOSED"), (2026, 12, "CLOSED")],
                        )
                        self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM int_ventas_bi")).scalar(), 3)
        finally:
            reset_pending_historial_export()
            conn_mod.set_engine(orig_eng)

    def test_dynamic_minute_intervals_and_burst_runs(self):
        from datetime import datetime, timedelta
        from itacamba_reportes.ui.bridge import BotBridge

        bridge = BotBridge()

        # 1. Perfil global con intervalo dinamico en minutos (cada 10 min, max 4 corridas)
        perfil_min = {
            "id": "prueba_min",
            "nombre": "Cada 10 min (4x)",
            "frecuencia": "intervalo",
            "intervaloUnidad": "minutos",
            "intervaloMinutos": 10,
            "maxCorridas": 4,
            "horaInicioVentana": "08:00",
            "horaFinVentana": "18:00",
            "mesEjecucion": "2027-02",
            "descargarSap": True,
        }
        cal_min = {
            "id": "prueba_min",
            "mes": "2027-02",
            "asignaciones": {
                "2027-02-15": {"tipo": "mes_actual", "incluirDia": False},
            },
        }
        with patch.object(bridge, "_activate_schedule_jobs", return_value={"status": "started", "total": 4}) as mock_act:
            res = bridge.start_profile_schedule(perfil_min, cal_min)
        self.assertEqual(res["status"], "started")
        jobs_min = mock_act.call_args[0][0]
        self.assertEqual([j["hora"] for j in jobs_min], ["08:00", "08:10", "08:20", "08:30"])
        self.assertTrue(all(j["params"]["descargarSap"] for j in jobs_min))

        # 2. Reglas por tipo combinando diaria + intervalo de 20 min con limite 3x
        perfil_mix = {
            "id": "mix_min",
            "nombre": "Mix Minutos",
            "frecuencia": "diaria",
            "usarHorarioPorTipo": True,
            "horariosPorTipo": {
                "mes_actual": {"frecuencia": "diaria", "horaFija": "06:30"},
                "cierre": {
                    "frecuencia": "intervalo",
                    "intervaloUnidad": "minutos",
                    "intervaloMinutos": 20,
                    "maxCorridas": 3,
                    "horaInicioVentana": "18:00",
                    "horaFinVentana": "22:00",
                },
            },
            "mesEjecucion": "2027-02",
        }
        cal_mix = {
            "id": "mix_min",
            "mes": "2027-02",
            "asignaciones": {
                "2027-02-15": {"tipo": "mes_actual", "incluirDia": False},
                "2027-02-28": {"tipo": "cierre", "incluirDia": True},
            },
        }
        with patch.object(bridge, "_activate_schedule_jobs", return_value={"status": "started", "total": 4}) as mock_mix:
            res_mix = bridge.start_profile_schedule(perfil_mix, cal_mix)
        self.assertEqual(res_mix["status"], "started")
        jobs_mix = mock_mix.call_args[0][0]
        self.assertEqual(
            [(j["fecha"], j["hora"]) for j in jobs_mix],
            [("2027-02-15", "06:30"), ("2027-02-28", "18:00"), ("2027-02-28", "18:20"), ("2027-02-28", "18:40")],
        )

        # 3. Validaciones de rango para minutos y maxCorridas
        bad_min = dict(perfil_min, intervaloMinutos=0)
        self.assertEqual(bridge.start_profile_schedule(bad_min, cal_min)["status"], "error")
        bad_cap = dict(perfil_min, maxCorridas=501)
        self.assertEqual(bridge.start_profile_schedule(bad_cap, cal_min)["status"], "error")

        # 4. Serie rapida por minutos (start_interval_test_schedule)
        with patch.object(bridge, "_activate_schedule_jobs", return_value={"status": "started", "total": 4}) as mock_burst:
            burst_res = bridge.start_interval_test_schedule({
                "nombre": "Validacion 4 corridas",
                "intervaloMinutos": 20,
                "maxCorridas": 4,
                "retrasoInicialSegundos": 30,
                "modo": "diaria",
                "fechaDesde": "2026-12-01",
                "fechaHasta": "2026-12-03",
                "incluirHoy": False,
                "descargarSap": True,
            })
        self.assertEqual(burst_res["status"], "started")
        burst_jobs = mock_burst.call_args[0][0]
        self.assertEqual(len(burst_jobs), 4)
        for idx in range(1, 4):
            self.assertEqual(burst_jobs[idx]["run_at"] - burst_jobs[idx - 1]["run_at"], timedelta(minutes=20))
        self.assertTrue(all(j["params"]["descargarSap"] for j in burst_jobs))

        # 5. UI HTML contiene los controles dinamicos por minutos y serie de prueba
        html = (Path(__file__).resolve().parents[1] / "src" / "itacamba_reportes" / "ui" / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("start_interval_test_schedule", html)
        self.assertIn("intervaloUnidad", html)
        self.assertIn("intervaloMinutos", html)
        self.assertIn("maxCorridas", html)

        bad_burst = bridge.start_interval_test_schedule({"intervaloMinutos": 0, "maxCorridas": 4})
        self.assertEqual(bad_burst["status"], "error")

        # 6. Worker secuencial despacha corridas en el hilo sin NameError al reportar errores
        with patch.object(bridge, "start_pipeline", return_value={"status": "error", "message": "Fallo simulado"}) as m_start, \
             patch("itacamba_reportes.core.notifications.notify_error_alert_from_env") as m_mail:
            real_burst = bridge.start_interval_test_schedule({
                "nombre": "Worker Burst",
                "intervaloMinutos": 1,
                "maxCorridas": 1,
                "retrasoInicialSegundos": 0,
            })
            self.assertEqual(real_burst["status"], "started")
            if bridge._schedule_thread is not None:
                bridge._schedule_thread.join(timeout=3.0)
            self.assertEqual(m_start.call_count, 1)
            self.assertEqual(m_mail.call_count, 1)
            self.assertEqual(m_mail.call_args.kwargs.get("profile_name"), "Worker Burst")
            self.assertFalse(bridge.get_schedule_status()["active"])

    def test_hardening_logs_no_runtime_ddl_cartera_layout_and_unified_orchestrator(self):
        import logging
        from logging.handlers import TimedRotatingFileHandler
        from sqlalchemy import create_engine
        import itacamba_reportes.core.db.connection as conn_mod
        import itacamba_reportes.core.db.schema as schema_mod
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.io.reader import FastExcelReader, MissingColumnsError
        from itacamba_reportes.core.settings import EnvConfig
        from itacamba_reportes.inputs.cartera.ingest import CARTERA_SPEC
        from itacamba_reportes import cli

        # 1. Bitacora usa TimedRotatingFileHandler a medianoche y escribe en LOG_PATH aislado
        app_logger = logging.getLogger("itacamba_reportes")
        timed_handlers = [h for h in app_logger.handlers if isinstance(h, TimedRotatingFileHandler)]
        self.assertEqual(len(timed_handlers), 1)
        self.assertEqual(timed_handlers[0].when, "MIDNIGHT")
        self.assertTrue(Path(timed_handlers[0].baseFilename).is_relative_to(Path(self._test_log_tmp.name)))

        # 2. ensure_schema_current no dispara DDL ni upgrade cuando la revision esta al dia, y upgrade_db falla en voz alta
        mem_eng = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            with patch.object(schema_mod, "head_revision", return_value="0001_baseline"), \
                 patch.object(schema_mod, "current_revision", return_value="0001_baseline"), \
                 patch.object(schema_mod, "upgrade_db") as m_upg, \
                 patch.object(schema_mod, "ensure_all_tables_exist") as m_ens:
                schema_mod.ensure_schema_current()
                m_upg.assert_not_called()
                m_ens.assert_not_called()

            with patch.object(schema_mod.command, "upgrade", side_effect=RuntimeError("migracion rota")):
                with self.assertRaises(RuntimeError):
                    schema_mod.upgrade_db(reset_alembic=False)
        finally:
            conn_mod.set_engine(orig_eng)
            mem_eng.dispose()

        # 3. CARTERA falla en voz alta si SAP desplaza columnas Unnamed
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shifted_mhtml = root / "CARTERA.xls"
            spacer = "".join(f"<td>COL_{i}</td>" for i in range(9, 29))
            vals = "".join(f"<td>V_{i}</td>" for i in range(9, 29))
            payload = (
                "MIME-Version: 1.0\r\n"
                "X-Document-Type: Worksheet\r\n"
                "Content-Type: multipart/related; boundary=\"NEXTMIME\"\r\n\r\n"
                "--NEXTMIME\r\n"
                "Content-Type: text/html; charset=\"UTF-8\"\r\n\r\n"
                "<html><body><table>"
                "<tr><td>VCBO</td></tr><tr><td></td></tr><tr><td>Fec</td></tr>"
                "<tr><td></td></tr><tr><td></td></tr><tr><td></td></tr>"
                "<tr>"
                "<td colspan=2>Cliente</td>"
                "<td>COL_EXTRA_SAP</td>"
                "<td>Attribute 10</td><td>Poblacion</td><td>Barrio</td><td>Attribute 7</td><td>Attribute 6</td>"
                "<td colspan=2>Regi\u00f3n</td>"
                f"{spacer}"
                "<td colspan=2>Grupo de vendedores</td>"
                "<td colspan=2>Representante ventas</td>"
                "</tr>"
                "<tr>"
                "<td>4492</td><td>EMPRESA</td><td>EXTRA</td>"
                "<td>A10</td><td>SCZ</td><td>SN</td><td>A7</td><td>A6</td>"
                "<td>SC</td><td>Santa Cruz</td>"
                f"{vals}"
                "<td>4B2</td><td>EQ</td><td>#</td><td>VEND</td>"
                "</tr>"
                "</table></body></html>\r\n"
                "--NEXTMIME--\r\n"
            )
            shifted_mhtml.write_bytes(payload.encode("utf-8"))
            with self.assertRaises(MissingColumnsError):
                FastExcelReader(CARTERA_SPEC, root).read_raw()

        # 4. CLI run-all --con-sap delega descarga previa al orquestador unificado
        with patch.object(cli, "ensure_schema_current"), \
             patch.object(cli, "verify_db_connection_and_schema") as m_ver, \
             patch.object(cli, "download_all_sap_inputs") as m_sap, \
             patch.object(cli, "run_referencias") as m_ref, \
             patch.object(cli, "run_proyeccion") as m_proy, \
             patch.object(cli, "run_cartera") as m_cart, \
             patch.object(cli, "run_query") as m_qry, \
             patch.object(cli, "run_despacho_bi") as m_dbi, \
             patch.object(cli, "run_despacho_mes") as m_dmes, \
             patch.object(cli, "run_gd20") as m_gd20, \
             patch.object(cli, "run_ventas_bi") as m_vbi, \
             patch.object(cli, "export_all_reports_parallel") as m_exp:
            rc = cli.main(["run-all", "--con-sap", "--corte-fecha", "2026-12-03"])
        self.assertEqual(rc, 0)
        m_ver.assert_called_once()
        m_sap.assert_called_once()
        m_ref.assert_called_once()
        m_proy.assert_called_once()
        m_cart.assert_called_once()
        m_qry.assert_called_once()
        m_dbi.assert_called_once()
        m_dmes.assert_called_once()
        m_gd20.assert_called_once()
        m_vbi.assert_called_once()
        m_exp.assert_called_once()
        _ = EnvConfig

    def test_day1_despacho_mes_gd20_closure_and_null_codigo_sap(self):
        import itacamba_reportes.core.db.connection as conn_mod
        import itacamba_reportes.inputs.gd20.transform as g_tr
        import itacamba_reportes.outputs.despacho_mes.export as dm_exp
        from sqlalchemy.pool import StaticPool
        from itacamba_reportes.core.settings import EnvConfig
        from itacamba_reportes.inputs.referencias.ingest import ingest_referencias
        from itacamba_reportes.outputs.despacho_mes.transform import resolve_dia_corte

        # 1. Dia 1 sin incluir_hasta debe resolver ultimo dia del mes anterior (noviembre -> 31 para <= 31), NO 1; con incluir_hasta=True devuelve 2 (< 2)
        self.assertEqual(resolve_dia_corte(corte_fecha="2026-12-01", incluir_hasta=False, is_fin_de_mes=False), 31)
        self.assertEqual(resolve_dia_corte(corte_fecha="2026-12-01", incluir_hasta=True, is_fin_de_mes=False), 2)

        mem_eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                fijos = root / "fijos"
                out_dir = root / "reports"
                fijos.mkdir()
                out_dir.mkdir()
                ref_file = fijos / "REFERENCIAS.xlsx"
                with pd.ExcelWriter(ref_file, engine="openpyxl") as writer:
                    pd.DataFrame([{"DESCRIPCION SAP": "ALM1", "CANAL": "C1", "SEGMENTO": "S1"}]).to_excel(writer, sheet_name="Almacen", index=False)
                    pd.DataFrame([{"CENTRO": "C001", "NOMBRE": "Planta", "CODIGO SAP CLIENTE": None, "TIPO": "P"}]).to_excel(writer, sheet_name="Centros", index=False)
                    pd.DataFrame([{"CODIGO": 1001, "DESCRIPCION": "Cemento"}]).to_excel(writer, sheet_name="Material", index=False)
                    pd.DataFrame([{"VENDEDOR SAP": "V1", "VENDEDOR": "Juan", "VENDEDOR OK": "Juan", "GRUPO VENDEDORES": "G1", "EQUIPO": "E1", "GERENCIA": "SCZ"}]).to_excel(writer, sheet_name="Equipo", index=False)
                    pd.DataFrame([{"LOCALIDAD DESPACHO": "LD1", "LOCALIDAD IM": "SCZ"}]).to_excel(writer, sheet_name="Localidades", index=False)
                    pd.DataFrame([{"DIA": 1, "SEMANA": "S1"}]).to_excel(writer, sheet_name="Semanas", index=False)
                    pd.DataFrame([{"CODIGO RUTA": "R1", "RUTA": "Ruta 1", "DEPARTAMENTO": "SCZ", "LOCALIDAD": "Cotoca"}]).to_excel(writer, sheet_name="Rutas", index=False)

                with patch.object(EnvConfig, "FIXED_INPUTS_PATH", fijos), patch.object(EnvConfig, "IN_REFERENCIAS_PATH", None):
                    ingest_referencias()

                with mem_eng.connect() as conn:
                    cod_sap = conn.execute(text("SELECT codigo_sap_cliente FROM int_ref_centro WHERE centro = 'C001'")).scalar()
                self.assertIsNone(cod_sap)

                # 2. export_despacho_mes en dia 1 sin incluir_hasta toma mes anterior (2026-11)
                with mem_eng.begin() as conn:
                    conn.execute(text("INSERT INTO int_despacho_mes (dia, codigo_cliente, despacho_t) VALUES (30, 9001, 45.0)"))

                dmes_file = out_dir / "DESPACHO_MES.xlsx"
                with patch.object(dm_exp, "engine", mem_eng), patch.object(EnvConfig, "OUT_DESPACHO_MES_PATH", dmes_file):
                    dm_exp.export_despacho_mes(corte_fecha="2026-12-01", incluir_hasta=False)
                df_dm = pd.read_excel(dmes_file)
                self.assertEqual(len(df_dm), 1)
                self.assertEqual(int(df_dm["Mes"].iloc[0]), 11)

                # 3. transform_gd20 con is_fin_de_mes=True incluye el ultimo dia completo (< corte + 1 dia)
                with mem_eng.begin() as conn:
                    conn.execute(text("INSERT INTO stg_gd20 (ejercicio, periodo_contable, fe_contabilizacion, documento_comercial, material, cantidad) VALUES (2026, 11, '2026-11-30 14:00:00', 1001, 'MAT1', 5.0)"))
                sqlite_gd_sql = root / "gd20_sqlite.sql"
                sqlite_gd_sql.write_text(
                    "DELETE FROM [int_gd20];\n"
                    "INSERT INTO [int_gd20] (ejercicio, periodo_contable, anio, mes, fe_contabilizacion, documento_comercial, material, volumen_toneladas) "
                    "SELECT g.ejercicio, g.periodo_contable, 2026, 11, g.fe_contabilizacion, g.documento_comercial, g.material, g.cantidad "
                    "FROM [stg_gd20] g /* DATE_FILTER */;\n",
                    encoding="utf-8",
                )
                with patch.object(g_tr, "engine", mem_eng), patch.object(g_tr, "SQL_PATH", sqlite_gd_sql):
                    rows_gd = g_tr.transform_gd20(corte_fecha="2026-11-30", is_fin_de_mes=True, incluir_hasta=False)
                self.assertEqual(rows_gd, 1)
        finally:
            conn_mod.set_engine(orig_eng)

    def test_route_ref_dedupe_and_cycle_period_coordination(self):
        import itacamba_reportes.core.db.connection as conn_mod
        import itacamba_reportes.outputs.despacho_bi.transform as d_tr
        import itacamba_reportes.outputs.ventas_bi.transform as v_tr
        from sqlalchemy.pool import StaticPool
        from itacamba_reportes.core.audit.period_control import ensure_period_writable
        from itacamba_reportes.core.orchestrator import run_elt_cycle
        from itacamba_reportes.core.settings import EnvConfig
        from itacamba_reportes.inputs.referencias.ingest import ingest_referencias

        mem_eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                fijos = root / "fijos"
                fijos.mkdir()
                ref_file = fijos / "REFERENCIAS.xlsx"
                with pd.ExcelWriter(ref_file, engine="openpyxl") as writer:
                    pd.DataFrame([{"DESCRIPCION SAP": "ALM1", "CANAL": "C1", "SEGMENTO": "S1"}]).to_excel(writer, sheet_name="Almacen", index=False)
                    pd.DataFrame([{"CENTRO": "C001", "NOMBRE": "Planta", "CODIGO SAP CLIENTE": 10, "TIPO": "P"}]).to_excel(writer, sheet_name="Centros", index=False)
                    pd.DataFrame([{"CODIGO": 1001, "DESCRIPCION": "Cemento"}]).to_excel(writer, sheet_name="Material", index=False)
                    pd.DataFrame([{"VENDEDOR SAP": "V1", "VENDEDOR": "Juan", "VENDEDOR OK": "Juan", "GRUPO VENDEDORES": "G1", "EQUIPO": "E1", "GERENCIA": "SCZ"}]).to_excel(writer, sheet_name="Equipo", index=False)
                    pd.DataFrame([{"LOCALIDAD DESPACHO": "LD1", "LOCALIDAD IM": "SCZ"}]).to_excel(writer, sheet_name="Localidades", index=False)
                    pd.DataFrame([{"DIA": 1, "SEMANA": "S1"}]).to_excel(writer, sheet_name="Semanas", index=False)
                    pd.DataFrame([
                        {"CODIGO RUTA": " r1 ", "RUTA": "Ruta 1", "DEPARTAMENTO": "SCZ", "LOCALIDAD": "A"},
                        {"CODIGO RUTA": "R1", "RUTA": "Ruta 1 Dup", "DEPARTAMENTO": "SCZ", "LOCALIDAD": "B"},
                    ]).to_excel(writer, sheet_name="Rutas", index=False)

                with patch.object(EnvConfig, "FIXED_INPUTS_PATH", fijos), patch.object(EnvConfig, "IN_REFERENCIAS_PATH", None):
                    res = ingest_referencias()
                self.assertEqual(res["int_ref_ruta"], 1)

                sqlite_disp_sql = root / "disp.sql"
                sqlite_disp_sql.write_text(
                    "DELETE FROM [int_despacho_bi] WHERE anio = /* ANIO_CORTE */ AND mes = /* MES_CORTE */;\n"
                    "INSERT INTO [int_despacho_bi] (centro_origen, cod_material, material, fecha_salida, nro_pedido, cod_destinatario, despacho_t, traslados_t, dia, mes, anio, codigo_cliente) "
                    "SELECT centro_origen, cod_material, material, fecha_salida, nro_pedido, cod_destinatario, despacho_t, traslados_t, dia, mes, anio, cod_destinatario FROM [int_query] "
                    "WHERE anio = /* ANIO_CORTE */ AND mes = /* MES_CORTE */;\n",
                    encoding="utf-8",
                )
                from sqlalchemy.orm import Session
                from itacamba_reportes.core.audit.period_control import PeriodControlModel

                with Session(mem_eng) as sess:
                    sess.add(PeriodControlModel(anio=2026, mes=10, status="OPEN", is_active_month=True))
                    sess.commit()
                with mem_eng.begin() as conn:
                    conn.execute(text("INSERT INTO int_query (fecha_salida, dia, mes, anio, nro_pedido, centro_origen, cod_destinatario, cod_material, material, despacho_t, traslados_t) VALUES ('2026-11-05', 5, 11, 2026, 1, '4B05', 1, 1, 'MAT', 10.0, 0.0)"))
                    conn.execute(text("INSERT INTO int_gd20 (ejercicio, periodo_contable, anio, mes, documento_comercial, numero_documento, material, volumen_toneladas, ingreso_bruto) VALUES (2026, 11, 2026, 11, 1, 1, 'MAT', 10.0, 500.0)"))

                # Si Paso 5 falla a mitad de transaccion, 2026-10 sigue OPEN
                with patch.object(d_tr, "engine", mem_eng), patch.object(d_tr, "SQL_PATH", sqlite_disp_sql), \
                     patch.object(v_tr, "engine", mem_eng), patch.object(v_tr, "_insert_ventas_bi_sql", side_effect=RuntimeError("boom")):
                    ok_fail = run_elt_cycle([
                        (4, "Despacho", lambda: d_tr.transform_despacho_bi()),
                        (5, "Ventas", lambda: v_tr.transform_ventas_bi_month()),
                    ])
                self.assertFalse(ok_fail)
                with mem_eng.connect() as conn:
                    st_oct = conn.execute(text("SELECT status FROM etl_period_control WHERE anio=2026 AND mes=10")).scalar()
                self.assertEqual(st_oct, "OPEN")

                from itacamba_reportes.outputs.historial_ventas.export import close_month_and_export_historial

                # Con is_closure=True: Paso 4 difiere cierre de 2026-10; antes de Paso 6 se sella 2026-10 y Step 6 cierra 2026-11 al exportar
                states_before_step6: list[tuple[int, int, str, int]] = []
                def _inspect_and_close_step6():
                    with mem_eng.connect() as conn:
                        states_before_step6.extend(
                            (r[0], r[1], r[2], r[3])
                            for r in conn.execute(text("SELECT anio, mes, status, is_active_month FROM etl_period_control ORDER BY anio, mes")).fetchall()
                        )
                    close_month_and_export_historial(export_excel=False)

                with patch.object(d_tr, "engine", mem_eng), patch.object(d_tr, "SQL_PATH", sqlite_disp_sql), \
                     patch.object(v_tr, "engine", mem_eng):
                    ok_close = run_elt_cycle([
                        (4, "Despacho", lambda: d_tr.transform_despacho_bi()),
                        (5, "Ventas", lambda: v_tr.transform_ventas_bi_month()),
                        (6, "Export", _inspect_and_close_step6),
                    ], is_closure=True)
                self.assertTrue(ok_close)
                # Al iniciar Paso 6, 2026-10 ya paso a CLOSED y 2026-11 sigue activo (1) para poder exportarse antes de cerrarse
                self.assertEqual(states_before_step6, [(2026, 10, "CLOSED", 0), (2026, 11, "OPEN", 1)])
                # Tras close_month_and_export_historial en Paso 6, 2026-11 queda CLOSED y protegido
                with self.assertRaises(RuntimeError):
                    with mem_eng.connect() as conn:
                        ensure_period_writable(2026, 11, conn=conn)
        finally:
            conn_mod.set_engine(orig_eng)

    def test_historial_load_replace_all_and_is_active_false(self):
        import itacamba_reportes.core.db.connection as conn_mod
        from sqlalchemy.pool import StaticPool
        from itacamba_reportes.core.settings import EnvConfig
        from itacamba_reportes.outputs.historial_ventas.export import load_historial_ventas_excel

        mem_eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                hist_xlsx = Path(tmp) / "HISTORIAL VENTAS.xlsx"
                with pd.ExcelWriter(hist_xlsx, engine="openpyxl") as writer:
                    pd.DataFrame([{"Ejercicio": 2026, "Período contable": 9, "Documento comercial": 1, "Nº documento": 1, "Material": 1, "MES": 9, "AÑO": 2026}]).to_excel(writer, sheet_name="VENTAS", index=False)
                    pd.DataFrame([{"Centro Proveedor": "4B05", "Documento venta": 1, "Material": 1, "Despacho(t)": 5.0, "Mes": 9, "Año": 2026, "x": 1}]).to_excel(writer, sheet_name="DESPACHOS", index=False)

                from sqlalchemy.orm import Session
                from itacamba_reportes.core.audit.period_control import PeriodControlModel

                with Session(mem_eng) as sess:
                    sess.add(PeriodControlModel(anio=2026, mes=8, status="OPEN", is_active_month=True))
                    sess.commit()

                with patch.object(EnvConfig, "HISTORIAL_VENTAS_PATH", hist_xlsx):
                    res = load_historial_ventas_excel(replace_all=True)

                self.assertEqual(res["ventas_rows"], 1)
                self.assertEqual(res["despacho_rows"], 1)
                with mem_eng.connect() as conn:
                    pc_rows = conn.execute(text("SELECT anio, mes, status, is_active_month FROM etl_period_control")).fetchall()
                self.assertEqual(pc_rows, [(2026, 9, "CLOSED", 0)])
        finally:
            conn_mod.set_engine(orig_eng)

    def test_bridge_security_quoting_open_excel_and_schedule_closure(self):
        from dotenv import dotenv_values
        from itacamba_reportes.core.settings import EnvConfig
        import itacamba_reportes.ui.bridge as bridge_mod
        from itacamba_reportes.ui.bridge import BotBridge

        bridge = BotBridge()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_file = root / ".env"
            profiles_file = root / "profiles.json"
            calendar_file = root / "calendar.json"
            out_ventas = root / "VENTAS.xlsx"
            out_hist = root / "HISTORIAL VENTAS.xlsx"
            out_ventas.write_bytes(b"v")
            out_hist.write_bytes(b"h")

            with patch.object(bridge_mod, "ENV_FILE_PATH", env_file), \
                 patch.object(bridge_mod, "PROFILES_PATH", profiles_file), \
                 patch.object(bridge_mod, "CALENDAR_PATH", calendar_file), \
                 patch.dict(os.environ, {}, clear=False):
                # 1. Claves invalidas son rechazadas y secretos con '#' se entrecomillan correctamente
                bad_res = bridge.save_env_variables(json.dumps([{"clave": "BAD KEY", "valor": "x"}]))
                self.assertEqual(bad_res["status"], "error")

                payload = [
                    {"clave": "DB_PASSWORD", "valor": "Mi#Clave 123", "categoria": "db", "esSecreto": True, "activa": True},
                    {"clave": "CUSTOM_NOTE", "valor": "hola", "categoria": "desconocida", "esSecreto": False, "activa": True},
                    {"clave": "PATH_OUT_VENTAS", "valor": str(out_ventas), "categoria": "rutas", "esSecreto": False, "activa": True},
                    {"clave": "PATH_HISTORIAL_VENTAS", "valor": str(out_hist), "categoria": "rutas", "esSecreto": False, "activa": True},
                ]
                ok_save = bridge.save_env_variables(json.dumps(payload))
                self.assertEqual(ok_save["status"], "ok")
                parsed_disk = dotenv_values(env_file)
                self.assertEqual(parsed_disk["DB_PASSWORD"], "Mi#Clave 123")

                # Re-guardar usando mantenerSecreto=True conserva la clave secreta sin exponerla en get_initial_state
                state_init = bridge.get_initial_state()
                db_pw_ui = next(v for v in state_init["env_vars"] if v["clave"] == "DB_PASSWORD")
                self.assertEqual(db_pw_ui["valor"], "")
                self.assertTrue(db_pw_ui["hasValue"])
                bridge.save_env_variables(json.dumps([
                    {"clave": "DB_PASSWORD", "valor": "", "mantenerSecreto": True, "categoria": "db", "esSecreto": True, "activa": True},
                    {"clave": "PATH_OUT_VENTAS", "valor": str(out_ventas), "categoria": "rutas", "esSecreto": False, "activa": True},
                    {"clave": "PATH_HISTORIAL_VENTAS", "valor": str(out_hist), "categoria": "rutas", "esSecreto": False, "activa": True},
                ]))
                self.assertEqual(dotenv_values(env_file)["DB_PASSWORD"], "Mi#Clave 123")

                # 2. open_file_excel("HISTORIAL VENTAS.xlsx") elige coincidencia exacta sobre VENTAS.xlsx
                with patch("os.startfile", create=True) as m_start:
                    open_res = bridge.open_file_excel("HISTORIAL VENTAS.xlsx")
                self.assertEqual(open_res["status"], "ok")
                self.assertEqual(Path(open_res["path"]).name, "HISTORIAL VENTAS.xlsx")
                m_start.assert_called_once_with(str(out_hist))

                # 3. Ninguna agenda (mes_anterior, dia 1 o burst por minutos) activa cerrarMes implícitamente
                captured_jobs: list[dict] = []
                def _capture_jobs(jobs, skipped, schedule_name):
                    captured_jobs.extend(jobs)
                    return {"status": "started", "active": True, "pending": len(jobs), "total": len(jobs), "next_run": "2099-01-01 06:00"}

                with patch.object(bridge, "_activate_schedule_jobs", side_effect=_capture_jobs):
                    bridge.start_schedule({"horaEjecucionDefault": "06:00", "asignaciones": {"2099-02-01": {"tipo": "mes_actual", "incluirDia": False}, "2099-02-10": {"tipo": "mes_anterior"}}})
                    bridge.start_interval_test_schedule({"intervaloMinutos": 5, "maxCorridas": 2, "modo": "cierre"})
                    bridge.start_profile_schedule(
                        {"id": "p1", "nombre": "P", "mesEjecucion": "2099-02", "frecuencia": "diaria", "horaFija": "07:00"},
                        {"asignaciones": {"2099-02-02": {"tipo": "mes_anterior"}}},
                    )
                self.assertTrue(captured_jobs)
                self.assertTrue(all(job["params"].get("cerrarMes") is False for job in captured_jobs))
                self.assertEqual(captured_jobs[0]["params"]["fechaDesde"], "2099-01-01")
            EnvConfig.sync_from_env_file()

    def test_bulk_insert_float32_inf_and_logging_handler_preservation(self):
        import numpy as np
        import logging
        from itacamba_reportes.core.logging_config import reconfigure_logging
        from itacamba_reportes.inputs.query.models import QueryIntModel
        from itacamba_reportes.ui.bridge import UiLogHandler

        mem_eng = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(mem_eng)
        df = pd.DataFrame([
            {
                "nro_pedido": 1,
                "material": "CEMENTO",
                "despacho_t": np.float32(12.5),
                "traslados_t": np.float64(np.inf),
                "precio_pedido": np.float64(-np.inf),
            },
        ])
        rows = bulk_insert_df(QueryIntModel, df, truncate_first=True, engine=mem_eng)
        self.assertEqual(rows, 1)
        with mem_eng.connect() as conn:
            row = conn.execute(text("SELECT despacho_t, traslados_t, precio_pedido FROM int_query")).fetchone()
        self.assertAlmostEqual(float(row[0]), 12.5, places=3)
        self.assertIsNone(row[1])
        self.assertIsNone(row[2])

        import queue
        ui_handler = UiLogHandler(queue.Queue(maxsize=10))
        app_logger = logging.getLogger("itacamba_reportes")
        app_logger.addHandler(ui_handler)
        try:
            with tempfile.TemporaryDirectory() as tmp_log:
                try:
                    reconfigure_logging(Path(tmp_log))
                    self.assertIn(ui_handler, app_logger.handlers)
                finally:
                    reconfigure_logging(Path(self._test_log_tmp.name))
        finally:
            app_logger.removeHandler(ui_handler)
            reconfigure_logging(Path(self._test_log_tmp.name))

    def test_sap_f8_timeout_and_empty_variant_layout_guard(self):
        from itacamba_reportes.sap.actions.download_action import _wait_for_alv_after_f8, execute_download_report
        from itacamba_reportes.sap.config import SapDownloadConfig
        from itacamba_reportes.sap.exceptions import SapExportError
        from itacamba_reportes.sap.selectors import SELECTORES_SAP

        mgr_timeout = MagicMock()
        mgr_timeout.get_status_message.return_value = ("", "")
        mgr_timeout.element_exists.return_value = False
        with patch("itacamba_reportes.sap.actions.download_action.time.sleep", return_value=None):
            with self.assertRaises(SapExportError):
                _wait_for_alv_after_f8(mgr_timeout, SELECTORES_SAP, "GD20", timeout=1.0)

        # La fila 0 con VARIANT="" NO debe hacer falso positivo cuando existe //AVRILGD20 en fila 1
        fake_grid = MagicMock()
        fake_grid.RowCount = 2
        fake_grid.GetCellValue.side_effect = lambda r, col: (
            ("" if col == "VARIANT" else "Default vacio") if r == 0
            else ("//AVRILGD20" if col == "VARIANT" else "Layout Avril")
        )
        fake_mgr = MagicMock()
        fake_mgr.session.ActiveWindow = SimpleNamespace(Name="wnd[0]", Text="GD20")
        fake_mgr.element_exists.side_effect = lambda s, timeout=0.0: s in (
            SELECTORES_SAP.gd20.btn_choose_layout,
            SELECTORES_SAP.gd20.layout_grid,
            SELECTORES_SAP.gd20.menu_export_excel,
        )
        fake_mgr.find_element.return_value = fake_grid

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_home = Path(tmp_dir) / "home"
            sap_dir = tmp_home / "Documents" / "SAP" / "SAP GUI"
            sap_dir.mkdir(parents=True, exist_ok=True)
            target_dir = Path(tmp_dir) / "target"
            target_dir.mkdir(parents=True, exist_ok=True)
            exported = sap_dir / "GD20_T.xlsx"
            exported.write_bytes(b"ok")
            os.utime(exported, (1001.0, 1001.0))

            cfg = SapDownloadConfig.for_gd20(period="1", year="2026", layout_name="//AVRILGD20", export_filename="GD20_T.xlsx", target_dir=target_dir)
            with patch("pathlib.Path.home", return_value=tmp_home), \
                 patch("itacamba_reportes.sap.actions.download_action.SapSecurityWatchdog"), \
                 patch("itacamba_reportes.sap.actions.download_action.close_excel_workbook_by_name", return_value=0), \
                 patch("itacamba_reportes.sap.actions.download_action.time.sleep", return_value=None), \
                 patch("itacamba_reportes.sap.actions.download_action.time.time", return_value=1000.0):
                execute_download_report(fake_mgr, cfg)
        fake_grid.setCurrentCell.assert_called_with(1, "TEXT")

    def test_referencias_13_sheets_and_sql_rule_tables(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import StaticPool
        import itacamba_reportes.core.db.connection as conn_mod
        import itacamba_reportes.inputs.cartera.transform as cart_tr
        import itacamba_reportes.inputs.referencias.pipeline as ref_pl
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.settings import EnvConfig
        from itacamba_reportes.inputs.referencias.ingest import get_ref_parametro, ingest_referencias

        mem_eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                fijos = root / "fijos"
                fijos.mkdir()
                ref_file = fijos / "REFERENCIAS.xlsx"
                with pd.ExcelWriter(ref_file, engine="openpyxl") as writer:
                    pd.DataFrame([{"DESCRIPCION SAP": "ALM1", "CANAL": "C1", "SEGMENTO": "S1"}]).to_excel(writer, sheet_name="Almacen", index=False)
                    pd.DataFrame([{"CENTRO": "4B79", "NOMBRE": "", "CODIGO SAP CLIENTE": 5412, "TIPO": "AGENCIA ITACAMBA"}]).to_excel(writer, sheet_name="Centros", index=False)
                    pd.DataFrame([{"CODIGO": 1001, "DESCRIPCION": "Cemento"}]).to_excel(writer, sheet_name="Material", index=False)
                    pd.DataFrame([{"VENDEDOR SAP": "V1", "VENDEDOR": "Juan", "VENDEDOR OK": "Juan", "GRUPO VENDEDORES": "G1", "EQUIPO": "E1", "GERENCIA": "SCZ"}]).to_excel(writer, sheet_name="Equipo", index=False)
                    pd.DataFrame([{"LOCALIDAD DESPACHO": "LD1", "LOCALIDAD IM": "SCZ"}]).to_excel(writer, sheet_name="Localidades", index=False)
                    pd.DataFrame([{"DIA": 1, "SEMANA": "S1"}]).to_excel(writer, sheet_name="Semanas", index=False)
                    pd.DataFrame([{"CODIGO RUTA": "R1", "RUTA": "Ruta 1", "DEPARTAMENTO": "SCZ", "LOCALIDAD": "Cotoca"}]).to_excel(writer, sheet_name="Rutas", index=False)
                    pd.DataFrame([
                        {"CENTRO PROVEEDOR": "4b06", "COD. DESTINATARIO": 4495},
                        {"CENTRO PROVEEDOR": "4B06", "COD. DESTINATARIO": 4495},
                    ]).to_excel(writer, sheet_name="Traslados", index=False)
                    pd.DataFrame([{"DESCRIPCION SAP": "CALCÁREO CORRECTIVO DE SUELO BRÓTER M30%", "DESCRIPCION REPORTE": "BRÓTER MIX AZCALMAG 30+"}]).to_excel(writer, sheet_name="RenombresMaterial", index=False)
                    pd.DataFrame([
                        {"PRODUCTO": "CEMENTO PORTLAND IF-40 50 KG"},
                        {"PRODUCTO": "CEMENTO PORTLAND IF-40 50 KG"},
                    ]).to_excel(writer, sheet_name="ProductosDespachoMes", index=False)
                    pd.DataFrame([{"NOMBRE CLIENTE": "Cliente Donaciones", "VALOR": "DONACION"}]).to_excel(writer, sheet_name="Donaciones", index=False)
                    pd.DataFrame([{"CODIGO CLIENTE": 5281728, "DEPARTAMENTO": "LA PAZ", "VENDEDOR": "VIVIAN JANETH ARZABE CALZADILLA"}]).to_excel(writer, sheet_name="VendedorFijo", index=False)
                    pd.DataFrame([
                        {"PARAMETRO": "CUENTA_BONIFICACION", "VALOR": "33111020", "DESCRIPCION": "Cuenta"},
                        {"PARAMETRO": "FACTOR_IVA", "VALOR": "0.87", "DESCRIPCION": "IVA"},
                    ]).to_excel(writer, sheet_name="Parametros", index=False)

                with patch.object(EnvConfig, "FIXED_INPUTS_PATH", fijos), patch.object(EnvConfig, "IN_REFERENCIAS_PATH", None):
                    res = ingest_referencias()

                self.assertEqual(len(res), 13)
                self.assertEqual(res["int_ref_traslado"], 1)
                self.assertEqual(res["int_ref_producto_despacho_mes"], 1)
                self.assertEqual(res["int_ref_donacion"], 1)
                self.assertEqual(res["int_ref_vendedor_fijo"], 1)
                self.assertEqual(res["int_ref_parametro"], 2)
                self.assertEqual(len(ref_pl.REFERENCIAS_TABLES), 13)
                self.assertEqual(get_ref_parametro("FACTOR_IVA", eng=mem_eng), "0.87")

                # Ejecutar cartera/transform.sql real en SQLite (adaptando solo TRUNCATE -> DELETE para el dialecto SQLite)
                cartera_sql_sqlite = root / "cartera_sqlite.sql"
                cartera_sql_sqlite.write_text(
                    cart_tr.SQL_PATH.read_text(encoding="utf-8").replace("TRUNCATE TABLE", "DELETE FROM"),
                    encoding="utf-8",
                )
                with mem_eng.begin() as conn:
                    conn.execute(text(
                        "INSERT INTO stg_cartera (orden_origen, cliente, nombre_cliente, region_nombre, vendedor, coordinador) "
                        "VALUES (1, 100, 'Cliente Donaciones', 'bo/pt', 'V1', 'C1'), "
                        "(2, 200, 'Cliente Normal', 'POTOSÍ', 'V2', 'C2')"
                    ))
                with patch.object(cart_tr, "engine", mem_eng), patch.object(cart_tr, "SQL_PATH", cartera_sql_sqlite):
                    rows_c = cart_tr.transform_cartera()
                self.assertEqual(rows_c, 2)
                with mem_eng.connect() as conn:
                    r1 = conn.execute(text("SELECT region_nombre, vendedor, coordinador FROM int_cartera WHERE cliente = 100")).fetchone()
                    r2 = conn.execute(text("SELECT region_nombre, vendedor FROM int_cartera WHERE cliente = 200")).fetchone()
                self.assertEqual(tuple(r1), ("POTOSI", "DONACION", "DONACION"))
                self.assertEqual(tuple(r2), ("POTOSI", "V2"))

                # Si la hoja Donaciones existe pero viene vacía/corrupta, falla antes de truncar
                with pd.ExcelWriter(ref_file, engine="openpyxl") as writer:
                    pd.DataFrame([{"DESCRIPCION SAP": "ALM1", "CANAL": "C1", "SEGMENTO": "S1"}]).to_excel(writer, sheet_name="Almacen", index=False)
                    pd.DataFrame([{"CENTRO": "4B79", "NOMBRE": "", "CODIGO SAP CLIENTE": 5412, "TIPO": "AGENCIA ITACAMBA"}]).to_excel(writer, sheet_name="Centros", index=False)
                    pd.DataFrame([{"CODIGO": 1001, "DESCRIPCION": "Cemento"}]).to_excel(writer, sheet_name="Material", index=False)
                    pd.DataFrame([{"VENDEDOR SAP": "V1", "VENDEDOR": "Juan", "VENDEDOR OK": "Juan", "GRUPO VENDEDORES": "G1", "EQUIPO": "E1", "GERENCIA": "SCZ"}]).to_excel(writer, sheet_name="Equipo", index=False)
                    pd.DataFrame([{"LOCALIDAD DESPACHO": "LD1", "LOCALIDAD IM": "SCZ"}]).to_excel(writer, sheet_name="Localidades", index=False)
                    pd.DataFrame([{"DIA": 1, "SEMANA": "S1"}]).to_excel(writer, sheet_name="Semanas", index=False)
                    pd.DataFrame([{"CODIGO RUTA": "R1", "RUTA": "Ruta 1", "DEPARTAMENTO": "SCZ", "LOCALIDAD": "Cotoca"}]).to_excel(writer, sheet_name="Rutas", index=False)
                    pd.DataFrame([{"MAL_ENC": "x"}]).to_excel(writer, sheet_name="Donaciones", index=False)

                with patch.object(EnvConfig, "FIXED_INPUTS_PATH", fijos), patch.object(EnvConfig, "IN_REFERENCIAS_PATH", None):
                    with self.assertRaises(Exception):
                        ingest_referencias()
                with mem_eng.connect() as conn:
                    self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM int_ref_donacion")).scalar(), 1)

            # Verificar que los SQL productivos ya leen de int_ref_* sin literales fijos ni placeholders viejos
            src_root = Path(__file__).resolve().parents[1] / "src" / "itacamba_reportes"
            qry_sql = (src_root / "inputs" / "query" / "transform.sql").read_text(encoding="utf-8")
            gd_sql = (src_root / "inputs" / "gd20" / "transform.sql").read_text(encoding="utf-8")
            dbi_sql = (src_root / "outputs" / "despacho_bi" / "transform.sql").read_text(encoding="utf-8")
            dmes_sql = (src_root / "outputs" / "despacho_mes" / "transform.sql").read_text(encoding="utf-8")
            self.assertIn("int_ref_traslado", qry_sql)
            self.assertIn("int_ref_renombre_material", qry_sql)
            self.assertIn("int_ref_parametro", gd_sql)
            self.assertIn("LIKE '%AGENCIA%'", gd_sql)
            self.assertIn("ELSE 0", gd_sql)
            self.assertIn("int_ref_vendedor_fijo", dbi_sql)
            self.assertIn(":anio_corte", dbi_sql)
            self.assertIn("int_ref_producto_despacho_mes", dmes_sql)
            self.assertIn(":dia_corte", dmes_sql)
        finally:
            conn_mod.set_engine(orig_eng)

    def test_a1_parity_agencia_bonificaciones_and_exporter_warnings(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import StaticPool
        import itacamba_reportes.core.db.connection as conn_mod
        import itacamba_reportes.outputs.despacho_bi.export as dbi_exp
        import itacamba_reportes.outputs.historial_ventas.export as hist_exp
        import itacamba_reportes.outputs.ventas_bi.export as vbi_exp
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.io.exporter import EXCEL_WARNING_ROWS, _warn_if_near_excel_limit

        mem_eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            with mem_eng.begin() as conn:
                conn.execute(text(
                    "INSERT INTO int_ventas_bi (anio, mes, documento_comercial, tipo_venta, bonificaciones, dpto) "
                    "VALUES (2026, 11, 1001, 'AGENCIA ITACAMBA', NULL, 'GENERIC')"
                ))
                conn.execute(text(
                    "INSERT INTO int_despacho_bi (anio, mes, nro_pedido, tipo_venta) "
                    "VALUES (2026, 11, 2001, 'AGENCIA')"
                ))

            with patch.object(vbi_exp, "engine", mem_eng), patch.object(dbi_exp, "engine", mem_eng):
                df_v = vbi_exp.get_ventas_bi_dataframe(from_history=True)
                df_d = dbi_exp.get_despacho_bi_dataframe(from_history=True)

            self.assertEqual(df_v["TIPO DE VENTA"].iloc[0], "VENTA INDIRECTA")
            self.assertEqual(float(df_v["Bonificaciones"].iloc[0]), 0.0)
            self.assertEqual(df_v["DPTO"].iloc[0], "EXPORTACION")
            self.assertEqual(len(df_v.columns), 74)
            self.assertEqual(df_d["Tipo de venta"].iloc[0], "VENTA INDIRECTA")

            with self.assertLogs("itacamba_reportes.core.io.exporter", level="WARNING") as cap_exp:
                _warn_if_near_excel_limit("VENTAS", EXCEL_WARNING_ROWS)
            self.assertTrue(any("ALERTA CAPACIDAD EXCEL" in m for m in cap_exp.output))

            with tempfile.TemporaryDirectory() as tmp:
                out_dir = Path(tmp)
                hist_file = out_dir / "HISTORIAL VENTAS.xlsx"
                with pd.ExcelWriter(hist_file, engine="openpyxl") as writer:
                    pd.DataFrame([{"A": 1}]).to_excel(writer, sheet_name="VENTAS", index=False)
                    pd.DataFrame([{"B": 2}]).to_excel(writer, sheet_name="REF BONI", index=False)
                with self.assertLogs("itacamba_reportes.outputs.historial_ventas.export", level="WARNING") as cap_hist:
                    hist_exp.export_historial_ventas(df_ventas=df_v, df_despachos=df_d, target_dir=out_dir)
                self.assertTrue(any("REF BONI" in m for m in cap_hist.output))
        finally:
            conn_mod.set_engine(orig_eng)

    def test_closed_period_clean_reset_guard_and_strict_schema_check(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import StaticPool
        import itacamba_reportes.core.db.connection as conn_mod
        import itacamba_reportes.core.db.schema as schema_mod
        from itacamba_reportes.cli import main
        from itacamba_reportes.core.audit.period_control import PeriodControlModel
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.db.schema import current_revision

        mem_eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            with mem_eng.begin() as conn:
                conn.execute(text(
                    "INSERT INTO etl_period_control (anio, mes, status, is_active_month, ventas_rows, ventas_ton, ventas_ingreso, despacho_rows, despacho_ton, despacho_traslados_ton) "
                    "VALUES (2026, 10, 'CLOSED', 0, 1, 10, 100, 1, 10, 0)"
                ))

            # Sin --allow-closed bloquea clean-db y reset-db cuando hay meses CLOSED
            self.assertEqual(main(["clean-db", "--force"]), 1)
            self.assertEqual(main(["reset-db", "--force"]), 1)
            with mem_eng.connect() as conn:
                self.assertEqual(conn.execute(text("SELECT COUNT(*) FROM etl_period_control")).scalar(), 1)

            # Con --allow-closed permite resetear explícitamente
            self.assertEqual(main(["reset-db", "--force", "--allow-closed"]), 0)
            self.assertEqual(current_revision(), "0001_baseline")

            # ensure_schema_current estricto falla sin hacer DDL automático cuando la revisión difiere
            with patch.object(schema_mod, "head_revision", return_value="0001_baseline"), \
                 patch.object(schema_mod, "current_revision", return_value="desactualizada"), \
                 patch.object(schema_mod, "upgrade_db") as m_upg:
                with self.assertRaises(RuntimeError):
                    schema_mod.ensure_schema_current(auto_migrate=False)
                m_upg.assert_not_called()
        finally:
            conn_mod.set_engine(orig_eng)

    def test_grace_days_closure_projection_period_and_cycle_locks(self):
        from datetime import date
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import StaticPool
        import itacamba_reportes.core.db.connection as conn_mod
        from itacamba_reportes.core.audit.period_control import prepare_period_transition
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.db.connection import execute_sql_script
        from itacamba_reportes.core.orchestrator import pipeline_cycle_lock
        from itacamba_reportes.inputs.proyeccion.ingest import validate_proyeccion_period

        mem_eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            with mem_eng.begin() as conn:
                conn.execute(text(
                    "INSERT INTO etl_period_control (anio, mes, status, is_active_month, ventas_rows, ventas_ton, ventas_ingreso, despacho_rows, despacho_ton, despacho_traslados_ton) "
                    "VALUES (2026, 10, 'OPEN', 0, 1, 10, 100, 1, 10, 0), (2026, 11, 'OPEN', 1, 1, 20, 200, 1, 20, 0)"
                ))
                # En día 3 con 5 días de gracia, 2026-10 cierra y 2026-11 permanece OPEN
                prepare_period_transition(2026, 12, grace_days=5, reference_date=date(2026, 12, 3), conn=conn, defer_close_previous=False)
                rows_day3 = {
                    (r[0], r[1]): r[2]
                    for r in conn.execute(text("SELECT anio, mes, status FROM etl_period_control")).fetchall()
                }
                self.assertEqual(rows_day3[(2026, 10)], "CLOSED")
                self.assertEqual(rows_day3[(2026, 11)], "OPEN")
                self.assertEqual(rows_day3[(2026, 12)], "OPEN")

                # En día 6 (fuera de gracia), 2026-11 se sella automáticamente a CLOSED
                prepare_period_transition(2026, 12, grace_days=5, reference_date=date(2026, 12, 6), conn=conn, defer_close_previous=False)
                st_nov = conn.execute(text("SELECT status FROM etl_period_control WHERE anio=2026 AND mes=11")).scalar()
                self.assertEqual(st_nov, "CLOSED")

                # Validación de MES_PROYECCION
                conn.execute(text("INSERT INTO int_ref_parametro (parametro, valor) VALUES ('MES_PROYECCION', '2026-11')"))
                with self.assertRaises(ValueError):
                    validate_proyeccion_period(2026, 12, conn=conn)
                validate_proyeccion_period(2026, 11, conn=conn)

                # execute_sql_script respeta ';' en literales y enlaza solo :params usados por sentencia
                conn.execute(text("DELETE FROM int_ref_parametro;"))
                execute_sql_script(
                    conn,
                    "-- comentario; con punto y coma\n"
                    "INSERT INTO int_ref_parametro (parametro, valor) VALUES ('TEST;STR', :val);",
                    {"val": "ok;1", "unused_param": 999},
                )
                saved = conn.execute(text("SELECT valor FROM int_ref_parametro WHERE parametro = 'TEST;STR'")).scalar()
                self.assertEqual(saved, "ok;1")

            # pipeline_cycle_lock serializa en SQL Server simulado con sp_getapplock y archivo local
            mock_conn_busy = MagicMock()
            mock_conn_busy.execute.return_value.scalar.return_value = -1
            mock_eng_busy = MagicMock()
            mock_eng_busy.dialect.name = "mssql"
            mock_eng_busy.execution_options.return_value.connect.return_value = mock_conn_busy
            with self.assertRaises(RuntimeError):
                with pipeline_cycle_lock(eng=mock_eng_busy):
                    pass

            mock_conn_ok = MagicMock()
            mock_conn_ok.execute.return_value.scalar.return_value = 0
            mock_eng_ok = MagicMock()
            mock_eng_ok.dialect.name = "mssql"
            mock_eng_ok.execution_options.return_value.connect.return_value = mock_conn_ok
            with pipeline_cycle_lock(eng=mock_eng_ok):
                pass
            executed_sqls = " ".join(str(c.args[0]) for c in mock_conn_ok.execute.call_args_list)
            self.assertIn("sp_getapplock", executed_sqls)
            self.assertIn("sp_releaseapplock", executed_sqls)
        finally:
            conn_mod.set_engine(orig_eng)

    def test_bi_sql_views_rolling_window_and_tablas_informe(self):
        import openpyxl
        from sqlalchemy import create_engine, text
        from sqlalchemy.pool import StaticPool
        import itacamba_reportes.core.db.connection as conn_mod
        import itacamba_reportes.outputs.despacho_bi.export as dbi_exp
        import itacamba_reportes.outputs.despacho_mes.export as dmes_exp
        import itacamba_reportes.outputs.ventas_bi.export as vbi_exp
        from itacamba_reportes.cli import main
        from itacamba_reportes.core.db.base import Base
        from itacamba_reportes.core.db.schema import sync_bi_views
        from itacamba_reportes.core.db.views import BI_VIEW_NAMES
        from itacamba_reportes.core.io.column_mappings import (
            DESPACHO_BI_MAPPING,
            DESPACHO_MES_MAPPING,
            VENTAS_BI_EXPORT_MAPPING,
        )
        from itacamba_reportes.core.settings import EnvConfig
        from itacamba_reportes.outputs.historial_ventas.export import (
            export_ventas_mensual,
            load_historial_ventas_excel,
        )

        mem_eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(mem_eng)
        orig_eng = conn_mod._engine
        conn_mod.set_engine(mem_eng)
        try:
            # 1. Crear las 7 vistas BI en SQLite y verificar que existan todas
            created = sync_bi_views(mem_eng)
            self.assertEqual(tuple(created), BI_VIEW_NAMES)

            # 2. Poblar 3 años (2024, 2025, 2026) con valores crudos GENERIC / AGENCIA / NULL
            with mem_eng.begin() as conn:
                conn.execute(text(
                    "INSERT INTO etl_period_control "
                    "(anio, mes, status, is_active_month, ventas_rows, ventas_ton, ventas_ingreso, despacho_rows, despacho_ton, despacho_traslados_ton) "
                    "VALUES "
                    "(2024, 12, 'CLOSED', 0, 1, 100, 50000, 1, 100, 0), "
                    "(2025, 11, 'CLOSED', 0, 1, 150, 75000, 1, 150, 0), "
                    "(2026, 12, 'OPEN',   1, 1, 200, 100000, 1, 200, 0)"
                ))
                conn.execute(text(
                    "INSERT INTO int_ventas_bi "
                    "(ejercicio, anio, mes, fe_contabilizacion, documento_comercial, nombre_producto, volumen_toneladas, ingreso_bruto, dpto, region_m, dpto_pagador, tipo_venta, bonificaciones) "
                    "VALUES "
                    "(2024, 2024, 12, '2024-12-15 14:30:00', 101, 'CEMENTO IM-40', 100.0, 50000.0, 'GENERIC', 'GENERIC', 'GENERIC', 'AGENCIA SCZ', NULL), "
                    "(2025, 2025, 11, '2025-11-15 10:00:00', 102, 'CEMENTO IM-40', 150.0, 75000.0, 'SANTA CRUZ', 'SANTA CRUZ', 'SANTA CRUZ', 'VENTA DIRECTA', 0.0), "
                    "(2026, 2026, 12, '2026-12-15 08:15:00', 103, 'CEMENTO IM-40', 200.0, 100000.0, 'SANTA CRUZ', 'SANTA CRUZ', 'SANTA CRUZ', 'VENTA DIRECTA', 5.0)"
                ))
                conn.execute(text(
                    "INSERT INTO int_despacho_bi "
                    "(anio, mes, dia, fecha_salida, nro_pedido, despacho_t, traslados_t, tipo_venta) "
                    "VALUES "
                    "(2024, 12, 10, '2024-12-10 09:00:00', 501, 100.0, 0.0, 'AGENCIA'), "
                    "(2025, 11, 10, '2025-11-10 09:00:00', 502, 150.0, 0.0, 'VENTA DIRECTA'), "
                    "(2026, 12, 10, '2026-12-10 09:00:00', 503, 200.0, 0.0, 'VENTA DIRECTA')"
                ))
                conn.execute(text(
                    "INSERT INTO int_despacho_mes "
                    "(gerencia, equipo, departamento, localidad, centro_distribucion, producto, incoterms, anio, mes, dia, codigo_cliente, rf, despacho_t, rf_ajustado_im, proyeccion, nombre_cliente, vendedor, tipo_venta, canal, semana2) "
                    "VALUES "
                    "('GERENCIA SCZ', 'EQ1', 'SANTA CRUZ', 'ABAPO', 'PLANTA', 'CEMENTO IM-40', 'CIF', 2026, 12, 5, 5219361, 12.5, 10.0, 12.5, 10.0, 'CLI1', 'VEND1', 'AGENCIA ITACAMBA', 'REVENTA', 'SEM 1'), "
                    "('GERENCIA SCZ', 'EQ1', 'SANTA CRUZ', 'ABAPO', 'PLANTA', 'CEMENTO IM-40', 'CIF', 2026, 12, 6, 5219361, 0.0, 0.0, 0.0, 0.0, 'CLI1', 'VEND1', 'VENTA DIRECTA', 'REVENTA', 'SEM 1')"
                ))

            # 3. Validar las 7 vistas SQL en columnas, orden, filtros y normalizacion
            with mem_eng.connect() as conn:
                df_vw_v = pd.read_sql(text("SELECT * FROM [vw_ventas_bi] ORDER BY [AÑO]"), conn)
                df_vw_d = pd.read_sql(text("SELECT * FROM [vw_despacho_bi] ORDER BY [Año]"), conn)
                df_vw_dm = pd.read_sql(text("SELECT * FROM [vw_despacho_mes] ORDER BY [Día]"), conn)
                df_vw_dm2 = pd.read_sql(text("SELECT * FROM [vw_despacho_mes2]"), conn)
                df_vw_rfi = pd.read_sql(text("SELECT * FROM [vw_rf_inicial]"), conn)
                df_vw_rfp = pd.read_sql(text("SELECT * FROM [vw_rf_proyeccion_cemento]"), conn)
                df_vw_pre = pd.read_sql(text("SELECT * FROM [vw_precio_cerrado] ORDER BY [AÑO], [MES]"), conn)

            # vw_ventas_bi: 74 cols exactas + todo el historico (3 años) + normalizacion SQL
            self.assertEqual(list(df_vw_v.columns), list(VENTAS_BI_EXPORT_MAPPING.values()))
            self.assertEqual(len(df_vw_v), 3)
            self.assertEqual(df_vw_v["DPTO"].iloc[0], "EXPORTACION")
            self.assertEqual(df_vw_v["REGION M"].iloc[0], "EXPORTACION")
            self.assertEqual(df_vw_v["DPTO PAGADOR"].iloc[0], "EXPORTACION")
            self.assertEqual(df_vw_v["TIPO DE VENTA"].iloc[0], "VENTA INDIRECTA")
            self.assertEqual(float(df_vw_v["Bonificaciones"].iloc[0]), 0.0)
            self.assertEqual(str(df_vw_v["Fe.contabilización"].iloc[0]), "2024-12-15")

            # vw_despacho_bi: 79 cols exactas + todo el historico (3 años)
            self.assertEqual(list(df_vw_d.columns), list(DESPACHO_BI_MAPPING.values()))
            self.assertEqual(len(df_vw_d), 3)
            self.assertEqual(df_vw_d["Tipo de venta"].iloc[0], "VENTA INDIRECTA")
            self.assertEqual(str(df_vw_d["Día natural"].iloc[0]), "2024-12-10")

            # Validar tipado SQL Server DATE y DECIMAL en vistas BI para Power BI sin paso Tipo cambiado
            from itacamba_reportes.core.db.views import get_view_select_sql
            sql_v_ms = get_view_select_sql("vw_ventas_bi", "mssql")
            sql_d_ms = get_view_select_sql("vw_despacho_bi", "mssql")
            self.assertIn("CAST(v.[fe_contabilizacion] AS DATE) AS [Fe.contabilización]", sql_v_ms)
            self.assertIn("CAST(v.[fecha_entrada] AS DATE) AS [Fecha de entrada]", sql_v_ms)
            self.assertIn("CAST(v.[fecha_valor] AS DATE) AS [Fecha valor]", sql_v_ms)
            self.assertIn("CAST(COALESCE(v.bonificaciones, 0) AS DECIMAL(18, 4)) AS [Bonificaciones]", sql_v_ms)
            self.assertIn("CAST(d.[fecha_salida] AS DATE) AS [Día natural]", sql_d_ms)
            self.assertIn("CAST(d.[fecha_facturacion] AS DATE) AS [Fecha facturación]", sql_d_ms)

            # vw_despacho_mes, vw_despacho_mes2, vw_rf_inicial, vw_rf_proyeccion_cemento
            self.assertEqual(list(df_vw_dm.columns), list(DESPACHO_MES_MAPPING.values()))
            self.assertEqual(len(df_vw_dm), 2)
            self.assertEqual(str(df_vw_dm["Fecha"].iloc[0]), "2026-12-05")
            self.assertEqual(df_vw_dm["TIPO DE VENTA"].iloc[0], "VENTA INDIRECTA")
            self.assertEqual(len(df_vw_dm2), 1)
            self.assertEqual(len(df_vw_rfi), 1)
            self.assertEqual(len(df_vw_rfp), 1)
            self.assertIn("PROYECCIÓN CIERRE ", df_vw_rfp.columns)
            self.assertEqual(float(df_vw_rfp["PROYECCIÓN CIERRE "].iloc[0]), 10.0)

            # vw_precio_cerrado: solo meses CLOSED (2024-12 y 2025-11), excluye 2026-12 OPEN
            self.assertEqual(len(df_vw_pre), 2)
            self.assertEqual(list(df_vw_pre["AÑO"]), [2024, 2025])
            self.assertEqual(df_vw_pre["DPTO"].iloc[0], "EXPORTACION")
            self.assertEqual(str(df_vw_pre["DATE"].iloc[0]), "2024-12-01")

            # 4. Ventana móvil en VENTAS.xlsx (1 año atrás -> solo 2025 y 2026; 2024 queda solo en SQL)
            with tempfile.TemporaryDirectory() as tmp:
                out_dir = Path(tmp)
                with patch.object(vbi_exp, "engine", mem_eng), \
                     patch.object(dbi_exp, "engine", mem_eng), \
                     patch.object(dmes_exp, "engine", mem_eng), \
                     patch.object(EnvConfig, "VENTAS_EXCEL_ANIOS_ATRAS", 1), \
                     patch.object(EnvConfig, "OUT_TABLAS_INFORME_PATH", out_dir / "TABLAS_INFORME_BOT.xlsx"):
                    p_ventas = export_ventas_mensual(target_dir=out_dir)
                    p_ti = dmes_exp.export_tablas_informe_parcial(target_dir=out_dir)

                wb_v = openpyxl.load_workbook(p_ventas)
                try:
                    self.assertEqual(wb_v.sheetnames, ["VENTAS", "DESPACHOS"])
                    # 2 filas (2025 y 2026) + 1 encabezado = 3; excluye 2024
                    self.assertEqual(wb_v["VENTAS"].max_row, 3)
                    self.assertEqual(wb_v["DESPACHOS"].max_row, 3)
                    self.assertEqual(wb_v["VENTAS"].max_column, 74)
                    self.assertEqual(wb_v["DESPACHOS"].max_column, 79)
                finally:
                    wb_v.close()

                wb_ti = openpyxl.load_workbook(p_ti)
                try:
                    self.assertEqual(wb_ti.sheetnames, ["DESPACHO_MES2", "RF INICIAL", "RF PROYECCION", "PRECIO"])
                    self.assertEqual(wb_ti["DESPACHO_MES2"].max_row, 2)
                    self.assertEqual(wb_ti["RF INICIAL"].max_row, 2)
                    self.assertEqual(wb_ti["RF PROYECCION"].max_row, 2)
                    self.assertEqual(wb_ti["PRECIO"].max_row, 3)
                finally:
                    wb_ti.close()

                # 5. load_historial_ventas_excel normaliza GENERIC/AGENCIA/Bonificaciones nulas directo al cargar a BD
                hist_xlsx = out_dir / "HISTORIAL VENTAS.xlsx"
                with pd.ExcelWriter(hist_xlsx, engine="openpyxl") as writer:
                    pd.DataFrame([{
                        "Ejercicio": 2023, "AÑO": 2023, "MES": 6, "Documento comercial": 77,
                        "DPTO": "GENERIC", "REGION M": "GENERIC", "DPTO PAGADOR": "GENERIC",
                        "TIPO DE VENTA": "AGENCIA BENI", "Bonificaciones": None,
                    }]).to_excel(writer, sheet_name="VENTAS", index=False)
                    pd.DataFrame([{
                        "Año": 2023, "Mes": 6, "x": 10, "Documento venta": 88,
                        "Tipo de venta": "AGENCIA BENI",
                    }]).to_excel(writer, sheet_name="DESPACHOS", index=False)
                load_historial_ventas_excel(file_path=hist_xlsx, force_closed=True)
                with mem_eng.connect() as conn:
                    v_2023 = conn.execute(text(
                        "SELECT dpto, region_m, dpto_pagador, tipo_venta, bonificaciones FROM int_ventas_bi WHERE anio=2023"
                    )).fetchone()
                    d_2023 = conn.execute(text(
                        "SELECT tipo_venta FROM int_despacho_bi WHERE anio=2023"
                    )).fetchone()
                self.assertEqual(tuple(v_2023[:4]), ("EXPORTACION", "EXPORTACION", "EXPORTACION", "VENTA INDIRECTA"))
                self.assertEqual(float(v_2023[4]), 0.0)
                self.assertEqual(d_2023[0], "VENTA INDIRECTA")

            # 6. CLI sync-views funciona y gd20/transform.sql normaliza GENERIC en SELECT final sin tocar ingreso_bruto
            self.assertEqual(main(["sync-views"]), 0)
            from sqlalchemy import inspect as sa_inspect
            from itacamba_reportes.core.audit.period_control import infer_dominant_period
            self.assertTrue(sa_inspect(conn_mod.engine).has_table("int_ventas_bi"))
            self.assertIsNone(infer_dominant_period("int_query", eng=conn_mod.engine))
            gd_sql = (Path(__file__).resolve().parents[1] / "src" / "itacamba_reportes" / "inputs" / "gd20" / "transform.sql").read_text(encoding="utf-8")
            self.assertIn("= 'GENERIC' THEN 'EXPORTACION'", gd_sql)
            self.assertIn("UPPER(s1.dpto) = 'GENERIC' AND UPPER(s1.incoterms) = 'FCA'", gd_sql)
        finally:
            conn_mod.set_engine(orig_eng)

    def test_sap_two_stage_security_popup_info_modal_and_parallel_sessions(self):
        from itacamba_reportes.sap.actions.download_action import execute_download_all_sap
        from itacamba_reportes.sap.session import SapSessionManager
        from itacamba_reportes.sap.win_dialogs import dismiss_sap_security_popup

        # 1. Popup #1 ("crear el fichero") -> Permitir; Popup #2 ("ejecutar el siguiente programa") -> Rechazar (sin Recordar)
        fake_win32con = SimpleNamespace(BM_GETCHECK=0x00F0, BM_CLICK=0x00F5, BST_CHECKED=1)

        def _run_security_popup(body_msg: str, remember: bool = True):
            posted: list[tuple[int, int]] = []
            sent: list[tuple[int, int]] = []
            titles = {
                100: "Seguridad SAP GUI",
                101: body_msg,
                102: "&Recordar mi decisión",
                103: "&Permitir",
                104: "&Rechazar",
            }
            classes = {101: "Static", 102: "Button", 103: "Button", 104: "Button"}

            class _FakeGui:
                @staticmethod
                def IsWindowVisible(hwnd): return True
                @staticmethod
                def IsWindowEnabled(hwnd): return True
                @staticmethod
                def GetWindowText(hwnd): return titles.get(hwnd, "")
                @staticmethod
                def GetClassName(hwnd): return classes.get(hwnd, "#32770")
                @staticmethod
                def EnumWindows(cb, extra): cb(100, extra)
                @staticmethod
                def EnumChildWindows(parent, cb, extra):
                    for ch in (101, 102, 103, 104):
                        cb(ch, extra)
                @staticmethod
                def SetForegroundWindow(hwnd): pass
                @staticmethod
                def SendMessage(hwnd, msg, wparam, lparam):
                    sent.append((hwnd, msg))
                    return 0
                @staticmethod
                def PostMessage(hwnd, msg, wparam, lparam):
                    posted.append((hwnd, msg))

            with patch.dict(sys.modules, {"win32gui": _FakeGui, "win32con": fake_win32con}), \
                 patch("itacamba_reportes.sap.win_dialogs.time.sleep", return_value=None):
                cnt = dismiss_sap_security_popup(remember_decision=remember, deny_program_execution=True)
            return cnt, sent, posted

        cnt1, sent1, posted1 = _run_security_popup(
            "El sistema está intentando crear el fichero C:\\Downloads\\GD20.xlsx en el siguiente directorio:",
            remember=False,
        )
        self.assertEqual(cnt1, 1)
        self.assertEqual(posted1, [(103, fake_win32con.BM_CLICK)])  # Permitir
        self.assertEqual(sent1, [])

        cnt2, sent2, posted2 = _run_security_popup(
            "El sistema está intentando ejecutar el siguiente programa o mostrar el siguiente fichero: GD20.xlsx",
            remember=True,
        )
        self.assertEqual(cnt2, 1)
        self.assertEqual(posted2, [(104, fake_win32con.BM_CLICK)])  # Rechazar
        self.assertEqual(sent2, [])  # Nunca marca 'Recordar' al rechazar

        # 2. Modal SAP #3 ('Información': La aplicación no se puede iniciar automáticamente) -> pulsa btn[0] (✓)
        mgr_modal = SapSessionManager()
        btn_ok = MagicMock()
        modal_state = {"open": True}
        def _close_modal():
            modal_state["open"] = False
        btn_ok.press.side_effect = _close_modal

        fake_sess = MagicMock()
        type(fake_sess).ActiveWindow = property(
            lambda _s: SimpleNamespace(Name="wnd[1]", Text="Información") if modal_state["open"]
            else SimpleNamespace(Name="wnd[0]", Text="GD20")
        )
        fake_sess.findById.side_effect = lambda sel: btn_ok if sel == "wnd[1]/tbar[0]/btn[0]" else None
        mgr_modal._session = fake_sess
        with patch("itacamba_reportes.sap.session.time.sleep", return_value=None):
            self.assertTrue(mgr_modal.dismiss_info_modal(timeout=1.0))
        btn_ok.press.assert_called_once()
        self.assertFalse(modal_state["open"])

        # 3. create_child_session() y flujo paralelo de 2 pestañas (GD20 + ZVCSD381) con cierre limpio
        sess0 = MagicMock(Id="/app/con[0]/ses[0]", Busy=False)
        sess1 = MagicMock(Id="/app/con[0]/ses[1]", Busy=False)
        children_list = [sess0]

        class _FakeChildren:
            @property
            def Count(self): return len(children_list)
            def __call__(self, idx): return children_list[idx]

        fake_conn = SimpleNamespace(Children=_FakeChildren())
        sess0.CreateSession.side_effect = lambda: children_list.append(sess1)

        mgr0 = SapSessionManager(connection_index=0, session_index=0)
        mgr0._application = SimpleNamespace()
        mgr0._connection = fake_conn
        mgr0._session = sess0

        with patch("itacamba_reportes.sap.session.time.sleep", return_value=None):
            child = mgr0.create_child_session(timeout=2.0)
        self.assertIsInstance(child, SapSessionManager)
        self.assertEqual(child.session_index, 1)

        # Ejecutar execute_download_all_sap en paralelo con 2 sesiones verificando F8 paralelo + export secuencial
        mgr_p0 = SapSessionManager(connection_index=0, session_index=0)
        mgr_p1 = SapSessionManager(connection_index=0, session_index=1)
        mgr_p0._session = MagicMock()
        mgr_p1._session = MagicMock()
        prep_calls: list[str] = []
        f8_calls: list[str] = []
        exp_calls: list[str] = []

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            with patch.object(mgr_p0, "ensure_connected_and_ready"), \
                 patch.object(mgr_p0, "create_child_session", return_value=mgr_p1), \
                 patch.object(mgr_p1, "close_session_window") as m_close_child, \
                 patch("itacamba_reportes.sap.actions.download_action.finalize_sap_session") as m_fin, \
                 patch("itacamba_reportes.sap.actions.download_action._prepare_report_selection_screen", side_effect=lambda m, cfg, s: prep_calls.append(cfg.transaction)), \
                 patch("itacamba_reportes.sap.actions.download_action._run_f8_in_session_thread", side_effect=lambda ci, si, tx, s, errs, k, fm=None, wait_timeout=360.0: f8_calls.append(f"{k}:{si}")), \
                 patch("itacamba_reportes.sap.actions.download_action._export_ready_alv", side_effect=lambda m, cfg, s, return_to_menu=True: (exp_calls.append(cfg.transaction), out_dir / cfg.export_filename)[1]):
                res = execute_download_all_sap(mgr_p0, target_dir=out_dir, close_at_end=False)

        self.assertEqual(prep_calls, ["gd20", "ZVCSD381"])
        self.assertEqual(sorted(f8_calls), ["gd20:0", "query:1"])
        self.assertEqual(exp_calls, ["gd20", "ZVCSD381"])
        self.assertEqual(res["gd20"].name, "GD20.xlsx")
        self.assertEqual(res["query"].name, "QUERY.xlsx")
        m_close_child.assert_called_once()
        m_fin.assert_called_once_with(mgr_p0, close_at_end=False)

    def test_windows_keep_awake_sap_f8_hard_timeout_and_freshness_mismatch(self):
        import threading
        import time
        from itacamba_reportes.core import power as power_mod
        from itacamba_reportes.core.orchestrator import check_sap_inputs_freshness
        from itacamba_reportes.core.settings import EnvConfig
        from itacamba_reportes.sap.actions.download_action import _wait_for_alv_after_f8, execute_download_all_sap
        from itacamba_reportes.sap.exceptions import SapExportError
        from itacamba_reportes.sap.selectors import SELECTORES_SAP
        from itacamba_reportes.sap.session import SapSessionManager
        from itacamba_reportes.ui.bridge import BotBridge

        # 1. prevent_windows_sleep ref-counting (system + nested display)
        recorded_flags: list[int] = []
        fake_kernel32 = SimpleNamespace(SetThreadExecutionState=lambda f: (recorded_flags.append(f), 1)[1])
        fake_ctypes = SimpleNamespace(windll=SimpleNamespace(kernel32=fake_kernel32))
        with patch.object(power_mod, "ctypes", fake_ctypes), \
             patch.object(power_mod.sys, "platform", "win32"):
            with power_mod.prevent_windows_sleep(keep_display=False):
                with power_mod.prevent_windows_sleep(keep_display=True):
                    pass
        self.assertEqual(recorded_flags, [
            power_mod.ES_CONTINUOUS | power_mod.ES_SYSTEM_REQUIRED,
            power_mod.ES_CONTINUOUS | power_mod.ES_SYSTEM_REQUIRED | power_mod.ES_DISPLAY_REQUIRED,
            power_mod.ES_CONTINUOUS | power_mod.ES_SYSTEM_REQUIRED,
            power_mod.ES_CONTINUOUS,
        ])

        # 2. Timeout duro en t_query.join() mata SAP y lanza SapExportError sin colgarse
        release_hung = threading.Event()
        mgr_p0 = SapSessionManager(connection_index=0, session_index=0)
        mgr_p1 = SapSessionManager(connection_index=0, session_index=1)
        mgr_p0._session = MagicMock()
        mgr_p1._session = MagicMock()

        def _fake_f8(ci, si, tx, s, errs, k, fm=None, wait_timeout=360.0):
            if k == "query":
                release_hung.wait(timeout=5.0)

        try:
            with tempfile.TemporaryDirectory() as tmp:
                out_dir = Path(tmp)
                with patch.object(mgr_p0, "ensure_connected_and_ready"), \
                     patch.object(mgr_p0, "create_child_session", return_value=mgr_p1), \
                     patch.object(mgr_p0, "kill_sap_processes") as m_kill, \
                     patch.object(mgr_p1, "close_session_window"), \
                     patch("itacamba_reportes.sap.actions.download_action.finalize_sap_session"), \
                     patch("itacamba_reportes.sap.actions.download_action._prepare_report_selection_screen"), \
                     patch("itacamba_reportes.sap.actions.download_action._run_f8_in_session_thread", side_effect=_fake_f8), \
                     patch("itacamba_reportes.sap.actions.download_action._export_ready_alv", return_value=out_dir / "GD20.xlsx"):
                    with self.assertRaises(SapExportError) as ctx:
                        execute_download_all_sap(mgr_p0, target_dir=out_dir, close_at_end=False, f8_timeout_seconds=0.1)
                self.assertIn("Tiempo de espera agotado", str(ctx.exception))
                self.assertIn("ZVCSD381", str(ctx.exception))
                m_kill.assert_called_once()
        finally:
            release_hung.set()

        # 3. _wait_for_alv_after_f8 aborta rápido tras 6 fallos consecutivos de sesión COM
        class _DeadSessionMgr:
            @property
            def session(self):
                raise RuntimeError("RPC server unavailable")
            def get_status_message(self):
                return ("", "")
            def element_exists(self, _sel, timeout=0.0):
                return False

        with patch("itacamba_reportes.sap.actions.download_action.time.sleep", return_value=None):
            with self.assertRaises(SapExportError) as ctx_dead:
                _wait_for_alv_after_f8(_DeadSessionMgr(), SELECTORES_SAP, "ZVCSD381", timeout=60.0)
        self.assertIn("perdió la conexión", str(ctx_dead.exception))

        # 4. check_sap_inputs_freshness detecta desfase entre fecha de GD20 y QUERY locales
        with tempfile.TemporaryDirectory() as tmp:
            din = Path(tmp)
            gd_file = din / "GD20.xlsx"
            qr_file = din / "QUERY.xlsx"
            gd_file.write_bytes(b"gd")
            qr_file.write_bytes(b"qr")
            now_ts = time.time()
            yesterday_ts = now_ts - 86400
            os.utime(gd_file, (now_ts, now_ts))
            os.utime(qr_file, (yesterday_ts, yesterday_ts))

            orig_gd = EnvConfig.IN_GD20_PATH
            orig_qr = EnvConfig.IN_QUERY_PATH
            try:
                EnvConfig.IN_GD20_PATH = gd_file
                EnvConfig.IN_QUERY_PATH = qr_file
                with self.assertLogs("itacamba_reportes.core.orchestrator", level="WARNING") as cm:
                    fresh = check_sap_inputs_freshness()
                self.assertTrue(fresh["date_mismatch"])
                self.assertTrue(fresh["stale"])
                self.assertTrue(any("DESFASE DE INSUMOS SAP LOCALES" in m for m in cm.output))
            finally:
                EnvConfig.IN_GD20_PATH = orig_gd
                EnvConfig.IN_QUERY_PATH = orig_qr

        # 5. BotBridge.stop_pipeline() desbloquea descarga SAP colgada llamando kill_sap_processes()
        bridge = BotBridge()
        killed_evt = threading.Event()
        with bridge._sap_op_lock:
            with patch(
                "itacamba_reportes.sap.session.SapSessionManager.kill_sap_processes",
                side_effect=lambda *a, **k: killed_evt.set(),
            ):
                stop_res = bridge.stop_pipeline()
                self.assertEqual(stop_res["status"], "stopping")
                self.assertIn("SAP", stop_res["message"])
                self.assertTrue(killed_evt.wait(timeout=2.0))


if __name__ == "__main__":
    unittest.main()
