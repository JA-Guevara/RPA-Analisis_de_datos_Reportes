from __future__ import annotations

import logging

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from itacamba_reportes.core.db.base import Base
from itacamba_reportes.core.db.connection import get_engine
from itacamba_reportes.core.db.views import create_all_bi_views, drop_all_bi_views
from itacamba_reportes.core.settings import EnvConfig
from itacamba_reportes.core.audit.tracker import PipelineExecutionModel
from itacamba_reportes.core.audit.period_control import DailyControlModel, PeriodControlModel
from itacamba_reportes.inputs.referencias.models import (
    CenterRefModel,
    ChannelRefModel,
    DispatchMonthProductRefModel,
    DonationRefModel,
    FixedSellerRefModel,
    LocalityRefModel,
    MaterialRefModel,
    MaterialRenameRefModel,
    ParameterRefModel,
    RouteRefModel,
    SalesTeamRefModel,
    TransferRefModel,
    WeekRefModel,
)
from itacamba_reportes.inputs.cartera.models import CustomerStgModel, CustomerIntModel
from itacamba_reportes.inputs.query.models import QueryStgModel, QueryIntModel
from itacamba_reportes.inputs.proyeccion.models import ProyeccionStgModel
from itacamba_reportes.inputs.gd20.models import Gd20StgModel, Gd20IntModel
from itacamba_reportes.outputs.ventas_bi.models import SalesBiIntModel
from itacamba_reportes.outputs.despacho_bi.models import DispatchBiIntModel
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
        ("int_despacho_mes", DispatchMonthIntModel),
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
        ("int_query", QueryIntModel),
        ("int_gd20", Gd20IntModel),
        ("stg_gd20", Gd20StgModel),
    ):
        if not insp.has_table(table_name):
            continue
        existing = {idx["name"].lower() for idx in insp.get_indexes(table_name) if idx.get("name")}
        for idx in model_cls.__table__.indexes:
            if idx.name and idx.name.lower() not in existing:
                logger.info("Creando indice de rendimiento '%s' en tabla %s...", idx.name, table_name)
                idx.create(bind=eng, checkfirst=True)


def sync_bi_views(eng: object | None = None) -> list[str]:
    db_eng = eng or get_engine()
    with db_eng.begin() as conn:  # type: ignore[union-attr]
        created = create_all_bi_views(conn, dialect_name=db_eng.dialect.name)  # type: ignore[union-attr]
    logger.info("Vistas SQL BI sincronizadas (%d vistas): %s", len(created), ", ".join(created))
    return created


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
    sync_bi_views(eng)


def count_closed_periods(eng: Any | None = None) -> int:
    from sqlalchemy import inspect, text

    db_eng = eng or get_engine()
    insp = inspect(db_eng)
    if not insp.has_table("etl_period_control"):
        return 0
    with db_eng.connect() as conn:
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM [etl_period_control] WHERE UPPER(status) = 'CLOSED'")
        ).scalar()
    return int(cnt or 0)


def _assert_destructive_db_allowed(action: str, *, allow_closed: bool, eng: Any | None = None) -> None:
    if allow_closed:
        return
    closed_cnt = count_closed_periods(eng=eng)
    if closed_cnt > 0:
        raise RuntimeError(
            f"Operación '{action}' bloqueada: existen {closed_cnt} período(s) CERRADO(S) (CLOSED) en etl_period_control. "
            "En producción realiza respaldo de BD antes y pasa --allow-closed únicamente si deseas borrar histórico cerrado."
        )


def upgrade_db(reset_alembic: bool = False) -> None:
    from sqlalchemy import inspect, text

    eng = get_engine()
    logger.info("Aplicando migraciones Alembic en %s...", eng.url.database)
    if reset_alembic:
        with eng.begin() as conn:
            conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
        logger.info("Tabla alembic_version reiniciada para ejecucion limpia desde cero.")

    try:
        command.upgrade(_alembic_config(), "head")
    except Exception as exc:
        logger.error("Error crítico aplicando migraciones Alembic: %s", exc)
        raise

    insp = inspect(eng)
    missing = [name for name in Base.metadata.tables if not insp.has_table(name)]
    if missing:
        raise RuntimeError(
            f"Alembic finalizó pero faltan tablas esperadas en BD: {missing}. Revisa el historial de migraciones."
        )
    sync_bi_views(eng)
    logger.info("Base de Datos en la version %s con todas las tablas y vistas BI sincronizadas", head_revision())


def ensure_schema_current(auto_migrate: bool | None = None) -> None:
    from sqlalchemy import inspect

    head = head_revision()
    current = current_revision()
    allow_auto = EnvConfig.SCHEMA_AUTO_MIGRATE if auto_migrate is None else bool(auto_migrate)

    if current != head:
        if allow_auto:
            logger.warning(
                "La Base de Datos esta en la version '%s' (esperada: '%s'). Aplicando migraciones automaticamente...",
                current or "sin migrar",
                head,
            )
            upgrade_db()
            return
        raise RuntimeError(
            f"La Base de Datos está en la revisión '{current or 'sin migrar'}' (esperada: '{head}'). "
            "No se ejecuta DDL automático en corrida. Ejecuta 'python main.py init-db' "
            "(o 'python main.py reset-db --force' en pre-producción) para actualizar el esquema."
        )

    eng = get_engine()
    insp = inspect(eng)
    existing = {t.lower() for t in insp.get_table_names()}
    missing = [name for name in Base.metadata.tables if name.lower() not in existing]
    if missing:
        if allow_auto:
            ensure_all_tables_exist()
            return
        raise RuntimeError(
            f"Faltan tablas requeridas en BD ({missing}) aunque la revisión es '{current}'. "
            "Ejecuta 'python main.py init-db' o 'python main.py reset-db --force'."
        )


def truncate_all_tables(reset_state: bool = True, allow_closed: bool = False) -> list[str]:
    from sqlalchemy import inspect, text
    eng = get_engine()
    _assert_destructive_db_allowed("clean-db", allow_closed=allow_closed, eng=eng)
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


def drop_all_tables(reset_state: bool = True, allow_closed: bool = False) -> list[str]:
    from sqlalchemy import inspect, text
    eng = get_engine()
    _assert_destructive_db_allowed("clean-db --drop / reset-db", allow_closed=allow_closed, eng=eng)
    is_sqlite = eng.dialect.name == "sqlite"
    dropped = []
    with eng.begin() as conn:
        drop_all_bi_views(conn, dialect_name=eng.dialect.name)
        for legacy_tbl in ("hist_ventas_bi", "hist_despacho_bi"):
            if is_sqlite:
                conn.execute(text(f"DROP TABLE IF EXISTS [{legacy_tbl}]"))
            else:
                conn.execute(text(f"IF OBJECT_ID('{legacy_tbl}', 'U') IS NOT NULL DROP TABLE [{legacy_tbl}]"))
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


def reset_db_from_scratch(reset_state: bool = True, allow_closed: bool = False) -> dict[str, object]:
    dropped = drop_all_tables(reset_state=reset_state, allow_closed=allow_closed)
    upgrade_db(reset_alembic=False)
    return {
        "dropped_tables": dropped,
        "revision": head_revision(),
    }
