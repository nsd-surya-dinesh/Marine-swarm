/* SS-HD GCS dashboard — plain browser JS, no dependencies, no auth token.
 * Displayed values are taken only from the telemetry/event stream; nothing is
 * invented locally. Placeholders ("—") are shown until data actually arrives.
 */
(function () {
  "use strict";

  var WS_URL = "ws://127.0.0.1:8767/ws";
  var COMMAND_URL = "http://127.0.0.1:8767/command";

  var trail = [];
  var MAX_TRAIL = 240;
  var MAX_EVENTS = 120;
  var seenTelemetry = false;

  // Tone mapping for enum/state values (exact contract values).
  var VALUE_TONE = {
    CONNECTED: "ok", OK: "ok", ACTIVE: "ok", ARMED: "ok", AIR: "ok",
    GROUND: "info", FLIGHT: "info", LOCKED: "info", INFO: "info",

    CONNECTING: "warn", DEGRADED: "warn", TRANSITION: "warn",
    TRANSITION_TO_GROUND: "warn", TRANSITION_TO_AIR: "warn",
    IDLE: "warn", NEUTRAL: "warn", UNKNOWN: "warn", WARN: "warn",

    DISCONNECTED: "off", STOPPED: "off", DISARMED: "off", RESET: "off", DEBUG: "off",

    LOST: "danger", FAULT: "danger", EMERGENCY_STOP: "danger",
    INTERLOCK_BLOCKED: "danger", ERROR: "danger", CRITICAL: "danger"
  };

  function byId(id) { return document.getElementById(id); }

  function toneFor(value) {
    return VALUE_TONE[String(value)] || "off";
  }

  function applyTone(el, tone) {
    if (!el) return;
    ["ok", "info", "warn", "danger", "off"].forEach(function (t) {
      el.classList.remove("tone-" + t);
    });
    el.classList.add("tone-" + (tone || "off"));
  }

  // Format a single telemetry value for display. Never fabricates a value.
  function display(v) {
    if (v === null || v === undefined) return "—";
    if (typeof v === "number") return Number.isFinite(v) ? v.toFixed(2) : "—";
    if (typeof v === "boolean") return v ? "ARMED" : "DISARMED";
    return String(v);
  }

  function fmtEventTime(at_s) {
    var n = Number(at_s);
    if (!Number.isFinite(n)) return String(at_s === undefined ? "—" : at_s);
    var d = new Date(n * 1000);
    if (isNaN(d.getTime())) return n.toFixed(3);
    var ms = String(Math.floor(((n % 1) + 1) % 1 * 1000)).padStart(3, "0");
    return d.toLocaleTimeString([], { hour12: false }) + "." + ms;
  }

  /* ---- Telemetry rendering ---- */
  function onTelemetry(t) {
    if (!t || typeof t !== "object") return;
    seenTelemetry = true;

    // All data-field elements map directly to exact contract field names.
    document.querySelectorAll("[data-field]").forEach(function (el) {
      var field = el.getAttribute("data-field");
      if (!Object.prototype.hasOwnProperty.call(t, field)) return;
      var v = t[field];
      var text = display(v);
      el.textContent = text;

      if (el.classList.contains("tone-target")) {
        var key = typeof v === "boolean" ? text : String(v);
        applyTone(el, toneFor(key));
      }
    });

    // Motor state badges come from the 4-element motor_states list.
    var states = Array.isArray(t.motor_states) ? t.motor_states : [];
    document.querySelectorAll("[data-motor]").forEach(function (el) {
      var i = Number(el.getAttribute("data-motor"));
      var s = states[i];
      el.textContent = s === undefined ? "—" : String(s);
      applyTone(el, toneFor(s));
    });

    // Relative RPM bars scaled to the largest current RPM (no hard-coded max).
    var rpms = [];
    for (var m = 1; m <= 4; m++) {
      var r = t["motor_" + m + "_rpm"];
      rpms.push(typeof r === "number" && Number.isFinite(r) ? r : 0);
    }
    var peak = Math.max.apply(null, rpms);
    if (peak <= 0) peak = 1;
    document.querySelectorAll("[data-rpm-bar]").forEach(function (bar) {
      var i = Number(bar.getAttribute("data-rpm-bar"));
      bar.style.width = Math.max(0, Math.min(100, (rpms[i] / peak) * 100)) + "%";
    });

    if (Number.isFinite(t.x) && Number.isFinite(t.y)) {
      byId("map-xy").textContent = "x: " + t.x.toFixed(2) + "  y: " + t.y.toFixed(2);
      trail.push({ x: t.x, y: t.y });
      if (trail.length > MAX_TRAIL) trail.shift();
    }

    drawMap(t);
  }

  /* ---- 2D position map ---- */
  function drawMap(t) {
    var canvas = byId("map-canvas");
    if (!canvas) return;
    var ctx = canvas.getContext("2d");
    var dpr = window.devicePixelRatio || 1;
    var w = canvas.clientWidth || 600;
    var h = canvas.clientHeight || 360;
    var pw = Math.round(w * dpr);
    var ph = Math.round(h * dpr);
    if (canvas.width !== pw || canvas.height !== ph) {
      canvas.width = pw;
      canvas.height = ph;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    // Background
    ctx.fillStyle = "#0a121a";
    ctx.fillRect(0, 0, w, h);

    // Bounds always include origin so (0,0) is visible.
    var minX = 0, maxX = 0, minY = 0, maxY = 0;
    for (var i = 0; i < trail.length; i++) {
      var p = trail[i];
      if (p.x < minX) minX = p.x;
      if (p.x > maxX) maxX = p.x;
      if (p.y < minY) minY = p.y;
      if (p.y > maxY) maxY = p.y;
    }
    var spanX = maxX - minX;
    var spanY = maxY - minY;
    if (spanX < 2) { var cx = (minX + maxX) / 2; minX = cx - 1; maxX = cx + 1; spanX = 2; }
    if (spanY < 2) { var cy = (minY + maxY) / 2; minY = cy - 1; maxY = cy + 1; spanY = 2; }
    var pad = 0.18;
    minX -= spanX * pad; maxX += spanX * pad;
    minY -= spanY * pad; maxY += spanY * pad;

    var toX = function (x) { return ((x - minX) / (maxX - minX)) * w; };
    var toY = function (y) { return h - ((y - minY) / (maxY - minY)) * h; };

    // Grid
    ctx.strokeStyle = "#1d2b3a";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (var g = 1; g < 6; g++) {
      var gx = (w / 6) * g;
      var gy = (h / 6) * g;
      ctx.moveTo(gx, 0); ctx.lineTo(gx, h);
      ctx.moveTo(0, gy); ctx.lineTo(w, gy);
    }
    ctx.stroke();

    // Axes at x=0 / y=0
    ctx.strokeStyle = "#3a5068";
    ctx.beginPath();
    var zeroX = toX(0), zeroY = toY(0);
    ctx.moveTo(zeroX, 0); ctx.lineTo(zeroX, h);
    ctx.moveTo(0, zeroY); ctx.lineTo(w, zeroY);
    ctx.stroke();

    // Origin marker
    ctx.strokeStyle = "#7f93a8";
    ctx.beginPath();
    ctx.moveTo(zeroX - 6, zeroY); ctx.lineTo(zeroX + 6, zeroY);
    ctx.moveTo(zeroX, zeroY - 6); ctx.lineTo(zeroX, zeroY + 6);
    ctx.stroke();

    // Trail
    if (trail.length > 1) {
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 2;
      ctx.beginPath();
      for (var k = 0; k < trail.length; k++) {
        var px = toX(trail[k].x), py = toY(trail[k].y);
        if (k === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
      }
      ctx.stroke();
    }

    // Current position + heading indicator
    if (Number.isFinite(t.x) && Number.isFinite(t.y)) {
      var x = toX(t.x), y = toY(t.y);

      ctx.fillStyle = "rgba(52, 211, 153, 0.18)";
      ctx.beginPath(); ctx.arc(x, y, 14, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = "#34d399";
      ctx.beginPath(); ctx.arc(x, y, 5, 0, Math.PI * 2); ctx.fill();

      if (Number.isFinite(t.heading)) {
        // Heading unit is not declared in the contract; interpret radians when
        // the magnitude is within 0..2*pi, otherwise treat as degrees.
        var hd = t.heading;
        if (Math.abs(hd) > 2 * Math.PI) hd = hd * Math.PI / 180;
        var len = 22;
        var ex = x + Math.sin(hd) * len;
        var ey = y - Math.cos(hd) * len;
        ctx.strokeStyle = "#34d399";
        ctx.fillStyle = "#34d399";
        ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(ex, ey); ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(ex, ey);
        ctx.lineTo(ex - Math.sin(hd - 0.5) * 6, ey + Math.cos(hd - 0.5) * 6);
        ctx.lineTo(ex - Math.sin(hd + 0.5) * 6, ey + Math.cos(hd + 0.5) * 6);
        ctx.closePath(); ctx.fill();
      }
    }
  }

  /* ---- Event log ---- */
  function onEvent(e) {
    if (!e || typeof e !== "object") return;
    var body = byId("event-log-body");
    if (!body) return;
    var empty = body.querySelector(".empty-row");
    if (empty) empty.remove();

    var tr = document.createElement("tr");

    var tdTime = document.createElement("td");
    tdTime.className = "timestamp";
    tdTime.textContent = fmtEventTime(e.at_s);

    var tdSev = document.createElement("td");
    var sev = document.createElement("span");
    sev.className = "sev tone-" + toneFor(e.severity);
    sev.textContent = e.severity === undefined ? "—" : String(e.severity);
    tdSev.appendChild(sev);

    var tdKind = document.createElement("td");
    tdKind.textContent = e.kind === undefined ? "—" : String(e.kind);

    var tdDetail = document.createElement("td");
    tdDetail.className = "detail";
    tdDetail.textContent = e.detail === undefined ? "—" : String(e.detail);

    tr.appendChild(tdTime);
    tr.appendChild(tdSev);
    tr.appendChild(tdKind);
    tr.appendChild(tdDetail);
    body.insertBefore(tr, body.firstChild);

    while (body.children.length > MAX_EVENTS) body.removeChild(body.lastChild);
  }

  /* ---- Command acknowledgement feedback ---- */
  function showAck(tone, kind, message) {
    var el = byId("ack-feedback");
    if (!el) return;
    el.textContent = "[" + kind + "] " + message;
    applyTone(el, tone);
  }

  function makeCommandId() {
    try {
      if (window.crypto && typeof window.crypto.randomUUID === "function") {
        return window.crypto.randomUUID();
      }
    } catch (_) { /* fall through */ }
    return "cmd-" + Date.now() + "-" + Math.random().toString(16).slice(2);
  }

  async function sendCommand(kind, btn) {
    if (btn && btn.disabled) return;
    if (btn) btn.disabled = true;

    var cmd = {
      command_id: makeCommandId(),
      kind: kind,
      issued_at: Date.now() / 1000,
      expires_at: 0
    };

    showAck("warn", kind, "sending… awaiting acknowledgement");
    try {
      var res = await fetch(COMMAND_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(cmd)
      });
      var ack = await res.json();
      if (!res.ok) throw new Error("HTTP " + res.status);

      var tone = ack.accepted ? "ok" : "danger";
      var status = ack.accepted ? "ACCEPTED" : "REJECTED";
      var msg = status + (ack.reason ? " — " + ack.reason : "");
      if (Number.isFinite(ack.at_s)) msg += "  (t=" + ack.at_s.toFixed(3) + "s)";
      showAck(tone, kind, msg);
    } catch (err) {
      showAck("danger", kind, "FAILED — " + (err && err.message ? err.message : String(err)));
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /* ---- WebSocket link ---- */
  function setWsStatus(tone, text) {
    var el = byId("ws-status");
    if (!el) return;
    el.textContent = text;
    applyTone(el, tone);
  }

  var reconnectDelay = 1000;

  function scheduleReconnect() {
    window.setTimeout(connectWs, reconnectDelay);
    reconnectDelay = Math.min(reconnectDelay * 2, 10000);
  }

  function connectWs() {
    setWsStatus("warn", "LINK: CONNECTING");
    var ws;
    try {
      ws = new WebSocket(WS_URL);
    } catch (_) {
      setWsStatus("danger", "LINK: OFFLINE");
      scheduleReconnect();
      return;
    }

    ws.onopen = function () {
      reconnectDelay = 1000;
      setWsStatus("ok", "LINK: ONLINE");
    };

    ws.onmessage = function (ev) {
      var msg;
      try { msg = JSON.parse(ev.data); } catch (_) { return; }
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "telemetry" && msg.telemetry) onTelemetry(msg.telemetry);
      else if (msg.type === "event" && msg.event) onEvent(msg.event);
    };

    ws.onerror = function () {
      // onclose follows; reconnect is handled there to avoid duplicates.
    };

    ws.onclose = function () {
      setWsStatus("danger", "LINK: OFFLINE");
      scheduleReconnect();
    };
  }

  function init() {
    document.querySelectorAll(".cmd-btn").forEach(function (btn) {
      btn.addEventListener("click", function () {
        sendCommand(btn.getAttribute("data-kind"), btn);
      });
    });
    window.addEventListener("resize", function () {
      if (seenTelemetry) {
        // Redraw using the most recent point retained in the trail.
        var last = trail[trail.length - 1];
        if (last) drawMap({ x: last.x, y: last.y, heading: NaN });
      }
    });
    connectWs();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
