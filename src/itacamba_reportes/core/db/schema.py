from __future__ import annotations

import logging

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from itacamba_reportes.core.db.base import Base
from itacamba_reportes.core.db.connection import get_engine
from itacamba_reportes.core.settings import EnvConfig
from itacamba_reportes.core.audit.tracker import PipelineExecutionModel
from itacamba_reportes.core.audit.period_control import PeriodControlModel
from itacamba_reportes.inputs.referencias.models import (
    CenterRefModel,
    ChannelRefModel,
    LocalityRefModel,
    MaterialRefModel,
    SalesTeamRefModel,
    RouteRefModel,
    WeekRefModel,
)
from itacamba_reportes.inputs.cartera.models import CustomerStgModel, CustomerIntModel
from itacamba_reportes.inputs.query.models import QueryStgModel, QueryIntModel
from itacamba_reportes.inputs.proyeccion.models import ProyeccionStgModel
from itacamba_reportes.inputs.gd20.models import Gd20StgModel, Gd20IntModel
from itacamba_reportes.outputs.ventas_bi.models import SalesBiHistModel, SalesBiIntModel
from itacamba_reportes.outputs.despacho_bi.models import DispatchBiHistModel, DispatchBiIntModel
from itacamba_reportes.outputs.despacho_mes.models import DispatchMonthIntModel

logger = logging.getLogger(__name__)


def _alembic_config() -> Config:
    cfg = Config(str(EnvConfig.PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(EnvConfig.PROJECT_ROOT / "alembic"))
    return cfg


def head_revision() -> str | None:
    return ScriptDirectory.from_config(_alembic_config()).get_current_head()


def current_revision() -> str | None:
    with get_engine().connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def sync_table_columns() -> None:
    from sqlalchemy import inspect, text

    eng = get_engine()
    insp = inspect(eng)
    targets = [
        ("int_despacho_bi", DispatchBiIntModel),
        ("int_query", QueryIntModel),
    ]
    for table_name, model_cls in targets:
        if not insp.has_table(table_name):
            continue
        existing_cols = {col["name"].lower() for col in insp.get_columns(table_name)}
        with eng.begin() as conn:
            for col in model_cls.__table__.columns:
                if col.name.lower() not in existing_cols:
                    col_type = col.type.compile(eng.dialect)
                    logger.info("Sincronizando esquema: anadiendo columna %s (%s) a %s", col.name, col_type, table_name)
                    if eng.dialect.name == "sqlite":
                        stmt = f"ALTER TABLE [{table_name}] ADD COLUMN [{col.name}] {col_type}"
                    else:
                        stmt = f"ALTER TABLE [{table_name}] ADD [{col.name}] {col_type} NULL"
                    conn.execute(text(stmt))


def sync_table_indexes() -> None:
    from sqlalchemy import inspect

    eng = get_engine()
    insp = inspect(eng)
    for table_name, model_cls in (
        ("int_ventas_bi", SalesBiIntModel),
        ("int_despacho_bi", DispatchBiIntModel),
    ):
        if not insp.has_table(table_name):
            continue
        existing = {idx["name"].lower() for idx in insp.get_indexes(table_name) if idx.get("name")}
        for idx in model_cls.__table__.indexes:
            if idx.name and idx.name.lower() not in existing:
                logger.info("Creando indice de rendimiento '%s' en tabla %s...", idx.name, table_name)
                idx.create(bind=eng, checkfirst=True)


def sync_table_views() -> None:
    from sqlalchemy import inspect, text

    eng = get_engine()
    insp = inspect(eng)
    is_sqlite = eng.dialect.name == "sqlite"

    sales_cols = [
        c.name
        for c in SalesBiHistModel.__table__.columns
        if c.name not in ("id", "created_at", "updated_at")
    ]
    disp_cols = [
        c.name
        for c in DispatchBiHistModel.__table__.columns
        if c.name not in ("id", "created_at", "updated_at")
    ]

    views = [
        ("vw_ventas_bi", "hist_ventas_bi", "int_ventas_bi", sales_cols, " AND m.is_current = 1"),
        ("vw_despacho_bi", "hist_despacho_bi", "int_despacho_bi", disp_cols, ""),
    ]

    has_pairs = {
        view_name: (insp.has_table(hist_tbl) and insp.has_table(mes_tbl))
        for view_name, hist_tbl, mes_tbl, _cols, _mes_extra in views
    }

    with eng.begin() as conn:
        for view_name, hist_tbl, mes_tbl, cols, mes_extra_where in views:
            if not has_pairs[view_name]:
                continue
            h_list = ", ".join(f"h.[{c}]" for c in cols)
            m_list = ", ".join(f"m.[{c}]" for c in cols)
            mes_where = " WHERE 1=1" + mes_extra_where if mes_extra_where else ""
            select_sql = (
                f"SELECT {h_list} FROM [{hist_tbl}] h "
                f"WHERE NOT EXISTS ("
                f"SELECT 1 FROM [{mes_tbl}] m "
                f"WHERE m.anio = h.anio AND m.mes = h.mes{mes_extra_where}"
                f") "
                f"UNION ALL "
                f"SELECT {m_list} FROM [{mes_tbl}] m{mes_where}"
            )
            if is_sqlite:
                conn.execute(text(f"DROP VIEW IF EXISTS [{view_name}]"))
                conn.execute(text(f"CREATE VIEW [{view_name}] AS {select_sql}"))
            else:
                try:
                    conn.execute(text(f"CREATE OR ALTER VIEW [{view_name}] AS {select_sql}"))
                except Exception:
                    conn.execute(text(f"IF OBJECT_ID('{view_name}', 'V') IS NOT NULL DROP VIEW [{view_name}]"))
                    conn.execute(text(f"CREATE VIEW [{view_name}] AS {select_sql}"))


def ensure_all_tables_exist() -> None:
    from sqlalchemy import inspect
    eng = get_engine()
    insp = inspect(eng)
    missing = [name for name in Base.metadata.tables if not insp.has_table(name)]
    if missing:
        logger.info("Detectadas tablas faltantes en BD: %s. Creandolas automaticamente...", missing)
        Base.metadata.create_all(eng, checkfirst=True)
        logger.info("Tablas creadas exitosamente.")
    sync_table_columns()
    sync_table_indexes()
    sync_table_views()


def upgrade_db(reset_alembic: bool = False) -> None:
    eng = get_engine()
    logger.info("Aplicando migraciones Alembic en %s...", eng.url.database)
    from sqlalchemy import text
    if reset_alembic:
        with eng.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
        logger.info("Tabla alembic_version reiniciada para ejecucion limpia desde cero.")

    try:
        command.upgrade(_alembic_config(), "head")
    except Exception as exc:
        logger.error("Error crítico aplicando migraciones Alembic: %s", exc)
        raise

    ensure_all_tables_exist()
    logger.info("Base de Datos en la version %s con todas las tablas sincronizadas", head_revision())


def ensure_schema_current() -> None:
    head = head_revision()
    current = current_revision()
    if current != head:
        logger.warning(
            "La Base de Datos esta en la version '%s' (esperada: '%s'). Aplicando migraciones automaticamente...",
            current or "sin migrar",
            head,
        )
        upgrade_db()
        return

    from sqlalchemy import inspect
    eng = get_engine()
    insp = inspect(eng)
    existing = {t.lower() for t in insp.get_table_names()}
    if any(name.lower() not in existing for name in Base.metadata.tables):
        ensure_all_tables_exist()


def truncate_all_tables(reset_state: bool = True) -> list[str]:
    from sqlalchemy import inspect, text
    eng = get_engine()
    is_sqlite = eng.dialect.name == "sqlite"
    cleared = []
    with eng.begin() as conn:
        insp = inspect(conn)
        for table in Base.metadata.sorted_tables:
            if insp.has_table(table.name):
                if is_sqlite:
                    conn.execute(table.delete())
                else:
                    try:
                        conn.execute(text(f"TRUNCATE TABLE [{table.name}]"))
                    except Exception:
                        conn.execute(table.delete())
                cleared.append(table.name)
    if reset_state:
        from itacamba_reportes.core.state import clear_pipeline_state
        clear_pipeline_state()
    logger.info("Tablas vaciadas exitosamente (%d tablas): %s", len(cleared), cleared)
    return cleared


def drop_all_tables(reset_state: bool = True) -> list[str]:
    from sqlalchemy import inspect, text
    eng = get_engine()
    is_sqlite = eng.dialect.name == "sqlite"
    dropped = []
    with eng.begin() as conn:
        for view_name in ("vw_ventas_bi", "vw_despacho_bi"):
            if is_sqlite:
                conn.execute(text(f"DROP VIEW IF EXISTS [{view_name}]"))
            else:
                conn.execute(text(f"IF OBJECT_ID('{view_name}', 'V') IS NOT NULL DROP VIEW [{view_name}]"))
        insp = inspect(conn)
        for table in reversed(Base.metadata.sorted_tables):
            if insp.has_table(table.name):
                conn.execute(text(f"DROP TABLE [{table.name}]"))
                dropped.append(table.name)
        if insp.has_table("alembic_version"):
            conn.execute(text("DROP TABLE alembic_version"))
            dropped.append("alembic_version")
    if reset_state:
        from itacamba_reportes.core.state import clear_pipeline_state
        clear_pipeline_state()
    logger.info("Tablas eliminadas exitosamente (%d tablas): %s", len(dropped), dropped)
    return dropped
