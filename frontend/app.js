/* ============================================================================
   Vehicle Health Dashboard — Multi-Brand Frontend
   Vanilla JavaScript · WebSocket with automatic reconnect · Batched RAF rendering
   Chart.js with automatic zero-dependency Canvas fallback when offline
   Zero browser persistence (no localStorage / IndexedDB)
   ============================================================================ */

(() => {
  "use strict";

  const VIEW_META = {
    overview: { title: "Vehicle Health Dashboard", subtitle: "Live overview and telemetry status" },
    vehicle: { title: "Vehicle Profile", subtitle: "Identification provenance, capabilities & optional user-provided details" },
    charts: { title: "Live Graphs", subtitle: "Rolling in-memory charts with automatic scaling" },
    health: { title: "Vehicle Health", subtitle: "Operating status, provisional thresholds, DTCs & reading quality" },
    session: { title: "Session Statistics", subtitle: "Gap-aware estimates calculated strictly in memory" },
    insights: { title: "AI Insights", subtitle: "Local rule-based plain-language summaries" },
    controls: { title: "Source & Controls", subtitle: "Multi-brand simulation profiles, scenarios & imported samples" },
  };

  const SENSOR_ORDER = [
    "speed_kmh",
    "rpm",
    "coolant_temp_c",
    "intake_air_temp_c",
    "engine_load_pct",
    "throttle_pct",
    "battery_voltage_v",
    "fuel_level_pct",
    "fuel_consumption_l_per_100km",
    "turbo_boost_bar",
    "airflow_g_s",
  ];

  const SENSOR_LABELS = {
    speed_kmh: "Vehicle Speed",
    rpm: "Engine RPM",
    coolant_temp_c: "Coolant Temp",
    intake_air_temp_c: "Intake Air Temp",
    engine_load_pct: "Engine Load",
    throttle_pct: "Throttle Position",
    battery_voltage_v: "Battery Voltage",
    fuel_level_pct: "Fuel Level",
    fuel_consumption_l_per_100km: "Fuel Consumption",
    turbo_boost_bar: "Turbo Boost",
    airflow_g_s: "Airflow (MAF)",
  };

  const GAUGE_ARC_LENGTH = 402.1; // 240° arc with r=96

  const state = {
    activeView: "overview",
    chartWindowSec: 60,
    chartsPaused: false,
    scenarios: [],
    vehicles: [],
    latestSnapshot: null,
    pendingSnapshot: null,
    rafScheduled: false,
    ws: null,
    reconnectTimer: null,
    reconnectDelayMs: 1000,
    charts: {},
    usingFallbackCharts: false,
    metricCards: {},
    lastRenderedManualKey: "",
    currentRedlineRpm: 6500,
  };

  // ==================== Utilities ====================
  function $(id) {
    return document.getElementById(id);
  }

  function escapeHtml(text) {
    const div = document.createElement("div");
    div.textContent = String(text ?? "");
    return div.innerHTML;
  }

  function formatDuration(totalSeconds) {
    if (totalSeconds === null || totalSeconds === undefined || Number.isNaN(totalSeconds)) return "—";
    const s = Math.max(0, Math.floor(totalSeconds));
    const hrs = Math.floor(s / 3600);
    const mins = Math.floor((s % 3600) / 60);
    const secs = s % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return hrs > 0 ? `${hrs}:${pad(mins)}:${pad(secs)}` : `${pad(mins)}:${pad(secs)}`;
  }

  function formatSensorValue(reading, decimals = null) {
    if (!reading || !reading.available || reading.value === null || reading.value === undefined) {
      return "Not available";
    }
    const val = Number(reading.value);
    if (Number.isNaN(val)) return "Not available";
    if (decimals !== null) return val.toFixed(decimals);
    if (reading.key === "rpm") return Math.round(val).toString();
    if (reading.key === "battery_voltage_v" || reading.key === "turbo_boost_bar" || reading.key === "airflow_g_s") {
      return val.toFixed(2);
    }
    return val.toFixed(1);
  }

  function formatShortTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "—";
    return d.toLocaleTimeString([], { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  function provLabel(source) {
    if (source === "simulated") return "Simulated";
    if (source === "provider_reported") return "Provider";
    if (source === "user_provided") return "User-provided";
    return "Unavailable";
  }

  // ==================== Theme Management ====================
  function setTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    const isLight = theme === "light";
    const label = isLight ? "Dark Mode" : "Light Mode";
    const icon = isLight ? "☾" : "☀";
    const sideBtn = $("theme-toggle-sidebar");
    if (sideBtn) {
      sideBtn.querySelector(".theme-label").textContent = label;
      sideBtn.querySelector(".theme-icon").textContent = icon;
    }
    const topBtn = $("theme-toggle-top");
    if (topBtn) topBtn.textContent = icon;
    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) metaTheme.setAttribute("content", isLight ? "#eef2f7" : "#0b0f17");
    refreshChartThemes();
  }

  function toggleTheme() {
    const current = document.documentElement.getAttribute("data-theme") || "dark";
    setTheme(current === "dark" ? "light" : "dark");
  }

  // ==================== Navigation ====================
  function switchView(viewId) {
    if (!VIEW_META[viewId]) return;
    state.activeView = viewId;
    document.querySelectorAll(".view").forEach((el) => {
      el.classList.toggle("active", el.dataset.viewPanel === viewId);
    });
    document.querySelectorAll(".nav-btn, .bottom-nav-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewId);
    });
    $("page-title").textContent = VIEW_META[viewId].title;
    if (state.latestSnapshot) {
      updateCharts(state.latestSnapshot);
      if (viewId !== "overview") {
        $("page-subtitle").textContent = VIEW_META[viewId].subtitle;
      } else {
        $("page-subtitle").textContent = state.latestSnapshot.vehicle.connected
          ? `${state.latestSnapshot.vehicle.display_name}${state.latestSnapshot.vehicle.is_simulated ? " (Simulated)" : ""}`
          : "No vehicle connected";
      }
    }
  }

  // ==================== Animated SVG Gauges ====================
  function polarToCartesian(cx, cy, r, angleDeg) {
    const rad = ((angleDeg - 90) * Math.PI) / 180.0;
    return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) };
  }

  function describeArc(cx, cy, r, startAngle, endAngle) {
    const start = polarToCartesian(cx, cy, r, startAngle);
    const end = polarToCartesian(cx, cy, r, endAngle);
    const largeArcFlag = endAngle - startAngle <= 180 ? "0" : "1";
    return `M ${start.x.toFixed(1)} ${start.y.toFixed(1)} A ${r} ${r} 0 ${largeArcFlag} 1 ${end.x.toFixed(1)} ${end.y.toFixed(1)}`;
  }

  function buildGaugeTicks(groupId, maxVal, majorStep, minorStep, labelFormatter) {
    const g = $(groupId);
    if (!g) return;
    g.innerHTML = "";
    const cx = 130;
    const cy = 112;
    const startDeg = -120;
    const sweepDeg = 240;

    for (let v = 0; v <= maxVal; v += minorStep) {
      const ratio = v / maxVal;
      const deg = startDeg + ratio * sweepDeg;
      const isMajor = v % majorStep === 0;
      const p1 = polarToCartesian(cx, cy, isMajor ? 74 : 79, deg);
      const p2 = polarToCartesian(cx, cy, 85, deg);
      const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
      line.setAttribute("x1", p1.x.toFixed(1));
      line.setAttribute("y1", p1.y.toFixed(1));
      line.setAttribute("x2", p2.x.toFixed(1));
      line.setAttribute("y2", p2.y.toFixed(1));
      line.setAttribute("class", isMajor ? "gauge-tick gauge-tick-major" : "gauge-tick");
      g.appendChild(line);

      if (isMajor) {
        const lp = polarToCartesian(cx, cy, 62, deg);
        const text = document.createElementNS("http://www.w3.org/2000/svg", "text");
        text.setAttribute("x", lp.x.toFixed(1));
        text.setAttribute("y", lp.y.toFixed(1));
        text.setAttribute("class", "gauge-tick-label");
        text.textContent = labelFormatter(v);
        g.appendChild(text);
      }
    }
  }

  function updateRpmRedline(redlineRpm) {
    const rl = Math.max(4500, Math.min(7000, Number(redlineRpm) || 6500));
    state.currentRedlineRpm = rl;
    const redlineArc = $("rpm-redline-arc");
    if (redlineArc) {
      const rlStart = -120 + (Math.max(0, rl - 500) / 7000) * 240;
      redlineArc.setAttribute("d", describeArc(130, 112, 96, rlStart, 120));
    }
    const unitEl = $("rpm-gauge-unit");
    if (unitEl) {
      unitEl.textContent = `RPM · Redline ~${(rl / 1000).toFixed(1)}k (prov.)`;
    }
  }

  function initGauges() {
    const trackPath = describeArc(130, 112, 96, -120, 120);
    document.querySelectorAll(".gauge-track, #speed-arc, #rpm-arc").forEach((el) => {
      el.setAttribute("d", trackPath);
    });
    const speedArc = $("speed-arc");
    const rpmArc = $("rpm-arc");
    if (speedArc) {
      speedArc.style.strokeDasharray = GAUGE_ARC_LENGTH;
      speedArc.style.strokeDashoffset = GAUGE_ARC_LENGTH;
    }
    if (rpmArc) {
      rpmArc.style.strokeDasharray = GAUGE_ARC_LENGTH;
      rpmArc.style.strokeDashoffset = GAUGE_ARC_LENGTH;
    }
    updateRpmRedline(6500);
    buildGaugeTicks("speed-ticks", 200, 40, 20, (v) => String(v));
    buildGaugeTicks("rpm-ticks", 7000, 1000, 500, (v) => String(v / 1000));
  }

  function updateGauge({ reading, maxVal, arcId, needleId, valueId, tagId, connState, isRpm }) {
    const arc = $(arcId);
    const needle = $(needleId);
    const valueEl = $(valueId);
    const tag = $(tagId);

    const available = reading && reading.available && reading.value !== null && reading.value !== undefined;
    if (!available) {
      if (arc) arc.style.strokeDashoffset = GAUGE_ARC_LENGTH;
      if (needle) needle.style.transform = "rotate(-120deg)";
      if (valueEl) valueEl.textContent = "—";
      if (tag) {
        tag.textContent = reading && !reading.supported ? "Unsupported" : "Not available";
        tag.className = "sensor-state-tag unavailable";
      }
      return;
    }

    const val = Math.max(0, Math.min(maxVal, Number(reading.value)));
    const ratio = val / maxVal;
    const deg = -120 + ratio * 240;
    if (arc) arc.style.strokeDashoffset = (GAUGE_ARC_LENGTH * (1 - ratio)).toFixed(1);
    if (needle) needle.style.transform = `rotate(${deg.toFixed(1)}deg)`;
    if (valueEl) valueEl.textContent = isRpm ? Math.round(reading.value).toString() : Number(reading.value).toFixed(0);
    if (tag) {
      if (connState === "stale") {
        tag.textContent = "Stale";
        tag.className = "sensor-state-tag stale";
      } else if (connState === "disconnected") {
        tag.textContent = "Offline";
        tag.className = "sensor-state-tag unavailable";
      } else if (connState === "stopped") {
        tag.textContent = "Stopped";
        tag.className = "sensor-state-tag unavailable";
      } else {
        tag.textContent = "Live";
        tag.className = "sensor-state-tag";
      }
    }
  }

  // ==================== Metric Cards ====================
  function initMetricCards() {
    const grid = $("metrics-grid");
    grid.innerHTML = "";
    SENSOR_ORDER.forEach((key) => {
      const card = document.createElement("article");
      card.className = "metric-card unavailable";
      card.innerHTML = `
        <div class="metric-card-top">
          <span class="metric-label" data-role="label">${escapeHtml(SENSOR_LABELS[key] || key)}</span>
          <span class="metric-quality-dot unavailable" data-role="dot"></span>
        </div>
        <div class="metric-value-row">
          <span class="metric-value na-text" data-role="value">Not available</span>
          <span class="metric-unit" data-role="unit"></span>
        </div>
        <div class="metric-note" data-role="note">No vehicle connected.</div>
      `;
      grid.appendChild(card);
      state.metricCards[key] = {
        root: card,
        label: card.querySelector('[data-role="label"]'),
        dot: card.querySelector('[data-role="dot"]'),
        value: card.querySelector('[data-role="value"]'),
        unit: card.querySelector('[data-role="unit"]'),
        note: card.querySelector('[data-role="note"]'),
      };
    });
  }

  function updateMetricCards(frame, connState, connected) {
    const sensors = frame?.sensors || {};
    SENSOR_ORDER.forEach((key) => {
      const refs = state.metricCards[key];
      const reading = sensors[key];
      if (!refs) return;

      if (!connected || !frame) {
        refs.root.className = "metric-card unavailable";
        refs.label.textContent = SENSOR_LABELS[key] || key;
        refs.dot.className = "metric-quality-dot unavailable";
        refs.value.textContent = "Not available";
        refs.value.className = "metric-value na-text";
        refs.unit.textContent = "";
        refs.note.textContent = "No vehicle connected.";
        return;
      }

      if (!reading || !reading.supported) {
        refs.root.className = "metric-card unavailable unsupported";
        refs.label.textContent = reading?.label || SENSOR_LABELS[key] || key;
        refs.dot.className = "metric-quality-dot unavailable";
        refs.value.textContent = "Not available";
        refs.value.className = "metric-value na-text";
        refs.unit.textContent = "";
        refs.note.textContent = reading?.reason || "Not supported by current vehicle data provider.";
        return;
      }

      if (!reading.available || reading.value === null) {
        refs.root.className = "metric-card unavailable";
        refs.label.textContent = reading.label;
        refs.dot.className = "metric-quality-dot unavailable";
        refs.value.textContent = "Not available";
        refs.value.className = "metric-value na-text";
        refs.unit.textContent = "";
        refs.note.textContent = reading.reason || "No reading from current source.";
        return;
      }

      refs.root.className = "metric-card";
      refs.label.textContent = reading.label;
      refs.dot.className = `metric-quality-dot ${reading.quality === "estimated" ? "estimated" : ""}`;
      refs.value.textContent = formatSensorValue(reading);
      refs.value.className = "metric-value";
      refs.unit.textContent = reading.unit;

      if (connState === "stale" || connState === "disconnected") {
        refs.note.textContent = "Last received value (signal interrupted)";
      } else if (reading.quality === "estimated") {
        refs.note.textContent = reading.reason || "Estimated value";
      } else {
        refs.note.textContent = reading.key === "turbo_boost_bar" ? "Relative boost pressure" : "Live reading";
      }
    });
  }

  // ==================== Charts (Chart.js + Offline Canvas Fallback) ====================
  function makeChartConfig(datasets, yLabel) {
    const textMuted = cssVar("--text-muted") || "#94a3b8";
    const gridColor = "rgba(148, 163, 184, 0.14)";
    return {
      type: "line",
      data: { labels: [], datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: {
            display: datasets.length > 1,
            labels: { color: textMuted, boxWidth: 12, font: { size: 12 } },
          },
          tooltip: {
            enabled: true,
            backgroundColor: "rgba(15, 23, 42, 0.92)",
            titleColor: "#f1f5f9",
            bodyColor: "#e2e8f0",
            borderColor: "rgba(148, 163, 184, 0.3)",
            borderWidth: 1,
          },
        },
        scales: {
          x: {
            ticks: {
              color: textMuted,
              autoSkip: true,
              autoSkipPadding: 16,
              maxRotation: 0,
              maxTicksLimit: 5,
              font: { size: 11 },
            },
            grid: { color: gridColor },
          },
          y: {
            beginAtZero: false,
            grace: "10%",
            title: { display: Boolean(yLabel), text: yLabel, color: textMuted, font: { size: 11 } },
            ticks: { color: textMuted, font: { size: 11 } },
            grid: { color: gridColor },
          },
        },
        elements: {
          point: { radius: 0, hoverRadius: 4 },
          line: { tension: 0.25, borderWidth: 2.2, spanGaps: false },
        },
      },
    };
  }

  function initCharts() {
    const chartDefs = [
      {
        id: "chart-overview",
        yLabel: "",
        dual: true,
        datasets: [
          { label: "Speed (km/h)", data: [], borderColor: "#38bdf8", backgroundColor: "rgba(56,189,248,0.12)", fill: true, yAxisID: "y" },
          { label: "RPM", data: [], borderColor: "#ff5a36", backgroundColor: "rgba(255,90,54,0.08)", fill: false, yAxisID: "y1" },
        ],
      },
      {
        id: "chart-speed",
        yLabel: "km/h",
        datasets: [{ label: "Speed", data: [], borderColor: "#38bdf8", backgroundColor: "rgba(56,189,248,0.14)", fill: true }],
      },
      {
        id: "chart-rpm",
        yLabel: "RPM",
        datasets: [{ label: "RPM", data: [], borderColor: "#ff5a36", backgroundColor: "rgba(255,90,54,0.12)", fill: true }],
      },
      {
        id: "chart-coolant",
        yLabel: "°C",
        datasets: [{ label: "Coolant °C", data: [], borderColor: "#facc15", backgroundColor: "rgba(250,204,21,0.12)", fill: true }],
      },
      {
        id: "chart-load",
        yLabel: "%",
        datasets: [{ label: "Engine Load %", data: [], borderColor: "#34d399", backgroundColor: "rgba(52,211,153,0.14)", fill: true }],
      },
      {
        id: "chart-fuel",
        yLabel: "L/100 km",
        datasets: [{ label: "Fuel Estimate", data: [], borderColor: "#a78bfa", backgroundColor: "rgba(167,139,250,0.14)", fill: true }],
      },
    ];

    const hasChartJs = typeof window.Chart !== "undefined" && !window.__chartJsLoadFailed;
    state.usingFallbackCharts = !hasChartJs;
    const engineChip = $("chart-engine-chip");
    if (engineChip) {
      engineChip.textContent = hasChartJs ? "Renderer: Chart.js" : "Renderer: Built-in Canvas";
    }

    chartDefs.forEach((def) => {
      const canvas = $(def.id);
      if (!canvas) return;
      if (hasChartJs) {
        const cfg = makeChartConfig(def.datasets, def.yLabel);
        if (def.dual) {
          cfg.options.scales.y.title = { display: true, text: "km/h", color: cssVar("--text-muted") };
          cfg.options.scales.y1 = {
            position: "right",
            ticks: { color: cssVar("--text-muted"), font: { size: 11 } },
            grid: { drawOnChartArea: false },
            title: { display: true, text: "RPM", color: cssVar("--text-muted") },
            grace: "10%",
          };
        }
        state.charts[def.id] = { type: "chartjs", instance: new window.Chart(canvas, cfg), def };
      } else {
        state.charts[def.id] = { type: "canvas", canvas, def, labels: [], series: def.datasets.map(() => []) };
      }
    });
  }

  function refreshChartThemes() {
    const textMuted = cssVar("--text-muted") || "#94a3b8";
    Object.values(state.charts).forEach((entry) => {
      if (entry.type === "chartjs") {
        const ch = entry.instance;
        if (ch.options.scales.x?.ticks) ch.options.scales.x.ticks.color = textMuted;
        if (ch.options.scales.y?.ticks) ch.options.scales.y.ticks.color = textMuted;
        if (ch.options.scales.y?.title) ch.options.scales.y.title.color = textMuted;
        if (ch.options.scales.y1?.ticks) ch.options.scales.y1.ticks.color = textMuted;
        if (ch.options.scales.y1?.title) ch.options.scales.y1.title.color = textMuted;
        if (ch.options.plugins.legend?.labels) ch.options.plugins.legend.labels.color = textMuted;
        ch.update("none");
      } else {
        drawFallbackCanvas(entry);
      }
    });
  }

  function drawFallbackCanvas(entry) {
    const canvas = entry.canvas;
    const parent = canvas.parentElement;
    if (!parent) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = Math.max(200, parent.clientWidth);
    const height = Math.max(160, parent.clientHeight);
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const pad = { top: 18, right: 16, bottom: 26, left: 46 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;
    ctx.strokeStyle = "rgba(148, 163, 184, 0.16)";
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = pad.top + (plotH * i) / 4;
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(pad.left + plotW, y);
      ctx.stroke();
    }
    const primaryVals = entry.series[0]?.filter((v) => v !== null && v !== undefined) || [];
    if (primaryVals.length === 0) {
      ctx.fillStyle = cssVar("--text-muted") || "#94a3b8";
      ctx.font = "13px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("No data available in selected window", width / 2, height / 2);
      return;
    }
    entry.series.forEach((vals, sIdx) => {
      const valid = vals.filter((v) => v !== null && v !== undefined);
      if (!valid.length) return;
      let minV = Math.min(...valid);
      let maxV = Math.max(...valid);
      const margin = Math.max(1, (maxV - minV) * 0.12);
      minV -= margin;
      maxV += margin;
      ctx.strokeStyle = entry.def.datasets[sIdx].borderColor;
      ctx.lineWidth = 2.2;
      ctx.beginPath();
      let started = false;
      const n = Math.max(1, vals.length - 1);
      vals.forEach((v, i) => {
        if (v === null || v === undefined) { started = false; return; }
        const x = pad.left + (plotW * i) / n;
        const y = pad.top + plotH - ((v - minV) / (maxV - minV)) * plotH;
        if (!started) { ctx.moveTo(x, y); started = true; } else { ctx.lineTo(x, y); }
      });
      ctx.stroke();
    });
  }

  function setChartData(chartId, labels, seriesList) {
    const entry = state.charts[chartId];
    if (!entry) return;
    if (entry.type === "chartjs") {
      entry.instance.data.labels = labels;
      seriesList.forEach((arr, idx) => {
        if (entry.instance.data.datasets[idx]) entry.instance.data.datasets[idx].data = arr;
      });
      entry.instance.update("none");
    } else {
      entry.labels = labels;
      entry.series = seriesList;
      drawFallbackCanvas(entry);
    }
  }

  function updateCharts(snapshot) {
    if (state.chartsPaused) return;
    const allPts = snapshot.recent_points || [];
    const latestT = allPts.length ? allPts[allPts.length - 1].t : 0;

    const overviewPts = allPts.filter((p) => p.t >= latestT - 60);
    setChartData(
      "chart-overview",
      overviewPts.map((p) => formatShortTime(p.iso)),
      [overviewPts.map((p) => p.speed_kmh), overviewPts.map((p) => p.rpm)]
    );

    if (state.activeView !== "charts") return;

    const pts = allPts.filter((p) => p.t >= latestT - state.chartWindowSec);
    const labels = pts.map((p) => formatShortTime(p.iso));
    setChartData("chart-speed", labels, [pts.map((p) => p.speed_kmh)]);
    setChartData("chart-rpm", labels, [pts.map((p) => p.rpm)]);
    setChartData("chart-coolant", labels, [pts.map((p) => p.coolant_temp_c)]);
    setChartData("chart-load", labels, [pts.map((p) => p.engine_load_pct)]);
    setChartData("chart-fuel", labels, [pts.map((p) => p.fuel_consumption_l_per_100km)]);

    const sensors = snapshot.frame?.sensors || {};
    $("latest-chart-speed").textContent = formatSensorValue(sensors.speed_kmh) + (sensors.speed_kmh?.available ? " km/h" : "");
    $("latest-chart-rpm").textContent = formatSensorValue(sensors.rpm) + (sensors.rpm?.available ? " RPM" : "");
    $("latest-chart-coolant").textContent = formatSensorValue(sensors.coolant_temp_c) + (sensors.coolant_temp_c?.available ? " °C" : "");
    $("latest-chart-load").textContent = formatSensorValue(sensors.engine_load_pct) + (sensors.engine_load_pct?.available ? " %" : "");
    $("latest-chart-fuel").textContent = formatSensorValue(sensors.fuel_consumption_l_per_100km) + (sensors.fuel_consumption_l_per_100km?.available ? " L/100 km" : "");
    $("buffer-chip").textContent = `Buffer: ${snapshot.buffer_size} / ${snapshot.buffer_capacity}`;
  }

  // ==================== Render Helpers ====================
  function severityBadgeClass(sev) {
    if (sev === "warning") return "sev-badge warning";
    if (sev === "attention") return "sev-badge attention";
    if (sev === "info") return "sev-badge info";
    return "sev-badge";
  }

  function renderInsightsInto(containerId, items, limit = null) {
    const el = $(containerId);
    if (!el) return;
    const list = limit ? items.slice(0, limit) : items;
    if (!list.length) {
      el.innerHTML = `<p class="muted">No insights generated yet.</p>`;
      return;
    }
    el.innerHTML = list
      .map(
        (item) => `
      <div class="insight-card ${escapeHtml(item.severity)}">
        <div class="insight-title">
          <span>${escapeHtml(item.title)}</span>
          <span class="${severityBadgeClass(item.severity)}">${escapeHtml(item.severity)}</span>
        </div>
        <p class="insight-msg">${escapeHtml(item.message)}</p>
      </div>`
      )
      .join("");
  }

  function renderVehicleCards(activeVehicleId, connected, sourceType) {
    const html = state.vehicles
      .map((v) => {
        const isActive = connected && sourceType === "simulated" && activeVehicleId === v.id;
        return `
        <button class="vehicle-card-btn ${isActive ? "active" : ""}" data-vehicle-id="${escapeHtml(v.id)}" type="button">
          <strong>${escapeHtml(v.name)}</strong>
          <span class="vehicle-card-meta">${escapeHtml(v.summary)}</span>
          <div class="vehicle-card-badges">
            <span class="prov-tag simulated">Simulated</span>
            <span class="prov-tag ${v.identity_complete ? "provider_reported" : "unavailable"}">
              ${v.identity_complete ? "Full ID" : "Unknown ID"}
            </span>
            <span class="prov-tag provider_reported">${v.supported_sensor_count}/11 sensors</span>
          </div>
        </button>`;
      })
      .join("");

    ["vehicle-cards-grid-profile", "vehicle-cards-grid-controls"].forEach((id) => {
      const container = $(id);
      if (!container) return;
      container.innerHTML = html;
      container.querySelectorAll(".vehicle-card-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          apiPost("/api/control/vehicle", { vehicle_id: btn.dataset.vehicleId }).catch(console.error);
        });
      });
    });
  }

  function syncManualForm(manual) {
    const key = JSON.stringify(manual || {});
    if (key === state.lastRenderedManualKey) return;
    if (document.activeElement && document.activeElement.closest("#manual-vehicle-form")) return;
    state.lastRenderedManualKey = key;
    $("input-vin").value = manual?.vin || "";
    $("input-manufacturer").value = manual?.manufacturer || "";
    $("input-model").value = manual?.model || "";
    $("input-year").value = manual?.year || "";
    $("input-engine").value = manual?.engine || "";
    $("input-variant").value = manual?.variant || "";
    $("input-notes").value = manual?.notes || "";
  }

  function renderVehicleProfile(vehicle) {
    const fields = [vehicle.vin, vehicle.manufacturer, vehicle.model, vehicle.year, vehicle.engine, vehicle.variant];

    const displayWithSim = vehicle.connected
      ? `${vehicle.display_name}${vehicle.is_simulated ? " (Simulated)" : ""}`
      : "No vehicle connected";

    $("strip-vehicle-name").textContent = displayWithSim;
    const vinText = vehicle.vin.value || vehicle.vin.fallback_text;
    const makeText = vehicle.manufacturer.value || vehicle.manufacturer.fallback_text;
    const engText = vehicle.engine.value || vehicle.engine.fallback_text;
    $("strip-vehicle-meta").textContent = vehicle.connected
      ? `VIN: ${vinText} · Manufacturer: ${makeText} · Engine: ${engText}${vehicle.has_user_provided_fields ? " · Includes user-provided details" : ""}`
      : "No vehicle data provider connected. Start simulation mode to pick a simulated vehicle.";

    $("profile-display-name").textContent = displayWithSim;
    $("profile-capability-note").textContent = vehicle.capability_note;

    const pBadge = $("profile-source-badge");
    if (!vehicle.connected) {
      pBadge.textContent = "STANDBY";
      pBadge.className = "pill pill-source source-standby";
    } else if (vehicle.is_simulated) {
      pBadge.textContent = "SIMULATED";
      pBadge.className = "pill pill-source";
    } else if (vehicle.source_type === "imported") {
      pBadge.textContent = "IMPORTED";
      pBadge.className = "pill pill-source source-imported";
    } else {
      pBadge.textContent = "LIVE";
      pBadge.className = "pill pill-source source-live";
    }

    $("vehicle-identity-grid").innerHTML = fields
      .map((f) => {
        const displayVal = f.value || f.fallback_text;
        return `
        <div class="id-field-card">
          <div class="id-field-top">
            <span class="id-field-label">${escapeHtml(f.label)}</span>
            <span class="prov-tag ${escapeHtml(f.source)}">${escapeHtml(provLabel(f.source))}</span>
          </div>
          <div class="id-field-value ${f.value ? "" : "unknown"}">${escapeHtml(displayVal)}</div>
          <span class="metric-note">${escapeHtml(f.note || (f.value ? "" : "Not reported by provider"))}</span>
        </div>`;
      })
      .join("");

    const supportedSet = new Set(vehicle.supported_sensors || []);
    $("capability-count-chip").textContent = `${supportedSet.size} / ${SENSOR_ORDER.length} supported`;
    $("capability-chips").innerHTML = SENSOR_ORDER.map((key) => {
      const ok = supportedSet.has(key);
      return `<span class="cap-chip ${ok ? "supported" : "unsupported"}">${ok ? "✓ " : "✕ "}${escapeHtml(SENSOR_LABELS[key] || key)}</span>`;
    }).join("");
  }

  // ==================== Main Snapshot Render ====================
  function renderSnapshot(snapshot) {
    state.latestSnapshot = snapshot;
    const { provider, vehicle, manual_vehicle_details, frame, health, session, insights } = snapshot;
    const connState = provider.connection_state;
    const connected = Boolean(vehicle.connected && provider.running);

    // Header subtitle (overview shows vehicle name or "No vehicle connected")
    if (state.activeView === "overview") {
      $("page-subtitle").textContent = connected
        ? `${vehicle.display_name}${vehicle.is_simulated ? " (Simulated)" : ""}`
        : "No vehicle connected";
    }

    // Header pills & chips
    const vPill = $("vehicle-pill");
    vPill.textContent = connected ? vehicle.display_name : "No vehicle connected";
    vPill.className = connected ? "pill pill-vehicle" : "pill pill-vehicle disconnected";

    const sourcePill = $("source-pill");
    if (!connected) {
      sourcePill.textContent = "STANDBY";
      sourcePill.className = "pill pill-source source-standby";
    } else {
      sourcePill.textContent = provider.source_type.toUpperCase();
      sourcePill.className = `pill pill-source source-${provider.source_type}`;
    }

    const connPill = $("conn-pill");
    connPill.className = `pill pill-conn ${connState}`;
    const connLabels = {
      connected: "Connected",
      stale: "Data Stale",
      disconnected: "Disconnected",
      stopped: "No Vehicle",
    };
    $("conn-label").textContent = connLabels[connState] || connState;

    const age = provider.data_freshness_s;
    $("freshness-chip").textContent = connected && age !== null && age !== undefined ? `Age: ${age.toFixed(1)}s` : "Age: —";
    $("updated-chip").textContent = connected ? `Updated: ${formatShortTime(provider.last_updated_iso)}` : "Updated: —";

    // Status banner
    const banner = $("status-banner");
    const bannerText = $("banner-text");
    banner.className = "status-banner";
    if (!connected) {
      banner.classList.add("banner-stopped");
      bannerText.textContent =
        "No vehicle connected — start simulation mode with any vehicle profile or connect an authorized read-only provider.";
    } else if (connState === "disconnected") {
      banner.classList.add("banner-warning");
      bannerText.textContent = "Connection interrupted — live readings paused. Session distance/fuel estimates exclude dropouts.";
    } else if (connState === "stale") {
      banner.classList.add("banner-warning");
      bannerText.textContent = "Telemetry data is stale — last received values shown until fresh packets arrive.";
    } else if (provider.source_type === "imported") {
      bannerText.textContent = `Imported sample readings active for ${vehicle.display_name} (in-memory only — not saved to disk).`;
    } else {
      const sName = provider.scenario_name ? ` · ${provider.scenario_name}` : "";
      const resetNote = provider.last_session_reset_reason ? ` — ${provider.last_session_reset_reason}` : "";
      bannerText.textContent = `Simulation mode active: ${vehicle.display_name}${sName} (all readings & identity are simulated)${resetNote}`;
    }

    // Update dynamic redline arc when vehicle changes
    if (vehicle.redline_rpm && vehicle.redline_rpm !== state.currentRedlineRpm) {
      updateRpmRedline(vehicle.redline_rpm);
    }

    // Gauges
    const sensors = frame?.sensors || {};
    updateGauge({
      reading: connected ? sensors.speed_kmh : null,
      maxVal: 200,
      arcId: "speed-arc",
      needleId: "speed-needle",
      valueId: "speed-value",
      tagId: "speed-state-tag",
      connState,
      isRpm: false,
    });
    updateGauge({
      reading: connected ? sensors.rpm : null,
      maxVal: 7000,
      arcId: "rpm-arc",
      needleId: "rpm-needle",
      valueId: "rpm-value",
      tagId: "rpm-state-tag",
      connState,
      isRpm: true,
    });

    $("speed-max-mini").textContent = session.max_speed_kmh !== null ? `${session.max_speed_kmh.toFixed(1)} km/h` : "—";
    $("speed-avg-mini").textContent = session.avg_speed_kmh !== null ? `${session.avg_speed_kmh.toFixed(1)} km/h` : "—";
    $("rpm-max-mini").textContent = session.max_rpm !== null ? `${Math.round(session.max_rpm)}` : "—";
    $("rpm-avg-mini").textContent = session.avg_rpm !== null ? `${Math.round(session.avg_rpm)}` : "—";

    // Overview status summary
    const ovSev = $("overview-severity-badge");
    ovSev.className = severityBadgeClass(health.overall_severity);
    ovSev.textContent = connected ? health.overall_severity : "Standby";
    $("overview-op-status").textContent = health.operating_status;
    $("overview-op-detail").textContent = health.status_detail;
    $("overview-sensors-online").textContent = connected
      ? `${health.available_sensor_count} / ${health.supported_sensor_count}`
      : "0 / 0";
    $("overview-dtc-count").textContent = String(health.dtcs.length);
    $("overview-session-time").textContent = formatDuration(session.session_duration_s);
    $("overview-distance").textContent =
      session.estimated_distance_km !== null ? `${session.estimated_distance_km.toFixed(2)} km` : "—";

    // Keep dropdowns & cards synced
    const vSel = $("vehicle-select-quick");
    if (vSel && provider.vehicle_id && vSel.value !== provider.vehicle_id) {
      vSel.value = provider.vehicle_id;
    }
    const quickSel = $("scenario-select-quick");
    if (quickSel && provider.scenario && quickSel.value !== provider.scenario) {
      quickSel.value = provider.scenario;
    }
    document.querySelectorAll(".scenario-btn").forEach((btn) => {
      btn.classList.toggle("active", connected && btn.dataset.scenarioId === provider.scenario && provider.source_type === "simulated");
    });

    renderVehicleCards(provider.vehicle_id, connected, provider.source_type);
    renderVehicleProfile(vehicle);
    syncManualForm(manual_vehicle_details);

    // Metric cards
    updateMetricCards(frame, connState, connected);

    // Overview insights preview
    renderInsightsInto("overview-insights-list", insights.items, 3);

    // Health nav badge
    const navBadge = $("nav-health-badge");
    const hasAlert = connected && (health.dtcs.length > 0 || health.overall_severity === "warning" || health.overall_severity === "attention");
    navBadge.classList.toggle("hidden", !hasAlert);
    navBadge.textContent = health.dtcs.length ? String(health.dtcs.length) : "!";

    // Charts
    updateCharts(snapshot);

    // Vehicle Health View
    const hSev = $("health-severity-badge");
    hSev.className = severityBadgeClass(health.overall_severity);
    hSev.textContent = connected ? health.overall_severity : "Standby";
    $("health-op-status").textContent = health.operating_status;
    $("health-op-detail").textContent = health.status_detail;
    $("health-disclaimer").textContent = health.disclaimer;

    const attBox = $("attention-box");
    const attList = $("attention-list");
    if (health.attention_items.length) {
      attBox.classList.remove("hidden");
      attList.innerHTML = health.attention_items.map((a) => `<li>${escapeHtml(a)}</li>`).join("");
    } else {
      attBox.classList.add("hidden");
      attList.innerHTML = "";
    }

    $("temp-trends-list").innerHTML = health.temperature_trends
      .map(
        (t) => `
      <div class="trend-card">
        <span class="stat-label">${escapeHtml(t.label)}</span>
        <div class="stat-value ${t.current_value === null ? "na-text" : ""}">
          ${t.current_value !== null ? `${t.current_value.toFixed(1)} °C` : "Not available"}
        </div>
        <span class="trend-arrow ${escapeHtml(t.direction)}">
          ${t.direction === "rising" ? "▲ Rising" : t.direction === "falling" ? "▼ Cooling" : t.direction === "stable" ? "● Stable" : "Not available"}
          ${t.delta_recent !== null && t.direction !== "unavailable" ? ` (${t.delta_recent >= 0 ? "+" : ""}${t.delta_recent.toFixed(1)} °C)` : ""}
        </span>
      </div>`
      )
      .join("");

    $("thresholds-grid").innerHTML = health.threshold_checks
      .map(
        (c) => `
      <div class="threshold-item ${escapeHtml(c.status)}">
        <div class="card-header" style="margin-bottom:4px">
          <strong>${escapeHtml(c.label)}</strong>
          <span class="${severityBadgeClass(c.status)}">${escapeHtml(c.status)}</span>
        </div>
        <div class="metric-value ${c.value === null ? "na-text" : ""}" style="font-size:1.25rem">
          ${c.value !== null ? `${c.value.toFixed(c.metric === "rpm" ? 0 : c.metric === "battery_voltage_v" ? 2 : 1)} ${escapeHtml(c.unit)}` : "Not available"}
        </div>
        <div class="muted" style="font-size:0.84rem">${escapeHtml(c.message)}</div>
        <div class="metric-note">${escapeHtml(c.threshold_note)} · Samples: ${c.sustained_samples}/${c.required_samples}</div>
      </div>`
      )
      .join("");

    $("dtc-summary-chip").textContent = health.dtcs.length ? `${health.dtcs.length} code(s) reported` : "None reported";
    const dtcEl = $("dtc-list");
    if (!health.dtcs.length) {
      dtcEl.innerHTML = `<p class="muted">${connected ? "No diagnostic trouble codes are currently reported by the active provider." : "No vehicle connected."}</p>`;
    } else {
      dtcEl.innerHTML = health.dtcs
        .map(
          (d) => `
        <div class="dtc-card ${escapeHtml(d.severity)}">
          <div class="dtc-header">
            <span class="dtc-code">${escapeHtml(d.code)}</span>
            <strong>${escapeHtml(d.title)}</strong>
            <span class="${severityBadgeClass(d.severity)}">${escapeHtml(d.severity)}</span>
          </div>
          <p style="margin:0 0 6px">${escapeHtml(d.description)}</p>
          <p class="muted" style="font-size:0.86rem"><strong>Guidance:</strong> ${escapeHtml(d.guidance)}</p>
        </div>`
        )
        .join("");
    }

    $("availability-ratio-chip").textContent = connected
      ? `${health.available_sensor_count}/${health.supported_sensor_count} supported (${health.availability_ratio_pct}%)`
      : "0 / 0 supported";
    $("sensor-table-body").innerHTML = SENSOR_ORDER.map((key) => {
      const r = sensors[key];
      const supported = r ? r.supported : false;
      const available = connected && r && r.available && r.value !== null;
      const badge = !connected
        ? `<span class="sev-badge info">Standby</span>`
        : !supported
        ? `<span class="sev-badge info">Unsupported</span>`
        : available
        ? `<span class="sev-badge">Available</span>`
        : `<span class="sev-badge attention">Missing</span>`;
      return `
        <tr>
          <td><strong>${escapeHtml(r?.label || SENSOR_LABELS[key] || key)}</strong></td>
          <td style="font-family:var(--font-mono)">${available ? `${escapeHtml(formatSensorValue(r))} ${escapeHtml(r.unit)}` : "Not available"}</td>
          <td>${badge}</td>
          <td>${escapeHtml(connected && r ? r.quality : "unavailable")}</td>
          <td class="wrap-cell">${escapeHtml(!connected ? "No vehicle connected" : (r?.reason || (available ? "Valid reading" : "No reading received")))}</td>
        </tr>`;
    }).join("");

    // Session Stats View
    $("session-vehicle-subtitle").textContent = `Vehicle: ${session.vehicle_label} · Resets automatically when the connected vehicle changes.`;
    const statItems = [
      { label: "Session Duration", val: formatDuration(session.session_duration_s), na: false },
      {
        label: "Estimated Distance",
        val: session.estimated_distance_km !== null ? `${session.estimated_distance_km.toFixed(3)} km` : "Not available",
        na: session.estimated_distance_km === null,
      },
      {
        label: "Average Speed",
        val: session.avg_speed_kmh !== null ? `${session.avg_speed_kmh.toFixed(1)} km/h` : "Not available",
        na: session.avg_speed_kmh === null,
      },
      {
        label: "Maximum Speed",
        val: session.max_speed_kmh !== null ? `${session.max_speed_kmh.toFixed(1)} km/h` : "Not available",
        na: session.max_speed_kmh === null,
      },
      {
        label: "Average RPM",
        val: session.avg_rpm !== null ? `${Math.round(session.avg_rpm)} RPM` : "Not available",
        na: session.avg_rpm === null,
      },
      {
        label: "Maximum RPM",
        val: session.max_rpm !== null ? `${Math.round(session.max_rpm)} RPM` : "Not available",
        na: session.max_rpm === null,
      },
      { label: "Idle Duration", val: formatDuration(session.idle_duration_s), na: false },
      {
        label: "Estimated Fuel Used",
        val: session.estimated_fuel_used_l !== null ? `${session.estimated_fuel_used_l.toFixed(3)} L` : "Not available",
        na: session.estimated_fuel_used_l === null,
      },
    ];
    $("session-stats-grid").innerHTML = statItems
      .map(
        (s) => `
      <div class="stat-card">
        <span class="stat-label">${escapeHtml(s.label)}</span>
        <span class="stat-value ${s.na ? "na-text" : ""}">${escapeHtml(s.val)}</span>
      </div>`
      )
      .join("");

    $("rpm-bands-list").innerHTML = session.rpm_bands
      .map(
        (b) => `
      <div class="band-row">
        <div class="band-label-row">
          <span>${escapeHtml(b.label)}</span>
          <span style="font-family:var(--font-mono)">${b.seconds.toFixed(1)}s (${b.percentage.toFixed(1)}%)</span>
        </div>
        <div class="band-bar-bg">
          <div class="band-bar-fill" style="width:${Math.min(100, b.percentage)}%"></div>
        </div>
      </div>`
      )
      .join("");

    $("session-notes-panel").innerHTML = `
      <div><strong>Valid samples:</strong> ${session.valid_samples}</div>
      <div><strong>Missing / dropped ticks:</strong> ${session.missing_samples}</div>
      <div><strong>Interrupted time:</strong> ${session.interrupted_seconds.toFixed(1)} s</div>
      <div><strong>Fuel estimate note:</strong> <span class="muted">${escapeHtml(session.fuel_estimate_note)}</span></div>
      ${provider.last_session_reset_reason ? `<div><strong>Last reset:</strong> <span class="muted">${escapeHtml(provider.last_session_reset_reason)}</span></div>` : ""}
      <p class="disclaimer">${escapeHtml(session.estimates_disclaimer)}</p>
    `;

    // Full Insights View
    renderInsightsInto("full-insights-list", insights.items);

    // Controls View connection details
    $("connection-details").innerHTML = `
      <div class="mini-stat"><span class="mini-label">Active Vehicle</span><strong>${escapeHtml(connected ? vehicle.display_name : "No vehicle connected")}</strong></div>
      <div class="mini-stat"><span class="mini-label">Source Type</span><strong>${escapeHtml(connected ? provider.source_type : "none")}</strong></div>
      <div class="mini-stat"><span class="mini-label">Link State</span><strong>${escapeHtml(connState)}</strong></div>
      <div class="mini-stat"><span class="mini-label">Sample Rate</span><strong>${(1 / provider.sample_interval_s).toFixed(1)} Hz</strong></div>
    `;
  }

  function scheduleRender(snapshot) {
    state.pendingSnapshot = snapshot;
    if (state.rafScheduled) return;
    state.rafScheduled = true;
    window.requestAnimationFrame(() => {
      state.rafScheduled = false;
      if (state.pendingSnapshot) {
        const snap = state.pendingSnapshot;
        state.pendingSnapshot = null;
        renderSnapshot(snap);
      }
    });
  }

  // ==================== API & WebSocket ====================
  async function apiRequest(method, url, body = null) {
    const opts = { method, headers: { "Content-Type": "application/json" } };
    if (body !== null) opts.body = JSON.stringify(body);
    const res = await fetch(url, opts);
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(err.detail || "Request failed");
    }
    const snap = await res.json();
    scheduleRender(snap);
    return snap;
  }

  const apiPost = (url, body = null) => apiRequest("POST", url, body);
  const apiDelete = (url) => apiRequest("DELETE", url);

  async function loadCatalogs() {
    try {
      const [vRes, sRes] = await Promise.all([fetch("/api/vehicles"), fetch("/api/scenarios")]);
      if (vRes.ok) {
        state.vehicles = await vRes.json();
        const vSel = $("vehicle-select-quick");
        if (vSel) {
          vSel.innerHTML = state.vehicles
            .map((v) => `<option value="${escapeHtml(v.id)}">${escapeHtml(v.name)}</option>`)
            .join("");
        }
      }
      if (sRes.ok) {
        state.scenarios = await sRes.json();
        const quickSel = $("scenario-select-quick");
        if (quickSel) {
          quickSel.innerHTML = state.scenarios
            .map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.name)}</option>`)
            .join("");
        }
        const grid = $("scenario-buttons-grid");
        if (grid) {
          grid.innerHTML = state.scenarios
            .map(
              (s) => `
            <button class="scenario-btn" data-scenario-id="${escapeHtml(s.id)}" type="button">
              <strong>${escapeHtml(s.name)}</strong>
              <span>${escapeHtml(s.description)}</span>
            </button>`
            )
            .join("");
          grid.querySelectorAll(".scenario-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
              apiPost("/api/control/scenario", { scenario: btn.dataset.scenarioId }).catch(console.error);
            });
          });
        }
      }
    } catch (err) {
      console.error("Failed to load catalogs:", err);
    }
  }

  function connectWebSocket() {
    if (state.reconnectTimer) {
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = null;
    }
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${window.location.host}/ws/telemetry`);
    state.ws = ws;

    ws.onopen = () => {
      state.reconnectDelayMs = 1000;
    };
    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        if (data && data.provider) scheduleRender(data);
      } catch (err) {
        console.error("WebSocket parse error:", err);
      }
    };
    ws.onclose = () => {
      const connPill = $("conn-pill");
      if (connPill) connPill.className = "pill pill-conn disconnected";
      const label = $("conn-label");
      if (label) label.textContent = "Reconnecting…";
      state.reconnectTimer = setTimeout(() => {
        state.reconnectDelayMs = Math.min(8000, state.reconnectDelayMs * 1.5);
        connectWebSocket();
      }, state.reconnectDelayMs);
    };
    ws.onerror = () => ws.close();
  }

  async function fetchInitialState() {
    try {
      const res = await fetch("/api/state");
      if (res.ok) scheduleRender(await res.json());
    } catch (err) {
      console.error("Initial state fetch error:", err);
    }
  }

  // ==================== Events ====================
  function bindEvents() {
    document.querySelectorAll(".nav-btn, .bottom-nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });
    document.querySelectorAll("[data-jump-view]").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.jumpView));
    });

    $("theme-toggle-sidebar")?.addEventListener("click", toggleTheme);
    $("theme-toggle-top")?.addEventListener("click", toggleTheme);

    const doStart = () => {
      const vId = $("vehicle-select-quick")?.value || undefined;
      apiPost("/api/control/start", { provider: "simulator", vehicle_id: vId }).catch(console.error);
    };
    const doStop = () => apiPost("/api/control/stop").catch(console.error);
    const doReset = () => apiPost("/api/control/reset").catch(console.error);

    $("quick-start-btn")?.addEventListener("click", doStart);
    $("ctrl-start-btn")?.addEventListener("click", doStart);
    $("quick-stop-btn")?.addEventListener("click", doStop);
    $("ctrl-stop-btn")?.addEventListener("click", doStop);
    $("quick-reset-btn")?.addEventListener("click", doReset);
    $("ctrl-reset-btn")?.addEventListener("click", doReset);
    $("session-reset-btn")?.addEventListener("click", doReset);

    $("vehicle-select-quick")?.addEventListener("change", (e) => {
      apiPost("/api/control/vehicle", { vehicle_id: e.target.value }).catch(console.error);
    });

    $("scenario-select-quick")?.addEventListener("change", (e) => {
      apiPost("/api/control/scenario", { scenario: e.target.value }).catch(console.error);
    });

    document.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.chartWindowSec = Number(btn.dataset.window);
        document.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
        if (state.latestSnapshot) updateCharts(state.latestSnapshot);
      });
    });

    $("charts-pause-btn")?.addEventListener("click", (e) => {
      state.chartsPaused = !state.chartsPaused;
      e.currentTarget.textContent = state.chartsPaused ? "Resume Charts" : "Pause Charts";
      if (!state.chartsPaused && state.latestSnapshot) updateCharts(state.latestSnapshot);
    });

    // Optional manual user-provided vehicle details (in-memory only)
    $("manual-vehicle-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        vin: $("input-vin").value.trim() || null,
        manufacturer: $("input-manufacturer").value.trim() || null,
        model: $("input-model").value.trim() || null,
        year: $("input-year").value.trim() || null,
        engine: $("input-engine").value.trim() || null,
        variant: $("input-variant").value.trim() || null,
        notes: $("input-notes").value.trim() || null,
      };
      const statusEl = $("manual-form-status");
      try {
        await apiPost("/api/vehicle/details", payload);
        statusEl.textContent = "Applied in memory. Missing fields now display as User-provided (provider values always take priority).";
      } catch (err) {
        statusEl.textContent = `Error: ${err.message}`;
      }
    });

    $("clear-manual-btn")?.addEventListener("click", async () => {
      const statusEl = $("manual-form-status");
      try {
        state.lastRenderedManualKey = "";
        await apiDelete("/api/vehicle/details");
        statusEl.textContent = "Manual user-provided details cleared.";
      } catch (err) {
        statusEl.textContent = `Error: ${err.message}`;
      }
    });

    // In-memory JSON sample import
    $("import-file-input")?.addEventListener("change", async (e) => {
      const file = e.target.files?.[0];
      const msgEl = $("import-status-msg");
      if (!file) return;
      try {
        const text = await file.text();
        const parsed = JSON.parse(text);
        const frames = Array.isArray(parsed) ? parsed : parsed.frames;
        const vehicleMeta = !Array.isArray(parsed) && parsed.vehicle ? parsed.vehicle : null;
        if (!Array.isArray(frames) || !frames.length) {
          throw new Error("Expected a non-empty JSON array of frames or { vehicle, frames }.");
        }
        await apiPost("/api/provider/import", { frames, vehicle: vehicleMeta, start_immediately: true });
        msgEl.textContent = `Loaded ${frames.length} sample frame(s) into memory (not saved to disk).`;
      } catch (err) {
        msgEl.textContent = `Import error: ${err.message}`;
      }
      e.target.value = "";
    });

    $("load-demo-import-btn")?.addEventListener("click", async () => {
      const msgEl = $("import-status-msg");
      const demoFrames = [
        { speed_kmh: 34, rpm: 1700, coolant_temp_c: 88.5, engine_load_pct: 32, throttle_pct: 18, battery_voltage_v: 14.1, fuel_level_pct: 61 },
        { speed_kmh: 49, rpm: 2050, coolant_temp_c: 89.0, engine_load_pct: 39, throttle_pct: 25, battery_voltage_v: 14.2, fuel_level_pct: 60.9 },
        { speed_kmh: 64, rpm: 2300, coolant_temp_c: 89.8, engine_load_pct: 44, throttle_pct: 30, battery_voltage_v: 14.2, fuel_level_pct: 60.9 },
      ];
      try {
        await apiPost("/api/provider/import", {
          vehicle: { manufacturer: "Mazda", model: "3", year: "2020", engine: "2.0L Petrol" },
          frames: demoFrames,
          start_immediately: true,
        });
        msgEl.textContent = "Playing 3 imported demo frames (Mazda 3, partial ID, 7/11 sensors detected).";
      } catch (err) {
        msgEl.textContent = `Import error: ${err.message}`;
      }
    });

    window.addEventListener("resize", () => {
      if (state.usingFallbackCharts) {
        Object.values(state.charts).forEach((entry) => {
          if (entry.type === "canvas") drawFallbackCanvas(entry);
        });
      }
    });
  }

  async function boot() {
    initGauges();
    initMetricCards();
    initCharts();
    bindEvents();
    await loadCatalogs();
    await fetchInitialState();
    connectWebSocket();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
