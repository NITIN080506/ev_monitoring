(() => {
  const $ = (id) => document.getElementById(id);

  let audioCtx = null;
  let lastBeepTime = 0;
  let simRunning = true;

  function ensureAudioCtx() {
    if (!audioCtx && (window.AudioContext || window.webkitAudioContext)) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      audioCtx = new Ctx();
    }
    if (audioCtx && audioCtx.state === "suspended") {
      audioCtx.resume().catch(() => {});
    }
  }

  function playBuzzer(severity) {
    const now = Date.now();
    const interval = severity === "CRITICAL" ? 950 : 2400;
    if (now - lastBeepTime < interval) return;
    lastBeepTime = now;

    if (!audioCtx || audioCtx.state !== "running") return;
    try {
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.type = severity === "CRITICAL" ? "sawtooth" : "sine";
      osc.frequency.value = severity === "CRITICAL" ? 880 : 620;
      gain.gain.setValueAtTime(0.05, audioCtx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + 0.18);
      osc.connect(gain);
      gain.connect(audioCtx.destination);
      osc.start();
      osc.stop(audioCtx.currentTime + 0.19);
    } catch (_) {
      // Ignore audio errors if blocked by browser autoplay policy
    }
  }

  // Unlock Web Audio on first user click
  document.addEventListener("click", ensureAudioCtx, { once: true });

  async function postJSON(url, payload = {}) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    return { ok: res.ok, data };
  }

  function drawDualChart(canvas, history, seriesA, seriesB) {
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(320, Math.floor(rect.width));
    const h = 220;
    if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
      canvas.width = w * dpr;
      canvas.height = h * dpr;
    }

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const pad = { top: 18, right: 48, bottom: 24, left: 48 };
    const pw = w - pad.left - pad.right;
    const ph = h - pad.top - pad.bottom;

    // Grid lines
    ctx.strokeStyle = "rgba(148, 163, 184, 0.12)";
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = pad.top + (ph * i) / 4;
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(w - pad.right, y);
      ctx.stroke();
    }

    // Axis labels
    ctx.font = "11px Consolas, monospace";
    for (let i = 0; i <= 4; i++) {
      const frac = 1 - i / 4;
      const y = pad.top + (ph * i) / 4 + 4;
      const valA = seriesA.min + frac * (seriesA.max - seriesA.min);
      const valB = seriesB.min + frac * (seriesB.max - seriesB.min);
      ctx.fillStyle = seriesA.color;
      ctx.textAlign = "right";
      ctx.fillText(valA.toFixed(1), pad.left - 6, y);

      ctx.fillStyle = seriesB.color;
      ctx.textAlign = "left";
      ctx.fillText(valB.toFixed(1), w - pad.right + 6, y);
    }

    if (!history || history.length < 2) {
      ctx.fillStyle = "#64748b";
      ctx.textAlign = "center";
      ctx.fillText("Collecting live telemetry...", w / 2, h / 2);
      return;
    }

    // Optional threshold line for Series A
    if (typeof seriesA.warnLine === "number") {
      const yWarn = pad.top + ph * (1 - (seriesA.warnLine - seriesA.min) / (seriesA.max - seriesA.min));
      if (yWarn >= pad.top && yWarn <= pad.top + ph) {
        ctx.save();
        ctx.setLineDash([5, 4]);
        ctx.strokeStyle = "rgba(245, 158, 11, 0.5)";
        ctx.beginPath();
        ctx.moveTo(pad.left, yWarn);
        ctx.lineTo(w - pad.right, yWarn);
        ctx.stroke();
        ctx.restore();
      }
    }

    function plotSeries(cfg) {
      ctx.save();
      ctx.strokeStyle = cfg.color;
      ctx.lineWidth = 2.2;
      ctx.lineJoin = "round";
      ctx.beginPath();
      history.forEach((row, idx) => {
        const x = pad.left + (pw * idx) / (history.length - 1);
        const raw = Number(row[cfg.key]);
        const clamped = Math.max(cfg.min, Math.min(cfg.max, raw));
        const y = pad.top + ph * (1 - (clamped - cfg.min) / (cfg.max - cfg.min));
        if (idx === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
      ctx.restore();
    }

    plotSeries(seriesA);
    plotSeries(seriesB);

    // X-axis start/end timestamps
    ctx.fillStyle = "#64748b";
    ctx.font = "10px Consolas, monospace";
    ctx.textAlign = "left";
    ctx.fillText(history[0].timestamp.slice(11), pad.left, h - 6);
    ctx.textAlign = "right";
    ctx.fillText(history[history.length - 1].timestamp.slice(11), w - pad.right, h - 6);
  }

  function updateUI(state) {
    const s = state.latest;
    if (!s) return;

    // LEDs & Status Badge
    const status = s.status || "NORMAL";
    $("led-green").classList.toggle("on", status === "NORMAL");
    $("led-amber").classList.toggle("on", status === "WARNING");
    $("led-red").classList.toggle("on", status === "CRITICAL");

    const badge = $("overall-badge");
    badge.textContent = status;
    badge.className = `badge ${status.toLowerCase()}`;

    // Contactor / Load Cutoff
    const pill = $("contactor-pill");
    const resetBtn = $("btn-reset-relay");
    if (s.relay_closed) {
      pill.classList.remove("tripped");
      $("contactor-text").textContent = "LOAD: CONNECTED";
      resetBtn.disabled = true;
    } else {
      pill.classList.add("tripped");
      $("contactor-text").textContent = "LOAD: CUTOFF TRIPPED";
      resetBtn.disabled = false;
    }

    // Buzzer button + sound
    const muteBtn = $("btn-mute-buzzer");
    muteBtn.textContent = s.buzzer_muted ? "🔇 Buzzer: MUTED" : "🔊 Buzzer: ON";
    if (s.buzzer_active) {
      playBuzzer(status);
    }

    // Alert Banner
    const banner = $("alert-banner");
    if (s.alerts && s.alerts.length > 0) {
      banner.classList.remove("hidden");
      banner.classList.toggle("critical", status === "CRITICAL");
      $("alert-banner-title").textContent = `${status} (${s.alerts.length})`;
      $("alert-banner-msg").textContent = s.alerts.map((a) => a.message).join(" • ");
      $("alert-banner-cutoff").textContent = s.relay_closed ? "Contactor Closed" : "Auto Cutoff Active (0A)";
    } else if (!s.relay_closed) {
      banner.classList.remove("hidden");
      banner.classList.add("critical");
      $("alert-banner-title").textContent = "LOAD DISCONNECTED";
      $("alert-banner-msg").textContent = s.cutoff_reason || "Safety latch open. Click 'Reconnect Load' when safe.";
      $("alert-banner-cutoff").textContent = "Latch Open";
    } else {
      banner.classList.add("hidden");
    }

    // SOC Gauge
    const soc = Math.max(0, Math.min(100, Number(s.soc_pct)));
    const circumference = 2 * Math.PI * 74; // ~465
    const arc = $("soc-arc");
    arc.style.strokeDasharray = `${circumference}`;
    arc.style.strokeDashoffset = `${circumference * (1 - soc / 100)}`;
    arc.style.stroke = soc <= 15 ? "#ef4444" : soc <= 35 ? "#f59e0b" : "#10b981";

    $("val-soc").textContent = `${soc.toFixed(1)}%`;
    const totalWh = state.pack.nominal_voltage * state.pack.capacity_ah;
    $("val-energy").textContent = `${((soc / 100) * totalWh).toFixed(1)} Wh est.`;
    $("val-ocv").textContent = `${Number(s.ocv_est_v).toFixed(2)} V`;
    $("val-mode").textContent = s.mode;

    // Voltage
    $("val-voltage").innerHTML = `${Number(s.voltage_v).toFixed(2)} <small>V</small>`;
    $("val-cell-v").textContent = `${Number(s.per_cell_avg_v).toFixed(2)} V`;
    const vPct = Math.max(0, Math.min(100, ((s.voltage_v - 8.5) / (13.0 - 8.5)) * 100));
    $("bar-voltage").style.width = `${vPct}%`;

    // Current & Power
    $("val-current").innerHTML = `${Number(s.current_a).toFixed(2)} <small>A</small>`;
    $("val-power").textContent = `${Number(s.power_w).toFixed(1)} W`;
    $("flow-direction").textContent =
      Math.abs(s.current_a) < 0.12 ? "STANDBY" : s.current_a < 0 ? "CHARGING" : "DISCHARGING";

    // Temperature
    $("val-temp").innerHTML = `${Number(s.temperature_c).toFixed(1)} <small>°C</small>`;
    $("val-temp-rate").textContent = `${Number(s.temp_rate_c_per_s).toFixed(2)} °C/s`;
    const tPct = Math.max(0, Math.min(100, (s.temperature_c / 65.0) * 100));
    $("bar-temp").style.width = `${tPct}%`;

    // Anomaly Score
    $("val-anomaly-score").innerHTML = `${Number(s.anomaly_score).toFixed(1)} <small>/100</small>`;
    $("bar-anomaly").style.width = `${Math.min(100, Number(s.anomaly_score))}%`;
    $("val-anomaly-flag").textContent = s.is_anomaly ? "ANOMALY DETECTED" : "Normal";
    $("val-anomaly-flag").style.color = s.is_anomaly ? "#f87171" : "#34d399";
    $("val-anomaly-count").textContent = state.stats.anomaly_count;

    // Simulator state buttons
    simRunning = state.simulator.running;
    const simPill = $("sim-status-pill");
    simPill.textContent = simRunning ? "RUNNING" : "PAUSED";
    simPill.className = `pill-mini ${simRunning ? "live" : "paused"}`;
    $("btn-pause-sim").textContent = simRunning ? "⏸ Pause Sim" : "▶ Resume Sim";

    document.querySelectorAll(".mode-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === state.simulator.mode);
    });
    document.querySelectorAll(".fault-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.fault === state.simulator.active_fault);
    });

    // Charts
    drawDualChart(
      $("chart-vc"),
      state.history,
      { key: "voltage_v", min: 8.0, max: 13.5, color: "#38bdf8", warnLine: state.thresholds.overvoltage_warn },
      { key: "current_a", min: -3.5, max: 6.0, color: "#a78bfa" }
    );
    drawDualChart(
      $("chart-ts"),
      state.history,
      { key: "temperature_c", min: 15, max: 65, color: "#f59e0b", warnLine: state.thresholds.overtemp_warn },
      { key: "soc_pct", min: 0, max: 100, color: "#10b981" }
    );

    // Event log table
    const tbody = $("events-tbody");
    if (state.events && state.events.length > 0) {
      tbody.innerHTML = state.events
        .map(
          (ev) => `
          <tr>
            <td>${ev.timestamp.slice(11)}</td>
            <td><span class="tag ${ev.event_type}">${ev.event_type}</span></td>
            <td>${ev.message}</td>
            <td>${Number(ev.voltage_v).toFixed(2)}V / ${Number(ev.current_a).toFixed(2)}A / ${Number(ev.temperature_c).toFixed(1)}°C</td>
          </tr>`
        )
        .join("");
    } else {
      tbody.innerHTML = '<tr><td colspan="4" class="muted">No alerts or cutoff events recorded yet.</td></tr>';
    }

    // Summary stats
    $("st-samples").textContent = state.stats.total_readings;
    $("st-avg-v").textContent = `${Number(state.stats.avg_voltage_v).toFixed(2)} V`;
    $("st-peak-i").textContent = `${Number(state.stats.peak_current_a).toFixed(2)} A`;
    $("st-max-t").textContent = `${Number(state.stats.max_temp_c).toFixed(1)} °C`;
    $("st-crit").textContent = state.stats.critical_events;
    $("st-anom").textContent = state.stats.anomaly_count;
  }

  async function refreshState() {
    try {
      const res = await fetch("/api/state?limit=60");
      if (!res.ok) return;
      const state = await res.json();
      updateUI(state);
    } catch (_) {
      // Wait for next poll cycle
    }
  }

  // Bind controls
  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await postJSON("/api/sim/control", { action: "set_mode", mode: btn.dataset.mode });
      refreshState();
    });
  });

  document.querySelectorAll(".fault-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const fault = btn.classList.contains("active") ? null : btn.dataset.fault;
      await postJSON("/api/sim/control", { action: "inject_fault", fault });
      refreshState();
    });
  });

  $("btn-clear-fault").addEventListener("click", async () => {
    await postJSON("/api/sim/control", { action: "inject_fault", fault: null });
    refreshState();
  });

  // Override sliders
  $("sl-ov-v").addEventListener("input", (e) => ($("lbl-ov-v").textContent = `${e.target.value}V`));
  $("sl-ov-i").addEventListener("input", (e) => ($("lbl-ov-i").textContent = `${e.target.value}A`));
  $("sl-ov-t").addEventListener("input", (e) => ($("lbl-ov-t").textContent = `${e.target.value}°C`));

  $("btn-apply-override").addEventListener("click", async () => {
    await postJSON("/api/sim/control", {
      action: "manual_override",
      voltage_v: Number($("sl-ov-v").value),
      current_a: Number($("sl-ov-i").value),
      temperature_c: Number($("sl-ov-t").value),
    });
    refreshState();
  });

  $("btn-release-override").addEventListener("click", async () => {
    await postJSON("/api/sim/control", { action: "clear_override" });
    refreshState();
  });

  $("btn-pause-sim").addEventListener("click", async () => {
    await postJSON("/api/sim/control", { action: simRunning ? "pause" : "resume" });
    refreshState();
  });

  $("btn-reset-pack").addEventListener("click", async () => {
    await postJSON("/api/sim/control", { action: "reset_pack", soc_pct: 82.0 });
    refreshState();
  });

  $("btn-reset-relay").addEventListener("click", async () => {
    const { ok, data } = await postJSON("/api/safety/reset_relay");
    if (!ok && data.message) {
      $("analysis-summary").textContent = data.message;
    }
    refreshState();
  });

  $("btn-mute-buzzer").addEventListener("click", async () => {
    await postJSON("/api/safety/mute_buzzer");
    refreshState();
  });

  $("btn-run-analysis").addEventListener("click", async () => {
    const res = await fetch("/api/analytics");
    const data = await res.json();
    if (data.analysis) {
      $("analysis-summary").textContent = data.analysis.summary;
    }
  });

  $("btn-retrain-ml").addEventListener("click", async () => {
    const { data } = await postJSON("/api/analytics/retrain");
    if (data.message) {
      $("analysis-summary").textContent = data.message;
    }
  });

  $("btn-clear-db").addEventListener("click", async () => {
    await postJSON("/api/data/clear");
    $("analysis-summary").textContent = "Telemetry history cleared. Recording fresh samples...";
    refreshState();
  });

  refreshState();
  setInterval(refreshState, 1000);
})();
