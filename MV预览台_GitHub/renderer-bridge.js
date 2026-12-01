(() => {
  "use strict";
  const entries = new Map();
  const lyrics = [];
  const layerKeys = new WeakMap();
  const pictures = new Map();
  let patches = {};
  let visible = new Map();
  let pending = new Map();
  let time = 0;
  let enabled = true;
  let shot = null;
  let silentClock = null;
  let muted = false;

  const rounded = value => Math.round(value * 10000) / 10000;
  const imageEffect = layer => layer.k === "fx" && typeof layer.p?.a === "string" &&
    Number.isFinite(layer.p.x) && Number.isFinite(layer.p.y);
  const getCanvas = () => document.querySelector("#out");

  function indexTimeline() {
    if (entries.size || !window.TL) return;
    for (const shot of window.TL.shots) {
      const counts = new Map();
      for (const layer of shot.layers) {
        const kind = layer.k === "text" ? "text" : (layer.k === "img" || imageEffect(layer) ? "image" : "");
        if (!kind) continue;
        const asset = layer.a || (imageEffect(layer) ? layer.p.a : null);
        const original = kind === "text" ? String(layer.s) : asset;
        const signature = JSON.stringify([shot.id, kind, rounded(layer.t0 ?? shot.t0), original]);
        const occurrence = counts.get(signature) || 0;
        counts.set(signature, occurrence + 1);
        const key = "layer:" + signature + ":" + occurrence;
        const position = imageEffect(layer) ? layer.p : layer;
        entries.set(key, {key, kind, original, shot: shot.id, start: rounded(layer.t0 ?? shot.t0), end: rounded(layer.t1 ?? shot.t1),
          x: position.x, y: position.y, sourceAsset: asset ? window.TL.assets[asset] : null});
        layerKeys.set(layer, key);
      }
    }
    window.TL.lyrics.forEach((line, index) => {
      const key = "lyric:" + JSON.stringify([rounded(line.t), line.s, index]);
      const meta = {key, kind: "lyric", original: line.s, start: rounded(line.t), end: rounded(line.e)};
      entries.set(key, meta);
      lyrics[index] = meta;
    });
  }

  function remember(context, key) {
    if (!key) return;
    const m = context.getTransform();
    const canvas = getCanvas();
    const factorX = canvas.width / context.canvas.width;
    const factorY = canvas.height / context.canvas.height;
    pending.set(key, {a: m.a * factorX, b: m.b * factorY, c: m.c * factorX, d: m.d * factorY});
  }

  function replacement(patch) {
    const required = patch.replacement?.id;
    if (!required || !pictures.has(required)) return null;
    const bitmap = pictures.get(required);
    const id = "__review_" + required;
    const images = window.MV.st.images;
    if (!images[id]) {
      images[id] = bitmap;
      window.TL.sizes[id] = [bitmap.width, bitmap.height];
    }
    return id;
  }

  function invalidate() {
    GFX.resetReviewLyrics?.();
    GFX.EXT?.resetReviewLyrics?.();
    GFX.clearSnaps?.();
  }

  async function setPatches(next, useEdits, projectId, keep = () => true) {
    const files = [...new Set(Object.values(next).map(item => item.replacement?.id).filter(Boolean))];
    await Promise.all(files.map(async id => {
      if (pictures.has(id)) return;
      const response = await fetch("/asset/" + projectId + "/" + id);
      if (!response.ok) throw new Error("读取替换素材失败");
      pictures.set(id, await createImageBitmap(await response.blob()));
    }));
    if (!keep()) return;
    updatePatches(next, useEdits);
  }

  function lyricContentChanged(next, useEdits) {
    if (useEdits !== enabled) return true;
    const ids = new Set([...Object.keys(patches), ...Object.keys(next)]);
    for (const key of ids) {
      if (!key.startsWith("lyric:")) continue;
      if (patches[key]?.text !== next[key]?.text || patches[key]?.hidden !== next[key]?.hidden) return true;
    }
    return false;
  }

  function updatePatches(next, useEdits) {
    if (lyricContentChanged(next, useEdits)) invalidate();
    else GFX.clearSnaps?.();
    enabled = useEdits;
    patches = {...next};
    if (window.MV && !window.MV.st.playing && !silentClock) window.showFrame(window.MV.st.t);
  }

  function pause() {
    silentClock = null;
    if (window.MV.st.playing) document.querySelector("#play").click();
  }

  function play() {
    const {st} = window.MV;
    if (st.playing || silentClock) return;
    if (st.t >= window.TL.dur - 0.001) st.t = -(window.TL.pre || 0);
    if (st.audio && !muted) {
      document.querySelector("#play").click();
      return;
    }
    const offset = performance.now() - st.t * 1000;
    const marker = {};
    silentClock = marker;
    function advance(now) {
      if (silentClock !== marker) return;
      const value = Math.min(window.TL.dur - 0.001, (now - offset) / 1000);
      window.showFrame(value);
      if (value >= window.TL.dur - 0.001) silentClock = null;
      else requestAnimationFrame(advance);
    }
    requestAnimationFrame(advance);
  }

  window.MVReview = {
    beginFrame(t) {
      indexTimeline();
      time = t;
      shot = null;
      pending = new Map();
    },
    markShot(value) {
      shot = value;
    },
    endFrame() {
      visible = pending;
    },
    layer(context, layer) {
      const key = layerKeys.get(layer);
      if (!key) return layer;
      remember(context, key);
      const patch = enabled && patches[key];
      if (!patch) return layer;
      if (patch.hidden) return null;
      const id = replacement(patch);
      const dx = patch.dx || 0;
      const dy = patch.dy || 0;
      const scale = patch.scale ?? 1;
      if (imageEffect(layer)) {
        const p = {...layer.p, x: layer.p.x + dx, y: layer.p.y + dy};
        if (id) p.a = id;
        if (Number.isFinite(p.h)) p.h *= scale;
        return {...layer, p};
      }
      const changed = {...layer, x: layer.x + dx, y: layer.y + dy};
      if (id && layer.k === "img") {
        changed.a = id;
        delete changed.anim;
      }
      if (layer.k === "img") changed.h *= scale;
      if (layer.k === "text") {
        if (patch.text != null) changed.s = patch.text;
        changed.size = (layer.size || 120) * scale;
      }
      return changed;
    },
    lyricData(line, index) {
      indexTimeline();
      const patch = enabled && patches[lyrics[index]?.key];
      if (!patch || patch.text == null) return line;
      const revised = {...line, s: patch.text.replaceAll("\n", line.charStarts ? "\n" : "|")};
      if (revised.s === line.s) return line;
      if (line.charStarts) {
        const before = [...line.s.replaceAll("\n", "")].length;
        const after = [...revised.s.replaceAll("\n", "")].length;
        if (before !== after) {
          const track = line.charStarts;
          revised.charStarts = Array.from({length: after}, (_, index) =>
            track[Math.round(index * (track.length - 1) / Math.max(1, after - 1))] ?? line.t);
        }
      } else {
        delete revised.anc;
        delete revised.pieces;
      }
      return revised;
    },
    positionLyric(context, index) {
      const key = lyrics[index]?.key;
      remember(context, key);
      const patch = enabled && patches[key];
      if (!patch) return;
      if (patch.hidden) {
        context.beginPath();
        context.rect(0, 0, 0, 0);
        context.clip();
      }
      context.translate(patch.dx || 0, patch.dy || 0);
    },
    playback() {
      const {st} = window.MV;
      return {playing: st.playing || !!silentClock, time: st.t, audio: !!st.audio && !muted};
    },
    info() {
      const canvas = getCanvas();
      const active = [...visible].filter(([key]) => {
        const item = entries.get(key);
        return !item.shot || !shot || item.shot === shot.id;
      }).map(([key, matrix]) => ({...entries.get(key), matrix}));
      for (const meta of lyrics) {
        if (time >= meta.start && time < meta.end && !active.some(item => item.key === meta.key)) {
          // A shot may suppress a line or use a custom title in its place.
          active.push({...meta, outsideDraw: true});
        }
      }
      const missing = window.PLATE && [...window.PLATE.cache.values()].some(bitmap => bitmap === null);
      return {version: window.TL.version, editRevision: window.NEON_EDIT?.revision, pre: window.TL.pre || 0,
        end: window.TL.dur, time, shot: shot?.id, width: canvas.width, height: canvas.height,
        status: document.querySelector("#status").textContent + (missing ? " · 当前工程有缺失的城市背景板" : ""), layers: active,
        unmapped: Object.keys(patches).filter(key => !entries.has(key)).length};
    },
    async seek(value) {
      pause();
      if (window.NEON_PLAYBACK) await window.NEON_PLAYBACK.prepare(value);
      await window.showFrame(value);
    },
    pause, play,
    async decodeAudio(context, path, read, main) {
      const project = location.pathname.split("/")[2];
      if (main) {
        const response = await fetch("/sound/" + project + "?declared=" + encodeURIComponent(path));
        if (response.status === 204) {
          muted = true;
          return null;
        }
        if (!response.ok) throw new Error("无法载入本地音轨");
        return context.decodeAudioData(await response.arrayBuffer());
      }
      if (muted) return null;
      try {
        return await context.decodeAudioData(await (await read(path)).arrayBuffer());
      } catch (initial) {
        const encoded = path.split("/").map(encodeURIComponent).join("/");
        const response = await fetch("/source-audio/" + project + "/" + encoded);
        if (!response.ok) throw initial;
        return context.decodeAudioData(await response.arrayBuffer());
      }
    },
    setPatches,
    updatePatches,
  };
})();
