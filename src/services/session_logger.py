"""Grabación de sesiones de telemetría en segundo plano.

Arquitectura (2 hilos + Queue):
    [poller]  consulta SÓLO los PIDs soportados por el vehículo, separados en
              frecuencia alta (RPM, velocidad, TPS, MAF/MAP, STFT/LTFT...) y baja
              (ECT, IAT, combustible, voltaje...) → pone PIDReading en la cola.
    [writer]  consume la cola y escribe en SQLite por lotes (executemany).

Modos:
    parked   intervalos largos, pensado para ralentí/KOEO y diagnóstico de batería.
    driving  intervalo rápido para dinámica de manejo.

Robustez:
    * NO DATA aislado en un PID (mientras otros sí responden) → tras N fallos SEGUIDOS se excluye ese PID.
    * Ciclos completos sin respuestas (NO DATA / UNABLE TO CONNECT) → "engine_off", cierre limpio.
    * Desconexión USB (TransportDisconnectedError) → "usb_disconnected", cierre limpio.
    * La sesión SIEMPRE se cierra en la BD (finally), cualquiera sea la causa.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections import Counter
from collections.abc import Callable

from ..config import LoggerConfig
from ..models.extended import ExtendedReading
from ..models.telemetry import DTCCode, PIDReading, SessionMode, SessionRecord
from ..models.vehicle import ECUCapabilities
from ..obd.decoders import PID_TABLE, DecodeError, decode_mode01_payload
from ..obd.protocol import ELM327, AdapterError, ISOTPError, NoDataError, UnableToConnectError
from ..obd.transport import TransportDisconnectedError, TransportError, TransportTimeoutError
from ..obd.uds_client import ExtendedPoller
from ..storage.database import Database

log = logging.getLogger(__name__)

_STOP = object()
VOLTAGE_KEY = "ATRV"


class SessionLogger:
    def __init__(
        self,
        elm: ELM327,
        db: Database,
        caps: ECUCapabilities,
        vin: str | None,
        mode: SessionMode,
        config: LoggerConfig,
        on_reading: Callable[[PIDReading], None] | None = None,
        persist: bool = True,
        extended: ExtendedPoller | None = None,
    ) -> None:
        """`persist=False` sólo muestrea (vista en vivo sin grabar): no crea sesión ni escribe en SQLite."""
        self._elm = elm
        self._db = db
        self._caps = caps
        self._vin = vin
        self.mode: SessionMode = mode
        self._cfg = config
        self._on_reading = on_reading
        self.persist = persist
        # Fase 4: DIDs Mode 22 de un perfil. Los válidos viajan como "X:<key>" junto a los PIDs
        # (gráficas, métricas, comparador); todas las lecturas, con NRC/NO DATA, van a extended_readings.
        self.extended = extended

        if mode == "driving":
            self.fast_interval = config.driving_fast_interval_s
            self.slow_interval = config.driving_slow_interval_s
        else:
            self.fast_interval = config.parked_fast_interval_s
            self.slow_interval = config.parked_slow_interval_s

        supported = sorted(p for p in caps.mode01 if p in PID_TABLE)
        self.fast_pids: list[int] = [p for p in supported if PID_TABLE[p].rate == "fast"]
        self.slow_pids: list[int] = [p for p in supported if PID_TABLE[p].rate == "slow"]
        self.disabled_pids: set[int] = set()

        self._queue: queue.Queue[object] = queue.Queue(maxsize=10_000)
        self._stop_event = threading.Event()
        self._finished = threading.Event()
        self._snapshot_lock = threading.Lock()
        self._snapshot: dict[str, PIDReading] = {}
        self._pid_failures: Counter[int] = Counter()
        self._poller: threading.Thread | None = None
        self._writer: threading.Thread | None = None

        self.session_id: int | None = None
        self.end_reason: str | None = None
        self.samples_written = 0
        self.cycles = 0
        self.initial_dtcs: list[DTCCode] = []

    # ------------------------------------------------------------------ API pública
    def start(
        self,
        initial_dtcs: list[DTCCode] | None = None,
        mil_on: bool | None = None,
        diagnostic_json: str | None = None,
    ) -> int:
        if self._poller is not None:
            raise RuntimeError("La sesión ya fue iniciada")
        protocol = self._elm.protocol
        if initial_dtcs:
            self.initial_dtcs = list(initial_dtcs)
        if self.persist:
            self.session_id = self._db.create_session(
                self._vin, self.mode, protocol.description if protocol else None,
                protocol.voltage if protocol else None, diagnostic_json,
            )
            if initial_dtcs:
                self._db.insert_dtc_events(self._vin, self.session_id, initial_dtcs, mil_on)
            self._writer = threading.Thread(target=self._writer_loop, name="vektor-writer", daemon=True)
            self._writer.start()
        self._poller = threading.Thread(target=self._poll_loop, name="vektor-poller", daemon=True)
        self._poller.start()
        log.info("Muestreo %s (%s, %s): %d PIDs rápidos, %d lentos", self.session_id or "sin grabar", self.mode,
                 "grabando" if self.persist else "sólo vista", len(self.fast_pids), len(self.slow_pids))
        return self.session_id or 0

    def stop(self, reason: str = "user", timeout: float = 10.0) -> SessionRecord | None:
        if self.end_reason is None:
            self.end_reason = reason
        self._stop_event.set()
        self._finished.wait(timeout)
        return self._db.get_session(self.session_id) if self.session_id is not None else None

    @property
    def running(self) -> bool:
        return self._poller is not None and not self._finished.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        return self._finished.wait(timeout)

    def snapshot(self) -> dict[str, PIDReading]:
        with self._snapshot_lock:
            return dict(self._snapshot)

    # ------------------------------------------------------------------ hilos
    def _emit(self, reading: PIDReading) -> None:
        with self._snapshot_lock:
            self._snapshot[reading.key] = reading
        if self.persist:
            try:
                self._queue.put_nowait(reading)
            except queue.Full:
                log.warning("Cola de telemetría llena: se descarta una muestra")
        if self._on_reading is not None:
            try:
                self._on_reading(reading)
            except Exception:
                log.exception("Error en callback on_reading")

    def _poll_loop(self) -> None:
        next_slow = 0.0
        failed_cycles = 0
        try:
            while not self._stop_event.is_set():
                cycle_start = time.monotonic()
                pids = [p for p in self.fast_pids if p not in self.disabled_pids]
                include_slow = cycle_start >= next_slow
                if include_slow:
                    pids += [p for p in self.slow_pids if p not in self.disabled_pids]
                    next_slow = cycle_start + self.slow_interval

                ok = 0
                no_data: list[int] = []
                link_errors = 0
                for pid in pids:
                    if self._stop_event.is_set():
                        break
                    try:
                        msg = self._elm.query(0x01, pid).primary(0x01, pid)
                        self._emit(decode_mode01_payload(msg.payload, msg.ecu))
                        ok += 1
                        self._pid_failures.pop(pid, None)   # sólo cuentan los fallos seguidos
                    except NoDataError:
                        no_data.append(pid)
                    except UnableToConnectError:
                        link_errors += 1
                    except (DecodeError, ISOTPError) as exc:
                        log.debug("PID %02X respuesta inválida: %s", pid, exc)
                        no_data.append(pid)
                    except (AdapterError, TransportTimeoutError) as exc:
                        log.debug("PID %02X error transitorio: %s", pid, exc)
                        link_errors += 1

                if include_slow and not self._stop_event.is_set():
                    try:
                        voltage = self._elm.read_voltage()
                        if voltage is not None:
                            self._emit(PIDReading(key=VOLTAGE_KEY, name="Voltaje batería (pin 16)",
                                                  value=voltage, unit="V"))
                    except (AdapterError, TransportTimeoutError) as exc:
                        log.debug("ATRV falló: %s", exc)

                if self.extended is not None and not self._stop_event.is_set() and self.extended.due():
                    readings = self.extended.poll()
                    for ext in readings:
                        if ext.status == "ok" and ext.value is not None:
                            self._emit(PIDReading(key=ext.sample_key, name=ext.name, value=ext.value, unit=ext.unit,
                                                  raw=ext.raw_hex, ecu=ext.module, timestamp=ext.timestamp))
                    if self.persist and readings:
                        try:
                            self._queue.put_nowait(readings)
                        except queue.Full:
                            log.warning("Cola llena: se descartan %d lecturas extendidas", len(readings))

                self.cycles += 1
                if ok > 0:
                    failed_cycles = 0
                    for pid in no_data:
                        self._pid_failures[pid] += 1
                        if self._pid_failures[pid] >= self._cfg.pid_failure_limit:
                            self.disabled_pids.add(pid)
                            log.info("PID %02X excluido de la sesión tras %d NO DATA seguidos", pid, self._pid_failures[pid])
                elif pids:
                    failed_cycles += 1
                    log.debug("Ciclo sin respuestas (%d/%d)", failed_cycles, self._cfg.max_failed_cycles)
                    if failed_cycles >= self._cfg.max_failed_cycles:
                        only_link_errors = link_errors > 0 and not no_data
                        self.end_reason = self.end_reason or ("ecu_unreachable" if only_link_errors else "engine_off")
                        log.warning("La ECU dejó de responder: cerrando sesión (%s)", self.end_reason)
                        break
                elif not pids:
                    self.end_reason = self.end_reason or "no_supported_pids"
                    break

                remaining = self.fast_interval - (time.monotonic() - cycle_start)
                if remaining > 0:
                    self._stop_event.wait(remaining)
        except TransportDisconnectedError as exc:
            self.end_reason = self.end_reason or "usb_disconnected"
            log.error("Adaptador desconectado: %s", exc)
        except TransportError as exc:
            self.end_reason = self.end_reason or "transport_error"
            log.error("Error de transporte: %s", exc)
        except Exception:
            self.end_reason = self.end_reason or "error"
            log.exception("Error inesperado en el hilo de muestreo")
        finally:
            self._finalize()

    def _writer_loop(self) -> None:
        assert self.session_id is not None
        batch: list[PIDReading] = []
        ext_batch: list[ExtendedReading] = []
        last_flush = time.monotonic()

        def flush() -> None:
            nonlocal last_flush
            if ext_batch:
                try:
                    self._db.insert_extended_readings(self.session_id, self._vin, ext_batch)
                except Exception:
                    log.exception("Error escribiendo %d lecturas extendidas", len(ext_batch))
                ext_batch.clear()
            if batch:
                try:
                    self.samples_written += self._db.insert_samples(self.session_id or 0, batch)
                except Exception:
                    log.exception("Error escribiendo %d muestras", len(batch))
                batch.clear()
            last_flush = time.monotonic()

        while True:
            try:
                item = self._queue.get(timeout=self._cfg.writer_flush_interval_s)
            except queue.Empty:
                item = None
            if item is _STOP:
                flush()
                break
            if isinstance(item, PIDReading):
                batch.append(item)
            elif isinstance(item, list):
                ext_batch.extend(r for r in item if isinstance(r, ExtendedReading))
            if len(batch) >= self._cfg.writer_batch_size or (
                time.monotonic() - last_flush >= self._cfg.writer_flush_interval_s
            ):
                flush()

    def _finalize(self) -> None:
        try:
            self._stop_event.set()
            self._queue.put(_STOP)
            if self._writer is not None:
                self._writer.join(timeout=15)
            if self.session_id is not None:
                self._db.close_session(self.session_id, self.end_reason or "user", self.samples_written)
                log.info("Sesión %s cerrada: %s, %d muestras", self.session_id, self.end_reason, self.samples_written)
        except Exception:
            log.exception("Error cerrando la sesión")
        finally:
            self._finished.set()
