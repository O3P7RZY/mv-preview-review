(() => {
  "use strict";
  const project = new URLSearchParams(location.search).get("project");
  const canvas = document.querySelector("#out");
  const context = canvas.getContext("2d");
  const resources = new Map();
  const pictures = new Map();
  const active = new Set();
  const loopBuffers = new Map();
  const loopVoices = new Map();
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  const OfflineAudioContextClass = window.OfflineAudioContext || window.webkitOfflineAudioContext;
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

  function inFrame(layer, at) {
    return at >= layer.start - 1e-8 && at < layer.end - 1e-8;
  }

  function mediaUrl(layer) {
    return layer === soundtrack ? "/sound/" + project :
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
        const timer = setTimeout(failed, 14000);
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
    return Math.max(0, Math.min(element.duration - 0.001, origin + sourceAt(layer, Math.max(0, at - layer.start))));
  }

  async function moveMedia(layer, at, frameAccurate = false, tolerance = frameAccurate ? 0.00001 : 0.095) {
    const entry = resourceFor(layer);
    await entry.ready;
    if (entry.broken || resources.get(layer.id) !== entry || layer.kind === "image") return;
    const media = entry.element;
    if (!Number.isFinite(media.duration)) return;
    const target = mediaAt(layer, media, at);
    if (Math.abs(media.currentTime - target) < tolerance && !media.seeking) return;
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
      media.currentTime = target;
    });
  }

  function prepareLoop(layer) {
    if (!AudioContextClass || !OfflineAudioContextClass || !loopLength(layer)) return null;
    let prepared = loopBuffers.get(layer.src);
    if (!prepared) {
      prepared = {buffer: null, busy: true};
      loopBuffers.set(layer.src, prepared);
      fetch(mediaUrl(layer)).then(response => {
        if (!response.ok) throw new Error("无法读取循环音频");
        return response.arrayBuffer();
      }).then(data => {
        decodeContext ||= new OfflineAudioContextClass(1, 1, 48000);
        return decodeContext.decodeAudioData(data);
      }).then(buffer => { prepared.buffer = buffer; })
        .catch(() => { /* Media elements remain available as a decoding fallback. */ })
        .finally(() => { prepared.busy = false; });
    }
    return prepared;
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
    const voice = loopVoices.get(id);
    if (!voice) return;
    loopVoices.delete(id);
    voice.source.stop();
    voice.source.disconnect();
    voice.gain.disconnect();
  }

  function alignLoop(layer, at) {
    const prepared = prepareLoop(layer);
    if (!prepared || !audioContext) return false;
    if (prepared.busy || audioContext.state !== "running") return true;
    const buffer = prepared.buffer;
    const loopStart = layer.in || 0;
    const loopEnd = loopStart + loopLength(layer) * layer.rate;
    if (!buffer || loopStart >= buffer.duration || loopEnd > buffer.duration + 0.02) return false;
    const elapsed = Math.max(0, at - layer.start);
    const delay = Math.max(0, layer.start - at);
    const when = audioContext.currentTime + delay;
    if (!loopVoices.has(layer.id)) {
      if (at + 0.001 >= layer.end) return true;
      const gain = audioContext.createGain();
      const source = audioContext.createBufferSource();
      source.buffer = buffer;
      source.playbackRate.value = layer.rate;
      source.loop = true;
      source.loopStart = loopStart;
      source.loopEnd = Math.min(loopEnd, buffer.duration);
      source.connect(gain);
      gain.connect(audioContext.destination);
      scheduleGain(gain.gain, layer, when, elapsed);
      source.start(when, Math.min(sourceAt(layer, elapsed), source.loopEnd - 0.000001));
      source.stop(when + layer.end - layer.start - elapsed);
      loopVoices.set(layer.id, {source, gain});
    }
    return true;
  }

  async function seek(at) {
    pause();
    const token = ++seekToken;
    time = at;
    const onScreen = timedMedia().filter(layer => inFrame(layer, time));
    await Promise.all(onScreen.map(layer => {
      if (prepareLoop(layer)) return undefined;
      return moveMedia(layer, at, true);
    }));
    if (token === seekToken) paint();
  }

  function timedMedia() {
    const list = timeline.layers.filter(layer => layer.kind !== "text" &&
      (layer.kind !== "audio" || audio.mode === "auto"));
    if (soundtrack) list.push(soundtrack);
    return list;
  }

  function alignPlayback(at) {
    const next = new Set();
    const scheduled = new Set();
    for (const layer of timedMedia()) {
      if (layer.start > at + 0.8 || at >= layer.end) continue;
      const patch = patchFor(layer);
      if (patch.hidden) continue;
      if (alignLoop(layer, at)) {
        scheduled.add(layer.id);
        continue;
      }
      const entry = resourceFor(layer);
      if (layer.kind === "image" || entry.broken) continue;
      if (!inFrame(layer, at)) {
        if (layer.kind === "video" && entry.warmedAt !== layer.in) {
          entry.warmedAt = layer.in;
          moveMedia(layer, layer.start, true).catch(() => {});
        }
        continue;
      }
      next.add(layer.id);
      const media = entry.element;
      media.volume = gainAt(layer, at - layer.start);
      const cycle = loopLength(layer) ? Math.floor((at - layer.start + (layer.loopPhase || 0)) / layer.loopLength) : 0;
      if (media.paused) {
        if (entry.starting || entry.failed === playbackToken ||
            (media.ended && entry.cycle === cycle && mediaAt(layer, media, at) >= media.duration - 0.002)) continue;
        const token = playbackToken;
        entry.starting = true;
        entry.cycle = cycle;
        entry.ready.then(async () => {
          if (!playing || !active.has(layer.id) || entry.broken || token !== playbackToken) return;
          await moveMedia(layer, time, true, Math.min(0.025, 1 / timeline.fps));
          if (playing && active.has(layer.id) && token === playbackToken && media.paused) await media.play();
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
    for (const id of loopVoices.keys()) if (!scheduled.has(id)) stopVoice(id);
  }

  function tick() {
    if (!playing) return;
    time = Math.min(timeline.duration, (performance.now() - anchor) / 1000);
    if (time >= timeline.duration) {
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
    if (time >= timeline.duration - 1 / timeline.fps) time = 0;
    if (AudioContextClass && timedMedia().some(layer => loopLength(layer))) {
      try {
        audioContext ||= new AudioContextClass();
        audioContext.resume().catch(() => {
          audioContext = null;
        });
      } catch {
        audioContext = null;
      }
    }
    playing = true;
    playbackToken++;
    anchor = performance.now() - time * 1000;
    tick();
  }

  function pause() {
    if (!playing) return;
    playing = false;
    cancelAnimationFrame(raf);
    for (const id of active) resources.get(id).element.pause();
    active.clear();
    for (const id of loopVoices.keys()) stopVoice(id);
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
    const sources = new Set(next.layers.filter(layer => loopLength(layer)).map(layer => layer.src));
    for (const source of loopBuffers.keys()) if (!sources.has(source)) loopBuffers.delete(source);
    soundtrack = suggested ? {id: "__local_sound", kind: "audio", start: 0, end: next.duration,
      in: 0, rate: 1, volume: 1, src: suggested} : null;
    timeline = next;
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
        status: problem || "素材时间线就绪", shot: shot?.name || shot?.original,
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
    if (audioContext) audioContext.close().catch(() => {});
  });
})();
