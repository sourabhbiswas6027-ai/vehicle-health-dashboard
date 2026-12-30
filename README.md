# Vehicle Health Dashboard

A modern, multi-brand, read-only, laptop-hosted vehicle health dashboard built with **HTML5, CSS3, Vanilla JavaScript, Python, FastAPI, WebSockets, and Chart.js**.

Designed for both **Windows laptops** and **iPad Safari** (landscape and portrait) over a trusted local Wi-Fi network. It runs **entirely in memory** with **no database, no cloud account, no browser `localStorage`, no persistent telemetry storage, and no paid AI services**.

> **Important:** When no vehicle is connected, the dashboard displays **“No vehicle connected”**. Simulation mode includes multiple simulated vehicle brands (including an **Unknown Vehicle** profile with incomplete identity and limited capabilities) so you can evaluate every view without connecting a physical car. All displayed thresholds are provisional reference values and never diagnose failed components from a single reading.

---

## Key Features

- **Multi-brand vehicle profile:** Displays `VIN`, `Manufacturer`, `Model`, `Year`, `Engine`, and `Variant` when reliably reported by the active vehicle data provider.
- **Explicit provenance badges:** Every identification field is labeled as `Simulated`, `Provider`, `User-provided`, or `Unavailable`.
- **Never guesses missing details:** Incomplete identification renders as **“Unknown”** or **“Not available”**.
- **Optional user-provided details:** Enter optional identification fields in memory to fill missing details; provider-reported values always take priority and manual entries are cleared when the server stops.
- **Automatic session reset on vehicle change:** Switching simulated vehicles or importing a different vehicle dataset automatically resets session statistics, rolling buffers, and sustained-alert streaks.
- **Capability-driven readings:** Sensors not supported by the current vehicle/provider (for example, `Turbo Boost` on a naturally aspirated vehicle or optional PIDs on an unknown vehicle) are explicitly marked **Unsupported / Not available**.
- **Offline Chart.js 4.4.7:** Bundled locally at `frontend/vendor/chart.umd.min.js` with a built-in zero-dependency Canvas fallback.

---

## Project Structure

```text
vehicle-health-dashboard/
├── backend/
│   ├── __init__.py
│   ├── main.py                # FastAPI app, REST API, WebSocket /ws/telemetry, vehicle-change reset
│   ├── models.py              # Pydantic schemas (VehicleProfile, IdentitySource, TelemetryFrame, etc.)
│   ├── session.py             # Bounded in-memory RollingBuffer & gap-aware SessionTracker
│   ├── health.py              # Capability-aware provisional threshold checks, trends & DTC summary
│   ├── insights.py            # Deterministic rule-based insights + disabled OptionalAIExplainer stub
│   └── providers/
│       ├── __init__.py
│       ├── base.py            # Common read-only VehicleDataProvider interface
│       ├── simulator.py       # 4 multi-brand simulated vehicles & 9 realistic scenarios
│       └── importer.py        # In-memory JSON sample readings + optional vehicle metadata importer
├── frontend/
│   ├── index.html             # Semantic HTML5 UI with Vehicle Profile view & touch navigation
│   ├── styles.css             # Dark/light themes, landscape/portrait breakpoints, provenance tags
│   ├── app.js                 # WebSocket client, RAF-batched rendering, dynamic SVG redline, Chart.js
│   └── vendor/
│       └── chart.umd.min.js   # Local Chart.js 4.4.7 bundle (works 100% offline)
├── tests/
│   ├── test_session.py
│   ├── test_health_and_stale.py
│   ├── test_insights.py
│   ├── test_providers.py
│   └── test_api.py
├── start-windows.ps1          # One-command launcher for localhost or trusted Wi-Fi LAN mode
├── requirements.txt
└── README.md
```

---

## Windows Installation Instructions

### 1. Install Python (3.11 or newer)
If Python is not installed:
```powershell
winget install -e --id Python.Python.3.12
```
Close and reopen PowerShell, then confirm `python --version`.

### 2. Create a Virtual Environment & Install Dependencies
```powershell
git clone https://github.com/sourabhbiswas6027-ai/vehicle-health-dashboard.git
cd vehicle-health-dashboard
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

---

## Starting the Dashboard

### Option A — Local Laptop Only
```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```
*(Or using the helper script if PowerShell script execution is disabled: `powershell -ExecutionPolicy Bypass -File .\start-windows.ps1`)*
Open: **http://127.0.0.1:8000**

### Option B — Laptop + iPad Safari (Same Trusted Wi-Fi Network)
```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
```
*(Or: `powershell -ExecutionPolicy Bypass -File .\start-windows.ps1 -Lan` to print your local IP automatically.)*
Open `http://<laptop-ip>:8000` in **iPad Safari**. If blocked, allow inbound TCP port `8000` on your **Private** Windows Firewall profile only.

> **iPad Safari tip:** Tap **Share → Add to Home Screen** for a full-screen cockpit layout with safe-area padding and touch-friendly controls.

---

## Simulated Vehicles Included (Clearly Labeled as Simulated)

| Profile | Manufacturer & Model | Engine / Type | Identity Reported | Supported Sensors |
| --- | --- | --- | --- | --- |
| `sim_toyota_corolla` | Toyota Corolla Altis (2022) | 1.8L Naturally Aspirated Petrol | Full (simulated VIN) | 10 / 11 (`Turbo Boost` unsupported) |
| `sim_vw_virtus` | Volkswagen Virtus (2023) | 1.0L TSI Turbo Petrol | Full (simulated VIN) | 11 / 11 (includes `Turbo Boost`) |
| `sim_honda_city` | Honda City (2021) | 1.5L i-VTEC Petrol | Full (simulated VIN) | 10 / 11 (`Turbo Boost` unsupported) |
| `sim_unknown_vehicle` | Unknown Vehicle | Unknown | None (`Unknown` / `Not available`) | 7 / 11 (core sensors only) |

---

## Running the Automated Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

Tests verify:
- Multi-brand simulated vehicle profiles, capability gating (`turbo_boost_bar`, `airflow_g_s`, etc.), and unknown-identity vehicle handling
- Automatic session reset when the connected vehicle changes
- Optional manual user-provided vehicle details (never overwriting reliable provider values, clearable)
- Session calculations (duration, gap-aware distance, idle duration, RPM bands, fuel estimate, reset)
- Missing readings vs unsupported sensors, stale data detection, connection interruptions, and sustained threshold alerts
- Deterministic local insights (including incomplete vehicle identity notice) and disabled external AI stub
- FastAPI REST endpoints & WebSocket telemetry streaming

---

## Limitations & Provider Integration

- **No permanent storage:** Telemetry, session statistics, and manual vehicle details live strictly in memory (`collections.deque(maxlen=360)`). Nothing is saved to disk or browser storage.
- **Read-only contract:** No endpoints or provider methods exist to clear DTCs, change ECU settings, or actuate vehicle hardware.
- **Provisional thresholds:** Values like `100/108 °C` coolant, `55 °C` intake, `5500 RPM`, and `13.0–15.0 V` charging are generic passenger-petrol reference values; verify against the specific vehicle manufacturer's documentation.
- **Future authorized vehicle data provider:** Subclass `VehicleDataProvider` in `backend/providers/base.py`, implement `get_vehicle_profile()` returning only reliably reported fields and supported sensor capabilities, emit `source_type = SourceType.LIVE`, and register it in `DashboardRuntime._providers` inside `backend/main.py`.
