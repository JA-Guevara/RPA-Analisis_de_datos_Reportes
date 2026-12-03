from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

logger = logging.getLogger("itacamba_reportes.ui.bridge")

PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE_PATH = PROJECT_ROOT / ".env"
MAPPINGS_DIR = PROJECT_ROOT / "storage" / "mappings"
PROFILES_PATH = PROJECT_ROOT / "storage" / "execution_profiles.json"
SAP_TASKS_PATH = PROJECT_ROOT / "storage" / "sap_tasks.json"
CALENDAR_PATH = PROJECT_ROOT / "storage" / "execution_calendar.json"


class UiLogHandler(logging.Handler):
    # Handler de logging que captura todas las trazas del bot en tiempo real
    # y las deposita en una cola para enviarlas a la consola de la UI.

    def __init__(self, log_queue: queue.Queue[dict[str, Any]]) -> None:
        super().__init__()
        self.log_queue = log_queue
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            level = "error" if record.levelno >= logging.ERROR else ("info" if record.levelno >= logging.INFO else "debug")
            self.log_queue.put({
                "id": f"{record.created}_{record.msecs}",
                "hora": datetime.fromtimestamp(record.created).strftime("%H:%M:%S"),
                "tipo": level,
                "mensaje": record.getMessage(),
                "logger": record.name,
            })
        except Exception:
            self.handleError(record)


class BotBridge:
    # API de Python expuesta directamente al runtime de JavaScript en PyWebView.
    # Conecta la interfaz con la infraestructura REAL del bot: bases de datos,
    # archivos físicos en OneDrive, esquemas reales y trazas en vivo.

    def __init__(self) -> None:
        self._log_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._is_running = False
        self._sap_download_running = False
        self._sap_download_seq = 0
        self._sap_download_result: dict[str, Any] | None = None
        self._stop_requested = False
        self._scheduler_active = False
        self._execution_thread: threading.Thread | None = None
        self._schedule_lock = threading.RLock()
        self._schedule_stop = threading.Event()
        self._schedule_thread: threading.Thread | None = None
        self._schedule_jobs: list[dict[str, Any]] = []
        self._schedule_status: dict[str, Any] = {
            "active": False,
            "profile_name": None,
            "next_run": None,
            "current_run": None,
            "pending": 0,
            "completed": 0,
            "total": 0,
            "skipped": 0,
            "message": "Cronograma detenido",
        }

        self._execution_state: dict[str, Any] = {
            "is_running": False,
            "current_step": 1,
            "step_statuses": {1: "pending", 2: "pending", 3: "pending", 4: "pending", 5: "pending", 6: "pending"},
            "step_times": {1: "-", 2: "-", 3: "-", 4: "-", 5: "-", 6: "-"},
            "has_error": False,
            "error_message": None,
            "finished": False,
            "modo": "diaria",
        }

        # Conectar interceptor de logs en vivo
        self._log_handler = UiLogHandler(self._log_queue)
        logging.getLogger("itacamba_reportes").addHandler(self._log_handler)
        logging.getLogger().addHandler(self._log_handler)

    # -------------------------------------------------------------------------
    # 1. ESTADO INICIAL (100% REAL)
    # -------------------------------------------------------------------------
    def _resolve_storage_paths(self) -> dict[str, str]:
        from itacamba_reportes.core.settings import EnvConfig

        if ENV_FILE_PATH.exists():
            EnvConfig.sync_from_env_file(ENV_FILE_PATH)
        else:
            EnvConfig.reload(None)
        return {
            "PATH_IN_REFERENCIAS": str(EnvConfig.IN_REFERENCIAS_PATH) if EnvConfig.IN_REFERENCIAS_PATH else "",
            "PATH_IN_PROYECCION": str(EnvConfig.IN_PROYECCION_PATH) if EnvConfig.IN_PROYECCION_PATH else "",
            "PATH_IN_CARTERA": str(EnvConfig.IN_CARTERA_PATH) if EnvConfig.IN_CARTERA_PATH else "",
            "PATH_IN_GD20": str(EnvConfig.IN_GD20_PATH) if EnvConfig.IN_GD20_PATH else "",
            "PATH_IN_QUERY": str(EnvConfig.IN_QUERY_PATH) if EnvConfig.IN_QUERY_PATH else "",
            "PATH_HISTORIAL_VENTAS": str(EnvConfig.HISTORIAL_VENTAS_PATH) if EnvConfig.HISTORIAL_VENTAS_PATH else "",
            "PATH_OUT_VENTAS": str(EnvConfig.OUT_VENTAS_PATH) if EnvConfig.OUT_VENTAS_PATH else "",
            "PATH_OUT_DESPACHO_MES": str(EnvConfig.OUT_DESPACHO_MES_PATH) if EnvConfig.OUT_DESPACHO_MES_PATH else "",
            "PATH_INSUMOS_FIJOS": str(EnvConfig.FIXED_INPUTS_PATH) if EnvConfig.FIXED_INPUTS_PATH else "",
            "PATH_INSUMOS_DINAMICOS": str(EnvConfig.DYNAMIC_INPUTS_PATH) if EnvConfig.DYNAMIC_INPUTS_PATH else "",
            "PATH_REPORTES_SALIDA": str(EnvConfig.REPORTS_OUTPUT_PATH) if EnvConfig.REPORTS_OUTPUT_PATH else "",
            "PATH_LOGS_STORAGE": str(EnvConfig.LOG_PATH),
        }

    def _scan_unique_paths(self, path_strs: list[str]) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        for p_str in path_strs:
            if not p_str:
                continue
            for item in self._scan_directory_files(p_str):
                seen[str(item.get("ruta_completa") or item["nombre"])] = item
        items = list(seen.values())
        items.sort(key=lambda x: str(x.get("modificado") or ""), reverse=True)
        return items

    def get_initial_state(self) -> dict[str, Any]:
        # Obtiene la configuración real de .env, escanea los archivos existentes en disco
        # y extrae los esquemas de mapeo reales del bot.
        load_dotenv(ENV_FILE_PATH, override=True)
        env_vars = self._read_env_file()
        paths = self._resolve_storage_paths()

        archivos_por_clave = {
            key: self._scan_directory_files(paths[key])
            for key in (
                "PATH_IN_REFERENCIAS",
                "PATH_IN_PROYECCION",
                "PATH_IN_CARTERA",
                "PATH_IN_GD20",
                "PATH_IN_QUERY",
                "PATH_HISTORIAL_VENTAS",
                "PATH_OUT_VENTAS",
                "PATH_OUT_DESPACHO_MES",
            )
        }
        archivos_fijos = self._scan_unique_paths([
            paths["PATH_IN_REFERENCIAS"] or paths["PATH_INSUMOS_FIJOS"],
            paths["PATH_IN_PROYECCION"] or paths["PATH_INSUMOS_FIJOS"],
            paths["PATH_HISTORIAL_VENTAS"] or paths["PATH_INSUMOS_FIJOS"],
        ])
        archivos_dinamicos = self._scan_unique_paths([
            paths["PATH_IN_GD20"] or paths["PATH_INSUMOS_DINAMICOS"],
            paths["PATH_IN_QUERY"] or paths["PATH_INSUMOS_DINAMICOS"],
            paths["PATH_IN_CARTERA"] or paths["PATH_INSUMOS_DINAMICOS"],
        ])
        archivos_reportes = self._scan_unique_paths([
            paths["PATH_OUT_VENTAS"] or paths["PATH_REPORTES_SALIDA"],
            paths["PATH_OUT_DESPACHO_MES"] or paths["PATH_REPORTES_SALIDA"],
            paths["PATH_HISTORIAL_VENTAS"],
            paths["PATH_REPORTES_SALIDA"],
        ])

        return {
            "status": "ok",
            "env_vars": env_vars,
            "paths": paths,
            "archivos_por_clave": archivos_por_clave,
            "archivos_fijos": archivos_fijos,
            "archivos_dinamicos": archivos_dinamicos,
            "archivos_reportes": archivos_reportes,
            "mapeos_reales": self.get_real_mappings(),
            "scheduler_active": self._scheduler_active,
            "schedule_status": self.get_schedule_status(),
            "execution_profiles": self.get_execution_profiles(),
            "execution_calendar": self.get_execution_calendar(),
            "sap_tasks": self.get_sap_tasks(),
        }

    # -------------------------------------------------------------------------
    # 2. EJECUCIÓN REAL PASO A PASO (SIN SIMULACIONES FALSAS)
    # -------------------------------------------------------------------------
    def start_pipeline(self, params_json: str) -> dict[str, Any]:
        # Inicia el pipeline paso a paso en Python de forma real.
        # Si la conexión a SQL falla o un insumo falta, se detiene y reporta el error exacto.
        if self._is_running:
            return {"status": "busy", "message": "Ya hay una ejecución en curso"}

        try:
            params = json.loads(params_json) if isinstance(params_json, str) else params_json
        except Exception as exc:
            return {"status": "error", "message": f"Parámetros inválidos: {exc}"}

        self._stop_requested = False
        self._is_running = True
        self._execution_state = {
            "is_running": True,
            "current_step": 1,
            "step_statuses": {1: "running", 2: "pending", 3: "pending", 4: "pending", 5: "pending", 6: "pending"},
            "step_times": {1: "-", 2: "-", 3: "-", 4: "-", 5: "-", 6: "-"},
            "has_error": False,
            "error_message": None,
            "finished": False,
            "modo": params.get("modo", "diaria"),
        }

        self._log_queue.put({
            "id": str(time.time()),
            "hora": datetime.now().strftime("%H:%M:%S"),
            "tipo": "info",
            "mensaje": f"=== INICIANDO EJECUCIÓN REAL: Modo {params.get('modo', 'diaria').upper()} ===",
            "logger": "itacamba_reportes",
        })

        self._execution_thread = threading.Thread(
            target=self._run_pipeline_worker,
            args=(params,),
            daemon=True,
            name="RealPipelineWorker",
        )
        self._execution_thread.start()
        return {"status": "started", "message": "Pipeline iniciado en segundo plano"}

    def _run_pipeline_worker(self, params: dict[str, Any]) -> None:
        # Trabajador que ejecuta secuencialmente las 6 etapas reales del bot.
        from itacamba_reportes.core.audit.period_control import reset_pending_historial_export
        from itacamba_reportes.core.settings import EnvConfig

        reset_pending_historial_export()
        if ENV_FILE_PATH.exists():
            EnvConfig.sync_from_env_file(ENV_FILE_PATH)
        else:
            EnvConfig.reload(None)
        modo = params.get("modo", "diaria")
        corte_fecha = params.get("fechaHasta")
        fecha_desde = params.get("fechaDesde")
        incluir_hoy = bool(params.get("incluirHoy", False))
        descargar_sap = bool(params.get("descargarSap", False))
        is_fin_de_mes = (modo == "cierre")

        step1_label = "Verificación SQL y Descarga SAP" if descargar_sap else "Verificación SQL Server y Esquema"
        steps = [
            (1, step1_label, lambda: self._step_db_and_optional_sap(
                descargar_sap=descargar_sap,
                fecha_desde=fecha_desde,
                corte_fecha=corte_fecha,
                profile_id=params.get("configuracionId"),
            )),
            (2, "Insumos Fijos (Referencias y Proyección)", self._step_referencias),
            (3, "Cartera de Clientes", lambda: self._step_cartera(force=False)),
            (4, "Despachos (Query, Despacho BI y Mes)", lambda: self._step_query(
                is_fin_de_mes=is_fin_de_mes,
                corte_fecha=corte_fecha,
                incluir_hasta=incluir_hoy,
            )),
            (5, "GD20 Base Panel y Ventas BI", lambda: self._step_gd20(
                is_fin_de_mes=is_fin_de_mes,
                corte_fecha=corte_fecha,
                fecha_desde=fecha_desde,
                incluir_hasta=incluir_hoy,
            )),
            (6, "Exportación Reportes BI en Paralelo", lambda: self._step_exportaciones(
                corte_fecha=corte_fecha,
                is_fin_de_mes=is_fin_de_mes,
            )),
        ]

        try:
            for step_num, step_name, step_fn in steps:
                if self._stop_requested:
                    logger.warning("Ejecución cancelada por el usuario antes de iniciar el paso %d", step_num)
                    self._execution_state["has_error"] = True
                    self._execution_state["error_message"] = "Ejecución cancelada por el usuario"
                    self._execution_state["step_statuses"][step_num] = "pending"
                    break

                self._execution_state["current_step"] = step_num
                self._execution_state["step_statuses"][step_num] = "running"
                logger.info("--> Iniciando Paso %d: %s...", step_num, step_name)

                t_start = time.perf_counter()
                try:
                    step_fn()
                    elapsed = time.perf_counter() - t_start
                    self._execution_state["step_statuses"][step_num] = "success"
                    self._execution_state["step_times"][step_num] = f"{elapsed:.1f}s"
                    logger.info("✓ Paso %d [%s] completado con éxito en %.2fs", step_num, step_name, elapsed)
                except Exception as exc:
                    elapsed = time.perf_counter() - t_start
                    self._execution_state["step_statuses"][step_num] = "error"
                    self._execution_state["step_times"][step_num] = f"{elapsed:.1f}s"
                    self._execution_state["has_error"] = True
                    self._execution_state["error_message"] = f"Error en Paso {step_num} ({step_name}): {exc}"
                    logger.error("✕ FALLO CRÍTICO EN PASO %d (%s): %s", step_num, step_name, exc, exc_info=True)
                    try:
                        from itacamba_reportes.core.notifications import notify_error_alert_from_env
                        notify_error_alert_from_env(
                            stage=f"Paso {step_num}: {step_name}",
                            error_message=str(exc),
                            profile_name=str(params.get("configuracionId") or params.get("modo") or ""),
                            extra={
                                "Modo": modo,
                                "Fecha Desde": fecha_desde or "N/D",
                                "Corte": corte_fecha or "N/D",
                            },
                        )
                    except Exception as mail_exc:
                        logger.warning("No se pudo despachar alerta de error por Webhook: %s", mail_exc)
                    # Detener el flujo inmediatamente: no avanzar a los siguientes pasos falsamente
                    break

            if not self._execution_state["has_error"]:
                self._execution_state["finished"] = True
                logger.info("=== PIPELINE COMPLETADO EXITOSAMENTE CON TODOS LOS REPORTES ===")
        finally:
            self._is_running = False
            self._execution_state["is_running"] = False

    # Funciones de ejecución reales
    def _resolve_sap_config_dates(
        self,
        fecha_desde: str | None = None,
        corte_fecha: str | None = None,
        profile_id: str | None = None,
    ) -> tuple[str, str, str, str, str]:
        p_id = str(profile_id).split(":")[0] if profile_id else None
        if (not fecha_desde or not corte_fecha) and PROFILES_PATH.exists():
            profiles = self.get_execution_profiles()
            target_prof = next((p for p in profiles if p_id and str(p.get("id")) == p_id), None)
            if target_prof is None:
                target_prof = next((p for p in profiles if p.get("activa")), profiles[0] if profiles else None)
            if target_prof:
                fecha_desde = fecha_desde or target_prof.get("fechaDesde")
                corte_fecha = corte_fecha or target_prof.get("fechaHasta")
                if not fecha_desde and target_prof.get("mesEjecucion"):
                    fecha_desde = f"{target_prof['mesEjecucion']}-01"

        dt_hasta = datetime.now()
        if corte_fecha:
            try:
                dt_hasta = datetime.fromisoformat(str(corte_fecha))
            except ValueError:
                pass

        dt_desde = dt_hasta
        if fecha_desde:
            try:
                dt_desde = datetime.fromisoformat(str(fecha_desde))
            except ValueError:
                pass

        p_low = str(dt_desde.month)
        p_high = str(dt_hasta.month) if dt_hasta >= dt_desde else p_low
        y_low = str(dt_desde.year)
        y_high = str(dt_hasta.year) if dt_hasta >= dt_desde else y_low
        date_to_sap = dt_hasta.strftime("%d.%m.%Y")
        return p_low, p_high, y_low, y_high, date_to_sap

    def _resolve_sap_period_from_config(
        self,
        fecha_desde: str | None = None,
        corte_fecha: str | None = None,
        profile_id: str | None = None,
    ) -> tuple[str, str, str]:
        p_low, p_high, _y_low, _y_high, date_to_sap = self._resolve_sap_config_dates(
            fecha_desde=fecha_desde,
            corte_fecha=corte_fecha,
            profile_id=profile_id,
        )
        return p_low, p_high, date_to_sap

    def _step_db_verify(self) -> None:
        from itacamba_reportes.core.db.connection import get_engine, set_engine
        from itacamba_reportes.core.db.schema import ensure_schema_current
        from sqlalchemy import text

        try:
            eng = get_engine()
            with eng.connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception as first_exc:
            logger.warning("Conexión SQL en caché expiró (%s). Reiniciando pool y reintentando...", first_exc)
            set_engine(None)
            eng = get_engine()
            with eng.connect() as conn:
                conn.execute(text("SELECT 1"))
        ensure_schema_current()

    def _step_db_and_optional_sap(
        self,
        descargar_sap: bool = False,
        fecha_desde: str | None = None,
        corte_fecha: str | None = None,
        profile_id: str | None = None,
    ) -> None:
        self._step_db_verify()
        if descargar_sap:
            from itacamba_reportes.sap.actions import execute_download_all_sap

            p_low, p_high, y_low, y_high, date_to_query = self._resolve_sap_config_dates(
                fecha_desde=fecha_desde,
                corte_fecha=corte_fecha,
                profile_id=profile_id,
            )
            logger.info(
                "Ejecutando descarga previa automatizada en SAP (GD20 Ejercicio %s..%s, Período %s..%s + Query hasta %s)...",
                y_low,
                y_high,
                p_low,
                p_high,
                date_to_query,
            )
            from itacamba_reportes.core.settings import EnvConfig

            self._resolve_storage_paths()
            gd20_dir, _ = EnvConfig.resolve_sap_gd20_target()
            query_dir, _ = EnvConfig.resolve_sap_query_target()
            for label_key, sap_dir in (("PATH_IN_GD20", gd20_dir), ("PATH_IN_QUERY", query_dir)):
                try:
                    sap_dir.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise PermissionError(
                        f"SQL Server respondió bien, pero no se pudo acceder o crear la carpeta de {label_key} ('{sap_dir}') para descargar SAP: {exc}. "
                        "Verifica en Configuración (.env) que la ruta pertenezca al usuario actual de Windows y que OneDrive esté conectado."
                    ) from exc
            execute_download_all_sap(
                target_dir=None,
                period_gd20=p_low,
                period_high_gd20=p_high,
                year_gd20=y_low,
                year_high_gd20=y_high,
                date_to_query=date_to_query,
                close_at_end=True,
            )

    def _step_referencias(self) -> None:
        from itacamba_reportes.inputs.referencias.pipeline import run_pipeline as run_ref
        from itacamba_reportes.inputs.proyeccion.pipeline import run_pipeline as run_proy
        run_ref()
        run_proy()

    def _step_cartera(self, force: bool = False) -> None:
        from itacamba_reportes.inputs.cartera.pipeline import run_pipeline as run_cart
        run_cart(force=force)

    def _step_query(
        self,
        is_fin_de_mes: bool = False,
        corte_fecha: str | None = None,
        incluir_hasta: bool = False,
    ) -> None:
        from itacamba_reportes.inputs.query.pipeline import run_pipeline as run_qry
        from itacamba_reportes.outputs.despacho_bi.pipeline import run_pipeline as run_dbi
        from itacamba_reportes.outputs.despacho_mes.pipeline import run_pipeline as run_dmes
        run_qry(
            corte_fecha=corte_fecha,
            is_fin_de_mes=is_fin_de_mes,
            incluir_hasta=incluir_hasta,
        )
        run_dbi(do_export=False, is_closure=is_fin_de_mes)
        run_dmes(
            corte_fecha=corte_fecha,
            is_fin_de_mes=is_fin_de_mes,
            incluir_hasta=incluir_hasta,
            do_export=False,
        )

    def _step_gd20(
        self,
        is_fin_de_mes: bool,
        corte_fecha: str | None,
        fecha_desde: str | None = None,
        incluir_hasta: bool = False,
    ) -> None:
        from itacamba_reportes.inputs.gd20.pipeline import run_pipeline as run_gd
        from itacamba_reportes.outputs.ventas_bi.pipeline import run_pipeline as run_vbi
        run_gd(
            is_fin_de_mes=is_fin_de_mes,
            corte_fecha=corte_fecha,
            fecha_desde=fecha_desde,
            incluir_hasta=incluir_hasta,
        )
        run_vbi(do_export=False, is_closure=is_fin_de_mes)

    def _step_exportaciones(
        self,
        corte_fecha: str | None = None,
        is_fin_de_mes: bool = False,
    ) -> None:
        from itacamba_reportes.cli import export_all_reports_parallel
        if corte_fecha:
            export_all_reports_parallel(corte_fecha=corte_fecha, is_fin_de_mes=is_fin_de_mes)
        else:
            export_all_reports_parallel(is_fin_de_mes=is_fin_de_mes)

    def stop_pipeline(self) -> dict[str, Any]:
        # Solicita la detención de la corrida actual.
        self._stop_requested = True
        return {"status": "stopping", "message": "Solicitud de detención enviada"}

    def toggle_scheduler(self, active: bool) -> dict[str, Any]:
        # Compatibilidad con el control anterior: ahora inicia o detiene el cronograma real.
        return self.start_schedule(self.get_execution_calendar()) if active else self.stop_schedule()

    def get_schedule_status(self) -> dict[str, Any]:
        with self._schedule_lock:
            status = dict(self._schedule_status)
            status["active"] = bool(self._scheduler_active)
            status["running"] = bool(self._is_running)
            return status

    def start_schedule(self, calendar_json: str | dict[str, Any] | None = None) -> dict[str, Any]:
        # Activa un cronograma de fechas futuras ya configuradas en el calendario.
        with self._schedule_lock:
            if self._scheduler_active:
                return {"status": "ok", "active": True, **self.get_schedule_status(), "message": "El cronograma ya está en marcha."}
            if self._schedule_thread is not None and self._schedule_thread.is_alive():
                return {"status": "error", "message": "El cronograma anterior todavía está terminando. Intenta iniciarlo de nuevo en unos segundos."}

        try:
            if calendar_json is None:
                calendar = self.get_execution_calendar()
            elif isinstance(calendar_json, str):
                calendar = json.loads(calendar_json)
            else:
                calendar = calendar_json
        except Exception as exc:
            return {"status": "error", "message": f"No se pudo leer el calendario: {exc}"}

        if not isinstance(calendar, dict) or not isinstance(calendar.get("asignaciones"), dict):
            calendars = calendar.get("perfiles") if isinstance(calendar, dict) else None
            if isinstance(calendars, dict):
                calendar = next(
                    (item for item in calendars.values() if isinstance(item, dict) and isinstance(item.get("asignaciones"), dict) and item["asignaciones"]),
                    {},
                )
        if not isinstance(calendar, dict) or not isinstance(calendar.get("asignaciones"), dict):
            return {"status": "error", "message": "Guarda primero un calendario válido antes de iniciarlo."}

        default_time = calendar.get("horaEjecucionDefault") or "06:00"
        now = datetime.now()
        jobs: list[dict[str, Any]] = []
        skipped = 0
        for date_key, raw_assignment in calendar["asignaciones"].items():
            assignment = {"tipo": raw_assignment} if isinstance(raw_assignment, str) else raw_assignment
            if not isinstance(assignment, dict):
                continue
            tipo = assignment.get("tipo")
            if tipo not in {"mes_actual", "mes_anterior", "cierre", "rango"}:
                continue

            scheduled_time = assignment.get("hora") or default_time
            try:
                run_at = datetime.strptime(f"{date_key} {scheduled_time}", "%Y-%m-%d %H:%M")
            except (TypeError, ValueError):
                return {"status": "error", "message": f"Revisa la fecha o la hora configurada para {date_key}."}
            if run_at <= now:
                skipped += 1
                continue

            if tipo == "rango":
                fecha_desde = assignment.get("fechaDesde") or calendar.get("fechaDesdeManual")
                fecha_hasta = assignment.get("fechaHasta") or calendar.get("fechaHastaManual") or date_key
            else:
                year, month, _day = (int(part) for part in date_key.split("-"))
                if tipo == "mes_anterior":
                    previous_month = datetime(year, month - 1, 1) if month > 1 else datetime(year - 1, 12, 1)
                    fecha_desde = previous_month.strftime("%Y-%m-01")
                else:
                    fecha_desde = f"{year:04d}-{month:02d}-01"
                fecha_hasta = date_key

            try:
                inicio_periodo = datetime.strptime(fecha_desde, "%Y-%m-%d").date()
                fin_periodo = datetime.strptime(fecha_hasta, "%Y-%m-%d").date()
            except (TypeError, ValueError):
                return {"status": "error", "message": f"El periodo de {date_key} tiene fechas inválidas."}
            if inicio_periodo > fin_periodo:
                return {"status": "error", "message": f"El periodo de {date_key} tiene fechas inválidas."}

            jobs.append({
                "fecha": date_key,
                "hora": scheduled_time,
                "run_at": run_at,
                "tipo": tipo,
                "params": {
                    "modo": "rango" if tipo == "rango" else ("diaria" if tipo == "mes_actual" else "cierre"),
                    "fechaDesde": fecha_desde,
                    "fechaHasta": fecha_hasta,
                    "incluirHoy": bool(assignment.get("incluirDia", tipo != "mes_actual")),
                    "configuracionId": f"calendario:{date_key}",
                },
            })

        return self._activate_schedule_jobs(jobs, skipped, "Calendario mensual")

    @staticmethod
    def _resolve_interval_spec(rule: dict[str, Any]) -> tuple[int, str, int]:
        has_mins = rule.get("intervaloMinutos") not in (None, "")
        unit_raw = str(rule.get("intervaloUnidad") or ("minutos" if has_mins else "horas")).strip().lower()
        if unit_raw in ("m", "min", "mins", "minuto", "minutos"):
            raw_val = rule.get("intervaloMinutos") if has_mins else rule.get("intervaloValor")
            if raw_val in (None, ""):
                raw_val = rule.get("intervaloHoras")
            try:
                val = int(raw_val if raw_val not in (None, "") else 15)
            except (TypeError, ValueError) as exc:
                raise ValueError("El intervalo en minutos debe ser un número entero.") from exc
            if not 1 <= val <= 1440:
                raise ValueError("El intervalo en minutos debe estar entre 1 y 1440 minutos.")
            return val, "minutos", val

        raw_h = rule.get("intervaloHoras")
        try:
            hours = int(raw_h if raw_h not in (None, "") else 4)
        except (TypeError, ValueError) as exc:
            raise ValueError("El intervalo en horas debe ser un número entero.") from exc
        if not 1 <= hours <= 24:
            raise ValueError("El intervalo general debe estar entre 1 y 24 horas.")
        return hours * 60, "horas", hours

    @staticmethod
    def _resolve_max_runs(rule: dict[str, Any]) -> int | None:
        raw = rule.get("maxCorridas")
        if raw in (None, ""):
            raw = rule.get("maxEjecuciones")
        if raw in (None, "", 0, "0"):
            return None
        try:
            max_runs = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("El límite de corridas seguidas debe ser un número entero.") from exc
        if not 1 <= max_runs <= 500:
            raise ValueError("El límite de corridas debe estar entre 1 y 500.")
        return max_runs

    def start_interval_test_schedule(self, config_json: str | dict[str, Any]) -> dict[str, Any]:
        # Inicia una serie dinámica de N corridas seguidas cada X minutos para pruebas y validación.
        try:
            cfg = json.loads(config_json) if isinstance(config_json, str) else config_json
        except Exception as exc:
            return {"status": "error", "message": f"No se pudo leer la configuración de prueba: {exc}"}
        if not isinstance(cfg, dict):
            return {"status": "error", "message": "Configuración inválida para prueba por intervalos."}

        try:
            interval_mins = int(cfg.get("intervaloMinutos") if cfg.get("intervaloMinutos") not in (None, "") else 10)
            max_runs = int(cfg.get("maxCorridas") if cfg.get("maxCorridas") not in (None, "") else 4)
            initial_delay = int(cfg.get("retrasoInicialSegundos") if cfg.get("retrasoInicialSegundos") not in (None, "") else 10)
        except (TypeError, ValueError):
            return {"status": "error", "message": "Los minutos, cantidad de corridas y retraso inicial deben ser enteros."}

        if not 1 <= interval_mins <= 1440:
            return {"status": "error", "message": "El intervalo dinámico debe estar entre 1 y 1440 minutos."}
        if not 1 <= max_runs <= 100:
            return {"status": "error", "message": "La cantidad de corridas seguidas debe estar entre 1 y 100."}
        if not 0 <= initial_delay <= 3600:
            return {"status": "error", "message": "El retraso inicial debe estar entre 0 y 3600 segundos."}

        today_dt = datetime.now()
        fecha_desde = str(cfg.get("fechaDesde") or today_dt.replace(day=1).strftime("%Y-%m-%d"))
        fecha_hasta = str(cfg.get("fechaHasta") or today_dt.strftime("%Y-%m-%d"))
        try:
            dt_desde = datetime.strptime(fecha_desde, "%Y-%m-%d").date()
            dt_hasta = datetime.strptime(fecha_hasta, "%Y-%m-%d").date()
        except (TypeError, ValueError):
            return {"status": "error", "message": "Las fechas base para la prueba por intervalos no son válidas."}
        if dt_desde > dt_hasta:
            return {"status": "error", "message": "La fecha inicial debe ser anterior o igual a la fecha de corte."}

        modo = str(cfg.get("modo") or "diaria")
        incluir_hoy = bool(cfg.get("incluirHoy", modo in {"cierre", "rango"}))
        descargar_sap = bool(cfg.get("descargarSap", False))
        profile_ref = str(cfg.get("configuracionId") or cfg.get("id") or "prueba_intervalo")
        profile_name = str(cfg.get("nombre") or f"Prueba cada {interval_mins} min ({max_runs}x)")

        base_start = datetime.now() + timedelta(seconds=initial_delay)
        jobs: list[dict[str, Any]] = []
        for idx in range(max_runs):
            run_at = base_start + timedelta(minutes=idx * interval_mins)
            hora_lbl = run_at.strftime("%H:%M:%S" if run_at.second else "%H:%M")
            jobs.append({
                "fecha": run_at.strftime("%Y-%m-%d"),
                "hora": hora_lbl,
                "run_at": run_at,
                "tipo": f"cada {interval_mins} min ({idx + 1}/{max_runs})",
                "params": {
                    "modo": modo,
                    "fechaDesde": dt_desde.isoformat(),
                    "fechaHasta": dt_hasta.isoformat(),
                    "incluirHoy": incluir_hoy,
                    "descargarSap": descargar_sap,
                    "configuracionId": f"{profile_ref}:burst_{idx + 1}",
                },
            })

        return self._activate_schedule_jobs(jobs, 0, profile_name)

    def start_profile_schedule(
        self,
        profile_json: str | dict[str, Any],
        calendar_json: str | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        # Activa las fechas del calendario del perfil con su frecuencia y periodo.
        try:
            profile = json.loads(profile_json) if isinstance(profile_json, str) else profile_json
        except Exception as exc:
            return {"status": "error", "message": f"No se pudo leer el perfil: {exc}"}
        if not isinstance(profile, dict):
            return {"status": "error", "message": "Selecciona un perfil de ejecución válido."}

        frequency = profile.get("frecuencia", "diaria")
        if frequency == "manual":
            return {"status": "error", "message": "Este perfil es solo manual; usa “Ejecutar ahora”."}
        if frequency not in {"diaria", "intervalo"}:
            return {"status": "error", "message": "El perfil tiene una frecuencia no reconocida."}

        if calendar_json is None:
            calendar = self.get_execution_calendar()
            calendars = calendar.get("perfiles") if isinstance(calendar, dict) else None
            if isinstance(calendars, dict):
                calendar = calendars.get(str(profile.get("id") or ""), {})
        else:
            try:
                calendar = json.loads(calendar_json) if isinstance(calendar_json, str) else calendar_json
            except Exception as exc:
                return {"status": "error", "message": f"No se pudo leer el calendario: {exc}"}
            if isinstance(calendar, dict) and isinstance(calendar.get("perfiles"), dict):
                calendar = calendar["perfiles"].get(str(profile.get("id") or ""), {})

        if not isinstance(calendar, dict) or not isinstance(calendar.get("asignaciones"), dict):
            return {"status": "error", "message": "Guarda primero el perfil con sus días y periodos desde Programador."}
        selected_month = str(profile.get("mesEjecucion") or calendar.get("mes") or "")
        try:
            datetime.strptime(selected_month, "%Y-%m")
        except (TypeError, ValueError):
            return {"status": "error", "message": "El perfil no tiene un mes válido seleccionado."}
        month_prefix = f"{selected_month}-"
        assignments = {
            date_key: assignment
            for date_key, assignment in calendar["asignaciones"].items()
            if isinstance(date_key, str) and date_key.startswith(month_prefix)
        }
        if not assignments:
            return {
                "status": "error",
                "message": f"Este perfil no tiene días configurados para {selected_month}. Revisa el mes elegido en Programador.",
            }

        use_type_schedules = bool(profile.get("usarHorarioPorTipo"))
        type_schedules = profile.get("horariosPorTipo") if use_type_schedules else {}
        if not isinstance(type_schedules, dict):
            return {"status": "error", "message": "Revisa los horarios definidos por tipo de periodo."}

        if frequency == "intervalo" and not use_type_schedules:
            try:
                datetime.strptime(profile.get("horaInicioVentana") or "08:00", "%H:%M")
                datetime.strptime(profile.get("horaFinVentana") or "18:00", "%H:%M")
                self._resolve_interval_spec(profile)
                self._resolve_max_runs(profile)
            except (TypeError, ValueError) as exc:
                return {"status": "error", "message": str(exc) if "intervalo" in str(exc).lower() or "corrida" in str(exc).lower() else "Revisa la hora inicial, final y el intervalo general."}

        now = datetime.now()
        jobs: list[dict[str, Any]] = []
        skipped = 0
        profile_name = str(profile.get("nombre") or "Perfil")
        profile_id = str(profile.get("id") or "perfil")
        for date_key, raw_assignment in sorted(assignments.items()):
            assignment = {"tipo": raw_assignment} if isinstance(raw_assignment, str) else raw_assignment
            if not isinstance(assignment, dict):
                continue
            tipo = assignment.get("tipo")
            if tipo not in {"mes_actual", "mes_anterior", "cierre", "rango"}:
                continue
            try:
                run_date = datetime.strptime(date_key, "%Y-%m-%d").date()
            except (TypeError, ValueError):
                return {"status": "error", "message": f"La fecha {date_key} del calendario no es válida."}

            if tipo == "rango":
                fecha_desde = assignment.get("fechaDesde") or calendar.get("fechaDesdeManual") or profile.get("fechaDesde")
                fecha_hasta = assignment.get("fechaHasta") or calendar.get("fechaHastaManual") or profile.get("fechaHasta")
            else:
                month_start = run_date.replace(day=1)
                include_day_flag = bool(assignment.get("incluirDia", tipo in {"mes_anterior", "cierre"}))
                if tipo == "mes_anterior" or (tipo == "mes_actual" and not include_day_flag and run_date.day == 1):
                    fecha_desde = (month_start - timedelta(days=1)).replace(day=1).isoformat()
                else:
                    fecha_desde = month_start.isoformat()
                fecha_hasta = run_date.isoformat()

            try:
                start_date = datetime.strptime(fecha_desde, "%Y-%m-%d").date()
                end_date = datetime.strptime(fecha_hasta, "%Y-%m-%d").date()
            except (TypeError, ValueError):
                return {"status": "error", "message": f"Completa las fechas del periodo para {date_key}."}
            if start_date > end_date:
                return {"status": "error", "message": f"El periodo de {date_key} termina antes de comenzar."}
            include_day = bool(assignment.get("incluirDia", tipo in {"mes_anterior", "cierre"}))
            last_included_date = end_date if include_day else end_date - timedelta(days=1)
            if start_date > last_included_date:
                return {
                    "status": "error",
                    "message": f"El {date_key} no deja fechas completas para procesar. Incluye el día de ejecución o elige otro periodo.",
                }

            rule = type_schedules.get(tipo, {}) if use_type_schedules else {}
            if not isinstance(rule, dict):
                return {"status": "error", "message": f"Revisa el horario de “{tipo}”."}
            day_frequency = rule.get("frecuencia") or frequency
            if day_frequency not in {"diaria", "intervalo"}:
                return {"status": "error", "message": f"El tipo “{tipo}” debe ejecutarse una vez al día o por intervalo."}
            hora_personalizada = assignment.get("horaPersonalizada", bool(assignment.get("hora")))
            day_max_runs: int | None = None
            if day_frequency == "diaria":
                default_time = rule.get("horaFija") if use_type_schedules else profile.get("horaFija")
                scheduled_time = assignment.get("hora") if hora_personalizada else None
                run_times = [scheduled_time or default_time or "06:00"]
            else:
                target_rule = rule if use_type_schedules else profile
                try:
                    start_value = target_rule.get("horaInicioVentana")
                    end_value = target_rule.get("horaFinVentana")
                    step_minutes, _interval_unit, _interval_val = self._resolve_interval_spec(target_rule)
                    day_max_runs = self._resolve_max_runs(target_rule)
                    start_time = datetime.strptime(
                        (assignment.get("hora") if hora_personalizada else None) or start_value or "08:00", "%H:%M"
                    ).time()
                    end_time = datetime.strptime(end_value or "18:00", "%H:%M").time()
                except (TypeError, ValueError) as exc:
                    return {"status": "error", "message": f"{exc}" if "intervalo" in str(exc).lower() or "corrida" in str(exc).lower() else f"Revisa el intervalo y las horas definidas para {date_key}."}
                if start_time > end_time:
                    return {"status": "error", "message": f"La hora inicial del {date_key} debe ser anterior o igual a la final."}
                start_minutes = start_time.hour * 60 + start_time.minute
                end_minutes = end_time.hour * 60 + end_time.minute
                run_times = [
                    f"{minute // 60:02d}:{minute % 60:02d}"
                    for minute in range(start_minutes, end_minutes + 1, step_minutes)
                ]

            day_added = 0
            for scheduled_time in run_times:
                try:
                    run_at = datetime.strptime(f"{date_key} {scheduled_time}", "%Y-%m-%d %H:%M")
                except (TypeError, ValueError):
                    return {"status": "error", "message": f"Revisa la fecha o la hora configurada para {date_key}."}
                if run_at <= now:
                    skipped += 1
                    continue

                jobs.append({
                    "fecha": date_key,
                    "hora": scheduled_time,
                    "run_at": run_at,
                    "tipo": day_frequency,
                    "params": {
                        "modo": "rango" if tipo == "rango" else ("diaria" if tipo == "mes_actual" else "cierre"),
                        "fechaDesde": start_date.isoformat(),
                        "fechaHasta": end_date.isoformat(),
                        "incluirHoy": include_day,
                        "descargarSap": bool(profile.get("descargarSap", False)),
                        "configuracionId": f"{profile_id}:{date_key}",
                    },
                })
                day_added += 1
                if day_max_runs is not None and day_added >= day_max_runs:
                    break

        if not jobs:
            return {
                "status": "error",
                "message": "No quedan ejecuciones futuras. Revisa las fechas asignadas y sus horarios.",
                "skipped": skipped,
            }
        return self._activate_schedule_jobs(jobs, skipped, profile_name)

    def _activate_schedule_jobs(self, jobs: list[dict[str, Any]], skipped: int, schedule_name: str) -> dict[str, Any]:
        jobs.sort(key=lambda job: job["run_at"])
        if not jobs:
            return {
                "status": "error",
                "message": "No quedan ejecuciones futuras para este perfil. Revisa el mes, los días y las horas configurados.",
                "skipped": skipped,
            }

        now = datetime.now()
        next_fmt = "%Y-%m-%d %H:%M:%S" if jobs[0]["run_at"].second else "%Y-%m-%d %H:%M"
        with self._schedule_lock:
            if self._scheduler_active:
                return {"status": "ok", "active": True, **self.get_schedule_status(), "message": "Ya hay una programación en marcha."}
            if self._schedule_thread is not None and self._schedule_thread.is_alive():
                return {"status": "error", "message": "La programación anterior todavía está terminando. Intenta iniciarla de nuevo en unos segundos."}
            self._schedule_stop.clear()
            self._schedule_jobs = jobs
            self._scheduler_active = True
            self._schedule_status = {
                "active": True,
                "profile_name": schedule_name,
                "started_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "next_run": jobs[0]["run_at"].strftime(next_fmt),
                "current_run": None,
                "last_run_at": None,
                "last_run_status": None,
                "last_error": None,
                "pending": len(jobs),
                "completed": 0,
                "failed": 0,
                "total": len(jobs),
                "skipped": skipped,
                "message": "Programación en marcha",
            }
            self._schedule_thread = threading.Thread(
                target=self._run_schedule_worker,
                daemon=True,
                name="ExecutionScheduleWorker",
            )
            self._schedule_thread.start()

        next_run = jobs[0]["run_at"].strftime(next_fmt)
        logger.info(
            "Programación '%s' iniciada: %d ejecución(es) futura(s); %d horario(s) pasado(s) omitido(s). Próxima: %s",
            schedule_name,
            len(jobs),
            skipped,
            next_run,
        )
        return {
            "status": "started",
            "active": True,
            "profile_name": schedule_name,
            "next_run": next_run,
            "pending": len(jobs),
            "completed": 0,
            "failed": 0,
            "total": len(jobs),
            "skipped": skipped,
            "message": (
                f"Programación de “{schedule_name}” iniciada. Las corridas se ejecutarán en orden."
                + (f" Se omitieron {skipped} horario(s) pasado(s)." if skipped else "")
            ),
        }

    def _run_schedule_worker(self) -> None:
        jobs = list(self._schedule_jobs)
        schedule_name = str(self._schedule_status.get("profile_name") or "Programador")
        pending: list[dict[str, Any]] = []
        next_index = 0
        current_job: dict[str, Any] | None = None
        stopped = False
        failed_runs = 0
        last_run_at: str | None = None
        last_run_status: str | None = None
        last_error: str | None = None

        try:
            while not self._schedule_stop.is_set():
                now = datetime.now()
                while next_index < len(jobs) and jobs[next_index]["run_at"] <= now:
                    pending.append(jobs[next_index])
                    next_index += 1

                if current_job is not None and not self._is_running:
                    had_err = bool(self._execution_state.get("has_error"))
                    err_msg = self._execution_state.get("error_message")
                    last_run_at = f'{current_job["fecha"]} {current_job["hora"]}'
                    last_run_status = "error" if had_err else "ok"
                    last_error = str(err_msg) if had_err and err_msg else None
                    if had_err:
                        failed_runs += 1
                    logger.info(
                        "Ejecución programada del %s (%s) finalizada (%s). Quedan pendientes: %d.",
                        current_job["fecha"],
                        current_job["hora"],
                        last_run_status.upper(),
                        len(pending) + (len(jobs) - next_index),
                    )
                    current_job = None

                if current_job is None and pending and not self._is_running:
                    candidate = pending.pop(0)
                    result = self.start_pipeline(candidate["params"])
                    if result.get("status") == "started":
                        current_job = candidate
                        logger.info(
                            "Iniciando ejecución programada: %s a las %s (%s).",
                            candidate["fecha"],
                            candidate["hora"],
                            candidate["tipo"],
                        )
                    elif result.get("status") == "busy":
                        pending.insert(0, candidate)
                    else:
                        msg_err = result.get("message", "error desconocido")
                        logger.error(
                            "No se pudo iniciar la ejecución programada del %s: %s",
                            candidate["fecha"],
                            msg_err,
                        )
                        try:
                            from itacamba_reportes.core.notifications import notify_error_alert_from_env
                            notify_error_alert_from_env(
                                stage=f"Programador ({candidate['fecha']} {candidate['hora']})",
                                error_message=str(msg_err),
                                profile_name=schedule_name,
                            )
                        except Exception:
                            pass

                next_job = pending[0] if pending else (jobs[next_index] if next_index < len(jobs) else None)
                remaining = len(pending) + (len(jobs) - next_index) + (1 if current_job is not None else 0)
                with self._schedule_lock:
                    self._schedule_status.update({
                        "active": True,
                        "next_run": (
                            next_job["run_at"].strftime("%Y-%m-%d %H:%M:%S" if next_job["run_at"].second else "%Y-%m-%d %H:%M")
                            if next_job else None
                        ),
                        "current_run": (
                            f'{current_job["fecha"]} {current_job["hora"]}'
                            if current_job is not None
                            else None
                        ),
                        "last_run_at": last_run_at,
                        "last_run_status": last_run_status,
                        "last_error": last_error,
                        "pending": remaining,
                        "completed": len(jobs) - remaining,
                        "failed": failed_runs,
                        "total": len(jobs),
                        "message": "Cronograma en marcha",
                    })

                if current_job is None and not pending and next_index >= len(jobs) and not self._is_running:
                    break
                self._schedule_stop.wait(0.5)
        finally:
            stopped = self._schedule_stop.is_set()
            remaining = len(pending) + (len(jobs) - next_index) + (1 if current_job is not None and self._is_running else 0)
            with self._schedule_lock:
                self._scheduler_active = False
                self._schedule_status.update({
                    "active": False,
                    "next_run": None,
                    "current_run": (
                        f'{current_job["fecha"]} {current_job["hora"]}'
                        if current_job is not None and self._is_running
                        else None
                    ),
                    "last_run_at": last_run_at,
                    "last_run_status": last_run_status,
                    "last_error": last_error,
                    "pending": remaining,
                    "completed": len(jobs) - remaining,
                    "failed": failed_runs,
                    "total": len(jobs),
                    "message": (
                        "Cronograma detenido; deteniendo ciclo en curso."
                        if stopped and self._is_running
                        else ("Cronograma detenido" if stopped else "Cronograma completado")
                    ),
                })
            logger.info(self._schedule_status["message"])

    def stop_schedule(self) -> dict[str, Any]:
        with self._schedule_lock:
            if not self._scheduler_active:
                return {"status": "ok", "active": False, **self.get_schedule_status(), "message": "El cronograma ya está detenido."}
            self._scheduler_active = False
            self._schedule_status["active"] = False
            self._schedule_status["message"] = "Deteniendo cronograma…"
            self._schedule_stop.set()
            if self._is_running:
                self._stop_requested = True
        logger.info("Solicitud de detención del cronograma recibida.")
        return {
            "status": "ok",
            "active": False,
            "message": "Programación detenida. Si hay una etapa en curso, se detendrá de forma segura al concluir.",
        }

    def download_sap(self, task_id: str, params_json: str = "{}") -> dict[str, Any]:
        try:
            params = json.loads(params_json) if isinstance(params_json, str) else params_json
        except Exception:
            params = {}

        logger.info("Solicitada descarga SAP para '%s' con parámetros: %s", task_id, params)
        if task_id.lower().strip() == "cartera":
            return {
                "status": "error",
                "message": "CARTERA.xlsx no cuenta con script SAP GUI automatizado; llega por correo automático a dinamicos/.",
            }

        if self._sap_download_running:
            return {
                "status": "busy",
                "message": "Ya hay una descarga SAP en ejecución. Espera a que finalice.",
            }

        test = self.test_sap_logon()
        if not test.get("ok"):
            return {
                "status": "error",
                "message": f"SAP GUI no está disponible: {test.get('message')}",
            }

        key = task_id.lower().strip()
        p_low_cfg, p_high_cfg, y_low_cfg, y_high_cfg, date_to_cfg = self._resolve_sap_config_dates(
            fecha_desde=params.get("fechaDesdeConfig") or params.get("fechaDesde") or None,
            corte_fecha=params.get("fechaHastaConfig") or params.get("fechaHasta") or None,
            profile_id=params.get("profileId") or None,
        )
        manual_period = (params.get("periodo") or "").strip() or None
        manual_year = (params.get("ejercicio") or "").strip() or None
        manual_desde = (params.get("desde") or "").strip() or None
        manual_hasta = (params.get("hasta") or "").strip() or None
        close_at_end = bool(params.get("cerrarAlFinal", True))

        p_eff_low = manual_period or p_low_cfg
        p_eff_high = p_eff_low if manual_period else p_high_cfg
        y_eff_low = manual_year or y_low_cfg
        q_to_preview = manual_hasta or date_to_cfg

        self._sap_download_running = True

        def _worker():
            from itacamba_reportes.sap.config import CONFIG_CARTERA, CONFIG_GD20, CONFIG_QUERY, SapDownloadConfig
            from itacamba_reportes.sap.session import SapSessionManager
            from itacamba_reportes.sap.actions import execute_download_all_sap, execute_download_report, finalize_sap_session

            mgr = SapSessionManager()
            connected = False
            from itacamba_reportes.core.settings import EnvConfig

            try:
                self._resolve_storage_paths()

                if key in ("all", "batch", "lote", "todos"):
                    gd20_dir, _ = EnvConfig.resolve_sap_gd20_target()
                    query_dir, _ = EnvConfig.resolve_sap_query_target()
                    gd20_dir.mkdir(parents=True, exist_ok=True)
                    query_dir.mkdir(parents=True, exist_ok=True)
                    mgr.ensure_connected_and_ready(auto_launch=True)
                    connected = True
                    out_files = execute_download_all_sap(
                        session_manager=mgr,
                        target_dir=None,
                        period_gd20=p_eff_low,
                        period_high_gd20=None if manual_period else p_high_cfg,
                        year_gd20=y_eff_low,
                        year_high_gd20=None if manual_year else y_high_cfg,
                        date_from_query=manual_desde,
                        date_to_query=q_to_preview,
                        close_at_end=close_at_end,
                    )
                    connected = False
                    logger.info("Descarga en lote SAP finalizada exitosamente: %s", out_files)
                    names = ", ".join(p.name for p in out_files.values())
                    self._sap_download_seq += 1
                    self._sap_download_result = {
                        "id": self._sap_download_seq,
                        "task_id": task_id,
                        "status": "ok",
                        "message": f"Descarga conjunta SAP completada: {names}",
                    }
                    return

                if key == "gd20":
                    target_dir, resolved_name = EnvConfig.resolve_sap_gd20_target()
                    target_dir.mkdir(parents=True, exist_ok=True)
                    cfg = CONFIG_GD20.to_download_config(
                        target_dir=target_dir,
                        period_override=p_eff_low,
                        period_high_override=None if manual_period else p_high_cfg,
                        year_override=y_eff_low,
                        year_high_override=None if manual_year else y_high_cfg,
                    )
                    cfg.export_filename = resolved_name
                elif key in ("zbcs", "query"):
                    target_dir, resolved_name = EnvConfig.resolve_sap_query_target()
                    target_dir.mkdir(parents=True, exist_ok=True)
                    cfg = CONFIG_QUERY.to_download_config(
                        target_dir=target_dir,
                        date_from_override=manual_desde,
                        date_to_override=q_to_preview,
                    )
                    cfg.export_filename = resolved_name
                elif key == "cartera":
                    target_dir = EnvConfig.require_cartera_path()
                    cfg = CONFIG_CARTERA.to_download_config(target_dir=target_dir)
                else:
                    target_dir = EnvConfig.resolve_sap_gd20_target()[0]
                    target_dir.mkdir(parents=True, exist_ok=True)
                    cfg = SapDownloadConfig(transaction=params.get("tcode", task_id), target_dir=target_dir)

                mgr.ensure_connected_and_ready(auto_launch=True)
                connected = True

                if p := params.get("periodo"):
                    p_str = str(p).strip()
                    if p_str.isdigit() and int(p_str) > 0:
                        cfg.period_low = p_str
                        cfg.period_high = p_str
                if ej := params.get("ejercicio"):
                    ej_str = str(ej).strip()
                    if ej_str.isdigit() and int(ej_str) > 0:
                        cfg.year_low = ej_str
                        cfg.year_high = None
                if v := params.get("variante"):
                    if str(v).strip():
                        cfg.variant = str(v).strip()
                if l := params.get("ledger"):
                    if str(l).strip() and str(l).strip().upper() != "N/A":
                        cfg.ledger = str(l).strip()
                if soc := params.get("sociedad"):
                    if str(soc).strip():
                        cfg.sociedad = str(soc).strip()
                if lr := params.get("layout_row"):
                    try:
                        cfg.layout_row = int(lr)
                    except Exception:
                        pass
                if ln := (params.get("layout_name") or params.get("layout")):
                    ln_clean = str(ln).strip()
                    if ln_clean and not (key in ("zbcs", "query") and ln_clean == (cfg.variant or "")):
                        cfg.layout_name = ln_clean
                if dest := params.get("destino"):
                    if str(dest).strip():
                        cfg.export_filename = str(dest).strip()

                out_file = execute_download_report(mgr, cfg)
                logger.info("Descarga web de '%s' finalizada exitosamente: %s", task_id, out_file)
                self._sap_download_seq += 1
                self._sap_download_result = {
                    "id": self._sap_download_seq,
                    "task_id": task_id,
                    "status": "ok",
                    "message": f"Descarga SAP de '{task_id.upper()}' completada: {out_file.name}",
                }
            except Exception as exc:
                logger.error("Error en descarga SAP desde interfaz web para '%s': %s", task_id, exc)
                self._sap_download_seq += 1
                self._sap_download_result = {
                    "id": self._sap_download_seq,
                    "task_id": task_id,
                    "status": "error",
                    "message": f"Error en descarga SAP '{task_id.upper()}': {exc}",
                }
            finally:
                if connected:
                    try:
                        finalize_sap_session(mgr, close_at_end=close_at_end)
                    except Exception as exc_close:
                        logger.warning("Aviso al cerrar sesión SAP tras descarga web: %s", exc_close)
                self._sap_download_running = False

        threading.Thread(target=_worker, daemon=True, name=f"SapDownload-{task_id}").start()

        p_label = p_eff_low if p_eff_low == p_eff_high else f"{p_eff_low}..{p_eff_high}"
        if key == "gd20":
            detail = f"Ejercicio {y_eff_low}, Período {p_label}"
        elif key in ("zbcs", "query"):
            detail = f"3 meses hasta {q_to_preview}"
        elif key in ("all", "batch", "lote", "todos"):
            detail = f"GD20 {y_eff_low}/{p_label} + Query hasta {q_to_preview}"
        else:
            detail = f"Período {p_label}"

        return {
            "status": "ok",
            "message": f"Descarga SAP de '{task_id.upper()}' iniciada ({detail}).",
        }

    def get_execution_updates(self) -> dict[str, Any]:
        # Envía a la UI el estado real del pipeline y extrae los logs acumulados.
        logs: list[dict[str, Any]] = []
        while not self._log_queue.empty():
            try:
                logs.append(self._log_queue.get_nowait())
            except queue.Empty:
                break

        return {
            "is_running": self._is_running,
            "state": self._execution_state,
            "logs": logs,
            "sap_download_running": self._sap_download_running,
            "sap_download_result": self._sap_download_result,
        }

    # -------------------------------------------------------------------------
    # 3. ESQUEMAS DE MAPEO REALES DEL BOT (EXTRAÍDOS DE LOS MODELOS)
    # -------------------------------------------------------------------------
    def get_real_mappings(self) -> dict[str, list[dict[str, Any]]]:
        # Devuelve el diccionario de correspondencia exacto que usa el bot en producción.
        return {
            "query": [
                {"campo": "fecha_salida", "tipo": "DATETIME", "origen": "FECHA SALIDA", "requerido": False},
                {"campo": "fecha_creacion_entrega", "tipo": "DATETIME", "origen": "FECHA CREAC. ENTREGA", "requerido": False},
                {"campo": "nro_pedido", "tipo": "BIGINT", "origen": "Nº PEDIDO", "requerido": True},
                {"campo": "incoterm", "tipo": "VARCHAR(20)", "origen": "INCOTERM", "requerido": False},
                {"campo": "centro_origen", "tipo": "VARCHAR(20)", "origen": "CENTRO OR.", "requerido": False},
                {"campo": "centro_destino", "tipo": "VARCHAR(20)", "origen": "CENTRO DEST.", "requerido": False},
                {"campo": "cod_material", "tipo": "BIGINT", "origen": "COD. MATERIAL", "requerido": False},
                {"campo": "material", "tipo": "VARCHAR(200)", "origen": "MATERIAL", "requerido": True},
                {"campo": "cod_ruta", "tipo": "VARCHAR(50)", "origen": "COD. RUTA", "requerido": False},
                {"campo": "nom_ruta", "tipo": "VARCHAR(200)", "origen": "NOM. RUTA", "requerido": False},
                {"campo": "cod_destinatario", "tipo": "BIGINT", "origen": "COD. DEST. MERCANCÍA", "requerido": True},
                {"campo": "nom_destinatario", "tipo": "VARCHAR(200)", "origen": "DESTINATARIO MERCANC", "requerido": False},
                {"campo": "cod_pagador", "tipo": "BIGINT", "origen": "COD. PAGADOR", "requerido": False},
                {"campo": "pagador", "tipo": "VARCHAR(200)", "origen": "PAGADOR", "requerido": False},
                {"campo": "cantidad_ton", "tipo": "NUMERIC(18,4)", "origen": "CANTIDAD TON.", "requerido": True},
                {"campo": "precio_pedido", "tipo": "NUMERIC(18,4)", "origen": "PRECIO PEDIDO", "requerido": False},
                {"campo": "unidad_entrega", "tipo": "VARCHAR(20)", "origen": "UNID. ENT.", "requerido": False},
                {"campo": "nom_centro_origen", "tipo": "VARCHAR(200)", "origen": "NOM. CENTRO OR.", "requerido": False},
                {"campo": "nom_centro_destino", "tipo": "VARCHAR(200)", "origen": "NOM. CENTRO DEST.", "requerido": False},
                {"campo": "fecha_facturacion", "tipo": "DATETIME", "origen": "FECHA FACTURACIÓN", "requerido": False},
                {"campo": "nro_factura", "tipo": "BIGINT", "origen": "NRO FACTURA", "requerido": False},
                {"campo": "tipo_pos_pedido", "tipo": "VARCHAR(50)", "origen": "TIPO POS. PED.", "requerido": False},
                {"campo": "documento_referencia", "tipo": "VARCHAR(50)", "origen": "Documento Referencia", "requerido": False},
                {"campo": "codigo_ferretero", "tipo": "VARCHAR(50)", "origen": "Código Ferretero", "requerido": False},
            ],
            "gd20": [
                {"campo": "ejercicio", "tipo": "INT", "origen": "Ejercicio", "requerido": True},
                {"campo": "sociedad", "tipo": "VARCHAR(10)", "origen": "Sociedad", "requerido": False},
                {"campo": "organizacion_ventas", "tipo": "VARCHAR(10)", "origen": "Organización ventas", "requerido": False},
                {"campo": "centro", "tipo": "VARCHAR(10)", "origen": "Centro", "requerido": True},
                {"campo": "division", "tipo": "VARCHAR(10)", "origen": "División", "requerido": False},
                {"campo": "oficina_ventas", "tipo": "VARCHAR(10)", "origen": "Oficina de ventas", "requerido": False},
                {"campo": "canal_distribucion", "tipo": "VARCHAR(10)", "origen": "Canal distribución", "requerido": False},
                {"campo": "sector", "tipo": "VARCHAR(10)", "origen": "Sector", "requerido": False},
                {"campo": "numero_cuenta", "tipo": "VARCHAR(20)", "origen": "Número de cuenta", "requerido": True},
                {"campo": "centro_beneficio", "tipo": "VARCHAR(20)", "origen": "Centro de beneficio", "requerido": False},
                {"campo": "material", "tipo": "VARCHAR(50)", "origen": "Material", "requerido": True},
                {"campo": "periodo_contable", "tipo": "INT", "origen": "Período contable", "requerido": True},
                {"campo": "cliente", "tipo": "VARCHAR(20)", "origen": "Cliente", "requerido": False},
                {"campo": "numero_documento", "tipo": "VARCHAR(50)", "origen": "Nº documento", "requerido": False},
                {"campo": "importe_moneda_local", "tipo": "NUMERIC(18,2)", "origen": "Importe en moneda de la transacción", "requerido": True},
                {"campo": "cantidad", "tipo": "NUMERIC(18,3)", "origen": "Cantidad", "requerido": False},
            ],
            "cartera": [
                {"campo": "cliente", "tipo": "BIGINT", "origen": "Cliente", "requerido": True},
                {"campo": "nombre_cliente", "tipo": "VARCHAR(200)", "origen": "Unnamed: 1", "requerido": True},
                {"campo": "poblacion", "tipo": "VARCHAR(100)", "origen": "Población", "requerido": False},
                {"campo": "barrio", "tipo": "VARCHAR(100)", "origen": "Barrio", "requerido": False},
                {"campo": "region", "tipo": "VARCHAR(20)", "origen": "Región", "requerido": False},
                {"campo": "region_nombre", "tipo": "VARCHAR(100)", "origen": "Unnamed: 8", "requerido": True},
                {"campo": "sector", "tipo": "VARCHAR(20)", "origen": "Sector", "requerido": False},
                {"campo": "canal_distribucion", "tipo": "VARCHAR(20)", "origen": "Canal Distribución", "requerido": False},
                {"campo": "vendedor", "tipo": "VARCHAR(150)", "origen": "Unnamed: 32", "requerido": True},
                {"campo": "equipo", "tipo": "VARCHAR(100)", "origen": "Unnamed: 30", "requerido": True},
                {"campo": "condicion_pago", "tipo": "VARCHAR(50)", "origen": "Condición pago", "requerido": False},
            ],
            "proyeccion": [
                {"campo": "material", "tipo": "VARCHAR(50)", "origen": "Material", "requerido": True},
                {"campo": "centro", "tipo": "VARCHAR(20)", "origen": "Centro", "requerido": True},
                {"campo": "canal", "tipo": "VARCHAR(20)", "origen": "Canal", "requerido": True},
                {"campo": "semanas_forecast", "tipo": "COLUMNAS_DINAMICAS", "origen": "Semanas 1..52", "requerido": True},
            ],
            "referencias": [
                {"campo": "almacen_canal", "tipo": "TABLA: Almacen", "origen": "DESCRIPCION SAP, CANAL, SEGMENTO", "requerido": True},
                {"campo": "centros_tipo", "tipo": "TABLA: Centros", "origen": "CENTRO, NOMBRE, TIPO", "requerido": True},
                {"campo": "material_desc", "tipo": "TABLA: Material", "origen": "CODIGO, DESCRIPCION", "requerido": True},
                {"campo": "rutas_almacen", "tipo": "TABLA: Rutas", "origen": "RUTA, DESCRIPCION, KM", "requerido": True},
            ],
            "historial": [
                {"campo": "ventas_historico", "tipo": "HOJA: VENTAS", "origen": "Historico acumulado cierre mensual", "requerido": True},
                {"campo": "despachos_historico", "tipo": "HOJA: DESPACHOS", "origen": "Historico despachos cierre", "requerido": True},
            ],
        }

    # -------------------------------------------------------------------------
    # 4. PRUEBAS DE CONECTIVIDAD REALES
    # -------------------------------------------------------------------------
    def test_sap_logon(self) -> dict[str, Any]:
        # Prueba de SAP Logon verificando el ejecutable, credenciales configuradas y sesión COM.
        sap_path = (os.getenv("SAP_LOGON_PATH") or os.getenv("SAP_URL") or "").strip()
        ambient = os.getenv("SAP_AMBIENT", "").strip()
        mandante = os.getenv("SAP_MANDANTE", "300").strip()
        system_id = os.getenv("SAP_SYSTEM", os.getenv("SAP_SISTEMA", "E05")).strip()
        sap_user = (os.getenv("SAP_USER") or os.getenv("SAP_USUARIO") or "").strip()
        sap_password = (os.getenv("SAP_PASSWORD") or "").strip()

        if not sap_path:
            return {
                "ok": False,
                "message": "La variable SAP_LOGON_PATH no está configurada en .env.",
            }
        if not Path(sap_path).is_file():
            return {
                "ok": False,
                "message": f"saplogon.exe no existe en la ruta: {sap_path}",
            }

        try:
            import win32com.client
            sap_gui_auto = win32com.client.GetObject("SAPGUI")
            app = sap_gui_auto.GetScriptingEngine
            conn = app.Children(0)
            session = conn.Children(0)
            info = getattr(session, "Info", None)
            sys_live = getattr(info, "SystemName", "") or system_id
            usr_live = getattr(info, "User", "") or sap_user or "sin login"
            return {
                "ok": True,
                "message": f"SAP GUI Scripting CONECTADO (Sistema {sys_live}, Mandante {mandante}, Usuario {usr_live}).",
            }
        except Exception:
            missing_cfg = [
                k for k, v in (("SAP_AMBIENT", ambient), ("SAP_USER", sap_user), ("SAP_PASSWORD", sap_password)) if not v
            ]
            if missing_cfg:
                return {
                    "ok": False,
                    "message": f"Falta configurar {', '.join(missing_cfg)} en .env para login automático en SAP.",
                }
            return {
                "ok": True,
                "message": f"saplogon.exe y credenciales OK en .env. Ambiente objetivo: {ambient}.",
            }

    def validate_web_configuration(
        self,
        profile_id: str | None = None,
        profile_json: str | None = None,
    ) -> dict[str, Any]:
        from itacamba_reportes.core.settings import EnvConfig
        from itacamba_reportes.sap.config import CONFIG_GD20, CONFIG_QUERY

        if ENV_FILE_PATH.exists():
            EnvConfig.sync_from_env_file(ENV_FILE_PATH)
        else:
            EnvConfig.reload(None)

        checks: list[dict[str, str]] = []

        # 1. Archivo .env
        if ENV_FILE_PATH.exists():
            checks.append({"id": "env", "label": "Archivo .env", "status": "ok", "detail": str(ENV_FILE_PATH.name)})
        else:
            checks.append({"id": "env", "label": "Archivo .env", "status": "error", "detail": "No existe .env en la raíz del proyecto."})

        # 2. Credenciales y rutas críticas de SAP en .env + estado SAP GUI
        sap_missing = [
            key for key in ("SAP_LOGON_PATH", "SAP_AMBIENT", "SAP_USER", "SAP_PASSWORD")
            if not (os.getenv(key) or (key == "SAP_USER" and os.getenv("SAP_USUARIO")) or "").strip()
        ]
        sap_res = self.test_sap_logon()
        if sap_missing and not sap_res.get("ok"):
            checks.append({"id": "sap_cfg", "label": "Configuración SAP (.env)", "status": "error", "detail": f"Faltan variables: {', '.join(sap_missing)}."})
        elif sap_missing:
            checks.append({"id": "sap_cfg", "label": "Configuración SAP (.env)", "status": "warn", "detail": f"Faltan variables: {', '.join(sap_missing)} (solo afectará auto-login)."})
        else:
            checks.append({"id": "sap_cfg", "label": "Configuración SAP (.env)", "status": "ok", "detail": f"Ambiente '{os.getenv('SAP_AMBIENT')}', Usuario '{os.getenv('SAP_USER') or os.getenv('SAP_USUARIO')}'."})

        checks.append({
            "id": "sap_gui",
            "label": "SAP GUI Scripting",
            "status": "ok" if sap_res.get("ok") else "error",
            "detail": str(sap_res.get("message") or ""),
        })

        # 3. Configuración y conectividad real a SQL Server
        db_url = (os.getenv("DATABASE_URL") or "").strip()
        db_missing = [] if db_url else [
            key for key in ("DB_SERVER", "DB_NAME", "DB_USER", "DB_PASSWORD")
            if not (os.getenv(key) or "").strip()
        ]
        if db_missing:
            checks.append({"id": "sql_cfg", "label": "Configuración SQL (.env)", "status": "error", "detail": f"Faltan variables: {', '.join(db_missing)}."})
        else:
            target_db_desc = "DATABASE_URL configurada" if db_url else f"{os.getenv('DB_SERVER')} / {os.getenv('DB_NAME')}"
            checks.append({"id": "sql_cfg", "label": "Configuración SQL (.env)", "status": "ok", "detail": target_db_desc})

        sql_res = self.test_sql_connection()
        checks.append({
            "id": "sql_conn",
            "label": "Conexión SQL Server",
            "status": "ok" if sql_res.get("ok") else "error",
            "detail": str(sql_res.get("message") or ""),
        })

        # 4. Segmentación e integridad de rutas separadas por archivo (.env)
        from itacamba_reportes.core.io.reader import find_matching_excel_files
        from itacamba_reportes.core.settings import SEPARATED_ROUTE_KEYS, is_excel_filepath

        resolved_paths = self._resolve_storage_paths()
        route_entries = (
            ("PATH_IN_REFERENCIAS", "PATH_INSUMOS_FIJOS", "Entrada REFERENCIAS", ("REFERENCIAS.xlsx", "*REFERENCIAS*.xlsx"), "in", False, False, "REFERENCIAS.xlsx"),
            ("PATH_IN_PROYECCION", "PATH_INSUMOS_FIJOS", "Entrada PROYECCIÓN", ("PROYECCION-SEMANAL.xlsx", "*PROYECCION*SEMANAL*.xlsx"), "in", False, False, "PROYECCION-SEMANAL.xlsx"),
            ("PATH_IN_CARTERA", "PATH_INSUMOS_DINAMICOS", "Entrada CARTERA", ("CARTERA*.xlsx",), "in", True, False, "CARTERA.xlsx"),
            ("PATH_IN_GD20", "PATH_INSUMOS_DINAMICOS", "Descarga/Entrada GD20", ("GD20*.xlsx",), "sap", True, True, "GD20.xlsx"),
            ("PATH_IN_QUERY", "PATH_INSUMOS_DINAMICOS", "Descarga/Entrada QUERY", ("QUERY*.xlsx",), "sap", True, True, "QUERY.xlsx"),
            ("PATH_HISTORIAL_VENTAS", "PATH_INSUMOS_FIJOS", "Histórico HISTORIAL VENTAS", ("HISTORIAL VENTAS.xlsx", "*HISTORIAL*VENTAS*.xlsx"), "hist", True, True, "HISTORIAL VENTAS.xlsx"),
            ("PATH_OUT_VENTAS", "PATH_REPORTES_SALIDA", "Salida VENTAS.xlsx", (), "out", False, True, "VENTAS.xlsx"),
            ("PATH_OUT_DESPACHO_MES", "PATH_REPORTES_SALIDA", "Salida DESPACHO_MES.xlsx", (), "out", False, True, "DESPACHO_MES.xlsx"),
        )

        missing_primary = [k for k in SEPARATED_ROUTE_KEYS if not (resolved_paths.get(k) or "").strip()]
        unresolved_keys = [
            p_key
            for p_key, fb_key, *_rest in route_entries
            if not (resolved_paths.get(p_key) or "").strip() and not (resolved_paths.get(fb_key) or "").strip()
        ]
        if unresolved_keys:
            checks.append({
                "id": "routes_segmentation",
                "label": "Segmentación de rutas (.env)",
                "status": "error",
                "detail": (
                    f"Faltan rutas obligatorias en .env: {', '.join(unresolved_keys)}. "
                    "Define cada ruta en Configuración (.env) (no se usan rutas fijas)."
                ),
            })
        elif missing_primary:
            checks.append({
                "id": "routes_segmentation",
                "label": "Segmentación de rutas (.env)",
                "status": "warn",
                "detail": (
                    f"Usando respaldo de carpetas generales para {', '.join(missing_primary)}. "
                    "Recomendado: configurar las 8 variables PATH_IN_* / PATH_HISTORIAL_VENTAS / PATH_OUT_* por separado."
                ),
            })
        else:
            checks.append({
                "id": "routes_segmentation",
                "label": "Segmentación de rutas (.env)",
                "status": "ok",
                "detail": "Las 8 rutas separadas por archivo están definidas explícitamente en .env.",
            })

        # Verificar colisiones entre archivo de salida/histórico/entrada y entre carpetas generales
        target_norms: dict[str, list[str]] = {}
        for p_key, fb_key, _lbl, _pats, role, _warn_miss, _rw, def_name in route_entries:
            val = (resolved_paths.get(p_key) or resolved_paths.get(fb_key) or "").strip()
            if not val:
                continue
            p_val = Path(val)
            eff_file = p_val if is_excel_filepath(p_val) else (p_val / def_name)
            try:
                norm_target = str(eff_file.resolve()).lower()
            except Exception:
                norm_target = str(eff_file).lower()
            target_norms.setdefault(norm_target, []).append(p_key)

        collisions = [keys for keys in target_norms.values() if len(keys) > 1]
        legacy_norms: dict[str, list[str]] = {}
        if missing_primary:
            for lk in ("PATH_INSUMOS_FIJOS", "PATH_INSUMOS_DINAMICOS", "PATH_REPORTES_SALIDA"):
                lv = (resolved_paths.get(lk) or "").strip()
                if lv:
                    legacy_norms.setdefault(str(Path(lv).resolve()).lower(), []).append(lk)
            collisions.extend(keys for keys in legacy_norms.values() if len(keys) > 1)

        if collisions:
            collided_str = "; ".join(" y ".join(grp) for grp in collisions)
            checks.append({
                "id": "routes_collision",
                "label": "Separación de rutas",
                "status": "error",
                "detail": f"Colisión detectada ({collided_str}) apuntando al mismo destino.",
            })

        routes_summary: list[dict[str, Any]] = []
        for p_key, fb_key, key_lbl, expected_patterns, role, missing_is_warn, requires_write, def_name in route_entries:
            primary_val = (resolved_paths.get(p_key) or "").strip()
            fallback_val = (resolved_paths.get(fb_key) or "").strip()
            active_val = primary_val or fallback_val
            origin = "separada (.env)" if primary_val else (f"respaldo ({fb_key})" if fallback_val else "no configurada")
            is_segmented = bool(primary_val)

            if not active_val:
                msg = "Ruta no definida en .env."
                checks.append({"id": f"path_{p_key}", "label": key_lbl, "status": "error", "detail": msg})
                routes_summary.append({
                    "key": p_key,
                    "label": key_lbl,
                    "path": "",
                    "origin": origin,
                    "segmented": False,
                    "exists": False,
                    "writable": False if requires_write else None,
                    "xlsx_count": 0,
                    "status": "error",
                    "detail": msg,
                })
                continue

            cfg_path = Path(active_val)
            is_file_mode = is_excel_filepath(cfg_path)
            p_dir = cfg_path.parent if is_file_mode else cfg_path

            if not p_dir.exists():
                msg = f"[{origin}] La carpeta no existe: {p_dir}"
                checks.append({"id": f"path_{p_key}", "label": key_lbl, "status": "error", "detail": msg})
                routes_summary.append({
                    "key": p_key,
                    "label": key_lbl,
                    "path": str(cfg_path),
                    "origin": origin,
                    "segmented": is_segmented,
                    "exists": False,
                    "writable": False if requires_write else None,
                    "xlsx_count": 0,
                    "status": "error",
                    "detail": msg,
                })
                continue

            writable_ok = True
            write_err = ""
            if requires_write:
                probe = p_dir / f".itacamba_write_{os.getpid()}_{threading.get_ident()}.tmp"
                try:
                    probe.write_bytes(b"")
                except Exception as exc:
                    writable_ok = False
                    write_err = str(exc)
                finally:
                    try:
                        if probe.exists():
                            probe.unlink()
                    except Exception:
                        pass

            if not writable_ok:
                msg = f"[{origin}] Sin permiso de escritura en {p_dir}: {write_err}"
                checks.append({"id": f"path_{p_key}", "label": key_lbl, "status": "error", "detail": msg})
                routes_summary.append({
                    "key": p_key,
                    "label": key_lbl,
                    "path": str(cfg_path),
                    "origin": origin,
                    "segmented": is_segmented,
                    "exists": True,
                    "writable": False,
                    "xlsx_count": 0,
                    "status": "error",
                    "detail": msg,
                })
                continue

            matched_files: list[Path] = []
            if is_file_mode:
                if cfg_path.is_file():
                    matched_files = [cfg_path]
                else:
                    matched_files = find_matching_excel_files(p_dir, cfg_path.name, recursive=False)
            elif expected_patterns:
                for pat in expected_patterns:
                    matched_files.extend(find_matching_excel_files(p_dir, pat, recursive=False))
            else:
                out_cand = p_dir / def_name
                if out_cand.is_file():
                    matched_files = [out_cand]

            if expected_patterns and not matched_files:
                status_lvl = "warn" if missing_is_warn else "error"
                extra_hint = " (se actualizará al descargar/cerrar mes)" if missing_is_warn else ""
                msg = f"[{origin}] No encontrado en {cfg_path}{extra_hint}."
            elif requires_write:
                status_lvl = "ok"
                state_lbl = f"{len(matched_files)} archivo(s) en disco" if matched_files else "listo para generar"
                msg = f"[{origin}] {cfg_path} (escritura OK, {state_lbl})."
            else:
                status_lvl = "ok"
                msg = f"[{origin}] {matched_files[0].name} listo en {p_dir}."

            checks.append({"id": f"path_{p_key}", "label": key_lbl, "status": status_lvl, "detail": msg})
            routes_summary.append({
                "key": p_key,
                "label": key_lbl,
                "path": str(cfg_path),
                "origin": origin,
                "segmented": is_segmented,
                "exists": True,
                "writable": True if requires_write else None,
                "xlsx_count": len(matched_files),
                "status": status_lvl,
                "detail": msg,
            })

        # 5. Coherencia del perfil activo y parámetros resueltos para GD20 y Query
        prof_obj: dict[str, Any] = {}
        if profile_json:
            try:
                parsed = json.loads(profile_json) if isinstance(profile_json, str) else profile_json
                if isinstance(parsed, dict):
                    prof_obj = parsed
            except Exception:
                pass
        if not prof_obj:
            profiles = self.get_execution_profiles()
            p_key = str(profile_id).split(":")[0] if profile_id else None
            prof_obj = next((p for p in profiles if p_key and str(p.get("id")) == p_key), None) or \
                next((p for p in profiles if p.get("activa")), profiles[0] if profiles else {})

        fecha_desde = prof_obj.get("fechaDesde")
        fecha_hasta = prof_obj.get("fechaHasta")
        current_month_start = datetime.now().replace(day=1).strftime("%Y-%m-%d")
        if not prof_obj:
            checks.append({
                "id": "profile",
                "label": "Perfil activo",
                "status": "warn",
                "detail": "Aún no hay un perfil configurado en Programador. Crea tu perfil antes de iniciar la programación automática (SAP usará el mes actual como referencia).",
            })
        elif fecha_desde and fecha_hasta and str(fecha_desde) > str(fecha_hasta):
            checks.append({
                "id": "profile",
                "label": "Perfil activo",
                "status": "error",
                "detail": f"{prof_obj.get('nombre', 'Perfil')}: fechaDesde ({fecha_desde}) es posterior a fechaHasta ({fecha_hasta}).",
            })
        elif fecha_hasta and str(fecha_hasta) < current_month_start and prof_obj.get("modo") != "rango":
            checks.append({
                "id": "profile",
                "label": "Perfil activo",
                "status": "warn",
                "detail": f"{prof_obj.get('nombre', 'Predeterminado')} apunta a mes anterior ({fecha_desde} -> {fecha_hasta}). Ajusta 'Mes de ejecución' en Programador si buscas el mes actual.",
            })
        else:
            checks.append({
                "id": "profile",
                "label": "Perfil activo",
                "status": "ok",
                "detail": f"{prof_obj.get('nombre', 'Predeterminado')} · {fecha_desde or 'auto'} -> {fecha_hasta or 'auto'}",
            })

        p_low, p_high, y_low, y_high, date_to_sap = self._resolve_sap_config_dates(
            fecha_desde=fecha_desde,
            corte_fecha=fecha_hasta,
            profile_id=prof_obj.get("id") or profile_id,
        )
        cfg_gd20 = CONFIG_GD20.to_download_config(
            period_override=p_low,
            period_high_override=p_high,
            year_override=y_low,
            year_high_override=y_high,
        )
        cfg_query = CONFIG_QUERY.to_download_config(date_to_override=date_to_sap)

        # 6. Estado de alertas por Webhook Power Automate (no bloqueante)
        wh_url = (os.getenv("MAIL_WEBHOOK_URL") or "").strip()
        wh_key = (os.getenv("MAIL_WEBHOOK_KEY") or "").strip()
        wh_to = (os.getenv("MAIL_SOPORTE") or os.getenv("MAIL_GENERAL") or "").strip()
        if wh_url and wh_key and wh_to:
            checks.append({
                "id": "mail_webhook",
                "label": "Alertas por correo (Webhook)",
                "status": "ok",
                "detail": f"Webhook Power Automate listo -> destinatarios: {wh_to}",
            })
        else:
            checks.append({
                "id": "mail_webhook",
                "label": "Alertas por correo (Webhook)",
                "status": "warn",
                "detail": "Opcional sin configurar (MAIL_WEBHOOK_URL / MAIL_WEBHOOK_KEY / MAIL_SOPORTE). Configúralo para recibir alertas por fallos o sesiones expiradas.",
            })

        err_count = sum(1 for c in checks if c["status"] == "error")
        warn_count = sum(1 for c in checks if c["status"] == "warn")
        return {
            "ok": err_count == 0,
            "errors": err_count,
            "warnings": warn_count,
            "checks": checks,
            "routes_summary": routes_summary,
            "sap_resolved": {
                "profile_name": prof_obj.get("nombre") or "Perfil activo",
                "mes_ejecucion": prof_obj.get("mesEjecucion") or "",
                "gd20_year": f"{cfg_gd20.year_low}" + (f"..{cfg_gd20.year_high}" if cfg_gd20.year_high else ""),
                "gd20_period": f"{cfg_gd20.period_low}" if cfg_gd20.period_low == cfg_gd20.period_high else f"{cfg_gd20.period_low}..{cfg_gd20.period_high}",
                "gd20_layout": cfg_gd20.layout_name or "//AVRILGD20",
                "gd20_variant": cfg_gd20.variant or "BOT_GD20",
                "query_sociedad": cfg_query.sociedad or "4253",
                "query_variant": cfg_query.variant or "/IM",
                "query_date_from": cfg_query.date_from,
                "query_date_to": cfg_query.date_to,
            },
            "summary": "Configuración lista para probar GD20 y Query." if err_count == 0 else f"Se detectaron {err_count} error(es) y {warn_count} aviso(s).",
        }

    def test_sql_connection(self) -> dict[str, Any]:
        # Prueba real de conexión a SQL Server.
        try:
            from sqlalchemy import text
            from itacamba_reportes.core.db.connection import get_engine
            eng = get_engine()
            with eng.connect() as conn:
                row = conn.execute(text("SELECT DB_NAME(), @@SERVERNAME")).fetchone()
                db = row[0] if row else "Desconocida"
                srv = row[1] if row else "SQL Server"
            return {
                "ok": True,
                "message": f"CONEXIÓN OK: Base de datos '{db}' en servidor '{srv}'.",
            }
        except Exception as exc:
            return {
                "ok": False,
                "message": f"Fallo al conectar con SQL Server: {exc}. Verifique que la VPN esté conectada.",
            }

    def test_mail_webhook(self) -> dict[str, Any]:
        from itacamba_reportes.core.notifications.webhook_mail import (
            WebhookMailService,
            parse_recipient_list,
        )
        from itacamba_reportes.core.settings import EnvConfig

        if ENV_FILE_PATH.exists():
            EnvConfig.sync_from_env_file(ENV_FILE_PATH)

        url = (os.getenv("MAIL_WEBHOOK_URL") or "").strip()
        key = (os.getenv("MAIL_WEBHOOK_KEY") or "").strip()
        to_list = parse_recipient_list(os.getenv("MAIL_SOPORTE") or os.getenv("MAIL_GENERAL"))
        cc_list = parse_recipient_list(os.getenv("MAIL_COPIA_SOPORTE") or os.getenv("MAIL_COPIA_GENERAL"))
        timeout = int(os.getenv("MAIL_WEBHOOK_TIMEOUT") or 30)

        missing = [
            name for name, val in (
                ("MAIL_WEBHOOK_URL", url),
                ("MAIL_WEBHOOK_KEY", key),
                ("MAIL_SOPORTE/MAIL_GENERAL", to_list),
            )
            if not val
        ]
        if missing:
            return {
                "ok": False,
                "message": f"Falta configurar {', '.join(missing)} en Configuración (.env) para enviar alertas.",
            }

        try:
            service = WebhookMailService(url=url, key=key, timeout=timeout, attempts=2)
            ok = service.enviar(
                asunto="[PRUEBA] Alerta Operativa Bot Itacamba Reportes",
                cuerpo=(
                    "<p>Correo de prueba enviado correctamente desde <b>Bot Itacamba Reportes</b> "
                    "vía el servicio Webhook de Power Automate.</p>"
                ),
                to=to_list,
                cc=cc_list,
                es_html=True,
            )
            if ok:
                return {
                    "ok": True,
                    "message": f"Correo de prueba enviado correctamente vía Webhook a: {', '.join(to_list)}.",
                }
            return {
                "ok": False,
                "message": "El Webhook Power Automate rechazó o no respondió al envío. Revisa URL, x-api-key y logs.",
            }
        except Exception as exc:
            return {"ok": False, "message": f"Error probando Webhook de correo: {exc}"}

    # -------------------------------------------------------------------------
    # 5. GESTIÓN DE VARIABLES .ENV (PERSISTENCIA REAL EN DISCO)
    # -------------------------------------------------------------------------
    def save_env_variables(self, vars_json: str) -> dict[str, Any]:
        try:
            vars_list = json.loads(vars_json) if isinstance(vars_json, str) else vars_json
        except Exception as exc:
            return {"status": "error", "message": f"JSON inválido: {exc}"}

        try:
            lines: list[str] = [
                "# ====================================================================",
                "# ARCHIVO .ENV - ITACAMBA BOT MOTOR DE REPORTES & BI",
                f"# Actualizado: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                "# ====================================================================\n",
            ]

            cats = [
                ("sap", "SAP GUI & LOGON (SCRIPTING RPA)"),
                ("db", "BASE DE DATOS SQL SERVER"),
                ("rutas", "RUTAS SEGMENTADAS (FIJOS, DINAMICOS, REPORTES)"),
                ("notificaciones", "NOTIFICACIONES DE ERROR (WEBHOOK POWER AUTOMATE)"),
                ("api", "APIS Y SERVICIOS EXTERNOS"),
                ("custom", "VARIABLES PERSONALIZADAS"),
                ("obsoletas", "VARIABLES OBSOLETAS (SMTP ANTIGUO / OCR / LEGADAS)"),
            ]

            for cat_id, cat_title in cats:
                cat_vars = [v for v in vars_list if v.get("categoria") == cat_id]
                if not cat_vars:
                    continue
                lines.append(f"# {cat_title}")
                for item in cat_vars:
                    clave = item.get("clave", "").strip().upper()
                    valor = item.get("valor", "").strip()
                    desc = item.get("descripcion", "")
                    activa = item.get("activa", True)
                    if not clave:
                        continue
                    if desc:
                        lines.append(f"# {desc}")
                    if activa:
                        lines.append(f"{clave}={valor}")
                    else:
                        lines.append(f"# [DESACTIVADA] {clave}={valor}")
                lines.append("")

            for item in vars_list:
                k = str(item.get("clave") or "").strip().upper()
                val = str(item.get("valor") or "").strip()
                act = item.get("activa", True)
                if k and (not act or not val):
                    os.environ.pop(k, None)

            with open(ENV_FILE_PATH, "w", encoding="utf-8") as f:
                f.write("\n".join(lines).strip() + "\n")

            from itacamba_reportes.core.settings import EnvConfig
            from itacamba_reportes.core.db.connection import set_engine
            EnvConfig.sync_from_env_file(ENV_FILE_PATH)
            set_engine(None)
            return {"status": "ok", "message": "Archivo .env guardado en disco y aplicado en memoria."}
        except Exception as exc:
            return {"status": "error", "message": f"Error escribiendo .env: {exc}"}

    # -------------------------------------------------------------------------
    # 6. GESTIÓN DE PERFILES DE EJECUCIÓN Y TAREAS SAP (PERSISTENCIA EN DISCO)
    # -------------------------------------------------------------------------
    def get_execution_profiles(self) -> list[dict[str, Any]]:
        # Carga los perfiles de ejecución configurados en disco; si aún no existen, retorna lista vacía.
        if PROFILES_PATH.exists():
            try:
                with open(PROFILES_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return data if isinstance(data, list) else []
            except Exception as exc:
                logger.warning("Error leyendo %s: %s", PROFILES_PATH, exc)
        return []

    def save_execution_profiles(self, profiles_json: str) -> dict[str, Any]:
        # Persiste en disco los perfiles de ejecución editados por el usuario.
        try:
            data = json.loads(profiles_json) if isinstance(profiles_json, str) else profiles_json
            PROFILES_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(PROFILES_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            return {"status": "ok", "message": "Perfiles de ejecución guardados correctamente."}
        except Exception as exc:
            return {"status": "error", "message": f"Error guardando perfiles: {exc}"}

    def get_execution_calendar(self) -> dict[str, Any]:
        if not CALENDAR_PATH.exists():
            return {}
        try:
            with open(CALENDAR_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            logger.warning("Error leyendo calendario %s: %s", CALENDAR_PATH, exc)
            return {}

    def save_execution_calendar(self, calendar_json: str) -> dict[str, Any]:
        try:
            data = json.loads(calendar_json) if isinstance(calendar_json, str) else calendar_json
            if not isinstance(data, dict):
                return {"status": "error", "message": "El calendario tiene un formato inválido."}
            calendars = data.get("perfiles")
            if calendars is not None:
                if not isinstance(calendars, dict) or any(
                    not isinstance(item, dict) or not isinstance(item.get("asignaciones", {}), dict)
                    for item in calendars.values()
                ):
                    return {"status": "error", "message": "Las agendas de los perfiles tienen un formato inválido."}
            elif not isinstance(data.get("asignaciones", {}), dict):
                return {"status": "error", "message": "El calendario tiene un formato inválido."}
            CALENDAR_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(CALENDAR_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            return {"status": "ok", "message": "Calendario de ejecución guardado."}
        except Exception as exc:
            return {"status": "error", "message": f"Error guardando calendario: {exc}"}

    def get_sap_tasks(self) -> list[dict[str, Any]]:
        # Carga las tareas de descarga de SAP configuradas o retorna las predeterminadas.
        if SAP_TASKS_PATH.exists():
            try:
                with open(SAP_TASKS_PATH, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as exc:
                logger.warning("Error leyendo %s: %s", SAP_TASKS_PATH, exc)
        return self._default_sap_tasks()

    def save_sap_tasks(self, tasks_json: str) -> dict[str, Any]:
        # Persiste en disco las tareas y configuraciones de descarga de SAP.
        try:
            data = json.loads(tasks_json) if isinstance(tasks_json, str) else tasks_json
            SAP_TASKS_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(SAP_TASKS_PATH, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            return {"status": "ok", "message": "Configuración de descargas SAP guardada correctamente."}
        except Exception as exc:
            return {"status": "error", "message": f"Error guardando tareas SAP: {exc}"}

    def _default_execution_profiles(self) -> list[dict[str, Any]]:
        today_iso = datetime.now().strftime("%Y-%m-%d")
        thirty_days_ago = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
        month_start_iso = datetime.now().replace(day=1).strftime("%Y-%m-%d")

        return [
            {
                "id": "diaria",
                "nombre": "Corrida Diaria Matutina",
                "descripcion": "Corte a ayer (< hoy). Genera y actualiza los reportes comerciales al inicio de jornada.",
                "modo": "diaria",
                "incluirHoy": False,
                "frecuencia": "diaria",
                "horaFija": "06:00",
                "horaInicioVentana": "06:00",
                "horaFinVentana": "22:00",
                "intervaloHoras": 24,
                "diasSemana": ["L", "M", "X", "J", "V"],
                "periodoTipo": "ayer",
                "fechaDesde": thirty_days_ago,
                "fechaHasta": today_iso,
                "activa": True,
            },
            {
                "id": "cierre",
                "nombre": "Cierre Contable de Fin de Mes",
                "descripcion": "Incluye el día de corte completo para consolidar el mes cerrado con base GD20.",
                "modo": "cierre",
                "incluirHoy": True,
                "frecuencia": "diaria",
                "horaFija": "20:00",
                "horaInicioVentana": "18:00",
                "horaFinVentana": "23:59",
                "intervaloHoras": 24,
                "diasSemana": ["L", "M", "X", "J", "V", "S", "D"],
                "periodoTipo": "mes_completo",
                "fechaDesde": month_start_iso,
                "fechaHasta": today_iso,
                "activa": False,
            },
            {
                "id": "periodica",
                "nombre": "Ciclo Intradía (Cada 4 Horas)",
                "descripcion": "Repite ejecuciones automáticas en ventana operativa de 08:00 a 18:00.",
                "modo": "diaria",
                "incluirHoy": False,
                "frecuencia": "intervalo",
                "horaFija": "08:00",
                "horaInicioVentana": "08:00",
                "horaFinVentana": "18:00",
                "intervaloHoras": 4,
                "diasSemana": ["L", "M", "X", "J", "V"],
                "periodoTipo": "ayer",
                "fechaDesde": thirty_days_ago,
                "fechaHasta": today_iso,
                "activa": False,
            },
            {
                "id": "rango",
                "nombre": "Reproceso de Rango Libre",
                "descripcion": "Rango de fechas y parámetros manuales para auditorías o reprocesos.",
                "modo": "rango",
                "incluirHoy": True,
                "frecuencia": "manual",
                "horaFija": "12:00",
                "horaInicioVentana": "00:00",
                "horaFinVentana": "23:59",
                "intervaloHoras": 24,
                "diasSemana": ["L", "M", "X", "J", "V"],
                "periodoTipo": "manual",
                "fechaDesde": (datetime.now() - timedelta(days=60)).strftime("%Y-%m-%d"),
                "fechaHasta": today_iso,
                "activa": False,
            },
        ]

    def _default_sap_tasks(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "gd20",
                "tcode": "GD20",
                "titulo": "Ventas Contables (GD20)",
                "ayuda": "Alimenta BASE PANEL y VENTAS BI en SQL Server (toma automáticamente el mes de ejecución si Período está vacío).",
                "destino": "GD20.xlsx",
                "variante": "BOT_GD20",
                "layout": "//AVRILGD20",
                "layout_name": "//AVRILGD20",
                "ledger": "VC",
                "periodoTipo": "mes_actual",
                "campos": [
                    {"id": "ledger", "etiqueta": "Ledger Contable", "valor": "VC"},
                    {"id": "variante", "etiqueta": "Variante SAP", "valor": "BOT_GD20"},
                    {"id": "ejercicio", "etiqueta": "Ejercicio / Año", "valor": "", "tipo": "number", "nota": "Vacío = año automático del perfil"},
                    {"id": "periodo", "etiqueta": "Período / Mes", "valor": "", "tipo": "number", "nota": "Vacío = mes automático del perfil"},
                    {"id": "layout", "etiqueta": "Layout ALV", "valor": "//AVRILGD20", "nota": "Disposición de columnas en SAP"},
                ],
            },
            {
                "id": "zbcs",
                "tcode": "ZVCSD381",
                "titulo": "Despachos Query (ZVCSD381)",
                "ayuda": "Alimenta QUERY, DESPACHO BI y DESPACHO MES (3 meses móviles hacia atrás si fechas quedan vacías).",
                "destino": "QUERY.xlsx",
                "variante": "/IM",
                "layout": "",
                "ledger": "N/A",
                "periodoTipo": "rango",
                "campos": [
                    {"id": "sociedad", "etiqueta": "Sociedad", "valor": "4253"},
                    {"id": "desde", "etiqueta": "Fecha Desde", "valor": "", "tipo": "date", "nota": "Vacío = 3 meses atrás automático"},
                    {"id": "hasta", "etiqueta": "Fecha Hasta", "valor": "", "tipo": "date", "nota": "Vacío = fecha de hoy"},
                    {"id": "variante", "etiqueta": "Disposición / Variante", "valor": "/IM", "nota": "Variante de selección grabada"},
                ],
            },
            {
                "id": "all",
                "tcode": "LOTE",
                "titulo": "Descarga Conjunta (GD20 + Query)",
                "ayuda": "1 solo Login -> GD20 (periodo configurado) -> Easy Access -> Query (3 meses atras) -> Cierre seguro.",
                "destino": "GD20.xlsx + QUERY.xlsx",
                "variante": "BOT_GD20 + /IM",
                "layout": "//AVRILGD20",
                "ledger": "VC",
                "periodoTipo": "mes_actual",
                "campos": [],
            },
        ]

    def save_mapping(self, modulo: str, mapping_json: str) -> dict[str, Any]:
        try:
            data = json.loads(mapping_json) if isinstance(mapping_json, str) else mapping_json
            MAPPINGS_DIR.mkdir(parents=True, exist_ok=True)
            target = MAPPINGS_DIR / f"{modulo.lower()}_mapping.json"
            with open(target, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            return {"status": "ok", "message": f"Mapeo de {modulo.upper()} persistido en storage/mappings."}
        except Exception as exc:
            return {"status": "error", "message": f"Error guardando mapeo: {exc}"}

    def open_folder(self, path_key: str) -> dict[str, Any]:
        from itacamba_reportes.core.settings import is_excel_filepath

        paths = self._resolve_storage_paths()
        raw_val = (paths.get(path_key) or os.getenv(path_key) or "").strip()
        if not raw_val:
            return {"status": "error", "message": f"La variable {path_key} no está configurada en .env."}
        target = Path(raw_val)
        folder = target.parent if is_excel_filepath(target) else target
        if not folder.exists():
            return {"status": "error", "message": f"La carpeta configurada en {path_key} no existe en disco: {folder}"}
        try:
            os.startfile(str(folder))
            return {"status": "ok", "folder": str(folder)}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    def open_file_excel(self, file_name: str) -> dict[str, Any]:
        from itacamba_reportes.core.settings import is_excel_filepath

        paths = self._resolve_storage_paths()
        search_roots: list[Path] = []
        for key in (
            "PATH_OUT_VENTAS",
            "PATH_OUT_DESPACHO_MES",
            "PATH_HISTORIAL_VENTAS",
            "PATH_REPORTES_SALIDA",
            "PATH_INSUMOS_FIJOS",
        ):
            raw = (paths.get(key) or "").strip()
            if not raw:
                continue
            p = Path(raw)
            if is_excel_filepath(p) and (p.name.lower() == file_name.lower() or p.stem.lower() in file_name.lower()):
                if p.exists():
                    try:
                        os.startfile(str(p))
                        return {"status": "ok", "path": str(p)}
                    except Exception as exc:
                        return {"status": "error", "message": str(exc)}
            root_dir = p.parent if is_excel_filepath(p) else p
            if root_dir.exists() and root_dir not in search_roots:
                search_roots.append(root_dir)

        if not search_roots:
            return {"status": "error", "message": "No hay rutas de salida configuradas en .env (PATH_OUT_VENTAS / PATH_OUT_DESPACHO_MES / PATH_HISTORIAL_VENTAS)."}

        target: Path | None = None
        for root_dir in search_roots:
            cand = root_dir / file_name
            if cand.exists():
                target = cand
                break
            matches = list(root_dir.glob(f"*{file_name.replace('.xlsx', '')}*.xlsx"))
            if matches:
                target = matches[0]
                break

        if target is None or not target.exists():
            return {"status": "not_found", "message": f"El archivo {file_name} no existe en las rutas configuradas."}

        try:
            os.startfile(str(target))
            return {"status": "ok", "path": str(target)}
        except Exception as exc:
            return {"status": "error", "message": str(exc)}

    # -------------------------------------------------------------------------
    # ESCANEO REAL DE ARCHIVOS
    # -------------------------------------------------------------------------
    def _scan_directory_files(self, folder_str: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        if not folder_str:
            return results

        from itacamba_reportes.core.io.reader import find_matching_excel_files, is_excel_file, list_excel_sheets
        from itacamba_reportes.core.settings import is_excel_filepath

        target = Path(folder_str)
        try:
            if is_excel_filepath(target):
                if target.is_file():
                    seen_entries = [target]
                elif target.parent.exists():
                    seen_entries = find_matching_excel_files(target.parent, target.name, recursive=False)[:1]
                else:
                    return results
            else:
                if not target.exists():
                    return results
                seen_entries = [e for e in target.iterdir() if is_excel_file(e)]
                seen_entries.sort(key=lambda p: p.stat().st_mtime, reverse=True)

            for entry in seen_entries:
                size_kb = entry.stat().st_size / 1024
                size_str = f"{size_kb / 1024:.2f} MB" if size_kb >= 1024 else f"{size_kb:.1f} KB"
                mtime = datetime.fromtimestamp(entry.stat().st_mtime).strftime("%Y-%m-%d %H:%M")

                sheets = list_excel_sheets(entry)[:4] or ["Data"]

                results.append({
                    "nombre": entry.name,
                    "tamano": size_str,
                    "modificado": mtime,
                    "hojas": sheets,
                    "existe": True,
                    "ruta_completa": str(entry),
                })
        except Exception as exc:
            logger.warning("Error escaneando %s: %s", folder_str, exc)

        return results

    def _read_env_file(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        if ENV_FILE_PATH.exists():
            current_category = "custom"
            current_comment = ""

            with open(ENV_FILE_PATH, "r", encoding="utf-8") as f:
                for line in f:
                    sline = line.strip()
                    if not sline:
                        continue

                    if "SAP" in sline.upper() and sline.startswith("#"):
                        current_category = "sap"
                        continue
                    elif any(k in sline.upper() for k in ("DATABASE", "SQL", "DB")) and sline.startswith("#"):
                        current_category = "db"
                        continue
                    elif any(k in sline.upper() for k in ("PATH", "ONEDRIVE", "RUTA")) and sline.startswith("#"):
                        current_category = "rutas"
                        continue
                    elif any(k in sline.upper() for k in ("WEBHOOK", "NOTIFICACION", "ALERTA", "MAIL", "CORREO")) and sline.startswith("#"):
                        current_category = "notificaciones"
                        continue

                    if sline.startswith("#") and not sline.startswith("# [DESACTIVADA]"):
                        current_comment = sline.lstrip("# ").strip()
                        continue

                    activa = True
                    raw_pair = sline
                    if sline.startswith("# [DESACTIVADA]"):
                        activa = False
                        raw_pair = sline.replace("# [DESACTIVADA]", "").strip()

                    if "=" in raw_pair:
                        clave, valor = raw_pair.split("=", 1)
                        clave = clave.strip()
                        valor = valor.strip()
                        es_secreto = any(k in clave.upper() for k in ("PASS", "SECRET", "KEY", "TOKEN"))

                        result.append({
                            "clave": clave,
                            "valor": valor,
                            "descripcion": current_comment or f"Parámetro {clave}",
                            "categoria": self._infer_category(clave, current_category),
                            "esSecreto": es_secreto,
                            "activa": activa,
                            "revelado": False,
                        })
                        current_comment = ""

        existing_keys = {item["clave"].upper() for item in result}
        default_route_vars = (
            (
                "PATH_IN_REFERENCIAS",
                "Ruta de entrada para REFERENCIAS (carpeta o archivo REFERENCIAS.xlsx)",
                "rutas",
                False,
            ),
            (
                "PATH_IN_PROYECCION",
                "Ruta de entrada para PROYECCIÓN SEMANAL (carpeta o archivo PROYECCION-SEMANAL.xlsx)",
                "rutas",
                False,
            ),
            (
                "PATH_IN_CARTERA",
                "Ruta de entrada para CARTERA DE CLIENTES (carpeta o archivo CARTERA.xlsx/.xls)",
                "rutas",
                False,
            ),
            (
                "PATH_IN_GD20",
                "Ruta de descarga SAP y lectura de GD20 (carpeta o archivo GD20.xlsx)",
                "rutas",
                False,
            ),
            (
                "PATH_IN_QUERY",
                "Ruta de descarga SAP y lectura de QUERY ZVCSD381 (carpeta o archivo QUERY.xlsx)",
                "rutas",
                False,
            ),
            (
                "PATH_HISTORIAL_VENTAS",
                "Ruta fija de HISTORIAL VENTAS.xlsx (carga inicial + actualización al cambio de mes)",
                "rutas",
                False,
            ),
            (
                "PATH_OUT_VENTAS",
                "Ruta de salida mensual para VENTAS.xlsx (hojas VENTAS BI y DESPACHOS BI)",
                "rutas",
                False,
            ),
            (
                "PATH_OUT_DESPACHO_MES",
                "Ruta de salida mensual para DESPACHO_MES.xlsx",
                "rutas",
                False,
            ),
            (
                "MAIL_WEBHOOK_URL",
                "URL HTTP del Webhook Power Automate para alertas de error",
                "notificaciones",
                False,
            ),
            (
                "MAIL_WEBHOOK_KEY",
                "Clave x-api-key del Webhook Power Automate",
                "notificaciones",
                True,
            ),
            (
                "MAIL_SOPORTE",
                "Destinatarios principales para alertas de error (separados por coma)",
                "notificaciones",
                False,
            ),
            (
                "MAIL_COPIA_SOPORTE",
                "Destinatarios en copia (CC) para alertas (opcional)",
                "notificaciones",
                False,
            ),
            (
                "MAIL_ALERT_ON_ERROR",
                "Enviar alerta automática al fallar una corrida o caducar sesión (yes/no)",
                "notificaciones",
                False,
            ),
        )
        for key_name, desc_text, cat_name, is_secret in default_route_vars:
            if key_name not in existing_keys:
                result.append({
                    "clave": key_name,
                    "valor": "yes" if key_name == "MAIL_ALERT_ON_ERROR" else "",
                    "descripcion": desc_text,
                    "categoria": cat_name,
                    "esSecreto": is_secret,
                    "activa": True,
                    "revelado": False,
                })
        return result

    OBSOLETE_ENV_KEYS = frozenset({
        "MAIL_HOST",
        "MAIL_PORT",
        "MAIL_USER",
        "MAIL_PASSWORD",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USER",
        "SMTP_PASSWORD",
        "CLICK_CONFIDENCE",
        "CLICK_TIMEOUT",
        "CLICK_REGION_TIMEOUT",
        "CLICK_RETRY_DELAY",
        "SAP_PROCESS",
        "SAP_PROCCESS",
        "SAP_WINDOW_TITLE",
        "DATA_PATH",
        "EXPORT_PATH",
        "PROCESSED_PATH",
        "ARCHIVE_PATH",
    })

    def clean_obsolete_env_variables(self) -> dict[str, Any]:
        items = self._read_env_file()
        obsolete_items = [it for it in items if it.get("categoria") == "obsoletas"]
        if not obsolete_items:
            return {"status": "ok", "removed": 0, "message": "El archivo .env ya está limpio (sin variables obsoletas)."}

        cleaned = [it for it in items if it.get("categoria") != "obsoletas"]
        for it in obsolete_items:
            os.environ.pop(str(it.get("clave") or "").strip().upper(), None)

        res = self.save_env_variables(json.dumps(cleaned))
        if res.get("status") != "ok":
            return res
        removed_keys = ", ".join(it["clave"] for it in obsolete_items)
        logger.info("Variables obsoletas eliminadas de .env: %s", removed_keys)
        return {
            "status": "ok",
            "removed": len(obsolete_items),
            "message": f"Se eliminaron {len(obsolete_items)} variable(s) obsoleta(s) de OCR/Correo del archivo .env.",
        }

    @classmethod
    def _infer_category(cls, clave: str, fallback: str) -> str:
        u = clave.upper()
        if u in cls.OBSOLETE_ENV_KEYS or u.startswith("CLICK_") or "SMTP" in u:
            return "obsoletas"
        if u.startswith("MAIL_"):
            return "notificaciones"
        if u.startswith("SAP_"):
            return "sap"
        if u.startswith("DB_") or "DATABASE" in u:
            return "db"
        if u.startswith("PATH_") or "DIR" in u or "PATH" in u:
            return "rutas"
        return fallback
