(() => {
  "use strict";

  const $ = id => document.getElementById(id);
  const rounded = value => Number(value.toFixed(6));
  const precise = value => Number(value.toFixed(9));
  const shown = value => Number(value.toFixed(3));
  const kindNames = {audio: "音频", video: "视频", image: "图片", text: "文字"};
  const timelineLimit = 86400;
  const railLimit = 16000000;
  const isMedia = item => item?.kind === "audio" || item?.kind === "video";
  const shortcutMessages = {
    copy: "已复制片段。将播放头放在目标位置后按 Ctrl+V。",
    cut: "已剪切片段。将播放头放在目标位置后按 Ctrl+V。",
    paste: "已将片段粘贴到播放头。",
    remove: "已删除片段。按 Ctrl+Z 可还原。",
    undo: "已撤销上一次时间线编辑。",
    redo: "已重做时间线编辑。",
  };
  const clipboardKeys = new Map([["c", "copy"], ["x", "cut"], ["v", "paste"]]);

  function timelineClient() {
    const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
    try {
      const storageKey = "mv-review-timeline-client";
      const saved = sessionStorage.getItem(storageKey);
      if (/^[a-f0-9]{32}$/.test(saved || "")) return saved;
      sessionStorage.setItem(storageKey, id);
    } catch {}
    return id;
  }

  window.createTimelineEditor = ({api, post, seek, flush, apply, openProject, focus}) => {
    const panel = $("editor-timeline");
    const scroller = $("timeline-scroll");
    const tracks = $("timeline-tracks");
    const ruler = $("timeline-ruler");
    const rows = $("timeline-rows");
    const form = $("clip-form");
    const fields = Object.fromEntries([...form.elements].filter(control => control.name).map(control => [control.name, control]));
    const clientId = timelineClient();
    const undoButton = $("undo-timeline");
    const redoButton = $("redo-timeline");
    let context = {};
    let data = null;
    let key = "";
    let selected = null;
    let importKind = "video";
    let busy = false;
    let drag = null;
    let dragFrame = 0;
    let pixelsPerSecond = 1;
    let viewportWidth = 0;
    let railWidth = 0;
    let tickWidth = 0;
    let axisProject = "";
    let queuedSeek = null;
    let seeking = false;
    let waves = new Map();
    let waveRequests = new Map();
    let exporting = null;
    let exportTimer;
    let clipboard = null;
    let clipboardTransfer = null;
    const guide = document.createElement("div");
    guide.className = "timeline-edit-guide";
    guide.hidden = true;
    guide.setAttribute("aria-hidden", "true");
    tracks.append(guide);

    function pathFor(name, id = context.project?.id) {
      return "/api/" + id + "/" + name;
    }

    function timelinePath(id) {
      return pathFor("timeline", id) + "?clientId=" + encodeURIComponent(clientId);
    }

    function report(text, error = false) {
      $("timeline-status").textContent = text;
      $("timeline-status").dataset.error = String(error);
    }

    function beatData() {
      return data?.manifest.beats || {bpm: null, offset: 0, markers: []};
    }

    function layer() {
      return data?.manifest.layers.find(item => item.id === selected);
    }

    function bounds() {
      return {length: data.manifest.duration, fps: data.manifest.fps};
    }

    function clamp(value, lo, hi) {
      return Math.min(hi, Math.max(lo, value));
    }

    function quantize(value, useBeats) {
      const {fps, length} = bounds();
      if (useBeats && $("beat-snap").checked) {
        const {bpm, offset, markers} = beatData();
        const candidates = [...markers];
        if (bpm) {
          const beat = 60 / bpm;
          candidates.push(offset + Math.round((value - offset) / beat) * beat);
        }
        const tolerance = Math.max(1.5 / fps, Math.min(0.15, 12 / pixelsPerSecond));
        let closest = tolerance;
        const original = value;
        for (const candidate of candidates) {
          const distance = Math.abs(candidate - original);
          if (candidate >= 0 && distance <= closest) {
            closest = distance;
            value = candidate;
          }
        }
      }
      return rounded(clamp(Math.round(value * fps) / fps, 0, length));
    }

    function point(seconds) {
      return seconds * pixelsPerSecond + "px";
    }

    function updateRail(required = 0, resetTicks = false) {
      const width = Math.min(railLimit, Math.ceil(Math.max(viewportWidth,
        bounds().length * pixelsPerSecond + 56, required)));
      if (railWidth !== width) {
        railWidth = width;
        tracks.style.width = width + "px";
      }
      if (resetTicks || Math.abs(railWidth - tickWidth) > 100) paintRuler();
    }

    function setScale() {
      viewportWidth = scroller.clientWidth || 1;
      const zoom = Number($("timeline-zoom").value);
      pixelsPerSecond = Math.min(railLimit / bounds().length,
        Math.max(1, viewportWidth - 56) * zoom / bounds().length);
      updateRail(0, true);
    }

    function paintRuler() {
      tickWidth = railWidth;
      const visibleLength = Math.min(timelineLimit, railWidth / pixelsPerSecond);
      ruler.replaceChildren();
      const step = [0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600]
        .find(value => value * pixelsPerSecond >= 74 && visibleLength / value <= 900) || visibleLength / 8;
      for (let mark = 0; mark < visibleLength; mark += step) {
        const tick = document.createElement("i");
        const label = document.createElement("span");
        tick.className = "timeline-tick";
        tick.style.left = point(mark);
        label.textContent = shown(mark) + "s";
        tick.append(label);
        ruler.append(tick);
      }
      const {bpm, offset, markers} = beatData();
      if (bpm && 60 / bpm * pixelsPerSecond >= 3) {
        const step = 60 / bpm;
        const origin = ((offset % step) + step) % step;
        const spacing = step * pixelsPerSecond;
        rows.style.setProperty("--timeline-grid", `repeating-linear-gradient(to right, transparent 0, transparent ${spacing - 1}px, var(--beat-line, #34465c) ${spacing - 1}px, var(--beat-line, #34465c) ${spacing}px)`);
        rows.style.backgroundPositionX = point(origin);
      } else {
        rows.style.removeProperty("--timeline-grid");
        rows.style.backgroundPositionX = "";
      }
      for (const marker of markers) {
        if (marker > visibleLength) continue;
        const node = document.createElement("i");
        node.className = "timeline-manual-mark";
        node.style.left = point(marker);
        node.title = shown(marker) + " 秒";
        ruler.append(node);
      }
      $("beat-count").textContent = markers.length ? markers.length + " 个手动或检测拍点" : "";
      $("previous-beat").disabled = $("next-beat").disabled = !(bpm || markers.length);
    }

    function drawWave(button, item) {
      const wave = waves.get(item.id);
      if (wave?.shape !== waveShape(item) || !wave.result.peaks?.length) return;
      const canvas = document.createElement("canvas");
      canvas.width = Math.min(900, wave.result.peaks.length);
      canvas.height = 28;
      canvas.style.width = 100 * Math.min(1, wave.result.duration / (item.end - item.start)) + "%";
      const ctx = canvas.getContext("2d");
      const color = getComputedStyle(button).getPropertyValue("--wave").trim() || "#9bf6d7";
      // Filled mirrored envelope: easier to read than 1 px strokes at small clip heights.
      ctx.fillStyle = color;
      ctx.globalAlpha = .55;
      ctx.beginPath();
      ctx.moveTo(0, 14);
      for (let x = 0; x < canvas.width; x++) {
        const peak = wave.result.peaks[Math.floor(x * wave.result.peaks.length / canvas.width)];
        ctx.lineTo(x + .5, 14 - peak * 13);
      }
      for (let x = canvas.width - 1; x >= 0; x--) {
        const peak = wave.result.peaks[Math.floor(x * wave.result.peaks.length / canvas.width)];
        ctx.lineTo(x + .5, 14 + peak * 13);
      }
      ctx.closePath();
      ctx.fill();
      button.prepend(canvas);
    }

    function paintRows() {
      const activeId = rows.contains(document.activeElement) ? document.activeElement.dataset.id : null;
      rows.replaceChildren();
      const layers = data.manifest.layers;
      // Pack non-overlapping clips onto the same lane, with separate lanes for visuals and audio.
      const lanes = [];
      // Text (lyrics) lanes on top, then pictures, then sound — like caption tracks above video in an NLE.
      const order = {text: 0, image: 1, video: 1, audio: 2};
      const ordered = [...layers].sort((a, b) => order[a.kind] - order[b.kind] || a.start - b.start);
      for (const item of ordered) {
        const group = item.kind === "audio" ? "audio" : item.kind === "text" ? "text" : "visual";
        let lane = lanes.find(candidate => candidate.group === group && candidate.end <= item.start + 0.000001);
        if (!lane) {
          lane = {group, node: document.createElement("div"), end: 0};
          lane.node.className = "timeline-row";
          lane.node.dataset.group = group;
          lanes.push(lane);
          rows.append(lane.node);
        }
        lane.end = item.end;
        const button = document.createElement("button");
        const type = document.createElement("span");
        const label = document.createElement("span");
        const title = item.kind === "text" ? (item.text || item.name || item.id).replace(/\n/g, " / ") :
          item.name || item.src?.split("/").at(-1) || item.id;
        button.type = "button";
        button.className = "timeline-clip";
        button.dataset.id = item.id;
        button.dataset.kind = item.kind;
        button.setAttribute("aria-pressed", String(item.id === selected));
        button.style.left = point(item.start);
        button.style.width = point(item.end - item.start);
        button.title = title + " · " + shown(item.start) + "–" + shown(item.end) + "s";
        type.className = "clip-type";
        type.textContent = kindNames[item.kind];
        label.className = "clip-label";
        label.textContent = title + (item.loops > 1 ? " ×" + item.loops : "");
        button.append(type, label);
        drawWave(button, item);
        if ((item.end - item.start) * pixelsPerSecond >= 36) {
          for (const edge of ["start", "end"]) {
            const handle = document.createElement("span");
            handle.className = "clip-trim";
            handle.dataset.edge = edge;
            handle.title = edge === "start" ? "拖动修剪入点" : "拖动修剪出点";
            handle.setAttribute("aria-hidden", "true");
            button.append(handle);
          }
        }
        lane.node.append(button);
        if (item.id === activeId) button.focus({preventScroll: true});
      }
    }

    function updateSelection(populate = true) {
      const item = layer();
      const media = item?.kind === "audio" || item?.kind === "video";
      form.hidden = !item;
      form.dataset.kind = item?.kind || "";
      $("detect-beats").disabled = busy || !media;
      $("split-clip").disabled = busy || !item || context.time <= item.start || context.time >= item.end;
      $("delete-clip").disabled = busy || !item || data.manifest.layers.length < 2;
      updateHistoryButtons();
      if (!item || !populate) return;
      for (const name of ["in", "volume", "fadeIn", "fadeOut"]) {
        fields[name].disabled = !media;
        fields[name].closest(".field").hidden = !media;
      }
      const loopable = item.kind === "audio";
      $("clip-name").textContent = item.kind === "text" ? item.text.replace(/\n/g, " / ") : item.name || item.src;
      fields.start.value = shown(item.start);
      fields.length.value = shown(item.end - item.start);
      fields.in.value = shown(item.in || 0);
      fields.volume.value = Math.round((item.volume ?? 1) * 100);
      fields.fadeIn.value = shown(item.fadeIn || 0);
      fields.fadeOut.value = shown(item.fadeOut || 0);
      fields.loops.value = item.loops || 1;
      fields.loops.disabled = !loopable;
      $("clip-loops-field").hidden = !loopable;
      fields.period.value = shown(item.loopLength || (item.end - item.start));
      fields.period.disabled = !loopable;
      $("clip-period-field").hidden = !loopable;
    }

    function updateHistoryButtons() {
      if (undoButton) undoButton.disabled = panel.hidden || busy || !data?.canUndo;
      if (redoButton) redoButton.disabled = panel.hidden || busy || !data?.canRedo;
    }

    function select(id) {
      if (selected === id) return;
      selected = id;
      updateSelection();
      for (const button of rows.querySelectorAll(".timeline-clip")) {
        button.setAttribute("aria-pressed", String(button.dataset.id === id));
      }
      const item = layer();
      if (item?.kind === "audio") loadWave(item.id).catch(() => {});
      focus();
    }

    function waveShape(item) {
      return JSON.stringify([item.src, rounded(item.end - item.start), item.in, item.rate, item.volume,
        item.loops, item.loopLength, item.loopPhase, item.fadeIn, item.fadeOut, item.envelopeOffset, item.envelopeLength]);
    }

    async function loadWave(id) {
      const item = data?.manifest.layers.find(clip => clip.id === id);
      if (!item) return null;
      const shape = waveShape(item);
      let wave = waves.get(id);
      if (wave?.shape !== shape) {
        const pending = waveRequests;
        let request = pending.get(id);
        if (request?.shape !== shape) {
          request = {shape, response: api(pathFor("timeline/waveform/" + id))};
          pending.set(id, request);
        }
        try {
          wave = {shape, result: await request.response};
        } finally {
          if (pending.get(id) === request) pending.delete(id);
        }
        const current = data?.manifest.layers.find(clip => clip.id === id);
        if (pending === waveRequests && current && waveShape(current) === shape) {
          waves.delete(id);
          waves.set(id, wave);
          if (waves.size > 24) waves.delete(waves.keys().next().value);
          const button = rows.querySelector('[data-id="' + id + '"]');
          if (button && !button.querySelector("canvas")) drawWave(button, current);
        }
      }
      const started = data?.manifest.layers.find(clip => clip.id === id)?.start ?? item.start;
      const shift = started - wave.result.start;
      return shift ? {...wave.result, start: started, offset: rounded(wave.result.offset + shift),
        markers: wave.result.markers.map(marker => rounded(marker + shift))} : wave.result;
    }

    function paint() {
      if (!data) return;
      if (!viewportWidth) setScale();
      else updateRail(0, true);
      paintRows();
      const {bpm, offset} = beatData();
      $("beat-bpm").value = bpm ?? "";
      $("beat-offset").value = shown(offset || 0);
      updateSelection();
      showTime(context.time);
    }

    function showTime(time) {
      context.time = time;
      if (panel.hidden || !data) return;
      $("timeline-playhead").style.left = point(clamp(drag?.kind === "scrub" ? drag.to : time, 0, bounds().length));
      const item = layer();
      $("split-clip").disabled = busy || !item || time <= item.start || time >= item.end;
    }

    async function setView(next) {
      context = next;
      const editable = next.ready && next.mode === "timeline" && next.project?.composition;
      $("editable-copy").hidden = !(next.ready && next.mode === "video");
      $("export-timeline").hidden = !editable;
      panel.hidden = !editable;
      const nextKey = editable ? next.project.id + "/" + next.source : "";
      if (key === nextKey) return;
      finishDrag(true);
      key = nextKey;
      if (!editable) {
        updateHistoryButtons();
        return;
      }
      if (axisProject !== next.project.id) {
        axisProject = next.project.id;
        selected = null;
        viewportWidth = 0;
        scroller.scrollLeft = 0;
      }
      data = null;
      updateHistoryButtons();
      rows.replaceChildren();
      form.hidden = true;
      for (const id of ["add-audio-clip", "add-video-clip", "save-beats", "toggle-marker", "timeline-zoom"]) $(id).disabled = true;
      waves = new Map();
      waveRequests = new Map();
      const result = await api(timelinePath(next.project.id));
      if (key !== nextKey) return;
      data = result;
      for (const id of ["add-audio-clip", "add-video-clip", "save-beats", "toggle-marker", "timeline-zoom"]) $(id).disabled = false;
      if (!layer()) selected = null;
      paint();
      report("拖动片段移动，拖两端修剪；Alt 临时关闭吸附。");
    }

    async function transact(operation) {
      if (!data || panel.hidden || busy) throw new Error("时间线正在载入或保存。");
      busy = true;
      updateSelection(false);
      const id = context.project.id;
      const requestKey = key;
      const revision = data.revision;
      const focusBefore = document.activeElement;
      const hadTimelineFocus = scroller.contains(focusBefore);
      report(operation.op === "copy" ? "正在复制片段…" : "正在保存时间线…");
      try {
        await flush();
        if (key !== requestKey) return;
        const result = await post(pathFor("timeline", id), {...operation, revision, clientId});
        if (key !== requestKey) return;
        if ((operation.op === "copy" || operation.op === "cut") && result.clipboard) {
          clipboard = {project: id, token: result.clipboard};
        }
        data = result;
        if (operation.op === "copy") {
          report(shortcutMessages.copy);
          return result;
        }
        if (result.selected) selected = result.selected;
        if (!layer()) selected = null;
        if (result.sourceVersion) key = id + "/" + result.sourceVersion;
        const appliedKey = key;
        await apply(result);
        if (key !== appliedKey) return;
        const keepTimelineFocus = hadTimelineFocus &&
          (document.activeElement === focusBefore || document.activeElement === document.body);
        paint();
        if (keepTimelineFocus) {
          const selectedClip = selected && rows.querySelector('[data-id="' + selected + '"]');
          (selectedClip || scroller).focus({preventScroll: true});
        }
        if (layer()?.kind === "audio") loadWave(selected).catch(() => {});
        report(shortcutMessages[operation.op] || "时间线已保存。");
        return result;
      } catch (error) {
        if (error.status === 409 && key === requestKey) {
          const current = await api(timelinePath(id));
          if (key === requestKey) {
            data = current;
            if (!layer()) selected = null;
            if (current.sourceVersion) key = id + "/" + current.sourceVersion;
            const appliedKey = key;
            await apply(current);
            if (key === appliedKey) paint();
          }
        } else if (context.project?.id === id && data) paint();
        if (context.project?.id === id) report(error.message, true);
        throw error;
      } finally {
        busy = false;
        if (data && !panel.hidden) updateSelection(false);
      }
    }

    function runTimelineShortcut(op) {
      if (!data || panel.hidden || drag) return;
      const project = context.project.id;
      if (op === "paste" && clipboardTransfer?.project === project) {
        clipboardTransfer.promise.then(copied => {
          if (copied && context.project?.id === project) runTimelineShortcut("paste");
        });
        return;
      }
      if (busy) {
        report("时间线正在保存，请稍后再试。");
        return;
      }
      let operation = {op};
      if (op === "undo" || op === "redo") {
        if (!(op === "undo" ? data.canUndo : data.canRedo)) {
          report(op === "undo" ? "没有可以撤销的时间线编辑。" : "没有可以重做的时间线编辑。");
          return;
        }
      } else if (op === "paste") {
        if (clipboard?.project !== project) {
          report("请先在这个工程中复制或剪切一个片段。");
          return;
        }
        operation = {op, at: clamp(context.time, 0, bounds().length), clipboard: clipboard.token};
      } else {
        const item = layer();
        if (!item || (op !== "remove" && !isMedia(item))) {
          report(op === "remove" ? "请先选择一个片段。" : "复制和剪切目前支持音频或视频片段。");
          return;
        }
        if (op !== "copy" && data.manifest.layers.length < 2) {
          report("请至少保留一个素材片段。", true);
          return;
        }
        operation = {op, id: item.id};
      }
      if (op === "copy" || op === "cut") {
        const transfer = {project};
        clipboardTransfer = transfer;
        transfer.promise = transact(operation).then(result => Boolean(result?.clipboard), () => false)
          .finally(() => {
            if (clipboardTransfer === transfer) clipboardTransfer = null;
          });
        return;
      }
      transact(operation).catch(() => {});
    }

    function pointerTime(clientX) {
      return (clientX - scroller.getBoundingClientRect().left + scroller.scrollLeft) / pixelsPerSecond;
    }

    function clipRange(item, kind) {
      const duration = item.end - item.start;
      const last = Math.max(item.end, Math.min(timelineLimit, (railLimit - 56) / pixelsPerSecond));
      if (kind === "move") return [0, last - duration];
      const step = Math.min(duration, item.kind === "audio" ? 0.001001 : 1 / bounds().fps);
      if (!isMedia(item)) return kind === "start" ? [0, item.end - step] : [item.start + step, last];
      const repeats = item.kind === "audio" && ((item.loops || 1) > 1 || item.loopPhase);
      const offset = item.loopOffset ?? item.loopPhase ?? 0;
      if (kind === "start") {
        const available = repeats ? offset : (item.in || 0) / (item.rate || 1);
        return [Math.max(0, item.start - available), item.end - step];
      }
      const available = repeats
        ? item.start + item.loopLength * item.loops - offset
        : Number.isFinite(item.sourceDuration) ? item.start + (item.sourceDuration - (item.in || 0)) / (item.rate || 1) : last;
      return [item.start + step, Math.min(last, Math.max(item.end, available))];
    }

    function snapClip(value, gesture) {
      if (gesture.alt) return {time: value, offset: 0};
      const tolerance = Math.min(.2, 9 / pixelsPerSecond);
      const offsets = gesture.kind === "move" ? [0, gesture.item.end - gesture.item.start] : [0];
      const beats = $("beat-snap").checked;
      const edges = $("clip-snap")?.checked;
      let answer = {time: value, offset: 0};
      let best = tolerance;
      const consider = (candidate, offset) => {
        const start = candidate - offset;
        const distance = Math.abs(start - value);
        if (start < gesture.range[0] || start > gesture.range[1] || distance > best) return;
        best = distance;
        answer = {time: start, offset, snapped: true};
      };
      const {bpm, offset, markers} = beatData();
      for (const delta of offsets) {
        if (edges) {
          consider(context.time, delta);
          for (const point of gesture.edges) consider(point, delta);
        }
        if (beats) {
          for (const point of markers) consider(point, delta);
          if (bpm) {
            const step = 60 / bpm;
            consider(offset + Math.round((value + delta - offset) / step) * step, delta);
          }
        }
      }
      return answer;
    }

    function drawGesture(gesture) {
      if (gesture.kind === "scrub") {
        const at = clamp(pointerTime(gesture.x), 0, bounds().length);
        const time = quantize(at, !gesture.alt);
        if (gesture.to === time) return;
        gesture.to = time;
        $("timeline-playhead").style.left = point(gesture.to);
        queueSeek(gesture.to);
        return;
      }
      const {item, kind, button, range} = gesture;
      const raw = clamp(gesture.anchor + pointerTime(gesture.x) - gesture.startPointer, ...range);
      const snapped = snapClip(raw, gesture);
      const fps = bounds().fps;
      const proposed = item.kind === "audio" ? snapped.time : Math.round(snapped.time * fps) / fps;
      const time = precise(clamp(proposed, ...range));
      gesture.to = time;
      const start = kind === "end" ? item.start : time;
      const end = kind === "move" ? start + item.end - item.start : kind === "start" ? item.end : time;
      const label = kind === "move" ? shown(start) + "–" + shown(end) + "s" : shown(time) + "s";
      const line = time + snapped.offset;
      updateRail(Math.max(end * pixelsPerSecond + 64, scroller.scrollLeft + scroller.clientWidth));
      button.style.left = point(start);
      button.style.width = point(end - start);
      button.dataset.gesture = kind;
      guide.hidden = false;
      guide.style.left = point(line);
      guide.dataset.snapped = String(!!snapped.snapped);
      guide.dataset.side = line * pixelsPerSecond - scroller.scrollLeft > viewportWidth - 92 ? "left" : "right";
      guide.dataset.label = label;
    }

    async function queueSeek(time) {
      queuedSeek = {time, key};
      if (seeking) return;
      seeking = true;
      try {
        while (queuedSeek) {
          const next = queuedSeek;
          queuedSeek = null;
          if (next.key === key) await seek(next.time);
        }
      } catch (error) {
        report(error.message, true);
      } finally {
        seeking = false;
      }
    }

    function beginDrag(event) {
      if (!data || busy || drag || event.button !== 0 || !event.isPrimary) return;
      const button = event.target.closest(".timeline-clip");
      const item = button && data.manifest.layers.find(clip => clip.id === button.dataset.id);
      if (!item && !event.target.closest("#timeline-ruler, #timeline-rows")) return;
      if (item) select(item.id);
      const kind = item ? event.target.closest("[data-edge]")?.dataset.edge || "move" : "scrub";
      const anchor = kind === "end" ? item.end : item?.start;
      drag = {button, item, kind, pointer: event.pointerId, x: event.clientX, initialX: event.clientX,
        initialScroll: scroller.scrollLeft, startPointer: pointerTime(event.clientX), anchor, to: anchor,
        alt: event.altKey, lastTick: performance.now(), moved: kind === "scrub",
        range: item ? clipRange(item, kind) : null,
        edges: item ? data.manifest.layers.filter(clip => clip.id !== item.id).flatMap(clip => [clip.start, clip.end]) : []};
      try {
        scroller.setPointerCapture(event.pointerId);
      } catch {
        drag = null;
        return;
      }
      event.preventDefault();
      (button || scroller).focus({preventScroll: true});
      if (kind === "scrub") drawGesture(drag);
    }

    function moveDrag(event) {
      if (drag?.pointer !== event.pointerId) return;
      drag.x = event.clientX;
      drag.alt = event.altKey;
      if (Math.abs(drag.x - drag.initialX) >= 3 || scroller.scrollLeft !== drag.initialScroll) drag.moved = true;
      if (drag.moved && !dragFrame) dragFrame = requestAnimationFrame(dragTick);
    }

    function dragTick(now) {
      dragFrame = 0;
      if (!drag?.moved) return;
      const elapsed = clamp((now - drag.lastTick) / 1000, 0, .04);
      drag.lastTick = now;
      const viewport = scroller.getBoundingClientRect();
      const band = Math.min(60, viewport.width / 5);
      const edge = clamp((drag.x - (viewport.right - band)) / band, 0, 1) -
        clamp(((viewport.left + band) - drag.x) / band, 0, 1);
      if (edge) {
        const stop = drag.kind === "scrub" ? bounds().length : drag.range[1];
        if (edge > 0 && pointerTime(drag.x) < stop && drag.kind !== "scrub" &&
          scroller.scrollLeft + scroller.clientWidth >= railWidth - 48) updateRail(railWidth + viewportWidth / 2);
        scroller.scrollLeft += edge * Math.abs(edge) * 880 * elapsed;
      }
      drawGesture(drag);
      if (edge) dragFrame = requestAnimationFrame(dragTick);
    }

    function finishDrag(cancelled, event) {
      const current = drag;
      if (!current || (event && current.pointer !== event.pointerId)) return;
      if (event && !cancelled) {
        current.x = event.clientX;
        current.alt = event.altKey;
        if (Math.abs(current.x - current.initialX) >= 3 || scroller.scrollLeft !== current.initialScroll) current.moved = true;
        if (current.moved) drawGesture(current);
      }
      drag = null;
      cancelAnimationFrame(dragFrame);
      dragFrame = 0;
      guide.hidden = true;
      if (scroller.hasPointerCapture(current.pointer)) scroller.releasePointerCapture(current.pointer);
      const {item, kind, button, moved, anchor, to} = current;
      if (!item) {
        if (cancelled) queuedSeek = null;
        showTime(context.time);
        return;
      }
      delete button.dataset.gesture;
      if (!cancelled && moved && Math.abs(to - anchor) > 0.000001) {
        const operation = kind === "move"
          ? {op: "update", id: item.id, fields: {start: to, end: precise(to + item.end - item.start)}}
          : {op: "trim", id: item.id, edge: kind, at: to};
        transact(operation).catch(() => {});
        return;
      }
      button.style.left = point(item.start);
      button.style.width = point(item.end - item.start);
      if (data) updateRail(0, true);
    }

    function jumpBeat(direction) {
      if (!data) return;
      const {bpm, offset, markers} = beatData();
      const {fps, length} = bounds();
      const current = context.time;
      const threshold = .52 / fps;
      const candidates = [...markers];
      if (bpm) {
        const step = 60 / bpm;
        const grid = (current + direction * threshold - offset) / step;
        candidates.push(offset + (direction > 0 ? Math.ceil(grid) : Math.floor(grid)) * step);
      }
      let result = null;
      for (const point of candidates) {
        const distance = (point - current) * direction;
        if (distance >= threshold && point >= 0 && point < length &&
            (result == null || distance < (result - current) * direction)) result = point;
      }
      if (result != null) seek(quantize(result, false));
    }

    function formAction(id, action) {
      const element = $(id + "-form");
      element.addEventListener("submit", async event => {
        event.preventDefault();
        const button = element.querySelector('button[type="submit"]');
        const error = $(id + "-error");
        button.disabled = true;
        if (error) error.textContent = "";
        try {
          await action();
        } catch (failure) {
          if (error) error.textContent = failure.message;
          else report(failure.message, true);
        } finally {
          button.disabled = false;
        }
      });
    }

    function openImport(kind) {
      if (!data || busy) return;
      importKind = kind;
      $("add-clip-title").textContent = kind === "audio" ? "添加音频" : "添加视频";
      $("clip-path").value = "";
      $("clip-placement").value = shown(quantize(context.time, true));
      $("clip-mode-field").hidden = kind === "audio";
      $("add-clip-error").textContent = "";
      $("add-clip-dialog").showModal();
    }

    function showExport(job) {
      const indicator = $("export-progress");
      const running = job.status === "queued" || job.status === "running";
      indicator.hidden = job.status === "cancelled";
      indicator.value = job.progress || 0;
      const size = job.size ? ` · ${job.size[0]}×${job.size[1]} · ${shown(job.fps)} fps` : "";
      $("export-result").textContent = job.status === "completed" ? job.path :
        job.status === "failed" ? "导出失败" : job.status === "cancelled" ? "已取消导出" :
        job.cancelRequested ? "正在取消…" : "正在导出 " + (job.progress || 0) + "%" + size;
      $("export-error").textContent = job.status === "failed" ? job.error : "";
      $("export-cancel").hidden = !running;
      $("export-submit").hidden = running;
      $("export-reveal").hidden = job.status !== "completed";
      Object.assign($("export-reveal").dataset, {job: job.id, project: job.project});
      if (job.status === "completed") report("导出完成 · " + job.filename);
      if (job.status === "cancelled") report("已取消导出。");
    }

    async function pollExport(job, project) {
      showExport(job);
      if (["completed", "failed", "cancelled"].includes(job.status)) {
        exporting = null;
        return;
      }
      exportTimer = setTimeout(async () => {
        try {
          await pollExport(await api(pathFor("export/" + job.id, project)), project);
        } catch (error) {
          $("export-error").textContent = error.message;
          exporting = null;
        }
      }, 650);
    }

    rows.addEventListener("click", event => {
      const id = event.target.closest(".timeline-clip")?.dataset.id;
      if (id && !drag && data) select(id);
    });
    scroller.addEventListener("pointerdown", beginDrag);
    scroller.addEventListener("pointermove", moveDrag);
    scroller.addEventListener("pointerup", event => finishDrag(false, event));
    scroller.addEventListener("pointercancel", event => finishDrag(true, event));
    scroller.addEventListener("lostpointercapture", event => finishDrag(true, event));
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && drag) {
        event.preventDefault();
        finishDrag(true);
        return;
      }
      if (event.defaultPrevented || event.isComposing || event.altKey || event.metaKey ||
        panel.hidden || !data || drag || document.querySelector("dialog[open]")) return;
      const target = event.target;
      if (!(target instanceof Element) || target.closest("input, textarea, select, [role='textbox'], #collaboration-panel") ||
        target.isContentEditable || document.getSelection()?.isCollapsed === false) return;
      if (!event.ctrlKey && !event.shiftKey && (event.key === "[" || event.key === "]")) {
        // 对轴：把选中片段的开头/结尾放到播放头
        const item = layer();
        if (!item) return;
        event.preventDefault();
        if (event.repeat || busy) return;
        const edge = event.key === "[" ? "start" : "end";
        const at = quantize(context.time, false);
        if (edge === "start" ? at >= item.end : at <= item.start) {
          report(edge === "start" ? "播放头在片段结尾之后，不能设为开头。" : "播放头在片段开头之前，不能设为结尾。", true);
          return;
        }
        transact({op: "trim", id: item.id, edge, at})
          .then(() => report((edge === "start" ? "开头" : "结尾") + "已对齐播放头 " + shown(at) + " 秒。"))
          .catch(() => {});
        return;
      }
      const key = event.key.toLowerCase();
      let op;
      if (event.ctrlKey && key === "z") op = event.shiftKey ? "redo" : "undo";
      else if (event.ctrlKey && !event.shiftKey && key === "y") op = "redo";
      else if (panel.contains(target) && !event.shiftKey) {
        if (event.ctrlKey) op = clipboardKeys.get(key);
        else if (key === "delete") op = "remove";
      }
      if (!op) return;
      event.preventDefault();
      if (event.repeat) return;
      const focusedClip = target.closest(".timeline-clip");
      if (focusedClip && (op === "copy" || op === "cut" || op === "remove")) select(focusedClip.dataset.id);
      runTimelineShortcut(op);
    });
    window.addEventListener("blur", () => finishDrag(true));
    $("timeline-zoom").addEventListener("change", () => {
      if (!data) return;
      finishDrag(true);
      setScale();
      paintRows();
      showTime(context.time);
      scroller.scrollLeft = Math.max(0, pixelsPerSecond * context.time - viewportWidth / 2);
    });
    new ResizeObserver(() => {
      if (!data || panel.hidden || drag || viewportWidth === scroller.clientWidth) return;
      const center = (scroller.scrollLeft + viewportWidth / 2) / pixelsPerSecond;
      setScale();
      paintRows();
      showTime(context.time);
      scroller.scrollLeft = Math.max(0, pixelsPerSecond * center - viewportWidth / 2);
    }).observe(scroller);
    $("add-audio-clip").onclick = () => openImport("audio");
    $("add-video-clip").onclick = () => openImport("video");
    $("browse-clip").onclick = async () => {
      try {
        const result = await post("/api/pick-" + importKind, {});
        if (result.path) $("clip-path").value = result.path;
      } catch (error) {
        $("add-clip-error").textContent = error.message;
      }
    };
    formAction("add-clip", async () => {
      await transact({op: "add", kind: importKind, path: $("clip-path").value.trim(), at: $("clip-placement").valueAsNumber,
        mode: importKind === "video" ? $("clip-mode").value : "overlay"});
      $("add-clip-dialog").close();
    });
    formAction("clip", () => {
      const item = layer();
      if (!item) return;
      const oldLength = item.end - item.start;
      const values = {};
      const start = fields.start.valueAsNumber === shown(item.start) ? item.start : fields.start.valueAsNumber;
      const length = fields.length.valueAsNumber === shown(oldLength) ? oldLength : fields.length.valueAsNumber;
      if (start !== item.start) values.start = start;
      if (start !== item.start || length !== oldLength) values.end = rounded(start + length);
      for (const name of ["in", "fadeIn", "fadeOut"]) {
        if (fields[name].valueAsNumber !== shown(item[name] || 0)) values[name] = fields[name].valueAsNumber;
      }
      if (fields.volume.valueAsNumber !== Math.round((item.volume ?? 1) * 100)) values.volume = fields.volume.valueAsNumber / 100;
      if (item.kind === "audio") {
        const loops = fields.loops.valueAsNumber;
        const oldPeriod = item.loopLength || oldLength;
        const period = fields.period.valueAsNumber === shown(oldPeriod) ? oldPeriod : fields.period.valueAsNumber;
        if (loops !== (item.loops || 1) || period !== oldPeriod) {
          Object.assign(values, {loops, loopLength: period});
          if (length === oldLength) values.end = rounded(start + period * loops);
        }
      }
      if (Object.keys(values).length) return transact({op: "update", id: item.id, fields: values});
    });
    $("split-clip").onclick = () => {
      const item = layer();
      if (item) transact({op: "split", id: item.id, at: quantize(context.time, true)}).catch(() => {});
    };
    $("delete-clip").onclick = () => {
      runTimelineShortcut("remove");
    };
    undoButton?.addEventListener("click", () => runTimelineShortcut("undo"));
    redoButton?.addEventListener("click", () => runTimelineShortcut("redo"));
    $("save-beats").onclick = () => {
      const bpm = $("beat-bpm").value === "" ? null : $("beat-bpm").valueAsNumber;
      const offset = $("beat-offset").valueAsNumber || 0;
      transact({op: "beats", bpm, offset, markers: beatData().markers}).catch(() => {});
    };
    $("toggle-marker").onclick = () => {
      const beat = beatData();
      const at = quantize(context.time, false);
      const close = beat.markers.findIndex(mark => Math.abs(mark - at) < .5 / bounds().fps);
      const markers = close < 0 ? [...beat.markers, at] : beat.markers.filter((_, index) => index !== close);
      transact({op: "beats", bpm: beat.bpm, offset: beat.offset, markers}).catch(() => {});
    };
    for (const [id, factor] of [["beat-double", 2], ["beat-half", .5]]) {
      $(id).onclick = () => {
        const beat = beatData();
        if (!beat.bpm) return report("先检测或填写 BPM。", true);
        const bpm = Math.round(beat.bpm * factor * 1000) / 1000;
        if (bpm < 20 || bpm > 400) return report("BPM 需要在 20 至 400 之间。", true);
        transact({op: "beats", bpm, offset: beat.offset, markers: beat.markers})
          .then(() => report(`BPM 已改为 ${bpm}，首拍不变。`)).catch(() => {});
      };
    }
    $("previous-beat").onclick = () => jumpBeat(-1);
    $("next-beat").onclick = () => jumpBeat(1);
    $("detect-beats").onclick = async () => {
      const item = layer();
      if (item?.kind !== "audio" && item?.kind !== "video") return;
      try {
        const requestKey = key;
        report("正在分析选中片段的拍点…");
        $("detect-beats").disabled = true;
        const found = await loadWave(item.id);
        if (selected !== item.id || key !== requestKey) return;
        if (!found.bpm && !found.markers?.length) {
          report("没有检测到稳定拍点。可以输入 BPM 或在当前帧标记。");
          return;
        }
        // A detected tempo becomes the beat grid; manual markers stay as they are (they are the user's own points).
        const markers = found.bpm ? beatData().markers : [...new Set([...beatData().markers, ...found.markers])];
        await transact({op: "beats", bpm: found.bpm || beatData().bpm, offset: found.offset, markers});
        const sure = found.confidence >= .6 ? "把握较高" : found.confidence >= .4 ? "把握一般" : "把握较低";
        report(found.bpm ? `检测结果约 ${found.bpm} BPM（${sure}），首拍 ${shown(found.offset)} 秒。快慢一倍时点 ×2 或 ÷2。` : "已加入检测到的拍点。");
      } catch (error) {
        report(error.message, true);
      } finally {
        if (data && !panel.hidden) updateSelection();
      }
    };
    // ---------- 歌词 / 字幕 ----------
    let droppedSubtitle = null;   // 拖进来的字幕文件内容（浏览器拿不到路径）
    $("add-subtitle-track").onclick = () => openSubtitles();
    function openSubtitles(dropped = null) {
      if (!data || busy) return;
      droppedSubtitle = dropped;
      $("subtitle-path").value = dropped ? dropped.name : "";
      $("subtitle-path").readOnly = !!dropped;
      $("subtitle-path").required = true;
      $("subtitle-error").textContent = "";
      const imported = data.manifest.layers.filter(item => item.id.startsWith("sub-")).length;
      $("subtitle-mode").value = imported ? "replace" : "append";
      $("subtitle-existing").textContent = imported ? `时间线上已有 ${imported} 条导入的字幕。` : "";
      $("subtitle-dialog").showModal();
    }
    $("browse-subtitle").onclick = async () => {
      droppedSubtitle = null;
      $("subtitle-path").readOnly = false;
      try {
        const result = await post("/api/pick-subtitle", {});
        if (result.path) $("subtitle-path").value = result.path;
      } catch (error) {
        $("subtitle-error").textContent = error.message;
      }
    };
    $("subtitle-mode").addEventListener("change", () => {
      $("subtitle-path").required = $("subtitle-mode").value !== "clear";
    });
    $("export-srt").onclick = () => {
      if (!context.project) return;
      const link = document.createElement("a");
      link.href = pathFor("subtitles.srt");
      link.download = (context.project.name || "subtitles") + ".srt";
      document.body.append(link);
      link.click();
      link.remove();
    };
    async function importSubtitles(source) {
      const mode = source.mode || $("subtitle-mode").value;
      const offset = $("subtitle-offset").valueAsNumber || 0;
      const result = await transact({op: "subtitles", mode, offset, skipNotes: $("subtitle-skip-notes").checked, ...source.payload});
      const summary = result?.manifest ? result.manifest.layers.filter(item => item.id.startsWith("sub-")).length : 0;
      report(mode === "clear" ? "已清除导入的字幕。" :
        `已导入字幕，时间线上共有 ${summary} 条。选中一条后按 [ 或 ] 可把开头或结尾对齐播放头。`);
      return result;
    }
    formAction("subtitle", async () => {
      const mode = $("subtitle-mode").value;
      const path = $("subtitle-path").value.trim();
      const payload = mode === "clear" ? {} : droppedSubtitle && path === droppedSubtitle.name
        ? {content: droppedSubtitle.content, name: droppedSubtitle.name} : {path};
      await importSubtitles({mode, payload});
      droppedSubtitle = null;
      $("subtitle-dialog").close();
    });

    // ---------- 导出预设 ----------
    const exportPresets = {
      source: {resolution: "source", fps: "source", format: "mp4", bitrate: 16000},
      hd: {resolution: "1080", fps: "source", format: "mp4", bitrate: 16000},
      small: {resolution: "1080", fps: "30", format: "mp4", bitrate: 6000},
      uhd24: {resolution: "2160", fps: "24", format: "mp4", bitrate: 60000},
      web: {resolution: "720", fps: "30", format: "webm", bitrate: 3500},
    };
    const exportFields = ["resolution", "fps", "format", "bitrate"];
    function applyPreset(name) {
      const preset = exportPresets[name];
      if (!preset) return;
      for (const field of exportFields) $("export-" + field).value = preset[field];
    }
    $("export-preset").addEventListener("change", () => {
      applyPreset($("export-preset").value);
      try { localStorage.setItem("mv-review-export-preset", $("export-preset").value); } catch {}
    });
    for (const field of exportFields) {
      $("export-" + field).addEventListener("change", () => {
        const preset = exportPresets[$("export-preset").value];
        if (preset && String(preset[field]) !== $("export-" + field).value) $("export-preset").value = "custom";
      });
    }
    try {
      const saved = localStorage.getItem("mv-review-export-preset");
      if (saved && (exportPresets[saved] || saved === "custom")) $("export-preset").value = saved;
    } catch {}
    applyPreset($("export-preset").value);
    $("export-cancel").onclick = async () => {
      if (!exporting) return;
      try {
        showExport(await post(pathFor("export/" + exporting.id + "/cancel", exporting.project), {}));
      } catch (error) {
        $("export-error").textContent = error.message;
      }
    };
    $("export-reveal").onclick = async () => {
      const done = $("export-reveal").dataset;
      try {
        await post(pathFor("export/" + done.job + "/reveal", done.project), {});
      } catch (error) {
        $("export-error").textContent = error.message;
      }
    };

    // ---------- 拖入文件 ----------
    const kindOf = name => {
      const suffix = name.toLowerCase().match(/\.[^.]+$/)?.[0] || "";
      if ([".srt", ".lrc"].includes(suffix)) return "subtitle";
      if ([".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"].includes(suffix)) return "video";
      if ([".wav", ".mp3", ".flac", ".m4a", ".ogg", ".opus", ".aac"].includes(suffix)) return "audio";
      if ([".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"].includes(suffix)) return "image";
      return null;
    };
    async function dropFiles(files, clientX, upload) {
      if (!data || panel.hidden) return false;
      if (busy) throw new Error("时间线正在保存，请稍后再拖入。");
      const overTimeline = clientX != null && scroller.getBoundingClientRect().left <= clientX;
      let at = quantize(overTimeline ? clamp(pointerTime(clientX), 0, bounds().length) : context.time, true);
      const skipped = [];
      for (const file of files) {
        const kind = kindOf(file.name);
        if (!kind) {
          skipped.push(file.name);
          continue;
        }
        if (kind === "subtitle") {
          const content = await file.text();
          if (data.manifest.layers.some(item => item.id.startsWith("sub-"))) {
            // 已经有对好轴的字幕：不直接覆盖，让用户选替换还是追加
            openSubtitles({content, name: file.name});
            report("时间线上已有字幕，请选择替换还是追加。");
          } else {
            await importSubtitles({mode: "append", payload: {content, name: file.name}});
          }
          continue;
        }
        const project = context.project.id;
        const stored = await upload(pathFor("upload-media", project) + "?name=" + encodeURIComponent(file.name), file,
          percent => report(`正在导入 ${file.name} ${percent}%`));
        if (context.project?.id !== project) return true;
        const result = await transact({op: "add", kind, path: stored.path, at, name: file.name, mode: "overlay"});
        const added = result?.manifest.layers.find(item => item.id === result.selected);
        if (added && kind !== "audio") at = quantize(added.end, false);
      }
      if (skipped.length) report("这些文件不能放进时间线：" + skipped.join("、"), true);
      return true;
    }

    $("export-timeline").onclick = () => {
      const [start, end] = context.range;
      $("export-range-label").hidden = !(end > start && start != null);
      $("export-range").checked = false;
      if (!exporting) {
        $("export-progress").hidden = true;
        $("export-result").textContent = "";
        $("export-error").textContent = "";
        $("export-reveal").hidden = true;
      }
      $("export-dialog").showModal();
    };
    formAction("export", async () => {
      if (exporting) throw new Error("当前导出仍在进行中。");
      clearTimeout(exportTimer);
      await flush();
      const project = context.project.id;
      const payload = {format: $("export-format").value, bitrate: $("export-bitrate").valueAsNumber,
        resolution: $("export-resolution").value, fps: $("export-fps").value};
      const filename = $("export-name").value.trim();
      if (filename) payload.filename = filename;
      if ($("export-range").checked) [payload.start, payload.end] = context.range;
      const job = await post(pathFor("export", project), payload);
      exporting = {id: job.id, project};
      $("export-reveal").hidden = true;
      await pollExport(job, project);
    });
    $("editable-copy").onclick = () => {
      $("editable-name").value = (context.clip.name + " 剪辑").slice(0, 100);
      $("editable-error").textContent = "";
      $("editable-dialog").showModal();
    };
    formAction("editable", async () => {
      await flush();
      const created = await post(pathFor("editable-copy"), {clip: context.clip.id,
        name: $("editable-name").value.trim(), fps: context.fps, width: context.width,
        height: context.height, duration: context.end});
      $("editable-dialog").close();
      await openProject(created.id);
    });
    return {setView, showTime, dropFiles, selected: () => panel.hidden ? null : layer(), busy: () => busy || !!drag};
  };
})();
