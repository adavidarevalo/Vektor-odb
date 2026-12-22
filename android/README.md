# Vektor OBD para Android

App nativa en Kotlin (sin Compose ni AndroidX: sólo el framework de Android y kotlinx-coroutines).
Funciona sin internet y es de sólo lectura, salvo el botón "Borrar códigos", que pide confirmación.

## Qué hace

- **Conexión**: vLinker FS USB por cable/adaptador **USB OTG**, o el simulador (SUV V6 con fuga de vacío y sedán I4).
  Muestra adaptador, protocolo, voltaje de batería, VIN y PIDs soportados.
- **En vivo**: RPM, velocidad, temperatura, batería, carga, MAF y trim total por banco (STFT + LTFT),
  gráfica de los últimos 60 s con guías en ±10 % y el mismo clasificador de patrón de fuel trims que el escritorio
  (fuga de vacío, entrega de combustible, pobre/rica general).
- **Códigos**: guardados (03), pendientes (07) y permanentes (0A), luz MIL, monitores de emisión, y borrado (04)
  con advertencia.
- Español, inglés y portugués (según el idioma del teléfono).

El protocolo ELM327, el parser ISO-TP, los decodificadores y el simulador son un port de `src/obd/` en
`app/src/main/java/io/github/adavidarevalo/vektorobd/obd/`.

## Compilar

Requiere el SDK de Android (plataforma 35) y JDK 17:

```bash
cd android
echo "sdk.dir=$HOME/Android/Sdk" > local.properties
export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64
./gradlew assembleDebug testDebugUnitTest
```

El APK queda en `app/build/outputs/apk/debug/app-debug.apk`. Para instalarlo: `adb install -r` ese archivo.

Descripciones de códigos (opcional): `python3 android/tools/make_dtc_asset.py` genera
`app/src/main/assets/dtc_titles.tsv` (9.533 títulos en inglés de OBDex, CC0) desde `data/obdex/all.min.json`.
No se versiona; sin él la app usa sólo su tabla corta en español.

## Limitaciones de esta primera versión

- **USB sin probar en hardware real.** Soporta los chips FTDI (FT232R/FT230X), Silicon Labs CP210x y CDC-ACM a
  115200 baudios. CH340 y PL2303 todavía no. El teléfono debe tener USB host (OTG).
- Probada en el emulador Android 13 sólo con el simulador.
- Sin copiloto de IA, sin grabación de sesiones, sin escaneo de módulos (airbag, ABS, TPMS) ni consola:
  eso sigue en la app de escritorio.
- APK de depuración sin firmar para tienda.
