(() => {
  "use strict";
  const project = new URLSearchParams(location.search).get("project");
  const canvas = document.querySelector("#out");
  const context = canvas.getContext("2d");
  const resources = new Map();
  const pictures = new Map();
  const active = new Set();
  const audioAssets = new Map();
  const audioVoices = new Map();
  const decodeQueue = [];
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  const OfflineAudioContextClass = window.OfflineAudioContext || window.webkitOfflineAudioContext;
  const MAX_ENCODED_BYTES = 24 * 1024 * 1024;
  const MAX_BUFFER_BYTES = 72 * 1024 * 1024;
  const AUDIO_CACHE_BYTES = 160 * 1024 * 1024;
  let timeline;
  let patches = {};
  let useEdits = true;
  let time = 0;
  let playing = false;
  let anchor = 0;
  let raf = 0;
  let seekToken = 0;
  let playbackToken = 0;
  let problem = "";
  let audio = {mode: "auto", path: null};
  let automaticSound = null;
  let soundtrack = null;
  let audioContext = null;
  let decodeContext = null;
  let decoding = 0;
  let audioClock = null;
  let audioStartDeadline = 0;
  let playbackAudio = "stream";
  let waitingForAudio = false;
  let reachedEnd = false;

  function inFrame(layer, at) {
    return at >= layer.start - 1e-8 && at < layer.end - 1e-8;
  }

  function mediaUrl(layer) {
    return layer.id === "__local_sound" ? "/sound/" + project :
      (layer.kind === "audio" ? "/material-audio/" : "/material/") + project + "/" + layer.id;
  }

  function resourceFor(layer) {
    if (resources.has(layer.id)) return resources.get(layer.id);
    const entry = {element: null, ready: null};
    resources.set(layer.id, entry);
    const url = mediaUrl(layer);
    if (layer.kind === "image") {
      entry.ready = CanvasLayers.loadImage(url).then(element => { entry.element = element; });
    } else {
      const element = document.createElement(layer.kind);
      element.preload = "auto";
      element.playsInline = true;
      element.volume = layer.volume;
      element.playbackRate = layer.rate;
      element.muted = layer.kind === "video" && audio.mode !== "auto";
      entry.element = element;
      entry.ready = new Promise((resolve, reject) => {
        function complete(error) {
          clearTimeout(timer);
          entry.cancel = null;
          element.removeEventListener("loadeddata", loaded);
          element.removeEventListener("error", failed);
          if (error) reject(error);
          else resolve();
        }
        function loaded() {
          entry.origin = element.currentTime;
          complete();
        }
        function failed() {
          complete(new Error("无法解码 " + layer.src));
        }
        const timer = setTimeout(failed, layer.kind === "audio" ? 65000 : 14000);
        entry.cancel = () => complete();
        element.addEventListener("loadeddata", loaded, {once: true});
        element.addEventListener("error", failed, {once: true});
      });
      element.src = url;
    }
    entry.ready = entry.ready.catch(error => {
      entry.broken = true;
      if (resources.get(layer.id) === entry) problem = error.message || ("无法读取 " + layer.src);
    });
    return entry;
  }

  function releaseResource(id) {
    const entry = resources.get(id);
    resources.delete(id);
    entry?.cancel?.();
    if (entry?.element instanceof HTMLMediaElement) {
      entry.element.pause();
      entry.element.removeAttribute("src");
      entry.element.load();
    }
  }

  function patchFor(layer) {
    return (useEdits && patches["item:" + layer.id]) || {};
  }

  function paint() {
    context.fillStyle = "#090b0e";
    context.fillRect(0, 0, canvas.width, canvas.height);
    for (const layer of timeline.layers) {
      if (layer.kind === "audio" || !inFrame(layer, time)) continue;
      const patch = patchFor(layer);
      if (patch.hidden) continue;
      const x = layer.x + (patch.dx || 0);
      const y = layer.y + (patch.dy || 0);
      const scale = patch.scale ?? 1;
      if (layer.kind === "text") {
        CanvasLayers.text(context, patch.text ?? layer.text, x, y, layer.size * scale, layer.color);
      } else {
        const replacement = patch.replacement && pictures.get(patch.replacement.id);
        const entry = resourceFor(layer);
        const asset = replacement || (!entry.broken && entry.element);
        context.globalAlpha = layer.opacity;
        CanvasLayers.image(context, asset, x, y, layer.width * scale, layer.height * scale, layer.fit);
        context.globalAlpha = 1;
      }
    }
  }

  function loopLength(layer) {
    if (layer.kind !== "audio" || (layer.loops ?? 1) <= 1 && !layer.loopPhase) return 0;
    return layer.loopLength || 0;
  }

  function sourceAt(layer, elapsed) {
    const period = loopLength(layer);
    const phase = elapsed + (layer.loopPhase || 0);
    return (layer.in || 0) + (period ? phase % period : elapsed) * layer.rate;
  }

  function gainAt(layer, elapsed) {
    const position = elapsed + (layer.envelopeOffset || 0);
    const length = layer.envelopeLength ?? (layer.end - layer.start);
    const fadeIn = layer.fadeIn ? Math.max(0, Math.min(1, position / layer.fadeIn)) : 1;
    const fadeOut = layer.fadeOut ? Math.max(0, Math.min(1, (length - position) / layer.fadeOut)) : 1;
    return layer.volume * fadeIn * fadeOut;
  }

  function mediaAt(layer, element, at) {
    const origin = resources.get(layer.id).origin || 0;
    const target = origin + sourceAt(layer, Math.max(0, at - layer.start));
    return Math.max(0, Number.isFinite(element.duration) ? Math.min(element.duration - 0.001, target) : target);
  }

  async function moveMedia(layer, at, frameAccurate = false, tolerance = frameAccurate ? 0.00001 : 0.095, keep = () => true) {
    const entry = resourceFor(layer);
    await entry.ready;
    if (!keep() || entry.broken || resources.get(layer.id) !== entry || layer.kind === "image") return;
    const media = entry.element;
    if (media.readyState < 1) return;
    const target = mediaAt(layer, media, at);
    if (Math.abs(media.currentTime - target) < tolerance && (!frameAccurate || !media.seeking)) return;
    if (!frameAccurate) {
      media.currentTime = target;
      return;
    }
    await new Promise(resolve => {
      function finish() {
        clearTimeout(timer);
        media.removeEventListener("seeked", finish);
        resolve();
      }
      const timer = setTimeout(finish, 2000);
      media.addEventListener("seeked", finish, {once: true});
      if (!media.seeking || Math.abs(media.currentTime - target) >= tolerance) media.currentTime = target;
    });
  }

  function audioKey(layer) {
    return (layer.id === "__local_sound" ? "external:" : "material:") + layer.src;
  }

  function fitsAudioBuffer(header, length, layer) {
    if (header[0] === 102 && header[1] === 76 && header[2] === 97 && header[3] === 67 && (header[4] & 127) === 0) {
      // FFmpeg's seekable FLAC cache records sample count and channel count in STREAMINFO.
      const rate = header[18] * 4096 + header[19] * 16 + (header[20] >> 4);
      const channels = ((header[20] >> 1) & 7) + 1;
      const frames = (header[21] & 15) * 4294967296 + new DataView(header.buffer).getUint32(22);
      const duration = frames ? frames / rate : layer.sourceDuration;
      return duration > 0 ? duration * 48000 * channels * 4 <= MAX_BUFFER_BYTES : length < 4 * 1024 * 1024;
    }
    return layer.sourceDuration > 0
      ? layer.sourceDuration * 48000 * 8 * 4 <= MAX_BUFFER_BYTES
      : length < 4 * 1024 * 1024;
  }

  async function readAudioBuffer(layer, signal) {
    const response = await fetch(mediaUrl(layer), {signal});
    const length = Number(response.headers.get("content-length"));
    const reader = response.body?.getReader();
    if (!reader) throw new Error("读取音频失败");
    try {
      if (!response.ok || !Number.isInteger(length) || length < 26 || length > MAX_ENCODED_BYTES) throw new Error("使用流式音频播放");
      const data = new Uint8Array(length);
      let offset = 0;
      let checked = false;
      while (offset < length) {
        const {done, value} = await reader.read();
        if (done || offset + value.length > length) throw new Error("音频数据不完整");
        data.set(value, offset);
        offset += value.length;
        if (!checked && offset >= 26) {
          if (!fitsAudioBuffer(data, length, layer)) throw new Error("使用流式音频播放");
          checked = true;
        }
      }
      decodeContext ||= new OfflineAudioContextClass(1, 1, 48000);
      return await decodeContext.decodeAudioData(data.buffer);
    } finally {
      reader.cancel().catch(() => {});
    }
  }

  function cacheAudio(asset, buffer) {
    const bytes = buffer.length * buffer.numberOfChannels * 4;
    if (bytes > MAX_BUFFER_BYTES || audioAssets.get(asset.key) !== asset) return;
    const cached = [...audioAssets.values()].filter(item => item.buffer);
    let total = cached.reduce((sum, item) => sum + item.bytes, bytes);
    const idleBefore = performance.now() - 1250;
    for (const item of cached.sort((a, b) => a.lastUse - b.lastUse)) {
      if (total <= AUDIO_CACHE_BYTES) break;
      if (item.lastUse >= idleBefore) break;
      audioAssets.delete(item.key);
      total -= item.bytes;
    }
    if (total <= AUDIO_CACHE_BYTES) Object.assign(asset, {buffer, bytes});
  }

  function decodeAudioQueue() {
    while (decoding < 2 && decodeQueue.length) {
      const asset = decodeQueue.shift();
      if (audioAssets.get(asset.key) !== asset) continue;
      decoding++;
      const timeout = setTimeout(() => asset.controller.abort(), 65000);
      readAudioBuffer(asset.layer, asset.controller.signal).then(buffer => cacheAudio(asset, buffer))
        .catch(() => { /* Large or unsupported files use the warmed media-element path. */ })
        .finally(() => {
          clearTimeout(timeout);
          asset.loading = false;
          decoding--;
          decodeAudioQueue();
        });
    }
  }

  function prepareAudio(layer) {
    if (!AudioContextClass || !OfflineAudioContextClass) return null;
    const key = audioKey(layer);
    let asset = audioAssets.get(key);
    if (!asset) {
      asset = {key, layer, buffer: null, loading: true, lastUse: 0, controller: new AbortController()};
      audioAssets.set(key, asset);
      decodeQueue.push(asset);
      decodeAudioQueue();
    }
    asset.lastUse = performance.now();
    return asset;
  }

  function scheduleGain(gain, layer, when, elapsed) {
    const offset = layer.envelopeOffset || 0;
    const length = layer.envelopeLength ?? (layer.end - layer.start);
    const finish = layer.end - layer.start;
    const middle = [0, layer.fadeIn || 0, length - (layer.fadeOut || 0), length]
      .map(position => position - offset)
      .filter(position => position > elapsed && position < finish);
    const boundaries = [elapsed, ...new Set(middle), finish].sort((a, b) => a - b);
    gain.setValueAtTime(gainAt(layer, elapsed), when);
    for (let index = 1; index < boundaries.length; index++) {
      const from = boundaries[index - 1];
      const to = boundaries[index];
      const insideBothRamps = from + offset < layer.fadeIn && to + offset > length - layer.fadeOut;
      const steps = insideBothRamps ? 12 : 1;
      for (let step = 1; step <= steps; step++) {
        const position = from + (to - from) * step / steps;
        gain.linearRampToValueAtTime(gainAt(layer, position), when + position - elapsed);
      }
    }
  }

  function stopVoice(id) {
    const voice = audioVoices.get(id);
    if (!voice) return;
    audioVoices.delete(id);
    voice.source.stop();
    voice.source.disconnect();
    voice.gain.disconnect();
  }

  function bufferedAudio(layer, asset) {
    const buffer = asset?.buffer;
    const loop = loopLength(layer);
    if (!buffer || (layer.in || 0) >= buffer.duration) return null;
    if (loop && (layer.in || 0) + loop * layer.rate > buffer.duration + 0.02) return null;
    return buffer;
  }

  function canScheduleAudio(layer) {
    // Retimed ordinary clips keep the media element's pitch-preserving playback.
    return layer.rate === 1 || Boolean(loopLength(layer));
  }

  function scheduleAudio(layer, buffer, at) {
    if (audioVoices.has(layer.id)) return;
    const when = Math.max(audioContext.currentTime, audioClock + Math.max(layer.start, at));
    const finish = audioClock + layer.end;
    if (when >= finish) return;
    const elapsed = Math.max(0, when - audioClock - layer.start);
    const length = loopLength(layer);
    const offset = length ? Math.min(sourceAt(layer, elapsed), buffer.duration - 1 / buffer.sampleRate) : sourceAt(layer, elapsed);
    if (offset >= buffer.duration) return;
    const gain = audioContext.createGain();
    const source = audioContext.createBufferSource();
    source.buffer = buffer;
    source.playbackRate.value = layer.rate;
    if (length) {
      source.loop = true;
      source.loopStart = layer.in || 0;
      source.loopEnd = Math.min(source.loopStart + length * layer.rate, buffer.duration);
    }
    source.connect(gain);
    gain.connect(audioContext.destination);
    scheduleGain(gain.gain, layer, when, elapsed);
    source.start(when, offset);
    source.stop(finish);
    audioVoices.set(layer.id, {source, gain});
  }

  async function seek(at) {
    pause();
    const token = ++seekToken;
    reachedEnd = false;
    time = at;
    for (const layer of upcomingAudio(at, at + 8)) warmAudio(layer, Math.max(at, layer.start));
    const onScreen = timedMedia().filter(layer => layer.kind !== "audio" && inFrame(layer, time));
    await Promise.all(onScreen.map(layer => moveMedia(layer, at, true, 0.00001, () => token === seekToken && !playing)));
    if (token === seekToken) paint();
  }

  function timedMedia() {
    const list = timeline.layers.filter(layer => layer.kind !== "text" &&
      (layer.kind !== "audio" || audio.mode === "auto"));
    if (soundtrack) list.push(soundtrack);
    return list;
  }

  function upcomingAudio(from, through) {
    return timedMedia().filter(layer => layer.kind === "audio" && !patchFor(layer).hidden &&
      layer.end > from && layer.start <= through);
  }

  function warmStream(layer, target) {
    const entry = resourceFor(layer);
    const key = [layer.start, layer.in, layer.rate, layer.loopLength, layer.loopPhase].join(":");
    const requestedSeek = seekToken;
    const sameSeek = () => requestedSeek === seekToken && resources.get(layer.id) === entry;
    const alreadyWarm = entry.warmSeek === requestedSeek && entry.warmKey === key &&
      (active.has(layer.id) || Math.abs(target - entry.warmAt) < 0.12);
    if (entry.broken || (playing && entry.failed === playbackToken) || entry.warming || entry.starting ||
        !entry.element.paused || alreadyWarm) return entry;
    entry.warming = true;
    moveMedia(layer, target, true, 0.0005, () => sameSeek() && entry.element.paused)
      .catch(() => {}).finally(() => {
        entry.warming = false;
        if (sameSeek()) {
          entry.warmSeek = requestedSeek;
          entry.warmKey = key;
          entry.warmAt = target;
        }
      });
    return entry;
  }

  function warmAudio(layer, target) {
    const tryBuffer = canScheduleAudio(layer) && (!playing || playbackAudio !== "stream");
    const asset = tryBuffer ? prepareAudio(layer) : null;
    if (!asset?.loading && !bufferedAudio(layer, asset)) return warmStream(layer, target);
    return null;
  }

  function blockingAudio(from, through) {
    let first = null;
    for (const layer of upcomingAudio(from, through)) {
      const target = Math.max(from, layer.start);
      const entry = warmAudio(layer, target);
      const blocked = playbackAudio === "pending" || (entry
        ? entry.warming && !entry.broken && !active.has(layer.id)
        : prepareAudio(layer)?.loading);
      if (blocked && (first === null || target < first.at)) first = {at: target, layer};
    }
    return first;
  }

  function alignPlayback(at) {
    const next = new Set();
    const scheduled = new Set();
    for (const layer of timedMedia()) {
      if (at >= layer.end) continue;
      const patch = patchFor(layer);
      if (patch.hidden) continue;
      if (layer.kind === "audio") {
        if (layer.start > at + 8) continue;
        const stream = warmAudio(layer, Math.max(at, layer.start));
        if (!stream) {
          const buffer = bufferedAudio(layer, prepareAudio(layer));
          if (buffer && playbackAudio === "buffer" && layer.start <= at + 1.1) {
            scheduled.add(layer.id);
            scheduleAudio(layer, buffer, at);
          }
          continue;
        }
        if (!inFrame(layer, at)) continue;
      }
      if (layer.start > at + 0.8) continue;
      const entry = resourceFor(layer);
      if (layer.kind === "image" || entry.broken) continue;
      if (!inFrame(layer, at)) {
        if (layer.kind === "video" && entry.warmedAt !== layer.in) {
          entry.warmedAt = layer.in;
          moveMedia(layer, layer.start, true, 0.00001, () => !active.has(layer.id) && entry.element.paused).catch(() => {});
        }
        continue;
      }
      next.add(layer.id);
      const media = entry.element;
      if (media.playbackRate !== layer.rate) media.playbackRate = layer.rate;
      media.volume = gainAt(layer, at - layer.start);
      const cycle = loopLength(layer) ? Math.floor((at - layer.start + (layer.loopPhase || 0)) / layer.loopLength) : 0;
      if (media.paused) {
        if (entry.warming || entry.starting || entry.failed === playbackToken ||
            (media.ended && entry.cycle === cycle && mediaAt(layer, media, at) >= media.duration - 0.002)) continue;
        const token = playbackToken;
        entry.starting = true;
        entry.cycle = cycle;
        const keep = () => playing && !waitingForAudio && active.has(layer.id) && token === playbackToken;
        entry.ready.then(async () => {
          if (!keep() || entry.broken) return;
          const tolerance = layer.kind === "audio" ? 0.07 : Math.min(0.025, 1 / timeline.fps);
          await moveMedia(layer, time, layer.kind !== "audio", tolerance, keep);
          if (keep() && media.paused) await media.play();
        }).catch(() => {
          if (token === playbackToken) {
            problem = "播放媒体失败：" + layer.src;
            entry.failed = token;
          }
        }).finally(() => { entry.starting = false; });
      } else if (entry.cycle !== cycle || !media.seeking && Math.abs(media.currentTime - mediaAt(layer, media, at)) > 0.24) {
        entry.cycle = cycle;
        moveMedia(layer, at).catch(() => {});
      }
    }
    for (const id of active) {
      if (!next.has(id)) resources.get(id).element.pause();
    }
    active.clear();
    for (const id of next) active.add(id);
    for (const id of audioVoices.keys()) if (!scheduled.has(id)) stopVoice(id);
  }

  function stopMedia() {
    playbackToken++;
    for (const id of active) resources.get(id)?.element.pause();
    active.clear();
    for (const id of audioVoices.keys()) stopVoice(id);
  }

  function resetClock() {
    anchor = performance.now() - time * 1000;
    audioClock = playbackAudio === "buffer" ? audioContext.currentTime + 0.035 - time : null;
  }

  function tick() {
    if (!playing) return;
    const now = performance.now();
    if (playbackAudio === "pending" && audioContext.state === "running") {
      playbackAudio = "buffer";
      resetClock();
    } else if ((playbackAudio === "pending" && now >= audioStartDeadline) ||
        (playbackAudio === "buffer" && audioContext.state !== "running")) {
      playbackAudio = "stream";
      stopMedia();
      resetClock();
    }
    const nextTime = waitingForAudio ? time : Math.min(timeline.duration, Math.max(time,
      audioClock == null ? (now - anchor) / 1000 : audioContext.currentTime - audioClock));
    const blocked = blockingAudio(time, nextTime);
    if (blocked) {
      if (!waitingForAudio) stopMedia();
      waitingForAudio = true;
      time = blocked.at;
      paint();
      raf = requestAnimationFrame(tick);
      return;
    }
    if (waitingForAudio) {
      waitingForAudio = false;
      resetClock();
    }
    time = nextTime;
    if (time >= timeline.duration) {
      reachedEnd = true;
      time = (Math.ceil(timeline.duration * timeline.fps - 1e-8) - 1) / timeline.fps;
      pause();
      return;
    }
    alignPlayback(time);
    paint();
    raf = requestAnimationFrame(tick);
  }

  function play() {
    if (playing) return;
    if (reachedEnd || time >= timeline.duration - 1e-6) time = 0;
    reachedEnd = false;
    playbackAudio = "stream";
    if (AudioContextClass && OfflineAudioContextClass && timedMedia().some(layer => layer.kind === "audio" && canScheduleAudio(layer))) {
      try {
        audioContext ||= new AudioContextClass();
        const deadline = performance.now() + 1200;
        audioStartDeadline = deadline;
        audioContext.resume().catch(() => { if (audioStartDeadline === deadline) audioStartDeadline = 0; });
        playbackAudio = audioContext.state === "running" ? "buffer" : "pending";
      } catch { /* The streamed audio/video path remains available. */ }
    }
    playing = true;
    playbackToken++;
    resetClock();
    tick();
  }

  function pause() {
    if (!playing) return;
    playing = false;
    waitingForAudio = false;
    cancelAnimationFrame(raf);
    stopMedia();
    paint();
  }

  function updatePatches(next, editMode) {
    patches = next;
    useEdits = editMode;
    if (!playing) paint();
  }

  async function setPatches(next, editMode, projectId, keep = () => true) {
    const ids = [...new Set(Object.values(next).map(item => item.replacement?.id).filter(Boolean))];
    await Promise.all(ids.map(async id => {
      if (!pictures.has(id)) pictures.set(id, await CanvasLayers.loadImage("/asset/" + projectId + "/" + id));
    }));
    if (keep()) updatePatches(next, editMode);
  }

  async function updateTimeline(next) {
    pause();
    const visualOnly = next.layers.every(layer => layer.kind !== "audio" && layer.kind !== "video");
    const suggested = audio.mode === "file" ? audio.path : audio.mode === "auto" && visualOnly ? automaticSound : null;
    const previous = new Map((timeline?.layers || []).map(layer => [layer.id, layer]));
    const incoming = new Map(next.layers.map(layer => [layer.id, layer]));
    for (const id of resources.keys()) {
      if (resources.get(id).broken) {
        releaseResource(id);
        continue;
      }
      if (id === "__local_sound" && soundtrack?.src === suggested) continue;
      if (!incoming.has(id) || incoming.get(id).kind !== previous.get(id)?.kind ||
          incoming.get(id).src !== previous.get(id)?.src) releaseResource(id);
    }
    soundtrack = suggested ? {id: "__local_sound", kind: "audio", start: 0, end: next.duration,
      in: 0, rate: 1, volume: 1, src: suggested} : null;
    timeline = next;
    const sources = new Set(timedMedia().filter(layer => layer.kind === "audio").map(audioKey));
    for (const [key, asset] of audioAssets) {
      if (sources.has(key)) continue;
      asset.controller.abort();
      audioAssets.delete(key);
    }
    problem = "";
    if (canvas.width !== next.width) canvas.width = next.width;
    if (canvas.height !== next.height) canvas.height = next.height;
    const lastFrame = (Math.ceil(next.duration * next.fps - 1e-8) - 1) / next.fps;
    await seek(Math.max(0, Math.min(time, lastFrame)));
  }

  window.MVReview = {
    playback: () => ({time, playing, audio: true}), seek, play, pause, setPatches, updatePatches, updateTimeline,
    info() {
      const layers = timeline.layers.filter(layer => layer.kind !== "audio" && inFrame(layer, time)).map(layer => ({
        key: "item:" + layer.id,
        kind: layer.kind,
        name: layer.name,
        original: layer.kind === "text" ? layer.text : layer.src,
        start: layer.start,
        end: layer.end,
        x: layer.x, y: layer.y,
        sourceAsset: layer.src || null,
        matrix: {a: 1, b: 0, c: 0, d: 1},
      }));
      const shot = layers.find(layer => layer.kind !== "text" && !patches[layer.key]?.hidden);
      return {pre: 0, end: timeline.duration, fps: timeline.fps, time, width: canvas.width, height: canvas.height,
        status: waitingForAudio ? "正在准备音频…" : problem || "素材时间线就绪", shot: shot?.name || shot?.original,
        layers, unmapped: Object.keys(patches).filter(key => !timeline.layers.some(layer => "item:" + layer.id === key)).length};
    },
  };

  window.MVready = (async () => {
    const [response, settings] = await Promise.all([
      fetch("/api/" + project + "/composition"), fetch("/api/" + project + "/audio").then(response => response.json()),
    ]);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    audio = settings.choice;
    automaticSound = settings.automatic;
    await updateTimeline(result);
    return true;
  })();
  window.MVready.catch(() => {});
  addEventListener("pagehide", () => {
    pause();
    for (const id of resources.keys()) releaseResource(id);
    for (const asset of audioAssets.values()) asset.controller.abort();
    audioAssets.clear();
    if (audioContext) audioContext.close().catch(() => {});
  });
})();
