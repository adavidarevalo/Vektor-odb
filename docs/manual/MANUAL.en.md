# Vektor OBD user manual

**Language:** [Español](MANUAL.md) · English · [Português](MANUAL.pt.md)

Vektor OBD turns a **vLinker FS** adapter and your Ubuntu computer into a diagnostic scanner with live charts, a driving "black box" and an AI copilot that reasons with the data measured on your car.

The screenshots in this manual were taken with the included **simulator** and the simulated AI (`--mock-ai`), so you can reproduce everything without a car. The simulated AI always answers in Spanish; the real copilot answers in the language you choose in Settings.

> **Testing with your own car?** The step-by-step checklist is in Spanish: [PRUEBA-ELANTRA.md](PRUEBA-ELANTRA.md).

---

## Contents

1. [Before you start](#1-before-you-start)
2. [Opening the app](#2-opening-the-app)
3. [The main screen](#3-the-main-screen)
4. [Parked diagnostics](#4-parked-diagnostics)
5. [Driving / black box](#5-driving--black-box)
6. [Recorded sessions](#6-recorded-sessions)
7. [Before and after comparison](#7-before-and-after-comparison)
8. [Modules / DIDs](#8-modules--dids)
9. [CAN monitor](#9-can-monitor)
10. [Vehicle knowledge](#10-vehicle-knowledge)
11. [Self-tests (Mode 06)](#11-self-tests-mode-06)
12. [My car: maintenance, battery, fuel economy and report](#12-my-car-maintenance-battery-fuel-economy-and-report)
13. [Settings](#13-settings)
14. [AI copilot](#14-ai-copilot)
15. [Reference data: OBDex and NHTSA](#15-reference-data-obdex-and-nhtsa)
16. [Command line](#16-command-line)
17. [Privacy: what goes to the internet](#17-privacy-what-goes-to-the-internet)
18. [Troubleshooting](#18-troubleshooting)

---

## 1. Before you start

**What you need**

- A **vLinker FS** adapter (USB) plugged into the car's OBD-II port (under the steering wheel).
- Ubuntu with the app installed in `vektor-obd/.venv` (see the project README).
- Optional: a Claude, DeepSeek or Kimi API key for the AI copilot. Without a key, everything else works.

**USB port permissions (once)**

```bash
sudo usermod -aG dialout $USER
```

Log out and back in. If `/dev/ttyUSB0` appears and disappears, the braille reader service is grabbing it:

```bash
sudo systemctl mask brltty-udev.service
```

**With the car**

1. Plug the vLinker FS into the OBD-II port and into the computer.
2. Turn the ignition **ON** or start the engine. Many readings (trims, Mode 06) only make sense with the engine running and warm.

---

## 2. Opening the app

**If you installed the .deb package** (downloaded from the web): double-click `vektor-obd_<version>_amd64.deb` and click **Install** in the App Center (or in a terminal: `sudo apt install ./vektor-obd_<version>_amd64.deb`). Then open **Vektor OBD** from the applications menu. In a terminal, `vektor` takes the same commands shown below without the `.venv/bin/` prefix (for example `vektor ui --mock suv-v6-maf --mock-ai`). To use the vLinker, your user must be in the `dialout` group (see [section 1](#1-before-you-start)). To uninstall: `sudo apt remove vektor-obd`; your sessions, cases and notes are kept.

**On Windows:** run `vektor-obd-<version>-windows-x64-setup.exe`. If "Windows protected your PC" appears, click **More info → Run anyway** (the installer has no digital signature). It does not need administrator rights. Open **Vektor OBD** from the Start menu. The vLinker shows up as a `COM` port (for example `COM3`); if it is missing from Device Manager, install the driver for its USB-serial chip.

**On macOS (Apple Silicon):** open `vektor-obd-<version>-macos-arm64.dmg` and drag **Vektor OBD** to **Applications**. The first time, macOS blocks it because it has no Apple signature: go to **System Settings → Privacy & Security** and click **Open Anyway**. The vLinker shows up as `/dev/cu.usbserial-…`.

**If you work from the source code:**

Run every command from the project folder. The path has a space, so it goes in quotes:

```bash
cd "/home/adavid/Desktop/Vektor OBD/vektor-obd"
```

| To… | Command |
|---|---|
| Use the real car | `.venv/bin/vektor ui` |
| Force a port | `.venv/bin/vektor ui --port /dev/ttyUSB0` |
| Try without a car (simulator) | `.venv/bin/vektor ui --mock suv-v6-maf` |
| Try without a car or spending AI credits | `.venv/bin/vektor ui --mock suv-v6-maf --mock-ai` |
| Work offline | add `--offline` |
| Open it in English once | `VEKTOR_LANG=en .venv/bin/vektor ui` |

To get an icon in the Ubuntu applications menu:

```bash
.venv/bin/vektor desktop
```

Without `--port`, the app finds the adapter by itself: `/dev/vlinker`, then `/dev/ttyUSB*` and `/dev/ttyACM*`.

**The first time you connect a car**, the app reads the VIN and, in the background, downloads and stores the reference data for that model: the full code database, recalls, complaints and technical bulletins (see [section 15](#15-reference-data-obdex-and-nhtsa)). It takes about 30–50 seconds and you can keep using the app meanwhile; the progress shows in the status bar at the bottom.

---

## 3. The main screen

![Main screen in Parked mode](img/en/01-parked.png)

**Top bar** (left to right)

- **Adapter status**: green dot = connected; below it, the port and the protocol.
- **Vehicle**: year, make, model, engine and VIN.
- **Odometer**: `01 A6 · ECU` if the car's computer reports it directly, `Estimated` if it is calculated. **✎ Edit** lets you correct it with the dashboard reading.
- **Parked / Diagnostics ↔ Driving / Blackbox Recorder**: switches the sampling mode.
- **Connect / Disconnect**.
- **⚡ Capture Snapshot & Ask AI**: freezes the last 60 s of data and hands them to the copilot.

**Left menu**: the app views. Keyboard shortcuts **Ctrl+1 … Ctrl+9** and **Ctrl+0** (Settings).

**Right sidebar**: the AI copilot ([section 14](#14-ai-copilot)). Hide it with the panel's **✕**, the **◨ Copilot** button in the header or **Ctrl+Shift+A**; it opens by itself when you ask for an analysis. The app remembers if you left it hidden.

**Status bar (bottom)**: app messages (connection, recording, data preloading) and the database in use.

---

## 4. Parked diagnostics

This is the view for checking the car stopped or idling (**Ctrl+1**).

**Gauges (top)**: voltage, coolant temperature, **Total fuel trim** per bank (short + long term) and RPM/load. Colors warn you: green normal, amber attention, red out of range. Whatever your car does not have shows as `N/A`.

**Live telemetry**: by default, separate charts for fuel trims (guides at ±10 %), RPM, temperatures and voltage. Press **📈 Signals…** to choose what to plot:

- Tick the sensors you want to see: **oxygen sensors** (B1S1, B1S2…), MAF, MAP, ignition timing, load, throttle, temperatures, fuel level and any other PID your car reports, plus the profile DIDs already being read.
- Use the search box (for example `O2`, `MAF` or `010C`) or the shortcuts **Defaults**, **O2 sensors and trims** and **None**. Up to 16 signals at once.
- Each quantity gets its own scale. The oxygen sensors share a 0 to 1.1 V panel with a guide at 0.45 V: a healthy upstream sensor switches quickly between ~0.1 and ~0.9 V; the downstream one (S2) should stay steadier.
- With no car connected every PID is listed; the ones your car lacks show as `N/A`.
- Your choice is saved and used the next time you open the app.

**Trouble codes (DTCs)**

- Each code shows its status: **Active** (confirmed), **Pending** or **Permanent**, and the **Active MIL** badge if the *check engine* light is on.
- The description comes from the local OBDex database. Hover over a code to see its severity and most common causes.
- **⟷** marks codes related to each other. Above the table you will see groups like *«Group 1: P0171, P0174 are linked: probably the same problem»*. Deal first with the one marked as the possible root cause.
- **⚠ Manufacturer codes** (for example P1xxx, B1xxx, U1xxx): their meaning depends on make, year and module. Confirm it with the service manual.
- **This list is engine and emissions only** (OBD-II). If the **airbag**, **ABS** or **tire pressure** light is on, press **Other modules…**: it opens *Modules / DIDs* and scans those modules ([section 8](#8-modules--dids)).
- **Read again** re-reads the codes. **Clear codes** turns off the light and resets the emission monitors; it asks for confirmation. Clear them only after repairing: clearing earlier hides the evidence and the car will not pass an inspection until it completes a drive cycle.
- **📄 PDF report** creates the report for the mechanic ([section 12](#12-my-car-maintenance-battery-fuel-economy-and-report)).

**Freeze frame**: the engine conditions at the moment the code was stored (load, temperature, trims, RPM, speed). **Explain with AI** sends it to the copilot.

**Emission monitors**: **Ready**, **Incomplete** or **N/A** for catalyst, EVAP, oxygen sensors, etc.

**● Record to SQLite** saves everything you see as a session, to review it later in **Sessions**.

---

## 5. Driving / black box

![Driving mode with recording on](img/en/02-driving.png)

Press **Driving / Blackbox Recorder** at the top (or **Ctrl+2**). Sampling gets faster (every 0.25 s) and the screen shows six large readings you can read at a glance: RPM, speed, coolant, load, total fuel trim and voltage.

- **● Start recording** begins saving. The red **REC** band shows the session, duration and samples. **Stop recording** closes it.
- **⚑ Drop Marker** saves a time-stamped mark at that instant. Use the chips (*uphill under load*, *idle with A/C*, *hesitation when accelerating*, *noise / vibration*) or type your own note. The marks show up later in the session.
- **Alerts**: high coolant, voltage out of range with the engine running or a new code. They appear as a short band with a beep; they never open windows that distract you.
- If the USB is disconnected or the engine is turned off, the session closes by itself and is saved with the reason.

> **Safety:** do not handle the computer while driving. Ask a passenger to mark the events, or review them afterwards.

---

## 6. Recorded sessions

![Sessions view](img/en/03-sessions.png)

**Ctrl+3**. On the left, the list of recorded sessions. When you choose one:

- You see the charts for the whole session, with the marks as amber lines.
- **▶ Play** at 1×, 4×, 16× or 60×, or drag the cursor: the table on the right shows each sensor's value at that instant. Double-click a mark to jump to that moment.
- **Compare with** overlays another session as a dotted line.
- **Export JSON snapshot** saves the session summary.
- **⚡ Analyze session with AI** sends the whole session to the copilot.

**Deleting sessions**: select one or several (Ctrl+click or Shift+click) and press **Delete** or the **Delete** key. It asks for confirmation and removes the samples, markers and module readings of those sessions; it cannot be undone. AI conversations and logged codes are kept. The session being recorded cannot be deleted until it is stopped.

---

## 7. Before and after comparison

![Session comparison](img/en/04-compare.png)

**Ctrl+4**. Use it to check whether a repair worked.

1. Choose the **Baseline (before)** session and the **Test (after)** session.
2. Type what you repaired (for example, *«replaced the PCV hose»*).
3. Press **Compare**.

The **verdict** says whether it improved, got worse or is **inconclusive**, and why: for example, if the sessions are too short, the engine did not reach temperature or they were recorded in different modes. The **metrics** table compares trims, temperatures, voltages and codes (the ones resolved and the ones that persist).

**⚡ Validate repair with AI** asks the copilot for an opinion with both sessions. You can also export to Markdown, CSV or JSON.

> For a valid comparison, record both sessions under similar conditions: same mode, warm engine and at least a couple of minutes.

---

## 8. Modules / DIDs

**Ctrl+5**. This view has two parts that do different things.

### 8.1 Codes from every module (airbag, ABS, tire lights…)

![Module scan](img/en/15-module-scan.png)

A modern car has many computers ("modules"): engine, transmission, airbag (SRS), brakes (ABS/ESC), tire pressure (TPMS), body (BCM), instrument cluster… Standard OBD-II, which is what *Parked* shows, **only talks to the engine and transmission**. That is why an airbag or tire light does not show up there: its code is stored in its own module.

1. Ignition **ON** (or engine running) and the vLinker connected.
2. Press **Scan modules** (or **Other modules…** in Parked). It takes about 10–20 seconds.
3. If the module of the warning light does not show up, use **Full scan** (1–2 minutes; it tries every address).

The table shows first what turns on warning lights:

| Column | What it means |
|---|---|
| **Module** | Likely name for the make (or «Module 7D2» if unknown) and the language it speaks: UDS or KWP |
| **CAN address** | Where it answered on the CAN bus («· MS-CAN» if it was on the medium-speed bus) |
| **Code** | B = body (airbag is here), C = chassis (ABS, TPMS, steering), U = communication between modules, P = engine. `-13` at the end is the failure type the module reports |
| **Status** | **Active** (fault present now), **Stored** (confirmed), **Pending**, **History** (it happened and is gone) |
| **Light** | **on** if that module is asking to turn on its light |

- **The scan only reads.** Clearing is a separate action, one module at a time and with confirmation (see below).
- **B1xxx, C1xxx, U1xxx** codes are manufacturer codes. For **Hyundai/Kia** the app includes the meaning of the ones that have a public source (Hyundai bulletins and NHTSA documents): B1620, B1650, B1346, B1347 and C1312–C1315/C1334. When sources disagree, it says so; «indicative» means you should confirm it in the service manual. For the rest, the app does not make up a meaning: look it up with your make and year. You can add your own in `~/.config/vektor-obd/brand_dtcs.json`, for example `{"HYUNDAI": {"B1234": "…"}}`.
- **Hyundai/Kia**: if a module does not return codes even in the extended session, the app also tries the KWP2000 standard session (`10 81`, read-only), used by several body modules of those makes.
- **Tire pressure light with no code**: it is almost always **real low pressure** (or a big temperature change). Check all four tires cold with a gauge and inflate them to the pressure on the driver's door label; the light goes off after driving a few minutes.
- **Airbag light**: it always leaves a code in the SRS module. Do not disconnect yellow connectors or the steering wheel with the battery connected.
- **NOT READ** (in yellow): the module answered, but did not return its codes even in the extended session (`10 03`, which only enables reads). It does **not** mean «no faults». If a warning light is on and its module shows like this, you need a scanner with the make's protocol (for Hyundai/Kia, a GDS-compatible one).
- If a module says «no codes», the app also asks for the full list of codes with their status (`19 0A`) so none is missed.
- **Warning lights on**: check the ones you see on the dashboard and press **⚡ Analyze with AI**; the copilot links each light with its module and warns you if that module could not be read.
- **Copy technical detail** copies what each module was asked and what it answered. Each scan is also saved in `~/.local/share/vektor-obd/module-scans/` (the last 30).
- The latest scan is also sent to the **AI copilot** when you ask for an analysis.
- **Include MS-CAN**: also scans the medium-speed bus (connector pins 3 and 11), where Ford, Lincoln and Mazda put body, doors and the instrument cluster. It comes checked for those makes. If the adapter does not accept that bus, the scan says so and goes on with the normal one. On Hyundai/Kia the normal bus is almost always enough.

**Topology.** The **Topology** tab draws the network with the modules that answered, grouped by bus:

![Network topology](img/en/17-topology.png)

- **Green**: answered and has no codes.
- **Red**: has active codes or codes that turn on a warning light. **Amber**: only stored, pending or history codes. The number is how many codes it has.
- **Dashed gray**: answered but did not return its codes («NOT READ»), or a known module of your make that did not answer.

It is the logical network (who answered and on which bus), not the car's actual wiring.

**Clearing the codes of a module.** Select the module in the table or the topology and press **Clear codes…**. **Re-read module** reads only that module again.

1. The app shows the codes to be cleared and the warnings: whether the fault is present now, whether it is the airbag, or whether it is the engine (it also resets the monitors).
2. When you confirm, it sends the clear request (service `14`) only to that module. If the module needs it, it first opens the extended session (`10 03`) or the KWP one (`10 81`), and leaves it in the normal session at the end.
3. Then it reads the module again. If a code shows up again right away, it tells you **the fault is still present**: clearing only turns off the warning.

- Do it with the **engine off and the key ON**: many modules reject the clear while running («conditions not correct»).
- **Airbag**: clear only after repairing. With the fault present, the airbag might not work in a crash.
- A **NOT READ** module cannot be cleared: the app never clears blindly.
- A note is saved in *Knowledge* and a record in the *My car* tracking; if the code comes back in a later scan, the app warns «Came back after clearing it».
- The app does **not** run active tests, routines, coding or module programming. The AI copilot cannot clear anything either.

### 8.2 DID profile (extra live data)

![Modules and DIDs](img/en/05-modules.png)

Reads **live data** that is not in standard OBD-II: transmission temperature, misfires per cylinder, dashboard fuel level, etc. **It is not for warning lights** (that is section 8.1).

Each make stores this data at different addresses and in different formats, so you need **profiles** (YAML/JSON files) for your model. The app ships profiles for the simulator only: with your real car, the table stays empty and says «No profile applies» until you create one.

- **Profile**: *Automatic* picks the one that matches your VIN; you can also choose one.
- **Sample with the session**: reads this data in the gaps of the normal telemetry.
- **Read now**: one-time reading.
- The table shows value, unit, expected range and status. **NOT AVAILABLE** means the module rejected the request or did not answer.
- **Read console**: sends a manual request to a module. Only reads are allowed (services 01, 09, 18, 19, 21 and 22).

To create a profile, copy `profiles/templates/plantilla-uds.yaml` and follow the *«Perfil de DIDs: ejemplo completo»* section of the README.

---

## 9. CAN monitor

![CAN monitor](img/en/06-can.png)

**Ctrl+6**. Listens to CAN bus traffic without sending anything. It is useful for diagnosing communication faults (U codes).

- **Filter**: empty = the whole bus, or a list of IDs.
- **Start capture / Stop**, with maximum duration and buffer size.
- Indicators: frames, rate, unique IDs and **BUFFER FULL** (the adapter could not send everything).
- The IDs table shows period, jitter and maximum gaps. An ID that stops arriving or turns irregular points to the module that sends it.
- **Save to SQLite**, **Export CSV** or **candump**. With **Attach the last capture summary…** the next AI query includes this capture.

---

## 10. Vehicle knowledge

![Knowledge](img/en/07-knowledge.png)

**Ctrl+7**. Your technical log per car: dated measurements (compression, fuel pressure, vacuum), repairs done, procedures, pinouts and bulletins.

- **New**: choose type, title and, if it is a measurement, the value and unit. The scope can be **This VIN only** or the whole model family.
- **Pin** makes the note always go with the AI analysis. With **Attach notes relevant…** the ones that match the current codes are attached too.
- **Attach file…**: `.txt` and `.md` files are indexed for search; PDFs and images only store the path.
- **Search** looks in notes, files and bulletins.
- **NHTSA recalls** adds your model's recalls as notes.

The copilot quotes these notes («according to the technician's note from 05/12…») and does not repeat tests you already logged with a normal result.

---

## 11. Self-tests (Mode 06)

![Self-tests](img/en/08-monitors.png)

**Ctrl+8**. The car's computer constantly tests its own systems (catalyst, oxygen sensors, EVAP, misfires…) and stores the measured value with its limits. Here you see those results **before** the *check engine* light turns on.

- **Read tests**: each row shows the monitor, the value, the minimum, the maximum and the **margin**.
  - **✓ Pass**: within limits.
  - **▲ Near the limit**: less than 10 % from the limit; it is an incipient fault.
  - **✗ Fail**: out of limits.
  - **… Not completed**: the computer has not run the test yet (for example, after clearing codes).
- **Alerts only** filters failures and cases near the limit.
- Each reading is saved, so when you choose a test you see its **history** and can tell whether it is getting worse.
- **⚡ Analyze alerts with AI** has the copilot explain them.

---

## 12. My car: maintenance, battery, fuel economy and report

![My car](img/en/16-mi-auto.png)

**Ctrl+9**. What the car owner needs, in a single view. It uses what is stored in the database; if the car is connected, also the live odometer.

**📄 PDF report for the mechanic** (also in *Parked*, next to «Other modules…»). A PDF with:
- the car and its odometer, and whether the check engine light is on;
- the engine codes and those of the other modules (airbag, ABS, tires), with their meaning when known, and the modules that **could not be read**;
- the emission monitors, the key readings of the last minutes (or of the latest session), code tracking, the latest battery test, fuel economy and maintenance;
- the latest AI copilot conclusion, marked as AI-generated.

The report is written in the app language. If **Anonymize VIN** is on in Settings, the PDF hides the last 6 characters. When buying or selling a car, turn it off so the full VIN shows.

**Maintenance**. The first time, a generic plan is created (oil every 8,000 km or 6 months, filters, tire rotation, brakes, brake fluid, spark plugs, battery). Adjust each interval to your manual with **Change interval…**. When you do a service, choose the row and press **Log as done…** (or double-click): the mileage, the date and a note are saved. The *Status* column says «due in 500 km», «in 40 days» or «overdue». When you connect the car, the status bar warns you about what is overdue or due soon. To use mileage, the odometer must be available or calibrated (section 13); otherwise, type the km when logging the service.

**Code tracking**. Every connection, **Read again**, clear and module scan is saved as a check. The app warns you when:
- a **new code** appears compared with the previous check;
- a code **came back after clearing it**: the fault is not fixed, clearing only turned off the warning;
- an emission monitor **does not complete** after 3 checks or 150 km since the clear (it would not pass an inspection);
- the check engine light **turned on**.

**Battery and charging**. **Start guided test…** (with the adapter connected) measures 4 steps; each one starts when you press **Measure**:

| Step | How | Good |
|---|---|---|
| 1. Rest | Engine off, ignition ON, no lights. Ideally the car has been parked for over 1 h | 12.4 V or more |
| 2. Cranking | Press **Measure** and start the engine within the next 10 s | Does not drop below 10 V |
| 3. Idle | Engine running without throttle, with lights and A/C | 13.4–15 V |
| 4. 2000 rpm | Engine held at ~2000 rpm, parked | 13.4–15 V |

If a step is measured under the wrong conditions (for example, «rest» with the engine running), the app does not grade it and asks you to repeat it. Hyundai/Kia cars have a **smart alternator** that sometimes charges only 12.8–13.2 V on purpose; so, for those makes, that range shows as «to be checked» with lights and A/C, not as a fault. The adapter measures at the OBD connector and can read a few tenths lower than a multimeter at the battery terminals.

**Fuel economy per trip**. Calculates the km/L of each **recorded** session of at least 1 km. The method depends on what the car reports:
1. ECU fuel rate (PID 015E), the most direct;
2. air flow (MAF);
3. if there is neither, as on the 2016 Elantra, it is **estimated** from the manifold pressure (MAP), rpm and engine displacement. It is good for comparing trips (±15 %), not as an exact figure.

Each trip is classified as city, highway or mixed. With 4 trips or more, the app compares the last one with the median of the previous ones of the same type and warns you if it did 15 % worse or more: it often points to low tires, the thermostat, oxygen sensors or dragging brakes.

---

## 13. Settings

![Settings](img/en/09-settings.png)

**Ctrl+0**.

- **Language**: Español, Português or English. It changes the interface, the language the AI copilot answers in and the PDF report language. Press **Restart now** to apply it. The command line stays in Spanish; you can also open the app in another language with `VEKTOR_LANG=en .venv/bin/vektor ui`.
- **vLinker FS connection**: port (or **Detect**), speed and **Do not query NHTSA** to work offline. The port list also includes the **simulator** profiles.
- **AI copilot**: active provider (Claude, DeepSeek or Kimi) and its API key. Keys are stored in the secure Ubuntu keyring, never in files. **Test** checks the key without spending tokens.
- **Base odometer**: if your car does not report the odometer, type the dashboard reading and press **Calibrate from the dashboard**; the app estimates it from there.
- **Privacy and alerts**: **Anonymize VIN** (on by default, hides the last 6 digits from the AI), the snapshot window and the alert thresholds.
- **Offline queue**: AI queries left pending because there was no network. **Sync now** sends them.

---

## 14. AI copilot

The copilot is a virtual diagnostic engineer. It answers in the language chosen in Settings, relies on the measured values (it quotes concrete numbers), separates facts from inferences and suggests **physical tests** with the expected result.

### 14.1 Asking for a diagnosis

1. With the car connected (ideally running and warm), press **⚡ Capture Snapshot & Ask AI**, or one of the chips: **Analyze Fuel Trims**, **Explain Freeze Frame**, **Pre-Purchase Check**.
2. The panel shows the **attached snapshot**: vehicle, window, samples, detected pattern, codes and approximate size.

   ![Attached snapshot](img/en/10-copilot-snapshot.png)

3. Type a question (optional) and press **Send** (or Ctrl+Enter).

The answer is a **diagnostic card**:

- **Summary**, **severity** and whether it is safe to drive.
- **Likely causes** with their percentage, reasoning and measured evidence.
- **Measured evidence**, **missing data** (and how to get it with instruments) and step-by-step **physical tests**.

Then you can ask **follow-up questions** in the same chat. **New** starts another conversation.

### 14.2 The AI can ask to read the car (with your permission)

If the AI is missing a live value to decide, **it asks for it**, but nothing runs without your authorization. This dialog appears:

![Authorization dialog](img/en/11-ai-authorization.png)

- Each reading shows the command, what it is and **the reason** the AI gave.
- Check the ones you authorize and press **Run the checked ones**. **Do not authorize** runs nothing and sends nothing.
- The values read are shown in the chat and sent to the AI as your next message. The AI answers again with them.

**What it can ask for:** live data, freeze frame, codes, Mode 06 tests, voltage, vehicle information and data from a specific module.

**What never runs**, even if you check it: clearing codes, activating actuators or routines, writing to modules, changing sessions or resetting modules, changing the adapter configuration and reading the VIN. They show in red and cannot be checked.

Limits: 8 readings per request and 3 automatic rounds per question.

### 14.3 How to read the copilot

- **OBDex** says what a code means and what usually causes it **in general**; the copilot ranks the hypotheses according to **your** measured data.
- **NHTSA** (recalls, complaints, bulletins) are **clues** about your model, not the cause. The copilot cites them by number (for example, *TSB A18-025*) as «hypothesis to verify» and tells you which test confirms or rules it out.
- A recall or bulletin only applies if your VIN is included: check it at nhtsa.gov/recalls or with the dealer.
- If the copilot says a decisive value is missing, get it before replacing parts.

### 14.4 Offline

If there is no network, the query stays in the **offline queue** (amber notice with its number). When the connection is back, press **Sync queue**.

### 14.5 Photos in the chat

You can show the AI what you see: a spark plug, a leak, a connector, the dashboard, the engine label or the multimeter screen.

- Press **📎 Photo**, **drag** the image onto the copilot panel or **paste it with Ctrl+V** into the question box.
- The photo appears as a thumbnail above the box and travels with your next question (if you type nothing, the app asks «Review the photo…»). Right-click the thumbnail to remove it.
- In the chat, each message shows its photos; click one to see it large.
- JPEG, PNG and WebP up to 25 MB are accepted. The app keeps a reduced copy (longest side 1600 px) in the case folder and **removes the EXIF data**, including the phone's GPS location.
- The AI must relate what it sees to the real OBD-II data and say when a photo is blurry or dark instead of making things up.
- **Which AI sees photos:** Claude yes; Kimi K3 yes; DeepSeek only with a Flash model (`deepseek-flash`). With `deepseek-v4-pro` a notice appears: the photo is saved to the case and the AI answers with the data only. Without an API key you can still save photos to the case with **📎 Save photo to the case…**.
- To save tokens, each question resends as images only the 6 most recent photos of the conversation.

### 14.6 Workshop cases: save and switch cars

Each car you work on is a **case**: it groups its recorded sessions, the AI chat with its photos, the workshop notes and a checkpoint with its codes. The active case is shown in the top bar (**Case #N**).

- When you connect a car, the app opens its case automatically (or resumes the last open case for that VIN). If you connect **another** VIN, the previous case is paused.
- **Case #N ▾ → Save and switch car…**:

![Save and switch car](img/en/18-case-switch.png)

  1. Enter the plate, customer, reason and notes of the current case (they save automatically).
  2. Choose how to leave it: **paused** or **resolved**.
  3. Open another case from the list (search by number, VIN, plate or customer) or start a **new** one.
  
  When switching, the app stops the vLinker reading and the recording, saves the checkpoint (codes, snapshot and conversation) and clears the screen: nothing from one car mixes with the other. You can unplug the adapter now.
- When you return to a case, the chat appears as it was, with its photos, and you can keep asking.
- **Case #N ▾ → Recent cases** switches in one click. **Plate, customer and case notes…** edits the details without switching.
- When the app opens, it continues the case that was active.

---

## 15. Reference data: OBDex and NHTSA

The app stores public information locally so it does not depend on the internet:

| Source | What it is | Where it comes from |
|---|---|---|
| **OBDex** | Description, symptoms, causes and relations of 9,533 generic codes, and PID formulas | `data/obdex/all.min.json` (included) |
| **NHTSA recalls** | Safety campaigns for your year/make/model | Public API, kept for 7 days |
| **NHTSA complaints** | Owner reports (filtered by relation to your codes) | Public API, kept for 7 days |
| **TSBs** | Technical bulletins and manufacturer communications | `data/nhtsa/*.zip` (included, 1995–2024, every make) |

Everything loads by itself the first time you connect a car. To query it from the terminal:

```bash
.venv/bin/vektor obdex dtc P0171 P0300
```

```bash
.venv/bin/vektor nhtsa lookup --year 2016 --make hyundai --model elantra --dtc P0171
```

---

## 16. Command line

Everything in the app can also be done from the terminal (its messages are in Spanish). Some useful commands (add `--mock suv-v6-maf` to try without a car):

| Command | What for |
|---|---|
| `vektor scan` | Identify the car and discover its sensors |
| `vektor dtcs` | Read codes, readiness and freeze frame (`--clear` to clear, with confirmation) |
| `vektor dtcs --modules` | Also airbag, ABS, tire pressure and other module codes (`--full` tries every address; `--ms-can` also the MS-CAN) |
| `vektor dtcs --clear-module 7D2` | Scans and clears the codes of ONE module, with confirmation, then reads it again (`740@MS-CAN` for an MS-CAN module) |
| `vektor monitors --alerts` | Mode 06 tests with problems |
| `vektor monitor --mode driving` | Record a session |
| `vektor sessions` | List sessions |
| `vektor sessions --delete 3 5-7` | Delete sessions (asks for confirmation) |
| `vektor analyze --session last` | AI diagnosis of the latest session |
| `vektor chat --session last --obd` | Chat with the AI; with `--obd` it can ask for readings (it asks you about each one) |
| `vektor chat --image photo.jpg "Is this spark plug OK?"` | Ask with a photo in the active case's chat (repeat `--image` for several) |
| `vektor case list` · `case switch 12` · `case switch ABC123` | Workshop cases: list, and save the active one and open another (by number, VIN, plate or customer) |
| `vektor case save --resolved` · `case new --plate ABC123` · `case show` · `case photo photo.jpg` | Save the active case, start a new one, view it with its chat, save a photo to it |
| `vektor compare 3 5 --analyze` | Compare session 3 (before) with 5 (after); `--analyze` asks the AI for its opinion |
| `vektor obdex dtc P0420` | Code sheet |
| `vektor nhtsa lookup --year … --make … --model …` | Recalls, complaints and bulletins |
| `vektor export 5 -o session5.csv` | Export a session to CSV, JSON or Markdown |
| `vektor config` | AI provider and API keys |
| `vektor report -o report.pdf` | PDF report for the mechanic from what is saved (`--anonymize` hides part of the VIN, `--km` the odometer) |
| `vektor maintenance` | Which service is due and when (`--done aceite --km 85200`, `--set aceite --every-km 10000 --every-months 12`) |
| `vektor battery` | Guided battery and alternator test |
| `vektor fuel` | km/L per recorded trip and trend |
| `vektor history` | Tracking: new codes, codes that came back and monitors that do not complete |

Every command accepts `--help`, for example `vektor chat --help`. In all of them, `vektor` is `.venv/bin/vektor` from the project folder. The PDF report and AI answers from the command line use the language chosen in Settings.

---

## 17. Privacy: what goes to the internet

| Destination | What is sent | When |
|---|---|---|
| vPIC (NHTSA) | The VIN | Only to decode a new car |
| Recalls and complaints (NHTSA) | Year, make and model (**never the VIN**) | The first time per model and then every 7 days |
| AI provider | The snapshot: measured data, codes and **anonymized** VIN | Only when you ask for an analysis or a question |
| AI provider | The photos you attach (without EXIF or GPS) | Only with the question that carries them, and only if that model sees images |

- API keys live in the Ubuntu keyring.
- With `--offline` (or **Do not query NHTSA**) NHTSA is not queried.
- The database (sessions, notes, conversations, cases) is in `~/.local/share/vektor-obd/vektor.db` and the case photos in `~/.local/share/vektor-obd/cases_media/`; they are not uploaded anywhere.

---

## 18. Troubleshooting

| Problem | What to do |
|---|---|
| `.venv/bin/vektor: No such file or directory` | You are not in the project folder: `cd "/home/adavid/Desktop/Vektor OBD/vektor-obd"`, or use the full path in quotes |
| The port does not show up | Check the `dialout` group and `brltty` ([section 1](#1-before-you-start)); try **Detect** in Settings or `vektor ports` |
| «UNABLE TO CONNECT» | Turn the ignition ON; check that the adapter is fully inserted |
| The airbag / ABS / tire light is on and «Trouble codes» is empty | Normal: that list is engine only. Use **Other modules…** or *Modules / DIDs* → **Scan modules** ([section 8.1](#81-codes-from-every-module-airbag-abs-tire-lights)) |
| «Modules / DIDs» shows no data | The DID table needs a profile for your model; warning lights do not ([section 8](#8-modules--dids)) |
| A sensor shows `N/A` | Your car does not report it over OBD-II; the copilot takes that into account and suggests how to measure it |
| The copilot is off | The selected provider's API key is missing: **Go to Settings** |
| «no balance / quota» from the AI | The provider account has no credits; switch provider or top it up |
| AI readings say «adapter not connected» | Connect the vLinker and ask again |
| Trims «are not representative» | Record with a warm engine (> 80 °C) and at least a couple of minutes |
| Monitors «Incomplete» after clearing codes | It is normal: complete a drive cycle (city and highway) |
| Some text still shows in Spanish | Data from vehicle profiles, the simulated AI and the command line are in Spanish; the interface translations live in `src/i18n/catalog.json` |
