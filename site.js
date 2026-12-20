const $ = (s) => document.querySelector(s);
const body = document.body;
const v = $('#dive');
const still = $('#still');
const blue = $('#blue');
const foam = $('#foam');
const ctx = blue.getContext('2d');
const g = foam.getContext('2d');
const topEl = $('#top');
const loadEl = $('#load');
const dialog = $('#popup');
const content = $('#content');
const standbyEl = $('#standby');

const motionQuery = matchMedia('(prefers-reduced-motion: reduce)');
let reduced = motionQuery.matches;

const DPR_CAP = 2;
const MAX_FOAM_PIXELS = 4000000;
const MIN_PRELOAD_MS = 6000;
const QUOTE_FADE_MS = 340;
const VEIL_FADE_MS = 280;
const REPLAY_HOLD_MS = 3600;
const FAST_PRELOAD_THRESHOLD_MS = 800;
const FAST_PRELOAD_MS = REPLAY_HOLD_MS + QUOTE_FADE_MS;
const PRELOAD_IDLE_TIMEOUT = 30000;
const STANDBY_PRELOAD_TIMEOUT = 30000;
const HANDOFF_MS = 380;
const WATCHDOG_MS = 60000;
const WATER_INTERVAL_MS = 40;
const TWO_PI = Math.PI * 2;

// The loop file holds f000-f002 on the intro reference; loop frame3 is its first moving pose (raw f002).
// The intro ends one frame after its last 8Hz beat. Starting the standby at frame3 makes the cut
// itself land on the next expected cadence beat: no extra hold and no mid-hold reference-to-raw shift.
const STANDBY_START_FRAME = 3;
const STANDBY_START_TIME = STANDBY_START_FRAME / 24;

let phase = 'boot';
let staticReason = '';
let visible = true;
let dialogOpen = false;
let raf = 0;
let frameRaf = 0;
let run = 0;
let launchTimer = 0;
let quoteTimer = 0;
let veilTimer = 0;
let frameStartTimer = 0;
let handoffTimer = 0;
let watchTimer = 0;
let watchElapsed = 0;
let watchLast = 0;
let introEnded = false;
let introLaunching = false;
let pendingLaunch = false;
let standbyReady = false;
let standbyFailed = false;
let standbyPromise = null;
let viewW = Math.max(1, innerWidth);
let viewH = Math.max(1, topEl.clientHeight || innerHeight);
let foamScale = 1;

blue.width = 1888;
blue.height = 1072;

function setPhase(p) {
  phase = p;
  topEl.dataset.phase = p;
}
setPhase(phase);

$('#wave').innerHTML = '<svg viewBox="0 0 800 60" preserveAspectRatio="none"><path d="M0 30 Q100 -11 200 30 T400 30 Q500 -11 600 30 T800 30V61H0Z"/></svg>'.repeat(4);

function paint(source) {
  ctx.drawImage(source, 0, 0, blue.width, blue.height);
}

function paintStill() {
  if (still.complete && still.naturalWidth) {
    paint(still);
    return;
  }
  still.addEventListener('load', () => {
    if (phase === 'handoff' || phase === 'standby' || phase === 'static') paint(still);
  }, { once: true });
}

function size() {
  viewW = Math.max(1, innerWidth);
  viewH = Math.max(1, topEl.clientHeight || innerHeight);
  const raw = Math.min(Math.max(window.devicePixelRatio || 1, 1), DPR_CAP);
  const cap = Math.sqrt(MAX_FOAM_PIXELS / Math.max(1, viewW * viewH));
  foamScale = Math.max(0.5, Math.min(raw, cap));
  foam.width = Math.max(1, Math.round(viewW * foamScale));
  foam.height = Math.max(1, Math.round(viewH * foamScale));
  g.setTransform(foamScale, 0, 0, foamScale, 0, 0);
  g.clearRect(0, 0, viewW, viewH);
}
size();
addEventListener('resize', size);

const drops = Array.from({ length: 20 }, (_, i) => [
  0.34 + (i * 0.3761) % 0.65,
  0.004 + (i * 0.0173) % 0.013,
  (i * 0.754) % 1,
]);

function canAnimate() {
  return (phase === 'handoff' || phase === 'standby') && visible && !document.hidden && !dialogOpen && !reduced;
}

function canWatch() {
  return phase === 'playing' && visible && !document.hidden && !dialogOpen && !reduced;
}

function water(ms) {
  raf = 0;
  if (!canAnimate()) return;
  if (ms - (water.last || 0) < WATER_INTERVAL_MS) {
    raf = requestAnimationFrame(water);
    return;
  }
  water.last = ms;
  const t = ms / 1000;
  const w = viewW;
  const h = viewH;
  g.clearRect(0, 0, w, h);
  if (still.naturalWidth && w > h) {
    ctx.drawImage(still, 820, 0, 1068, 360, 820, 0, 1068, 360);
    for (let y = 0; y < 344; y += 2) {
      const d = (Math.sin(y * 0.065 + t * 1.6) + Math.cos(y * 0.11 - t * 0.9)) * 7 * (1 - y / 344);
      ctx.drawImage(still, 820 + d, y, 1068 - d, 2, 820, y, 1068, 2);
    }
  }
  for (const [u, r, z] of drops) {
    const q = (z + t * (0.037 + r)) % 1;
    const x = w * u + Math.sin(t + z * 20) * 11;
    const y = h * (1 - q);
    const a = r * Math.min(w, h);
    g.fillStyle = 'rgba(105,224,255,' + (0.22 * Math.sin(q * Math.PI) ** 2) + ')';
    g.beginPath();
    g.ellipse(x, y, a, a * (0.82 + 0.15 * Math.cos(t + z * 19)), z * 7, 0, TWO_PI);
    g.fill();
    g.beginPath();
    g.arc(x + a * 0.95, y + a * 0.8, a * 0.4, 0, TWO_PI);
    g.fill();
  }
  raf = requestAnimationFrame(water);
}

function startWater() {
  if (!raf && canAnimate()) raf = requestAnimationFrame(water);
}

function stopWater() {
  if (raf) cancelAnimationFrame(raf);
  raf = 0;
  water.last = 0;
  g.clearRect(0, 0, viewW, viewH);
}

function cancelFrameLoop() {
  if (frameRaf) {
    cancelAnimationFrame(frameRaf);
    frameRaf = 0;
  }
}

function clearLoadTransition() {
  clearTimeout(quoteTimer);
  quoteTimer = 0;
  clearTimeout(veilTimer);
  veilTimer = 0;
  clearTimeout(frameStartTimer);
  frameStartTimer = 0;
  introLaunching = false;
  if (loadEl) loadEl.dataset.stage = '';
}

new IntersectionObserver(([e]) => {
  visible = e.isIntersecting;
  syncVisibility();
}).observe(topEl);

function reveal(t) {
  if (t >= 1.8) body.classList.add('logo');
  if (t >= 2.1) body.classList.add('copy');
  if (t >= 2.4) body.classList.add('nav');
}

function notifyIntroEnd() {
  if (introEnded) return;
  introEnded = true;
  document.dispatchEvent(new Event('introend'));
}

function clearWatch() {
  if (watchTimer) {
    clearInterval(watchTimer);
    watchTimer = 0;
  }
  watchElapsed = 0;
  watchLast = 0;
}

function startWatch(id) {
  clearWatch();
  watchLast = performance.now();
  watchTimer = setInterval(() => {
    const now = performance.now();
    if (id === run && canWatch()) {
      if (!watchLast) watchLast = now;
      watchElapsed += Math.max(0, now - watchLast);
      if (watchElapsed >= WATCHDOG_MS) {
        clearWatch();
        beginHandoff(id, 'watchdog');
        return;
      }
    }
    watchLast = now;
  }, 250);
}

function syncVisibility() {
  dialogOpen = dialog.open;
  if (phase === 'boot' && pendingLaunch && visible && !document.hidden && !dialogOpen && !reduced) {
    playIntro(run);
    return;
  }
  if (phase === 'playing') {
    const runnable = visible && !document.hidden && !dialogOpen && !reduced;
    if (!runnable) {
      if (!v.paused) v.pause();
      cancelFrameLoop();
    } else if (v.paused && !v.ended && v.readyState >= 2) {
      const p = v.play();
      if (!v.requestVideoFrameCallback && !frameRaf) frame(run);
      if (p && p.catch) p.catch(() => {});
    }
  }
  if (phase === 'handoff' || phase === 'standby') {
    const mode = topEl.dataset.standby;
    if (mode === 'video') {
      stopWater();
      const runnable = canAnimate();
      if (!runnable) {
        if (!standbyEl.paused) standbyEl.pause();
      } else if (standbyEl.paused && standbyEl.readyState >= 2) {
        const p = standbyEl.play();
        if (p && p.catch) {
          p.catch((err) => {
            if (err && err.name === 'AbortError') return;
            if (topEl.dataset.standby === 'video' && (phase === 'handoff' || phase === 'standby')) {
              fallbackCanvas(run);
            }
          });
        }
      }
    } else if (mode === 'canvas') {
      if (!standbyEl.paused) standbyEl.pause();
      if (canAnimate()) startWater();
      else stopWater();
    } else {
      stopWater();
    }
  }
}

function arm({ preserveScroll = false } = {}) {
  clearTimeout(launchTimer);
  launchTimer = 0;
  clearTimeout(handoffTimer);
  handoffTimer = 0;
  clearWatch();
  cancelFrameLoop();
  clearLoadTransition();
  pendingLaunch = false;
  topEl.dataset.standby = '';
  try { standbyEl.pause(); } catch (e) {}
  try { standbyEl.currentTime = STANDBY_START_TIME; } catch (e) {}
  stopWater();
  try { v.pause(); } catch (e) {}
  try { v.currentTime = 0; } catch (e) {}
  staticReason = '';
  topEl.dataset.staticReason = '';
  introEnded = false;
  setPhase('boot');
  body.className = '';
  void body.offsetWidth;
  body.className = 'boot';
  $('#menu').setAttribute('aria-expanded', 'false');
  if (!preserveScroll) window.scrollTo({ top: 0, behavior: 'instant' });
  g.clearRect(0, 0, viewW, viewH);
  ctx.clearRect(0, 0, blue.width, blue.height);
}

function stopStandby() {
  try { standbyEl.pause(); } catch (e) {}
}

function fallbackCanvas(id) {
  if (id !== run || phase === 'static' || reduced) return;
  topEl.dataset.standby = 'canvas';
  stopStandby();
  if (phase === 'handoff' || phase === 'standby') {
    paintStill();
    syncVisibility();
  }
}

function prepareStandbyVideo(id) {
  if (id !== run || reduced || !standbyReady || standbyEl.readyState < 2) return false;
  topEl.dataset.standby = 'video';
  try {
    standbyEl.pause();
    if (Math.abs(standbyEl.currentTime - STANDBY_START_TIME) > 0.0005) {
      standbyEl.currentTime = STANDBY_START_TIME;
    }
  } catch (e) {}
  standbyEl.muted = true;
  return true;
}

function startStandbyPlayback(id) {
  let p;
  try {
    p = standbyEl.play();
  } catch (err) {
    return false;
  }
  if (p && typeof p.then === 'function') {
    p.catch((err) => {
      if (err && err.name === 'AbortError') return;
      if (id === run && topEl.dataset.standby === 'video' && phase === 'standby') {
        fallbackCanvas(id);
      }
    });
  }
  return true;
}

function beginHandoff(id, reason) {
  if (id !== run || phase !== 'playing') return;
  clearWatch();
  cancelFrameLoop();
  clearLoadTransition();
  if (reduced) {
    enterStatic(id, 'reduced');
    return;
  }
  staticReason = '';
  topEl.dataset.staticReason = '';
  if (prepareStandbyVideo(id) && startStandbyPlayback(id)) {
    setPhase('standby');
    body.classList.remove('boot', 'playing');
    reveal(9);
    notifyIntroEnd();
    try { v.pause(); } catch (e) {}
    syncVisibility();
    return;
  }
  standbyEl.pause();
  topEl.dataset.standby = 'canvas';
  paintStill();
  setPhase('handoff');
  body.classList.remove('boot');
  reveal(9);
  notifyIntroEnd();
  syncVisibility();
  upgradeStandbyWhenReady(id);
  clearTimeout(handoffTimer);
  handoffTimer = setTimeout(() => {
    handoffTimer = 0;
    finishStandby(id);
  }, HANDOFF_MS);
}

function upgradeStandbyWhenReady(id) {
  if (reduced || standbyReady || standbyFailed) return;
  startStandbyPreload().then((ok) => {
    if (!ok || id !== run || reduced || topEl.dataset.standby !== 'canvas') return;
    if (phase !== 'handoff' && phase !== 'standby') return;
    clearTimeout(handoffTimer);
    handoffTimer = 0;
    if (prepareStandbyVideo(id) && startStandbyPlayback(id)) {
      if (phase === 'handoff') {
        setPhase('standby');
        body.classList.remove('playing', 'boot');
        try { v.pause(); } catch (e) {}
      }
      syncVisibility();
    }
  });
}

function finishStandby(id) {
  if (id !== run || phase !== 'handoff') return;
  clearTimeout(handoffTimer);
  handoffTimer = 0;
  setPhase('standby');
  body.classList.remove('playing', 'boot');
  reveal(9);
  try { v.pause(); } catch (e) {}
  syncVisibility();
}

function enterStandbyNow(id, reason) {
  if (id !== run) return;
  clearTimeout(launchTimer);
  launchTimer = 0;
  clearTimeout(handoffTimer);
  handoffTimer = 0;
  clearWatch();
  cancelFrameLoop();
  clearLoadTransition();
  pendingLaunch = false;
  if (!preloadReady) cancelActivePreload();
  try { v.pause(); } catch (e) {}
  if (reduced) {
    enterStatic(id, 'reduced');
    return;
  }
  staticReason = '';
  topEl.dataset.staticReason = '';
  if (prepareStandbyVideo(id) && startStandbyPlayback(id)) {
    setPhase('standby');
    body.classList.remove('boot', 'playing');
    reveal(9);
    notifyIntroEnd();
    syncVisibility();
    return;
  }
  standbyEl.pause();
  topEl.dataset.standby = 'canvas';
  paintStill();
  setPhase('standby');
  body.classList.remove('boot', 'playing');
  reveal(9);
  notifyIntroEnd();
  syncVisibility();
  upgradeStandbyWhenReady(id);
}

function enterStatic(id, reason) {
  if (id !== run) return;
  clearTimeout(launchTimer);
  launchTimer = 0;
  clearTimeout(handoffTimer);
  handoffTimer = 0;
  clearWatch();
  cancelFrameLoop();
  clearLoadTransition();
  pendingLaunch = false;
  if (!preloadReady) cancelActivePreload();
  try { v.pause(); } catch (e) {}
  stopStandby();
  topEl.dataset.standby = '';
  stopWater();
  setPhase('static');
  staticReason = reason;
  topEl.dataset.staticReason = reason;
  body.classList.remove('boot', 'playing');
  reveal(9);
  paintStill();
  notifyIntroEnd();
}

function skipIntro() {
  if (!run || phase === 'standby' || phase === 'static') return;
  if (reduced) {
    enterStatic(run, 'reduced');
    return;
  }
  if (phase === 'handoff') {
    finishStandby(run);
    return;
  }
  if (phase === 'boot' && !preloadReady) {
    cancelActivePreload();
  }
  enterStandbyNow(run, 'skip');
}

function frame(id) {
  frameRaf = 0;
  if (run !== id || phase !== 'playing') return;
  if (v.readyState >= 2) reveal(v.currentTime);
  if (v.requestVideoFrameCallback) {
    v.requestVideoFrameCallback(() => frame(id));
  } else if (canWatch() && !v.paused) {
    frameRaf = requestAnimationFrame(() => frame(id));
  }
}

let preloadReady = false;
let preloadPromise = null;
let preloadStart = 0;
let preloadUrl = '';
let preloadBox = null;
let introSrc = '';
let cancelPreloadFn = null;

function cancelActivePreload() {
  if (cancelPreloadFn) {
    const fn = cancelPreloadFn;
    cancelPreloadFn = null;
    preloadPromise = null;
    preloadReady = false;
    fn();
  }
}

const quote = $('.quote');
if (quote) {
  const box = document.createElement('div');
  box.id = 'bufferStatus';
  preloadBox = box;
  box.style.cssText = 'margin:26px auto 0;width:min(230px,56vw);font:700 10px/1.5 Arial,sans-serif;letter-spacing:.14em;color:#1d384a;text-align:center';
  box.innerHTML = '<div id="bufferLabel">PRELOADING OPENING · 0%</div><div style="height:3px;margin-top:8px;background:#d7eef7;overflow:hidden;border-radius:2px"><i id="bufferBar" style="display:block;width:0;height:100%;background:#029eeb;border-radius:2px;transition:width .16s linear"></i></div>';
  quote.appendChild(box);
  const retryPreload = () => {
    if (!preloadPromise && !preloadReady) begin();
  };
  box.addEventListener('click', retryPreload);
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      retryPreload();
    }
  });
}

function bufferUI(p, text) {
  const bar = $('#bufferBar');
  const lab = $('#bufferLabel');
  const clamped = Math.max(0, Math.min(100, p));
  if (bar) bar.style.width = clamped + '%';
  if (lab) lab.textContent = text || ('PRELOADING OPENING · ' + Math.floor(clamped) + '%');
  if (preloadBox) {
    const retryable = Boolean(text && text.indexOf('FAILED') >= 0);
    preloadBox.style.cursor = retryable ? 'pointer' : 'default';
    if (retryable) {
      preloadBox.setAttribute('role', 'button');
      preloadBox.tabIndex = 0;
      preloadBox.setAttribute('aria-label', 'Preload failed. Retry preloading opening');
    } else {
      preloadBox.removeAttribute('role');
      preloadBox.removeAttribute('tabindex');
      preloadBox.removeAttribute('aria-label');
    }
  }
}

function mediaReady(timeout = 45000) {
  return new Promise((resolve, reject) => {
    let timer = 0;
    const cleanup = () => {
      clearTimeout(timer);
      v.removeEventListener('loadeddata', ok);
      v.removeEventListener('error', bad);
    };
    const ok = () => {
      cleanup();
      resolve();
    };
    const bad = () => {
      cleanup();
      reject(new Error('video load failed'));
    };
    v.addEventListener('loadeddata', ok);
    v.addEventListener('error', bad);
    timer = setTimeout(() => {
      cleanup();
      reject(new Error('video ready timeout'));
    }, timeout);
    v.load();
  });
}

async function preload() {
  const src = v.dataset.src || v.getAttribute('src');
  if (!src) throw new Error('missing video source');
  if (location.protocol === 'file:') {
    v.src = src;
    introSrc = src;
    v.preload = 'auto';
    await mediaReady();
    return;
  }
  const ctrl = new AbortController();
  let idle = 0;
  let cancelled = false;
  const clearCancel = () => {
    if (cancelPreloadFn === doCancel) cancelPreloadFn = null;
  };
  const doCancel = () => {
    cancelled = true;
    clearCancel();
    ctrl.abort();
  };
  cancelPreloadFn = doCancel;
  const kick = () => {
    clearTimeout(idle);
    idle = setTimeout(() => ctrl.abort(), PRELOAD_IDLE_TIMEOUT);
  };
  try {
    kick();
    const resp = await fetch(src, { cache: 'force-cache', signal: ctrl.signal });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    const total = Number(resp.headers.get('content-length')) || 0;
    let blob;
    if (resp.body && resp.body.getReader) {
      const reader = resp.body.getReader();
      const parts = [];
      let got = 0;
      while (true) {
        kick();
        const step = await reader.read();
        if (step.done) break;
        parts.push(step.value);
        got += step.value.length;
        bufferUI(total ? (got / total) * 100 : 0);
      }
      blob = new Blob(parts, { type: 'video/mp4' });
    } else {
      kick();
      blob = await resp.blob();
    }
    clearTimeout(idle);
    clearCancel();
    bufferUI(100, 'OPENING PRELOADED · 100%');
    if (preloadUrl) URL.revokeObjectURL(preloadUrl);
    preloadUrl = URL.createObjectURL(blob);
    v.src = preloadUrl;
    introSrc = preloadUrl;
    v.preload = 'auto';
    await mediaReady();
  } catch (err) {
    clearTimeout(idle);
    clearCancel();
    if (cancelled) {
      const abortErr = new Error('preload cancelled');
      abortErr.code = 'PRELOAD_CANCELLED';
      throw abortErr;
    }
    bufferUI(0, 'CONNECTING OPENING · DIRECT');
    v.src = src;
    introSrc = src;
    v.preload = 'auto';
    await mediaReady();
  } finally {
    clearTimeout(idle);
    clearCancel();
  }
}

function startPreload() {
  if (preloadPromise) return preloadPromise;
  preloadStart = performance.now();
  bufferUI(0, 'PRELOADING OPENING · 0%');
  const current = preload()
    .then(() => {
      if (preloadPromise !== current) return;
      preloadReady = true;
      bufferUI(100, 'OPENING READY');
    })
    .catch((err) => {
      if (preloadPromise === current) {
        preloadPromise = null;
        preloadReady = false;
        if (!err || err.code !== 'PRELOAD_CANCELLED') {
          bufferUI(0, 'PRELOAD FAILED · CLICK HERE TO RETRY');
        }
      }
      throw err;
    });
  preloadPromise = current;
  return current;
}

function onPlayStarted(id) {
  if (id !== run || phase !== 'boot') return;
  introLaunching = false;
  setPhase('playing');
  startWatch(id);
  frame(id);
  if (loadEl) {
    loadEl.dataset.stage = 'veil-out';
    clearTimeout(veilTimer);
    veilTimer = setTimeout(() => {
      veilTimer = 0;
      if (id !== run) return;
      body.classList.remove('boot');
      loadEl.dataset.stage = '';
    }, VEIL_FADE_MS + 40);
  } else {
    body.classList.remove('boot');
  }
}

function playIntro(id) {
  if (id !== run || phase !== 'boot' || introLaunching) return;
  pendingLaunch = false;
  introLaunching = true;
  v.muted = true;

  const beginVideo = () => {
    if (id !== run || phase !== 'boot') return;
    if (!visible || document.hidden || dialogOpen) {
      clearLoadTransition();
      pendingLaunch = true;
      return;
    }
    // Unlock overflow while the pure-white veil is still opaque so scrollbar
    // layout settles before any video frame becomes visible.
    body.classList.add('playing');
    requestAnimationFrame(() => {
      if (id !== run || phase !== 'boot') return;
      let p;
      try {
        p = v.play();
      } catch (err) {
        enterStandbyNow(id, 'play-failed');
        return;
      }
      const revealWhenActive = () => {
        if (id !== run) return;
        if (phase !== 'boot') {
          try { v.pause(); } catch (e) {}
          return;
        }
        let done = false;
        const finish = () => {
          if (done) return;
          done = true;
          clearTimeout(frameStartTimer);
          frameStartTimer = 0;
          onPlayStarted(id);
        };
        if (document.hidden === false && v.requestVideoFrameCallback) {
          frameStartTimer = setTimeout(finish, 120);
          v.requestVideoFrameCallback(finish);
        } else {
          finish();
        }
      };
      if (p && typeof p.then === 'function') {
        p.then(revealWhenActive).catch(() => {
          if (id === run && phase === 'boot') enterStandbyNow(id, 'play-failed');
        });
      } else {
        revealWhenActive();
      }
    });
  };

  // Stage 1: fade out the quote & progress bar on solid white before playback,
  // so text never double-exposes over the intro video; Stage 2 dissolves the
  // pure-white veil once the video decoder is actively presenting frames.
  if (loadEl) {
    loadEl.dataset.stage = 'quote-out';
    clearTimeout(quoteTimer);
    quoteTimer = setTimeout(() => {
      quoteTimer = 0;
      beginVideo();
    }, QUOTE_FADE_MS);
  } else {
    beginVideo();
  }
}

function launch(id, delay) {
  clearTimeout(launchTimer);
  launchTimer = 0;
  launchTimer = setTimeout(() => {
    launchTimer = 0;
    if (id !== run || phase !== 'boot' || reduced) return;
    if (!visible || document.hidden || dialogOpen) {
      pendingLaunch = true;
      return;
    }
    playIntro(id);
  }, delay);
}

function startStandbyPreload() {
  if (standbyReady) return Promise.resolve(true);
  if (standbyPromise) return standbyPromise;
  if (reduced || !standbyEl || !standbyEl.dataset.src) return Promise.resolve(false);
  const src = standbyEl.dataset.src;
  standbyFailed = false;
  standbyPromise = new Promise((resolve) => {
    let settled = false;
    let timer = 0;
    let onSeeked = null;
    const cleanup = () => {
      clearTimeout(timer);
      standbyEl.removeEventListener('loadeddata', onLoaded);
      standbyEl.removeEventListener('error', onError);
      if (onSeeked) standbyEl.removeEventListener('seeked', onSeeked);
    };
    const finish = (ok) => {
      if (settled) return;
      settled = true;
      cleanup();
      standbyPromise = null;
      standbyReady = ok;
      standbyFailed = !ok;
      resolve(ok);
    };
    const onError = () => finish(false);
    const onLoaded = () => {
      if (Math.abs(standbyEl.currentTime - STANDBY_START_TIME) <= 0.0005) {
        finish(true);
        return;
      }
      onSeeked = () => finish(true);
      standbyEl.addEventListener('seeked', onSeeked, { once: true });
      try {
        standbyEl.currentTime = STANDBY_START_TIME;
      } catch (e) {
        finish(true);
      }
    };
    standbyEl.addEventListener('loadeddata', onLoaded);
    standbyEl.addEventListener('error', onError);
    timer = setTimeout(() => finish(false), STANDBY_PRELOAD_TIMEOUT);
    standbyEl.preload = 'auto';
    standbyEl.src = src;
    standbyEl.load();
  });
  return standbyPromise;
}

function begin() {
  const id = ++run;
  const startedAt = performance.now();
  arm();
  v.muted = true;
  standbyFailed = false;
  // Prioritize the intro video first so the stand-by clip does not compete for bandwidth
  // or block playback start. Once the intro is ready, pre-fetch stand-by in the background
  // during the hold + 6s intro playback window (with seamless canvas-to-video upgrade if late).
  startPreload()
    .then(() => {
      if (run !== id || phase !== 'boot') return;
      if (!reduced && !standbyReady) startStandbyPreload();
      const rest = Math.max(250, REPLAY_HOLD_MS - (performance.now() - startedAt));
      launch(id, rest);
    })
    .catch(() => {});
}

function startInitial() {
  const id = ++run;
  arm();
  v.muted = true;
  // Download only the intro clip up front; kick off stand-by preload in the background as soon
  // as the intro is ready so both clips never fight for first-screen bandwidth.
  startPreload()
    .then(() => {
      if (run !== id || phase !== 'boot') return;
      if (!reduced && !standbyReady) startStandbyPreload();
      const elapsed = performance.now() - preloadStart;
      const targetHold = elapsed <= FAST_PRELOAD_THRESHOLD_MS ? FAST_PRELOAD_MS : MIN_PRELOAD_MS;
      const rest = Math.max(250, targetHold - QUOTE_FADE_MS - elapsed);
      bufferUI(100, rest > 250 ? 'OPENING READY · STARTING SOON' : 'OPENING READY');
      clearTimeout(launchTimer);
      launchTimer = setTimeout(() => {
        launchTimer = 0;
        if (run !== id || phase !== 'boot') return;
        launch(id, 0);
      }, rest);
    })
    .catch(() => {});
}

v.onended = () => beginHandoff(run, 'ended');
v.onerror = () => {
  if (phase === 'playing' || phase === 'handoff') {
    if (reduced) enterStatic(run, 'video-error');
    else enterStandbyNow(run, 'video-error');
  }
};
standbyEl.addEventListener('error', () => {
  standbyReady = false;
  standbyFailed = true;
  if (topEl.dataset.standby === 'video' && (phase === 'handoff' || phase === 'standby')) {
    fallbackCanvas(run);
  }
});

$('#replay').onclick = () => {
  if (reduced) {
    window.scrollTo(0, 0);
    return;
  }
  begin();
};
$('#menu').onclick = () => $('#menu').setAttribute('aria-expanded', body.classList.toggle('expanded'));
$('nav').onclick = (e) => {
  if (e.target.matches('a,button')) {
    body.classList.remove('expanded');
    $('#menu').setAttribute('aria-expanded', 'false');
  }
};

const info = {
  features: [
    'Features',
    'Follow the school calendar, build friendships and face the Dark Hour. Time spent with others opens new paths in battle.',
  ],
  system: [
    'Game System',
    'Plan each day on Tatsumi Port Island. After midnight, explore Tartarus with your party, exploit enemy weaknesses and pass the turn to an ally.',
  ],
};

document.querySelectorAll('[data-info]').forEach((btn) => {
  btn.onclick = () => {
    const entry = info[btn.dataset.info];
    if (!entry) return;
    const [name, text] = entry;
    const section = document.createElement('section');
    const heading = document.createElement('h2');
    heading.textContent = name;
    const para = document.createElement('p');
    para.textContent = text;
    const cta = document.createElement('button');
    cta.type = 'button';
    cta.textContent = 'Explore the story　↓';
    cta.onclick = () => {
      dialog.close();
      $('#story').scrollIntoView();
    };
    section.append(heading, para, cta);
    content.replaceChildren(section);
    dialog.showModal();
    syncVisibility();
  };
});

$('#pv').onclick = async () => {
  if (!preloadReady) {
    const section = document.createElement('section');
    const heading = document.createElement('h2');
    heading.textContent = 'Trailer';
    const para = document.createElement('p');
    para.textContent = 'Preparing trailer, please wait…';
    section.append(heading, para);
    content.replaceChildren(section);
    dialog.showModal();
    syncVisibility();
    try {
      await startPreload();
    } catch (e) {
      if (dialog.open) dialog.close();
      return;
    }
    if (!dialog.open) return;
  }
  const player = document.createElement('video');
  player.controls = true;
  player.playsInline = true;
  player.src = introSrc || preloadUrl || v.dataset.src || '';
  content.replaceChildren(player);
  if (!dialog.open) {
    dialog.showModal();
    syncVisibility();
  }
  player.play().catch(() => {});
};

$('#close').onclick = () => dialog.close();
dialog.onclick = (e) => {
  if (e.target === dialog) dialog.close();
};
dialog.addEventListener('toggle', () => {
  dialogOpen = dialog.open;
  syncVisibility();
});
dialog.onclose = () => {
  content.querySelector('video')?.pause();
  content.replaceChildren();
  dialogOpen = false;
  syncVisibility();
};

addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  if (dialog.open || body.classList.contains('expanded')) {
    body.classList.remove('expanded');
    $('#menu').setAttribute('aria-expanded', 'false');
    return;
  }
  if (phase === 'boot' || phase === 'playing' || phase === 'handoff') skipIntro();
});

motionQuery.addEventListener('change', onMotionChange);
function onMotionChange(e) {
  reduced = !!e.matches;
  if (reduced) {
    if (phase !== 'static') enterStatic(run, 'reduced');
    else {
      stopWater();
      syncVisibility();
    }
  } else if (phase === 'static' && staticReason === 'reduced') {
    standbyFailed = false;
    enterStandbyNow(run, 'motion-off');
  } else {
    syncVisibility();
  }
}

document.addEventListener('visibilitychange', syncVisibility);
addEventListener('pageshow', syncVisibility);

if (reduced) {
  const id = ++run;
  arm();
  v.muted = true;
  enterStatic(id, 'reduced');
} else if (location.hash) {
  const id = ++run;
  arm({ preserveScroll: true });
  v.muted = true;
  enterStandbyNow(id, 'hash');
} else {
  startInitial();
}
