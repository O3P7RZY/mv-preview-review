(() => {
  "use strict";

  const $ = id => document.getElementById(id);
  const rounded = value => Number(value.toFixed(6));
  const shown = value => Number(value.toFixed(3));
  const kindNames = {audio: "音频", video: "视频", image: "图片", text: "文字"};

  window.createTimelineEditor = ({api, post, seek, flush, apply, openProject, focus}) => {
    const panel = $("editor-timeline");
    const tracks = $("timeline-tracks");
    const ruler = $("timeline-ruler");
    const rows = $("timeline-rows");
    const form = $("clip-form");
    const fields = Object.fromEntries([...form.elements].filter(control => control.name).map(control => [control.name, control]));
    let context = {};
    let data = null;
    let key = "";
    let selected = null;
    let importKind = "video";
    let busy = false;
    let drag = null;
    let wave = null;
    let waveRequest = 0;
    let exporting = null;
    let exportTimer;

    function pathFor(name, id = context.project?.id) {
      return "/api/" + id + "/" + name;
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
        const tolerance = Math.max(1.5 / fps, Math.min(0.15, length * 12 / tracks.clientWidth));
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
      return rounded(Math.max(0, Math.round(value * fps) / fps));
    }

    function unit() {
      return 100 / Math.max(data.manifest.duration, 0.001);
    }

    function paintRuler() {
      const {length} = bounds();
      const zoom = Number($("timeline-zoom").value);
      tracks.style.width = zoom * 100 + "%";
      ruler.replaceChildren();
      const step = [0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800, 3600]
        .find(value => length / value <= Math.min(130, 10 * zoom)) || length / 8;
      for (let mark = 0; mark < length; mark += step) {
        const tick = document.createElement("i");
        const label = document.createElement("span");
        tick.className = "timeline-tick";
        tick.style.left = mark * unit() + "%";
        label.textContent = shown(mark) + "s";
        tick.append(label);
        ruler.append(tick);
      }
      const {bpm, offset, markers} = beatData();
      if (bpm && 60 / bpm * unit() * tracks.clientWidth / 100 >= 3) {
        const step = 60 / bpm;
        const origin = ((offset % step) + step) % step;
        rows.style.setProperty("--timeline-grid", "repeating-linear-gradient(to right, transparent 0, transparent calc(" +
          step * unit() + "% - 1px), #34465c calc(" + step * unit() + "% - 1px), #34465c " + step * unit() + "%)");
        rows.style.backgroundPositionX = origin * unit() * tracks.clientWidth / 100 + "px";
      } else {
        rows.style.removeProperty("--timeline-grid");
        rows.style.backgroundPositionX = "";
      }
      for (const marker of markers) {
        if (marker > length) continue;
        const node = document.createElement("i");
        node.className = "timeline-manual-mark";
        node.style.left = marker * unit() + "%";
        node.title = shown(marker) + " 秒";
        ruler.append(node);
      }
      $("beat-count").textContent = markers.length ? markers.length + " 个手动或检测拍点" : "";
      $("previous-beat").disabled = $("next-beat").disabled = !(bpm || markers.length);
    }

    function drawWave(button, item) {
      if (wave?.id !== item.id || !wave.result.peaks?.length) return;
      const canvas = document.createElement("canvas");
      canvas.width = Math.min(900, wave.result.peaks.length);
      canvas.height = 28;
      canvas.style.width = 100 * Math.min(1, wave.result.duration / (item.end - item.start)) + "%";
      const ctx = canvas.getContext("2d");
      ctx.strokeStyle = "#9bf6d7";
      ctx.beginPath();
      for (let x = 0; x < canvas.width; x++) {
        const peak = wave.result.peaks[Math.floor(x * wave.result.peaks.length / canvas.width)];
        ctx.moveTo(x + .5, 14 - peak * 13);
        ctx.lineTo(x + .5, 14 + peak * 13);
      }
      ctx.stroke();
      button.prepend(canvas);
    }

    function paintRows() {
      rows.replaceChildren();
      const layers = data.manifest.layers;
      // Pack non-overlapping clips onto the same lane, with separate lanes for visuals and audio.
      const lanes = [];
      const ordered = [...layers].sort((a, b) => Number(a.kind === "audio") - Number(b.kind === "audio") || a.start - b.start);
      for (const item of ordered) {
        const group = item.kind === "audio" ? "audio" : "visual";
        let lane = lanes.find(candidate => candidate.group === group && candidate.end <= item.start + 0.000001);
        if (!lane) {
          lane = {group, node: document.createElement("div"), end: 0};
          lane.node.className = "timeline-row";
          lanes.push(lane);
          rows.append(lane.node);
        }
        lane.end = item.end;
        const button = document.createElement("button");
        const type = document.createElement("span");
        const label = document.createElement("span");
        const title = item.name || item.src?.split("/").at(-1) || item.text || item.id;
        button.type = "button";
        button.className = "timeline-clip";
        button.dataset.id = item.id;
        button.dataset.kind = item.kind;
        button.setAttribute("aria-pressed", String(item.id === selected));
        button.style.left = item.start * unit() + "%";
        button.style.width = (item.end - item.start) * unit() + "%";
        button.title = title + " · " + shown(item.start) + "–" + shown(item.end) + "s";
        type.className = "clip-type";
        type.textContent = kindNames[item.kind];
        label.className = "clip-label";
        label.textContent = title + (item.loops > 1 ? " ×" + item.loops : "");
        button.append(type, label);
        drawWave(button, item);
        button.addEventListener("click", () => select(item.id));
        if (item.kind === "audio" || item.kind === "video") {
          button.addEventListener("pointerdown", event => beginDrag(event, item, button));
          button.addEventListener("pointermove", moveDrag);
          button.addEventListener("pointerup", endDrag);
          button.addEventListener("pointercancel", cancelDrag);
        }
        lane.node.append(button);
      }
    }

    function updateSelection(populate = true) {
      const item = layer();
      const media = item?.kind === "audio" || item?.kind === "video";
      form.hidden = !media;
      $("detect-beats").disabled = busy || item?.kind !== "audio";
      $("split-clip").disabled = busy || !media || context.time <= item.start || context.time >= item.end;
      $("delete-clip").disabled = busy || !media || data.manifest.layers.length < 2;
      if (!media || !populate) return;
      const loopable = item.kind === "audio";
      $("clip-name").textContent = item.name || item.src;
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

    function select(id) {
      if (selected === id) return;
      selected = id;
      wave = null;
      waveRequest++;
      updateSelection();
      for (const button of rows.querySelectorAll(".timeline-clip")) {
        button.setAttribute("aria-pressed", String(button.dataset.id === id));
        if (button.dataset.id !== id) button.querySelector("canvas")?.remove();
      }
      const item = layer();
      if (item?.kind === "audio") loadWave(item.id).catch(() => {});
      focus();
    }

    async function loadWave(id) {
      if (wave?.id === id) return wave.result;
      const request = ++waveRequest;
      const result = await api(pathFor("timeline/waveform/" + id));
      if (request === waveRequest && selected === id) {
        wave = {id, result};
        const button = rows.querySelector(".timeline-clip[aria-pressed=true]");
        if (button && !button.querySelector("canvas")) drawWave(button, layer());
      }
      return result;
    }

    function paint() {
      if (!data) return;
      paintRuler();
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
      $("timeline-playhead").style.left = clamp(time * unit(), 0, 100) + "%";
      const item = layer();
      $("split-clip").disabled = busy || !item || !["audio", "video"].includes(item.kind) ||
        time <= item.start || time >= item.end;
    }

    async function setView(next) {
      const previousProject = context.project?.id;
      context = next;
      const editable = next.ready && next.mode === "timeline" && next.project?.composition;
      $("editable-copy").hidden = !(next.ready && next.mode === "video");
      $("export-timeline").hidden = !editable;
      panel.hidden = !editable;
      const nextKey = editable ? next.project.id + "/" + next.source : "";
      if (key === nextKey) return;
      key = nextKey;
      if (!editable) return;
      if (previousProject !== next.project.id) selected = null;
      data = null;
      rows.replaceChildren();
      form.hidden = true;
      for (const id of ["add-audio-clip", "add-video-clip", "save-beats", "toggle-marker", "timeline-zoom"]) $(id).disabled = true;
      waveRequest++;
      wave = null;
      const result = await api(pathFor("timeline"));
      if (key !== nextKey) return;
      data = result;
      for (const id of ["add-audio-clip", "add-video-clip", "save-beats", "toggle-marker", "timeline-zoom"]) $(id).disabled = false;
      if (!layer()) selected = null;
      paint();
      report("点击标尺定位，拖动音频或视频调整起点。");
    }

    async function transact(operation) {
      if (!data || panel.hidden || busy) throw new Error("时间线正在载入或保存。");
      busy = true;
      const id = context.project.id;
      const requestKey = key;
      report("正在保存时间线…");
      try {
        await flush();
        const result = await post(pathFor("timeline", id), {...operation, revision: data.revision});
        if (key !== requestKey) return;
        data = result;
        if (result.selected) selected = result.selected;
        if (!layer()) selected = null;
        waveRequest++;
        wave = null;
        if (result.sourceVersion) key = id + "/" + result.sourceVersion;
        await apply(result);
        paint();
        if (layer()?.kind === "audio") loadWave(selected).catch(() => {});
        report("时间线已保存。");
      } catch (error) {
        if (error.status === 409 && key === requestKey) {
          data = await api(pathFor("timeline", id));
          await apply(data);
          paint();
        }
        report(error.message, true);
        throw error;
      } finally {
        busy = false;
        if (data && !panel.hidden) updateSelection(false);
      }
    }

    function atPointer(event) {
      const geometry = tracks.getBoundingClientRect();
      return clamp((event.clientX - geometry.left) / geometry.width, 0, 1) * bounds().length;
    }

    function beginDrag(event, item, button) {
      if (busy || event.button !== 0 || !data) return;
      select(item.id);
      drag = {item, button, pointer: event.pointerId, x: event.clientX, position: atPointer(event), start: item.start};
      button.setPointerCapture(event.pointerId);
    }

    function moveDrag(event) {
      if (drag?.pointer !== event.pointerId || Math.abs(event.clientX - drag.x) < 4) return;
      drag.moved = true;
      drag.start = quantize(drag.item.start + atPointer(event) - drag.position, true);
      drag.button.style.left = drag.start * unit() + "%";
    }

    function cancelDrag(event) {
      if (drag?.pointer !== event.pointerId) return;
      drag.button.style.left = drag.item.start * unit() + "%";
      drag = null;
    }

    function endDrag(event) {
      if (drag?.pointer !== event.pointerId) return;
      const {item, start, moved} = drag;
      cancelDrag(event);
      if (moved && Math.abs(start - item.start) > 0.000001) {
        transact({op: "update", id: item.id, fields: {start, end: rounded(start + item.end - item.start)}}).catch(() => {});
      }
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
      indicator.hidden = false;
      indicator.value = job.progress || 0;
      $("export-result").textContent = job.status === "completed" ? job.path :
        job.status === "failed" ? "导出失败" : "正在导出 " + (job.progress || 0) + "%";
      $("export-error").textContent = job.status === "failed" ? job.error : "";
      if (job.status === "completed") report("导出完成 · " + job.filename);
    }

    async function pollExport(job, project) {
      showExport(job);
      if (["completed", "failed"].includes(job.status)) {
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

    ruler.addEventListener("click", event => { if (data) seek(quantize(atPointer(event), true)); });
    $("timeline-zoom").addEventListener("change", () => {
      paintRuler();
      $("timeline-scroll").scrollLeft = Math.max(0, tracks.clientWidth * context.time / bounds().length -
        $("timeline-scroll").clientWidth / 2);
    });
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
      const item = layer();
      if (item) transact({op: "remove", id: item.id}).catch(() => {});
    };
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
    $("previous-beat").onclick = () => jumpBeat(-1);
    $("next-beat").onclick = () => jumpBeat(1);
    $("detect-beats").onclick = async () => {
      const item = layer();
      if (item?.kind !== "audio") return;
      try {
        const requestKey = key;
        report("正在分析选中音频的拍点…");
        $("detect-beats").disabled = true;
        const found = await loadWave(item.id);
        if (selected !== item.id || key !== requestKey) return;
        if (!found.bpm && !found.markers?.length) {
          report("没有检测到稳定拍点。可以输入 BPM 或在当前帧标记。");
          return;
        }
        const markers = [...new Set([...beatData().markers, ...found.markers])];
        await transact({op: "beats", bpm: found.bpm || beatData().bpm, offset: found.offset, markers});
        report(found.bpm ? "检测结果约 " + found.bpm + " BPM，可手动修正。" : "已加入检测到的拍点。");
      } catch (error) {
        report(error.message, true);
      } finally {
        if (data && !panel.hidden) updateSelection();
      }
    };
    $("export-timeline").onclick = () => {
      const [start, end] = context.range;
      $("export-range-label").hidden = !(end > start && start != null);
      $("export-range").checked = false;
      $("export-dialog").showModal();
    };
    formAction("export", async () => {
      if (exporting) throw new Error("当前导出仍在进行中。");
      clearTimeout(exportTimer);
      await flush();
      const project = context.project.id;
      const payload = {format: $("export-format").value, bitrate: $("export-bitrate").valueAsNumber};
      const filename = $("export-name").value.trim();
      if (filename) payload.filename = filename;
      if ($("export-range").checked) [payload.start, payload.end] = context.range;
      const job = await post(pathFor("export", project), payload);
      exporting = job.id;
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
    return {setView, showTime, selected: () => panel.hidden ? null : layer(), busy: () => busy || !!drag};
  };
})();
