"""Persistencia SQLite de Vektor OBD: esquema + repositorio thread-safe.

Una única conexión (check_same_thread=False) protegida por un lock: la usan el hilo
principal del CLI y el hilo escritor de SessionLogger. WAL permite lecturas concurrentes
desde otras herramientas (sqlite3 CLI, futuras UIs) mientras se graba telemetría.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from ..models.diagnostics import ChatMessage, ConversationRecord, OfflinePromptJob
from ..models.extended import CanCaptureSummary, CANFrame, ExtendedReading, VehicleNote
from ..models.monitoring import MonitorReport
from ..models.obdex import DTCRelation, OBDexCause, OBDexDTCInfo, OBDexPIDSpec
from ..models.telemetry import DTCCode, PIDReading, SessionMode, SessionRecord
from ..models.vehicle import ECUCapabilities, VehicleProfile, utcnow
from ..models.workshop_case import CaseCheckpoint, ChatAttachment, DiagnosticCase

SCHEMA_VERSION = 15

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vehicles (
    vin                           TEXT PRIMARY KEY CHECK (length(vin) = 17),
    year                          INTEGER,
    make                          TEXT,
    model                         TEXT,
    trim                          TEXT,
    displacement_l                REAL,
    cylinders                     INTEGER,
    fuel_type                     TEXT,
    protocol                      TEXT,
    supported_pids_json           TEXT,      -- ECUCapabilities serializado (mode01, mode09, ecus, bitmaps)
    odometer_base_km              REAL,      -- odómetro real al último borrado de códigos
    last_distance_since_clear_km  REAL,      -- último valor visto de 0131 (detecta borrados)
    created_at                    TEXT NOT NULL,
    updated_at                    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vin_cache (
    vin           TEXT PRIMARY KEY CHECK (length(vin) = 17),
    decoded_json  TEXT NOT NULL,             -- campos normalizados (year, make, model, ...)
    raw_json      TEXT NOT NULL,             -- respuesta completa de NHTSA vPIC
    error_code    TEXT,
    fetched_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    vin              TEXT REFERENCES vehicles(vin) ON DELETE SET NULL,
    mode             TEXT NOT NULL CHECK (mode IN ('parked', 'driving')),
    started_at       TEXT NOT NULL,
    ended_at         TEXT,
    end_reason       TEXT,                   -- user | duration | engine_off | usb_disconnected | error | interrupted
    sample_count     INTEGER NOT NULL DEFAULT 0,
    protocol         TEXT,
    adapter_voltage  REAL
);

CREATE TABLE IF NOT EXISTS telemetry_samples (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    ts          TEXT NOT NULL,
    key         TEXT NOT NULL,               -- '010C', '0110', 'ATRV'...
    name        TEXT NOT NULL,
    value       REAL NOT NULL,
    unit        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_samples_session_key_ts ON telemetry_samples(session_id, key, ts);

CREATE TABLE IF NOT EXISTS dtc_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    vin          TEXT REFERENCES vehicles(vin) ON DELETE SET NULL,
    ts           TEXT NOT NULL,
    code         TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('stored', 'pending', 'permanent')),
    description  TEXT,
    ecu          TEXT,
    mil_on       INTEGER
);
CREATE INDEX IF NOT EXISTS idx_dtc_vin_ts ON dtc_events(vin, ts);
"""

# Fase 2: copiloto de diagnóstico con Claude.
SCHEMA_V2_SQL = """
CREATE TABLE IF NOT EXISTS ai_conversations (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id     INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    vin            TEXT,                     -- VIN real (local); al modelo se envía anonimizado
    model          TEXT NOT NULL,            -- 'claude-opus-5-5', 'deepseek-v4-pro', 'mock-kimi'…
    title          TEXT NOT NULL,
    snapshot_json  TEXT NOT NULL,            -- TelemetrySnapshot enviado en el primer turno
    card_json      TEXT,                     -- DiagnosticCard validada del análisis inicial
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_conv_session ON ai_conversations(session_id);

CREATE TABLE IF NOT EXISTS ai_messages (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id  INTEGER NOT NULL REFERENCES ai_conversations(id) ON DELETE CASCADE,
    role             TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    kind             TEXT NOT NULL CHECK (kind IN ('analysis_request', 'analysis', 'question', 'answer')),
    text             TEXT NOT NULL,          -- texto legible (pregunta, JSON de la tarjeta o Markdown)
    content_json     TEXT NOT NULL,          -- bloques exactos de la API para re-enviar el historial
    input_tokens     INTEGER,
    output_tokens    INTEGER,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_msg_conv ON ai_messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS ai_offline_queue (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    kind                    TEXT NOT NULL CHECK (kind IN ('analyze', 'chat')),
    status                  TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'processing', 'done', 'failed')),
    session_id              INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    conversation_id         INTEGER REFERENCES ai_conversations(id) ON DELETE SET NULL,
    question                TEXT,
    snapshot_json           TEXT,            -- congelado al momento de la consulta
    attempts                INTEGER NOT NULL DEFAULT 0,
    last_error              TEXT,
    created_at              TEXT NOT NULL,
    processed_at            TEXT,
    result_conversation_id  INTEGER REFERENCES ai_conversations(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_queue_status ON ai_offline_queue(status, id);
"""

# Fase 3: marcadores de ruta ("Drop Marker") insertados durante una grabación.
SCHEMA_V3_SQL = """
CREATE TABLE IF NOT EXISTS session_markers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    ts          TEXT NOT NULL,
    label       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_markers_session ON session_markers(session_id, ts);
"""


# Fase 4: DIDs extendidos (Mode 22/21), notas técnicas por vehículo (+FTS5) y capturas CAN.
SCHEMA_V4_SQL = """
CREATE TABLE IF NOT EXISTS extended_readings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER REFERENCES sessions(id) ON DELETE CASCADE,   -- NULL = lectura puntual
    vin         TEXT,
    ts          TEXT NOT NULL,
    profile     TEXT NOT NULL,
    module      TEXT NOT NULL,
    mode        TEXT NOT NULL DEFAULT '22',
    did         TEXT NOT NULL,
    key         TEXT NOT NULL,
    name        TEXT NOT NULL,
    value       REAL,
    unit        TEXT NOT NULL DEFAULT '',
    raw_hex     TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL CHECK (status IN ('ok','nrc','no_data','error','disabled')),
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_ext_session ON extended_readings(session_id, key, ts);
CREATE INDEX IF NOT EXISTS idx_ext_vin ON extended_readings(vin, key, ts);

CREATE TABLE IF NOT EXISTS vehicle_notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    vin         TEXT,
    year        INTEGER,
    make        TEXT,
    model       TEXT,
    engine      TEXT,
    category    TEXT NOT NULL CHECK (category IN
                    ('note','measurement','procedure','repair','pinout','file','bulletin')),
    title       TEXT NOT NULL,
    body        TEXT NOT NULL DEFAULT '',
    value       REAL,
    unit        TEXT,
    file_path   TEXT,
    source      TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user','nhtsa')),
    source_ref  TEXT,
    tags        TEXT NOT NULL DEFAULT '',
    pinned      INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    CHECK (vin IS NOT NULL OR (make IS NOT NULL AND model IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_notes_vin ON vehicle_notes(vin);
CREATE INDEX IF NOT EXISTS idx_notes_vehicle ON vehicle_notes(make, model, year);
CREATE UNIQUE INDEX IF NOT EXISTS idx_notes_nhtsa ON vehicle_notes(source_ref, make, model, year)
    WHERE source = 'nhtsa';
CREATE VIRTUAL TABLE IF NOT EXISTS vehicle_notes_fts USING fts5(
    title, body, tags, content='vehicle_notes', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS vehicle_notes_ai AFTER INSERT ON vehicle_notes BEGIN
    INSERT INTO vehicle_notes_fts(rowid, title, body, tags) VALUES (new.id, new.title, new.body, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS vehicle_notes_ad AFTER DELETE ON vehicle_notes BEGIN
    INSERT INTO vehicle_notes_fts(vehicle_notes_fts, rowid, title, body, tags)
        VALUES ('delete', old.id, old.title, old.body, old.tags);
END;
CREATE TRIGGER IF NOT EXISTS vehicle_notes_au AFTER UPDATE ON vehicle_notes BEGIN
    INSERT INTO vehicle_notes_fts(vehicle_notes_fts, rowid, title, body, tags)
        VALUES ('delete', old.id, old.title, old.body, old.tags);
    INSERT INTO vehicle_notes_fts(rowid, title, body, tags) VALUES (new.id, new.title, new.body, new.tags);
END;

CREATE TABLE IF NOT EXISTS can_captures (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    vin                TEXT,
    session_id         INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    started_at         TEXT NOT NULL,
    ended_at           TEXT NOT NULL,
    protocol           TEXT,
    filter_desc        TEXT NOT NULL DEFAULT '',
    frame_count        INTEGER NOT NULL DEFAULT 0,
    dropped_count      INTEGER NOT NULL DEFAULT 0,
    buffer_full_events INTEGER NOT NULL DEFAULT 0,
    note               TEXT,
    summary_json       TEXT
);
CREATE TABLE IF NOT EXISTS can_frames (
    capture_id  INTEGER NOT NULL REFERENCES can_captures(id) ON DELETE CASCADE,
    seq         INTEGER NOT NULL,
    t_rel       REAL NOT NULL,
    can_id      TEXT NOT NULL,
    dlc         INTEGER NOT NULL,
    data_hex    TEXT NOT NULL,
    PRIMARY KEY (capture_id, seq)
) WITHOUT ROWID;
"""


# v6: historial de pruebas de automonitoreo (Mode 06) para ver la tendencia entre lecturas.
SCHEMA_V6_SQL = """
CREATE TABLE IF NOT EXISTS monitor_results (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    vin         TEXT NOT NULL,
    read_at     TEXT NOT NULL,
    ecu         TEXT NOT NULL,
    mid         INTEGER NOT NULL,
    tid         INTEGER NOT NULL,
    uasid       INTEGER NOT NULL,
    value       REAL NOT NULL,
    min_limit   REAL NOT NULL,
    max_limit   REAL NOT NULL,
    unit        TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_monitor_results_key ON monitor_results(vin, ecu, mid, tid, read_at);
"""


# v7: capa local OBDex (DTCs/PIDs genéricos, CC0) para describir códigos sin IA ni internet.
SCHEMA_V7_SQL = """
CREATE TABLE IF NOT EXISTS obdex_dtcs (
    code              TEXT PRIMARY KEY,
    category          TEXT NOT NULL,
    is_generic        INTEGER NOT NULL,
    title             TEXT NOT NULL,
    description       TEXT,
    symptoms_json     TEXT NOT NULL DEFAULT '[]',
    causes_json       TEXT NOT NULL DEFAULT '[]',
    severity          TEXT NOT NULL DEFAULT 'medium',
    flags_json        TEXT NOT NULL DEFAULT '{}',
    repair_difficulty TEXT,
    related_json      TEXT NOT NULL DEFAULT '[]',
    source            TEXT NOT NULL DEFAULT 'obdex'
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_obdex_dtcs_category ON obdex_dtcs(category);
CREATE TABLE IF NOT EXISTS obdex_dtc_relations (
    dtc_code      TEXT NOT NULL,
    related_code  TEXT NOT NULL,
    relation_type TEXT NOT NULL DEFAULT 'related',
    source        TEXT NOT NULL DEFAULT 'obdex',
    PRIMARY KEY (dtc_code, related_code)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_obdex_rel_reverse ON obdex_dtc_relations(related_code, dtc_code);
CREATE TABLE IF NOT EXISTS obdex_pids (
    pid_hex        TEXT PRIMARY KEY,
    mode           TEXT NOT NULL,
    pid            TEXT NOT NULL,
    name           TEXT NOT NULL,
    short_name     TEXT,
    unit           TEXT,
    min_value      REAL,
    max_value      REAL,
    normal_min     REAL,
    normal_max     REAL,
    formula        TEXT,
    bytes_expected INTEGER,
    description    TEXT,
    source         TEXT NOT NULL DEFAULT 'obdex'
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS obdex_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;
"""


# v8: caché de NHTSA (recalls y quejas por año/marca/modelo) y comunicaciones del fabricante (TSBs)
# importadas de los archivos masivos de NHTSA, para consultarlas sin red.
# v9: marcas cuyos TSBs ya se importaron completos (para la precarga al detectar un auto nuevo).
SCHEMA_V9_SQL = """
CREATE TABLE IF NOT EXISTS nhtsa_tsb_makes (
    make        TEXT PRIMARY KEY,
    imported_at TEXT NOT NULL,
    rows        INTEGER NOT NULL,
    files       TEXT NOT NULL
);
INSERT OR IGNORE INTO nhtsa_tsb_makes (make, imported_at, rows, files)
    SELECT make, strftime('%Y-%m-%dT%H:%M:%S', 'now'), COUNT(*), '(importación previa)' FROM nhtsa_tsbs GROUP BY make;
"""

# v10: historial de revisiones (seguimiento de códigos), mantenimiento y pruebas de batería.
SCHEMA_V10_SQL = """
CREATE TABLE IF NOT EXISTS diagnostic_checks (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    vin              TEXT NOT NULL,
    ts               TEXT NOT NULL,
    source           TEXT NOT NULL CHECK (source IN ('connect', 'refresh', 'clear', 'module_scan')),
    odometer_km      REAL,
    mil_on           INTEGER,
    dtcs_json        TEXT NOT NULL DEFAULT '[]',   -- [{"code","kind","module"}]
    incomplete_json  TEXT NOT NULL DEFAULT '[]'    -- monitores incompletos (module_scan: módulos sin leer)
);
CREATE INDEX IF NOT EXISTS idx_diagnostic_checks_vin_ts ON diagnostic_checks(vin, ts);

CREATE TABLE IF NOT EXISTS maintenance_items (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    vin              TEXT NOT NULL,
    kind             TEXT NOT NULL,
    label            TEXT NOT NULL,
    interval_km      REAL,
    interval_months  INTEGER,
    last_km          REAL,
    last_date        TEXT,
    notes            TEXT,
    created_at       TEXT NOT NULL,
    UNIQUE (vin, kind)
);

CREATE TABLE IF NOT EXISTS maintenance_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id   INTEGER NOT NULL REFERENCES maintenance_items(id) ON DELETE CASCADE,
    done_km   REAL,
    done_at   TEXT NOT NULL,
    notes     TEXT
);

CREATE TABLE IF NOT EXISTS battery_tests (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    vin           TEXT,
    ts            TEXT NOT NULL,
    verdict       TEXT NOT NULL,
    result_json   TEXT NOT NULL
);
"""

SCHEMA_V8_SQL = """
CREATE TABLE IF NOT EXISTS nhtsa_cache (
    kind         TEXT NOT NULL CHECK (kind IN ('recalls','complaints')),
    make         TEXT NOT NULL,
    model        TEXT NOT NULL,
    year         INTEGER NOT NULL,
    fetched_at   TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('ok','empty')),
    item_count   INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (kind, make, model, year)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS nhtsa_tsbs (
    nhtsa_id    INTEGER NOT NULL,
    make        TEXT NOT NULL,
    model       TEXT NOT NULL,
    year        INTEGER NOT NULL,
    document_id TEXT NOT NULL,
    comm_date   TEXT,
    comm_type   TEXT,
    components  TEXT,
    summary     TEXT NOT NULL,
    PRIMARY KEY (nhtsa_id, make, model, year)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_nhtsa_tsbs_vehicle ON nhtsa_tsbs(make, model, year);
CREATE TABLE IF NOT EXISTS nhtsa_tsb_files (
    name        TEXT PRIMARY KEY,
    imported_at TEXT NOT NULL,
    rows        INTEGER NOT NULL,
    makes       TEXT NOT NULL
) WITHOUT ROWID;
"""


# v11: el texto de cada boletín se guarda una sola vez (nhtsa_tsb_docs) y aparte los vehículos a los que aplica
# (nhtsa_tsb_vehicles). Con todas las marcas, cada boletín se repetía ~19 veces: 1,9 GB contra unos 300 MB.
SCHEMA_V11_SQL = """
CREATE TABLE IF NOT EXISTS nhtsa_tsb_docs (
    nhtsa_id    INTEGER PRIMARY KEY,
    document_id TEXT NOT NULL,
    comm_date   TEXT,
    comm_type   TEXT,
    summary     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nhtsa_tsb_vehicles (
    make       TEXT NOT NULL,
    model      TEXT NOT NULL,
    year       INTEGER NOT NULL,
    nhtsa_id   INTEGER NOT NULL,
    components TEXT,
    PRIMARY KEY (make, model, year, nhtsa_id)
) WITHOUT ROWID;
INSERT OR IGNORE INTO nhtsa_tsb_docs (nhtsa_id, document_id, comm_date, comm_type, summary)
    SELECT nhtsa_id, document_id, comm_date, comm_type, summary FROM nhtsa_tsbs;
INSERT OR IGNORE INTO nhtsa_tsb_vehicles (make, model, year, nhtsa_id, components)
    SELECT make, model, year, nhtsa_id, components FROM nhtsa_tsbs;
DROP TABLE IF EXISTS nhtsa_tsbs;
"""

# v12: revisiones de tipo «module_clear» (códigos borrados de un módulo, para avisar si vuelven). SQLite no
# permite cambiar un CHECK: se rehace la tabla con los mismos datos.
SCHEMA_V12_SQL = """
CREATE TABLE diagnostic_checks_v12 (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    vin              TEXT NOT NULL,
    ts               TEXT NOT NULL,
    source           TEXT NOT NULL CHECK (source IN ('connect', 'refresh', 'clear', 'module_scan', 'module_clear')),
    odometer_km      REAL,
    mil_on           INTEGER,
    dtcs_json        TEXT NOT NULL DEFAULT '[]',
    incomplete_json  TEXT NOT NULL DEFAULT '[]'
);
INSERT INTO diagnostic_checks_v12 (id, vin, ts, source, odometer_km, mil_on, dtcs_json, incomplete_json)
    SELECT id, vin, ts, source, odometer_km, mil_on, dtcs_json, incomplete_json FROM diagnostic_checks;
DROP TABLE diagnostic_checks;
ALTER TABLE diagnostic_checks_v12 RENAME TO diagnostic_checks;
CREATE INDEX IF NOT EXISTS idx_diagnostic_checks_vin_ts ON diagnostic_checks(vin, ts);
"""

# Lo aprendido de cada auto (por VIN): qué peticiones de DIDs responde cada módulo y qué señales verificó el técnico
# con un instrumento (manómetro, termómetro…). Nunca modifica los perfiles: es una capa local encima.
# v15: caché de NHTSA con vencimiento explícito: ficha vPIC completa por VIN y recalls por año/marca/modelo.
SCHEMA_V15_SQL = """
CREATE TABLE IF NOT EXISTS nhtsa_vin_cache (
    vin           TEXT PRIMARY KEY CHECK (length(vin) = 17),
    payload_json  TEXT NOT NULL,             -- {"decoded": {...campos normalizados}, "raw": {...fila vPIC}}
    fetched_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nhtsa_recalls_cache (
    make_norm     TEXT NOT NULL,
    model_norm    TEXT NOT NULL,
    model_year    INTEGER NOT NULL,
    payload_json  TEXT NOT NULL,             -- lista de campañas normalizadas
    fetched_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    PRIMARY KEY (make_norm, model_norm, model_year)
);
"""

SCHEMA_V14_SQL = """
CREATE TABLE IF NOT EXISTS did_support (
    vin          TEXT NOT NULL,
    tx_header    TEXT NOT NULL,
    request      TEXT NOT NULL,                 -- '2201A0', '21A0'
    supported    INTEGER NOT NULL,              -- 1 responde, 0 «no existe» (NRC 0x11/0x12/0x31)
    nrc          INTEGER,
    detail       TEXT,
    profile      TEXT,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    PRIMARY KEY (vin, tx_header, request)
);
CREATE TABLE IF NOT EXISTS did_calibrations (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    vin              TEXT NOT NULL,
    signal_id        TEXT NOT NULL,             -- '<tx>:<petición>:<key>' (sobrevive a recargar el perfil)
    name             TEXT NOT NULL,
    unit             TEXT NOT NULL DEFAULT '',
    app_value        REAL NOT NULL,             -- lo que leyó la app SIN corrección
    reference_value  REAL NOT NULL,             -- lo que marcó el instrumento
    mode             TEXT NOT NULL CHECK (mode IN ('auto', 'offset', 'factor')),
    instrument       TEXT,
    note             TEXT,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_did_calibrations ON did_calibrations(vin, signal_id, id);
"""

# Casos de taller: cada visita de un auto es un caso; sesiones, chat y cola offline se cuelgan de él.
SCHEMA_V13_SQL = """
CREATE TABLE IF NOT EXISTS diagnostic_cases (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    vin              TEXT CHECK (vin IS NULL OR length(vin) = 17),
    plate            TEXT,
    customer         TEXT,
    title            TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'paused', 'resolved')),
    notes            TEXT NOT NULL DEFAULT '',
    checkpoint_json  TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cases_vin ON diagnostic_cases(vin);
CREATE INDEX IF NOT EXISTS idx_cases_updated ON diagnostic_cases(updated_at);

CREATE TABLE IF NOT EXISTS chat_attachments (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id        INTEGER NOT NULL REFERENCES diagnostic_cases(id) ON DELETE CASCADE,
    message_id     INTEGER REFERENCES ai_messages(id) ON DELETE SET NULL,
    file_path      TEXT NOT NULL,             -- relativo a la carpeta de fotos: <case_id>/<uuid>.<ext>
    mime_type      TEXT NOT NULL CHECK (mime_type IN ('image/jpeg', 'image/png', 'image/webp')),
    width          INTEGER NOT NULL,
    height         INTEGER NOT NULL,
    size_bytes     INTEGER NOT NULL,
    sha256         TEXT NOT NULL,
    original_name  TEXT NOT NULL DEFAULT '',
    caption        TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attachments_case ON chat_attachments(case_id, id);
CREATE INDEX IF NOT EXISTS idx_attachments_message ON chat_attachments(message_id);
"""

# Columnas que enlazan lo existente con el caso (ALTER TABLE: no se reconstruye nada).
_V13_COLUMNS: tuple[tuple[str, str], ...] = (
    ("sessions", "case_id INTEGER REFERENCES diagnostic_cases(id) ON DELETE SET NULL"),
    ("ai_conversations", "case_id INTEGER REFERENCES diagnostic_cases(id) ON DELETE SET NULL"),
    ("ai_offline_queue", "case_id INTEGER REFERENCES diagnostic_cases(id) ON DELETE SET NULL"),
    ("ai_offline_queue", "attachment_ids_json TEXT NOT NULL DEFAULT '[]'"),
)


def _iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).isoformat(timespec="milliseconds")


class Database:
    """Repositorio de Vektor OBD sobre SQLite."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        is_memory = str(path) == ":memory:"
        if not is_memory:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.path.parent, 0o700)
            except OSError:
                pass
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if not is_memory:
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
        self._migrate()
        if not is_memory:
            # La tabla settings puede contener la API key (fallback sin keyring): sólo el dueño lee.
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    # ------------------------------------------------------------------ infraestructura
    def _migrate(self) -> None:
        with self._lock:
            current = self._conn.execute("PRAGMA user_version").fetchone()[0]
            if current < 1:
                self._conn.executescript(SCHEMA_SQL)
            if current < 2:
                self._conn.executescript(SCHEMA_V2_SQL)
                columns = {r["name"] for r in self._conn.execute("PRAGMA table_info(sessions)").fetchall()}
                if "diagnostic_json" not in columns:
                    # Readiness + freeze frame leídos al iniciar la sesión (para snapshots posteriores).
                    self._conn.execute("ALTER TABLE sessions ADD COLUMN diagnostic_json TEXT")
            if current < 3:
                self._conn.executescript(SCHEMA_V3_SQL)
            if current < 4:
                self._conn.executescript(SCHEMA_V4_SQL)
            if current < 5:
                # Multi-proveedor: qué IA creó cada conversación y a cuál se debe reintentar cada consulta offline.
                for table in ("ai_conversations", "ai_offline_queue"):
                    columns = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
                    if "provider" not in columns:
                        self._conn.execute(f"ALTER TABLE {table} ADD COLUMN provider TEXT NOT NULL DEFAULT 'claude'")
            if current < 6:
                self._conn.executescript(SCHEMA_V6_SQL)
            if current < 7:
                self._conn.executescript(SCHEMA_V7_SQL)
            if current < 8:
                self._conn.executescript(SCHEMA_V8_SQL)
            if current < 9:
                self._conn.executescript(SCHEMA_V9_SQL)
            if current < 10:
                self._conn.executescript(SCHEMA_V10_SQL)
            if current < 11:
                self._conn.executescript(SCHEMA_V11_SQL)
            if current < 12:
                self._conn.executescript(SCHEMA_V12_SQL)
            if current < 13:
                self._conn.executescript(SCHEMA_V13_SQL)
                for table, column in _V13_COLUMNS:
                    existing = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
                    if column.split()[0] not in existing:
                        self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
                self._conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_case ON sessions(case_id)")
                self._conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_conv_case ON ai_conversations(case_id)")
            if current < 14:
                self._conn.executescript(SCHEMA_V14_SQL)
            if current < 15:
                self._conn.executescript(SCHEMA_V15_SQL)
            if current < SCHEMA_VERSION:
                self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                self._conn.commit()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def table_names(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        return [r["name"] for r in rows]

    # ------------------------------------------------------------------ settings
    def get_setting(self, key: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    def set_setting(self, key: str, value: str) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (key, value, _iso()),
            )

    def delete_setting(self, key: str) -> bool:
        with self._tx() as c:
            cur = c.execute("DELETE FROM settings WHERE key = ?", (key,))
        return cur.rowcount > 0

    # ------------------------------------------------------------------ vehicles
    def _ensure_vehicle_row(self, c: sqlite3.Connection, vin: str) -> None:
        now = _iso()
        c.execute("INSERT OR IGNORE INTO vehicles(vin, created_at, updated_at) VALUES (?, ?, ?)", (vin, now, now))

    def upsert_vehicle(self, profile: VehicleProfile) -> None:
        """Guarda los datos de identificación (no sobrescribe calibración de odómetro con None)."""
        with self._tx() as c:
            self._ensure_vehicle_row(c, profile.vin)
            c.execute(
                """UPDATE vehicles SET
                       year = COALESCE(?, year), make = COALESCE(?, make), model = COALESCE(?, model),
                       trim = COALESCE(?, trim), displacement_l = COALESCE(?, displacement_l),
                       cylinders = COALESCE(?, cylinders), fuel_type = COALESCE(?, fuel_type),
                       protocol = COALESCE(?, protocol),
                       odometer_base_km = COALESCE(?, odometer_base_km),
                       last_distance_since_clear_km = COALESCE(?, last_distance_since_clear_km),
                       updated_at = ?
                   WHERE vin = ?""",
                (
                    profile.year, profile.make, profile.model, profile.trim, profile.displacement_l,
                    profile.cylinders, profile.fuel_type, profile.protocol, profile.odometer_base_km,
                    profile.last_distance_since_clear_km, _iso(), profile.vin,
                ),
            )
            if profile.capabilities is not None:
                c.execute(
                    "UPDATE vehicles SET supported_pids_json = ? WHERE vin = ?",
                    (profile.capabilities.model_dump_json(), profile.vin),
                )

    def save_capabilities(self, vin: str, caps: ECUCapabilities, protocol: str | None) -> None:
        with self._tx() as c:
            self._ensure_vehicle_row(c, vin)
            c.execute(
                "UPDATE vehicles SET supported_pids_json = ?, protocol = COALESCE(?, protocol), updated_at = ? WHERE vin = ?",
                (caps.model_dump_json(), protocol, _iso(), vin),
            )

    def update_odometer_calibration(self, vin: str, base_km: float | None, last_distance_km: float | None) -> None:
        with self._tx() as c:
            self._ensure_vehicle_row(c, vin)
            c.execute(
                "UPDATE vehicles SET odometer_base_km = ?, last_distance_since_clear_km = ?, updated_at = ? WHERE vin = ?",
                (base_km, last_distance_km, _iso(), vin),
            )

    @staticmethod
    def _row_to_vehicle(row: sqlite3.Row) -> VehicleProfile:
        caps = ECUCapabilities.model_validate_json(row["supported_pids_json"]) if row["supported_pids_json"] else None
        return VehicleProfile(
            vin=row["vin"], year=row["year"], make=row["make"], model=row["model"], trim=row["trim"],
            displacement_l=row["displacement_l"], cylinders=row["cylinders"], fuel_type=row["fuel_type"],
            decoded=row["make"] is not None, source="database", protocol=row["protocol"],
            odometer_base_km=row["odometer_base_km"],
            last_distance_since_clear_km=row["last_distance_since_clear_km"], capabilities=caps,
        )

    def get_vehicle(self, vin: str) -> VehicleProfile | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM vehicles WHERE vin = ?", (vin,)).fetchone()
        return None if row is None else self._row_to_vehicle(row)

    def list_vehicles(self) -> list[VehicleProfile]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM vehicles ORDER BY updated_at DESC").fetchall()
        return [self._row_to_vehicle(r) for r in rows]

    # ------------------------------------------------------------------ vin_cache
    def get_vin_cache(self, vin: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT decoded_json FROM vin_cache WHERE vin = ?", (vin,)).fetchone()
        return None if row is None else dict(json.loads(row["decoded_json"]))

    def put_vin_cache(self, vin: str, decoded: dict[str, Any], raw: dict[str, Any], error_code: str | None) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO vin_cache(vin, decoded_json, raw_json, error_code, fetched_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(vin) DO UPDATE SET decoded_json = excluded.decoded_json, raw_json = excluded.raw_json, "
                "error_code = excluded.error_code, fetched_at = excluded.fetched_at",
                (vin, json.dumps(decoded), json.dumps(raw), error_code, _iso()),
            )

    def get_vin_cache_raw(self, vin: str) -> dict[str, Any] | None:
        """Respuesta vPIC completa guardada por el decodificador de identificación (caché sin vencimiento)."""
        with self._lock:
            row = self._conn.execute("SELECT raw_json FROM vin_cache WHERE vin = ?", (vin,)).fetchone()
        if row is None:
            return None
        data = json.loads(row["raw_json"])
        return data if isinstance(data, dict) else None

    # ------------------------------------------------------------------ caché NHTSA con vencimiento
    def nhtsa_vin_cache_get(self, vin: str) -> tuple[Any, datetime, datetime] | None:
        with self._lock:
            row = self._conn.execute("SELECT payload_json, fetched_at, expires_at FROM nhtsa_vin_cache WHERE vin=?",
                                     (vin,)).fetchone()
        if row is None:
            return None
        return (json.loads(row["payload_json"]), datetime.fromisoformat(row["fetched_at"]),
                datetime.fromisoformat(row["expires_at"]))

    def nhtsa_vin_cache_put(self, vin: str, payload: Any, fetched_at: datetime, expires_at: datetime) -> None:
        with self._tx() as c:
            c.execute("INSERT OR REPLACE INTO nhtsa_vin_cache (vin, payload_json, fetched_at, expires_at) "
                      "VALUES (?,?,?,?)", (vin, json.dumps(payload, ensure_ascii=False), _iso(fetched_at),
                                           _iso(expires_at)))

    def nhtsa_recalls_cache_get(self, make: str, model: str, year: int) -> tuple[Any, datetime, datetime] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json, fetched_at, expires_at FROM nhtsa_recalls_cache "
                "WHERE make_norm=? AND model_norm=? AND model_year=?", (make, model, year)).fetchone()
        if row is None:
            return None
        return (json.loads(row["payload_json"]), datetime.fromisoformat(row["fetched_at"]),
                datetime.fromisoformat(row["expires_at"]))

    def nhtsa_recalls_cache_put(self, make: str, model: str, year: int, payload: Any, fetched_at: datetime,
                                expires_at: datetime) -> None:
        with self._tx() as c:
            c.execute("INSERT OR REPLACE INTO nhtsa_recalls_cache (make_norm, model_norm, model_year, payload_json, "
                      "fetched_at, expires_at) VALUES (?,?,?,?,?,?)",
                      (make, model, year, json.dumps(payload, ensure_ascii=False), _iso(fetched_at),
                       _iso(expires_at)))

    def nhtsa_cache_invalidate(self, vin: str | None = None, vehicle: tuple[str, str, int] | None = None) -> int:
        """Borra entradas de la caché NHTSA (un VIN, un año/marca/modelo o todo si no se indica nada)."""
        with self._tx() as c:
            if vin is None and vehicle is None:
                return (c.execute("DELETE FROM nhtsa_vin_cache").rowcount
                        + c.execute("DELETE FROM nhtsa_recalls_cache").rowcount)
            removed = 0
            if vin is not None:
                removed += c.execute("DELETE FROM nhtsa_vin_cache WHERE vin=?", (vin,)).rowcount
            if vehicle is not None:
                removed += c.execute("DELETE FROM nhtsa_recalls_cache WHERE make_norm=? AND model_norm=? "
                                     "AND model_year=?", vehicle).rowcount
            return removed

    # ------------------------------------------------------------------ sessions
    def create_session(
        self,
        vin: str | None,
        mode: SessionMode,
        protocol: str | None,
        adapter_voltage: float | None,
        diagnostic_json: str | None = None,
    ) -> int:
        with self._tx() as c:
            if vin:
                self._ensure_vehicle_row(c, vin)
            cur = c.execute(
                "INSERT INTO sessions(vin, mode, started_at, protocol, adapter_voltage, diagnostic_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (vin, mode, _iso(), protocol, adapter_voltage, diagnostic_json),
            )
        return int(cur.lastrowid or 0)

    def close_session(self, session_id: int, end_reason: str, sample_count: int) -> None:
        with self._tx() as c:
            c.execute(
                "UPDATE sessions SET ended_at = ?, end_reason = ?, sample_count = ? WHERE id = ?",
                (_iso(), end_reason, sample_count, session_id),
            )

    def close_orphan_sessions(self) -> int:
        """Cierra sesiones que quedaron abiertas por un corte abrupto (kill -9, apagón)."""
        with self._tx() as c:
            cur = c.execute(
                "UPDATE sessions SET ended_at = COALESCE((SELECT MAX(ts) FROM telemetry_samples t "
                "WHERE t.session_id = sessions.id), started_at), end_reason = 'interrupted', "
                "sample_count = (SELECT COUNT(*) FROM telemetry_samples t WHERE t.session_id = sessions.id) "
                "WHERE ended_at IS NULL"
            )
        return cur.rowcount

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> SessionRecord:
        return SessionRecord(
            id=row["id"], vin=row["vin"], mode=row["mode"], started_at=datetime.fromisoformat(row["started_at"]),
            ended_at=datetime.fromisoformat(row["ended_at"]) if row["ended_at"] else None,
            end_reason=row["end_reason"], sample_count=row["sample_count"], protocol=row["protocol"],
        )

    def get_session(self, session_id: int) -> SessionRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return None if row is None else self._row_to_session(row)

    def list_sessions(self, limit: int = 20) -> list[SessionRecord]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM sessions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._row_to_session(r) for r in rows]

    # ------------------------------------------------------------------ telemetry
    def insert_samples(self, session_id: int, samples: Sequence[PIDReading]) -> int:
        if not samples:
            return 0
        with self._tx() as c:
            c.executemany(
                "INSERT INTO telemetry_samples(session_id, ts, key, name, value, unit) VALUES (?, ?, ?, ?, ?, ?)",
                [(session_id, _iso(s.timestamp), s.key, s.name, s.value, s.unit) for s in samples],
            )
        return len(samples)

    def session_stats(self, session_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, name, unit, COUNT(*) n, MIN(value) vmin, AVG(value) vavg, MAX(value) vmax "
                "FROM telemetry_samples WHERE session_id = ? GROUP BY key ORDER BY key",
                (session_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ dtc_events
    def insert_dtc_events(
        self, vin: str | None, session_id: int | None, dtcs: Iterable[DTCCode], mil_on: bool | None
    ) -> int:
        rows = [
            (session_id, vin, _iso(), d.code, d.kind, d.description, d.ecu, None if mil_on is None else int(mil_on))
            for d in dtcs
        ]
        if not rows:
            return 0
        with self._tx() as c:
            if vin:
                self._ensure_vehicle_row(c, vin)
            c.executemany(
                "INSERT INTO dtc_events(session_id, vin, ts, code, kind, description, ecu, mil_on) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        return len(rows)

    def get_session_dtcs(self, session_id: int) -> tuple[list[DTCCode], bool | None]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT code, kind, description, ecu, mil_on FROM dtc_events WHERE session_id = ? ORDER BY id",
                (session_id,),
            ).fetchall()
        mil = next((bool(r["mil_on"]) for r in rows if r["mil_on"] is not None), None)
        return [DTCCode(code=r["code"], kind=r["kind"], description=r["description"], ecu=r["ecu"]) for r in rows], mil

    # ------------------------------------------------------------------ lectura de telemetría (Fase 2)
    def get_session_samples(self, session_id: int) -> list[PIDReading]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, key, name, value, unit FROM telemetry_samples WHERE session_id = ? ORDER BY ts, id",
                (session_id,),
            ).fetchall()
        out: list[PIDReading] = []
        for r in rows:
            key = str(r["key"])
            pid = int(key[2:], 16) if len(key) == 4 and key.startswith("01") else None
            out.append(PIDReading(key=key, pid=pid, name=r["name"], value=r["value"], unit=r["unit"],
                                  timestamp=datetime.fromisoformat(r["ts"])))
        return out

    def get_session_diagnostic_json(self, session_id: int) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT diagnostic_json FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return None if row is None or row["diagnostic_json"] is None else str(row["diagnostic_json"])

    def delete_sessions(self, session_ids: Sequence[int]) -> int:
        """Borra sesiones cerradas con sus muestras, marcadores y DIDs (ON DELETE CASCADE).

        Las conversaciones con la IA, los DTCs registrados y las capturas CAN se conservan sin el vínculo
        (ON DELETE SET NULL). Una sesión abierta (grabando ahora) nunca se borra.
        """
        ids = sorted({int(i) for i in session_ids})
        if not ids:
            return 0
        marks = ",".join("?" * len(ids))
        with self._tx() as c:
            open_ids = [r["id"] for r in c.execute(
                f"SELECT id FROM sessions WHERE id IN ({marks}) AND ended_at IS NULL", ids)]
            if open_ids:
                raise ValueError(f"La sesión #{open_ids[0]} se está grabando: detén la grabación antes de borrarla")
            cur = c.execute(f"DELETE FROM sessions WHERE id IN ({marks})", ids)
        return cur.rowcount

    def latest_session_id(self) -> int | None:
        with self._lock:
            row = self._conn.execute("SELECT MAX(id) AS id FROM sessions").fetchone()
        return None if row is None or row["id"] is None else int(row["id"])

    # ------------------------------------------------------------------ ai_conversations / ai_messages
    def create_conversation(
        self, session_id: int | None, vin: str | None, model: str, title: str, snapshot_json: str,
        provider: str = "claude", case_id: int | None = None,
    ) -> int:
        now = _iso()
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO ai_conversations(session_id, vin, model, title, snapshot_json, created_at, updated_at, "
                "provider, case_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, vin, model, title, snapshot_json, now, now, provider, case_id),
            )
        return int(cur.lastrowid or 0)

    def set_conversation_card(self, conversation_id: int, card_json: str) -> None:
        with self._tx() as c:
            c.execute("UPDATE ai_conversations SET card_json = ?, updated_at = ? WHERE id = ?",
                      (card_json, _iso(), conversation_id))

    def add_ai_message(
        self,
        conversation_id: int,
        role: str,
        kind: str,
        text: str,
        content: Any,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ) -> int:
        now = _iso()
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO ai_messages(conversation_id, role, kind, text, content_json, input_tokens, output_tokens, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (conversation_id, role, kind, text, json.dumps(content, ensure_ascii=False), input_tokens,
                 output_tokens, now),
            )
            c.execute("UPDATE ai_conversations SET updated_at = ? WHERE id = ?", (now, conversation_id))
        return int(cur.lastrowid or 0)

    @staticmethod
    def _row_to_conversation(row: sqlite3.Row) -> ConversationRecord:
        return ConversationRecord(
            id=row["id"], session_id=row["session_id"], vin=row["vin"], model=row["model"], title=row["title"],
            provider=row["provider"], created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            case_id=row["case_id"],
        )

    def get_conversation(self, conversation_id: int) -> ConversationRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM ai_conversations WHERE id = ?", (conversation_id,)).fetchone()
        return None if row is None else self._row_to_conversation(row)

    def get_conversation_card_json(self, conversation_id: int) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT card_json FROM ai_conversations WHERE id = ?",
                                     (conversation_id,)).fetchone()
        return None if row is None or row["card_json"] is None else str(row["card_json"])

    def latest_conversation_for_session(self, session_id: int) -> ConversationRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM ai_conversations WHERE session_id = ? AND card_json IS NOT NULL ORDER BY id DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        return None if row is None else self._row_to_conversation(row)

    def list_conversations(self, limit: int = 20) -> list[ConversationRecord]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM ai_conversations ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._row_to_conversation(r) for r in rows]

    def get_ai_messages(self, conversation_id: int) -> list[tuple[ChatMessage, Any]]:
        """Mensajes en orden, cada uno con sus bloques de contenido de la API (para re-enviar)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM ai_messages WHERE conversation_id = ? ORDER BY id", (conversation_id,)
            ).fetchall()
        return [
            (
                ChatMessage(
                    id=r["id"], conversation_id=r["conversation_id"], role=r["role"], kind=r["kind"], text=r["text"],
                    created_at=datetime.fromisoformat(r["created_at"]), input_tokens=r["input_tokens"],
                    output_tokens=r["output_tokens"],
                ),
                json.loads(r["content_json"]),
            )
            for r in rows
        ]

    # ------------------------------------------------------------------ ai_offline_queue
    def enqueue_ai_job(
        self,
        kind: str,
        session_id: int | None,
        conversation_id: int | None,
        question: str | None,
        snapshot_json: str | None,
        error: str | None,
        provider: str = "claude",
        case_id: int | None = None,
        attachment_ids: Sequence[int] = (),
    ) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO ai_offline_queue(kind, session_id, conversation_id, question, snapshot_json, last_error, "
                "created_at, provider, case_id, attachment_ids_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (kind, session_id, conversation_id, question, snapshot_json, error, _iso(), provider, case_id,
                 json.dumps([int(i) for i in attachment_ids])),
            )
        return int(cur.lastrowid or 0)

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> OfflinePromptJob:
        return OfflinePromptJob(
            id=row["id"], kind=row["kind"], status=row["status"], session_id=row["session_id"],
            conversation_id=row["conversation_id"], question=row["question"], snapshot_json=row["snapshot_json"],
            attempts=row["attempts"], last_error=row["last_error"], created_at=datetime.fromisoformat(row["created_at"]),
            processed_at=datetime.fromisoformat(row["processed_at"]) if row["processed_at"] else None,
            result_conversation_id=row["result_conversation_id"], provider=row["provider"],
            case_id=row["case_id"], attachment_ids=json.loads(row["attachment_ids_json"] or "[]"),
        )

    def list_ai_jobs(self, status: str | None = None, limit: int = 100) -> list[OfflinePromptJob]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM ai_offline_queue WHERE status = ? ORDER BY id LIMIT ?", (status, limit)
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM ai_offline_queue ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._row_to_job(r) for r in rows]

    def update_ai_job(
        self,
        job_id: int,
        status: str,
        error: str | None = None,
        result_conversation_id: int | None = None,
        count_attempt: bool = False,
    ) -> None:
        processed = _iso() if status in ("done", "failed") else None
        with self._tx() as c:
            c.execute(
                "UPDATE ai_offline_queue SET status = ?, "
                "last_error = CASE WHEN ? = 'done' THEN NULL ELSE COALESCE(?, last_error) END, "
                "result_conversation_id = COALESCE(?, result_conversation_id), processed_at = COALESCE(?, processed_at), "
                "attempts = attempts + ? WHERE id = ?",
                (status, status, error, result_conversation_id, processed, 1 if count_attempt else 0, job_id),
            )

    def reassign_ai_jobs(self, provider: str) -> int:
        """Pasa los trabajos pendientes a otro proveedor (y les devuelve los intentos)."""
        with self._tx() as c:
            cur = c.execute("UPDATE ai_offline_queue SET provider = ?, attempts = 0 "
                            "WHERE status = 'pending' AND provider != ?", (provider, provider))
        return int(cur.rowcount or 0)

    def reset_stuck_ai_jobs(self) -> int:
        """Trabajos que quedaron en 'processing' por un corte vuelven a 'pending'."""
        with self._tx() as c:
            cur = c.execute("UPDATE ai_offline_queue SET status = 'pending' WHERE status = 'processing'")
        return cur.rowcount

    # ------------------------------------------------------------------ diagnostic_cases (taller)
    def _row_to_case(self, row: sqlite3.Row) -> DiagnosticCase:
        checkpoint = CaseCheckpoint.model_validate_json(row["checkpoint_json"]) if row["checkpoint_json"] else None
        name = None
        if row["vin"]:
            vehicle = self._conn.execute("SELECT year, make, model FROM vehicles WHERE vin = ?", (row["vin"],)).fetchone()
            if vehicle is not None:
                name = " ".join(str(vehicle[k]) for k in ("year", "make", "model") if vehicle[k]) or None
        return DiagnosticCase(
            id=row["id"], vin=row["vin"], plate=row["plate"], customer=row["customer"], title=row["title"],
            status=row["status"], notes=row["notes"], checkpoint=checkpoint, vehicle_name=name,
            created_at=datetime.fromisoformat(row["created_at"]), updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def create_case(self, vin: str | None = None, plate: str | None = None, customer: str | None = None,
                    title: str = "") -> int:
        now = _iso()
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO diagnostic_cases(vin, plate, customer, title, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)", (vin, plate, customer, title, now, now))
        return int(cur.lastrowid or 0)

    _CASE_FIELDS = frozenset({"vin", "plate", "customer", "title", "status", "notes", "checkpoint_json"})

    def update_case(self, case_id: int, **fields: Any) -> None:
        unknown = set(fields) - self._CASE_FIELDS
        if unknown:
            raise ValueError(f"Campos de caso desconocidos: {', '.join(sorted(unknown))}")
        assignments = "".join(f"{name} = ?, " for name in fields)   # sin campos: sólo marca la actividad
        with self._tx() as c:
            c.execute(f"UPDATE diagnostic_cases SET {assignments}updated_at = ? WHERE id = ?",
                      (*fields.values(), _iso(), case_id))

    def get_case(self, case_id: int) -> DiagnosticCase | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM diagnostic_cases WHERE id = ?", (case_id,)).fetchone()
            return None if row is None else self._row_to_case(row)

    def list_cases(self, limit: int = 30, include_resolved: bool = True) -> list[DiagnosticCase]:
        where = "" if include_resolved else "WHERE status != 'resolved'"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM diagnostic_cases {where} ORDER BY updated_at DESC, id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [self._row_to_case(r) for r in rows]

    def find_cases(self, query: str, limit: int = 30) -> list[DiagnosticCase]:
        """Por VIN (completo o final), placa o alias del cliente; sin distinguir mayúsculas, espacios ni guiones."""
        needle = "".join(ch for ch in query.upper() if ch.isalnum())
        if not needle:
            return self.list_cases(limit)
        like = f"%{needle}%"
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM diagnostic_cases WHERE UPPER(COALESCE(vin, '')) LIKE ? "
                "OR REPLACE(REPLACE(UPPER(COALESCE(plate, '')), ' ', ''), '-', '') LIKE ? "
                "OR REPLACE(REPLACE(UPPER(COALESCE(customer, '')), ' ', ''), '-', '') LIKE ? "
                "OR REPLACE(REPLACE(UPPER(title), ' ', ''), '-', '') LIKE ? ORDER BY updated_at DESC, id DESC LIMIT ?",
                (like, like, like, like, limit)).fetchall()
            return [self._row_to_case(r) for r in rows]

    def merge_case_rows(self, source_id: int, target_id: int) -> None:
        """Mueve sesiones, conversaciones, fotos y consultas pendientes de `source_id` a `target_id` y borra
        `source_id`, todo en una transacción. Los archivos de fotos no se mueven: su ruta es relativa."""
        if source_id == target_id:
            raise ValueError("Un caso no se puede unir consigo mismo")
        with self._tx() as c:
            for table in ("sessions", "ai_conversations", "ai_offline_queue", "chat_attachments"):
                c.execute(f"UPDATE {table} SET case_id = ? WHERE case_id = ?", (target_id, source_id))
            c.execute("DELETE FROM diagnostic_cases WHERE id = ?", (source_id,))
            c.execute("UPDATE diagnostic_cases SET updated_at = ? WHERE id = ?", (_iso(), target_id))

    def case_usage(self, case_id: int) -> dict[str, int]:
        """Cuántas sesiones, conversaciones, fotos y consultas pendientes cuelgan de un caso."""
        out: dict[str, int] = {}
        for table in ("sessions", "ai_conversations", "chat_attachments", "ai_offline_queue"):
            row = self._conn.execute(f"SELECT COUNT(*) FROM {table} WHERE case_id = ?", (case_id,)).fetchone()
            out[table] = int(row[0])
        return out

    def delete_case(self, case_id: int) -> list[str]:
        """Borra el caso, sus fotos y sus consultas pendientes a la IA. Las sesiones y conversaciones se
        conservan sin caso. Devuelve las rutas (relativas) de las fotos borradas, para quitar los archivos."""
        with self._tx() as c:
            paths = [str(r[0]) for r in c.execute("SELECT file_path FROM chat_attachments WHERE case_id = ?",
                                                  (case_id,))]
            c.execute("DELETE FROM ai_offline_queue WHERE case_id = ?", (case_id,))
            c.execute("DELETE FROM chat_attachments WHERE case_id = ?", (case_id,))
            c.execute("DELETE FROM diagnostic_cases WHERE id = ?", (case_id,))
        return paths

    def link_session_to_case(self, session_id: int, case_id: int) -> None:
        with self._tx() as c:
            c.execute("UPDATE sessions SET case_id = ? WHERE id = ?", (case_id, session_id))

    def set_conversation_case(self, conversation_id: int, case_id: int) -> None:
        with self._tx() as c:
            c.execute("UPDATE ai_conversations SET case_id = ? WHERE id = ?", (case_id, conversation_id))

    def case_session_ids(self, case_id: int) -> list[int]:
        with self._lock:
            return [int(r["id"]) for r in self._conn.execute(
                "SELECT id FROM sessions WHERE case_id = ? ORDER BY id", (case_id,))]

    def case_conversations(self, case_id: int) -> list[ConversationRecord]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM ai_conversations WHERE case_id = ? ORDER BY id",
                                      (case_id,)).fetchall()
        return [self._row_to_conversation(r) for r in rows]

    # ------------------------------------------------------------------ chat_attachments
    @staticmethod
    def _row_to_attachment(row: sqlite3.Row) -> ChatAttachment:
        return ChatAttachment(
            id=row["id"], case_id=row["case_id"], message_id=row["message_id"], file_path=row["file_path"],
            mime_type=row["mime_type"], width=row["width"], height=row["height"], size_bytes=row["size_bytes"],
            sha256=row["sha256"], original_name=row["original_name"], caption=row["caption"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def add_attachment(self, case_id: int, file_path: str, mime_type: str, width: int, height: int,
                       size_bytes: int, sha256: str, original_name: str = "", caption: str = "") -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO chat_attachments(case_id, file_path, mime_type, width, height, size_bytes, sha256, "
                "original_name, caption, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (case_id, file_path, mime_type, width, height, size_bytes, sha256, original_name, caption, _iso()))
            c.execute("UPDATE diagnostic_cases SET updated_at = ? WHERE id = ?", (_iso(), case_id))
        return int(cur.lastrowid or 0)

    def get_attachments(self, ids: Sequence[int]) -> list[ChatAttachment]:
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        with self._lock:
            rows = {r["id"]: r for r in self._conn.execute(
                f"SELECT * FROM chat_attachments WHERE id IN ({marks})", [int(i) for i in ids])}
        return [self._row_to_attachment(rows[i]) for i in ids if i in rows]

    def link_attachments(self, ids: Sequence[int], message_id: int) -> None:
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        with self._tx() as c:
            c.execute(f"UPDATE chat_attachments SET message_id = ? WHERE id IN ({marks})",
                      (message_id, *[int(i) for i in ids]))

    def case_attachments(self, case_id: int) -> list[ChatAttachment]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM chat_attachments WHERE case_id = ? ORDER BY id",
                                      (case_id,)).fetchall()
        return [self._row_to_attachment(r) for r in rows]

    def delete_attachment(self, attachment_id: int) -> ChatAttachment | None:
        """Quita una foto que todavía no se envió (las enviadas son parte del historial)."""
        with self._tx() as c:
            row = c.execute("SELECT * FROM chat_attachments WHERE id = ? AND message_id IS NULL",
                            (attachment_id,)).fetchone()
            if row is None:
                return None
            c.execute("DELETE FROM chat_attachments WHERE id = ?", (attachment_id,))
        return self._row_to_attachment(row)

    # ------------------------------------------------------------------ session_markers (Fase 3)
    def add_marker(self, session_id: int, label: str, ts: datetime | None = None) -> int:
        with self._tx() as c:
            cur = c.execute("INSERT INTO session_markers(session_id, ts, label) VALUES (?, ?, ?)",
                            (session_id, _iso(ts), label.strip() or "marcador"))
        return int(cur.lastrowid or 0)

    def get_markers(self, session_id: int) -> list[tuple[datetime, str]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, label FROM session_markers WHERE session_id = ? ORDER BY ts", (session_id,)
            ).fetchall()
        return [(datetime.fromisoformat(r["ts"]), str(r["label"])) for r in rows]

    def delete_ai_jobs(self, statuses: Sequence[str]) -> int:
        """Vacía la cola offline (sólo los estados indicados)."""
        if not statuses:
            return 0
        marks = ",".join("?" for _ in statuses)
        with self._tx() as c:
            cur = c.execute(f"DELETE FROM ai_offline_queue WHERE status IN ({marks})", tuple(statuses))
        return cur.rowcount

    # ------------------------------------------------------------------ extended_readings (Fase 4)
    # ------------------------------------------------------------------ did_support / did_calibrations
    def did_support(self, vin: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM did_support WHERE vin = ? ORDER BY tx_header, request",
                                      (vin,)).fetchall()
        return [dict(r) for r in rows]

    def upsert_did_support(self, vin: str, tx_header: str, request: str, supported: bool, nrc: int | None,
                           detail: str | None, profile: str | None) -> None:
        now = _iso()
        with self._tx() as c:
            c.execute(
                "INSERT INTO did_support(vin, tx_header, request, supported, nrc, detail, profile, first_seen, "
                "last_seen) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(vin, tx_header, request) DO UPDATE SET "
                "supported = excluded.supported, nrc = excluded.nrc, detail = excluded.detail, "
                "profile = excluded.profile, last_seen = excluded.last_seen",
                (vin, tx_header, request, int(supported), nrc, detail, profile, now, now))

    def forget_did_support(self, vin: str) -> int:
        with self._tx() as c:
            cur = c.execute("DELETE FROM did_support WHERE vin = ?", (vin,))
        return cur.rowcount

    def add_did_calibration(self, vin: str, signal_id: str, name: str, unit: str, app_value: float,
                            reference_value: float, mode: str, instrument: str | None, note: str | None) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO did_calibrations(vin, signal_id, name, unit, app_value, reference_value, mode, "
                "instrument, note, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (vin, signal_id, name, unit, app_value, reference_value, mode, instrument, note, _iso()))
        return int(cur.lastrowid or 0)

    def did_calibrations(self, vin: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM did_calibrations WHERE vin = ? ORDER BY signal_id, id",
                                      (vin,)).fetchall()
        return [dict(r) for r in rows]

    def delete_did_calibrations(self, vin: str, signal_id: str) -> int:
        with self._tx() as c:
            cur = c.execute("DELETE FROM did_calibrations WHERE vin = ? AND signal_id = ?", (vin, signal_id))
        return cur.rowcount

    def insert_extended_readings(
        self, session_id: int | None, vin: str | None, readings: Sequence[ExtendedReading]
    ) -> int:
        rows = [(session_id, vin, _iso(r.timestamp), r.profile, r.module, r.mode, r.did, r.key, r.name, r.value,
                 r.unit, r.raw_hex, r.status, r.detail) for r in readings]
        if not rows:
            return 0
        with self._tx() as c:
            c.executemany(
                "INSERT INTO extended_readings(session_id, vin, ts, profile, module, mode, did, key, name, value, "
                "unit, raw_hex, status, detail) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        return len(rows)

    def get_extended_readings(self, session_id: int) -> list[ExtendedReading]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM extended_readings WHERE session_id = ? ORDER BY ts, id", (session_id,)
            ).fetchall()
        return [ExtendedReading(profile=r["profile"], key=r["key"], name=r["name"], module=r["module"], did=r["did"],
                                mode=r["mode"], value=r["value"], unit=r["unit"], raw_hex=r["raw_hex"],
                                status=r["status"], detail=r["detail"], timestamp=datetime.fromisoformat(r["ts"]))
                for r in rows]

    # ------------------------------------------------------------------ vehicle_notes (Fase 4)
    @staticmethod
    def _note(row: sqlite3.Row) -> VehicleNote:
        return VehicleNote(
            id=row["id"], vin=row["vin"], year=row["year"], make=row["make"], model=row["model"],
            engine=row["engine"], category=row["category"], title=row["title"], body=row["body"],
            value=row["value"], unit=row["unit"], file_path=row["file_path"], source=row["source"],
            source_ref=row["source_ref"], tags=[t for t in row["tags"].split(",") if t], pinned=bool(row["pinned"]),
            created_at=datetime.fromisoformat(row["created_at"]), updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def save_note(self, note: VehicleNote) -> int:
        values = (note.vin, note.year, note.make.upper() if note.make else None,
                  note.model.upper() if note.model else None, note.engine, note.category, note.title, note.body,
                  note.value, note.unit, note.file_path, note.source, note.source_ref, ",".join(note.tags),
                  int(note.pinned))
        with self._tx() as c:
            if note.id is None:
                cur = c.execute(
                    "INSERT INTO vehicle_notes(vin, year, make, model, engine, category, title, body, value, unit, "
                    "file_path, source, source_ref, tags, pinned, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (*values, _iso(note.created_at), _iso()))
                return int(cur.lastrowid or 0)
            c.execute(
                "UPDATE vehicle_notes SET vin=?, year=?, make=?, model=?, engine=?, category=?, title=?, body=?, "
                "value=?, unit=?, file_path=?, source=?, source_ref=?, tags=?, pinned=?, updated_at=? WHERE id=?",
                (*values, _iso(), note.id))
            return note.id

    def insert_bulletin_if_new(self, note: VehicleNote) -> bool:
        """Boletines NHTSA: no duplica la misma campaña para el mismo vehículo."""
        try:
            self.save_note(note)
        except sqlite3.IntegrityError:
            return False
        return True

    def get_note(self, note_id: int) -> VehicleNote | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM vehicle_notes WHERE id = ?", (note_id,)).fetchone()
        return self._note(row) if row else None

    def delete_note(self, note_id: int) -> bool:
        with self._tx() as c:
            return c.execute("DELETE FROM vehicle_notes WHERE id = ?", (note_id,)).rowcount > 0

    def set_note_pinned(self, note_id: int, pinned: bool) -> None:
        with self._tx() as c:
            c.execute("UPDATE vehicle_notes SET pinned = ?, updated_at = ? WHERE id = ?", (int(pinned), _iso(), note_id))

    _VEHICLE_SCOPE = (
        "(vin = :vin OR (vin IS NULL AND make = :make AND model = :model "
        "AND (year IS NULL OR :year IS NULL OR year = :year)))"
    )

    def notes_for_vehicle(
        self, vin: str | None, make: str | None, model: str | None, year: int | None, limit: int = 500
    ) -> list[VehicleNote]:
        params = {"vin": vin, "make": (make or "").upper(), "model": (model or "").upper(), "year": year,
                  "limit": limit}
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM vehicle_notes WHERE {self._VEHICLE_SCOPE} "
                "ORDER BY pinned DESC, updated_at DESC LIMIT :limit", params).fetchall()
        return [self._note(r) for r in rows]

    def search_notes(
        self, query: str, vin: str | None, make: str | None, model: str | None, year: int | None, limit: int = 20
    ) -> list[tuple[VehicleNote, float]]:
        """Búsqueda FTS5 (bm25) limitada al vehículo. `query` ya debe venir en sintaxis FTS5."""
        params = {"q": query, "vin": vin, "make": (make or "").upper(), "model": (model or "").upper(), "year": year,
                  "limit": limit}
        with self._lock:
            rows = self._conn.execute(
                "SELECT n.*, bm25(vehicle_notes_fts) AS score FROM vehicle_notes_fts "
                "JOIN vehicle_notes n ON n.id = vehicle_notes_fts.rowid "
                f"WHERE vehicle_notes_fts MATCH :q AND {self._VEHICLE_SCOPE} "
                "ORDER BY score LIMIT :limit", params).fetchall()
        return [(self._note(r), float(r["score"])) for r in rows]

    # ------------------------------------------------------------------ can_captures (Fase 4)
    # ------------------------------------------------------------------ OBDex
    def obdex_store(self, dtcs: Sequence[OBDexDTCInfo], relations: Sequence[DTCRelation],
                    pids: Sequence[OBDexPIDSpec], *, source: str, meta: dict[str, str] | None = None) -> None:
        """Guarda un lote OBDex en una sola transacción. Idempotente: reimportar deja el mismo estado.

        - DTCs: se sobrescriben por código.
        - Relaciones: se reemplazan las de este `source`; las de otra fuente (p. ej. los vínculos de causa
          raíz curados en la semilla) se conservan si ya existían.
        - PIDs: se sobrescriben, pero los rangos normales y el nombre corto curados se conservan cuando la
          fuente nueva no los trae (OBDex no publica rangos normales).
        """
        dtc_rows = [(d.code, d.category, int(d.is_generic), d.title, d.description,
                     json.dumps(d.symptoms, ensure_ascii=False),
                     json.dumps([c.model_dump() for c in d.causes], ensure_ascii=False), d.severity,
                     json.dumps({"mil": d.mil, "emissions_relevant": d.emissions_relevant,
                                 "limp_mode_possible": d.limp_mode_possible}), d.repair_difficulty,
                     json.dumps(d.related_codes), d.source) for d in dtcs]
        rel_rows = [(r.dtc_code, r.related_code, r.relation_type, source) for r in relations]
        pid_rows = [(p.pid_hex, p.mode, p.pid, p.name, p.short_name, p.unit, p.min_value, p.max_value, p.normal_min,
                     p.normal_max, p.formula, p.bytes_expected, p.description, source) for p in pids]
        with self._tx() as conn:
            conn.executemany(
                "INSERT INTO obdex_dtcs (code, category, is_generic, title, description, symptoms_json, causes_json, "
                "severity, flags_json, repair_difficulty, related_json, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(code) DO UPDATE SET category=excluded.category, is_generic=excluded.is_generic, "
                "title=excluded.title, description=excluded.description, symptoms_json=excluded.symptoms_json, "
                "causes_json=excluded.causes_json, severity=excluded.severity, flags_json=excluded.flags_json, "
                "repair_difficulty=excluded.repair_difficulty, related_json=excluded.related_json, "
                "source=excluded.source", dtc_rows)
            conn.execute("DELETE FROM obdex_dtc_relations WHERE source = ?", (source,))
            conn.executemany(
                "INSERT OR IGNORE INTO obdex_dtc_relations (dtc_code, related_code, relation_type, source) "
                "VALUES (?,?,?,?)", rel_rows)
            conn.executemany(
                "INSERT INTO obdex_pids (pid_hex, mode, pid, name, short_name, unit, min_value, max_value, normal_min, "
                "normal_max, formula, bytes_expected, description, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(pid_hex) DO UPDATE SET mode=excluded.mode, pid=excluded.pid, name=excluded.name, "
                "short_name=COALESCE(excluded.short_name, obdex_pids.short_name), unit=excluded.unit, "
                "min_value=excluded.min_value, max_value=excluded.max_value, "
                "normal_min=COALESCE(excluded.normal_min, obdex_pids.normal_min), "
                "normal_max=COALESCE(excluded.normal_max, obdex_pids.normal_max), formula=excluded.formula, "
                "bytes_expected=excluded.bytes_expected, "
                "description=COALESCE(excluded.description, obdex_pids.description), source=excluded.source",
                pid_rows)
            if meta:
                conn.executemany("INSERT OR REPLACE INTO obdex_meta (key, value) VALUES (?, ?)", list(meta.items()))

    @staticmethod
    def _obdex_dtc(row: sqlite3.Row) -> OBDexDTCInfo:
        flags = json.loads(row["flags_json"])
        return OBDexDTCInfo(
            code=row["code"], category=row["category"], is_generic=bool(row["is_generic"]), title=row["title"],
            description=row["description"], symptoms=json.loads(row["symptoms_json"]),
            causes=[OBDexCause.model_validate(c) for c in json.loads(row["causes_json"])], severity=row["severity"],
            mil=flags.get("mil"), emissions_relevant=flags.get("emissions_relevant"),
            limp_mode_possible=flags.get("limp_mode_possible"), repair_difficulty=row["repair_difficulty"],
            related_codes=json.loads(row["related_json"]), source=row["source"])

    def obdex_dtcs(self, codes: Iterable[str]) -> dict[str, OBDexDTCInfo]:
        wanted = sorted({c.upper() for c in codes})
        if not wanted:
            return {}
        marks = ",".join("?" * len(wanted))
        with self._lock:
            rows = self._conn.execute(f"SELECT * FROM obdex_dtcs WHERE code IN ({marks})", wanted).fetchall()
        return {r["code"]: self._obdex_dtc(r) for r in rows}

    def obdex_relations_among(self, codes: Iterable[str]) -> list[DTCRelation]:
        """Vínculos en los que ambos extremos están en `codes` (consulta por índice, ambos sentidos)."""
        wanted = sorted({c.upper() for c in codes})
        if len(wanted) < 2:
            return []
        marks = ",".join("?" * len(wanted))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT dtc_code, related_code, relation_type FROM obdex_dtc_relations "
                f"WHERE dtc_code IN ({marks}) AND related_code IN ({marks})", wanted + wanted).fetchall()
        return [DTCRelation(dtc_code=r["dtc_code"], related_code=r["related_code"], relation_type=r["relation_type"])
                for r in rows]

    def obdex_search(self, text: str, limit: int = 20) -> list[OBDexDTCInfo]:
        pattern = f"%{text}%"
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM obdex_dtcs WHERE code LIKE ? OR title LIKE ? ORDER BY code LIMIT ?",
                (pattern, pattern, limit)).fetchall()
        return [self._obdex_dtc(r) for r in rows]

    def obdex_pids(self, pid_hexes: Iterable[str] | None = None) -> dict[str, OBDexPIDSpec]:
        with self._lock:
            if pid_hexes is None:
                rows = self._conn.execute("SELECT * FROM obdex_pids ORDER BY pid_hex").fetchall()
            else:
                wanted = sorted({p.upper() for p in pid_hexes})
                if not wanted:
                    return {}
                rows = self._conn.execute(
                    f"SELECT * FROM obdex_pids WHERE pid_hex IN ({','.join('?' * len(wanted))})", wanted).fetchall()
        return {r["pid_hex"]: OBDexPIDSpec(
            pid_hex=r["pid_hex"], mode=r["mode"], pid=r["pid"], name=r["name"], short_name=r["short_name"],
            unit=r["unit"], min_value=r["min_value"], max_value=r["max_value"], normal_min=r["normal_min"],
            normal_max=r["normal_max"], formula=r["formula"], bytes_expected=r["bytes_expected"],
            description=r["description"]) for r in rows}

    def obdex_stats(self) -> dict[str, str]:
        with self._lock:
            counts = {
                "dtcs": self._conn.execute("SELECT COUNT(*) FROM obdex_dtcs").fetchone()[0],
                "relations": self._conn.execute("SELECT COUNT(*) FROM obdex_dtc_relations").fetchone()[0],
                "pids": self._conn.execute("SELECT COUNT(*) FROM obdex_pids").fetchone()[0],
            }
            meta = {r["key"]: r["value"] for r in self._conn.execute("SELECT key, value FROM obdex_meta")}
        return {**{k: str(v) for k, v in counts.items()}, **meta}

    # ------------------------------------------------------------------ NHTSA
    def nhtsa_cache_get(self, kind: str, make: str, model: str, year: int) -> tuple[datetime, list[Any]] | None:
        if kind == "recalls":          # desde v15 los recalls viven en nhtsa_recalls_cache (con vencimiento)
            recalls = self.nhtsa_recalls_cache_get(make, model, year)
            return (recalls[1], list(recalls[0])) if recalls is not None else None
        with self._lock:
            row = self._conn.execute(
                "SELECT fetched_at, payload_json FROM nhtsa_cache WHERE kind=? AND make=? AND model=? AND year=?",
                (kind, make, model, year)).fetchone()
        if row is None:
            return None
        return datetime.fromisoformat(row["fetched_at"]), json.loads(row["payload_json"])

    def nhtsa_cache_put(self, kind: str, make: str, model: str, year: int, items: Sequence[dict[str, Any]]) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO nhtsa_cache (kind, make, model, year, fetched_at, status, item_count, "
                "payload_json) VALUES (?,?,?,?,?,?,?,?)",
                (kind, make, model, year, _iso(), "ok" if items else "empty", len(items),
                 json.dumps(list(items), ensure_ascii=False, separators=(",", ":"))))

    def nhtsa_tsbs_insert(self, rows: Sequence[tuple[Any, ...]]) -> None:
        """rows = (nhtsa_id, make, model, year, document_id, comm_date, comm_type, components, summary)."""
        with self._tx() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO nhtsa_tsb_docs (nhtsa_id, document_id, comm_date, comm_type, summary) "
                "VALUES (?,?,?,?,?)", [(r[0], r[4], r[5], r[6], r[8]) for r in rows])
            conn.executemany(
                "INSERT OR REPLACE INTO nhtsa_tsb_vehicles (make, model, year, nhtsa_id, components) "
                "VALUES (?,?,?,?,?)", [(r[1], r[2], r[3], r[0], r[7]) for r in rows])

    def nhtsa_tsb_file_done(self, name: str, rows: int, makes: str) -> None:
        with self._tx() as conn:
            conn.execute("INSERT OR REPLACE INTO nhtsa_tsb_files (name, imported_at, rows, makes) VALUES (?,?,?,?)",
                         (name, _iso(), rows, makes))

    def nhtsa_tsb_make_done(self, make: str, rows: int, files: str) -> None:
        with self._tx() as conn:
            conn.execute("INSERT OR REPLACE INTO nhtsa_tsb_makes (make, imported_at, rows, files) VALUES (?,?,?,?)",
                         (make, _iso(), rows, files))

    def nhtsa_tsb_makes(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self._conn.execute("SELECT make FROM nhtsa_tsb_makes")}

    def nhtsa_cache_has(self, kind: str, make: str, model: str, year: int) -> bool:
        if kind == "recalls":
            return self.nhtsa_recalls_cache_get(make, model, year) is not None
        with self._lock:
            return self._conn.execute("SELECT 1 FROM nhtsa_cache WHERE kind=? AND make=? AND model=? AND year=?",
                                      (kind, make, model, year)).fetchone() is not None

    def nhtsa_tsbs_for(self, make: str, model: str, year: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT d.nhtsa_id, d.document_id, d.comm_date, d.comm_type, v.components, d.summary "
                "FROM nhtsa_tsb_vehicles v JOIN nhtsa_tsb_docs d ON d.nhtsa_id = v.nhtsa_id "
                "WHERE v.make = ? AND v.model = ? AND v.year = ? ORDER BY d.comm_date DESC",
                (make, model, year)).fetchall()
        return [dict(r) for r in rows]

    def nhtsa_stats(self) -> dict[str, Any]:
        with self._lock:
            files = [dict(r) for r in self._conn.execute("SELECT * FROM nhtsa_tsb_files ORDER BY name")]
            cached = [dict(r) for r in self._conn.execute(
                "SELECT kind, make, model, year, fetched_at, item_count FROM nhtsa_cache ORDER BY make, model, year")]
            tsbs = self._conn.execute("SELECT COUNT(*) FROM nhtsa_tsb_vehicles").fetchone()[0]
        return {"tsb_rows": tsbs, "tsb_files": files, "cache": cached}

    # ------------------------------------------------------------------ Mode 06
    def save_monitor_report(self, vin: str, report: MonitorReport) -> int:
        rows = [(vin, _iso(report.read_at), t.ecu, t.mid, t.tid, t.uasid, t.value, t.min_limit, t.max_limit, t.unit,
                 t.status) for t in report.tests]
        with self._lock:
            self._conn.executemany(
                "INSERT INTO monitor_results (vin, read_at, ecu, mid, tid, uasid, value, min_limit, max_limit, unit, "
                "status) VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
            self._conn.commit()
        return len(rows)

    def latest_monitor_values(self, vin: str) -> dict[tuple[str, int, int], tuple[float, datetime]]:
        """(ecu, mid, tid) → (valor, fecha) de la lectura guardada más reciente de cada prueba completada."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT ecu, mid, tid, value, read_at FROM monitor_results m WHERE vin = ? AND status != 'incomplete' "
                "AND read_at = (SELECT MAX(read_at) FROM monitor_results x WHERE x.vin = m.vin AND x.ecu = m.ecu "
                "AND x.mid = m.mid AND x.tid = m.tid AND x.status != 'incomplete')", (vin,)).fetchall()
        return {(r["ecu"], int(r["mid"]), int(r["tid"])): (float(r["value"]), datetime.fromisoformat(r["read_at"]))
                for r in rows}

    def monitor_history(self, vin: str, ecu: str, mid: int, tid: int, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT read_at, value, min_limit, max_limit, unit, status FROM monitor_results WHERE vin = ? AND "
                "ecu = ? AND mid = ? AND tid = ? ORDER BY read_at DESC LIMIT ?", (vin, ecu, mid, tid, limit)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ v10: seguimiento de códigos
    def add_diagnostic_check(self, vin: str, source: str, dtcs: Sequence[dict[str, Any]], incomplete: Sequence[str],
                             mil_on: bool | None, odometer_km: float | None, ts: datetime | None = None) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO diagnostic_checks (vin, ts, source, odometer_km, mil_on, dtcs_json, incomplete_json) "
                "VALUES (?,?,?,?,?,?,?)",
                (vin, _iso(ts), source, odometer_km, None if mil_on is None else int(mil_on),
                 json.dumps(list(dtcs), ensure_ascii=False), json.dumps(list(incomplete), ensure_ascii=False)))
            return int(cur.lastrowid or 0)

    def diagnostic_checks(self, vin: str, limit: int = 200) -> list[dict[str, Any]]:
        """Revisiones del auto, de la más vieja a la más reciente (las últimas ``limit``)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM (SELECT * FROM diagnostic_checks WHERE vin = ? ORDER BY ts DESC, id DESC LIMIT ?) "
                "ORDER BY ts, id", (vin, limit)).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["dtcs"] = json.loads(item.pop("dtcs_json"))
            item["incomplete"] = json.loads(item.pop("incomplete_json"))
            item["ts"] = datetime.fromisoformat(item["ts"])
            item["mil_on"] = None if item["mil_on"] is None else bool(item["mil_on"])
            out.append(item)
        return out

    # ------------------------------------------------------------------ v10: mantenimiento
    def maintenance_items(self, vin: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM maintenance_items WHERE vin = ? ORDER BY id", (vin,)).fetchall()
        return [dict(r) for r in rows]

    def upsert_maintenance_item(self, vin: str, kind: str, label: str, interval_km: float | None,
                                interval_months: int | None, last_km: float | None = None,
                                last_date: str | None = None, notes: str | None = None) -> int:
        with self._tx() as c:
            c.execute(
                "INSERT INTO maintenance_items (vin, kind, label, interval_km, interval_months, last_km, last_date, "
                "notes, created_at) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(vin, kind) DO UPDATE SET "
                "label = excluded.label, interval_km = excluded.interval_km, "
                "interval_months = excluded.interval_months, notes = COALESCE(excluded.notes, notes), "
                "last_km = COALESCE(excluded.last_km, last_km), last_date = COALESCE(excluded.last_date, last_date)",
                (vin, kind, label, interval_km, interval_months, last_km, last_date, notes, _iso()))
            row = c.execute("SELECT id FROM maintenance_items WHERE vin = ? AND kind = ?", (vin, kind)).fetchone()
            return int(row["id"])

    def record_maintenance(self, item_id: int, done_km: float | None, done_at: datetime,
                           notes: str | None = None) -> None:
        with self._tx() as c:
            c.execute("INSERT INTO maintenance_log (item_id, done_km, done_at, notes) VALUES (?,?,?,?)",
                      (item_id, done_km, _iso(done_at), notes))
            c.execute("UPDATE maintenance_items SET last_km = ?, last_date = ? WHERE id = ?",
                      (done_km, _iso(done_at), item_id))

    def delete_maintenance_item(self, item_id: int) -> bool:
        with self._tx() as c:
            return c.execute("DELETE FROM maintenance_items WHERE id = ?", (item_id,)).rowcount > 0

    def maintenance_log(self, vin: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT l.*, i.label, i.kind FROM maintenance_log l JOIN maintenance_items i ON i.id = l.item_id "
                "WHERE i.vin = ? ORDER BY l.done_at DESC LIMIT ?", (vin, limit)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ v10: batería
    def save_battery_test(self, vin: str | None, verdict: str, result: dict[str, Any]) -> int:
        with self._tx() as c:
            cur = c.execute("INSERT INTO battery_tests (vin, ts, verdict, result_json) VALUES (?,?,?,?)",
                            (vin, _iso(), verdict, json.dumps(result, ensure_ascii=False)))
            return int(cur.lastrowid or 0)

    def battery_tests(self, vin: str | None, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM battery_tests WHERE vin IS ? ORDER BY ts DESC LIMIT ?", (vin, limit)).fetchall()
        return [{**dict(r), "result": json.loads(r["result_json"]), "ts": datetime.fromisoformat(r["ts"])}
                for r in rows]

    def save_can_capture(
        self,
        vin: str | None,
        session_id: int | None,
        started_at: datetime,
        ended_at: datetime,
        protocol: str | None,
        summary: CanCaptureSummary,
        frames: Sequence[CANFrame],
        note: str | None = None,
    ) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO can_captures(vin, session_id, started_at, ended_at, protocol, filter_desc, frame_count, "
                "dropped_count, buffer_full_events, note, summary_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (vin, session_id, _iso(started_at), _iso(ended_at), protocol, summary.filter, len(frames),
                 summary.dropped, summary.buffer_full_events, note, None))
            capture_id = int(cur.lastrowid or 0)
            c.executemany("INSERT INTO can_frames(capture_id, seq, t_rel, can_id, dlc, data_hex) VALUES (?,?,?,?,?,?)",
                          [(capture_id, i, f.t, f.id_hex, f.dlc, f.data) for i, f in enumerate(frames)])
            stored = summary.model_copy(update={"capture_id": capture_id})
            c.execute("UPDATE can_captures SET summary_json = ? WHERE id = ?", (stored.model_dump_json(), capture_id))
        return capture_id

    def list_can_captures(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, vin, session_id, started_at, ended_at, protocol, filter_desc, frame_count, dropped_count, "
                "buffer_full_events, note FROM can_captures ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def get_can_capture(self, capture_id: int) -> tuple[CanCaptureSummary, list[CANFrame]] | None:
        with self._lock:
            head = self._conn.execute("SELECT summary_json FROM can_captures WHERE id = ?", (capture_id,)).fetchone()
            if head is None:
                return None
            rows = self._conn.execute(
                "SELECT t_rel, can_id, dlc, data_hex FROM can_frames WHERE capture_id = ? ORDER BY seq", (capture_id,)
            ).fetchall()
        frames = [CANFrame(t=r["t_rel"], can_id=int(r["can_id"], 16), extended=len(r["can_id"]) > 3, dlc=r["dlc"],
                           data=r["data_hex"]) for r in rows]
        return CanCaptureSummary.model_validate_json(head["summary_json"]), frames

    def latest_can_summary(self, session_id: int | None = None, vin: str | None = None) -> CanCaptureSummary | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT summary_json FROM can_captures WHERE (? IS NOT NULL AND session_id = ?) "
                "OR (? IS NULL AND ? IS NOT NULL AND vin = ?) ORDER BY id DESC LIMIT 1",
                (session_id, session_id, session_id, vin, vin)).fetchone()
        return CanCaptureSummary.model_validate_json(row["summary_json"]) if row and row["summary_json"] else None
