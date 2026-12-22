# Manual de uso de Vektor OBD

**Idioma:** Español · [English](MANUAL.en.md) · [Português](MANUAL.pt.md)

Vektor OBD convierte un adaptador **vLinker FS** y tu computadora (Windows 10/11, macOS con chip M o Ubuntu 24.04+) en un escáner de diagnóstico con gráficas en vivo, una "caja negra" de manejo y un copiloto de IA que razona con los datos medidos de tu auto.

Las capturas de este manual se tomaron con el **simulador** incluido (un Honda Pilot 2019 V6 con mezcla pobre en ambos bancos), así que puedes reproducir todo sin auto.

> **¿Vas a probar con tu auto?** Sigue la lista paso a paso: [PRUEBA-ELANTRA.md](PRUEBA-ELANTRA.md).

---

## Contenido

1. [Antes de empezar](#1-antes-de-empezar)
2. [Abrir la app](#2-abrir-la-app)
3. [La pantalla principal](#3-la-pantalla-principal)
4. [Diagnóstico estacionado (Parked)](#4-diagnóstico-estacionado-parked)
5. [Conducción / caja negra (Driving)](#5-conducción--caja-negra-driving)
6. [Sesiones grabadas](#6-sesiones-grabadas)
7. [Comparar antes y después](#7-comparar-antes-y-después)
8. [Módulos / DIDs](#8-módulos--dids)
9. [Monitor CAN](#9-monitor-can)
10. [Conocimiento del vehículo](#10-conocimiento-del-vehículo)
11. [Automonitoreo (Mode 06)](#11-automonitoreo-mode-06)
12. [Mi auto: mantenimiento, batería, consumo y reporte](#12-mi-auto-mantenimiento-batería-consumo-y-reporte)
13. [Configuración](#13-configuración)
14. [Copiloto de IA](#14-copiloto-de-ia)
15. [Datos de referencia: OBDex y NHTSA](#15-datos-de-referencia-obdex-y-nhtsa)
16. [Línea de comandos](#16-línea-de-comandos)
17. [Privacidad: qué sale a internet](#17-privacidad-qué-sale-a-internet)
18. [Solución de problemas](#18-solución-de-problemas)

---

## 1. Antes de empezar

**Lo que necesitas**

- Un adaptador **vLinker FS** (USB) conectado al puerto OBD-II del auto (debajo del volante).
- La app instalada en Windows 10/11, macOS con chip M o Ubuntu 24.04+ (ver la [sección 2](#2-abrir-la-app)). Si prefieres el código fuente, el README explica cómo instalarlo.
- Opcional: una API key de Claude, DeepSeek o Kimi para el copiloto de IA. Sin key, todo lo demás funciona.

**Sólo en Linux: permisos del puerto USB (una sola vez)**

```bash
sudo usermod -aG dialout $USER
```

Cierra sesión y vuelve a entrar. Si `/dev/ttyUSB0` aparece y desaparece, el servicio de lectores braille lo está capturando:

```bash
sudo systemctl mask brltty-udev.service
```

**Con el auto**

1. Conecta el vLinker FS al puerto OBD-II y a la computadora.
2. Pon el contacto en **ON** o enciende el motor. Muchas lecturas (trims, Mode 06) sólo tienen sentido con el motor en marcha y caliente.

---

## 2. Abrir la app

**Si instalaste el paquete .deb** (descargado de la web): haz doble clic en `vektor-obd_<versión>_amd64.deb` y pulsa **Instalar** en el Centro de aplicaciones (o en una terminal: `sudo apt install ./vektor-obd_<versión>_amd64.deb`). Luego abre **Vektor OBD** desde el menú de aplicaciones. En la terminal, `vektor` acepta los mismos comandos de abajo sin el `.venv/bin/` (por ejemplo `vektor ui --mock suv-v6-maf --mock-ai`). Para usar el vLinker, tu usuario debe estar en el grupo `dialout` (ver la [sección 1](#1-antes-de-empezar)). Para desinstalar: `sudo apt remove vektor-obd`; tus sesiones, casos y notas se conservan.

**En Windows:** ejecuta `vektor-obd-<versión>-windows-x64-setup.exe`. Si aparece «Windows protegió su PC», pulsa **Más información → Ejecutar de todas formas** (el instalador no tiene firma digital). No pide administrador. Abre **Vektor OBD** desde el menú Inicio. El vLinker aparece como un puerto `COM` (por ejemplo `COM3`); si no aparece en el Administrador de dispositivos, instala el driver del chip USB-serie.

**En macOS (Apple Silicon):** abre `vektor-obd-<versión>-macos-arm64.dmg` y arrastra **Vektor OBD** a **Aplicaciones**. La primera vez macOS la bloquea por no tener firma de Apple: ve a **Configuración del Sistema → Privacidad y seguridad** y pulsa **Abrir igualmente**. El vLinker aparece como `/dev/cu.usbserial-…`.

**Si trabajas desde el código fuente:**

Todos los comandos se ejecutan desde la carpeta del proyecto. La ruta tiene un espacio, así que va entre comillas:

```bash
cd "/home/adavid/Desktop/Vektor OBD/vektor-obd"
```

| Para… | Comando |
|---|---|
| Usar el auto real | `.venv/bin/vektor ui` |
| Forzar un puerto | `.venv/bin/vektor ui --port /dev/ttyUSB0` |
| Probar sin auto (simulador) | `.venv/bin/vektor ui --mock suv-v6-maf` |
| Probar sin auto ni gastar IA | `.venv/bin/vektor ui --mock suv-v6-maf --mock-ai` |
| Trabajar sin internet | agrega `--offline` |

Para tener un icono en el menú de aplicaciones de Ubuntu:

```bash
.venv/bin/vektor desktop
```

Sin `--port`, la app busca el adaptador sola: `/dev/vlinker`, después `/dev/ttyUSB*` y `/dev/ttyACM*`.

**La primera vez que conectas un auto**, la app reconoce el VIN y, en segundo plano, descarga y guarda los datos de referencia de ese modelo: la base de códigos completa, recalls, quejas y boletines técnicos (ver [sección 15](#15-datos-de-referencia-obdex-y-nhtsa)). Tarda unos 30–50 segundos y puedes seguir usando la app mientras tanto; el avance aparece en la barra de estado de abajo.

---

## 3. La pantalla principal

![Pantalla principal en modo Parked](img/01-parked.png)

**Barra superior** (de izquierda a derecha)

- **Estado del adaptador**: punto verde = conectado; debajo, el puerto y el protocolo.
- **Vehículo**: año, marca, modelo, motor y VIN.
- **Odómetro**: `01 A6 · ECU` si la computadora del auto lo reporta directamente, `Estimated` si se calcula. **✎ Editar** permite corregirlo con la lectura del tablero.
- **Parked / Diagnostics ↔ Driving / Blackbox Recorder**: cambia el modo de muestreo.
- **Conectar / Desconectar**.
- **⚡ Capture Snapshot & Ask AI**: congela los últimos 60 s de datos y se los entrega al copiloto.

**Menú izquierdo**: las vistas de la app. Atajos de teclado **Ctrl+1 … Ctrl+9** y **Ctrl+0** (Configuración).

**Barra lateral derecha**: el copiloto de IA ([sección 14](#14-copiloto-de-ia)). Se oculta con la **✕** del panel, con el botón **◨ Copiloto** del encabezado o con **Ctrl+Shift+A**, y se abre sola cuando le pides un análisis. La app recuerda si la dejaste oculta. Para hacerla más ancha, arrastra su borde izquierdo (la app recuerda el ancho); para leer cómodo, el botón **⇔** del panel (o **Ctrl+Shift+E**) la expande a toda la ventana, y **⇥** la devuelve a barra lateral. El chat tiene el formato de Claude Desktop: tus mensajes en burbujas a la derecha, las respuestas como texto corrido en letra serif de 16 px, en una columna centrada.

**Barra de estado (abajo)**: mensajes de la app (conexión, grabación, precarga de datos) y la base de datos en uso.

---

## 4. Diagnóstico estacionado (Parked)

Es la vista para revisar el auto detenido o en ralentí (**Ctrl+1**).

**Indicadores (arriba)**: voltaje, temperatura del refrigerante, **Total fuel trim** por banco (corto + largo plazo) y RPM/carga. Los colores avisan: verde normal, ámbar atención, rojo fuera de rango. Lo que tu auto no tiene aparece como `N/A`.

**Telemetría en vivo**: de entrada, gráficas separadas para fuel trims (guías en ±10 %), RPM, temperaturas y voltaje. Pulsa **📈 Señales…** para elegir qué graficar:

- Marca los sensores que quieras ver: **sensores de oxígeno** (B1S1, B1S2…), MAF, MAP, avance de encendido, carga, acelerador, temperaturas, nivel de combustible y cualquier otro PID que tu auto reporte, además de los DIDs del perfil que ya se estén leyendo.
- Usa el buscador (por ejemplo `O2`, `MAF` o `010C`) o los atajos **Predeterminadas**, **Sensores O2 y trims** y **Ninguna**. Hasta 16 señales a la vez.
- Cada magnitud va en su propia escala. Los sensores de oxígeno comparten un panel de 0 a 1.1 V con una guía en 0.45 V: un sensor delantero sano oscila rápido entre ~0.1 y ~0.9 V; el trasero (S2) debe quedarse más estable.
- Sin un auto conectado se listan todos los PIDs; los que tu auto no tenga aparecen como `N/A`.
- La elección se guarda y se usa la próxima vez que abras la app.

**Códigos de falla (DTC)**

- Cada código muestra su estado: **Active** (confirmado), **Pending** (pendiente) o **Permanent**, y el badge **Active MIL** si la luz de *check engine* está encendida.
- La descripción viene de la base local OBDex. Pasa el mouse sobre un código para ver su severidad y sus causas más comunes.
- **⟷** marca códigos relacionados entre sí. Arriba de la tabla verás grupos como *«Grupo 1: P0171, P0174 están vinculados: probablemente un mismo problema»*. Atiende primero el que se indica como posible causa raíz.
- **⚠ Códigos del fabricante** (por ejemplo P1xxx, B1xxx, U1xxx): su significado depende de la marca, año y módulo. Confírmalo con el manual de servicio.
- **Esta lista es sólo motor y emisiones** (OBD-II). Si tienes encendido el testigo de **airbag**, **ABS** o **presión de llantas**, pulsa **Otros módulos…**: abre *Módulos / DIDs* y escanea esos módulos ([sección 8](#8-módulos--dids)).
- **Releer** vuelve a leer los códigos. **Borrar códigos** apaga la luz y reinicia los monitores de emisiones; pide confirmación. Bórralos sólo después de reparar: borrar antes oculta la evidencia y el auto no pasará una verificación hasta completar un ciclo de manejo.

**Freeze frame**: las condiciones del motor en el momento en que se registró el código (carga, temperatura, trims, RPM, velocidad). **Explicar con IA** se lo manda al copiloto.

**Monitores de emisión**: **Ready**, **Incomplete** o **N/A** para catalizador, EVAP, sensores de oxígeno, etc.

**● Grabar en SQLite** guarda todo lo que ves como una sesión, para revisarla después en **Sesiones**.

---

## 5. Conducción / caja negra (Driving)

![Modo Driving con grabación activa](img/02-driving.png)

Pulsa **Driving / Blackbox Recorder** arriba (o **Ctrl+2**). El muestreo se vuelve más rápido (cada 0,25 s) y la pantalla muestra seis lecturas grandes, legibles de un vistazo: RPM, velocidad, refrigerante, carga, total fuel trim y voltaje.

- **● Grabar** empieza a guardar. La banda roja **REC** muestra la sesión, la duración y las muestras. **Detener grabación** la cierra.
- **⚑ Drop Marker** guarda una marca con hora en ese instante. Usa los chips (*subida con carga*, *ralentí con A/C*, *fallo al acelerar*, *ruido / vibración*, *tirón*) o escribe tu propia nota. Las marcas aparecen después en la sesión.
- **Alertas**: refrigerante alto, voltaje fuera de rango con el motor encendido o un código nuevo. Aparecen como una banda breve con un pitido; nunca abren ventanas que te distraigan.
- **Marcadores automáticos**: mientras grabas, cada alerta (refrigerante, voltaje, temperatura de la transmisión) y cada código nuevo deja una marca **⚑ auto** en la sesión, para encontrar el momento exacto al revisarla. Se desactiva en Configuración › Privacidad y alertas.
- Si se desconecta el USB o se apaga el motor, la sesión se cierra sola y queda guardada con el motivo.

> **Seguridad:** no manipules la computadora mientras manejas. Pide a un acompañante que marque los eventos, o revísalos después.

---

## 6. Sesiones grabadas

![Vista de sesiones](img/03-sessions.png)

**Ctrl+3**. A la izquierda, la lista de sesiones grabadas. Al elegir una:

- Se ven las gráficas de toda la sesión, con las marcas como líneas ámbar.
- **▶ Reproducir** a 1×, 4×, 16× o 60×, o arrastra el cursor: la tabla de la derecha muestra el valor de cada sensor en ese instante. Doble clic en una marca salta a ese momento.
- **Comparar con** superpone otra sesión en línea punteada.
- **Exportar snapshot JSON** guarda el resumen de la sesión.
- **⚡ Analizar sesión con IA** envía la sesión completa al copiloto.

**Eliminar sesiones**: selecciona una o varias (Ctrl+clic o Shift+clic) y pulsa **Eliminar** o la tecla **Supr**. Pide confirmación y borra las muestras, marcadores y lecturas de módulos de esas sesiones; no se puede deshacer. Las conversaciones con la IA y los códigos registrados se conservan. La sesión que se está grabando no se puede borrar hasta detenerla.

---

## 7. Comparar antes y después

![Comparación de sesiones](img/04-compare.png)

**Ctrl+4**. Sirve para comprobar si una reparación funcionó.

1. Elige la sesión **Baseline (antes)** y la de **Prueba (después)**.
2. Escribe qué reparaste (por ejemplo, *«reemplacé la manguera PCV»*).
3. Pulsa **Comparar**.

El **veredicto** dice si mejoró, empeoró o si es **no concluyente**, y por qué: por ejemplo, si las sesiones son muy cortas, si el motor no llegó a temperatura o si se grabaron en modos distintos. La tabla de **métricas** compara trims, temperaturas, voltajes y códigos (los que se resolvieron y los que persisten).

**⚡ Validar reparación con IA** le pide al copiloto una opinión con ambas sesiones. También puedes exportar a Markdown, CSV o JSON.

> Para que la comparación sea válida, graba ambas sesiones en condiciones parecidas: mismo modo, motor caliente y al menos un par de minutos.

---

## 8. Módulos / DIDs

**Ctrl+5**. Esta vista tiene dos partes que sirven para cosas distintas.

### 8.1 Códigos de todos los módulos (testigos de airbag, ABS, llantas…)

![Escaneo de módulos](img/15-module-scan.png)

Un auto moderno tiene muchas computadoras («módulos»): motor, transmisión, airbag (SRS), frenos (ABS/ESC), presión de llantas (TPMS), carrocería (BCM), tablero… El OBD-II estándar, que es lo que muestra *Parked*, **sólo habla con el motor y la transmisión**. Por eso un testigo de airbag o de llantas no aparece ahí: su código está guardado en su propio módulo.

1. Contacto en **ON** (o motor encendido) y el vLinker conectado.
2. Pulsa **Escanear módulos** (o **Otros módulos…** en Parked). Tarda unos 10–20 segundos.
3. Si el módulo del testigo no aparece, usa **Escaneo completo** (1–2 minutos; prueba todas las direcciones).

La tabla muestra primero lo que enciende testigos:

| Columna | Qué significa |
|---|---|
| **Módulo** | Nombre probable según la marca (o «Módulo 7D2» si no se conoce) y el idioma que habla: UDS o KWP |
| **Dirección CAN** | Dónde contestó en el bus CAN (con «· MS-CAN» si fue por el bus de velocidad media) |
| **Código** | B = carrocería (airbag está aquí), C = chasis (ABS, TPMS, dirección), U = comunicación entre módulos, P = motor. `-13` al final es el tipo de falla que reporta el módulo |
| **Estado** | **Activo** (falla presente ahora), **Guardado** (confirmado), **Pendiente**, **Historial** (ocurrió y ya no está) |
| **Testigo** | **encendido** si ese módulo está pidiendo prender su luz |

- **El escaneo sólo lee.** Borrar es una acción aparte, módulo por módulo y con confirmación (ver abajo).
- Los códigos **B1xxx, C1xxx, U1xxx** son del fabricante. Para **Hyundai/Kia** la app trae el significado de los que tienen una fuente pública (boletines de Hyundai y documentos de NHTSA): B1620, B1650, B1346, B1347 y C1312–C1315/C1334. Cuando las fuentes no coinciden, lo dice; «orientativo» significa que conviene confirmarlo en el manual de servicio. Para los demás, la app no inventa el significado: búscalo con tu marca y año. Puedes agregar los tuyos en `~/.config/vektor-obd/brand_dtcs.json`, por ejemplo `{"HYUNDAI": {"B1234": "…"}}`.
- **Hyundai/Kia**: si un módulo no entrega códigos ni en la sesión extendida, la app prueba también la sesión estándar de KWP2000 (`10 81`, sólo lectura), que usan varios módulos de carrocería de esas marcas.
- **Testigo de presión de llantas sin código**: casi siempre es **presión baja real** (o un cambio fuerte de temperatura). Mide las cuatro llantas en frío con un manómetro e ínflalas a la presión de la etiqueta de la puerta del conductor; el testigo se apaga después de manejar unos minutos.
- **Testigo de airbag**: siempre deja un código en el módulo SRS. No desconectes conectores amarillos ni el volante con la batería conectada.
- **NO LEÍDO** (en amarillo): el módulo contestó, pero no entregó sus códigos ni con la sesión extendida (`10 03`, que sólo habilita lecturas). **No** significa «sin fallas». Si tienes un testigo encendido y su módulo sale así, hace falta un escáner con el protocolo de la marca (para Hyundai/Kia, uno compatible con GDS).
- Si un módulo dice «sin códigos», la app pide además la lista completa de códigos con su estado (`19 0A`) para no perder ninguno.
- **Testigos encendidos**: marca los que ves en el tablero y pulsa **⚡ Analizar con IA**; el copiloto relaciona cada testigo con su módulo y avisa si ese módulo no se pudo leer.
- **Copiar detalle técnico** copia qué se le preguntó a cada módulo y qué contestó. Cada escaneo también se guarda en `~/.local/share/vektor-obd/module-scans/` (los últimos 30).
- El último escaneo se envía también al **copiloto de IA** cuando le pides un análisis.
- **Incluir MS-CAN**: escanea también el bus de velocidad media (pines 3 y 11 del conector), donde Ford, Lincoln y Mazda ponen carrocería, puertas y tablero. Viene marcado en esas marcas. Si el adaptador no acepta ese bus, el escaneo lo avisa y sigue con el normal. En Hyundai/Kia casi siempre basta con el bus normal.

**Topología.** La pestaña **Topología** dibuja la red con los módulos que contestaron, agrupados por bus:

![Topología de la red](img/17-topology.png)

- **Verde**: contestó y no tiene códigos.
- **Rojo**: tiene códigos activos o que encienden un testigo. **Ámbar**: sólo guardados, pendientes o de historial. El número es la cantidad de códigos.
- **Gris punteado**: contestó pero no entregó sus códigos («NO LEÍDO»), o es un módulo conocido de tu marca que no contestó.

Es la red lógica (quién contestó y por qué bus), no el cableado real del auto.

**Borrar los códigos de un módulo.** Elige el módulo en la tabla o en la topología y pulsa **Borrar códigos…**. **Releer módulo** vuelve a leer sólo ese módulo.

1. La app muestra los códigos que se van a borrar y los avisos: si la falla está presente ahora, si es el airbag o si es el motor (también reinicia los monitores).
2. Al confirmar, envía el borrado (servicio `14`) sólo a ese módulo. Si el módulo lo pide, abre antes la sesión extendida (`10 03`) o la de KWP (`10 81`), y al terminar lo deja en la sesión normal.
3. Después vuelve a leer el módulo. Si un código aparece de nuevo enseguida, te dice que **la falla sigue presente**: borrar sólo apaga el aviso.

- Hazlo con el **motor apagado y la llave en ON**: muchos módulos rechazan el borrado en marcha (respuesta «condiciones no correctas»).
- **Airbag**: borra sólo después de reparar. Con la falla presente, el airbag podría no funcionar en un choque.
- Un módulo **NO LEÍDO** no se puede borrar: la app no borra a ciegas.
- Queda una nota en *Conocimiento* y un registro en el seguimiento de *Mi auto*; si el código vuelve en un escaneo posterior, la app avisa «Volvió después de borrarlo».
- La app **no** hace pruebas activas, rutinas, codificación ni programación de módulos. El copiloto de IA tampoco puede borrar nada.

### 8.2 Perfil de DIDs (datos en vivo extra)

![Módulos y DIDs](img/05-modules.png)

Lee **datos en vivo** que no están en el OBD-II estándar: temperatura de la transmisión, fallas de encendido por cilindro, nivel de combustible del tablero, etc. **No sirve para los testigos** (para eso es la sección 8.1).

Cada marca guarda esos datos en direcciones y formatos distintos, así que hacen falta **perfiles** (archivos YAML/JSON) para tu modelo. La app trae perfiles sólo para el simulador: con tu auto real, la tabla queda vacía y dice «Ningún perfil aplica» hasta que crees uno.

- **Perfil**: *Automático* elige el que coincide con tu VIN; también puedes elegir uno.
- **Muestrear con la sesión**: lee estos datos en los huecos de la telemetría normal.
- **Leer ahora**: lectura única.
- La tabla muestra valor, unidad, rango esperado y estado. **NO DISPONIBLE** indica que el módulo rechazó la petición o no respondió.
- **Consola de lectura**: envía una petición manual a un módulo. Sólo acepta servicios de lectura (01, 02, 03, 06, 07, 09, 0A, 18, 19, 21, 22); cualquier otro se rechaza, aunque no esté en ninguna lista, para que nada pueda escribir ni mover actuadores.

**Perfil comunitario de OBDb (opcional).** Si no tienes perfil, pulsa **Descargar perfil de OBDb para este modelo…**. La app propone el repositorio (por ejemplo `Hyundai-Elantra`) y el año de tu auto. Descarga de [github.com/OBDb](https://github.com/OBDb) las señales de ese modelo (presión de cada llanta, velocidad de cada rueda, temperatura de la transmisión, odómetro del tablero…), se queda sólo con las que OBDb no excluye para ese año y las guarda como perfil en tu carpeta de datos (`~/.local/share/vektor-obd/obdb/`). No vienen dentro del instalador.

- Son **definiciones comunitarias, sin verificar** en tu auto: en la tabla aparecen en ámbar con «comunitaria, sin verificar», y el copiloto las trata como indicio, no como medición confirmada.
- OBDb filtra por año pero no por motor: puede traer turbo, wastegate o batería de 48 V en un motor que no los tiene. Esos DIDs contestan «no existe» (NRC 0x31) y la app **deja de pedirlos** durante esa conexión, también en «Leer ahora».
- Lo peligroso es una **escala equivocada**: compara las lecturas importantes con una medición real (la presión de las llantas con un manómetro, la temperatura con un termómetro infrarrojo).
- **Automático al conectar o abrir un caso** (activado por defecto): cuando conectas un auto, o abres el caso guardado de otro, la app descarga sola en segundo plano el perfil de OBDb de ese modelo y año si todavía no lo tiene. Así queda listo aunque después trabajes sin internet. Si OBDb no tiene ese modelo, sólo lo dice en la barra de estado. Desmarca la casilla para hacerlo sólo a mano; con `--offline` o el simulador nunca descarga.
- Un perfil tuyo que coincida por VIN gana al de OBDb en *Automático*.
- Licencia **CC BY-SA 4.0** (se muestra en la vista). Si vas a distribuir o vender un producto con estos datos, OBDb pide escribir antes a `obdb@clutch.engineering`.
- **Versión exacta**: cada descarga queda fijada al commit de OBDb que la produjo y se comprueba su checksum contra el que publica GitHub; un archivo alterado se descarta. La línea del perfil muestra «OBDb commit 1a2b3c4 · fecha · checksum verificado», y al volver a descargar la app te dice si cambió o no. Si la API de GitHub no contesta (límite de 60 consultas por hora), baja la versión actual de `main` y lo avisa.

**⤢ Expandir** (en «Códigos de todos los módulos» y en «Lecturas extendidas») deja sólo esa tabla a toda la altura de la vista; **⤡ Contraer** o **Esc** vuelven a la vista normal.

#### Lo que la app aprende de cada auto

- **DIDs que no existen.** Cuando un módulo contesta que una petición no existe (NRC 0x11, 0x12 o 0x31), la app lo guarda para ese VIN y en las próximas conexiones ya no la pide, ni en «Leer ahora». Un NO DATA o un timeout no se guarda: el módulo puede estar dormido. Debajo de «Coincide por…» verás el resumen (pasa el mouse para el detalle por módulo). **Volver a probar todo** olvida esa lista, por ejemplo después de cambiar un módulo.
- **Calibrar con una medición.** Elige una fila con lectura OK (o haz doble clic) y pulsa **Calibrar con una medición…**. Escribe lo que marcó tu instrumento en ese mismo momento (manómetro, termómetro IR, multímetro) y qué instrumento fue. La app calcula una corrección y te la muestra antes de guardar:
  - una medición: **desplazamiento** (± grados) para temperaturas y **factor** (×) para lo demás; puedes forzar uno u otro;
  - dos o más mediciones a valores distintos: una **recta** (factor y desplazamiento).
- Si la medición parece de otra unidad (psi ↔ kPa, bar, mph) o difiere más del doble, la app avisa y el botón dice **Guardar de todos modos**.
- La corrección vale **sólo para ese VIN**: el perfil (tuyo o de OBDb) no cambia. La señal pasa de «comunitaria, sin verificar» a **«verificada en este auto»** (en verde), el detalle muestra el valor sin corregir y el copiloto la trata como confiable en el rango medido. **Quitar calibración** está en el mismo diálogo.
- Las sesiones grabadas antes de calibrar conservan sus valores originales.

Para crear un perfil, copia `profiles/templates/plantilla-uds.yaml` y sigue la sección *«Perfil de DIDs: ejemplo completo»* del README.

### 8.3 Asistente: ruedas, transmisión y por síntoma

Es el último botón de la barra lateral (**✚ Asistente**). Usa las señales del perfil de DIDs que la app reconoce por su etiqueta estándar de OBDb (o por el nombre, en tus perfiles): presión y temperatura de cada llanta, velocidad de cada rueda, temperatura de la transmisión (ATF), marcha actual y comandada, deslizamiento del convertidor. Cuando OBDb trae varias versiones del mismo dato (por año o por módulo), usa la que contestó en tu auto, y la calibrada gana a todas.

- **Ruedas y TPMS**: las cuatro llantas en su posición, con presión, temperatura y velocidad de rueda. Avisa de un sensor sin señal (presión 0), una llanta baja, diferencias de presión de 4 psi o más, y una rueda que gira 2 % distinto que las otras tres en recta a más de 20 km/h (llanta baja o de otra medida, o sensor de ABS sucio). Pasa el mouse sobre una llanta para ver de qué DID sale cada valor.
- **Transmisión**: ATF, marchas, deslizamiento y velocidad/RPM. Avisa de ATF alta (umbral en Configuración, 110 °C por defecto) o crítica, de una marcha comandada distinta de la actual y del convertidor que desliza en crucero.
- **Por síntoma**: elige la queja (testigo de llantas sin código, tirón en frío, ABS intermitente, caja que se calienta, ralentí inestable, batería o carga). Junta las lecturas que importan, con su origen (estándar, OBDb sin verificar o verificada en este auto), los códigos relacionados del último escaneo de módulos y las pruebas físicas, en orden. **Preguntar al copiloto con este contexto** le manda todo eso al chat.
- **Leer transmisión y ruedas cada segundo** sube sólo esas señales a lectura rápida mientras lo necesites; el resto del perfil sigue cada ~10 s.
- Es una ayuda para ordenar la información, no un diagnóstico: las señales comunitarias pueden tener la escala equivocada hasta que las calibres (sección 8.2).

---

## 9. Monitor CAN

![Monitor CAN](img/06-can.png)

**Ctrl+6**. Escucha el tráfico del bus CAN sin enviar nada. Es útil para diagnosticar fallas de comunicación (códigos U).

- **Filtro**: vacío = todo el bus, o una lista de IDs.
- **Iniciar captura / Detener**, con duración máxima y tamaño del búfer.
- Indicadores: tramas, tasa, IDs únicos y **BUFFER FULL** (el adaptador no alcanzó a enviar todo).
- La tabla de IDs muestra periodo, jitter y huecos máximos. Un ID que deja de llegar o se vuelve irregular apunta al módulo que lo emite.
- **Guardar en SQLite**, **Exportar CSV** o **candump**. Con **Adjuntar el resumen…** la próxima consulta a la IA incluye esta captura.

---

## 10. Conocimiento del vehículo

![Conocimiento](img/07-knowledge.png)

**Ctrl+7**. Es tu bitácora técnica por auto: mediciones con fecha (compresión, presión de combustible, vacío), reparaciones hechas, procedimientos, pinouts y boletines.

- **Nueva**: elige tipo, título y, si es una medición, el valor y la unidad. El alcance puede ser **Sólo este VIN** o toda la familia del modelo.
- **Fijar** hace que la nota se adjunte siempre al análisis de IA. Con **Adjuntar notas relevantes…** se adjuntan también las que coinciden con los códigos actuales.
- **Adjuntar archivo…**: los `.txt` y `.md` se indexan para la búsqueda; los PDF e imágenes se guardan sólo como ruta.
- **Buscar** busca en notas, archivos y boletines.
- **Recalls NHTSA** agrega los recalls de tu modelo como notas.

El copiloto cita estas notas («según la nota del técnico del 12/05…») y no repite pruebas que ya registraste con resultado normal.

---

## 11. Automonitoreo (Mode 06)

![Automonitoreo](img/08-monitors.png)

**Ctrl+8**. La computadora del auto prueba constantemente sus propios sistemas (catalizador, sensores de oxígeno, EVAP, fallas de encendido…) y guarda el valor medido junto a sus límites. Aquí ves esos resultados **antes** de que se encienda la luz de *check engine*.

- **Leer pruebas**: cada fila muestra el monitor, el valor, el mínimo, el máximo y el **margen**.
  - **✓ Pasa**: dentro de límites.
  - **▲ Cerca del límite**: a menos del 10 % del límite; es una falla incipiente.
  - **✗ Falla**: fuera de límites.
  - **… Sin completar**: la computadora aún no corrió la prueba (por ejemplo, después de borrar códigos).
- **Sólo alertas** filtra fallas y casos cerca del límite.
- Cada lectura se guarda, así que al elegir una prueba ves su **historial** y puedes saber si va empeorando.
- **⚡ Analizar alertas con IA** se lo explica el copiloto.

---

## 12. Mi auto: mantenimiento, batería, consumo y reporte

![Mi auto](img/16-mi-auto.png)

**Ctrl+9**. Lo que le sirve al dueño del auto, en una sola vista. Usa lo guardado en la base de datos; si el auto está conectado, también el odómetro en vivo.

**📄 Reporte PDF para el taller** (también en *Parked*, junto a «Otros módulos…»). Un PDF con:
- el auto y su odómetro, y si el check engine está encendido;
- los códigos del motor y los de los demás módulos (airbag, ABS, llantas), con su significado cuando se conoce, y los módulos que **no se pudieron leer**;
- los monitores de emisiones, las lecturas clave de los últimos minutos (o de la última sesión), el seguimiento de códigos, la última prueba de batería, el consumo y el mantenimiento;
- la última conclusión del copiloto de IA, marcada como generada por IA.

Si **Anonimizar VIN** está activado en Configuración, el PDF oculta los últimos 6 caracteres. Al comprar o vender un auto conviene desactivarlo para que el VIN salga completo.

**Mantenimiento**. La primera vez se crea un plan genérico (aceite cada 8.000 km o 6 meses, filtros, rotación de llantas, frenos, líquido de frenos, bujías, batería). Ajusta cada intervalo a tu manual con **Cambiar intervalo…**. Cuando hagas un servicio, elige la fila y pulsa **Registrar hecho…** (o doble clic): se guardan el kilometraje, la fecha y una nota. La columna *Estado* dice «te toca en 500 km», «en 40 días» o «vencido». Al conectar el auto, la barra de estado avisa de lo vencido o próximo. Para usar el kilometraje, el odómetro debe estar disponible o calibrado (sección 13); si no, escribe los km al registrar el servicio.

**Seguimiento de códigos**. Cada conexión, **Releer**, borrado y escaneo de módulos se guarda como una revisión. La app avisa cuando:
- aparece un **código nuevo** respecto a la revisión anterior;
- un código **volvió después de borrarlo**: la falla no está resuelta, borrar sólo apagó el aviso;
- un monitor de emisiones **no termina** después de 3 revisiones o de 150 km desde el borrado (no pasaría la verificación);
- se **encendió** el check engine.

**Batería y carga**. **Iniciar prueba guiada…** (con el adaptador conectado) mide 4 pasos; cada uno empieza cuando pulsas **Medir**:

| Paso | Cómo | Bien |
|---|---|---|
| 1. Reposo | Motor apagado, contacto en ON, sin luces. Ideal: el auto lleva más de 1 h parado | 12,4 V o más |
| 2. Arranque | Pulsa **Medir** y enciende el motor en los siguientes 10 s | No baja de 10 V |
| 3. Ralentí | Motor encendido sin acelerar, con luces y A/C | 13,4–15 V |
| 4. 2000 rpm | Motor sostenido a ~2000 rpm, estacionado | 13,4–15 V |

Si un paso se mide en condiciones equivocadas (por ejemplo, «reposo» con el motor encendido), la app no lo califica y pide repetirlo. Los Hyundai/Kia tienen un **alternador inteligente** que a veces carga sólo 12,8–13,2 V a propósito; por eso, en esas marcas, ese rango sale como «a revisar» con luces y A/C, no como falla. El adaptador mide en el conector OBD y puede marcar unas décimas menos que un multímetro en los bornes.

**Consumo por viaje**. Calcula los km/L de cada sesión **grabada** de al menos 1 km. El método depende de lo que reporte el auto:
1. consumo de la ECU (PID 015E), el más directo;
2. flujo de aire (MAF);
3. si no hay ninguno de los dos, como en el Elantra 2016, se **estima** con la presión del múltiple (MAP), las rpm y la cilindrada. Sirve para comparar viajes (±15 %), no como cifra exacta.

Cada viaje se clasifica como ciudad, carretera o mixto. Con 4 viajes o más, la app compara el último con la mediana de los anteriores del mismo tipo y avisa si rindió un 15 % menos o peor: suele anunciar llantas bajas, termostato, sensores de oxígeno o frenos que arrastran.

**Ficha técnica y recalls (NHTSA)**. Con el VIN, la app consulta la base pública vPIC de NHTSA y muestra la ficha: año, marca, modelo y versión, carrocería, motor (cilindrada, cilindros, código de motor, potencia), combustible e inyección, turbo o electrificación, **transmisión** y **tracción**, planta y fabricante. Debajo están los **recalls** (campañas de seguridad) de ese año, marca y modelo, del más reciente al más antiguo; los que NHTSA marca como «no conducir» o «estacionar afuera» salen en rojo. Pasa el mouse sobre una campaña para ver la consecuencia y el remedio.

- ⚠ **Los recalls se consultan por año/marca/modelo, no por VIN**: no confirman si TU auto está incluido en la campaña ni si ya se reparó. Compruébalo con el VIN en [nhtsa.gov/recalls](https://www.nhtsa.gov/recalls) o en un concesionario. El copiloto recibe la misma aclaración y no dirá que tu auto tiene un recall pendiente.
- Se guarda una copia local: la ficha vale 90 días y los recalls 7. Al abrir la vista se usa la copia; sólo se consulta la red si venció. **Actualizar desde NHTSA** fuerza la consulta.
- Sin red, se muestra la última copia marcada como «vencida». Si NHTSA tarda o responde «demasiadas consultas», la app reintenta unas veces, esperando cada vez más.
- Con `--offline`, con **No consultar NHTSA** o con el simulador no se consulta la red automáticamente (con el simulador, «Actualizar» sí consulta).
- vPIC puede avisar de problemas del VIN (por ejemplo, un dígito verificador que no coincide, normal fuera de Norteamérica): se muestran debajo de la ficha.
- El copiloto recibe la transmisión y la tracción de la ficha guardada junto con los datos del motor.

---

## 13. Configuración

![Configuración](img/09-settings.png)

**Ctrl+0**.

- **Idioma**: Español, Português o English. Cambia la interfaz, el idioma en que responde el copiloto de IA y el del reporte PDF. Pulsa **Reiniciar ahora** para aplicarlo. La línea de comandos sigue en español; también puedes abrir la app en otro idioma con `VEKTOR_LANG=en .venv/bin/vektor ui`.
- **Conexión vLinker FS**: puerto (o **Detectar**), velocidad y **No consultar NHTSA** para trabajar sin internet. La lista de puertos también incluye los perfiles del **simulador**.
- **Copiloto IA**: proveedor activo (Claude, DeepSeek o Kimi) y su API key. Las keys se guardan en el llavero seguro del sistema (Llavero de Ubuntu, Administrador de credenciales de Windows o Llavero de macOS), nunca en archivos. **Probar** verifica la key sin gastar tokens.
- **Odómetro base**: si tu auto no reporta el odómetro, escribe la lectura del tablero y **Calibrar con el tablero**; la app lo estima desde ahí.
- **Privacidad y alertas**: **Anonimizar VIN** (activado por defecto, oculta los últimos 6 dígitos ante la IA), la ventana del snapshot y los umbrales de alerta.
- **Alerta ATF por encima de**: temperatura de la transmisión que dispara la alerta (si el perfil la lee). **Marcar la grabación automáticamente** pone una marca en cada alerta y código nuevo.
- **Grabar las respuestas del auto para el modo banco**: con el adaptador real, guarda cada pregunta y su respuesta al desconectar. Después aparece en **Puerto** como **Banco: auto · fecha**: conéctate a eso y la app entera funciona con los datos de ESE auto, sin el auto (útil para probar un perfil o preparar un reporte). Lo que no se grabó contesta «NO DATA», y el Monitor CAN no funciona en banco. Las grabaciones contienen el VIN y los códigos, y se quedan en `~/.local/share/vektor-obd/bench/`.
- **Cola offline**: consultas a la IA que quedaron pendientes por falta de red. **Sincronizar ahora** las envía.

---

## 14. Copiloto de IA

El copiloto es un ingeniero de diagnóstico virtual. Responde en el idioma elegido en Configuración, se basa en los valores medidos (cita números concretos), separa los hechos de las inferencias y propone **pruebas físicas** con el resultado esperado.

### 14.1 Pedir un diagnóstico

1. Con el auto conectado (idealmente en marcha y caliente), pulsa **⚡ Capture Snapshot & Ask AI**, o uno de los chips: **Analyze Fuel Trims**, **Explain Freeze Frame**, **Pre-Purchase Check**.
2. El panel muestra el **snapshot adjunto**: vehículo, ventana, muestras, patrón detectado, códigos y tamaño aproximado.

   ![Snapshot adjunto](img/10-copilot-snapshot.png)

3. Escribe una pregunta (opcional) y pulsa **Enter** o **Enviar**. Para escribir en varias líneas usa **Shift+Enter**.

La respuesta es una **tarjeta de diagnóstico**:

![Tarjeta de diagnóstico](img/10b-copilot-card.png)

- **Resumen**, **severidad** y si es seguro conducir.
- **Causas probables** con su porcentaje, justificación y evidencia medida.
- **Evidencia medida**, **datos faltantes** (y cómo obtenerlos con instrumentos) y **pruebas físicas** paso a paso.

Después puedes hacer **preguntas de seguimiento** en el mismo chat. **Nueva** empieza otra conversación.

### 14.2 La IA puede pedir leer el auto (con tu permiso)

Si a la IA le falta un dato en vivo para decidir, **lo pide**, pero no se ejecuta nada sin tu autorización. Aparece este diálogo:

![Diálogo de autorización](img/11-ai-authorization.png)

- Cada lectura muestra el comando, qué es y **el motivo** que dio la IA.
- Marca las que autorizas y pulsa **Ejecutar las marcadas**. **No autorizar** no ejecuta nada ni envía nada.
- Los valores leídos se muestran en el chat y se envían a la IA como tu siguiente mensaje. La IA vuelve a responder con ellos:

  ![Resultados de las lecturas](img/12-copilot-results.png)

**Qué puede pedir:** datos en vivo, freeze frame, códigos, pruebas Mode 06, voltaje, información del vehículo y datos de un módulo concreto.

**Qué nunca se ejecuta**, aunque lo marques: borrar códigos, activar actuadores o rutinas, escribir en módulos, cambiar sesiones o reiniciar módulos, cambiar la configuración del adaptador y leer el VIN. Se muestran en rojo y no se pueden marcar:

![Comando bloqueado](img/14-ai-authorization-blocked.png)

Límites: 8 lecturas por solicitud y 3 rondas automáticas por pregunta.

### 14.3 Cómo leer al copiloto

- **OBDex** dice qué significa un código y qué suele causarlo **en general**; el copiloto ordena las hipótesis según **tus** datos medidos.
- **NHTSA** (recalls, quejas, boletines) son **pistas** sobre tu modelo, no la causa. El copiloto las cita por su número (por ejemplo, *TSB A18-025*) como «hipótesis a verificar» y te dice qué prueba la confirma o la descarta.
- Un recall o boletín sólo aplica si tu VIN está incluido: compruébalo en nhtsa.gov/recalls o con el concesionario.
- Si el copiloto dice que falta un dato decisivo, consíguelo antes de cambiar piezas.

### 14.4 Sin internet

Si no hay red, la consulta queda en la **cola offline** (aviso ámbar con su número). Cuando vuelva la conexión, pulsa **Sincronizar cola**. La consulta guarda su caso y sus fotos.

### 14.5 Fotos en el chat

Puedes mostrarle a la IA lo que ves: una bujía, una fuga, un conector, el tablero, la etiqueta del motor o la pantalla del multímetro.

- Pulsa **📎 Foto**, **arrastra** la imagen sobre el panel del copiloto o **pégala con Ctrl+V** en la caja de la pregunta.
- La foto aparece como miniatura arriba de la caja; viaja con tu próxima pregunta (si no escribes nada, la app pregunta «Revisa la foto…»). Clic derecho en la miniatura la quita.
- En el chat, cada mensaje muestra sus fotos; clic en una para verla grande.
- Se aceptan JPEG, PNG y WebP de hasta 25 MB. La app guarda una copia reducida (lado mayor de 1600 px) en la carpeta del caso y **le quita los datos EXIF**, incluida la ubicación GPS del teléfono.
- La IA debe relacionar lo que se ve con los datos OBD-II reales y decir si la foto está borrosa u oscura, en lugar de inventar.
- **Qué IA ve fotos:** Claude sí; Kimi K3 sí; DeepSeek sólo con un modelo Flash (`deepseek-flash`). Con `deepseek-v4-pro` aparece un aviso: la foto queda guardada en el caso y la IA responde sólo con los datos. Sin API key también puedes guardar fotos en el caso con **📎 Guardar foto en el caso…**.
- Para no gastar tokens, en cada pregunta se reenvían como imagen sólo las 6 fotos más recientes de la conversación.

### 14.6 Casos de taller: guardar y cambiar de carro

Cada auto que atiendes es un **caso**: agrupa sus sesiones grabadas, el chat con la IA y sus fotos, las notas del taller y un punto de control con sus códigos. El caso activo aparece en la barra superior (**Caso #N**).

- Al conectar un auto, la app abre su caso sola. Si conectas **otro** VIN, el caso anterior queda en pausa.
- **Volver al caso anterior.** Si el auto que conectas ya tiene un caso guardado (en pausa o, si no hay otro, resuelto), la app pregunta: **Volver al caso #N** recupera su chat, fotos, notas y sesiones; **Empezar un caso nuevo** deja el anterior guardado tal como estaba. Al guardar un caso con el auto conectado se guarda también su VIN, aunque lo hayas abierto antes de conectar, para reconocerlo la próxima vez.
- **Un auto, un caso.** Si empiezas un caso **nuevo** con la placa de un auto que ya tiene un caso abierto o en pausa, la app retoma ese caso en vez de crear otro. Si abriste un caso sin VIN y al conectar resulta ser un auto que ya tenía caso, los dos se **unen** (chat, fotos, sesiones y notas). Los casos **resueltos** no se reabren: si el auto vuelve, empieza un caso nuevo. Para unir dos casos que ya están duplicados: `vektor case merge <de> <en>`.
- **Caso #N ▾ → Guardar y cambiar carro…**:

![Guardar y cambiar carro](img/18-case-switch.png)

  1. Escribe la placa, el cliente, el motivo y las notas del caso actual (se guardan solos).
  2. Elige cómo dejarlo: **en pausa** o **resuelto**.
  3. Abre otro caso de la lista (busca por número, VIN, placa o cliente) o empieza uno **nuevo**.
  
  Al cambiar, la app detiene la lectura del vLinker y la grabación, guarda **todo** lo del auto en ese momento y deja la pantalla limpia: nada de un auto se mezcla con el otro. Ya puedes desconectar el adaptador. Se guarda:
  - un **snapshot nuevo** con las métricas de hasta los últimos 15 minutos, los códigos, la preparación (readiness), el freeze frame y los DIDs;
  - las **lecturas de las gráficas** como una sesión del caso (si estabas grabando, esa misma sesión), para verlas o analizarlas después en *Sesiones*;
  - los **códigos del motor** y los **de otros módulos** (último escaneo), el odómetro y la conversación con la IA.

  Al volver al caso, el chat muestra qué quedó guardado: códigos, códigos de módulos y la sesión con sus lecturas.
- Al volver a un caso, el chat aparece tal como estaba, con sus fotos, y puedes seguir preguntando.
- **Caso #N ▾ → Casos recientes** cambia en un clic. **Placa, cliente y notas del caso…** edita los datos sin cambiar.
- Al abrir la app sigue el caso que estaba activo.

---

## 15. Datos de referencia: OBDex y NHTSA

La app guarda localmente información pública para no depender de internet:

| Fuente | Qué es | De dónde sale |
|---|---|---|
| **OBDex** | Descripción, síntomas, causas y relaciones de 9.533 códigos genéricos, y fórmulas de los PIDs | `data/obdex/all.min.json` (incluido) |
| **Recalls NHTSA** | Campañas de seguridad de tu año/marca/modelo | API pública, guardada 7 días |
| **Quejas NHTSA** | Reportes de dueños (filtrados por relación con tus códigos) | API pública, guardada 7 días |
| **TSBs** | Boletines técnicos y comunicaciones del fabricante | `data/nhtsa/*.zip` (incluidos, 1995–2024, todas las marcas) |

Todo se carga solo la primera vez que conectas un auto. Para consultarlo desde la terminal:

```bash
.venv/bin/vektor obdex dtc P0171 P0300
```

```bash
.venv/bin/vektor nhtsa lookup --year 2016 --make hyundai --model elantra --dtc P0171
```

---

## 16. Línea de comandos

Todo lo de la app también se puede hacer desde la terminal. Algunos comandos útiles (agrega `--mock suv-v6-maf` para probar sin auto):

| Comando | Para qué |
|---|---|
| `vektor scan` | Identificar el auto y descubrir sus sensores |
| `vektor dtcs` | Leer códigos, readiness y freeze frame (`--clear` para borrar, con confirmación) |
| `vektor dtcs --modules` | Además, códigos de airbag, ABS, presión de llantas y demás módulos (`--full` prueba todas las direcciones; `--ms-can` también el MS-CAN) |
| `vektor ui --bench ~/.local/share/vektor-obd/bench/banco-….json` | Abrir la app con una grabación de banco en vez del adaptador (también sirve con `scan`, `dtcs`, `monitor`…) |
| `vektor dtcs --clear-module 7D2` | Escanea y borra los códigos de UN módulo, con confirmación, y lo vuelve a leer (`740@MS-CAN` para uno del MS-CAN) |
| `vektor monitors --alerts` | Pruebas Mode 06 con problemas |
| `vektor monitor --mode driving` | Grabar una sesión |
| `vektor sessions` | Listar sesiones |
| `vektor sessions --delete 3 5-7` | Borrar sesiones (pide confirmación) |
| `vektor analyze --session last` | Diagnóstico de IA de la última sesión |
| `vektor chat --session last --obd` | Conversar con la IA; con `--obd` puede pedir lecturas (te pregunta cada una) |
| `vektor chat --image foto.jpg "¿Está bien esta bujía?"` | Preguntar con una foto en el chat del caso activo (repite `--image` para varias) |
| `vektor case list` · `case switch 12` · `case switch ABC123` | Casos de taller: listar, y guardar el activo y abrir otro (por número, VIN, placa o cliente) |
| `vektor case save --resuelto` · `case new --placa ABC123` · `case show` · `case photo foto.jpg` | Guardar el caso activo, empezar uno nuevo, verlo con su chat, guardarle una foto |
| `vektor compare 3 5 --analyze` | Comparar la sesión 3 (antes) con la 5 (después); `--analyze` pide la opinión de la IA |
| `vektor obdex dtc P0420` | Ficha de un código |
| `vektor nhtsa lookup --year … --make … --model …` | Recalls, quejas y boletines |
| `vektor export 5 -o sesion5.csv` | Exportar una sesión a CSV, JSON o Markdown |
| `vektor config` | Proveedor de IA y API keys |
| `vektor report -o reporte.pdf` | Reporte PDF para el taller con lo guardado (`--anonymize` oculta parte del VIN, `--km` el odómetro) |
| `vektor maintenance` | Qué servicio toca y cuándo (`--done aceite --km 85200`, `--set aceite --every-km 10000 --every-months 12`) |
| `vektor battery` | Prueba guiada de batería y alternador |
| `vektor fuel` | km/L por viaje grabado y tendencia |
| `vektor history` | Seguimiento: códigos nuevos, los que volvieron y monitores que no terminan |

Cualquier comando acepta `--help`, por ejemplo `vektor chat --help`. En todos, `vektor` es `.venv/bin/vektor` desde la carpeta del proyecto.

---

## 17. Privacidad: qué sale a internet

| Destino | Qué se envía | Cuándo |
|---|---|---|
| vPIC (NHTSA) | El VIN | Para decodificar un auto nuevo y para la ficha técnica de «Mi auto» (cada 90 días o con «Actualizar») |
| Recalls y quejas (NHTSA) | Año, marca y modelo (**nunca el VIN**) | La primera vez por modelo y luego cada 7 días |
| Proveedor de IA | El snapshot: datos medidos, códigos y VIN **anonimizado** | Sólo cuando pides un análisis o haces una pregunta |
| Proveedor de IA | Las fotos que adjuntas (sin EXIF ni GPS) | Sólo con la pregunta que las lleva, y sólo si ese modelo ve imágenes |

- Las API keys viven en el llavero del sistema.
- Las rutas `~/.local/share/vektor-obd/` de esta sección son las de Linux. En Windows es `%LOCALAPPDATA%\vektor-obd\` y en macOS, `~/Library/Application Support/vektor-obd/`.
- Con `--offline` (o **No consultar NHTSA**) no se consulta NHTSA.
- **Sin internet la app funciona igual** con el auto y con todo lo guardado. Sólo pausan lo que sí necesita red: los **análisis con IA** (enviar, chips, «Snapshot + IA» y los botones «Analizar… con IA»), actualizar desde NHTSA, recalls NHTSA, descargar perfiles de OBDb, probar API keys y sincronizar la cola del copiloto. Esos botones se ven desactivados (borde punteado) y, si los pulsas, avisan «Conexión a internet requerida». La barra de estado muestra **● Sin internet**; lo que escribiste en el chat se queda en la caja. Al volver la red todo se habilita solo (se revisa cada 2 s) y la ficha de NHTSA y el perfil de OBDb se reanudan. Si una pregunta ya enviada se queda sin red a mitad de camino, va a la cola y se envía con **Sincronizar** (nunca sola, para que decidas cuándo gastar tokens). La IA simulada (`--mock-ai`) no se bloquea. La app lo sabe por el sistema operativo (en Ubuntu, NetworkManager), sin hacer ninguna petición.
- La base de datos (sesiones, notas, conversaciones, casos) está en `~/.local/share/vektor-obd/vektor.db` y las fotos de los casos en `~/.local/share/vektor-obd/cases_media/`; no se suben a ningún lado.
- Las **grabaciones del modo banco** (`~/.local/share/vektor-obd/bench/`) tienen el VIN y los códigos del auto; tampoco se suben.
- Al descargar un perfil de OBDb, la app pregunta a la API de GitHub el último commit y el checksum del archivo. No se envía nada del auto: sólo el nombre del repositorio (por ejemplo `Hyundai-Elantra`).

---

## 18. Solución de problemas

| Problema | Qué hacer |
|---|---|
| `.venv/bin/vektor: No such file or directory` | No estás en la carpeta del proyecto: `cd "/home/adavid/Desktop/Vektor OBD/vektor-obd"`, o usa la ruta completa entre comillas |
| No aparece el puerto | Revisa el grupo `dialout` y `brltty` ([sección 1](#1-antes-de-empezar)); prueba **Detectar** en Configuración o `vektor ports` |
| «UNABLE TO CONNECT» | Pon el contacto en ON; revisa que el adaptador esté bien insertado |
| Tengo el testigo de airbag / ABS / llantas y «Códigos de falla» está vacío | Normal: esa lista es sólo motor. Usa **Otros módulos…** o *Módulos / DIDs* → **Escanear módulos** ([sección 8.1](#81-códigos-de-todos-los-módulos-testigos-de-airbag-abs-llantas)) |
| «Módulos / DIDs» no muestra datos | La tabla de DIDs necesita un perfil para tu modelo; los testigos no lo necesitan ([sección 8](#8-módulos--dids)) |
| Un sensor sale `N/A` | Tu auto no lo reporta por OBD-II; el copiloto lo considera y propone cómo medirlo |
| El copiloto está desactivado | Falta la API key del proveedor elegido: **Ir a Configuración** |
| «sin saldo / cuota» en la IA | La cuenta del proveedor no tiene créditos; cambia de proveedor o recarga |
| Las lecturas de la IA dicen «adaptador no conectado» | Conecta el vLinker y vuelve a preguntar |
| Los trims «no son representativos» | Graba con el motor caliente (> 80 °C) y al menos un par de minutos |
| Monitores «Incomplete» después de borrar códigos | Es normal: completa un ciclo de manejo (ciudad y carretera) |
