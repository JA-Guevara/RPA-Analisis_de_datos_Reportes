from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, TypeVar

from dotenv import dotenv_values, load_dotenv

_PROJECT_ROOT: Path = Path(__file__).resolve().parents[3]
_DEFAULT_ENV_FILE: Path = _PROJECT_ROOT / ".env"
if _DEFAULT_ENV_FILE.exists():
    load_dotenv(_DEFAULT_ENV_FILE)
else:
    load_dotenv()

T = TypeVar("T")

PROJECT_ROOT: Path = _PROJECT_ROOT
STATE_PATH: Path = PROJECT_ROOT / "storage" / "state" / "pipeline_state.json"
LOG_PATH: Path = PROJECT_ROOT / "storage" / "logs"

EXCEL_FILE_SUFFIXES: frozenset[str] = frozenset({".xlsx", ".xlsm", ".xlsb", ".xls"})

SEPARATED_ROUTE_KEYS: tuple[str, ...] = (
    "PATH_IN_REFERENCIAS",
    "PATH_IN_PROYECCION",
    "PATH_IN_CARTERA",
    "PATH_IN_GD20",
    "PATH_IN_QUERY",
    "PATH_HISTORIAL_VENTAS",
    "PATH_OUT_VENTAS",
    "PATH_OUT_DESPACHO_MES",
)

_SYNCED_ENV_KEYS: tuple[str, ...] = (
    *SEPARATED_ROUTE_KEYS,
    "PATH_OUT_TABLAS_INFORME",
    "PATH_INSUMOS_FIJOS",
    "PATH_INSUMOS_DINAMICOS",
    "PATH_REPORTES_SALIDA",
    "PATH_LOGS_STORAGE",
    "LOG_PATH",
    "DATA_PATH",
    "EXPORT_PATH",
    "SAP_LOGON_PATH",
    "SAP_URL",
    "SAP_AMBIENT",
    "SAP_SISTEMA",
    "SAP_SYSTEM",
    "SAP_USER",
    "SAP_USUARIO",
    "SAP_PASSWORD",
    "SAP_MANDANTE",
    "SAP_IDIOMA",
    "DATABASE_URL",
    "DB_SERVER",
    "DB_PORT",
    "DB_NAME",
    "DB_USER",
    "DB_PASSWORD",
    "DB_DRIVER",
    "DB_TRUST_CERT",
    "MAIL_WEBHOOK_URL",
    "MAIL_WEBHOOK_KEY",
    "MAIL_WEBHOOK_TIMEOUT",
    "MAIL_SOPORTE",
    "MAIL_COPIA_SOPORTE",
    "MAIL_GENERAL",
    "MAIL_COPIA_GENERAL",
    "MAIL_ALERT_ON_ERROR",
    "DIAS_GRACIA_CIERRE",
    "SCHEMA_AUTO_MIGRATE",
    "PROYECCION_MES",
    "VENTAS_EXCEL_ANIOS_ATRAS",
    "EXPORT_HISTORIAL_AUTOMATICO",
    "SAP_F8_TIMEOUT_SECONDS",
)


def is_excel_filepath(path: Path) -> bool:
    return path.suffix.lower() in EXCEL_FILE_SUFFIXES


def _get_env(name: str, default: Any = None, cast: Callable[[str], T] | None = None) -> Any:
    value = os.getenv(name, default)
    if value is None or value == "":
        return default
    if cast is None:
        return value
    try:
        return cast(value)
    except Exception as exc:
        raise ValueError(f"Valor invalido para variable de entorno '{name}': {value}") from exc


def _get_bool(name: str, default: str = "false") -> bool:
    value = str(os.getenv(name, default)).strip().lower()
    return value in {"1", "true", "yes", "y", "on"}


def _resolve_env_path(key: str) -> Path | None:
    value = (os.getenv(key) or "").strip()
    return Path(value) if value else None


def _get_optional_nonneg_int(name: str, default: int | None) -> int | None:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    cleaned = str(raw).strip().lower()
    if cleaned in {"all", "todos", "full", "none", "-1"}:
        return None
    try:
        val = int(cleaned)
    except Exception as exc:
        raise ValueError(f"Valor invalido para variable de entorno '{name}': {raw}") from exc
    return None if val < 0 else val


class EnvConfig:
    PROJECT_ROOT: Path = _PROJECT_ROOT

    # Rutas separadas por archivo/flujo (prioritarias en .env; aceptan carpeta o archivo exacto)
    IN_REFERENCIAS_PATH: Path | None = _resolve_env_path("PATH_IN_REFERENCIAS")
    IN_PROYECCION_PATH: Path | None = _resolve_env_path("PATH_IN_PROYECCION")
    IN_CARTERA_PATH: Path | None = _resolve_env_path("PATH_IN_CARTERA")
    IN_GD20_PATH: Path | None = _resolve_env_path("PATH_IN_GD20")
    IN_QUERY_PATH: Path | None = _resolve_env_path("PATH_IN_QUERY")
    HISTORIAL_VENTAS_PATH: Path | None = _resolve_env_path("PATH_HISTORIAL_VENTAS")
    OUT_VENTAS_PATH: Path | None = _resolve_env_path("PATH_OUT_VENTAS")
    OUT_DESPACHO_MES_PATH: Path | None = _resolve_env_path("PATH_OUT_DESPACHO_MES")
    OUT_TABLAS_INFORME_PATH: Path | None = _resolve_env_path("PATH_OUT_TABLAS_INFORME")

    # Respaldo opcional si un entorno aun usa las 3 carpetas generales en .env
    DATA_PATH: Path | None = None
    FIXED_INPUTS_PATH: Path | None = _resolve_env_path("PATH_INSUMOS_FIJOS")
    DYNAMIC_INPUTS_PATH: Path | None = _resolve_env_path("PATH_INSUMOS_DINAMICOS")
    LOG_PATH: Path = _resolve_env_path("PATH_LOGS_STORAGE") or _resolve_env_path("LOG_PATH") or LOG_PATH
    REPORTS_OUTPUT_PATH: Path | None = _resolve_env_path("PATH_REPORTES_SALIDA")
    EXPORT_PATH: Path | None = REPORTS_OUTPUT_PATH

    DATABASE_URL: str | None = _get_env("DATABASE_URL")
    DB_SERVER: str | None = _get_env("DB_SERVER")
    DB_PORT: int = _get_env("DB_PORT", default=1433, cast=int)
    DB_NAME: str | None = _get_env("DB_NAME")
    DB_USER: str | None = _get_env("DB_USER")
    DB_PASSWORD: str | None = _get_env("DB_PASSWORD")
    DB_DRIVER: str = _get_env("DB_DRIVER", default="auto")
    DB_TRUST_CERT: bool = _get_bool("DB_TRUST_CERT", default="yes")

    # SAP GUI Scripting & RPA (definidos en .env)
    SAP_LOGON_PATH: str = str(_get_env("SAP_LOGON_PATH", default=_get_env("SAP_URL", default="")) or "").strip()
    SAP_AMBIENT: str = str(_get_env("SAP_AMBIENT", default="") or "").strip()
    SAP_SISTEMA: str = str(_get_env("SAP_SISTEMA", default=_get_env("SAP_SYSTEM", default="")) or "").strip()
    SAP_USER: str | None = _get_env("SAP_USER", default=_get_env("SAP_USUARIO"))
    SAP_PASSWORD: str | None = _get_env("SAP_PASSWORD")
    SAP_MANDANTE: str | None = _get_env("SAP_MANDANTE")
    SAP_IDIOMA: str | None = _get_env("SAP_IDIOMA")

    # Notificaciones por Webhook Power Automate
    MAIL_WEBHOOK_URL: str | None = _get_env("MAIL_WEBHOOK_URL")
    MAIL_WEBHOOK_KEY: str | None = _get_env("MAIL_WEBHOOK_KEY")
    MAIL_WEBHOOK_TIMEOUT: int = _get_env("MAIL_WEBHOOK_TIMEOUT", default=30, cast=int)
    MAIL_SOPORTE: str | None = _get_env("MAIL_SOPORTE")
    MAIL_COPIA_SOPORTE: str | None = _get_env("MAIL_COPIA_SOPORTE")
    MAIL_GENERAL: str | None = _get_env("MAIL_GENERAL")
    MAIL_COPIA_GENERAL: str | None = _get_env("MAIL_COPIA_GENERAL")
    MAIL_ALERT_ON_ERROR: bool = _get_bool("MAIL_ALERT_ON_ERROR", default="yes")

    # Control operativo y validaciones de cierre / esquema / proyeccion / exportacion
    DIAS_GRACIA_CIERRE: int = max(0, int(_get_env("DIAS_GRACIA_CIERRE", default=0, cast=int) or 0))
    SCHEMA_AUTO_MIGRATE: bool = _get_bool("SCHEMA_AUTO_MIGRATE", default="false")
    PROYECCION_MES: str | None = _get_env("PROYECCION_MES")
    VENTAS_EXCEL_ANIOS_ATRAS: int | None = _get_optional_nonneg_int("VENTAS_EXCEL_ANIOS_ATRAS", default=1)
    EXPORT_HISTORIAL_AUTOMATICO: bool = _get_bool("EXPORT_HISTORIAL_AUTOMATICO", default="false")
    SAP_F8_TIMEOUT_SECONDS: int = max(30, int(_get_env("SAP_F8_TIMEOUT_SECONDS", default=360, cast=int) or 360))

    @classmethod
    def _require_path_with_fallback(
        cls,
        primary: Path | None,
        fallback: Path | None,
        primary_key: str,
        fallback_key: str,
    ) -> Path:
        if primary is not None:
            return primary
        if fallback is not None:
            return fallback
        raise ValueError(
            f"La variable {primary_key} (o respaldo {fallback_key}) no está definida en el archivo .env."
        )

    @classmethod
    def _split_target_dir_and_name(
        cls,
        configured_path: Path,
        default_filename: str,
    ) -> tuple[Path, str]:
        if is_excel_filepath(configured_path):
            return configured_path.parent, configured_path.name
        return configured_path, default_filename

    @classmethod
    def require_referencias_path(cls) -> Path:
        return cls._require_path_with_fallback(
            cls.IN_REFERENCIAS_PATH, cls.FIXED_INPUTS_PATH, "PATH_IN_REFERENCIAS", "PATH_INSUMOS_FIJOS"
        )

    @classmethod
    def require_proyeccion_path(cls) -> Path:
        return cls._require_path_with_fallback(
            cls.IN_PROYECCION_PATH, cls.FIXED_INPUTS_PATH, "PATH_IN_PROYECCION", "PATH_INSUMOS_FIJOS"
        )

    @classmethod
    def require_cartera_path(cls) -> Path:
        return cls._require_path_with_fallback(
            cls.IN_CARTERA_PATH, cls.DYNAMIC_INPUTS_PATH, "PATH_IN_CARTERA", "PATH_INSUMOS_DINAMICOS"
        )

    @classmethod
    def require_gd20_path(cls) -> Path:
        return cls._require_path_with_fallback(
            cls.IN_GD20_PATH, cls.DYNAMIC_INPUTS_PATH, "PATH_IN_GD20", "PATH_INSUMOS_DINAMICOS"
        )

    @classmethod
    def require_query_path(cls) -> Path:
        return cls._require_path_with_fallback(
            cls.IN_QUERY_PATH, cls.DYNAMIC_INPUTS_PATH, "PATH_IN_QUERY", "PATH_INSUMOS_DINAMICOS"
        )

    @classmethod
    def resolve_sap_gd20_target(cls) -> tuple[Path, str]:
        return cls._split_target_dir_and_name(cls.require_gd20_path(), "GD20.xlsx")

    @classmethod
    def resolve_sap_query_target(cls) -> tuple[Path, str]:
        return cls._split_target_dir_and_name(cls.require_query_path(), "QUERY.xlsx")

    @classmethod
    def require_historial_ventas_target(cls) -> tuple[Path, str]:
        cfg = cls._require_path_with_fallback(
            cls.HISTORIAL_VENTAS_PATH, cls.FIXED_INPUTS_PATH, "PATH_HISTORIAL_VENTAS", "PATH_INSUMOS_FIJOS"
        )
        return cls._split_target_dir_and_name(cfg, "HISTORIAL VENTAS.xlsx")

    @classmethod
    def require_out_ventas_target(cls) -> tuple[Path, str]:
        cfg = cls._require_path_with_fallback(
            cls.OUT_VENTAS_PATH, cls.REPORTS_OUTPUT_PATH, "PATH_OUT_VENTAS", "PATH_REPORTES_SALIDA"
        )
        return cls._split_target_dir_and_name(cfg, "VENTAS.xlsx")

    @classmethod
    def require_out_despacho_mes_target(cls) -> tuple[Path, str]:
        cfg = cls._require_path_with_fallback(
            cls.OUT_DESPACHO_MES_PATH, cls.REPORTS_OUTPUT_PATH, "PATH_OUT_DESPACHO_MES", "PATH_REPORTES_SALIDA"
        )
        return cls._split_target_dir_and_name(cfg, "DESPACHO_MES.xlsx")

    @classmethod
    def require_out_tablas_informe_target(cls) -> tuple[Path, str]:
        if cls.OUT_TABLAS_INFORME_PATH is not None:
            return cls._split_target_dir_and_name(cls.OUT_TABLAS_INFORME_PATH, "TABLAS_INFORME_BOT.xlsx")
        if cls.OUT_DESPACHO_MES_PATH is not None:
            base_dir, _ = cls._split_target_dir_and_name(cls.OUT_DESPACHO_MES_PATH, "DESPACHO_MES.xlsx")
            return base_dir, "TABLAS_INFORME_BOT.xlsx"
        if cls.OUT_VENTAS_PATH is not None:
            base_dir, _ = cls._split_target_dir_and_name(cls.OUT_VENTAS_PATH, "VENTAS.xlsx")
            return base_dir, "TABLAS_INFORME_BOT.xlsx"
        cfg = cls.require_reports_output_path()
        return cls._split_target_dir_and_name(cfg, "TABLAS_INFORME_BOT.xlsx")

    @classmethod
    def require_fixed_inputs_path(cls) -> Path:
        if cls.FIXED_INPUTS_PATH is None:
            raise ValueError("La variable PATH_INSUMOS_FIJOS no está definida en el archivo .env.")
        return cls.FIXED_INPUTS_PATH

    @classmethod
    def require_dynamic_inputs_path(cls) -> Path:
        if cls.DYNAMIC_INPUTS_PATH is None:
            raise ValueError("La variable PATH_INSUMOS_DINAMICOS no está definida en el archivo .env.")
        return cls.DYNAMIC_INPUTS_PATH

    @classmethod
    def require_reports_output_path(cls) -> Path:
        if cls.REPORTS_OUTPUT_PATH is None:
            raise ValueError("La variable PATH_REPORTES_SALIDA no está definida en el archivo .env.")
        return cls.REPORTS_OUTPUT_PATH

    @classmethod
    def sync_from_env_file(cls, env_file: Path | str | None = None) -> None:
        target_env = Path(env_file) if env_file else _DEFAULT_ENV_FILE
        disk_values = dotenv_values(target_env) if target_env.exists() else {}
        for key in _SYNCED_ENV_KEYS:
            val = disk_values.get(key)
            if val is None or not str(val).strip():
                os.environ.pop(key, None)
        cls.reload(target_env if target_env.exists() else None)

    @classmethod
    def reload(cls, env_file: Path | str | None = None) -> None:
        target_env = Path(env_file) if env_file else _DEFAULT_ENV_FILE
        if target_env.exists():
            load_dotenv(target_env, override=True)
        cls.IN_REFERENCIAS_PATH = _resolve_env_path("PATH_IN_REFERENCIAS")
        cls.IN_PROYECCION_PATH = _resolve_env_path("PATH_IN_PROYECCION")
        cls.IN_CARTERA_PATH = _resolve_env_path("PATH_IN_CARTERA")
        cls.IN_GD20_PATH = _resolve_env_path("PATH_IN_GD20")
        cls.IN_QUERY_PATH = _resolve_env_path("PATH_IN_QUERY")
        cls.HISTORIAL_VENTAS_PATH = _resolve_env_path("PATH_HISTORIAL_VENTAS")
        cls.OUT_VENTAS_PATH = _resolve_env_path("PATH_OUT_VENTAS")
        cls.OUT_DESPACHO_MES_PATH = _resolve_env_path("PATH_OUT_DESPACHO_MES")
        cls.OUT_TABLAS_INFORME_PATH = _resolve_env_path("PATH_OUT_TABLAS_INFORME")
        cls.DATA_PATH = None
        cls.FIXED_INPUTS_PATH = _resolve_env_path("PATH_INSUMOS_FIJOS")
        cls.DYNAMIC_INPUTS_PATH = _resolve_env_path("PATH_INSUMOS_DINAMICOS")
        cls.LOG_PATH = _resolve_env_path("PATH_LOGS_STORAGE") or _resolve_env_path("LOG_PATH") or (_PROJECT_ROOT / "storage" / "logs")
        cls.REPORTS_OUTPUT_PATH = _resolve_env_path("PATH_REPORTES_SALIDA")
        cls.EXPORT_PATH = cls.REPORTS_OUTPUT_PATH
        cls.DATABASE_URL = _get_env("DATABASE_URL")
        cls.DB_SERVER = _get_env("DB_SERVER")
        cls.DB_PORT = _get_env("DB_PORT", default=1433, cast=int)
        cls.DB_NAME = _get_env("DB_NAME")
        cls.DB_USER = _get_env("DB_USER")
        cls.DB_PASSWORD = _get_env("DB_PASSWORD")
        cls.DB_DRIVER = _get_env("DB_DRIVER", default="auto")
        cls.DB_TRUST_CERT = _get_bool("DB_TRUST_CERT", default="yes")
        cls.SAP_LOGON_PATH = str(_get_env("SAP_LOGON_PATH", default=_get_env("SAP_URL", default="")) or "").strip()
        cls.SAP_AMBIENT = str(_get_env("SAP_AMBIENT", default="") or "").strip()
        cls.SAP_SISTEMA = str(_get_env("SAP_SISTEMA", default=_get_env("SAP_SYSTEM", default="")) or "").strip()
        cls.SAP_USER = _get_env("SAP_USER", default=_get_env("SAP_USUARIO"))
        cls.SAP_PASSWORD = _get_env("SAP_PASSWORD")
        cls.SAP_MANDANTE = _get_env("SAP_MANDANTE")
        cls.SAP_IDIOMA = _get_env("SAP_IDIOMA")
        cls.MAIL_WEBHOOK_URL = _get_env("MAIL_WEBHOOK_URL")
        cls.MAIL_WEBHOOK_KEY = _get_env("MAIL_WEBHOOK_KEY")
        cls.MAIL_WEBHOOK_TIMEOUT = _get_env("MAIL_WEBHOOK_TIMEOUT", default=30, cast=int)
        cls.MAIL_SOPORTE = _get_env("MAIL_SOPORTE")
        cls.MAIL_COPIA_SOPORTE = _get_env("MAIL_COPIA_SOPORTE")
        cls.MAIL_GENERAL = _get_env("MAIL_GENERAL")
        cls.MAIL_COPIA_GENERAL = _get_env("MAIL_COPIA_GENERAL")
        cls.MAIL_ALERT_ON_ERROR = _get_bool("MAIL_ALERT_ON_ERROR", default="yes")
        cls.DIAS_GRACIA_CIERRE = max(0, int(_get_env("DIAS_GRACIA_CIERRE", default=0, cast=int) or 0))
        cls.SCHEMA_AUTO_MIGRATE = _get_bool("SCHEMA_AUTO_MIGRATE", default="false")
        cls.PROYECCION_MES = _get_env("PROYECCION_MES")
        cls.VENTAS_EXCEL_ANIOS_ATRAS = _get_optional_nonneg_int("VENTAS_EXCEL_ANIOS_ATRAS", default=1)
        cls.EXPORT_HISTORIAL_AUTOMATICO = _get_bool("EXPORT_HISTORIAL_AUTOMATICO", default="false")
        cls.SAP_F8_TIMEOUT_SECONDS = max(30, int(_get_env("SAP_F8_TIMEOUT_SECONDS", default=360, cast=int) or 360))
