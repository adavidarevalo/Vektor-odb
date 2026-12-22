# Vektor OBD for Android

Native Kotlin app (no Compose or AndroidX: only the Android framework and kotlinx-coroutines).
It works offline and is read-only, except for the "Clear codes" button, which asks for confirmation first.

## What it does

- **Connection**: vLinker FS USB through a **USB OTG** cable or adapter, or the simulator (a V6 SUV with a vacuum leak
  and an I4 sedan). Shows the adapter, protocol, battery voltage, VIN and supported PIDs.
- **Live**: RPM, speed, coolant temperature, battery, load, MAF and total fuel trim per bank (STFT + LTFT), a chart of
  the last 60 s with guides at ±10 %, and the same fuel trim pattern classifier as the desktop app (vacuum leak, fuel
  delivery, lean or rich overall).
- **Codes**: stored (mode 03), pending (07) and permanent (0A) codes, the check engine light, emission monitors, and
  clearing (mode 04) behind a warning.
- English, Spanish and Portuguese, following the phone's language.

The ELM327 protocol, the ISO-TP parser, the decoders and the simulator are a port of `src/obd/`, in
`app/src/main/java/io/github/adavidarevalo/vektorobd/obd/`.

## Build

Needs the Android SDK (platform 35) and JDK 17:

```bash
cd android
echo "sdk.dir=$HOME/Android/Sdk" > local.properties
export JAVA_HOME=/usr/lib/jvm/java-17-openjdk-amd64
./gradlew assembleDebug testDebugUnitTest
```

The APK is written to `app/build/outputs/apk/debug/app-debug.apk`. Install it with `adb install -r` and that file.

Code descriptions (optional): `python3 android/tools/make_dtc_asset.py` writes `app/src/main/assets/dtc_titles.tsv`
(9,533 English titles from OBDex, CC0) from `data/obdex/all.min.json`. It is not versioned; without it the app only
has its short built-in table.

## Limitations of this first version

- **USB is untested on real hardware.** It supports FTDI (FT232R/FT230X), Silicon Labs CP210x and CDC-ACM chips at
  115200 baud. CH340 and PL2303 are not supported yet. The phone needs USB host (OTG) support.
- Tested only on the Android 13 emulator, with the simulator.
- No AI copilot, session recording, module scan (airbag, ABS, TPMS) or console: those stay in the desktop app.
- Debug APK, not signed for a store.
