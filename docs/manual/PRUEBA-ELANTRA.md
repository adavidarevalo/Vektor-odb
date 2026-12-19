# Lista de prueba con el Hyundai Elantra 2016

Recorre la app completa con tu auto real. Marca cada casilla (`[x]`) y anota en **Notas** lo que veas raro: el valor, el mensaje exacto o una captura. Al final hay una tabla para resumir.

**Tiempo aproximado:** 45–60 min (unos 15 manejando).
**Ten a mano:** el vLinker FS, la laptop cargada, un manómetro de llantas y, para la parte de manejo, **un acompañante** que use la laptop.

> **Seguridad:** no toques la laptop mientras manejas. No borres códigos del airbag ni desconectes conectores amarillos. Haz la prueba al aire libre (el motor encendido en un garaje cerrado es peligroso).

---

## 0. Antes de salir (en casa, sin auto)

- [ ] Abre una terminal en la carpeta del proyecto:
  ```bash
  cd "/home/adavid/Desktop/Vektor OBD/vektor-obd"
  ```
- [ ] Tu usuario está en el grupo `dialout`: `groups` muestra `dialout`.
- [ ] La app abre con el simulador sin errores: `.venv/bin/vektor ui --mock sedan-i4-map --mock-ai`. Ciérrala después.
- [ ] (Opcional) Configuración → Copiloto IA: si tienes key de **DeepSeek** o **Kimi**, guárdala y pulsa **Probar**. La key de Claude que tienes no tiene créditos.

Notas:

---

## 1. Conexión

Motor **apagado**, contacto en **ON** (tablero encendido).

- [ ] Conecta el vLinker al puerto OBD (debajo del volante, a la izquierda) y a la laptop. El LED del vLinker enciende.
- [ ] `.venv/bin/vektor ports` muestra el puerto (`/dev/ttyUSB0` o similar).
- [ ] Abre la app: `.venv/bin/vektor ui`. Se conecta sola, o en Configuración pulsa **Detectar** y luego **Conectar**.
- [ ] La barra superior muestra el punto verde y el protocolo **ISO 15765-4 (CAN 11/500)**.
- [ ] El vehículo aparece como **2016 HYUNDAI Elantra** y el VIN coincide con el de tu tarjeta de circulación o el parabrisas.
- [ ] La primera vez, la barra de estado de abajo muestra la **precarga** (OBDex, recalls, quejas, TSBs de Hyundai) y termina con un resumen.
- [ ] **Odómetro**: si dice `Estimated` o `N/A`, pulsa **✎ Editar**, escribe el kilometraje del tablero y guarda. Debe mostrar ese valor.

Notas:

---

## 2. Parked: datos con el motor apagado

- [ ] **Voltaje**: entre **12.2 y 12.8 V**. Menos de 12.2 = batería baja (anótalo).
- [ ] **Refrigerante**: parecido a la temperatura ambiente si el motor está frío.
- [ ] RPM en 0. Lo que el auto no tenga sale `N/A`, sin errores.
- [ ] **Códigos de falla**: anota los que aparezcan (o «ninguno»). ¿El badge de MIL coincide con el tablero (check engine encendido/apagado)?
- [ ] **Monitores de emisión**: anota cuáles están **Ready** e **Incomplete**.
- [ ] Pulsa **Releer**: vuelve a leer sin errores.

Notas:

---

## 3. Testigos de airbag y presión de llantas (lo más importante)

Contacto en **ON**. Antes de empezar, confirma en el tablero que los dos testigos están encendidos.

- [ ] En Parked pulsa **Otros módulos…**. Se abre *Módulos / DIDs* y empieza el escaneo (10–20 s).
- [ ] Anota cuántos módulos respondieron y sus direcciones (7E0, 7D1, 7D2, 7A0…).
- [ ] **Airbag**: ¿aparece un código con **Testigo: encendido** en un módulo (probablemente 7D2 «Airbag (SRS)»)? Anota código, estado y descripción.
- [ ] **Presión de llantas**: ¿aparece algún código C1xxx o similar?
- [ ] Si falta alguno de los dos, pulsa **Escaneo completo** (1–2 min) y anota si aparece.
- [ ] Mide las 4 llantas **en frío** con el manómetro y anota la presión. Compárala con la etiqueta de la puerta del conductor.
- [ ] Si una llanta está baja y no había código TPMS: ínflala, maneja 10 min y anota si el testigo se apagó.
- [ ] En terminal, `.venv/bin/vektor dtcs --modules` muestra los mismos códigos que la app.
- [ ] Busca cada código del fabricante como «Hyundai Elantra 2016 + código» y anota qué significa.

| Testigo | ¿Código encontrado? | Módulo / dirección | Código | Estado |
|---|---|---|---|---|
| Airbag | | | | |
| Presión de llantas | | | | |

Notas:

---

## 4. Parked: motor en ralentí

Enciende el motor y espera a que se caliente (unos 10 min, la aguja de temperatura al centro).

- [ ] **Voltaje**: sube a **13.5–14.8 V** («Alternador cargando»).
- [ ] **Refrigerante**: llega a **85–105 °C** con el motor caliente.
- [ ] **RPM**: en caliente, alrededor de **650–800**, estable.
- [ ] **Fuel trims** (Total B1): dentro de **±10 %**. Anota STFT y LTFT. El Elantra tiene un solo banco, así que B2 debe salir `N/A`.
- [ ] Las gráficas en vivo se mueven y no se congelan.
- [ ] Prende el A/C y mira que las RPM y la carga cambien un poco.
- [ ] **Monitor CAN**: inicia una captura de 10 s. Anota las tramas, la tasa y si aparece **BUFFER FULL**. Al terminar, confirma que la telemetría sigue funcionando.

Notas:

---

## 5. Automonitoreo (Mode 06)

- [ ] **Automonitoreo** → **Leer pruebas**: aparecen resultados (catalizador, sensores de oxígeno, EVAP, fallas de encendido…).
- [ ] Anota las pruebas en **Falla** o **Cerca del límite**.
- [ ] Repite la lectura al final del día: el **historial** de una prueba muestra dos lecturas.

Notas:

---

## 6. Driving: grabar un recorrido corto (con acompañante)

- [ ] Pulsa **Driving / Blackbox Recorder** y luego **● Grabar**. Aparece la banda roja **REC**.
- [ ] Maneja 10–15 min: ciudad, una aceleración fuerte (en lugar seguro), una subida si hay, y un rato en ralentí con A/C.
- [ ] El acompañante pone marcas con los chips: *subida con carga*, *ralentí con A/C*, etc.
- [ ] Las lecturas grandes (RPM, velocidad, refrigerante) cambian al ritmo del auto. La velocidad coincide con el velocímetro (±3 km/h).
- [ ] ¿Salió alguna **alerta**? Anota cuál y si tenía sentido.
- [ ] **Detener grabación**. La barra de estado confirma que se guardó la sesión.

Notas:

---

## 7. Sesiones, comparar y borrar

- [ ] **Sesiones**: aparece la sesión del recorrido con su duración y sus muestras.
- [ ] Al abrirla se ven las gráficas y las **marcas** como líneas ámbar. Doble clic en una marca salta a ese momento.
- [ ] **▶ Reproducir** a 16× avanza el cursor y la tabla de valores cambia.
- [ ] Graba otra sesión corta en Parked (2–3 min, motor caliente).
- [ ] **Comparar**: baseline = la de Parked, prueba = la nueva. Pulsa **Comparar**: aparece un veredicto (lo más probable es «no concluyente» por los modos distintos; lo que se valida es que funcione).
- [ ] **Exportar CSV** de una sesión: el archivo se abre y tiene datos.
- [ ] **Eliminar**: borra una sesión de prueba (no la del recorrido). Pide confirmación, desaparece de la lista y ya no sale en Comparar.
- [ ] Intenta borrar una sesión mientras grabas: la app lo impide.

Notas:

---

## 8. Conocimiento y NHTSA

- [ ] **Conocimiento**: crea una nota de tipo medición, por ejemplo «Presión llanta delantera izquierda = 30 psi». Se guarda y aparece en la lista.
- [ ] **Recalls NHTSA**: aparecen los 2 recalls (airbag inflator 26V307000 y trunk latch 24V146000).
- [ ] **Buscar** «airbag»: encuentra la nota o el recall.
- [ ] En terminal:
  ```bash
  .venv/bin/vektor nhtsa lookup --year 2016 --make hyundai --model elantra
  ```
  Muestra recalls, quejas y TSBs sin texto raro (mojibake).

> El recall de airbag 26V307000 podría estar relacionado con tu testigo. Pregunta en el concesionario con tu VIN si tu auto está incluido.

Notas:

---

## 9. Copiloto de IA

Si no tienes key con créditos, haz esta sección con `--mock-ai`: valida el flujo, no el diagnóstico.

- [ ] Con el motor caliente, pulsa **⚡ Capture Snapshot & Ask AI**. El snapshot muestra «2016 HYUNDAI Elantra», el VIN con los últimos 6 dígitos ocultos y tus códigos.
- [ ] Llega una **tarjeta de diagnóstico** con causas, evidencia y pruebas físicas.
- [ ] Si escaneaste los módulos, la respuesta **menciona los códigos de airbag/TPMS** (el último escaneo va en el snapshot).
- [ ] Pregunta algo de seguimiento, por ejemplo «¿por qué está encendido el testigo de airbag?».
- [ ] Si la IA pide leer el auto, aparece el **diálogo de autorización**. Autoriza una lectura: los valores aparecen en el chat.
- [ ] Desconecta el WiFi y haz una pregunta: queda en la **cola offline**. Reconecta y pulsa **Sincronizar cola**.

Notas:

---

## 10. Desconexión y fallas

- [ ] **Desconectar**: la app vuelve a «sin conexión» sin errores.
- [ ] Vuelve a conectar: el auto ya no repite la precarga (es rápido).
- [ ] Mientras grabas en Parked, desenchufa el USB: la sesión se cierra sola con motivo `usb_disconnected` y no se pierde.
- [ ] Apaga el motor durante una grabación: la sesión se cierra con motivo `engine_off`, o sigue en Parked con el contacto en ON. Anota qué pasó.
- [ ] Cierra la app y ábrela de nuevo: las sesiones y notas siguen ahí.

Notas:

---

## Resumen para reportar

Copia esta tabla con tus resultados y pégala en el chat; con eso puedo corregir lo que falle.

| Sección | ✅ / ❌ | Qué pasó (si falló) |
|---|---|---|
| 1. Conexión | | |
| 2. Parked motor apagado | | |
| 3. Airbag / TPMS | | |
| 4. Ralentí y CAN | | |
| 5. Mode 06 | | |
| 6. Grabación en marcha | | |
| 7. Sesiones / comparar / borrar | | |
| 8. Conocimiento / NHTSA | | |
| 9. Copiloto IA | | |
| 10. Desconexión | | |

Si algo falla, incluye también:
- El mensaje exacto o una captura (Impr Pant).
- El log de la terminal donde abriste la app (las últimas ~30 líneas).
- Si es un dato raro: el valor de la app y el del tablero.
