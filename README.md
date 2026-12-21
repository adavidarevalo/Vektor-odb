# Vektor OBD — Fases 1 a 5

> **Manual de uso con capturas:** [docs/manual/MANUAL.md](docs/manual/MANUAL.md)

<p align="center"><img src="assets/vektor-obd-logo.svg" alt="Vektor OBD — Telemetry // AI" height="80"></p>

Núcleo de comunicación OBD-II para el adaptador **vLinker FS USB** en Ubuntu: capa serial propia
(sin librerías OBD opacas), inicialización ELM327, ensamblado ISO-TP (CAN 11/29 bits), descubrimiento
dinámico de PIDs, VIN + NHTSA vPIC con caché offline, odómetro en cascada, diagnóstico (DTC, readiness,
freeze frame), registro de telemetría en SQLite y API key opcional de Claude.
La Fase 4 agrega DIDs extendidos por perfil, monitor CAN, base de conocimiento por vehículo y
comparación de sesiones antes/después. La Fase 5 (al final) integra el icono/logo oficiales, el
lanzador de Ubuntu y un copiloto multi-proveedor: **Claude, DeepSeek o Kimi**.

## Árbol de archivos

```
vektor-obd/
├── pyproject.toml
├── requirements.txt
├── README.md
└── src/                         # se instala como el paquete `vektor_obd`
    ├── __init__.py
    ├── __main__.py              # python -m src  /  python -m vektor_obd
    ├── config.py                # baudrate (115200), timeouts, intervalos del logger, ruta SQLite
    ├── cli.py                   # scan, info, pids, dtcs, monitor, odometer, config, ports, sessions
    ├── models/
    │   ├── diagnostics.py       # DerivedMetrics, TelemetrySnapshot, DiagnosticCard, ChatMessage, OfflinePromptJob
    │   ├── vehicle.py           # ProtocolInfo, ECUCapabilities, VehicleProfile, OdometerReading
    │   └── telemetry.py         # PIDReading, DTCCode, FreezeFrame, ReadinessStatus, SessionRecord
    ├── obd/
    │   ├── transport.py         # pyserial thread-safe, prompt '>', detección de puertos, errores dialout/brltty
    │   ├── mock_transport.py    # simulador vLinker FS + perfiles sedan-i4-map y suv-v6-maf
    │   ├── protocol.py          # ELM327: ATZ/ATE0/ATL0/ATS1/ATH1/ATSP0/ATRV/ATDP + parser + ISO-TP
    │   ├── discovery.py         # cadena de bitmaps 0100→01C0 + 0900, lectura de VIN
    │   └── decoders.py          # Mode 01/02/03/07/0A/09, readiness, VIN (con dígito verificador)
    ├── analytics/               # Fase 2
    │   ├── derived_metrics.py   # fuel trims ralentí vs. carga, voltajes, térmico, lazo, min/max/avg/p95
    │   └── snapshot_builder.py  # TelemetrySnapshot compacto (VIN anonimizado, PIDs soportados vs. faltantes)
    ├── ai/                      # Fase 2
    │   ├── prompts.py           # system prompt de diagnóstico + JSON Schema de DiagnosticCard
    │   ├── claude_client.py     # Claude con streaming, historial en SQLite, modo --mock-ai
    │   └── offline_queue.py     # cola persistente de consultas hechas sin internet
    ├── services/
    │   ├── settings_service.py  # anthropic_api_key: keyring → fallback SQLite; is_ai_enabled()
    │   ├── vin_decoder.py       # NHTSA vPIC + vin_cache
    │   ├── odometer.py          # 01A6 → estimado (0131 + base calibrada, re-anclaje tras borrado)
    │   ├── diagnostics.py       # readiness, DTCs de todas las ECUs, freeze frame
    │   └── session_logger.py    # hilo de muestreo + hilo escritor con Queue, modos parked/driving
    └── storage/
        └── database.py          # esquema SQLite (WAL) y repositorio thread-safe
```

## Esquema SQLite

| Tabla | Columnas principales | Uso |
|---|---|---|
| `settings` | `key` PK, `value`, `updated_at` | Ajustes; fallback de `anthropic_api_key` si no hay keyring |
| `vehicles` | `vin` PK, `year`, `make`, `model`, `trim`, `displacement_l`, `cylinders`, `fuel_type`, `protocol`, `supported_pids_json`, `odometer_base_km`, `last_distance_since_clear_km` | Perfil por VIN y capacidades descubiertas |
| `vin_cache` | `vin` PK, `decoded_json`, `raw_json`, `error_code`, `fetched_at` | Respuesta NHTSA: identificación 100% offline tras la primera vez |
| `sessions` | `id` PK, `vin` FK, `mode` (`parked`/`driving`), `started_at`, `ended_at`, `end_reason`, `sample_count`, `protocol`, `adapter_voltage` | Una fila por grabación |
| `telemetry_samples` | `id` PK, `session_id` FK, `ts`, `key` (`010C`, `ATRV`…), `name`, `value`, `unit` | Formato largo, índice `(session_id, key, ts)` |
| `dtc_events` | `id` PK, `session_id` FK, `vin` FK, `ts`, `code`, `kind` (`stored`/`pending`/`permanent`), `description`, `ecu`, `mil_on` | Historial de códigos |

`end_reason` puede ser `user`, `duration`, `engine_off`, `ecu_unreachable`, `usb_disconnected`,
`transport_error`, `error` o `interrupted` (sesiones huérfanas que se cierran al siguiente arranque).

La base vive en `~/.local/share/vektor-obd/vektor.db` (permisos `0600`). Se cambia con `--db` o `VEKTOR_DB`.

## Instalación

```bash
cd vektor-obd
python3 -m venv .venv
.venv/bin/pip install -e .
```

Eso deja el comando `.venv/bin/vektor-obd`. Sin instalar, también funciona `python -m src <comando>`
desde la raíz del repo (con las dependencias de `requirements.txt` instaladas).

## Instaladores para Linux, Windows y macOS

Los instaladores incluyen Python, Qt y los datos públicos (OBDex y TSBs de NHTSA): quien los usa no
necesita instalar nada más.

| Sistema | Archivo | Se genera con |
|---|---|---|
| Linux (Ubuntu 24.04+) | `vektor-obd_<versión>_amd64.deb` | `packaging/build_deb.sh` |
| Windows 10/11 x64 | `vektor-obd-<versión>-windows-x64-setup.exe` | `packaging/build_windows.ps1` (Inno Setup 6) |
| macOS (Apple Silicon) | `vektor-obd-<versión>-macos-arm64.dmg` | `packaging/build_macos.sh` |

Cada script sólo funciona en su propio sistema (PyInstaller no compila para otro). Por eso los tres se
construyen en **GitHub Actions** (`.github/workflows/build.yml`):

1. Sube el proyecto a un repositorio de GitHub (puede ser privado).
2. **Prueba:** pestaña *Actions* → *Instaladores* → *Run workflow*. Al terminar, los tres instaladores
   aparecen como artefactos de esa ejecución.
3. **Publicar una versión:** sube `version` en `pyproject.toml`, haz commit y empuja una etiqueta igual:
   `git tag v0.2.0 && git push origin main v0.2.0`. Se crea un *Release* con los tres instaladores y
   `SHA256SUMS.txt`; el enlace de descarga es la página de Releases del repositorio.

La carpeta `data/` no se versiona (los `.zip` y `all.min.json` pesan ~100 MB): la workflow los descarga de
OBDex y NHTSA antes de construir y los guarda en caché. En cada sistema la workflow también corre las pruebas; en Windows y macOS informan pero no frenan el
instalador (revisa el paso «Pruebas» si sale en amarillo).

Para construir sólo el de Linux en esta máquina:

```bash
.venv/bin/pip install pyinstaller pillow   # una sola vez
packaging/build_deb.sh                     # → dist/vektor-obd_<versión>_amd64.deb (~165 MB)
```

Detalles:
- Archivos: `packaging/entry.py` (sin argumentos abre la ventana), `packaging/vektor-obd.spec` (PyInstaller,
  modo carpeta, común a los tres), `packaging/make_icons.py` y `packaging/windows/vektor-obd.iss`.
  Lo generado queda en `build/` y `dist/` (ignorados por git).
- **Linux:** instala en `/opt/vektor-obd`, los comandos `vektor-obd` y `vektor` en `/usr/bin` y el icono del
  menú. Construido en Ubuntu 24.04, funciona en Ubuntu 24.04 o más nuevo (y Mint 22, Pop!_OS 24.04…).
- **Windows:** se instala por usuario sin pedir administrador; crea el acceso en el menú Inicio (y en el
  escritorio si se marca). Además de la ventana trae `vektor.exe` para usar la CLI desde una terminal.
  El puerto del vLinker aparece como `COM3`, `COM4`…; si no aparece, falta el driver del chip USB-serie.
- **macOS:** arrastra *Vektor OBD* a *Aplicaciones*. El puerto es `/dev/cu.usbserial-…`. Sólo Apple Silicon
  (M1 o posterior); para Mac con Intel hay que construirlo en un Mac con Intel.
- **Sin firma digital:** Windows muestra «Windows protegió su PC» (*Más información → Ejecutar de todas
  formas*) y macOS no deja abrirla la primera vez (*Configuración del Sistema → Privacidad y seguridad →
  Abrir igualmente*). Quitar esos avisos requiere un certificado de firma de código de Windows y la cuenta de
  desarrollador de Apple (99 USD/año).
- **Datos del usuario** (base de datos, fotos, perfiles), que desinstalar no borra:
  Linux `~/.local/share/vektor-obd` y `~/.config/vektor-obd`; Windows `%LOCALAPPDATA%\vektor-obd` y
  `%APPDATA%\vektor-obd`; macOS `~/Library/Application Support/vektor-obd`.

## Configuración en Ubuntu

**1. Permisos del puerto serie (grupo `dialout`).**

```bash
sudo usermod -aG dialout $USER
```

Cierra sesión y vuelve a entrar. Comprueba con `groups` que aparece `dialout`.

**2. brltty.** En Ubuntu, el servicio de lectores braille captura adaptadores USB-serie y el
`/dev/ttyUSB0` aparece y desaparece. Si no usas un lector braille:

```bash
sudo systemctl mask brltty-udev.service
```

```bash
sudo apt remove brltty
```

**3. Regla udev opcional para tener `/dev/vlinker`.** Busca el VID/PID con `lsusb`
(FTDI suele ser `0403:6001`; si es CH340, `1a86:7523`) y crea `/etc/udev/rules.d/99-vlinker.rules`:

```
SUBSYSTEM=="tty", ATTRS{idVendor}=="0403", ATTRS{idProduct}=="6001", SYMLINK+="vlinker", MODE="0660", GROUP="dialout"
```

```bash
sudo udevadm control --reload-rules && sudo udevadm trigger
```

Vektor OBD detecta los puertos en este orden: `/dev/vlinker` → `/dev/serial/by-id/*vlinker*` →
puentes USB conocidos → `/dev/ttyUSB*` → `/dev/ttyACM*`. Para forzar uno, usa `--port`.

## Comandos de prueba con el simulador (`--mock`)

Perfiles: `sedan-i4-map` (por defecto: I4 2.0 con MAP, CAN 11-bit, sin 01A6, sin DTCs) y
`suv-v6-maf` (V6 3.5 con MAF, Banco 1/2, temperatura de aceite, 01A6, CAN 29-bit con dos ECUs,
MIL encendida con P0171/P0174, P0442 pendiente y freeze frame).

```bash
vektor-obd scan --mock
```

```bash
vektor-obd scan --mock suv-v6-maf
```

```bash
vektor-obd info --mock suv-v6-maf
```

```bash
vektor-obd pids --mock
```

```bash
vektor-obd dtcs --mock suv-v6-maf
```

```bash
vektor-obd odometer --mock --calibrate 61500
```

```bash
vektor-obd monitor --mock suv-v6-maf --mode driving --duration 30
```

Simular que se desconecta el USB o se apaga el motor a los 10 s (la sesión se cierra sin errores):

```bash
vektor-obd monitor --mock --mode driving --mock-fault usb --mock-fault-after 10
```

```bash
vektor-obd monitor --mock suv-v6-maf --mode parked --mock-fault engine-off --mock-fault-after 10
```

```bash
vektor-obd sessions
```

## Comandos con el vLinker FS real

Con la llave en ON (o el motor encendido):

```bash
vektor-obd ports
```

```bash
vektor-obd scan
```

```bash
vektor-obd scan --port /dev/ttyUSB0 -v
```

```bash
vektor-obd dtcs
```

```bash
vektor-obd monitor --mode driving
```

`-v` muestra cada intercambio serial (`TX 010C RX '7E8 04 41 0C 1A F8'`), útil para revisar
problemas con una ECU concreta. Sin conexión a internet, `--offline` usa sólo la caché de VIN.

## API key de Claude (opcional)

```bash
vektor-obd config --set-claude-key
```

(pide la key sin mostrarla en pantalla)

```bash
vektor-obd config --status
```

```bash
vektor-obd config --clear-claude-key
```

Se guarda en el keyring del sistema (Secret Service / GNOME Keyring). Si no hay ningún backend
disponible (SSH, servidor sin interfaz gráfica), se guarda en la tabla `settings` de SQLite, en un
archivo con permisos `0600`. Sin key, `SettingsService.is_ai_enabled()` devuelve `False` y nada de
la parte OBD-II depende de ella.

## Notas de diseño

- El intérprete trabaja siempre con `ATH1` y `ATS1` para identificar la ECU que responde
  (`7E8`, `7E9`, `18DAF110`…) y ver el PCI ISO-TP. El parser también entiende el formato sin
  cabeceras (`014` / `0:` / `1:`) y los protocolos anteriores a CAN (J1850 / ISO 9141 / KWP).
- La cadena de bitmaps sigue hasta `01C0`: `01A0` hace falta para descubrir el odómetro (`01A6`).
- `monitor` sólo consulta los PIDs que anunció el vehículo. Si un PID da `NO DATA` 3 veces seguidas mientras
  los demás sí responden, se deja de consultar. Si fallan 4 ciclos completos, la sesión se cierra
  como `engine_off`.

---

# Fase 2 — Métricas derivadas y copiloto de diagnóstico con Claude

## Nuevas tablas SQLite (esquema v2, migración automática)

| Tabla | Columnas principales | Uso |
|---|---|---|
| `ai_conversations` | `id` PK, `session_id` FK, `vin`, `model`, `title`, `snapshot_json`, `card_json`, `created_at`, `updated_at` | Una conversación por análisis; guarda el snapshot enviado y la tarjeta validada |
| `ai_messages` | `id` PK, `conversation_id` FK, `role` (`user`/`assistant`), `kind` (`analysis_request`/`analysis`/`question`/`answer`), `text`, `content_json`, `input_tokens`, `output_tokens`, `created_at` | Historial. `content_json` guarda los bloques exactos de la API para reenviarlos sin modificar en las preguntas de seguimiento |
| `ai_offline_queue` | `id` PK, `kind` (`analyze`/`chat`), `status` (`pending`/`processing`/`done`/`failed`), `session_id`, `conversation_id`, `question`, `snapshot_json`, `attempts`, `last_error`, `created_at`, `processed_at`, `result_conversation_id` | Consultas hechas sin internet, con el snapshot congelado al momento de la consulta |

Además, `sessions` gana la columna `diagnostic_json`: `monitor` guarda ahí la readiness y el freeze frame
al iniciar, para que un snapshot posterior de esa sesión los incluya.

## Estructura de `TelemetrySnapshot`

```
TelemetrySnapshot
├── schema_version, generated_at
├── vehicle        vin (anonimizado: 5FNYF6H51KB******), year, make, model, trim, engine,
│                  fuel_type, odometer_km, odometer_source (ecu | estimated)
├── capture        source (session | live), session_id, mode (parked | driving),
│                  duration_s, analyzed_window_s, protocol, sample_count
├── capabilities   air_metering, has_bank2,
│                  supported_pids      {"010C": "RPM del motor", ...}  ← sólo lo que el auto anunció
│                  missing_key_sensors ["015C Temperatura de aceite", "0110 MAF (no equipado: ...)"]
├── diagnostics    mil_on, dtcs [{code, kind, description}], freeze_frame {trigger, ...},
│                  monitors_ready, monitors_incomplete
└── metrics        DerivedMetrics
    ├── fuel         banks [{bank, stft_avg, ltft_avg, total_avg, total_idle, total_load, n}],
    │                bank_delta, pattern (vacuum_leak_suspected | fuel_delivery_suspected |
    │                lean_overall | rich_overall | within_spec | insufficient_data)
    ├── electrical   rest_voltage, running_voltage, min_voltage, cranking_dip_detected,
    │                charging_status (ok | undercharging | overcharging | engine_off)
    ├── thermal      ect_start, ect_max, ect_sustained, time_to_operating_s, oil_temp_max, iat_avg
    ├── fuel_loop    source (pid_0103 | inferred), closed_loop_pct, time_to_closed_loop_s
    ├── pid_stats    [{key, name, unit, n, min, max, avg, p95}]
    └── findings     hallazgos objetivos en texto
```

Se serializa sin espacios, sin valores nulos y sin listas vacías. Una sesión de V6 de 75 s ocupa
alrededor de 7.7 KB, unos 1 900 tokens.

**Criterios de las métricas.** Ralentí es RPM < 1000 y velocidad 0. Bajo carga es carga > 40 % o
RPM > 2000. La subcarga es por debajo de 13.2 V con el motor encendido y la sobrecarga por encima
de 15.0 V. La temperatura operativa es ECT ≥ 80 °C. Si el auto no soporta un PID, la métrica
correspondiente queda vacía y no se estima.

## Salida de Claude: `DiagnosticCard`

`summary`, `severity`, `safe_to_drive`, `probable_causes[]` (con `probability_pct` y
justificación), `measured_evidence[]`, `missing_data[]` y `physical_tests[]` (procedimiento,
resultado esperado y herramientas). La API obliga a que la respuesta cumpla el JSON Schema
(`output_config.format`), y además se valida con Pydantic. Las preguntas de seguimiento se
responden en Markdown.

Detalles de la llamada a la API:

- Modelo `claude-opus-5-5`, con `effort: high`.
- Streaming, con `max_tokens` de 64 000.
- El system prompt es estático, para que se pueda cachear con `cache_control`.
- Fallback del lado del servidor (`fallbacks: "default"`): si un clasificador de seguridad
  rechaza la consulta por error, la API la reintenta en otro modelo dentro de la misma llamada.
  Para quitarlo, borra `betas` y `fallbacks` en `ClaudeClient._complete`.

## Regla de activación

`analyze`, `chat` y `queue --flush` llaman primero a `SettingsService.is_ai_enabled()`. Si no hay
key, muestran un aviso con el comando para configurarla y terminan con código 0, sin traceback.
`analyze` muestra igualmente las métricas calculadas. `--mock-ai` no necesita key y no gasta tokens.
El comando `vektor` es un alias de `vektor-obd`.

## Ejemplos

**Grabar una sesión simulada (V6 con fuga de vacío) y generar su snapshot JSON:**

```bash
vektor monitor --mock suv-v6-maf --mode driving --duration 75
```

```bash
vektor snapshot --session last --pretty
```

```bash
vektor snapshot --session last -o snapshot.json
```

```bash
vektor metrics --session last --window 60
```

Ventana en vivo sin grabar antes (graba N segundos y analiza esa ventana):

```bash
vektor metrics --mock suv-v6-maf --live 45 --mode driving
```

**Diagnóstico con `--mock-ai` (sin key ni tokens):**

```bash
vektor analyze --session last --mock-ai -q "Ralentí inestable en frío"
```

```bash
vektor chat --session last --mock-ai -q "¿Puede ser la válvula PCV?"
```

```bash
vektor chat --list
```

**Diagnóstico con la API real:**

```bash
vektor config --set-claude-key
```

```bash
vektor analyze --session last -q "Se enciende el check engine en carretera"
```

```bash
vektor chat --conversation 1
```

Con el vLinker real conectado:

```bash
vektor analyze --live 60 --mode driving
```

**Sin internet, la consulta va a la cola y se procesa después:**

```bash
vektor analyze --session last --mock-ai --simulate-offline -q "Huele a gasolina"
```

```bash
vektor chat --conversation 1 --mock-ai --simulate-offline -q "¿Y el booster de freno?"
```

```bash
vektor queue --list
```

```bash
vektor queue --flush --mock-ai
```

Con la API real no hace falta ningún flag: si falla la red, el DNS o hay timeout
(`APIConnectionError`), o la API devuelve un 5xx, la consulta se guarda en la cola sola. Al
recuperar la conexión, `vektor queue --flush` la procesa. Si al procesarla todavía no hay red,
el proceso se detiene sin perder trabajos. Si la API devuelve otro error, el trabajo se reintenta
hasta 3 veces y luego queda como `failed`.

---

# Fase 3 — Aplicación de escritorio (PySide6 + pyqtgraph)

## Por qué PySide6 + pyqtgraph y no FastAPI + PyWebView

- **Todo es Python en un solo proceso.** La UI llama directo a `SessionLogger`, `DiagnosticsService`,
  `snapshot_from_session` y `DiagnosticCopilot`. No hay que mantener una API HTTP local, ni
  serializar cada lectura, ni hacer dos builds (backend y frontend).
- **Las gráficas aguantan el ritmo real.** pyqtgraph dibuja miles de puntos por serie a 5 Hz con
  muy poca CPU. Con Canvas o SVG en un WebView, el modo driving (4 Hz × ~30 PIDs) se vuelve pesado.
- **La concurrencia ya encaja.** Las Fases 1 y 2 usan hilos y la app los aprovecha tal cual.
- **Funciona en Ubuntu de serie** (Wayland/X11, tema oscuro, keyring Secret Service). El mismo código
  corre en Windows y macOS.

La desventaja es que el diseño de Stitch no se reutiliza como HTML/Tailwind: se pasó a tokens en
`ui/theme.py` (colores, tipografía, estados) y a una hoja de estilo QSS.

### Qué corre en cada hilo (la UI nunca se bloquea)

| Hilo | Qué hace |
|---|---|
| GUI (Qt) | Sólo widgets. Recibe datos por señales en cola y por un búfer que un QTimer drena a 5 Hz |
| `vektor-obd-ctl` | Un solo hilo serializado para conectar, inicializar el ELM327, identificar el VIN/NHTSA, leer DTCs y freeze frame, cambiar de modo y calibrar |
| `vektor-poller` / `vektor-writer` | El `SessionLogger` de la Fase 1: muestrea los PIDs soportados y escribe en SQLite por lotes |
| `vektor-task-*` | Claude (streaming), consultas pesadas a SQLite, snapshots y la cola offline |

Los hilos de trabajo nunca tocan widgets: entregan los datos con `StateBridge.post()` o
`push_reading()` (`ui/state_bridge.py`). En las pruebas, `connect_adapter()` volvió en ~1 ms
aunque el puerto no existía.

## Árbol de la Fase 3

```
src/
├── cli.py                         # + subcomando `ui`
├── services/
│   ├── session_logger.py          # + persist=False: muestreo en vivo sin grabar
│   └── vehicle_session.py         # identificación del vehículo (compartida por el CLI y la UI)
├── storage/database.py            # esquema v3: tabla session_markers (+ add_marker/get_markers)
└── ui/
    ├── app.py                     # MainWindow, navegación, cableado de señales, run_app()
    ├── theme.py                   # tokens del Design System, fuentes, QSS oscuro, semáforo
    ├── state_bridge.py            # StateBridge, TaskRunner, ObdController, AlertEngine, UiPreferences
    ├── assets/fonts/              # (opcional) .ttf de Archivo y Spline Sans Mono
    ├── views/
    │   ├── parked_view.py         # KPIs, gráficas multiescala, DTCs, freeze frame, monitores
    │   ├── driving_view.py        # lecturas grandes, REC, alertas por umbral, Drop Marker
    │   ├── sessions_view.py       # historial, reproducción con cursor, comparación, exportación
    │   └── settings_view.py       # puerto, odómetro base, privacidad, alertas, API key, cola
    └── widgets/
        ├── common.py              # Badge, Card, KpiCard, StatusDot
        ├── header_bar.py          # estado del vLinker FS, vehículo, odómetro, modo, Capture & Ask AI
        ├── multi_series_plot.py   # paneles apilados con eje Y propio por magnitud
        ├── dtc_readiness_panel.py # DTCs Active/Pending/Permanent, freeze frame, monitores
        └── claude_copilot_panel.py# chat con streaming, tarjeta estructurada, estado sin key
```

## Instalar y lanzar

```bash
cd "/home/adavid/Desktop/Vektor OBD/vektor-obd" && .venv/bin/pip install -e .
```

Con el simulador, sin auto ni API key:

```bash
.venv/bin/vektor ui --mock suv-v6-maf
```

Con el simulador y el copiloto simulado, sin gastar tokens:

```bash
.venv/bin/vektor ui --mock suv-v6-maf --mock-ai
```

La forma `python -m src.cli` también funciona desde la raíz del proyecto:

```bash
.venv/bin/python -m src.cli ui --mock --mock-ai
```

Con el **vLinker FS real**: conéctalo, enciende el contacto o el motor y ejecuta lo siguiente. Sin
`--port`, la app conecta cuando pulsas **Conectar** y autodetecta `/dev/vlinker`, `/dev/ttyUSB*` o
`/dev/ttyACM*`.

```bash
.venv/bin/vektor ui
```

```bash
.venv/bin/vektor ui --port /dev/ttyUSB0
```

Para probar el corte de USB a mitad de una grabación:

```bash
.venv/bin/vektor ui --mock --mock-fault usb --mock-fault-after 40 --mode driving
```

Para probar la cola offline desde la UI:

```bash
.venv/bin/vektor ui --mock --mock-ai --simulate-offline
```

El permiso de `dialout` y ModemManager se configuran igual que en la Fase 1, en la sección
"Configuración en Ubuntu" de este mismo README.

**Fuentes opcionales.** La app usa Archivo y Spline Sans Mono si están disponibles. Ambas son de
Google Fonts y tienen licencia OFL. Instálalas en el sistema o copia sus `.ttf` a
`src/ui/assets/fonts/`. Si no están, usa Ubuntu/Cantarell y Ubuntu Mono/DejaVu Sans Mono.

## Qué probar en cada vista

**Barra superior**
- El punto de estado del vLinker FS y el puerto, el protocolo (ATDP) y el voltaje AT RV en vivo.
- `Año Marca Modelo Trim · motor` y el VIN.
- El odómetro con badge **01 A6 · ECU** (lectura directa) o **Estimated** (base + 0131). El botón
  **✎ Editar** guarda la lectura del tablero en km o millas.
- El selector **Parked / Diagnostics ↔ Driving / Blackbox Recorder** reinicia el muestreo con las
  frecuencias de cada modo (parked 2 s / 15 s, driving 0.25 s / 5 s).
- **Capture Snapshot & Ask AI** congela los últimos 60 s (configurable), adjunta el snapshot al
  copiloto y enfoca el chat.

**Parked / Diagnostics** (Ctrl+1)
- Los KPIs se adaptan al vehículo. Con `--mock sedan-i4-map` desaparece *Total fuel trim B2* (un
  solo banco) y los sensores no soportados aparecen como `N/A`.
- Gráficas en paneles separados: fuel trims (±25 %, guías en ±10 %), RPM, temperaturas y voltaje.
  El *Total* por banco se calcula como STFT + LTFT vigente.
- DTCs con estado **Active / Pending / Permanent** y badge **Active MIL**. El freeze frame tiene el
  botón *Explicar con IA*. Los monitores se muestran como **Ready / Incomplete / N/A**.
- **● Grabar en SQLite** convierte la vista en vivo en una sesión grabada.

**Driving / Blackbox Recorder** (Ctrl+2)
- Al entrar muestra el muestreo en vivo **sin grabar**. La grabación empieza sólo cuando pulsas
  **● Grabar**. Entonces la banda **REC** parpadea con el número de sesión, la duración y las
  muestras escritas. Si ya grababas en Parked, la grabación continúa en el modo nuevo.
- Seis lecturas grandes: RPM, velocidad, ECT, carga, Total fuel trim y voltaje.
- Alertas por umbral, configurables en Configuración: ECT alta, voltaje fuera de rango con el motor
  encendido y nuevo DTC (se revisan 03/07 cada 30 s). Aparecen como una banda que se oculta sola a
  los 8 s, con un pitido breve. Nunca abren un diálogo modal.
- **⚑ Drop Marker** guarda una nota con hora en `session_markers` (chips: *subida con carga*,
  *ralentí con A/C*, *fallo al acelerar*…). Se ven en Sesiones.
- Si el USB se desconecta o el motor se apaga, la sesión queda cerrada en SQLite con su motivo
  (`usb_disconnected`, `engine_off`) y aparece una alerta.

**Sesiones** (Ctrl+3)
- Al elegir una sesión se ven las mismas gráficas multiescala, con los marcadores como líneas ámbar.
- **▶ Reproducir** a 1×/4×/16×/60×, o arrastrar el cursor: la tabla muestra el valor de cada PID
  en ese instante. Doble clic en un marcador salta a ese momento.
- **Comparar con** superpone otra sesión en línea punteada, alineada en t = 0.
- **Analizar sesión con Claude** adjunta el snapshot de la sesión completa. **Exportar snapshot
  JSON** guarda el archivo.

**Configuración** (Ctrl+4)
- Puerto: autodetección, la lista de puertos detectados o los perfiles del simulador. También la
  velocidad y la opción para no consultar NHTSA.
- Odómetro base en km o millas: recalibra la estimación con 0131.
- Anonimizar VIN (por defecto activado) y ventana del snapshot.
- Umbrales de alerta y sonido.
- API key de Claude: guardar (en el keyring) o borrar, con confirmación.
- Cola offline: ver los trabajos, **Sincronizar ahora** o **Vaciar cola**, con confirmación.

**Copiloto Claude** (panel derecho)
- **Sin API key:** el chat y *Enviar* están desactivados, con un aviso y el botón **Ir a
  Configuración**. El OBD y la grabación siguen funcionando igual. Al guardar la key, el panel se
  activa sin reiniciar la app.
- **Con key o con `--mock-ai`:** la tarjeta del snapshot adjunto y los chips *Analyze Fuel Trims*,
  *Explain Freeze Frame* y *Pre-Purchase Check*. Mientras se genera la tarjeta estructurada se ven
  el resumen y cuántas causas lleva. Al terminar aparecen las causas con barra de %, la evidencia
  medida, los datos faltantes y las pruebas físicas. Las preguntas de seguimiento se muestran en
  Markdown mientras llegan.
- **Sin red:** la consulta queda en la cola (aviso ámbar con el número de trabajo) y se envía con
  *Sincronizar cola*.

Capturas (simulador V6 + `--mock-ai`): `docs/screenshots/parked.png`, `driving.png`, `copilot.png`,
`sessions.png`, `settings.png` y `parked-sedan-sin-key.png` (sedán, IA desactivada).


# Fase 4 — DIDs extendidos, monitor CAN, conocimiento por vehículo y comparación de sesiones

## Esquema SQLite v4 (migración automática desde v3)

Al abrir la base, `Database` aplica `SCHEMA_V4_SQL` y sube `PRAGMA user_version` a 4. Las tablas
anteriores no cambian.

```sql
-- Cada lectura Mode 22/21: ok, NRC, NO DATA, error o deshabilitada (no se pierde el "por qué no").
CREATE TABLE extended_readings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER REFERENCES sessions(id) ON DELETE CASCADE,   -- NULL = lectura puntual
    vin TEXT, ts TEXT NOT NULL, profile TEXT NOT NULL, module TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT '22', did TEXT NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL,
    value REAL, unit TEXT NOT NULL DEFAULT '', raw_hex TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('ok','nrc','no_data','error','disabled')),
    detail TEXT                                                        -- p.ej. "7F 22 31 · requestOutOfRange"
);
CREATE INDEX idx_ext_session ON extended_readings(session_id, key, ts);
CREATE INDEX idx_ext_vin     ON extended_readings(vin, key, ts);

-- Notas, mediciones, procedimientos, archivos locales y boletines NHTSA por VIN o por familia.
CREATE TABLE vehicle_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vin TEXT, year INTEGER, make TEXT, model TEXT, engine TEXT,
    category TEXT NOT NULL CHECK (category IN
             ('note','measurement','procedure','repair','pinout','file','bulletin')),
    title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '', value REAL, unit TEXT, file_path TEXT,
    source TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user','nhtsa')), source_ref TEXT,
    tags TEXT NOT NULL DEFAULT '', pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    CHECK (vin IS NOT NULL OR (make IS NOT NULL AND model IS NOT NULL))
);
CREATE INDEX idx_notes_vin ON vehicle_notes(vin);
CREATE INDEX idx_notes_vehicle ON vehicle_notes(make, model, year);
CREATE UNIQUE INDEX idx_notes_nhtsa ON vehicle_notes(source_ref, make, model, year) WHERE source = 'nhtsa';
CREATE VIRTUAL TABLE vehicle_notes_fts USING fts5(            -- búsqueda sin acentos: "valvula" ≈ "válvula"
    title, body, tags, content='vehicle_notes', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2');
-- + triggers vehicle_notes_ai / _ad / _au que mantienen el índice FTS sincronizado

-- Capturas del monitor CAN (resumen + tramas).
CREATE TABLE can_captures (
    id INTEGER PRIMARY KEY AUTOINCREMENT, vin TEXT,
    session_id INTEGER REFERENCES sessions(id) ON DELETE SET NULL,
    started_at TEXT NOT NULL, ended_at TEXT NOT NULL, protocol TEXT,
    filter_desc TEXT NOT NULL DEFAULT '', frame_count INTEGER NOT NULL DEFAULT 0,
    dropped_count INTEGER NOT NULL DEFAULT 0, buffer_full_events INTEGER NOT NULL DEFAULT 0,
    note TEXT, summary_json TEXT                               -- CanCaptureSummary serializado
);
CREATE TABLE can_frames (
    capture_id INTEGER NOT NULL REFERENCES can_captures(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL, t_rel REAL NOT NULL, can_id TEXT NOT NULL, dlc INTEGER NOT NULL,
    data_hex TEXT NOT NULL, PRIMARY KEY (capture_id, seq)
) WITHOUT ROWID;
```

Las lecturas DID válidas tomadas durante una sesión también se guardan en `telemetry_samples` con
clave `X:<key>` (p.ej. `X:atf_temp`). Así aparecen en las gráficas, en la comparación y en el
snapshot sin tablas paralelas. `compute_derived_metrics` ignora esas claves.

## Perfil de DIDs: ejemplo completo

> **Atajo: perfil comunitario de OBDb.** En *Módulos / DIDs → Perfil de DIDs*, **Descargar perfil de OBDb para este modelo…** baja el signalset v3 de [OBDb](https://github.com/OBDb) (`OBDb/<Marca-Modelo>/signalsets/v3/default.json`), lo filtra por año y lo convierte a este formato (`src/services/obdb_converter.py`). Se guarda en `<datos>/obdb/` y nunca se incluye en el repositorio ni en los instaladores. Todas sus señales llevan `source: obdb` y `verified: false`. Licencia CC BY-SA 4.0: para un producto comercial, OBDb pide escribir antes a `obdb@clutch.engineering`.

Los perfiles son YAML o JSON declarativos y se validan con Pydantic (`models/extended.py`). Se cargan
de dos carpetas:

- `~/.config/vektor-obd/profiles/` (usuario; se puede cambiar con `VEKTOR_PROFILES_DIR`);
- `profiles/` del repo (incluidos).

```yaml
schema_version: 1
name: simulador-suv-v6
description: Módulos ECM/TCM/IPC/BCM del simulador SUV 3.5 L V6 (CAN 29-bit)
author: Vektor OBD
source: Simulador interno (src/obd/mock_bus.py) — valores ficticios
vehicle_match:                       # todos opcionales; puntúa VIN > modelo > marca > año > motor
  vin_prefixes: ["5FNYF6H51KB054321"]
  can_bits: 29                       # DIDs con headers de otro ancho se descartan como incompatibles
modules:                             # tx_header → ATSH (29-bit: ATCP 18 + ATSH DA10F1); rx_header → ATCRA
  - {id: ECM, name: Motor (ECM),       tx_header: 18DA10F1, rx_header: 18DAF110}
  - {id: TCM, name: Transmisión (TCM), tx_header: 18DA18F1, rx_header: 18DAF118}
  - {id: IPC, name: Tablero (IPC),     tx_header: 18DA60F1, rx_header: 18DAF160}
  - {id: BCM, name: Carrocería (BCM),  tx_header: 18DA40F1, rx_header: 18DAF140}
dids:
  - key: atf_temp                    # → muestra "X:atf_temp"
    name: Temperatura ATF
    did: "1101"                      # petición 22 1101 → respuesta 62 11 01 <datos>
    target_module: TCM
    mode: "22"                       # "22" UDS (default) o "21" KWP2000
    start_byte: 0                    # A = primer byte después del eco del DID
    length: 1
    formula: "A - 40"                # A..H, N (entero big-endian), X (bytes) · s8 s16 u16 u24 u32 bit min max abs round
    unit: "°C"
    expected_min: -40
    expected_max: 110                # fuera de rango → rojo en la UI y evidencia para Claude
    rate: fast                       # fast: cada ciclo · slow: cada slow_interval_s (default 10 s)
    category: transmision
  - {key: tcc_slip, name: Deslizamiento TCC, did: "1103", target_module: TCM,
     length: 2, formula: "s16(A, B)", unit: rpm, expected_min: -50, expected_max: 120}
  - {key: misfire_c3, name: Misfires cil. 3, did: "1203", target_module: ECM,
     length: 2, formula: "u16(A,B)", unit: cuentas, expected_max: 10, category: misfire}
  - key: ect_ecm
    name: Refrigerante (DID ECM)
    did: "1220"
    target_module: ECM
    formula: "A - 40"
    unit: "°C"
    mode01_pid: "05"                 # si el auto ya da el PID 05 en Mode 01 se marca como redundante
  - {key: bcm_battery, name: Batería según BCM, did: "0101", target_module: BCM, formula: "A / 10", unit: V}
```

El archivo completo está en `profiles/simulador-suv-v6.yaml`. Hay un equivalente JSON de 11 bits en
`profiles/simulador-sedan-i4.json`. Para un auto real, parte de `profiles/templates/plantilla-uds.yaml`,
que está comentada campo por campo y no se carga sola.

**Seguridad de las fórmulas.** No se usa `eval` libre. La fórmula se parsea con `ast` y se valida
contra una lista blanca (números, A–H/N/X, aritmética y las funciones listadas). Después se compila
y se ejecuta sin builtins. Un perfil con `__import__` u otra llamada no permitida no carga.

**Sólo lectura.** Sólo existen los servicios 0x22 y 0x21. La consola manual (`dids --raw` y la UI)
rechaza 04, 10, 11, 14, 27, 28, 2E, 2F, 31, 34, 36, 3D y 85.

## Cómo funciona el cliente UDS (`obd/uds_client.py`)

1. `UDSClient.read_dids` toma `transport.exclusive()`, el mismo RLock que usa `SessionLogger`. Así
   un ciclo Mode 01 y un ciclo Mode 22 nunca se intercalan en el puerto.
2. Las lecturas se agrupan por módulo. Por cada módulo se envían `ATSH`, `ATCRA` y luego cada
   `22 xxxx`. La respuesta `7F 22 78` (respuesta pendiente) se espera; cualquier otro `7F 22 nn` se
   registra con el nombre del NRC.
3. En `finally` se restauran el header funcional (`ATSH7DF`, o `ATCP18` + `ATSHDB33F1` en 29 bits),
   `ATCRA` y `ATAR`, aunque haya un timeout o una excepción.
4. Un DID con NRC permanente (0x11, 0x12, 0x31, 0x33…) o 3 fallas seguidas queda como `disabled` en
   la sesión. Los demás DIDs siguen.
5. `ExtendedPoller` intercala los DIDs en el logger: los `fast` van cada ciclo y los `slow` cada
   `slow_interval_s`. En la sesión se usa con `monitor --profile auto` o desde la pestaña Módulos.

## Monitor CAN (`obd/can_sniffer.py`)

- **Filtros.** `""` captura todo el bus. `7E8` usa ATCRA. Una lista `0C9,1A0,3E9` usa la máscara
  ATCF/ATCM mínima que cubre esos IDs, y el software filtra el resto. Un rango `700-7FF` y un
  comodín `7EX` o `18DAF1XX` usan ATCRA con X.
- **Formato.** Se configura `ATCAF0 ATH1 ATS1 ATD1` y se lanza `ATMA`. Cada línea se convierte en
  `CANFrame(t, can_id, dlc, data, delta_ms)`. El adaptador sale del monitor al enviarle cualquier
  byte y responde con `>`.
- **Memoria acotada.** Las tramas van a un `deque(maxlen=max_frames)` (20 000 por defecto) y se
  cuentan las descartadas. Las estadísticas por ID (periodo, jitter con Welford, hueco máximo y
  bytes que cambian) se calculan en línea. La UI no recibe una señal por trama: un `QTimer` lee
  `view()` cada 250 ms y pinta como máximo 200 tramas.
- **BUFFER FULL.** El USB del vLinker sostiene unos 380 fps. Si el bus excede eso, el adaptador corta
  el monitor; `CANSniffer` lo registra, lo reanuda (hasta 20 veces) y lo reporta como anomalía.
- Al terminar se restauran `ATCAF1 ATD0 ATCRA ATAR` y el logger reanuda el muestreo OBD.
- **Exportación.** CSV (`t_rel,can_id,dlc,data_hex,delta_ms`) o `candump -l`
  (`(epoch) can0 7E8#0441…`), que abren can-utils, SavvyCAN y cantools.

## Base de conocimiento (`services/knowledge_base.py`)

- **Alcance.** Una nota se asocia al VIN (`--scope vin`) o a la familia año/marca/modelo
  (`--scope model`). En ambos casos se busca por VIN y por familia.
- **Contenido.** Notas, mediciones con valor y unidad, procedimientos, reparaciones, pinouts y
  archivos. De un archivo se guarda la ruta; si es de texto, se indexan sus primeros 20 kB.
- **Recalls.** Los recalls públicos se descargan de `api.nhtsa.gov/recalls/recallsByVehicle` y se
  deduplican por número de campaña.
- **Selector para Claude** (`relevant_context`), en este orden:
  1. notas elegidas a mano;
  2. notas fijadas;
  3. coincidencias FTS5 con los DTCs y el patrón de trims (p.ej. P0171 → «vacío», «PCV», «MAF»);
  4. reparaciones y mediciones recientes.

  El tope es 8 notas y 3 500 caracteres, y el VIN se enmascara si la anonimización está activa.
- **Lo que no hace.** No hace scraping de sitios ni copia bases comerciales protegidas (Alldata,
  Mitchell, Identifix…), y no hace fine-tuning. Sólo usa lo que el técnico escribe y la API pública
  de NHTSA. NHTSA no publica una API de TSBs; los TSB se registran como nota o archivo propio con
  `--category bulletin`.

## Comparador de sesiones (`services/session_comparator.py`)

Por banco calcula:

- total fuel trim (STFT+LTFT) en promedio, en ralentí y con carga;
- LTFT en ralentí y con carga;
- la diferencia ralentí−carga, que es la firma de una fuga de vacío.

Además compara la ECT y el aceite máximos, el voltaje mínimo y el promedio en marcha, el % en
closed loop, cada DID `X:` común (los misfires se normalizan por minuto) y los DTCs resueltos,
nuevos y persistentes.

Cada métrica se evalúa con su propia regla: más cerca de 0, menor es mejor, o dentro de rango.
El veredicto resultante es `improved | worse | mixed | unchanged | inconclusive`.

**Advertencias.** Se avisa cuando hay VIN o modo distintos, una sesión de menos de 60 s, un motor que
no llegó a temperatura de operación, o códigos que sólo persisten como permanentes porque falta el
ciclo de manejo.

## Árbol de la Fase 4

```
profiles/
  simulador-suv-v6.yaml          # ejemplo completo, 29 bits (sólo VIN del simulador)
  simulador-sedan-i4.json        # ejemplo JSON, 11 bits
  templates/plantilla-uds.yaml   # plantilla comentada para tu auto (no se carga sola)
src/
  models/extended.py             # VehicleProfileSpec, DIDDefinition, ExtendedReading, CANFrame,
                                 # VehicleNote, SessionComparison… + validador de fórmulas
  obd/uds_client.py              # UDSClient, ExtendedPoller, NRC_NAMES
  obd/can_sniffer.py             # CanFilter, CANSniffer, export_csv, export_candump
  obd/mock_bus.py                # módulos/DIDs/bus CAN ficticios del simulador
  obd/transport.py               # + exclusive(), monitor(), _read_line()
  services/profile_loader.py     # carga, validación, matching y ProfileLibrary
  services/knowledge_base.py     # notas, FTS, recalls NHTSA, selector de contexto
  services/session_comparator.py # deltas, veredicto, export JSON/CSV/Markdown
  ui/views/modules_view.py       # pestaña Módulos / DIDs
  ui/views/can_view.py           # pestaña Monitor CAN
  ui/views/knowledge_view.py     # pestaña Conocimiento
  ui/views/compare_view.py       # pestaña Comparar
```

## Probar todo con `--mock` / `--mock-ai` en Ubuntu

Las pruebas no necesitan auto ni API key. Usa una base aparte para no mezclar con tus datos:

```bash
source .venv/bin/activate
pip install -e .          # incluye pyyaml para los perfiles YAML
export VEKTOR_DB=/tmp/vektor-demo.db
```

### Perfiles y DIDs

```bash
vektor profiles --db $VEKTOR_DB                                  # perfiles cargados y errores
vektor profiles --validate profiles/templates/plantilla-uds.yaml
vektor profiles --mock suv-v6-maf --match --db $VEKTOR_DB        # qué perfil aplica y por qué
vektor dids --mock suv-v6-maf --db $VEKTOR_DB                    # tabla: OK, NRC 0x31/0x33, NO DATA (BCM)
vektor dids --mock suv-v6-maf --only atf_temp,tcc_slip --watch 2 --db $VEKTOR_DB
vektor dids --mock suv-v6-maf --raw 18DA18F1 18DAF118 "22 1101" --db $VEKTOR_DB
vektor dids --mock suv-v6-maf --raw 7E0 7E8 "2E 1101 00" --db $VEKTOR_DB    # rechazado: sólo lectura
vektor profiles --install mi-auto.yaml                           # valida y copia a ~/.config/vektor-obd/profiles
```

### Monitor CAN

```bash
vektor can --mock suv-v6-maf --filter 18FEF100,0CF00400 --duration 10 --save --note "ralentí" --db $VEKTOR_DB
vektor can --mock suv-v6-maf --duration 5 --db $VEKTOR_DB        # sin filtro: verás BUFFER FULL y auto-reanudación
vektor can --mock sedan-i4-map --filter 700-7FF --csv /tmp/can.csv --candump /tmp/can.log --db $VEKTOR_DB
vektor can --list --db $VEKTOR_DB
vektor can --export 1 --csv /tmp/captura1.csv --db $VEKTOR_DB
```

### Conocimiento del vehículo

```bash
V="--mock suv-v6-maf --db $VEKTOR_DB"
vektor notes $V --add "Prueba de humo" --category repair --body "Fuga en manguera PCV banco 2" --tag pcv --tag vacio
vektor notes $V --add "Vacío en ralentí" --category measurement --value 17 --unit inHg --pinned
vektor notes $V --add "Pinout conector MAF" --category pinout --scope model --body "1 señal, 2 masa, 3 12 V"
vektor notes $V --file ~/manuales/procedimiento-maf.md
vektor notes $V --search "valvula pcv"          # FTS5, sin acentos
vektor notes $V --recalls                       # recalls públicos de NHTSA (necesita internet)
vektor notes $V --context                       # qué notas se adjuntarían al análisis y por qué
vektor notes $V --pin 3 ; vektor notes $V --delete 4
```

### Antes / después de una reparación (comparador)

El simulador trae el mismo SUV en dos estados: `suv-v6-maf` (fuga de vacío y misfire en el cilindro 3)
y `suv-v6-reparado`.

```bash
vektor monitor --mock suv-v6-maf      --profile auto --mode driving --duration 95 --db $VEKTOR_DB   # sesión 1
vektor monitor --mock suv-v6-reparado --profile auto --mode driving --duration 95 --db $VEKTOR_DB   # sesión 2
vektor compare 1 2 --db $VEKTOR_DB                         # veredicto: MEJORÓ, P0174/P0442 resueltos
vektor compare 1 2 -o /tmp/comparacion.md --db $VEKTOR_DB  # .md, .csv o .json según la extensión
vektor compare 1 2 --analyze --mock-ai --db $VEKTOR_DB     # Claude (simulado) valida la reparación
vektor analyze --session 2 --baseline 1 --notes auto --mock-ai --db $VEKTOR_DB
vektor export 2 -o /tmp/sesion2.csv --db $VEKTOR_DB        # también .json y .md
```

Con una API key real basta con quitar `--mock-ai`. Sin key y sin `--mock-ai`, `--analyze` y el chat
siguen desactivados, igual que en las fases anteriores.

### En la app de escritorio

```bash
vektor ui --mock suv-v6-maf --mock-ai --db $VEKTOR_DB                   # perfil de DIDs automático
vektor ui --mock suv-v6-maf --mock-ai --profile none --db $VEKTOR_DB    # sólo OBD-II genérico
```

| Pestaña (atajo) | Qué probar |
|---|---|
| **Comparar** (Ctrl+4) | Baseline #1 y prueba #2 → *Comparar*: veredicto, DTCs resueltos y persistentes, tabla de deltas. Escribe qué reparaste y pulsa *Validar reparación con Claude*. Exporta Markdown, CSV o JSON. |
| **Módulos / DIDs** (Ctrl+5) | El perfil se elige solo (`simulador-suv-v6`). *Leer ahora*: 12 OK, NRC 0x33 en 1104, NRC 0x31 en 1230 y NO DATA del BCM. Los valores se actualizan con la sesión y el TCC slip aparece en rojo cuando sale de rango. En la consola, `22 1101` responde y `2E…` se rechaza. |
| **Monitor CAN** (Ctrl+6) | Sin filtro, 6 s: ~370 fps, 3 BUFFER FULL y las anomalías listadas. Con el filtro `0CF00400,18FEF100`, la tasa baja y no hay pérdidas. Desde aquí se guarda en SQLite, se exporta a CSV o candump, y se puede marcar «Adjuntar al snapshot». |
| **Conocimiento** (Ctrl+7) | Notas, mediciones y archivos del vehículo conectado; *Recalls NHTSA*; búsqueda FTS5. La columna «Claude» elige qué notas viajan en el próximo snapshot. |

El panel del copiloto muestra en *Snapshot adjunto* el contexto extra que se envía, por ejemplo
«12 DIDs · 6 notas · captura CAN · comparación #1→#2 (improved)».

Capturas: `docs/screenshots/modules-dids.png`, `can-monitor.png`, `knowledge.png`, `compare.png`.

### Con el vLinker FS real

- Sin un perfil para tu VIN, marca y modelo, la pestaña Módulos muestra «Ningún perfil aplica» y la
  sesión sigue sólo con OBD-II genérico. No se envía ningún DID a ciegas.
- Antes de confiar en un DID nuevo, verifica la escala contra un valor conocido. Por ejemplo,
  compara la ECT del DID con el PID 05, o el odómetro con el tablero.
- En buses con mucho tráfico, filtra siempre el monitor CAN. Sin filtro, el USB del adaptador se
  satura y la captura pierde tramas, aunque Vektor las cuenta y lo avisa.

## Notas honestas de la Fase 4

- Los módulos, DIDs y IDs CAN del simulador son **ficticios**. Los perfiles del simulador sólo
  coinciden con los VIN exactos del simulador. Vektor no trae DIDs de fabricantes reales: los
  agregas tú desde tu documentación.
- Hay recalls de NHTSA, pero no TSBs, porque NHTSA no los ofrece por API. Las notas de boletín son
  manuales.
- Los periodos y el jitter del monitor CAN se miden con timestamps del PC tras el USB. Sirven para
  comparar IDs y ver huecos, no como medición de laboratorio. Para eso hace falta una interfaz con
  timestamps de hardware.

# Fase 5 — Icono y logo oficiales + copiloto multi-proveedor (Claude, DeepSeek, Kimi)

| Copiloto con DeepSeek (`--mock-ai`) | Configuración: proveedor y keys |
|---|---|
| ![copiloto](docs/screenshots/phase5-copilot-deepseek-mock.png) | ![configuración](docs/screenshots/phase5-settings-providers.png) |

## Árbol de la Fase 5

```
assets/
  vektor-obd-icon.svg            # NUEVO · icono cuadrado 112×112 (ventana, dock, lanzador)
  vektor-obd-logo.svg            # REESCRITO · isotipo + «VEKTOR OBD» + «TELEMETRY // AI» (440×112)
docs/screenshots/phase5-*.png    # NUEVAS · capturas de esta fase
src/
  config.py                      # + ASSETS_DIR, ICON_SVG, LOGO_SVG, DESKTOP_APP_ID,
                                 #   AI_PROVIDERS, ProviderDefaults/PROVIDER_DEFAULTS (endpoint y modelo)
  desktop_entry.py               # NUEVO · genera/instala/quita el lanzador .desktop + iconos hicolor
  cli.py                         # + --provider, config --set-provider/--set-<p>-key/--clear-<p>-key,
                                 #   --set-model/--set-base-url/--reset-endpoint, comando `desktop`
  ai/base_provider.py            # NUEVO · interfaz BaseAIProvider + errores normalizados + ProviderInfo
  ai/claude_client.py            # sólo Claude (SDK oficial anthropic), hereda de BaseAIProvider
  ai/openai_compat.py            # NUEVO · cliente HTTP streaming (SSE) común a DeepSeek y Kimi
  ai/deepseek_client.py          # NUEVO · DeepSeekClient
  ai/kimi_client.py              # NUEVO · KimiClient (Moonshot)
  ai/mock_provider.py            # NUEVO · copiloto simulado por proveedor (--mock-ai)
  ai/provider_factory.py         # NUEVO · create_provider() y ProviderFactory (ajustes o --provider)
  ai/prompts.py                  # + modo JSON con esquema y ejemplo (para DeepSeek/Kimi)
  ai/offline_queue.py            # cada trabajo guarda su proveedor; flush con ProviderFactory
  services/settings_service.py   # ai_provider + 3 keys (keyring → SQLite), is_ai_enabled(), AIStatus
  storage/database.py            # esquema v5: columna provider en ai_conversations y ai_offline_queue
  models/diagnostics.py          # ConversationRecord/OfflinePromptJob.provider
  ui/app.py                      # icono de ventana SVG, setDesktopFileName, --provider
  ui/widgets/header_bar.py       # logo SVG nítido en HiDPI junto al estado del vLinker y el VIN
  ui/widgets/claude_copilot_panel.py  # selector de proveedor, aviso «falta la key de X», streaming
  ui/views/settings_view.py      # proveedor activo, key/modelo/endpoint por proveedor, «Probar»
  ui/views/*.py                  # textos «Claude» → «IA» donde el proveedor es variable
```

La base de datos migra sola de v4 a v5: las conversaciones y los trabajos de la cola que ya existían quedan
marcados como `claude`.

## Icono y logo en Ubuntu

- **Ventana y dock:** la app usa `assets/vektor-obd-icon.svg` como icono (`QApplication.setWindowIcon`), y
  `setDesktopFileName("vektor-obd")` hace que GNOME (Wayland o X11) asocie la ventana con su lanzador.
- **Cabecera:** `assets/vektor-obd-logo.svg` se rasteriza con QtSvg a la densidad de la pantalla. Si falta el
  archivo, se muestra la marca en texto.
- **Lanzador en Actividades/dock:**

```bash
vektor desktop --install
```

Esto copia el SVG a `~/.local/share/icons/hicolor/scalable/apps/vektor-obd.svg`, genera PNG de 48 a 512 px
con QtSvg (no requiere herramientas externas) y escribe `~/.local/share/applications/vektor-obd.desktop`
(validado con `desktop-file-validate`). Después busca «Vektor OBD» en Actividades. Para anclarlo al dock:
clic derecho → *Añadir a favoritos*.

```bash
vektor desktop --print                               # sólo muestra el .desktop
vektor desktop --install --launch-args "--provider deepseek"
vektor desktop --install --no-png                    # sólo el SVG
vektor desktop --uninstall
```

`Exec=` apunta al ejecutable `vektor` del entorno virtual desde el que lo instalaste. Si mueves el
proyecto, vuelve a ejecutar `--install`.

**Alternativa manual** (por ejemplo, para empaquetar). Genera PNG con cualquiera de estas herramientas:

```bash
rsvg-convert -w 256 -h 256 assets/vektor-obd-icon.svg -o vektor-obd-256.png     # librsvg2-bin
inkscape assets/vektor-obd-icon.svg -w 256 -h 256 -o vektor-obd-256.png         # inkscape ≥ 1.0
magick -background none -density 384 assets/vektor-obd-icon.svg -resize 256x256 vektor-obd-256.png  # ImageMagick 7 (`convert` en IM6)
```

Ejemplo de `~/.local/share/applications/vektor-obd.desktop`:

```ini
[Desktop Entry]
Type=Application
Name=Vektor OBD
Comment=Telemetría OBD-II/UDS/CAN con vLinker FS y copiloto de IA
Exec="/ruta/a/vektor-obd/.venv/bin/vektor" ui
Icon=vektor-obd
Terminal=false
Categories=Utility;
StartupWMClass=vektor-obd
```

El logo usa la fuente Inter si está instalada. Si no, usa DejaVu Sans, que viene en Ubuntu. Para un logo
idéntico en cualquier equipo, conviértelo a trazos en Inkscape: *Trayecto → Objeto a trayecto*.

## Proveedores de IA

| Proveedor | `--provider` | Key (keyring / setting) | Endpoint por defecto | Modelo por defecto | Dónde crear la key |
|---|---|---|---|---|---|
| Claude (Anthropic) | `claude` | `anthropic_api_key` | `https://api.anthropic.com` (SDK oficial) | `claude-opus-5-5` | console.anthropic.com → Settings → API keys |
| DeepSeek | `deepseek` | `deepseek_api_key` | `https://api.deepseek.com` | `deepseek-v4-pro` | platform.deepseek.com → API keys |
| Kimi (Moonshot) | `kimi` | `kimi_api_key` | `https://api.moonshot.ai/v1` | `kimi-k3.1-pro` | platform.moonshot.ai → Console → API keys |

Todos comparten la misma arquitectura:

- snapshot compacto;
- system prompt automotriz;
- tarjeta `DiagnosticCard` validada con Pydantic;
- texto en streaming;
- historial en SQLite;
- cola offline.

Hay dos diferencias según el proveedor:

- **Claude** obtiene la tarjeta con *structured outputs* (JSON garantizado por esquema).
- **DeepSeek y Kimi** usan `response_format: json_object`, más el esquema y un ejemplo en el prompt. La app
  valida el JSON y, si llega vacío, reintenta una vez.

Una conversación puede continuarse con otro proveedor. Sólo se reenvía el texto: el razonamiento interno de
Claude no se comparte con otros proveedores.

### Configurar keys y elegir proveedor

```bash
vektor config --set-claude-key        # pide la key oculta y la guarda en el keyring (Secret Service)
vektor config --set-deepseek-key
vektor config --set-kimi-key
vektor config --set-provider deepseek # proveedor por defecto (se guarda en ajustes)
vektor config                         # tabla de los 3 proveedores: estado, key enmascarada, modelo, endpoint
```

- Sin keyring disponible, la key se guarda en SQLite con permisos 0600.
- Si pegas una key con el prefijo de otro proveedor (por ejemplo `sk-ant-…` en DeepSeek), la app avisa.
- `--clear-<proveedor>-key` borra la key correspondiente.

Para usar un proveedor en una sola ejecución, sin cambiar el guardado:

```bash
vektor analyze --session 3 --provider kimi
vektor chat --conversation 12 --provider claude
vektor ui --provider deepseek
```

Para cambiar el modelo o el endpoint (por ejemplo, el endpoint de Kimi para China o un proxy compatible):

```bash
vektor config --provider kimi --set-model kimi-k3.1-pro-highspeed
vektor config --provider kimi --set-base-url https://api.moonshot.cn/v1
vektor config --provider kimi --reset-endpoint
```

El endpoint debe usar `https://`. Sólo se acepta `http://` para `localhost`.

En la UI, desde **Configuración → Copiloto IA**, puedes:

- elegir el proveedor activo;
- guardar o borrar la key de cada proveedor;
- cambiar su modelo y su endpoint.

El botón **Probar** consulta la lista de modelos del proveedor. Así valida la key y el modelo **sin gastar
tokens**. El panel del copiloto también tiene un selector de proveedor en su cabecera.

### Regla de activación

`SettingsService.is_ai_enabled()` es `True` sólo si el **proveedor seleccionado** tiene una key no vacía.
Nunca lanza excepciones.

Si no tiene key:

- El copiloto queda desactivado. En la CLI aparece un panel; en la UI, la tarjeta «IA desactivada».
- El aviso dice qué proveedor y qué key faltan, y cómo configurarla. En la UI incluye un botón «Configurar
  key de X» que lleva a Configuración y, si otro proveedor ya tiene key, sugiere cambiar a él.
- La conexión OBD-II, el descubrimiento de ECUs, los DIDs, el monitor CAN y la grabación de sesiones
  funcionan igual.

La regla se re-evalúa al instante en estos casos:

- cambias de proveedor (en Configuración, en el panel del copiloto, con `config --set-provider` o con
  `--provider`);
- guardas o borras una key.

### Errores normalizados

| Situación | Error | Qué hace la app |
|---|---|---|
| Falta la key del proveedor | `AIUnavailableError` | Desactiva el copiloto con el aviso; no hace ninguna llamada de red |
| Sin red, DNS, timeout, HTTP 5xx/408 (tras reintentos con backoff) | `AIOfflineError` | Guarda la consulta en la cola offline con su proveedor |
| HTTP 429 por límite de velocidad | reintenta (respeta `Retry-After`, máx. 20 s); si persiste, `AIRequestError` | Muestra el mensaje y no encola |
| HTTP 429 por cuota agotada (Kimi `exceeded_current_quota_error`), HTTP 402 por saldo insuficiente (DeepSeek) | `AIRequestError` | Dice que recargues saldo y no reintenta |
| HTTP 401/403 | `AIRequestError` | Key inválida o de otra región: indica el comando para actualizarla |
| HTTP 404 | `AIRequestError` | Modelo o endpoint desconocido: sugiere `--set-model`/`--set-base-url` |
| Respuesta truncada, filtrada o fuera del esquema | `AIRequestError` | Muestra qué falló; nada queda a medias en el historial |

### Cola offline por proveedor

Cada trabajo de la cola guarda el proveedor con el que se pidió, y `vektor queue --flush` lo reintenta con
ese mismo proveedor. Si ese proveedor ya no tiene key, el trabajo:

- queda **pendiente** sin gastar intentos;
- aparece en el aviso «Trabajos de X en espera».

Para mover los pendientes a otro proveedor:

```bash
vektor queue --flush --provider claude   # reasigna los pendientes a Claude y los envía
```

### Probar sin keys ni tokens (`--mock-ai`)

```bash
DB=/tmp/vektor-fase5.db
vektor analyze --session 1 --provider deepseek --mock-ai --db $DB      # tarjeta «DeepSeek · mock-deepseek (simulado)»
vektor chat --session 1 -q "¿Y la PCV?" --provider kimi --mock-ai --db $DB
vektor analyze --session 1 --provider kimi --mock-ai --simulate-offline --db $DB   # queda en cola con provider=kimi
vektor queue --db $DB                                                  # columna Proveedor
vektor queue --flush --db $DB        # sin keys: los trabajos esperan y se indica qué key falta
vektor queue --flush --mock-ai --db $DB                                # cada trabajo con su proveedor simulado
vektor analyze --session 1 --provider deepseek --db $DB                # sin key: aviso claro, sin red, exit 0
vektor ui --mock --mock-ai --provider deepseek --db $DB
```

`--mock-ai` funciona aunque el proveedor no tenga key, porque sirve para probar el flujo. La CLI te recuerda
que, sin `--mock-ai`, ese proveedor estaría desactivado.

## Notas honestas de la Fase 5

- **Modelos por defecto:** los IDs están verificados en la documentación oficial de DeepSeek
  (api-docs.deepseek.com) y Kimi (platform.kimi.ai) en diciembre de 2026, y cambian a menudo:
  - DeepSeek: `deepseek-v4-pro`, `deepseek-flash`. `deepseek-v4-flash` ya es legado.
  - Kimi: `kimi-k3.1-pro`. `kimi-k2.6`/`k2.7` se retiran a fin de diciembre de 2026.

  Si un proveedor responde «modelo no existe», cambia el modelo con `--set-model` sin tocar código.
- **Kimi tiene dos plataformas** (`api.moonshot.ai` internacional y `api.moonshot.cn` China). Una key de una
  no sirve en la otra y devuelve 401: ajusta `--set-base-url`.
- **DeepSeek y Kimi razonan antes de responder.** Ese razonamiento (`reasoning_content`) no se muestra ni se
  guarda. Sólo se transmite el texto de la respuesta.
- **El modo JSON de DeepSeek/Kimi no garantiza el esquema** como los *structured outputs* de Claude. Por eso
  la app valida la tarjeta, la rechaza con un error claro si no cumple y nunca guarda una tarjeta inválida.
- **Qué se probó:**
  - Los adaptadores DeepSeek/Kimi se probaron contra un servidor HTTP simulado (`httpx.MockTransport`):
    streaming SSE, JSON con y sin bloque de código, JSON vacío con reintento, 401, 402, 404, 429 con
    reintento, 429 por cuota, 503, sin red, truncado por `length` y esquema inválido.
  - No se probaron contra las APIs reales porque no había keys de DeepSeek ni de Kimi, y la cuenta de
    Anthropic no tiene créditos. Usa **Probar** en Configuración para validar tu key sin gastar tokens.

## Lectura y borrado de códigos de falla (DTC)

**Lectura:** en **Parked / Diagnostics**, el panel «Códigos de falla» muestra:
- almacenados (03), pendientes (07) y permanentes (0A);
- el estado de la MIL;
- el freeze frame y los monitores de emisiones.

**Releer** vuelve a consultar la ECU. Mientras trabaja muestra «Leyendo…» y al terminar indica la hora de la lectura.

**Borrado (Mode 04):** el botón **Borrar códigos** pide confirmación. La confirmación lista los códigos que se perderán y lo que implica el borrado:
- se apaga la MIL;
- se borra el freeze frame;
- los monitores de emisiones vuelven a «Incomplete», así que el auto no pasará una verificación hasta completar ciclos de manejo;
- se reinicia la distancia desde el borrado (0131). El odómetro estimado se ajusta solo.

Después del borrado, la app espera, relee y te dice:
- qué se borró de verdad;
- qué volvió (la falla sigue activa);
- qué permanentes quedan. Los permanentes no se borran con Mode 04: la ECU los quita cuando el monitor vuelve a pasar.

Cada borrado queda registrado como nota del vehículo en **Conocimiento**.

```bash
vektor dtcs                 # leer
vektor dtcs --clear         # leer, confirmar escribiendo BORRAR, borrar y releer
vektor dtcs --clear --yes   # sin confirmación (scripts)
```

Haz el borrado con el **motor apagado y el contacto en ON**. Muchas ECUs rechazan el Mode 04 con el motor encendido (respuesta `7F 04 22`), y la app te lo explica con ese mensaje. Borrar un código no repara la falla: antes de borrar, guarda o analiza el freeze frame.

## Pruebas de automonitoreo (Mode 06)

![Automonitoreo](docs/screenshots/mode06-automonitoreo.png)

La ECU prueba por su cuenta el catalizador, los sensores O2 y sus calentadores, EVAP, EGR/VVT, el sistema de combustible y las fallas de encendido por cilindro. De cada prueba guarda el valor medido y sus propios límites. El código de falla aparece cuando el valor se sale de esos límites. Leer esos valores antes permite ver un **fallo incipiente**, es decir, una prueba que se acerca al límite sin haber encendido todavía la MIL.

En la app, abre **Automonitoreo** (Ctrl+8) y pulsa **Leer pruebas**. Cada prueba muestra su valor, el mínimo y el máximo, el margen y la lectura anterior. El estado puede ser:

| Estado | Significado |
|---|---|
| ✗ Falla | Fuera de los límites de la ECU (normalmente ya hay o habrá un DTC) |
| ▲ Cerca del límite | Dentro de límites, pero a menos del 10 % del rango del límite. En fallas de encendido, cualquier cuenta registrada |
| ✓ Pasa | Dentro de límites con margen |
| … Sin completar | La ECU aún no corrió la prueba (por ejemplo, después de borrar códigos o de desconectar la batería) |

Además:
- **Sólo alertas** filtra fallas y pruebas cerca del límite.
- Al seleccionar una fila aparece su **historial**: cada lectura se guarda en SQLite (tabla `monitor_results`, esquema v6) para ver la tendencia entre visitas.
- **⚡ Analizar alertas con IA** manda al copiloto las alertas junto con el snapshot de telemetría.

```bash
vektor monitors              # todas las pruebas
vektor monitors --alerts     # sólo fallas y cerca del límite
vektor monitors --no-save    # sin guardar en el historial
```

Notas:
- Sólo se decodifica en protocolos **CAN** (ISO 15765-4, la mayoría de los autos 2008+). En protocolos anteriores, el formato del Mode 06 lo define cada fabricante.
- Los nombres de monitores, pruebas estándar y unidades siguen SAE J1979. Las pruebas `0x80`+ las define el fabricante: se muestran como «Prueba del fabricante 0x8X» con su valor y límites, que son lo importante para el margen.
- Un mínimo de 0 (o un máximo de 65535) se trata como límite abierto. Así, una prueba con valor 0 no aparece como falsa alerta.
- Borrar códigos (Mode 04) reinicia estas pruebas: quedarán «Sin completar» hasta que la ECU vuelva a correrlas durante el manejo.

## Base local OBDex: códigos y PIDs sin IA ni internet

[OBDex](https://github.com/foerbsnavi/OBDex) es una base abierta (dominio público, CC0) de los 9.533 códigos genéricos OBD-II y de las PIDs estándar. Cada código trae su título, descripción, síntomas, causas probables con su probabilidad y códigos relacionados.

Vektor OBD la guarda en SQLite (esquema v7). Así puede describir un DTC al instante, sin conexión, sin gastar tokens y sin llamar a la IA. Una consulta tarda menos de 1 ms.

### Primer uso: semilla incluida

La app ya trae una semilla con los 60 DTCs más frecuentes (P0171/P0174, P0300–P0308, P0420, EVAP, MAF, U0100…) y las 132 PIDs de Mode 01/09. Se carga sola la primera vez que se abre la base, sin red:

```bash
.venv/bin/vektor obdex dtc P0171                     # ficha completa
.venv/bin/vektor obdex dtc P0171 P0174 P0300 P0420   # varias: detecta cuáles están vinculadas
.venv/bin/vektor obdex pid 010C --raw "1A F8"        # metadatos de una PID y su fórmula sobre bytes crudos
.venv/bin/vektor obdex search "misfire"              # buscar por título
.venv/bin/vektor obdex import --seed-minimal         # recargar sólo la semilla
```

### Importar el dataset completo

```bash
# Descarga el bundle oficial (all.min.json, ~32 MB) y lo importa (unos 2 s):
.venv/bin/vektor obdex import

# Desde archivos locales: el bundle JSON, una carpeta con un clon del repo (YAML) o un CSV propio
.venv/bin/vektor obdex import --path ~/Descargas/all.min.json
.venv/bin/vektor obdex import --path ~/src/OBDex --lang de
.venv/bin/vektor obdex import --path mis_codigos.csv   # columnas: code,title,description,causes,symptoms,related_codes (listas con |)

.venv/bin/vektor obdex stats
```

La importación es idempotente: corre en una sola transacción y, si importas dos veces, la base queda igual. OBDex no publica rangos «normales» de PIDs, así que los rangos de referencia de la semilla se conservan al importar el dataset completo. Esos rangos valen con el motor caliente: refrigerante 80–105 °C, fuel trims ±10 %, voltaje 12–15 V, aceite 70–120 °C y presión barométrica 70–106 kPa. Los textos de OBDex están en inglés o alemán; la descripción corta en español sigue apareciendo cuando la app la conoce.

### Dónde aparece

| Lugar | Qué se ve |
|---|---|
| `vektor dtcs` | Debajo de los códigos leídos: título OBDex, severidad, 3 causas más probables y qué otros códigos del mismo escaneo están vinculados. Los grupos se señalan con «Empieza por…» cuando un código es posible causa raíz de los demás (p. ej. P0171/P0174 → P0300 → P0420) |
| App, panel **Códigos de falla** | `⟷ P0174` junto a cada código vinculado, una línea por grupo y la ficha OBDex en el tooltip |
| Snapshot de IA (Claude / DeepSeek / Kimi) y `vektor analyze` | Cada DTC lleva `obdex: {title, causes (top 3), related_active, severity}` una sola vez por código. `pid_alerts` lista las PIDs cuyo promedio quedó fuera del rango normal. Son unos 80 tokens por código: la IA parte de la ficha y no repite diagnósticos para códigos que son el mismo problema |

### Tablas

```sql
obdex_dtcs(code PK, category, is_generic, title, description, symptoms_json, causes_json, severity,
           flags_json, repair_difficulty, related_json, source)
obdex_dtc_relations(dtc_code, related_code, relation_type, source, PRIMARY KEY(dtc_code, related_code))
           -- + índice (related_code, dtc_code) para buscar en ambos sentidos
obdex_pids(pid_hex PK, mode, pid, name, short_name, unit, min_value, max_value, normal_min, normal_max,
           formula, bytes_expected, description, source)
obdex_meta(key PK, value)  -- origen, idioma y fecha de cada importación
```

Valores de `relation_type`:
- `related`: lista de OBDex.
- `co-occurring` y `root-cause`: curados por Vektor OBD. `(X, Y, root-cause)` significa «Y puede ser la causa raíz de X».

La `severity` no viene en OBDex: se deriva de sus flags. Es alta si el código puede activar el modo de emergencia, media si enciende la MIL o afecta las emisiones, y baja en los demás casos.

### Fórmulas seguras

Las fórmulas de OBDex, como `(256*A + B) / 4` o `100/128 * A - 100`, se evalúan con `src/obd/safe_formula.py`. Ese módulo nunca usa `eval()`: recorre el árbol de `ast` y sólo acepta:
- números;
- los bytes `A`…`Z`;
- los operadores `+ - * / // %` y `& | ^ << >>`.

Llamadas, atributos, potencias, comparaciones, desplazamientos enormes y fórmulas de más de 200 caracteres lanzan `UnsafeFormulaError`. También entiende las fórmulas compuestas de OBDex, por ejemplo `… (lambda); … (voltage)`.

### Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Incluyen:
- fórmulas reales: RPM, temperatura, fuel trim, MAF, odómetro de 4 bytes y fórmulas compuestas;
- el bloqueo de 19 expresiones maliciosas;
- la capa OBDex con la semilla: tiempo de consulta, grupos de códigos y causa raíz, rangos normales e idempotencia.

> Datos OBD-II: obdex (https://github.com/foerbsnavi/obdex), CC0-1.0.

## La IA puede pedir lecturas al auto (con tu autorización)

Si a la IA le falta un dato en vivo para decidir, lo pide. En el análisis usa el campo `obd_requests` de la tarjeta; en el chat, un bloque ```` ```vektor-obd ```` al final de la respuesta.

**Antes de ejecutar nada:**
- **En la app** se abre el diálogo «La IA pide leer el auto». Muestra cada comando con qué es y el motivo que dio la IA. Marcas lo que autorizas y pulsas «Ejecutar las marcadas»; «No autorizar» no ejecuta nada.
- **En la CLI** se pregunta comando por comando (`[s/N]`):

  ```bash
  .venv/bin/vektor chat --session last --obd --port /dev/ttyUSB0
  ```

**Qué se puede leer** (lista blanca):
- `01PP` dato en vivo y `02PP` freeze frame;
- `03`, `07` y `0A`: DTCs confirmados, pendientes y permanentes;
- `06MM` prueba de monitor;
- `09PP` información del vehículo;
- `ATRV` voltaje;
- `22DDDD`, `19XX` y `21XX` dirigidos a un módulo por su header (`7E1`, `18DA18F1`…).

Los resultados se decodifican cuando hay decodificador (OBDex marca lo que está fuera del rango normal) y vuelven a la IA como tu siguiente mensaje. La IA vuelve a responder con esos valores.

**Qué nunca se ejecuta**, ni siquiera autorizado:
- borrar DTCs (`04`, `14`);
- actuadores o control (`08`, `2F`, `31`);
- cambios de sesión o reset (`10`, `11`);
- acceso de seguridad (`27`);
- escrituras y descargas de software (`2E`, `3B`, `34`–`37`, `3D`);
- comandos `AT` que configuran el adaptador;
- el VIN (`0902` y DID `F190`).

**Límites:**
- máximo 8 lecturas por solicitud y 3 rondas automáticas por pregunta;
- las lecturas corren con el puerto reservado, así que el registro de la sesión no las intercala.

## Códigos del fabricante (OEM)

Según SAE J2012, los códigos `P0xxx`, `P2xxx`, `P34xx`–`P39xx` y `B0`/`C0`/`U0` y `B3`/`C3`/`U3` son genéricos. `P1xxx`, `P30xx`–`P33xx` y `B1`/`B2`/`C1`/`C2`/`U1`/`U2` son específicos del fabricante.

Un código del fabricante se marca así:
- **CLI:** `⚠ OEM` en la tabla y una advertencia en la ficha.
- **App:** una línea en el panel de DTCs y la advertencia en el tooltip.
- **Snapshot:** `"oem": true`, también cuando el código no tiene ficha local, para que la IA no le aplique una definición genérica.

La advertencia dice que el significado exacto varía según marca, año y módulo, y que hay que cruzarlo con el freeze frame, los fuel trims (STFT/LTFT) y Mode 06/readiness.

La semilla trae `P1456` (definición de Honda/Acura) como ejemplo. OBDex sólo cubre códigos genéricos.

## Antecedentes NHTSA: recalls, quejas y TSBs (pistas, no causas)

| Fuente | Cómo se obtiene |
|---|---|
| Recalls | `api.nhtsa.gov/recalls/recallsByVehicle` por año/marca/modelo, en caché 7 días (`nhtsa_cache`) |
| Quejas de usuarios | `api.nhtsa.gov/complaints/complaintsByVehicle`, en caché 7 días. Un modelo popular tiene cientos |
| TSBs / Manufacturer Communications | NHTSA **no** tiene API por vehículo: publica archivos masivos por quinquenio (~33 MB zip, ~880 MB TSV). `import-tsbs` los lee por streaming, filtra por marca y los guarda en `nhtsa_tsbs` |

```bash
.venv/bin/vektor nhtsa import-tsbs --year 2016 --make HYUNDAI          # descarga los quinquenios que cubren 2016
.venv/bin/vektor nhtsa import-tsbs --path TSBS_RECEIVED_2015-2019.zip --make HYUNDAI --model ELANTRA
.venv/bin/vektor nhtsa lookup --year 2016 --make hyundai --model elantra --dtc P0171 P0300
.venv/bin/vektor nhtsa lookup --vin KMH... --offline                    # sólo caché, sin red
.venv/bin/vektor nhtsa stats
```

### Precarga al detectar un auto nuevo

Cuando la app o la CLI identifican un auto por su VIN (año, marca y modelo) y faltan datos, dejan listo en la base:

1. **OBDex completo**, si sólo estaba la semilla (desde `data/obdex/all.min.json`, ~2 s).
2. **Recalls y quejas** de NHTSA de ese año, marca y modelo. Se envían sólo esos tres datos, nunca el VIN.
3. **TSBs de la marca**, desde `data/nhtsa/*.zip` (~30–45 s). Con red, primero se buscan en NHTSA los quinquenios que falten.

- **En la app** corre en un hilo aparte: las lecturas OBD siguen y el avance sale en la barra de estado.
- **En la CLI** corre con un indicador de progreso y deja una línea de resumen.

Cada paso se omite si ya está hecho, así que sólo trabaja la primera vez que aparece un auto o una marca. Con `--offline` se importa lo local y no se consulta a NHTSA.

El simulador (`--mock`) no precarga. Para probarlo con él: `VEKTOR_PRELOAD_MOCK=1`. Para desactivar la precarga: `VEKTOR_NO_PRELOAD=1`.

### Datos estáticos en `data/`

El proyecto trae descargados los archivos públicos, así que importarlos no requiere red:

| Ruta | Contenido |
|---|---|
| `data/obdex/all.min.json` (+ `meta.json`) | OBDex completo (CC0), versión 2026-11-07 |
| `data/nhtsa/TSBS_RECEIVED_{1995-1999,…,2020-2024}.zip` (+ `TSBS.txt`) | TSBs de NHTSA de todas las marcas, ~74 MB en total |

`vektor obdex import` y `vektor nhtsa import-tsbs` usan estos archivos por defecto y sólo descargan lo que falta (o todo, con `--download`). La carpeta se puede cambiar con `VEKTOR_STATIC_DATA_DIR`. Los recalls y las quejas no se guardan aquí: cambian a diario, así que se consultan a la API y se cachean en la base.

Cómo se acota (para no confundir correlación con causalidad ni inflar el prompt):
- **Límite:** como máximo 5 ítems por categoría (`--limit`). Los textos se recortan a ~160 caracteres alrededor de lo que coincide. En los recalls se quita la frase de relleno «X is recalling certain … vehicles».
- **Prioridad:** cuando hay DTCs, primero van las quejas o TSBs que mencionan el código literalmente. Después, los que coinciden en síntomas del mismo sistema (p. ej. mezcla pobre → «vacuum leak», «stall»; misfire → «flashing», «rough idle»). Por último, los del mismo componente NHTSA.
- **Ruido descartado:** quejas de menos de 40 caracteres, duplicadas, sin relación, y revisiones repetidas del mismo TSB. Cada ítem trae su `ref` (campaña, ODI o ID del TSB) y el `why` por el que se eligió.
- **Sin red:** se usa la caché aunque esté vencida y el resumen lo indica (`data_age`, `unavailable`). Nada falla por falta de conexión.

En el snapshot de IA, el bloque `safety` pesa ~700 tokens con DTCs (Pilot 2019 real: 4/13 recalls, 5/946 quejas, 2/89 TSBs). Los recalls que ya estaban como notas no se repiten en `knowledge`. El prompt agrega una regla:
- OBDex sólo dice qué significa un código.
- NHTSA es correlación pública: se cita por `ref` como «hipótesis a verificar», sólo si encaja con lo medido, y junto con la prueba física que lo confirma o descarta.
- Un recall o TSB aplica sólo si el VIN o la condición del boletín coinciden.

Para no adjuntar el bloque: `vektor analyze … --no-nhtsa`.

Tests sin red (httpx MockTransport y un TSV sintético):

```bash
.venv/bin/python -m unittest discover -s tests -v
```
