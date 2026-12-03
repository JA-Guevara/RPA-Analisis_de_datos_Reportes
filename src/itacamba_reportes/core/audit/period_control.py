from __future__ import annotations

import logging
import threading
from datetime import date, datetime
from typing import Any

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, Numeric, String, inspect, text
from sqlalchemy.engine import Engine

from itacamba_reportes.core.db.base import Base, TimestampsMixin
from itacamba_reportes.core.db.connection import get_engine

logger = logging.getLogger(__name__)

_HISTORIAL_DIRTY_LOCK = threading.Lock()
_PENDING_HISTORIAL_PERIODS: set[tuple[int, int]] = set()


class PeriodControlModel(Base, TimestampsMixin):
    __tablename__ = "etl_period_control"
    __table_args__ = (
        Index("ix_etl_period_control_anio_mes", "anio", "mes", unique=True),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    anio = Column(Integer, nullable=False)
    mes = Column(Integer, nullable=False)
    status = Column(String(20), nullable=False, default="OPEN")
    is_active_month = Column(Boolean, nullable=False, default=False)

    ventas_rows = Column(Integer, nullable=False, default=0)
    ventas_ton = Column(Numeric(18, 4), nullable=False, default=0)
    ventas_ingreso = Column(Numeric(18, 4), nullable=False, default=0)

    despacho_rows = Column(Integer, nullable=False, default=0)
    despacho_ton = Column(Numeric(18, 4), nullable=False, default=0)
    despacho_traslados_ton = Column(Numeric(18, 4), nullable=False, default=0)

    last_run_at = Column(DateTime, nullable=True)
    closed_at = Column(DateTime, nullable=True)
    notes = Column(String(500), nullable=True)


# Bitacora de avance diario por fecha de corte vencida sin duplicar hechos
class DailyControlModel(Base, TimestampsMixin):

    __tablename__ = "etl_daily_control"
    __table_args__ = (
        Index("ix_etl_daily_control_fecha_corte", "fecha_corte", unique=True),
        Index("ix_etl_daily_control_anio_mes", "anio", "mes"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    fecha_corte = Column(DateTime, nullable=False)
    anio = Column(Integer, nullable=False)
    mes = Column(Integer, nullable=False)

    ventas_rows = Column(Integer, nullable=False, default=0)
    ventas_ton = Column(Numeric(18, 4), nullable=False, default=0)
    ventas_ingreso = Column(Numeric(18, 4), nullable=False, default=0)

    despacho_rows = Column(Integer, nullable=False, default=0)
    despacho_ton = Column(Numeric(18, 4), nullable=False, default=0)
    despacho_traslados_ton = Column(Numeric(18, 4), nullable=False, default=0)

    proyeccion_ton = Column(Numeric(18, 4), nullable=False, default=0)
    executed_at = Column(DateTime, nullable=False)


def mark_historial_export_needed(period: tuple[int, int]) -> None:
    with _HISTORIAL_DIRTY_LOCK:
        _PENDING_HISTORIAL_PERIODS.add((int(period[0]), int(period[1])))


def consume_historial_export_periods() -> list[tuple[int, int]]:
    with _HISTORIAL_DIRTY_LOCK:
        items = sorted(_PENDING_HISTORIAL_PERIODS)
        _PENDING_HISTORIAL_PERIODS.clear()
        return items


def reset_pending_historial_export() -> None:
    with _HISTORIAL_DIRTY_LOCK:
        _PENDING_HISTORIAL_PERIODS.clear()


def infer_dominant_period(table_name: str, eng: Engine | None = None, where_sql: str = "") -> tuple[int, int] | None:
    db_eng = eng or get_engine()
    insp = inspect(db_eng)
    if not insp.has_table(table_name):
        return None
    clause = f"WHERE anio IS NOT NULL AND mes IS NOT NULL{(' AND ' + where_sql) if where_sql else ''}"
    sql = (
        f"SELECT anio, mes, COUNT(*) AS cnt FROM [{table_name}] "
        f"{clause} GROUP BY anio, mes ORDER BY cnt DESC, anio DESC, mes DESC"
    )
    with db_eng.connect() as conn:
        row = conn.execute(text(sql)).fetchone()
    if not row or row[0] is None or row[1] is None:
        return None
    return int(row[0]), int(row[1])


def get_latest_period(table_name: str, eng: Engine | None = None) -> tuple[int, int] | None:
    db_eng = eng or get_engine()
    if not inspect(db_eng).has_table(table_name):
        return None
    with db_eng.connect() as conn:
        row = conn.execute(
            text(
                f"SELECT anio, mes FROM [{table_name}] "
                "WHERE anio IS NOT NULL AND mes IS NOT NULL "
                "ORDER BY anio DESC, mes DESC"
            )
        ).fetchone()
    if not row or row[0] is None or row[1] is None:
        return None
    return int(row[0]), int(row[1])


def get_active_period(eng: Engine | None = None) -> tuple[int, int] | None:
    db_eng = eng or get_engine()
    insp = inspect(db_eng)
    if insp.has_table("etl_period_control"):
        with db_eng.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT anio, mes FROM [etl_period_control] "
                    "WHERE is_active_month = 1 ORDER BY anio DESC, mes DESC"
                )
            ).fetchone()
            if row and row[0] is not None and row[1] is not None:
                return int(row[0]), int(row[1])
            row_open = conn.execute(
                text(
                    "SELECT anio, mes FROM [etl_period_control] "
                    "WHERE status <> 'CLOSED' ORDER BY anio DESC, mes DESC"
                )
            ).fetchone()
            if row_open and row_open[0] is not None and row_open[1] is not None:
                return int(row_open[0]), int(row_open[1])

    v_per = get_latest_period("int_ventas_bi", db_eng)
    d_per = get_latest_period("int_despacho_bi", db_eng)
    candidates = [p for p in (v_per, d_per) if p is not None]
    return max(candidates) if candidates else None


def resolve_export_period_clause(
    table_name: str,
    *,
    anio: int | None = None,
    mes: int | None = None,
    include_all_history: bool = False,
    eng: Engine | None = None,
) -> tuple[str, dict[str, Any]]:
    # Resuelve el filtro WHERE para leer mes en curso vs acumulado completo en tabla unica
    if anio is not None and mes is not None:
        return "WHERE anio = :anio AND mes = :mes", {"anio": int(anio), "mes": int(mes)}
    if include_all_history:
        return "", {}
    target = get_active_period(eng) or get_latest_period(table_name, eng=eng)
    if target is not None:
        return "WHERE anio = :anio AND mes = :mes", {"anio": int(target[0]), "mes": int(target[1])}
    return "", {}


def ensure_period_writable(
    anio: int,
    mes: int,
    *,
    eng: Engine | None = None,
    conn: Any | None = None,
) -> None:
    # Aborta cualquier reescritura automatica si el periodo esta cerrado (CLOSED)
    if conn is not None:
        insp = inspect(conn)
        if not insp.has_table("etl_period_control"):
            return
        row = conn.execute(
            text("SELECT status FROM [etl_period_control] WHERE anio = :y AND mes = :m"),
            {"y": int(anio), "m": int(mes)},
        ).fetchone()
    else:
        db_eng = eng or get_engine()
        if not inspect(db_eng).has_table("etl_period_control"):
            return
        with db_eng.connect() as local_conn:
            row = local_conn.execute(
                text("SELECT status FROM [etl_period_control] WHERE anio = :y AND mes = :m"),
                {"y": int(anio), "m": int(mes)},
            ).fetchone()

    if row and str(row[0]).upper() == "CLOSED":
        raise RuntimeError(
            f"El período {int(anio):04d}-{int(mes):02d} está CERRADO (CLOSED) en etl_period_control "
            "y protegido contra sobrescritura automática."
        )


def _upsert_period_control_row(
    conn: Any,
    anio: int,
    mes: int,
    *,
    status: str | None = None,
    is_active_month: bool | None = None,
    ventas_metrics: tuple[int, float, float] | None = None,
    despacho_metrics: tuple[int, float, float] | None = None,
    last_run_at: datetime | None = None,
    closed_at: datetime | None = None,
    notes: str | None = None,
) -> None:
    existing = conn.execute(
        text("SELECT id, status FROM [etl_period_control] WHERE anio = :y AND mes = :m"),
        {"y": anio, "m": mes},
    ).fetchone()
    now = datetime.now().replace(microsecond=0)

    if is_active_month is True:
        conn.execute(
            text("UPDATE [etl_period_control] SET is_active_month = 0 WHERE anio <> :y OR mes <> :m"),
            {"y": anio, "m": mes},
        )

    if existing is None:
        v_r, v_t, v_i = ventas_metrics or (0, 0.0, 0.0)
        d_r, d_t, d_tr = despacho_metrics or (0, 0.0, 0.0)
        conn.execute(
            text(
                "INSERT INTO [etl_period_control] ("
                "anio, mes, status, is_active_month, "
                "ventas_rows, ventas_ton, ventas_ingreso, "
                "despacho_rows, despacho_ton, despacho_traslados_ton, "
                "last_run_at, closed_at, notes"
                ") VALUES ("
                ":y, :m, :status, :active, "
                ":vr, :vt, :vi, :dr, :dt, :dtr, "
                ":last_run, :closed_at, :notes"
                ")"
            ),
            {
                "y": anio,
                "m": mes,
                "status": status or "OPEN",
                "active": 1 if is_active_month else 0,
                "vr": int(v_r),
                "vt": float(v_t),
                "vi": float(v_i),
                "dr": int(d_r),
                "dt": float(d_t),
                "dtr": float(d_tr),
                "last_run": last_run_at or now,
                "closed_at": closed_at,
                "notes": notes,
            },
        )
        return

    sets = ["updated_at = :now"]
    params: dict[str, Any] = {"y": anio, "m": mes, "now": now}
    if status is not None:
        sets.append("status = :status")
        params["status"] = status
    if is_active_month is not None:
        sets.append("is_active_month = :active")
        params["active"] = 1 if is_active_month else 0
    if ventas_metrics is not None:
        sets.extend(["ventas_rows = :vr", "ventas_ton = :vt", "ventas_ingreso = :vi"])
        params["vr"], params["vt"], params["vi"] = int(ventas_metrics[0]), float(ventas_metrics[1]), float(ventas_metrics[2])
    if despacho_metrics is not None:
        sets.extend(["despacho_rows = :dr", "despacho_ton = :dt", "despacho_traslados_ton = :dtr"])
        params["dr"], params["dt"], params["dtr"] = int(despacho_metrics[0]), float(despacho_metrics[1]), float(despacho_metrics[2])
    if last_run_at is not None:
        sets.append("last_run_at = :last_run")
        params["last_run"] = last_run_at
    if closed_at is not None:
        sets.append("closed_at = :closed_at")
        params["closed_at"] = closed_at
    if notes is not None:
        sets.append("notes = :notes")
        params["notes"] = notes

    conn.execute(text(f"UPDATE [etl_period_control] SET {', '.join(sets)} WHERE anio = :y AND mes = :m"), params)


def _fetch_sales_metrics(conn: Any, table_name: str, anio: int, mes: int, extra_where: str = "") -> tuple[int, float, float]:
    extra = f" AND {extra_where}" if extra_where else ""
    row = conn.execute(
        text(
            f"SELECT COUNT(*), COALESCE(SUM(volumen_toneladas), 0), COALESCE(SUM(ingreso_bruto), 0) "
            f"FROM [{table_name}] WHERE anio = :y AND mes = :m{extra}"
        ),
        {"y": anio, "m": mes},
    ).fetchone()
    return (int(row[0] or 0), float(row[1] or 0.0), float(row[2] or 0.0)) if row else (0, 0.0, 0.0)


def _fetch_dispatch_metrics(conn: Any, table_name: str, anio: int, mes: int) -> tuple[int, float, float]:
    row = conn.execute(
        text(
            f"SELECT COUNT(*), COALESCE(SUM(despacho_t), 0), COALESCE(SUM(traslados_t), 0) "
            f"FROM [{table_name}] WHERE anio = :y AND mes = :m"
        ),
        {"y": anio, "m": mes},
    ).fetchone()
    return (int(row[0] or 0), float(row[1] or 0.0), float(row[2] or 0.0)) if row else (0, 0.0, 0.0)


def _fetch_projection_total(conn: Any) -> float:
    row = conn.execute(text("SELECT COALESCE(SUM(proyeccion), 0) FROM [int_despacho_mes]")).fetchone()
    return float(row[0] or 0.0) if row else 0.0


def consolidate_month_to_history(
    anio: int,
    mes: int,
    *,
    close_period: bool = True,
    notes: str | None = None,
    eng: Engine | None = None,
) -> dict[str, Any]:
    # Cierra y audita el periodo indicado directamente sobre las tablas acumulativas
    db_eng = eng or get_engine()
    insp = inspect(db_eng)
    has_ventas = insp.has_table("int_ventas_bi")
    has_despacho = insp.has_table("int_despacho_bi")
    has_period_ctrl = insp.has_table("etl_period_control")

    if not (has_ventas or has_despacho):
        return {"anio": anio, "mes": mes, "ventas_rows": 0, "despacho_rows": 0, "consolidated": False}

    now = datetime.now().replace(microsecond=0)
    with db_eng.begin() as conn:
        v_metrics = _fetch_sales_metrics(conn, "int_ventas_bi", anio, mes) if has_ventas else (0, 0.0, 0.0)
        d_metrics = _fetch_dispatch_metrics(conn, "int_despacho_bi", anio, mes) if has_despacho else (0, 0.0, 0.0)

        if has_period_ctrl:
            _upsert_period_control_row(
                conn,
                anio,
                mes,
                status="CLOSED" if close_period else "OPEN",
                is_active_month=False if close_period else None,
                ventas_metrics=v_metrics,
                despacho_metrics=d_metrics,
                closed_at=now if close_period else None,
                notes=notes,
            )

    has_data = v_metrics[0] > 0 or d_metrics[0] > 0
    if has_data:
        mark_historial_export_needed((anio, mes))
        logger.info(
            "Período %04d-%02d cerrado en BD: int_ventas_bi=%d filas (%.2f t) | int_despacho_bi=%d filas (%.2f t)",
            anio,
            mes,
            v_metrics[0],
            v_metrics[1],
            d_metrics[0],
            d_metrics[1],
        )

    return {
        "anio": anio,
        "mes": mes,
        "ventas_rows": v_metrics[0],
        "despacho_rows": d_metrics[0],
        "hist_ventas_total": v_metrics[0],
        "hist_despacho_total": d_metrics[0],
        "consolidated": bool(has_data),
    }


def prepare_period_transition(
    target_anio: int,
    target_mes: int,
    *,
    is_closure: bool = False,
    eng: Engine | None = None,
) -> tuple[int, int] | None:
    # Protege meses cerrados y sella automaticamente meses abiertos previos al cambiar de mes
    db_eng = eng or get_engine()
    insp = inspect(db_eng)
    has_int_ventas = insp.has_table("int_ventas_bi")
    has_int_despacho = insp.has_table("int_despacho_bi")
    has_period_ctrl = insp.has_table("etl_period_control")

    # 1. Candado estricto: jamás sobrescribir un período ya marcado CLOSED
    ensure_period_writable(target_anio, target_mes, eng=db_eng)

    candidate_periods: set[tuple[int, int]] = set()
    with db_eng.connect() as conn:
        if has_int_ventas:
            for r in conn.execute(
                text("SELECT DISTINCT anio, mes FROM [int_ventas_bi] WHERE anio IS NOT NULL AND mes IS NOT NULL")
            ).fetchall():
                candidate_periods.add((int(r[0]), int(r[1])))
        if has_int_despacho:
            for r in conn.execute(
                text("SELECT DISTINCT anio, mes FROM [int_despacho_bi] WHERE anio IS NOT NULL AND mes IS NOT NULL")
            ).fetchall():
                candidate_periods.add((int(r[0]), int(r[1])))
        if has_period_ctrl:
            for r in conn.execute(
                text("SELECT anio, mes FROM [etl_period_control] WHERE status <> 'CLOSED' OR status IS NULL")
            ).fetchall():
                candidate_periods.add((int(r[0]), int(r[1])))

    promoted: tuple[int, int] | None = None
    target_key = (int(target_anio), int(target_mes))

    for prev_y, prev_m in sorted(candidate_periods):
        if (prev_y, prev_m) >= target_key:
            continue

        already_closed = False
        if has_period_ctrl:
            with db_eng.connect() as conn:
                row = conn.execute(
                    text("SELECT status FROM [etl_period_control] WHERE anio = :y AND mes = :m"),
                    {"y": prev_y, "m": prev_m},
                ).fetchone()
                if row and str(row[0]).upper() == "CLOSED":
                    already_closed = True

        if not already_closed:
            logger.info(
                "Cambio de mes detectado (%04d-%02d -> %04d-%02d): sellando %04d-%02d como CLOSED sin tocar sus filas...",
                prev_y,
                prev_m,
                target_anio,
                target_mes,
                prev_y,
                prev_m,
            )
            consolidate_month_to_history(
                prev_y,
                prev_m,
                close_period=True,
                notes=f"Cierre automático al iniciar {target_anio:04d}-{target_mes:02d}",
                eng=db_eng,
            )
            promoted = (prev_y, prev_m)

    if has_period_ctrl:
        active_now = get_active_period(db_eng)
        set_active = (active_now is None or target_key >= active_now) and not is_closure
        with db_eng.begin() as conn:
            # Durante la corrida (incluso en cierre de mes), el período queda OPEN hasta sellarse al final
            _upsert_period_control_row(
                conn,
                int(target_anio),
                int(target_mes),
                status="OPEN",
                is_active_month=True if set_active else None,
                last_run_at=datetime.now().replace(microsecond=0),
            )

    return promoted


def update_open_period_metrics(
    anio: int,
    mes: int,
    *,
    eng: Engine | None = None,
) -> None:
    db_eng = eng or get_engine()
    insp = inspect(db_eng)
    if not insp.has_table("etl_period_control"):
        return

    has_int_ventas = insp.has_table("int_ventas_bi")
    has_int_despacho = insp.has_table("int_despacho_bi")

    with db_eng.begin() as conn:
        v_metrics = _fetch_sales_metrics(conn, "int_ventas_bi", anio, mes) if has_int_ventas else None
        d_metrics = _fetch_dispatch_metrics(conn, "int_despacho_bi", anio, mes) if has_int_despacho else None
        _upsert_period_control_row(
            conn,
            anio,
            mes,
            ventas_metrics=v_metrics if v_metrics and v_metrics[0] > 0 else None,
            despacho_metrics=d_metrics if d_metrics and d_metrics[0] > 0 else None,
            last_run_at=datetime.now().replace(microsecond=0),
        )


def _normalize_cutoff_datetime(corte_fecha: date | datetime | str | None) -> datetime:
    if isinstance(corte_fecha, datetime):
        return corte_fecha.replace(hour=0, minute=0, second=0, microsecond=0)
    if isinstance(corte_fecha, date):
        return datetime(corte_fecha.year, corte_fecha.month, corte_fecha.day)
    if isinstance(corte_fecha, str) and corte_fecha.strip():
        parsed = date.fromisoformat(corte_fecha.strip()[:10])
        return datetime(parsed.year, parsed.month, parsed.day)
    now = datetime.now()
    return datetime(now.year, now.month, now.day)


def record_daily_snapshot(
    corte_fecha: date | datetime | str | None = None,
    *,
    anio: int | None = None,
    mes: int | None = None,
    eng: Engine | None = None,
) -> dict[str, Any]:
    # Registra o actualiza en etl_daily_control la foto de cierre del dia vencido
    db_eng = eng or get_engine()
    insp = inspect(db_eng)
    if not insp.has_table("etl_daily_control"):
        return {"recorded": False}

    cutoff_dt = _normalize_cutoff_datetime(corte_fecha)
    if anio is not None and mes is not None:
        target_y, target_m = int(anio), int(mes)
    else:
        active = get_active_period(db_eng)
        target_y, target_m = active if active is not None else (cutoff_dt.year, cutoff_dt.month)

    has_ventas = insp.has_table("int_ventas_bi")
    has_despacho = insp.has_table("int_despacho_bi")
    has_dmes = insp.has_table("int_despacho_mes")
    now = datetime.now().replace(microsecond=0)

    with db_eng.begin() as conn:
        v_r, v_t, v_i = _fetch_sales_metrics(conn, "int_ventas_bi", target_y, target_m) if has_ventas else (0, 0.0, 0.0)
        d_r, d_t, d_tr = _fetch_dispatch_metrics(conn, "int_despacho_bi", target_y, target_m) if has_despacho else (0, 0.0, 0.0)
        p_t = _fetch_projection_total(conn) if has_dmes else 0.0

        existing = conn.execute(
            text("SELECT id FROM [etl_daily_control] WHERE fecha_corte = :fc"),
            {"fc": cutoff_dt},
        ).fetchone()

        params = {
            "fc": cutoff_dt,
            "y": target_y,
            "m": target_m,
            "vr": v_r,
            "vt": v_t,
            "vi": v_i,
            "dr": d_r,
            "dt": d_t,
            "dtr": d_tr,
            "pt": p_t,
            "now": now,
        }
        if existing is None:
            conn.execute(
                text(
                    "INSERT INTO [etl_daily_control] ("
                    "fecha_corte, anio, mes, ventas_rows, ventas_ton, ventas_ingreso, "
                    "despacho_rows, despacho_ton, despacho_traslados_ton, proyeccion_ton, executed_at"
                    ") VALUES (:fc, :y, :m, :vr, :vt, :vi, :dr, :dt, :dtr, :pt, :now)"
                ),
                params,
            )
        else:
            conn.execute(
                text(
                    "UPDATE [etl_daily_control] SET "
                    "anio = :y, mes = :m, ventas_rows = :vr, ventas_ton = :vt, ventas_ingreso = :vi, "
                    "despacho_rows = :dr, despacho_ton = :dt, despacho_traslados_ton = :dtr, "
                    "proyeccion_ton = :pt, executed_at = :now, updated_at = :now "
                    "WHERE fecha_corte = :fc"
                ),
                params,
            )

    logger.info(
        "Control diario registrado (%s | %04d-%02d): ventas=%.2f t (%d filas) | despacho=%.2f t | proyeccion=%.2f t",
        cutoff_dt.strftime("%Y-%m-%d"),
        target_y,
        target_m,
        v_t,
        v_r,
        d_t,
        p_t,
    )
    return {
        "recorded": True,
        "fecha_corte": cutoff_dt.strftime("%Y-%m-%d"),
        "anio": target_y,
        "mes": target_m,
        "ventas_rows": v_r,
        "ventas_ton": v_t,
        "ventas_ingreso": v_i,
        "despacho_rows": d_r,
        "despacho_ton": d_t,
        "despacho_traslados_ton": d_tr,
        "proyeccion_ton": p_t,
    }
