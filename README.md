# Smart EV Battery Monitoring & Safety System

**Department of Computer Science and Engineering (CSE)**  
**Presented by:**  
- Nitin Keshav Puthi (`RA2311003050064`)  
- Pushkal Matcha Sanjay Naidu (`RA2311003050013`)  

---

## Overview

A complete **software prototype & interactive simulator** for monitoring, assessing, alerting, visualizing, and analyzing an EV low-voltage battery pack (**3S1P 18650 Li-ion, 11.1V nominal / 2.5Ah**).  
The backend also exposes a live JSON ingestion endpoint (`POST /api/telemetry`) so physical ESP32 hardware can plug directly into the same pipeline later without changing the dashboard or database.

### Objectives Implemented

| # | Objective | Implementation in This Project |
|---|-----------|-------------------------------|
| **01** | **Monitor** | Physics-based 3S Li-ion simulator (plus `POST /api/telemetry` hardware hook) tracking Voltage (V), Current (A), Power (W), and Temperature (°C) at 1 Hz. |
| **02** | **Assess** | Hybrid **SOC Estimation** (Coulomb Counting + IR-compensated OCV curve fusion) and multi-level threshold checks (`NORMAL` / `WARNING` / `CRITICAL`). |
| **03** | **Alert** | Virtual Status LEDs (Green/Amber/Red), Web Audio synthesized **Buzzer** with mute toggle, and latching **Auto Load-Cutoff Contactor** (`0A` isolation on critical faults). |
| **04** | **Visualize** | Zero-dependency offline-ready Web Dashboard (`HTML/CSS/JS`) with animated SVG SOC gauge, HTML5 Canvas dual-axis live waveforms, and fault-injection console. |
| **05** | **Analyze** | **SQLite** telemetry & event logging (`data/battery_telemetry.db`), CSV export, and **Python ML Anomaly Detection** (`IsolationForest` + rolling Z-score + `dT/dt` & `dV/dt`). |

---

## System Architecture

```mermaid
flowchart LR
    Sim["3S Li-ion Physics Simulator / ESP32 (POST /api/telemetry)"] --> SOC["Hybrid SOC Estimator (Coulomb + OCV)"]
    SOC --> Safety["Safety Threshold Engine & Load Cutoff Latch"]
    SOC --> ML["Python Anomaly Detector (IsolationForest + Z-Score)"]
    Safety --> DB["SQLite Logger (telemetry & events)"]
    ML --> DB
    Safety --> Alerts["Web Audio Buzzer, Status LEDs & Cutoff"]
    DB --> Dash["Live Web Dashboard (SVG Gauge + Canvas Charts)"]
```

---

## Project Structure

```
ev monitoring/
├── app.py                      # Flask server, background simulator loop & REST API
├── requirements.txt            # Python dependencies (Flask, numpy, scikit-learn)
├── backend/
│   ├── config.py               # 3S Li-ion pack specs & safety thresholds
│   ├── battery_model.py        # 3S thermal/electrical simulator & hybrid SOC estimator
│   ├── safety.py               # Threshold checks, buzzer state & latching load cutoff
│   ├── anomaly.py              # Scikit-learn IsolationForest + Z-score anomaly detector
│   └── database.py             # Thread-safe SQLite logging, stats & CSV export
├── templates/
│   └── index.html              # EV BMS Dashboard UI
├── static/
│   ├── css/style.css           # Dark automotive telemetry styling
│   └── js/dashboard.js         # Live polling, Canvas charts, SVG gauge & Web Audio buzzer
└── tests/
    └── test_system.py          # Automated unit & API integration tests
```

---

## How to Run

1. **Install dependencies** (already satisfied if Flask, numpy, and scikit-learn are installed):
   ```powershell
   pip install -r requirements.txt
   ```
2. **Start the server**:
   ```powershell
   python app.py
   ```
3. **Open the dashboard** in your browser:
   ```
   http://127.0.0.1:5000
   ```
4. **Run automated tests**:
   ```powershell
   python -m unittest discover -s tests -v
   ```

---

## Live Presentation Demo Script

1. **Normal Operation**: Show `City Drive` and `Highway Accel` modes—watch current rise, terminal voltage dip slightly due to $I \cdot R_{\text{int}}$, SOC decrement smoothly, and temperature warm up realistically.
2. **Regenerative / Charging Mode**: Switch to `Regen / Charge`—current turns negative, terminal voltage rises, and SOC climbs.
3. **Safety Cutoff Demo**: Click **⚡ Overcurrent (>5A)** or **🔥 Overheat (>50°C)**. Observe:
   - Status LED switches to **Red (`CRITICAL`)** and the buzzer sounds.
   - **Auto Load Cutoff** trips (`LOAD: CUTOFF TRIPPED`), forcing simulated current to `0.0 A`.
   - Click **✅ Clear Fault**, wait for safe values, then click **⚡ Reconnect Load** to safely re-close the contactor.
4. **ML Anomaly Detection & Export**: Click **📡 Sensor Glitch** to trigger `IsolationForest` + Z-score anomaly flags, click **🔍 Scan History** to view the statistical summary, and click **⬇ Export CSV** to download logged readings.

---

## Prototype Hardware Reference (Optional Future Expansion)

When transitioning this software prototype to physical hardware:
- **MCU**: ESP32 DevKit v1 (Wi-Fi HTTP POST to `http://<PC-IP>:5000/api/telemetry`)
- **Voltage / Current**: INA219 I2C sensor (0–26V, ±3.2A; fits 3S 12.6V pack safely)
- **Temperature**: DS18B20 or NTC thermistor mounted on cell surface
- **Protection**: 5A inline blade fuse + Logic-level MOSFET / 5V Relay module for load disconnect
- **Local Indicators**: Active piezo buzzer + Green/Amber/Red LEDs + 0.96" SSD1306 I2C OLED
