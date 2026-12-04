from __future__ import annotations

import logging
import threading
import urllib.parse
from contextlib import contextmanager
from typing import Any, Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from itacamba_reportes.core.settings import EnvConfig

logger = logging.getLogger(__name__)

_ENGINE_LOCK = threading.RLock()
_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None

_PREFERRED_ODBC_DRIVERS = (
    "ODBC Driver 18 for SQL Server",
    "ODBC Driver 17 for SQL Server",
    "SQL Server Native Client RDA 11.0",
    "SQL Server Native Client 11.0",
    "SQL Server",
)


def _resolve_odbc_driver(configured: str | None) -> str:
    req = str(configured or "").strip().strip("{}")
    try:
        import pyodbc
        installed = list(pyodbc.drivers())
    except Exception:
        installed = []

    if req and req.lower() != "auto":
        if not installed or req in installed:
            return req
        logger.warning("Driver ODBC '%s' no encontrado en el equipo; buscando alternativa instalada...", req)

    for cand in _PREFERRED_ODBC_DRIVERS:
        if cand in installed:
            return cand
    return req if (req and req.lower() != "auto") else (installed[0] if installed else "SQL Server")


def _escape_odbc_val(value: Any) -> str:
    raw = str(value)
    if any(ch in raw for ch in (";", "{", "}")) or raw != raw.strip():
        return "{" + raw.replace("}", "}}") + "}"
    return raw


def build_sqlserver_url() -> str | None:
    if EnvConfig.DATABASE_URL and "{" not in EnvConfig.DATABASE_URL:
        return EnvConfig.DATABASE_URL

    if not all([EnvConfig.DB_SERVER, EnvConfig.DB_NAME]):
        return None

    driver_name = _resolve_odbc_driver(EnvConfig.DB_DRIVER)
    server_str = str(EnvConfig.DB_SERVER).strip()
    if EnvConfig.DB_PORT and "," not in server_str and "\\" not in server_str:
        server_str = f"{server_str},{EnvConfig.DB_PORT}"

    odbc_parts = [
        f"DRIVER={{{driver_name}}}",
        f"SERVER={_escape_odbc_val(server_str)}",
        f"DATABASE={_escape_odbc_val(EnvConfig.DB_NAME)}",
        "Connection Timeout=15",
    ]
    if EnvConfig.DB_USER and EnvConfig.DB_PASSWORD:
        odbc_parts.append(f"UID={_escape_odbc_val(EnvConfig.DB_USER)}")
        odbc_parts.append(f"PWD={_escape_odbc_val(EnvConfig.DB_PASSWORD)}")
    else:
        # Autenticacion integrada de Windows si no se configuran usuario y clave
        odbc_parts.append("Trusted_Connection=yes")

    if any(k in driver_name for k in ("ODBC Driver", "Native Client")):
        trust_cert = "yes" if EnvConfig.DB_TRUST_CERT else "no"
        odbc_parts.append(f"TrustServerCertificate={trust_cert}")
    params = urllib.parse.quote_plus(";".join(odbc_parts) + ";")
    return f"mssql+pyodbc:///?odbc_connect={params}"


def create_app_engine() -> Engine:
    sqlserver_url = build_sqlserver_url()
    if not sqlserver_url:
        raise ValueError("Configuración de SQL Server incompleta en .env (se requiere al menos DB_SERVER y DB_NAME)")

    connect_args = {"timeout": 15} if sqlserver_url.startswith("mssql+pyodbc") else {}
    try:
        eng = create_engine(
            sqlserver_url,
            pool_pre_ping=True,
            pool_recycle=1800,
            fast_executemany=True,
            connect_args=connect_args,
        )
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
        logger.info("Conectado exitosamente a SQL Server: %s (%s)", EnvConfig.DB_NAME, EnvConfig.DB_SERVER)
        return eng
    except Exception as exc:
        logger.error("No se pudo conectar a SQL Server en %s:%s/%s: %s", EnvConfig.DB_SERVER, EnvConfig.DB_PORT, EnvConfig.DB_NAME, exc)
        raise ConnectionError(
            f"Fallo de conexión a SQL Server ({EnvConfig.DB_SERVER}:{EnvConfig.DB_PORT}/{EnvConfig.DB_NAME}). "
            "Verifique que la VPN esté activa y que el servidor sea accesible."
        ) from exc


def get_engine() -> Engine:
    global _engine
    with _ENGINE_LOCK:
        if _engine is None:
            _engine = create_app_engine()
        return _engine


def set_engine(eng: Engine | None) -> None:
    global _engine, _session_factory
    with _ENGINE_LOCK:
        old_engine = _engine
        _engine = eng
        _session_factory = None
    if old_engine is not None and old_engine is not eng:
        try:
            old_engine.dispose()
        except Exception:
            pass


class _LazyEngine:
    def __getattr__(self, name: str) -> Any:
        return getattr(get_engine(), name)


engine: Engine = _LazyEngine()  # type: ignore


def get_session_factory() -> sessionmaker[Session]:
    global _session_factory
    with _ENGINE_LOCK:
        if _session_factory is None:
            _session_factory = sessionmaker(bind=get_engine(), autoflush=False, autocommit=False)
        return _session_factory


@contextmanager
def get_session() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
