// ============================================================================
//  LAKRO — interfaz del agente local
//  Orbe de partículas (esfera de puntos vectorizada) + HUD + voz + WebSocket
// ============================================================================
const canvas = document.getElementById('orb');
const ctx = canvas.getContext('2d');
const statusEl = document.getElementById('status');
const logEl = document.getElementById('log');
const form = document.getElementById('textForm');
const input = document.getElementById('textInput');
const linkEl = document.getElementById('mLink');

const LABELS = {
  idle: 'SISTEMA LISTO · PULSA EL NÚCLEO PARA HABLAR',
  standby: 'EN ESPERA · DI «LAKRO» O APLAUDE DOS VECES',
  listening: 'ESCUCHANDO · PULSA PARA ENVIAR',
  thinking: 'PROCESANDO…',
  speaking: 'RESPONDIENDO · PULSA PARA CALLAR',
};

const SPEECH_THRESHOLD = 0.02; // volumen RMS que se considera voz (ajustable)
const SILENCE_MS = 1200;       // silencio tras hablar para enviar
const NO_SPEECH_MS = 8000;     // si no hablas en 8 s, se cancela
const MAX_MS = 25000;          // duración máxima de una grabación

let ws = null;
let state = 'idle';
let recorder = null;
let chunks = [];
let micStream = null;
let micAnalyser = null;
let micData = null;
let startedAt = 0;
let heardSpeech = false;
let silentSince = 0;
let micSrc = null;
let fakeSpeech = false; // la voz del navegador no se puede analizar: se simula el nivel

// --- Audio de salida: un <audio> conectado a un analizador -------------------
const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
const outAnalyser = audioCtx.createAnalyser();
outAnalyser.fftSize = 512;
const outData = new Uint8Array(outAnalyser.fftSize);
const player = new Audio();
audioCtx.createMediaElementSource(player).connect(outAnalyser);
outAnalyser.connect(audioCtx.destination);

function setState(s) {
  state = s;
  document.body.dataset.state = s;
  if (s === 'idle') cooldownUntil = performance.now() + 900; // evita oír el final de la propia voz
  refreshStatus();
}

function refreshStatus() {
  if (state === 'idle' && passive) {
    statusEl.textContent = audioCtx.state === 'running' ? LABELS.standby : 'PULSA EN CUALQUIER SITIO PARA ACTIVAR EL MICRÓFONO';
  } else {
    statusEl.textContent = LABELS[state];
  }
}

function rms(analyser, data) {
  analyser.getByteTimeDomainData(data);
  let sum = 0;
  for (const v of data) {
    const x = (v - 128) / 128;
    sum += x * x;
  }
  return Math.sqrt(sum / data.length);
}

function addMsg(role, text) {
  const d = document.createElement('div');
  d.className = `msg ${role}`;
  d.textContent = text;
  logEl.appendChild(d);
  logEl.scrollTop = logEl.scrollHeight;
}

// --- Conexión con el servidor ------------------------------------------------
function connect() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => {
    linkEl.textContent = 'ONLINE';
    linkEl.classList.add('on');
    loadInfo();
  };
  ws.onmessage = (e) => onEvent(JSON.parse(e.data));
  ws.onclose = () => {
    linkEl.textContent = 'OFFLINE';
    linkEl.classList.remove('on');
    statusEl.textContent = 'DESCONECTADO · REINTENTANDO…';
    setTimeout(connect, 1500);
  };
}

async function loadInfo() {
  try {
    const i = await (await fetch('/api/info')).json();
    document.getElementById('mModel').textContent = i.model;
    document.getElementById('mMode').textContent = i.mode === 'native' ? 'HERRAMIENTAS NATIVAS' : 'HERRAMIENTAS JSON';
  } catch { /* no crítico */ }
}

function onEvent(ev) {
  switch (ev.type) {
    case 'message':
      addMsg(ev.role, ev.text);
      break;
    case 'reminder':
      addMsg('system', 'RECORDATORIO · ' + ev.text);
      break;
    case 'tool':
      addMsg('tool', `» ${ev.name}`);
      statusEl.textContent = `EJECUTANDO ${ev.name.toUpperCase()}…`;
      break;
    case 'confirm':
      askConfirm(ev);
      break;
    case 'speak':
      speak(ev);
      break;
    case 'confirm_done':
      confirmId = null;
      confirmBox.hidden = true;
      if (armed) disarm('thinking'); else if (state === 'idle') setState('thinking');
      break;
    case 'rearm':
      if (passive) { setState('idle'); setTimeout(() => arm(15000), 1800); } // tras «No te he entendido», vuelve a escuchar
      break;
    case 'memory':
      addMsg('memory', '◆ ' + ev.text);
      break;
    case 'error':
      addMsg('error', ev.text);
      setState('idle');
      break;
    case 'idle':
      setState('idle');
      break;
    case 'wake':
      onWake(ev);
      break;
  }
}

// --- Confirmación de acciones sensibles -------------------------------------
const confirmBox = document.getElementById('confirm');
let confirmId = null;

function askConfirm(ev) {
  confirmId = ev.id;
  document.getElementById('confirmText').textContent = ev.text;
  confirmBox.hidden = false;
}

function answerConfirm(ok) {
  if (!confirmId) return;
  ws.send(JSON.stringify({ type: 'confirm_reply', id: confirmId, ok }));
  confirmId = null;
  confirmBox.hidden = true;
  setState('thinking');
}
document.getElementById('confirmYes').onclick = () => answerConfirm(true);
document.getElementById('confirmNo').onclick = () => answerConfirm(false);

// --- Voz de salida (cola: el servidor envía frase a frase) -----------------
const speakQueue = [];
let speaking = false;
let idleTimer = null;

function speak(ev) {
  clearTimeout(idleTimer);
  speakQueue.push(ev);
  if (!speaking) nextSpeak();
}

function stopSpeaking() {
  speakQueue.length = 0;
  speaking = false;
  clearTimeout(idleTimer);
  player.pause();
  if ('speechSynthesis' in window) speechSynthesis.cancel();
  fakeSpeech = false;
}

function nextSpeak() {
  const ev = speakQueue.shift();
  if (!ev) {
    speaking = false;
    fakeSpeech = false;
    // pequeña espera: la siguiente frase puede estar a punto de llegar
    idleTimer = setTimeout(() => {
      if (speaking) return;
      if (confirmId && passive) { setState('idle'); arm(15000); }       // pregunta pendiente: escucha un «sí» o un «no»
      else setState(confirmId ? 'thinking' : 'idle');
    }, 300);
    return;
  }
  speaking = true;
  setState('speaking');
  fakeSpeech = false;
  if (ev.audio) {
    player.src = 'data:audio/wav;base64,' + ev.audio;
    audioCtx.resume();
    player.play().catch(() => { stopSpeaking(); setState('idle'); }); // el navegador puede bloquear el audio sin interacción previa
  } else if ('speechSynthesis' in window && ev.text) {
    // Alternativa si no hay voz Piper configurada
    const u = new SpeechSynthesisUtterance(ev.text);
    u.lang = 'es-ES';
    const v = speechSynthesis.getVoices().find((x) => x.lang.startsWith('es') && /male|jorge|pablo|alvaro|diego|enrique/i.test(x.name))
      || speechSynthesis.getVoices().find((x) => x.lang.startsWith('es'));
    if (v) u.voice = v;
    u.onend = u.onerror = nextSpeak;
    fakeSpeech = true;
    speechSynthesis.speak(u);
  } else {
    nextSpeak();
  }
}
player.onended = nextSpeak;

// --- Micrófono ---------------------------------------------------------------
async function startListening() {
  if (state !== 'idle' || !ws || ws.readyState !== 1) return;
  try {
    micStream = pStream || (await navigator.mediaDevices.getUserMedia({ audio: true }));
  } catch {
    addMsg('error', 'No puedo acceder al micrófono. Revisa los permisos del navegador.');
    return;
  }
  await audioCtx.resume();

  micSrc = audioCtx.createMediaStreamSource(micStream);
  micSrc.connect((micAnalyser = audioCtx.createAnalyser()));
  micAnalyser.fftSize = 512;
  micData = new Uint8Array(micAnalyser.fftSize);

  chunks = [];
  recorder = new MediaRecorder(micStream);
  recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  recorder.onstop = () => {
    const blob = new Blob(chunks, { type: recorder.mimeType });
    if (!passive) micStream.getTracks().forEach((t) => t.stop()); // con escucha pasiva el micro sigue abierto
    micSrc && micSrc.disconnect();
    micAnalyser = null;
    if (heardSpeech && blob.size > 0) {
      ws.send(blob);
      setState('thinking');
    } else {
      setState('idle');
    }
  };

  recorder.start();
  heardSpeech = false;
  silentSince = 0;
  startedAt = performance.now();
  setState('listening');
}

function stopListening() {
  if (recorder && recorder.state === 'recording') recorder.stop();
}

// ============================================================================
//  ORBE DE PARTÍCULAS
// ============================================================================
const N = 15000;             // número de partículas
const BUF = 720;             // resolución interna del buffer del orbe
const BUF_R = BUF * 0.30;    // radio de la esfera dentro del buffer
const ux = new Float32Array(N), uy = new Float32Array(N), uz = new Float32Array(N);
const jit = new Float32Array(N);
const col = new Float32Array(N * 3);

(function initPoints() {
  const golden = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < N; i++) {
    const y = 1 - (i / (N - 1)) * 2;
    const r = Math.sqrt(1 - y * y);
    const th = golden * i;
    ux[i] = Math.cos(th) * r;
    uy[i] = y;
    uz[i] = Math.sin(th) * r;
    jit[i] = Math.random();
  }
})();

function hslToRgb(h, s, l) {
  h = ((h % 360) + 360) % 360 / 360;
  const f = (n) => {
    const k = (n + h * 12) % 12;
    return l - s * Math.min(l, 1 - l) * Math.max(-1, Math.min(k - 3, 9 - k, 1));
  };
  return [f(0) * 255, f(8) * 255, f(4) * 255];
}

// Degradado vertical como en la referencia: azul/cian arriba, morado, rosa y naranja abajo
const STOPS = [[0, 200], [0.42, 275], [0.68, 335], [1, 385]];
function hueAt(t) {
  for (let i = 1; i < STOPS.length; i++) {
    if (t <= STOPS[i][0]) {
      const [t0, h0] = STOPS[i - 1], [t1, h1] = STOPS[i];
      return h0 + ((t - t0) / (t1 - t0)) * (h1 - h0);
    }
  }
  return STOPS[STOPS.length - 1][1];
}

let appliedShift = null;
function paintColors(shift) {
  appliedShift = shift;
  for (let i = 0; i < N; i++) {
    const t = (uy[i] + 1) / 2;
    const hue = hueAt(t) + shift + (jit[i] - 0.5) * 18;
    const [r, g, b] = hslToRgb(hue, 0.9, 0.6);
    col[i * 3] = r; col[i * 3 + 1] = g; col[i * 3 + 2] = b;
  }
}

const bufCanvas = document.createElement('canvas');
bufCanvas.width = bufCanvas.height = BUF;
const bctx = bufCanvas.getContext('2d');
const img = bctx.createImageData(BUF, BUF);
const px = img.data;
for (let i = 3; i < px.length; i += 4) px[i] = 255;

const TARGET = {
  //          giro   amplitud  dispersión  tono
  idle:      { spin: 0.18, amp: 0.045, scatter: 0.030, shift: 0,   glow: 1.0 },
  listening: { spin: 0.30, amp: 0.060, scatter: 0.040, shift: -35, glow: 1.15 },
  thinking:  { spin: 1.30, amp: 0.075, scatter: 0.050, shift: 20,  glow: 1.1 },
  speaking:  { spin: 0.40, amp: 0.055, scatter: 0.040, shift: 10,  glow: 1.2 },
};
const cur = { ...TARGET.idle };
let level = 0, angle = 0, W = 0, H = 0, DPR = 1, lastT = 0;

function resize() {
  DPR = Math.min(window.devicePixelRatio || 1, 2);
  W = innerWidth; H = innerHeight;
  canvas.width = W * DPR; canvas.height = H * DPR;
  ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
}
addEventListener('resize', resize);
resize();

function renderOrb(t, dt) {
  // Suaviza parámetros hacia el estado actual
  const tg = TARGET[state];
  const k = 1 - Math.exp(-dt * 3);
  for (const key in tg) cur[key] += (tg[key] - cur[key]) * k;
  if (appliedShift === null || Math.abs(cur.shift - appliedShift) > 0.6) paintColors(cur.shift);

  angle += dt * cur.spin;
  const ca = Math.cos(angle), sa = Math.sin(angle);
  const breathe = 1 + 0.018 * Math.sin(t * 1.3) + level * 0.07;
  const amp = cur.amp + level * 0.22;
  const scatter = cur.scatter + level * 0.2;
  const thinking = state === 'thinking';
  const tiltC = Math.cos(0.28), tiltS = Math.sin(0.28);

  px.fill(0);
  for (let i = 3; i < px.length; i += 4) px[i] = 255;

  for (let i = 0; i < N; i++) {
    const x0 = ux[i], y0 = uy[i], z0 = uz[i];
    // Ruido de desplazamiento suave (ondas) para dar relieve de nube
    let d = Math.sin(x0 * 2.7 + t * 0.9) + Math.sin(y0 * 3.3 - t * 0.7 + 1.3) + Math.sin(z0 * 2.4 + t * 0.6 + 2.1);
    d /= 3;
    if (thinking) d += 0.55 * Math.sin(y0 * 7 - t * 4 + x0 * 2);
    const j = jit[i];
    const r = breathe * (1 + amp * d + scatter * j * j * j * (1 + level * 2));

    let x = x0 * r, y = y0 * r, z = z0 * r;
    // Giro sobre el eje Y y una ligera inclinación
    const xr = x * ca + z * sa;
    let zr = -x * sa + z * ca;
    const yt = y * tiltC - zr * tiltS;
    zr = y * tiltS + zr * tiltC;
    const yr = yt;

    const persp = 1 / (1 - zr * 0.28);
    const sx = (BUF / 2 + xr * persp * BUF_R) | 0;
    const sy = (BUF / 2 + yr * persp * BUF_R) | 0;
    if (sx < 1 || sy < 1 || sx >= BUF - 1 || sy >= BUF - 1) continue;

    // Brillante en el borde, oscuro en el centro (como la referencia); la cara trasera se atenúa
    const rim = 1 - Math.abs(zr / r);
    let a = 0.22 + 0.78 * Math.pow(Math.max(rim, 0), 1.4);
    if (zr < 0) a *= 0.6;
    a *= (0.45 + 0.8 * j) * cur.glow;
    const big = zr > 0 && rim > 0.35;

    const ci = i * 3;
    const R = col[ci] * a, G = col[ci + 1] * a, B = col[ci + 2] * a;
    let o = (sy * BUF + sx) * 4;
    px[o] += R; px[o + 1] += G; px[o + 2] += B;
    if (big) {
      const R2 = R * 0.55, G2 = G * 0.55, B2 = B * 0.55;
      o += 4; px[o] += R2; px[o + 1] += G2; px[o + 2] += B2;
      o += BUF * 4 - 4; px[o] += R2; px[o + 1] += G2; px[o + 2] += B2;
      o += 4; px[o] += R2 * 0.7; px[o + 1] += G2 * 0.7; px[o + 2] += B2 * 0.7;
    }
  }
  bctx.putImageData(img, 0, 0);
}

const RING = { idle: '95,216,255', listening: '125,255,176', thinking: '201,160,255', speaking: '255,179,92' };

function drawHud(cx, cy, R, t) {
  const c = RING[state];
  ctx.lineWidth = 1;

  // Anillos finos
  ctx.strokeStyle = `rgba(${c},0.22)`;
  for (const m of [1.32, 1.55]) {
    ctx.beginPath(); ctx.arc(cx, cy, R * m, 0, Math.PI * 2); ctx.stroke();
  }

  // Arcos giratorios
  ctx.lineWidth = 2;
  const spin = t * (state === 'thinking' ? 1.6 : 0.25);
  ctx.strokeStyle = `rgba(${c},0.55)`;
  for (let i = 0; i < 3; i++) {
    const a0 = spin + (i * Math.PI * 2) / 3;
    ctx.beginPath(); ctx.arc(cx, cy, R * 1.32, a0, a0 + 0.7); ctx.stroke();
  }
  ctx.strokeStyle = `rgba(${c},0.35)`;
  for (let i = 0; i < 2; i++) {
    const a0 = -spin * 0.7 + i * Math.PI;
    ctx.beginPath(); ctx.arc(cx, cy, R * 1.55, a0, a0 + 1.1); ctx.stroke();
  }

  // Marcas de graduación
  ctx.lineWidth = 1;
  ctx.strokeStyle = `rgba(${c},0.35)`;
  const rot = t * 0.05;
  for (let i = 0; i < 120; i++) {
    const a = rot + (i / 120) * Math.PI * 2;
    const len = i % 10 === 0 ? 12 : 5;
    const r0 = R * 1.43;
    ctx.beginPath();
    ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
    ctx.lineTo(cx + Math.cos(a) * (r0 + len), cy + Math.sin(a) * (r0 + len));
    ctx.stroke();
  }

  // Barras de nivel de audio alrededor del anillo interior
  if (level > 0.02) {
    ctx.lineWidth = 2;
    ctx.strokeStyle = `rgba(${c},0.7)`;
    for (let i = 0; i < 72; i++) {
      const a = (i / 72) * Math.PI * 2;
      const len = 4 + level * 26 * (0.4 + 0.6 * Math.abs(Math.sin(i * 1.7 + t * 6)));
      const r0 = R * 1.2;
      ctx.beginPath();
      ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
      ctx.lineTo(cx + Math.cos(a) * (r0 + len), cy + Math.sin(a) * (r0 + len));
      ctx.stroke();
    }
  }
}

function frame(now) {
  const t = now / 1000;
  const dt = Math.min(0.05, lastT ? t - lastT : 0.016);
  lastT = t;

  // Nivel de audio activo (micro o altavoz), suavizado
  let lvl = 0;
  if (state === 'listening' && micAnalyser) {
    const v = rms(micAnalyser, micData);
    lvl = v * 5;
    if (v > SPEECH_THRESHOLD) {
      heardSpeech = true;
      silentSince = 0;
    } else if (heardSpeech) {
      silentSince ||= now;
      if (now - silentSince > SILENCE_MS) stopListening();
    } else if (now - startedAt > NO_SPEECH_MS) {
      stopListening();
    }
    if (now - startedAt > MAX_MS) stopListening();
  } else if (state === 'listening' && armed) {
    lvl = micLevel * 6;
  } else if (state === 'speaking') {
    lvl = fakeSpeech
      ? 0.25 + 0.2 * Math.abs(Math.sin(t * 9) * Math.sin(t * 3.3))
      : rms(outAnalyser, outData) * 5;
  }
  if (meterEl) meterEl.style.width = Math.min(100, micLevel * 500) + '%';
  level += (Math.min(1, lvl) - level) * (1 - Math.exp(-dt * 14));

  renderOrb(t, dt);

  // Composición en el lienzo principal
  ctx.fillStyle = '#02030a'; // fondo opaco: el buffer negro no deja un recuadro visible
  ctx.fillRect(0, 0, W, H);
  const cx = W / 2, cy = H / 2 - 14;
  const R = Math.min(W, H) * 0.25;
  const size = BUF * (R / BUF_R);
  ctx.globalCompositeOperation = 'lighter';
  ctx.imageSmoothingEnabled = true;
  ctx.filter = 'blur(10px)';
  ctx.globalAlpha = 0.55;
  ctx.drawImage(bufCanvas, cx - size / 2, cy - size / 2, size, size); // resplandor
  ctx.filter = 'none';
  ctx.globalAlpha = 1;
  ctx.drawImage(bufCanvas, cx - size / 2, cy - size / 2, size, size); // partículas nítidas
  drawHud(cx, cy, R, t);
  ctx.globalCompositeOperation = 'source-over';

  requestAnimationFrame(frame);
}


// ============================================================================
//  ESCUCHA PASIVA: doble aplauso o la palabra «Lakro»
//  El micro se procesa aquí (aplausos y detección de voz). Los clips de voz se envían al
//  servidor, donde Whisper (local) los transcribe. Flujo:
//    1) pasivo: cada frase se envía como clip; el servidor actúa solo si dice «Lakro».
//    2) armado (tras doble aplauso, «Lakro» suelto o clic en el orbe): el SIGUIENTE clip es la
//       orden, aunque no repita el nombre. Así no se pierde lo que dices mientras se transcribe.
// ============================================================================
const CLAP_MIN_PEAK = 0.12;    // pico mínimo de un aplauso (0-1). Sube si salta con ruidos
const CLAP_BG_RATIO = 10;      // el pico debe superar N veces el ruido de fondo
const CLAP_CREST = 2.8;        // pico/RMS: un aplauso es muy "puntiagudo", la voz no
const CLAP_GAP_MIN = 0.12;     // segundos entre aplausos
const CLAP_GAP_MAX = 1.0;
const VOICE_MIN_RMS = 0.006;   // volumen mínimo para considerar voz (sube si el ruido lo dispara)
const VOICE_BG_RATIO = 3;      // la voz debe superar N veces el ruido de fondo
const SEG_END_MS = 700;        // silencio que cierra una frase en pasivo
const SEG_END_ARMED_MS = 1000; // silencio que cierra una orden (se admiten pausas al pensar)
const SEG_MIN_S = 0.4;         // frases más cortas se ignoran
const SEG_MAX_S = 6;
const SEG_MAX_ARMED_S = 20;
const ARM_TIMEOUT_MS = 8000;   // si armado y no dices nada, se cancela
const WAKE_SR = 16000;

let passive = false;
let pStream = null, pSrc = null, pNode = null;
let bg = 0.004;                // ruido de fondo (RMS suavizado)
let lastClap = 0, lastOnset = -1, prevPeak = 0;
let inSeg = false, seg = [], segSamples = 0, silent = 0, cooldownUntil = 0, noVoiceUntil = 0;
let preRoll = [];
let armed = false, armStart = 0, armTimeout = 8000, finishNow = false;
let micLevel = 0;

const listenEl = document.getElementById('mListen');
const meterEl = document.querySelector('#meter b');

function listenLabel() {
  if (!passive) return;
  const running = audioCtx.state === 'running';
  listenEl.textContent = running ? 'ACTIVA' : 'PULSA PARA ACTIVAR';
  listenEl.classList.toggle('on', running);
  refreshStatus();
}
audioCtx.onstatechange = listenLabel;

function beep(freq = 880, ms = 120) {
  const o = audioCtx.createOscillator(), g = audioCtx.createGain();
  o.frequency.value = freq; o.type = 'sine';
  g.gain.setValueAtTime(0.0001, audioCtx.currentTime);
  g.gain.exponentialRampToValueAtTime(0.18, audioCtx.currentTime + 0.01);
  g.gain.exponentialRampToValueAtTime(0.0001, audioCtx.currentTime + ms / 1000);
  o.connect(g).connect(audioCtx.destination);
  o.start(); o.stop(audioCtx.currentTime + ms / 1000 + 0.02);
}

function canWake() {
  return passive && state === 'idle' && !confirmId && performance.now() > cooldownUntil;
}

// Lakro queda atento a la orden
function arm(timeoutMs = ARM_TIMEOUT_MS) {
  if (!passive || !(state === 'idle' || (state === 'listening' && !armed))) return;
  armed = true; finishNow = false;
  armStart = performance.now();
  armTimeout = timeoutMs;
  noVoiceUntil = armStart + 500;           // ignora el pitido y el propio aplauso
  inSeg = false; seg = []; segSamples = 0; preRoll = [];
  setState('listening');
}

function disarm(next = 'idle') {
  armed = false; inSeg = false; seg = []; segSamples = 0; preRoll = [];
  if (state === 'listening') setState(next);
}

function onWake(ev) {
  if (state !== 'idle') return;
  if (ev.command) return setState('thinking'); // «Lakro, ¿qué hora es?»: el servidor ya procesa la orden
  beep(880, 130);
  arm();
}

function clapWake() {
  beep(1040, 90);
  arm();
}

function resample(buf, sr) {
  const ratio = sr / WAKE_SR, n = Math.floor(buf.length / ratio), out = new Float32Array(n);
  for (let i = 0; i < n; i++) out[i] = buf[Math.floor(i * ratio)];
  return out;
}

function wavBase64(chunks, total) {
  const pcm = new Int16Array(total);
  let o = 0;
  for (const c of chunks) for (let i = 0; i < c.length; i++) pcm[o++] = Math.max(-1, Math.min(1, c[i])) * 32767;
  const head = new DataView(new ArrayBuffer(44));
  const w = (off, str) => [...str].forEach((ch, i) => head.setUint8(off + i, ch.charCodeAt(0)));
  w(0, 'RIFF'); head.setUint32(4, 36 + pcm.length * 2, true); w(8, 'WAVEfmt ');
  head.setUint32(16, 16, true); head.setUint16(20, 1, true); head.setUint16(22, 1, true);
  head.setUint32(24, WAKE_SR, true); head.setUint32(28, WAKE_SR * 2, true);
  head.setUint16(32, 2, true); head.setUint16(34, 16, true); w(36, 'data'); head.setUint32(40, pcm.length * 2, true);
  const bytes = new Uint8Array(44 + pcm.length * 2);
  bytes.set(new Uint8Array(head.buffer), 0);
  bytes.set(new Uint8Array(pcm.buffer), 44);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}

let clapFlash = 0;
function onAudio(e) {
  const input = e.inputBuffer.getChannelData(0);
  const now = performance.now();
  const dt = (input.length / audioCtx.sampleRate) * 1000;

  // --- RMS del bloque y ruido de fondo (se aprende solo mientras hay calma) ---
  let sum = 0;
  for (let i = 0; i < input.length; i++) sum += input[i] * input[i];
  const blockRms = Math.sqrt(sum / input.length);
  micLevel += (blockRms - micLevel) * 0.4;
  if (blockRms < bg * 2.5 || blockRms < 0.01) bg += (blockRms - bg) * 0.02;
  bg = Math.max(bg, 0.0015);

  if (!canWake() && !armed && !inSeg) { prevPeak = 0; preRoll = []; return; }

  // --- Detección de aplausos (sub-bloques de 256 muestras ≈ 5 ms) ---
  if (canWake() && !armed) {
    const SUB = 256;
    for (let s0 = 0; s0 + SUB <= input.length; s0 += SUB) {
      let pk = 0, sq = 0;
      for (let i = s0; i < s0 + SUB; i++) { const a = Math.abs(input[i]); if (a > pk) pk = a; sq += input[i] * input[i]; }
      const rmsSub = Math.sqrt(sq / SUB) || 1e-6;
      const onset = pk > CLAP_MIN_PEAK && pk > bg * CLAP_BG_RATIO && pk / rmsSub > CLAP_CREST && prevPeak < pk * 0.5;
      prevPeak = pk;
      if (onset && now - lastOnset > 100) {
        lastOnset = now;
        noVoiceUntil = now + 450; // el aplauso no es una frase
        const gap = (now - lastClap) / 1000;
        if (gap >= CLAP_GAP_MIN && gap <= CLAP_GAP_MAX) {
          lastClap = 0; inSeg = false; seg = []; preRoll = [];
          cooldownUntil = now + 600;
          listenEl.textContent = 'APLAUSO 2/2';
          return clapWake();
        }
        lastClap = now;
        clapFlash = now + 700;
        listenEl.textContent = 'APLAUSO 1/2';
      }
    }
  }
  if (clapFlash && now > clapFlash) { clapFlash = 0; listenLabel(); }

  // --- Cancelación del modo armado si no se dice nada ---
  if (armed && !inSeg && now - armStart > armTimeout) { disarm(); return; }

  // --- Segmentación en frases ---
  const chunk = resample(input, audioCtx.sampleRate);
  const thr = Math.max(VOICE_MIN_RMS, bg * VOICE_BG_RATIO);
  const voiced = blockRms > thr && now > noVoiceUntil;

  if (!inSeg) {
    preRoll.push(chunk);
    let pre = preRoll.reduce((a, c) => a + c.length, 0);
    while (pre > WAKE_SR * 0.5) pre -= preRoll.shift().length;
    if (voiced && (canWake() || armed)) {
      inSeg = true; silent = 0;
      seg = preRoll.slice(); segSamples = pre; preRoll = [];
    }
    return;
  }

  seg.push(chunk); segSamples += chunk.length;
  silent = voiced ? 0 : silent + dt;
  const tooLong = segSamples > WAKE_SR * (armed ? SEG_MAX_ARMED_S : SEG_MAX_S);
  const ended = silent > (armed ? SEG_END_ARMED_MS : SEG_END_MS) || tooLong || finishNow || (!armed && !canWake());
  if (!ended) return;

  inSeg = false;
  const long = segSamples > WAKE_SR * SEG_MIN_S;
  if (long && ws && ws.readyState === 1 && (armed || canWake())) {
    ws.send(JSON.stringify({ type: 'wake', armed, audio: wavBase64(seg, segSamples) }));
    if (armed) { armed = false; setState('thinking'); }
  } else if (armed && finishNow) {
    disarm();                       // clic para cancelar sin haber dicho nada
  }
  finishNow = false; seg = []; segSamples = 0; preRoll = [];
}

async function enablePassive() {
  if (passive) return;
  try {
    pStream = await navigator.mediaDevices.getUserMedia({
      // sin supresión de ruido (aplastaría los aplausos); con control de ganancia para que la voz llegue con nivel
      audio: { echoCancellation: true, noiseSuppression: false, autoGainControl: true },
    });
  } catch {
    listenEl.textContent = 'SIN PERMISO';
    return;
  }
  pSrc = audioCtx.createMediaStreamSource(pStream);
  pNode = audioCtx.createScriptProcessor(1024, 1, 1);
  pNode.onaudioprocess = onAudio;
  pSrc.connect(pNode);
  pNode.connect(audioCtx.destination); // necesario para que se ejecute; no emite sonido
  passive = true;
  audioCtx.resume().catch(() => {});
  listenLabel();
}

function disablePassive() {
  passive = false; armed = false;
  if (pNode) { pNode.disconnect(); pNode.onaudioprocess = null; }
  if (pSrc) pSrc.disconnect();
  if (pStream) pStream.getTracks().forEach((t) => t.stop());
  pStream = pSrc = pNode = null;
  inSeg = false; seg = []; preRoll = [];
  listenEl.textContent = 'APAGADA';
  listenEl.classList.remove('on');
  refreshStatus();
}

listenEl.addEventListener('click', () => (passive ? disablePassive() : enablePassive()));
// El navegador exige un gesto del usuario para procesar audio: cualquier clic o tecla lo activa
['pointerdown', 'keydown'].forEach((ev) =>
  addEventListener(ev, () => { if (audioCtx.state !== 'running') audioCtx.resume(); }, { capture: true })
);
enablePassive();

// --- Eventos de la interfaz ---------------------------------------------------
canvas.addEventListener('click', () => {
  audioCtx.resume();
  if (state === 'listening') return armed ? (inSeg ? (finishNow = true) : disarm()) : stopListening();
  if (state === 'speaking') {
    stopSpeaking();
    return setState('idle');
  }
  if (state === 'idle') {
    if (passive) { beep(1040, 90); arm(); } else startListening();
  }
});

form.addEventListener('submit', (e) => {
  e.preventDefault();
  const text = input.value.trim();
  if (!text || !ws || ws.readyState !== 1) return;
  audioCtx.resume(); // el envío cuenta como gesto del usuario: permite reproducir audio
  ws.send(JSON.stringify({ type: 'text', text }));
  input.value = '';
  setState('thinking');
});

// Reloj
function tickClock() {
  const d = new Date();
  document.getElementById('clock').textContent = d.toLocaleTimeString('es-ES');
  document.getElementById('date').textContent = d.toLocaleDateString('es-ES', { weekday: 'long', day: 'numeric', month: 'long' });
}
setInterval(tickClock, 1000);
tickClock();

setState('idle');
connect();
requestAnimationFrame(frame);
