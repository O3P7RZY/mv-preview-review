(() => {
  "use strict";
  const project = new URLSearchParams(location.search).get("project");
  const canvas = document.querySelector("#out");
  const context = canvas.getContext("2d");
  const resources = new Map();
  const pictures = new Map();
  const active = new Set();
  let timeline;
  let patches = {};
  let useEdits = true;
  let time = 0;
  let playing = false;
  let anchor = 0;
  let raf = 0;
  let seekToken = 0;
  let problem = "";
  let audio = {mode: "auto", path: null};
  let soundtrack = null;

  function inFrame(layer, at) {
    return at >= layer.start - 1e-8 && at < layer.end - 1e-8;
  }

  function resourceFor(layer) {
    if (resources.has(layer.id)) return resources.get(layer.id);
    const url = layer === soundtrack ? "/sound/" + project : (layer.kind === "audio" ? "/material-audio/" : "/material/") + project + "/" + layer.id;
    const entry = {element: null, ready: null};
    resources.set(layer.id, entry);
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
      problem = error.message || ("无法读取 " + layer.src);
    });
    return entry;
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

  function mediaAt(layer, element, at) {
    const origin = resources.get(layer.id).origin || 0;
    return Math.max(0, Math.min(element.duration - 0.001, origin + layer.in + Math.max(0, at - layer.start) * layer.rate));
  }

  async function moveMedia(layer, at, frameAccurate = false) {
    const entry = resourceFor(layer);
    await entry.ready;
    if (entry.broken || layer.kind === "image") return;
    const media = entry.element;
    if (!Number.isFinite(media.duration)) return;
    const target = mediaAt(layer, media, at);
    if (Math.abs(media.currentTime - target) < (frameAccurate ? 0.00001 : 0.095) && !media.seeking) return;
    const settled = new Promise(resolve => {
      function finish() {
        clearTimeout(timer);
        media.removeEventListener("seeked", finish);
        resolve();
      }
      const timer = setTimeout(finish, 2000);
      media.addEventListener("seeked", finish, {once: true});
    });
    media.currentTime = target;
    if (frameAccurate) await settled;
  }

  async function seek(at) {
    pause();
    const token = ++seekToken;
    time = at;
    const onScreen = timedMedia().filter(layer => inFrame(layer, time));
    await Promise.all(onScreen.map(layer => moveMedia(layer, at, true)));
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
    for (const layer of timedMedia()) {
      if (!inFrame(layer, at)) continue;
      const patch = patchFor(layer);
      if (patch.hidden) continue;
      const entry = resourceFor(layer);
      if (layer.kind === "image" || entry.broken) continue;
      next.add(layer.id);
      if (!active.has(layer.id) || entry.element.paused) {
        moveMedia(layer, at).then(() => {
          if (playing && active.has(layer.id) && !entry.starting && entry.element.paused) {
            entry.starting = true;
            entry.element.play().catch(() => { problem = "播放媒体失败：" + layer.src; })
              .finally(() => { entry.starting = false; });
          }
        });
      } else if (!entry.element.seeking && Math.abs(entry.element.currentTime - mediaAt(layer, entry.element, at)) > 0.24) {
        moveMedia(layer, at);
      }
    }
    for (const id of active) {
      if (!next.has(id)) resources.get(id).element.pause();
    }
    active.clear();
    for (const id of next) active.add(id);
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
    playing = true;
    anchor = performance.now() - time * 1000;
    tick();
  }

  function pause() {
    if (!playing) return;
    playing = false;
    cancelAnimationFrame(raf);
    for (const id of active) resources.get(id).element.pause();
    active.clear();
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

  window.MVReview = {
    playback: () => ({time, playing, audio: true}), seek, play, pause, setPatches, updatePatches,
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
    timeline = result;
    audio = settings.choice;
    const visualOnly = timeline.layers.every(layer => layer.kind !== "audio" && layer.kind !== "video");
    const suggested = audio.mode === "file" ? audio.path : audio.mode === "auto" && visualOnly ? settings.automatic : null;
    if (suggested) soundtrack = {id: "__local_sound", kind: "audio", start: 0, end: timeline.duration,
      in: 0, rate: 1, volume: 1, src: suggested};
    canvas.width = timeline.width;
    canvas.height = timeline.height;
    await seek(0);
    return true;
  })();
  window.MVready.catch(() => {});
  addEventListener("pagehide", () => {
    pause();
    for (const entry of resources.values()) {
      if (entry.element instanceof HTMLMediaElement) {
        entry.element.removeAttribute("src");
        entry.element.load();
      }
    }
  });
})();
