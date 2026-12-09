(() => {
  "use strict";
  const byId = (id) => document.getElementById(id);
  const beatMs = 60000 / 96,
    hitWindow = 200,
    frameAge = 180;
  const glyph = { R: "→", UR: "↗", U: "↑", UL: "↖", L: "←", DL: "↙", D: "↓", DR: "↘" };
  const angle = { R: 0, UR: 45, U: 90, UL: 135, L: 180, DL: 225, D: 270, DR: 315 };
  const parts = [
    { name: "旋律", key: "J", color: "#aa4029" },
    { name: "低音", key: "K", color: "#195f61" },
  ];
  // Each score entry belongs to exactly one player. The two final entries share a beat.
  const chart = [
    {
      p: 0,
      beat: 0,
      tones: [
        [0, 76, 0.75],
        [1, 76, 0.75],
        [2, 77, 0.75],
        [3, 79, 0.85],
      ],
    },
    {
      p: 1,
      beat: 4,
      tones: [
        [0, 55, 0.85],
        [1, 53, 0.8],
        [2, 52, 0.8],
        [3, 50, 0.8],
      ],
    },
    { p: 0, beat: 8, hold: 3, tones: [[0, 72, 3]] },
    { p: 1, beat: 9, tones: [[0, 48, 0.7]] },
    { p: 1, beat: 10, tones: [[0, 50, 0.7]] },
    {
      p: 0,
      beat: 12,
      tones: [
        [0, 76, 1.4],
        [1.5, 74, 0.4],
        [2, 74, 0.85],
      ],
    },
    { p: 0, beat: 15, tones: [[0, 74, 1]] },
    { p: 1, beat: 15, tones: [[0, 43, 1]] },
  ];
  let notes = [],
    mode = "idle",
    origin = 0,
    offset = null,
    audio = null,
    bus = null,
    chordAt = -Infinity;
  let source = null,
    visibleAt = performance.now(),
    lastTick = -100,
    simulated = false,
    connectGeneration = 0;
  const roles = parts.map((part, i) => {
    const el = byId("part").content.firstElementChild.cloneNode(true);
    el.querySelector(".tap").textContent = part.key + " 试拍";
    byId("parts").append(el);
    return {
      el,
      part,
      i,
      hits: 0,
      hold: null,
      pulse: -Infinity,
      wire: 0,
      info: null,
      ref: null,
      seq: null,
      lastFrame: 0,
      source: null,
      lightBusy: false,
    };
  });
  function showInstruments() {
    for (const r of roles) {
      const seat = r.i === 0 ? "A" : "B";
      r.el.querySelector("h2").textContent = seat + " · " + DuetInstruments.label(seat) + " · " + r.part.name;
    }
  }
  showInstruments();
  addEventListener("duet-instruments-change", showInstruments);
  const sessionId = crypto.randomUUID();
  const bars = Array.from(document.querySelectorAll(".bars span"));
  const stages = ["A 引出旋律", "B 用低音回应", "A 保持长音，B 接两拍", "两支棒一起收句"];
  const idleHint = "圆点到环时挥棒，也可用 J、K 代奏。长音需持续保持。";
  function label(r, selector, value) {
    const el = r.el.querySelector(selector);
    if (el.textContent !== value) el.textContent = value;
  }
  function score(r) {
    label(r, ".score", r.hits + " / " + chart.filter((n) => n.p === r.i).length + " 音");
  }
  let samplesReady = null;
  let audioRequest = 0;
  function prepareSamples() {
    if (!audio) audio = new (window.AudioContext || window.webkitAudioContext)();
    if (audio.state === "suspended") audio.resume().catch(() => {});
    if (!samplesReady) {
      const takes = JSON.parse(byId("ensembleTakes").textContent);
      samplesReady = Promise.all(Object.entries(takes).map(async ([name, rows]) => {
        const samples = await Promise.all(rows.map(async ([midi, data]) => {
          const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
          return {midi, buffer: await audio.decodeAudioData(bytes.buffer)};
        }));
        return [name, samples];
      })).then(Object.fromEntries).catch(error => {samplesReady = null; throw error;});
    }
    return samplesReady;
  }
  let instruments = null;
  function playInstrument(role, midi, when, length, level=1) {
    const seat = role === 0 ? "A" : "B";
    const samples = instruments[DuetInstruments.forSeat(seat)];
    const sample = samples.reduce((best, s) => Math.abs(s.midi-midi)<Math.abs(best.midi-midi)?s:best);
    const source = audio.createBufferSource(), gain = audio.createGain();
    source.buffer = sample.buffer;
    const rate = 2 ** ((midi-sample.midi)/12);
    source.playbackRate.value = rate;
    const end = when + Math.min(length+.07, sample.buffer.duration/rate);
    gain.gain.setValueAtTime(.76*level,when);
    gain.gain.setValueAtTime(.76*level,Math.max(when,end-.08));
    gain.gain.exponentialRampToValueAtTime(.0001,end);
    source.connect(gain).connect(bus);
    source.start(when);source.stop(end);
    source.onended=()=>{source.disconnect();gain.disconnect();};
    return gain;
  }
  function prepareAudio() {
    bus = audio.createGain();
    bus.gain.value = 0.65;
    bus.connect(audio.destination);
  }
  function metronome(strong, countIn) {
    const when = audio.currentTime;
    const osc = audio.createOscillator(), gain = audio.createGain();
    osc.frequency.value = strong ? 1046.5 : 698.46;
    gain.gain.setValueAtTime(.0001, when);
    gain.gain.exponentialRampToValueAtTime(countIn ? .07 : .029, when + .012);
    gain.gain.exponentialRampToValueAtTime(.0001, when + .085);
    osc.connect(gain).connect(bus);
    osc.start(when);
    osc.stop(when + .09);
    osc.onended = () => {osc.disconnect(); gain.disconnect();};
  }
  function silence() {
    if (!bus) return;
    const old = bus;
    bus = null;
    old.gain.setTargetAtTime(0.0001, audio.currentTime, 0.012);
    setTimeout(() => old.disconnect(), 100);
  }
  function stopRound(finished = false) {
    audioRequest++;
    const previous = mode;
    mode = "idle";
    silence();
    for (const r of roles) {
      r.hold = null;
      r.el.querySelector(".tap").classList.remove("down");
    }
    byId("play").textContent = "▶ 开始合奏";
    byId("demo").textContent = "听示范";
    if (finished) {
      byId("measure").textContent = previous === "demo" ? "示范结束" : "合奏结束";
      byId("cue").textContent =
        (previous === "demo" ? "示范 · " : "") + "A " + roles[0].hits + "/4　 B " + roles[1].hits + "/4";
      byId("hint").textContent = notes.filter((n) => n.beat === 15).every((n) => n.state === "hit")
        ? "末拍合击完成"
        : "可再演奏一次";
    } else {
      byId("measure").textContent = "双棒合奏";
      byId("cue").textContent = "两声部，共用一个落点";
      byId("hint").textContent = idleHint;
    }
    bars.forEach((el) => el.classList.remove("current"));
  }
  async function startRound(next) {
    if (mode === next) {
      stopRound();
      return;
    }
    stopRound();
    const request = ++audioRequest;
    try {
      instruments = await prepareSamples();
    } catch {
      if (request === audioRequest) byId("hint").textContent = "乐器采样载入失败，请重新点一次开始。";
      return;
    }
    if (request !== audioRequest || document.hidden) return;
    prepareAudio();
    mode = next;
    origin = performance.now() + 4 * beatMs;
    lastTick = -5;
    chordAt = -Infinity;
    notes = chart.map((n) => ({ ...n, state: "waiting" }));
    for (const r of roles) {
      r.hits = 0;
      r.pulse = -Infinity;
      score(r);
      label(r, ".grade", "等待起拍");
      label(r, ".direction", "等待挥拍");
    }
    byId(next === "demo" ? "demo" : "play").textContent = next === "demo" ? "停止示范" : "结束合奏";
    byId("hint").textContent =
      next === "demo" ? "示范自动演奏两个声部" : "同向或换向都可起拍。A 长音期间，B 的短拍单独计分。";
  }
  async function post(path, data) {
    const options = { method: "POST", signal: AbortSignal.timeout(4500) };
    if (data) {
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(data);
    }
    const res = await fetch(path, options);
    if (!res.ok) throw Error(String(res.status));
    return res.status === 204 ? null : res.json();
  }
  async function lamp(r) {
    const info = r.info;
    if (!info?.lightLink || r.lightBusy) return;
    r.lightBusy = true;
    try {
      await post("/feedback/hit", {
        session: sessionId,
        device: info.device,
        seq: ++r.wire,
        lightLink: info.lightLink,
      });
    } catch {
      /* A missed lamp acknowledgement never changes a musical result. */
    } finally {
      r.lightBusy = false;
    }
  }
  function finishNote(r, n, kind) {
    n.state = "hit";
    r.hits++;
    score(r);
    label(r, ".grade", n.hold ? "长音完成" : n.grade);
    if (kind === "baton") lamp(r);
    if (
      n.beat === 15 &&
      notes.filter((other) => other.beat === 15).every((other) => other.state === "hit")
    ) {
      chordAt = performance.now();
      playInstrument(1, 59, audio.currentTime, .75, .45);
      roles.forEach((r) => label(r, ".grade", "合击成功"));
    }
  }
  function breakHold(r) {
    const h = r.hold;
    if (!h) return;
    if (h.voice) {
      const now = audio.currentTime;
      h.voice.gain.cancelScheduledValues(now);
      h.voice.gain.setTargetAtTime(0.0001, now, 0.015);
    }
    h.note.state = "miss";
    r.hold = null;
    label(r, ".grade", "长音提前松开");
  }
  function strike(r, t, kind, dir = "", startAngles = null) {
    if (kind !== "demo" && mode === "demo") return;
    r.pulse = performance.now();
    label(
      r,
      ".direction",
      kind === "demo" ? "示范" : kind === "baton" ? (glyph[dir] || "·") + " 挥拍" : r.part.key + " 试拍",
    );
    if (mode === "idle") {
      if (kind === "touch" || kind === "key") {
        const request = audioRequest;
        prepareSamples().then(bank => {
          if (request !== audioRequest || mode !== "idle") return;
          instruments = bank;
          if (!bus) prepareAudio();
          playInstrument(r.i, 64, audio.currentTime, .36, .62);
        }).catch(() => {byId("hint").textContent="试音未能播放，请重试。";});
      }
      return;
    }
    if (r.hold) return;
    const next = notes
      .filter((n) => n.p === r.i && n.state === "waiting")
      .map((n) => ({ n, delta: t - (origin + n.beat * beatMs) }))
      .filter((x) => Math.abs(x.delta) <= hitWindow)
      .sort((a, b) => Math.abs(a.delta) - Math.abs(b.delta))[0];
    if (!next) {
      label(r, ".grade", "已挥拍 · 等待本声部落点");
      return;
    }
    const { n, delta } = next;
    n.grade = Math.abs(delta) <= 90 ? "Perfect" : "Good";
    let voice;
    for (const [at, midi, length] of n.tones)
      voice = playInstrument(r.i, midi, audio.currentTime + (at * beatMs) / 1000, (length * beatMs) / 1000);
    if (n.hold) {
      n.state = "held";
      r.hold = { note: n, kind, voice, dir, origin: startAngles, last: t, outside: null };
      label(r, ".grade", "保持长音");
    } else finishNote(r, n, kind);
  }
  function release(r, kind, t) {
    const h = r.hold;
    if (h?.kind !== kind) return;
    if (t < origin + (h.note.beat + h.note.hold) * beatMs - 85) {
      breakHold(r);
      return;
    }
    r.hold = null;
    finishNote(r, h.note, kind);
  }
  function keyboard(r, on, kind) {
    const button = r.el.querySelector(".tap");
    if (on) {
      if (r.source !== null) return;
      r.source = kind;
      button.classList.add("down");
      strike(r, performance.now(), kind);
    } else if (r.source === kind) {
      r.source = null;
      button.classList.remove("down");
      release(r, kind, performance.now());
    }
  }
  roles.forEach((r) => {
    const tap = r.el.querySelector(".tap");
    tap.onpointerdown = (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      tap.setPointerCapture(e.pointerId);
      keyboard(r, true, "touch");
    };
    tap.onpointerup = tap.onpointercancel = tap.onlostpointercapture = () => keyboard(r, false, "touch");
    tap.onclick = (e) => {
      if (e.detail === 0) {
        keyboard(r, true, "touch");
        keyboard(r, false, "touch");
      }
    };
    score(r);
  });
  for (const name of ["keydown", "keyup"])
    addEventListener(name, (e) => {
      if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
      const r = roles.find((r) => e.code === "Key" + r.part.key);
      if (r) {
        e.preventDefault();
        keyboard(r, name === "keydown", "key");
      }
    });
  addEventListener("blur", () =>
    roles.forEach((r) => {
      if (r.source) keyboard(r, false, r.source);
    }),
  );
  byId("play").onclick = () => startRound("play");
  byId("demo").onclick = () => startRound("demo");
  if (document.fullscreenEnabled) {
    const full = byId("full");
    full.hidden = false;
    full.onclick = async () => {
      try {
        if (document.fullscreenElement) await document.exitFullscreen();
        else await document.documentElement.requestFullscreen();
      } catch {
        byId("hint").textContent = "可使用浏览器的全屏菜单。";
      }
    };
    document.addEventListener("fullscreenchange", () => {
      full.textContent = document.fullscreenElement ? "退出全屏" : "全屏";
    });
  }
  function frame(f) {
    const r = roles.find((r) => r.info?.device === f.device);
    if (!r || offset === null || document.hidden) return;
    const t = f.t + offset,
      now = performance.now();
    if (r.ref !== f.reference) {
      if (r.hold?.kind === "baton") breakHold(r);
      r.ref = f.reference;
      r.seq = null;
    }
    const step = r.seq === null ? 1 : (f.seq - r.seq) >>> 0;
    if (!step || step >= 0x80000000) return;
    r.seq = f.seq;
    if (!f.continuous || !f.angles || step !== 1 || now - t > frameAge || t < visibleAt) {
      if (r.hold?.kind === "baton") breakHold(r);
      return;
    }
    r.lastFrame = now;
    const h = r.hold;
    if (h?.kind === "baton") {
      const a = (angle[h.dir] * Math.PI) / 180,
        dx = f.angles[0] - h.origin[0],
        dy = f.angles[1] - h.origin[1];
      const along = dx * Math.cos(a) + dy * Math.sin(a),
        across = Math.abs(dy * Math.cos(a) - dx * Math.sin(a));
      if (t - h.last > 230 || (h.outside !== null && t - h.outside >= 160)) {
        breakHold(r);
        return;
      }
      h.last = t;
      if (along >= 4.5 && across <= along + 2) {
        h.outside = null;
        if (t >= origin + (h.note.beat + h.note.hold) * beatMs) release(r, "baton", t);
      } else if (h.outside === null) h.outside = t;
    } else if (f.swing && t - f.swing.lag >= visibleAt)
      strike(r, t - f.swing.lag, "baton", f.swing.dir, f.swing.origin || [0, 0]);
  }
  async function synchronize(id) {
    const samples = [];
    for (let i = 0; i < 3; i++) {
      const start = performance.now(),
        res = await fetch("/duet/clock", { cache: "no-store", signal: AbortSignal.timeout(2000) });
      const clock = await res.json(),
        end = performance.now();
      samples.push({ rtt: end - start, offset: (end + start) / 2 - clock.t });
    }
    if (id === connectGeneration) offset = samples.sort((a, b) => a.rtt - b.rtt)[0].offset;
  }
  async function pollBoards() {
    const pollStarted=performance.now();
    try {
      const res = await fetch("/ensemble/poses", { cache: "no-store", signal: AbortSignal.timeout(2000) });
      const data = await res.json();
      simulated = data.transport === "SIM";
      byId("relayGalleryLink").href=(data.boards?.[0]?.device==="Baton-IMU" ? "/single-gallery" : "/duet-gallery")+"?players=2";
      let connected = 0;
      roles.forEach((r, i) => {
        const b = data.boards[i];
        r.info = b;
        const live = b?.connected && b.age != null && b.age < 0.8;
        if (live) connected++;
        const ready = live && b.gesture.centered;
        label(
          r,
          ".device",
          live
            ? (simulated ? "模拟棒" : "真棒") +
                " · " +
                Math.round(b.hz) +
                " Hz · " +
                (ready ? "就绪" : "待校准")
            : "等待真棒 · 可按 " + r.part.key + " 代奏",
        );
        r.el.querySelector(".cal").update(b,pollStarted);
      });
      byId("connection").textContent = (simulated ? "模拟棒 " : "真棒 ") + connected + " / 2";
    } catch {
      byId("connection").textContent = "接收器离线 · 可用按键代奏";
      for (const r of roles) {
        r.info = null;
        label(r, ".device", "接收器离线");
        r.el.querySelector(".cal").update(null,pollStarted);
      }
    }
  }
  let pollTimer, clockTimer;
  async function connect() {
    const id = ++connectGeneration;
    visibleAt = performance.now();
    try {
      await post("/ensemble/connect");
      await pollBoards();
      await synchronize(id);
      if (id !== connectGeneration) return;
      source = new EventSource("/ensemble/frames");
      source.onmessage = (e) => {
        for (const f of JSON.parse(e.data)) frame(f);
      };
      source.onerror = () => {
        for (const r of roles) {
          if (r.hold?.kind === "baton") breakHold(r);
          r.seq = null;
        }
      };
      pollTimer = setInterval(pollBoards, 1000);
      clockTimer = setInterval(() => synchronize(id).catch(() => {}), 10000);
    } catch {
      if (id === connectGeneration) pollTimer = setTimeout(connect, 1500);
    }
  }
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      ++connectGeneration;
      source?.close();
      source = null;
      offset = null;
      clearInterval(pollTimer);
      clearInterval(clockTimer);
      if (mode !== "idle") stopRound();
    } else connect();
  });
  if (!document.hidden) connect();
  const canvas = byId("staff"),
    ctx = canvas.getContext("2d");
  let width = 0,
    height = 0;
  function resize() {
    const rect = canvas.getBoundingClientRect(),
      dpr = Math.min(devicePixelRatio || 1, 2);
    width = rect.width;
    height = rect.height;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  new ResizeObserver(resize).observe(canvas);
  resize();
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  function circle(x, y, r) {
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
  }
  function head(x, y, r, who) {
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(-0.32);
    ctx.fillStyle = who ? "#f7f1e3" : parts[0].color;
    ctx.strokeStyle = parts[who].color;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.ellipse(0, 0, r, r * 0.7, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
    ctx.restore();
    ctx.beginPath();
    ctx.moveTo(x + r * 0.8, y);
    ctx.lineTo(x + r * 0.8, y - r * 3.4);
    ctx.stroke();
  }
  function draw(now, beat) {
    ctx.clearRect(0, 0, width, height);
    const cx = width / 2,
      cy = height * 0.63,
      R = Math.min(height * 0.182, width * 0.105),
      span = cx - R - 15;
    const gap = R * 0.22,
      time = reduced.matches ? 0 : now / 1000;
    const force = roles.map((r) => Math.exp(-Math.max(0, now - r.pulse) / 380));
    const together = Math.exp(-Math.max(0, now - chordAt) / 720);
    for (let p = 0; p < 2; p++) {
      const sign = p ? 1 : -1,
        r = roles[p],
        amp = reduced.matches ? 0 : 2 + force[p] * 10 + (r.hold ? 5 : 0);
      const anchor = cx + sign * R;
      ctx.strokeStyle = r.part.color;
      for (let j = -2; j <= 2; j++) {
        ctx.beginPath();
        ctx.lineWidth = j === 0 ? 1.25 : 0.8;
        ctx.globalAlpha = 0.47;
        for (let k = 0; k <= 70; k++) {
          const u = k / 70,
            x = anchor + sign * (span + 15) * u;
          const wave = Math.sin(u * 2.8 * Math.PI - time * 2.3 + j * 0.24) * Math.sin(Math.PI * u);
          const y = cy + j * gap + wave * amp;
          if (k) ctx.lineTo(x, y);
          else ctx.moveTo(x, y);
        }
        ctx.stroke();
      }
      ctx.globalAlpha = 0.38;
      ctx.font = Math.max(20, R * 0.85) + "px Georgia,serif";
      ctx.textAlign = "center";
      ctx.fillStyle = r.part.color;
      ctx.fillText(p ? "𝄢" : "𝄞", p ? width - 19 : 19, cy + gap * 1.3);
      const cues =
        mode === "idle"
          ? [{ beat: beat + (p ? 1.7 : 2.5), state: "waiting", hold: 0 }]
          : notes.filter((n) => n.p === p && (n.state === "waiting" || n.state === "held"));
      for (const n of cues) {
        const ahead = n.beat - beat;
        if (ahead > 4.2 || (ahead < -0.32 && n.state !== "held")) continue;
        const u = Math.min(1, Math.max(0, ahead / 4.2)),
          x = anchor + sign * u * span;
        ctx.globalAlpha = mode === "idle" ? 0.58 : 1;
        if (n.hold) {
          const end = Math.min(1, Math.max(0, (ahead + n.hold) / 4.2)),
            tail = anchor + sign * end * span;
          ctx.strokeStyle = r.part.color;
          ctx.lineWidth = 5;
          ctx.beginPath();
          ctx.moveTo(x, cy);
          ctx.lineTo(tail, cy);
          ctx.stroke();
        }
        head(x, cy, Math.max(4, R * 0.15), p);
      }
    }
    ctx.globalAlpha = 1;
    if (!reduced.matches) {
      for (let layer = 0; layer < 3; layer++) {
        ctx.beginPath();
        for (let i = 0; i <= 160; i++) {
          const a = (i * Math.PI) / 80,
            p = Math.cos(a) > 0 ? 1 : 0;
          const mag = 1.4 + 2.5 * force[p] + 2 * together + (roles[p].hold ? 1.2 : 0);
          const radius =
            R +
            4 +
            layer * 2.7 +
            mag * Math.sin(a * 7 + time * 2 - layer * 0.64) +
            1.1 * Math.cos(a * 3 - time);
          const x = cx + radius * Math.cos(a),
            y = cy + radius * Math.sin(a);
          if (i) ctx.lineTo(x, y);
          else ctx.moveTo(x, y);
        }
        ctx.closePath();
        ctx.strokeStyle = ["#ab8d64", "#b5a582", "#cec1a4"][layer];
        ctx.lineWidth = 0.75;
        ctx.stroke();
      }
    }
    circle(cx, cy, R);
    ctx.fillStyle = "#f9f4e7";
    ctx.fill();
    ctx.strokeStyle = "#3e3a2d";
    ctx.lineWidth = 1.5;
    ctx.stroke();
    for (let p = 0; p < 2; p++) {
      const start = p ? -Math.PI / 2 : Math.PI / 2;
      ctx.beginPath();
      ctx.arc(cx, cy, R, start + 0.065, start + Math.PI - 0.065);
      ctx.strokeStyle = parts[p].color;
      ctx.lineWidth = 2.8 + force[p] * 3;
      ctx.stroke();
    }
    const phase = mode === "idle" ? (time * 0.38) % 1 : ((beat % 1) + 1) % 1;
    circle(cx, cy, R * (0.96 - phase * 0.22));
    ctx.strokeStyle = "#cbbd9f";
    ctx.lineWidth = 0.8;
    ctx.stroke();
    ctx.textAlign = "center";
    ctx.fillStyle = "#353227";
    ctx.font = "italic " + Math.round(R * 0.66) + "px Georgia,serif";
    ctx.fillText(together > 0.35 ? "♬" : "𝄞", cx, cy + R * 0.22);
    if (together > 0.07 && !reduced.matches) {
      circle(cx, cy, R + (1 - together) * R * 1.3);
      ctx.strokeStyle = "rgba(138,98,44," + together + ")";
      ctx.stroke();
    }
  }
  function animate(now) {
    const beat = (now - origin) / beatMs;
    if (mode !== "idle") {
      const tick = Math.floor(beat);
      if (tick !== lastTick && tick < 16) {
        lastTick = tick;
        metronome(tick % 4 === 0, tick < 0);
        if (tick < 0) {
          byId("measure").textContent = (mode === "demo" ? "示范 · " : "") + "预备";
          byId("cue").textContent = String(-tick);
        } else {
          const bar = Math.min(3, Math.floor(tick / 4));
          byId("measure").textContent =
            (mode === "demo" ? "示范 · " : "") +
            "第 " +
            (bar + 1) +
            " 小节 · 第 " +
            ((tick % 4) + 1) +
            " 拍";
          byId("cue").textContent = tick === 15 ? "A + B 合击" : stages[bar];
          bars.forEach((el, i) => el.classList.toggle("current", i === bar));
        }
      }
      for (const n of notes) {
        const at = origin + n.beat * beatMs;
        if (n.state !== "waiting") continue;
        if (mode === "demo" && now >= at) strike(roles[n.p], at, "demo");
        else if (now > at + hitWindow + frameAge + 60) {
          n.state = "miss";
          label(roles[n.p], ".grade", "错过这一拍");
        }
      }
      for (const r of roles) {
        const h = r.hold;
        if (!h) continue;
        if (h.kind === "baton" && now - r.lastFrame > 250) breakHold(r);
        else if (h.kind !== "baton" && beat >= h.note.beat + h.note.hold) release(r, h.kind, now);
      }
      if (beat >= 16.5) stopRound(true);
    }
    draw(now, beat);
    requestAnimationFrame(animate);
  }
  requestAnimationFrame(animate);
})();
