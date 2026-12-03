(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const iframe = $("renderer");
  const video = $("video");
  const inspection = $("inspection");
  const alternateAudio = new Audio();
  const overlay = $("overlay");
  const context = overlay.getContext("2d");
  const surface = $("surface");
  const pictures = new Map();
  const pending = new Map();
  const kindNames = {lyric: "歌词", text: "文字", image: "图片", video: "视频", "overlay-text": "字幕", "overlay-image": "图片"};
  const model = {projects: [], project: null, library: null, view: null, scope: "timeline", edits: {},
    selected: null, bridge: null, ready: false, generation: 0, fps: 60, count: 0, pts: null,
    width: 1920, height: 1080, first: 0, end: 0, time: 0, frame: 0,
    comparison: false, range: [null, null], seen: [], late: null, drag: null, audio: {mode: "auto", path: null}};
  let layersTag = "";
  let versionsTag = "";
  let focusTimer;
  let editTimer;
  let edition = Promise.resolve();
  let seekGeneration = null;
  let seekTask;
  let playRequest = 0;
  let targetFrame = null;
  let heldFrame = null;
  let seekingFrame = null;   // frame of the seek in flight, so quick repeated steps don't start from a stale frame
  let feedbackUntil = 0;
  let lastTick = 0;
  let lastFocusKey = "";
  let runtime;
  let handoffContext;

  const editMap = () => (model.edits[model.scope] ||= {});
  const lower = (value, floor, ceiling) => Math.min(ceiling, Math.max(floor, value));
  const round = (value, decimals = 3) => Number(value.toFixed(decimals));
  const rest = (kind, id = model.project?.id) => "/api/" + id + "/" + kind;
  const fileUrl = id => "/asset/" + model.project.id + "/" + id;
  const isTimeline = () => model.view?.mode === "timeline";
  const seeking = () => seekGeneration === model.generation;

  function timecode(seconds) {
    const prefix = seconds < -0.0005 ? "−" : "";
    const ms = Math.round(Math.abs(seconds) * 1000);
    return prefix + String(Math.floor(ms / 60000)).padStart(2, "0") + ":" +
      String(Math.floor(ms / 1000) % 60).padStart(2, "0") + "." + String(ms % 1000).padStart(3, "0");
  }

  function stripPathQuotes(value) {
    let text = String(value || "").trim();
    while (text.length >= 2 && ((text.startsWith('"') && text.endsWith('"')) || (text.startsWith("'") && text.endsWith("'")))) {
      text = text.slice(1, -1).trim();
    }
    return text;
  }

  function fileStem(path) {
    const clean = stripPathQuotes(path).replace(/[\\/]+$/, "");
    const base = clean.split(/[\\/]/).pop() || "";
    const dot = base.lastIndexOf(".");
    return (dot > 0 ? base.slice(0, dot) : base).slice(0, 100);
  }

  async function api(path, options) {
    const response = await fetch(path, options);
    const body = await response.json();
    if (!response.ok) {
      const error = new Error(body.error || "读取失败");
      error.status = response.status;
      throw error;
    }
    return body;
  }

  const post = (path, data, keepalive = false) => api(path, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data), keepalive,
  });

  function sync(text, state = "") {
    $("sync").dataset.state = state;
    $("sync-text").textContent = text;
  }

  function status(message, force = false) {
    if (force) feedbackUntil = performance.now() + 5600;
    if (force || performance.now() >= feedbackUntil) $("status").textContent = message;
  }

  function focus() {
    const item = model.seen.find(layer => layer.key === model.selected);
    const clip = timelineEditor.selected();
    return {mode: model.view.mode, sourceVersion: model.view.revision || null, nativeVersion: model.info?.version || null,
      nativeEditRevision: model.info?.editRevision ?? null,
      clip: model.view.clip ? {id: model.view.clip.id, name: model.view.clip.name, path: model.view.clip.path} : null,
      frame: model.pts || isTimeline() ? model.frame : null, frameBase: 0, fps: model.fps || null,
      variableFrameRate: model.variable || false,
      time: round(model.time, 6), projectTime: isTimeline() ? round(model.time, 6) :
        (model.view.clip.start == null ? null : round(model.view.clip.start + model.time, 6)),
      shot: model.info?.shot || null, selected: item ? targetOf(item) : null,
      selectedTimelineClip: clip?.id || null, showingOriginal: model.comparison};
  }

  function targetOf(item) {
    const {matrix, outsideDraw, ...target} = item;
    return target;
  }

  function fileAction(task) {
    return Promise.resolve().then(task).catch(error => status(error.message, true));
  }

  function rememberFocus() {
    clearTimeout(focusTimer);
    if (!model.ready || playing() || seeking() || model.drag) return;
    const id = model.project.id;
    const generation = model.generation;
    const value = focus();
    const stamp = id + JSON.stringify(value);
    if (lastFocusKey === stamp) return;
    focusTimer = setTimeout(() => {
      if (model.generation !== generation) return;
      lastFocusKey = stamp;
      post(rest("focus", id), {focus: value}, true).catch(error => {
        lastFocusKey = "";
        sync("同步中断", "error");
        status(error.message, true);
      });
    }, 230);
  }

  function stageHint(message) {
    $("stage-hint").textContent = message || "";
    $("stage-hint").hidden = !message;
  }

  function currentVersionText() {
    if (!model.view) return "";
    if (isTimeline()) return model.project.composition ? "素材时间线" : "原生渲染器";
    return model.view.clip.name;
  }

  function projectTime() {
    if (!model.ready) return null;
    if (isTimeline()) return model.time;
    return model.view.clip.start == null ? null : model.view.clip.start + model.time;
  }

  function dateOf(timestamp) {
    return new Intl.DateTimeFormat("zh-CN", {month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit"})
      .format(new Date(timestamp * 1000));
  }

  function renderVersions() {
    if (!model.library) return;
    const tag = JSON.stringify([model.project.id, model.library, model.view?.mode, model.view?.clip?.id, model.late?.key]);
    if (tag === versionsTag) return;
    versionsTag = tag;
    const list = $("version-list");
    list.replaceChildren();
    function add(name, meta, pressed, arrived, click) {
      const button = document.createElement("button");
      button.className = "version-choice";
      button.classList.toggle("is-new", Boolean(arrived));
      button.type = "button";
      button.setAttribute("aria-pressed", String(pressed));
      const label = document.createElement("strong");
      label.textContent = name;
      const small = document.createElement("small");
      small.textContent = meta;
      button.title = name + "\n" + meta;
      button.append(label, small);
      button.addEventListener("click", () => fileAction(click));
      list.append(button);
    }
    if (model.library.source) {
      add(model.project.composition ? "素材时间线" : "原生渲染器",
        (model.late?.key === "timeline" ? "有更新 · " : "可编辑 · ") + model.library.source.slice(0, 8),
        isTimeline(), model.late?.key === "timeline", () =>
          openView({mode: "timeline", revision: model.library.source}, {projectTime: projectTime()}));
    }
    for (const clip of model.library.clips) {
      const chosen = model.view?.clip?.id === clip.id;
      const arrived = model.late?.key === clip.id;
      const meta = (arrived ? "新版本 · " : "") + dateOf(clip.modified) +
        (clip.start == null ? "" : " · 从 " + timecode(clip.start));
      add(clip.name, meta, chosen, arrived, () => {
        if (!chosen) {
          $("follow").checked = false;
          localStorage.setItem("mvFollow", "false");
        }
        return openView({mode: "video", clip}, {projectTime: projectTime()});
      });
    }
    const watchCount = model.library.watch.length;
    $("folder-count").textContent = watchCount ? "监看 " + watchCount + " 个文件夹" : "";
  }

  async function readProjects(preferred) {
    model.projects = await api("/api/projects");
    $("project").replaceChildren(...model.projects.map(item => new Option(item.name, item.id)));
    const saved = preferred || localStorage.getItem("mvProject") || "hydrogen";
    const initial = model.projects.find(item => item.id === saved) || model.projects[0];
    if (initial) {
      $("empty-welcome").hidden = true;
      await openProject(initial);
    } else {
      stageHint("");
      $("empty-welcome").hidden = false;
      $("watch-folder").disabled = true;
      setCollaborationProject(null);
      sync("已连接");
      status("可直接导入视频或新建工程");
    }
  }

  async function openProject(project) {
    if (!project) return;
    $("empty-welcome").hidden = true;
    await flushEdits();
    clearTimeout(focusTimer);
    const token = ++model.generation;
    pause();
    model.ready = false;
    model.project = project;
    setCollaborationProject(project);
    model.library = null;
    model.localSource = null;
    model.late = null;
    $("project").value = project.id;
    localStorage.setItem("mvProject", project.id);
    stageHint("载入 " + project.name + "…");
    const [library, state] = await Promise.all([api(rest("library")), api(rest("state"))]);
    if (model.generation !== token) return;
    model.library = library;
    model.edits = state.edits;
    model.audio = state.audio;
    $("watch-folder").disabled = false;
    $("sound-settings").disabled = false;
    audioButton();
    const last = state.focus;
    const clip = library.clips.find(item => last?.clip?.id === item.id);
    const initial = clip ? {mode: "video", clip} : library.source ?
      {mode: "timeline", revision: library.source} : library.clips[0] ? {mode: "video", clip: library.clips[0]} : null;
    if (initial) await openView(initial, {time: last?.mode === initial.mode ? last.time : undefined, selected: last?.selected?.key});
    else {
      model.view = null;
      stopSurfaces();
      stageHint("等待新的视频文件…");
      refreshTimelineEditor();
    }
    renderVersions();
  }

  function waitFor(element, event, timeout, check = () => true) {
    return new Promise((resolve, reject) => {
      function clear() {
        clearTimeout(timer);
        element.removeEventListener(event, complete);
        element.removeEventListener("error", fail);
      }
      function complete() {
        if (!check()) return;
        clear();
        resolve();
      }
      function fail() {
        clear();
        reject(new Error("无法载入画面。请检查文件或浏览器支持的编码。"));
      }
      const timer = setTimeout(fail, timeout);
      element.addEventListener(event, complete);
      element.addEventListener("error", fail, {once: true});
    });
  }

  function timeout(value, maximum) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("素材载入超时。可刷新版本后再试。")), maximum);
      Promise.resolve(value).then(resolve, reject).finally(() => clearTimeout(timer));
    });
  }

  function firstVideoTime() {
    return new Promise(resolve => {
      let callback;
      let timer;
      function finish(time) {
        clearTimeout(timer);
        if (callback != null) video.cancelVideoFrameCallback(callback);
        resolve(Math.max(0, time));
      }
      timer = setTimeout(() => finish(video.readyState >= 2 ? video.currentTime : 0), 2200);
      if (video.requestVideoFrameCallback) {
        callback = video.requestVideoFrameCallback((_now, metadata) => finish(metadata.mediaTime));
      } else {
        video.addEventListener("loadeddata", () => finish(video.currentTime), {once: true});
      }
    });
  }

  function stopSurfaces() {
    video.pause();
    alternateAudio.pause();
    if (alternateAudio.hasAttribute("src")) {
      alternateAudio.removeAttribute("src");
      alternateAudio.load();
    }
    video.hidden = true;
    inspection.hidden = true;
    if (video.hasAttribute("src")) {
      video.removeAttribute("src");
      video.load();
    }
    iframe.hidden = true;
    iframe.removeAttribute("src");
  }

  async function openView(view, restore = {}) {
    await flushEdits();
    const token = ++model.generation;
    const keep = () => model.generation === token;
    clearTimeout(focusTimer);
    pause();
    stopSurfaces();
    model.view = view;
    model.scope = view.clip?.id || "timeline";
    model.ready = false;
    model.bridge = null;
    model.info = null;
    model.didIndex = false;
    model.range = [null, null];
    model.selected = restore.selected || null;
    model.seen = [];
    model.pts = null;
    model.deferredIndex = null;
    model.videoOrigin = 0;
    model.videoDuration = 0;
    model.variable = false;
    model.count = 0;
    model.time = 0;
    model.frame = 0;
    model.fps = null;
    heldFrame = targetFrame = seekingFrame = null;
    model.late = model.late?.key === (view.clip?.id || "timeline") ? null : model.late;
    renderVersions();
    renderLayers(true);
    updateControls();
    refreshTimelineEditor();
    stageHint("正在载入画面…");
    $("view-name").textContent = currentVersionText();
    $("view-meta").textContent = "";
    try {
      if (isTimeline()) {
        const base = model.project.composition ? "/composition.html?project=" + model.project.id :
          "/source/" + model.project.id + "/" + encodeURIComponent(model.project.renderer) + "/" + encodeURIComponent("MV渲染器.html") + "?review=1";
        const url = base + "&rev=" + view.revision;
        const loaded = waitFor(iframe, "load", 30000, () => {
          const location = iframe.contentWindow?.location;
          return location?.search.includes("rev=" + view.revision);
        });
        iframe.src = url;
        iframe.hidden = false;
        await loaded;
        if (!keep()) return;
        if (!iframe.contentWindow.MVready) throw new Error("此工程的渲染器入口加载失败。");
        await timeout(iframe.contentWindow.MVready, 55000);
        if (!keep()) return;
        model.bridge = iframe.contentWindow.MVReview;
        model.info = model.bridge.info();
        model.startFps = model.info.fps || model.project.fps;
        model.fps = model.startFps;
        model.first = -model.info.pre;
        model.end = model.info.end;
        model.width = model.info.width;
        model.height = model.info.height;
        setTimeGrid();
        await loadPictures(keep);
        if (!keep()) return;
        await model.bridge.setPatches(editMap(), !model.comparison, model.project.id, keep);
        if (!keep()) return;
      } else {
        const loaded = waitFor(video, "loadedmetadata", 17000);
        const origin = firstVideoTime();
        video.src = "/media/" + model.project.id + "/" + view.clip.id;
        video.muted = model.audio.mode !== "auto";
        if (model.audio.mode === "file") {
          alternateAudio.preload = "auto";
          alternateAudio.src = "/sound/" + model.project.id;
        }
        video.hidden = false;
        await loaded;
        if (!keep()) return;
        model.videoOrigin = await origin;
        if (!keep()) return;
        model.first = 0;
        model.videoDuration = video.duration;
        model.end = Math.max(0.001, model.videoDuration - model.videoOrigin);
        model.width = video.videoWidth;
        model.height = video.videoHeight;
        setTimeGrid();
        await loadPictures(keep);
        if (!keep()) return;
        api(rest("index/" + view.clip.id)).then(index => {
          if (!keep()) return;
          if (seeking()) {
            model.deferredIndex = index;
            return;
          }
          setIndex(index);
          rememberFocus();
        }).catch(error => {
          if (!keep()) return;
          model.didIndex = true;
          status(error.message, true);
          updateControls();
        });
      }
      surface.style.setProperty("--aspect", model.width / model.height);
      overlay.width = model.width;
      overlay.height = model.height;
      model.ready = true;
      const absolute = restore.projectTime;
      const relative = restore.time ?? (absolute == null ? model.first : isTimeline() ? absolute :
        view.clip.start == null ? 0 : absolute - view.clip.start);
      await seekTo(relative);
      if (!keep()) return;
      stageHint("");
      updateControls();
      renderLayers(true);
      sync("改动自动同步");
      rememberFocus();
      refreshTimelineEditor();
    } catch (error) {
      if (!keep()) return;
      stageHint(error.message);
      updateControls();
      status(error.message, true);
    }
  }

  function setIndex(index) {
    const base = index.pts[0];
    const scale = index.timebase[0] / index.timebase[1];
    model.pts = index.pts.map(value => (value - base) * scale);
    model.fps = index.fps;
    model.variable = index.variable;
    model.indexEnd = index.end - base * scale;
    model.end = Math.max(model.end, model.indexEnd);
    model.didIndex = true;
    if (!playing()) {
      heldFrame = frameAt(model.time);
      model.time = frameTime(heldFrame);
    }
    updateControls();
  }

  async function refreshLibrary(manual = false) {
    const project = model.project;
    if (!project || !model.library) return;
    const next = await api(rest("library", project.id));
    if (model.project !== project) return;
    const before = model.library;
    if (model.localSource) {
      if (next.source === model.localSource) {
        model.localSource = null;
      } else if (next.source === model.localSourcePrevious && performance.now() < model.localSourceUntil) {
        next.source = model.localSource;
      } else {
        model.localSource = null;
      }
    }
    model.library = next;
    const novel = next.clips.find(clip => !before.clips.some(previous => previous.id === clip.id));
    if (novel) {
      model.late = {key: novel.id, view: {mode: "video", clip: novel}};
      status("新版本已到达 · " + novel.name, true);
    } else if (before.source && next.source && before.source !== next.source && next.source !== model.view?.revision) {
      model.late = {key: "timeline", view: {mode: "timeline", revision: next.source}};
      status("素材时间线已更新", true);
    }
    renderVersions();
    const busy = model.drag || pending.size || seeking() || timelineEditor.busy() ||
      $("editor-timeline").contains(document.activeElement) && document.activeElement.matches("input,select") ||
      $("edit-panel").contains(document.activeElement) ||
      document.querySelector("dialog[open]");
    if (model.late && $("follow").checked && !busy && (model.ready || !model.view)) {
      const view = model.late.view;
      await openView(view, {projectTime: projectTime(), selected: model.selected});
    } else if (manual && isTimeline() && !model.ready && next.source && !busy) {
      await openView({mode: "timeline", revision: next.source});
    }
  }

  function setTimeGrid() {
    if (isTimeline()) model.count = Math.max(1, Math.ceil((model.end - model.first) * model.fps - 1e-7));
    else model.count = Math.max(1, Math.ceil(model.end * 1000));
  }

  function refreshTimelineEditor() {
    return timelineEditor.setView({project: model.project, mode: model.view?.mode, source: model.view?.revision,
      clip: model.view?.clip, ready: model.ready, time: model.time, end: model.end, fps: model.fps,
      width: model.width, height: model.height, range: model.range}).catch(error => status(error.message, true));
  }

  async function applyTimeline(result) {
    if (!model.project?.composition || !isTimeline()) return;
    pause();
    const generation = model.generation;
    if (result.edits) model.edits.timeline = result.edits;
    await model.bridge.updateTimeline(result.manifest);
    if (model.generation !== generation) return;
    model.info = model.bridge.info();
    model.end = model.info.end;
    model.fps = model.info.fps;
    model.time = model.info.time;
    heldFrame = null;
    if (result.sourceVersion) {
      model.localSourcePrevious = model.localSourcePrevious && model.localSource ? model.localSourcePrevious : model.library.source;
      model.localSource = result.sourceVersion;
      model.localSourceUntil = performance.now() + 6500;
      model.view.revision = result.sourceVersion;
      model.library.source = result.sourceVersion;
    }
    const keep = () => model.generation === generation;
    await loadPictures(keep);
    if (!keep()) return;
    await model.bridge.setPatches(editMap(), !model.comparison, model.project.id, keep);
    if (!keep()) return;
    setTimeGrid();
    updateControls();
    renderVersions();
    renderLayers(true);
    rememberFocus();
    await refreshTimelineEditor();
  }

  function frameAt(t) {
    if (!model.pts) {
      const offset = t - model.first;
      return lower(Math.floor(offset * (model.fps || 1000) + 1e-6), 0, model.count - 1);
    }
    const pts = model.pts;
    let low = 0, high = pts.length;
    while (low < high) {
      const mid = (low + high) >> 1;
      if (pts[mid] <= t + 0.000015) low = mid + 1;
      else high = mid;
    }
    return Math.max(0, low - 1);
  }

  function frameTime(frame) {
    return model.pts ? model.pts[frame] : model.first + frame / (model.fps || 1000);
  }

  function playing() {
    return isTimeline() ? Boolean(model.bridge?.playback().playing) : !video.paused && !video.ended;
  }

  function pause() {
    if (model.bridge && isTimeline()) model.bridge.pause();
    video.pause();
    alternateAudio.pause();
    if (model.ready) renderPlayback();
  }

  async function seekTo(time) {
    if (!model.ready) return;
    const frame = frameAt(lower(time, model.first, model.end));
    await seekFrame(frame);
  }

  function seekFrame(frame) {
    if (!model.ready) return Promise.resolve();
    pause();
    targetFrame = lower(frame, 0, (model.pts?.length || model.count) - 1);
    const token = model.generation;
    if (seeking()) return seekTask;
    seekGeneration = token;
    seekTask = runSeek(token);
    return seekTask;
  }

  async function runSeek(token) {
    try {
      while (targetFrame != null && token === model.generation) {
        const requested = targetFrame;
        targetFrame = null;
        seekingFrame = requested;
        const time = frameTime(requested);
        if (isTimeline()) {
          await model.bridge.seek(time);
        } else {
          seekAlternateAudio(time);
          await seekVideo(time, requested, token);
        }
        if (token === model.generation) {
          heldFrame = requested;
          model.time = time;
          renderPlayback();
        }
      }
    } catch (error) {
      if (token === model.generation) status(error.message, true);
    } finally {
      if (seekGeneration === token) {
        seekGeneration = null;
        seekingFrame = null;
      }
      if (token === model.generation) {
        if (model.deferredIndex) {
          const index = model.deferredIndex;
          model.deferredIndex = null;
          setIndex(index);
        }
        rememberFocus();
      }
    }
  }

  async function seekVideo(time, frame, token) {
    // Seek inside the display interval. Some fragmented files have frames beyond the browser's advertised duration.
    const start = model.videoOrigin + time;
    const end = model.pts ? model.videoOrigin + (model.pts[frame + 1] ?? model.indexEnd) : start;
    if (model.pts && model.videoDuration - start <= 0.0001) {
      const image = await CanvasLayers.loadImage(rest("frame/" + model.view.clip.id + "/" + frame));
      if (token !== model.generation) return;
      inspection.width = model.width;
      inspection.height = model.height;
      inspection.getContext("2d").drawImage(image, 0, 0, model.width, model.height);
      inspection.hidden = false;
      return;
    }
    const sample = Math.min(model.videoDuration - 0.00001, (start + end) * 0.5);
    if (Math.abs(video.currentTime - sample) > 0.00001 || video.seeking) {
      const arrived = waitFor(video, "seeked", 8500);
      video.currentTime = sample;
      await arrived;
    }
    if (token === model.generation) inspection.hidden = true;
  }

  function step(by) {
    if (!model.ready || (!isTimeline() && !model.pts)) return;
    const location = playing() ? (isTimeline() ? model.bridge.playback().time : video.currentTime - model.videoOrigin) : model.time;
    const value = playing() ? frameAt(location) : targetFrame ?? seekingFrame ?? heldFrame ?? frameAt(location);
    return seekFrame(value + by);
  }

  async function togglePlay() {
    if (!model.ready) return;
    const requested = ++playRequest;
    if (playing()) {
      pause();
      rememberFocus();
      return;
    }
    const generation = model.generation;
    const current = () => requested === playRequest && generation === model.generation && model.ready;
    while (seeking() && current()) await seekTask;
    if (!current()) return;
    const [begin, end] = model.range;
    if ($("loop").checked && begin != null && end != null && (model.time < begin || model.time >= end)) await seekTo(begin);
    if (!current()) return;
    if (isTimeline()) model.bridge.play();
    else {
      if (video.ended || !inspection.hidden) await seekFrame(0);
      if (!current()) return;
      if (seekAlternateAudio(model.time) && alternateAudio.seeking) {
        await waitFor(alternateAudio, "seeked", 6000, () => !alternateAudio.seeking);
      }
      if (!current() || seeking()) return;
      heldFrame = null;
      await video.play();
      if (current()) alignAlternateAudio();
    }
    if (!current()) return;
    heldFrame = null;
    renderPlayback();
  }

  function updateControls() {
    const ready = model.ready;
    const indexed = isTimeline() || Boolean(model.pts);
    for (const id of ["play", "seek", "jump", "handoff", "in-point", "out-point", "add-text", "add-image", "compare"]) $(id).disabled = !ready;
    $("previous").disabled = $("next").disabled = !ready || !indexed;
    $("seek").max = Math.max(1, (model.pts?.length || model.count) - 1);
    $("duration").textContent = timecode(model.end);
    const fps = $("fps");
    fps.querySelector("option[data-temporary]")?.remove();
    const fixed = isTimeline() && model.project?.composition;
    fps.disabled = !ready || !isTimeline() || fixed;
    if (model.fps) {
      if (model.variable || ![...fps.options].some(item => Number(item.value) === model.fps)) {
        const option = new Option(model.variable ? "VFR" : String(model.fps), String(model.fps));
        option.dataset.temporary = "1";
        fps.add(option);
      }
      fps.value = String(model.fps);
    } else {
      const option = new Option("—", "");
      option.dataset.temporary = "1";
      fps.add(option);
      fps.value = "";
    }
    if (ready) {
      $("view-meta").textContent = isTimeline() ? (model.info.version || model.view.revision.slice(0, 8)) :
        model.width + " × " + model.height + (model.pts ? (model.variable ? " · 可变帧率" : " · " + model.fps + " fps") : "");
      renderPlayback();
    }
  }

  function paintOverlays() {
    context.clearRect(0, 0, overlay.width, overlay.height);
    if (model.comparison) return;
    for (const [key, patch] of Object.entries(editMap())) {
      if (!key.startsWith("overlay:") || patch.hidden || model.time < patch.start || model.time >= patch.end) continue;
      if (patch.target.kind === "overlay-text") {
        CanvasLayers.text(context, patch.text || "", patch.x, patch.y, patch.size * (patch.scale ?? 1));
      } else if (patch.replacement) {
        CanvasLayers.image(context, pictures.get(patch.replacement.id), patch.x, patch.y,
          patch.width * (patch.scale ?? 1), patch.height * (patch.scale ?? 1));
      }
    }
  }

  function renderPlayback() {
    if (!model.ready) return;
    const running = playing();
    const indexed = Boolean(model.pts) || isTimeline();
    model.frame = heldFrame ?? frameAt(model.time);
    $("timecode").textContent = timecode(model.time);
    $("framecode").textContent = indexed ? "F " + String(model.frame).padStart(6, "0") : model.didIndex ? "帧索引不可用" : "建立帧索引…";
    $("seek").value = model.frame;
    $("play").textContent = running ? "❚❚" : "▶";
    $("play").setAttribute("aria-label", running ? "暂停" : "播放");
    const aligned = projectTime();
    const description = isTimeline() ? model.info?.shot || "" :
      aligned == null ? model.view.clip.note || "视频片段" : "项目时间 " + timecode(aligned);
    $("shot").textContent = description;
    $("shot").title = description;
    const [begin, end] = model.range;
    $("range").textContent = begin != null || end != null ? (begin == null ? "—" : timecode(begin)) +
      " → " + (end == null ? "—" : timecode(end)) : "";
    timelineEditor.showTime(model.time);
    paintOverlays();
    renderLayers();
    if (isTimeline()) status(model.info?.status || "时间线已就绪");
    else status("视频片段 · 编辑为预览叠加层");
  }

  function tick(now) {
    requestAnimationFrame(tick);
    if (!model.ready || seeking() || now - lastTick < 65) return;
    lastTick = now;
    if (isTimeline()) {
      model.info = model.bridge.info();
      if (heldFrame == null) model.time = model.info.time;
    } else if (heldFrame == null) {
      model.time = Math.max(0, video.currentTime - model.videoOrigin);
      if (playing()) alignAlternateAudio();
    }
    const [begin, end] = model.range;
    if (playing() && $("loop").checked && begin != null && end != null && model.time >= end) {
      seekTo(begin).then(togglePlay);
      return;
    }
    renderPlayback();
  }

  function audioButton() {
    $("sound-settings").textContent = model.audio.mode === "mute" ? "音频 · 静音" :
      model.audio.mode === "file" ? "音频 · 已替换" : "音频 · 自动";
    $("sound-settings").title = model.audio.mode === "file"
      ? "本地文件替换工程音轨：" + model.audio.path : "选择工程音频来源";
    const restore = $("restore-timeline-audio");
    if (restore) restore.hidden = !model.project?.composition || model.audio.mode === "auto";
  }

  async function chooseAudio(mode, path = "") {
    const project = model.project;
    const old = model.audio;
    const next = await post(rest("audio", project.id), {mode, path});
    if (model.project !== project) return;
    model.audio = next;
    audioButton();
    if (model.view && (old.mode !== next.mode || old.path !== next.path)) {
      await openView(model.view, {time: model.time, selected: model.selected});
    }
    status(next.mode === "auto" ? "正在使用工程音轨。" : "已应用音频设置。", true);
  }

  function alternateAudioTime(videoTime) {
    if (model.audio.mode !== "file" || !alternateAudio.hasAttribute("src")) return null;
    const time = videoTime + (model.view?.clip?.start ?? 0);
    return time >= 0 && (!Number.isFinite(alternateAudio.duration) || time < alternateAudio.duration) ? time : null;
  }

  function seekAlternateAudio(videoTime) {
    const time = alternateAudioTime(videoTime);
    if (time == null) return false;
    alternateAudio.pause();
    if (Math.abs(alternateAudio.currentTime - time) > 0.0005) alternateAudio.currentTime = time;
    return true;
  }

  function alignAlternateAudio() {
    const time = alternateAudioTime(video.currentTime - model.videoOrigin);
    if (time == null) {
      alternateAudio.pause();
      return;
    }
    if (!Number.isFinite(alternateAudio.duration) || alternateAudio.seeking) return;
    if (Math.abs(alternateAudio.currentTime - time) > 0.23) {
      alternateAudio.currentTime = time;
      return;
    }
    if (alternateAudio.paused && !model.audioStarting) {
      model.audioStarting = true;
      const generation = model.generation;
      alternateAudio.play().catch(error => {
        if (error.name !== "AbortError" && generation === model.generation) status("本地音频播放失败：" + error.message, true);
      })
        .finally(() => { model.audioStarting = false; });
    }
  }

  function overlayLayers() {
    const layers = [];
    for (const [key, patch] of Object.entries(editMap())) {
      if (!key.startsWith("overlay:")) continue;
      if (key !== model.selected && (model.time < patch.start || model.time >= patch.end)) continue;
      layers.push({...patch.target, key, start: patch.start, end: patch.end,
        x: patch.x, y: patch.y, matrix: {a: 1, b: 0, c: 0, d: 1}});
    }
    return layers;
  }

  function itemName(item) {
    const patch = editMap()[item.key];
    if (item.kind === "image" || item.kind === "overlay-image" || item.kind === "video") {
      return patch?.replacement?.name || item.name || item.original || "图片";
    }
    return patch?.text ?? (item.name || item.original) ?? "字幕";
  }

  function renderLayers(force = false) {
    const layers = model.ready ? [...overlayLayers(), ...(model.info?.layers || [])] : [];
    model.seen = layers;
    const key = model.selected;
    const chosen = layers.find(item => item.key === key);
    const map = editMap();
    const tag = JSON.stringify([model.scope, key,
      layers.map(layer => [layer.key, itemName(layer), Boolean(map[layer.key]), !!layer.outsideDraw, !!map[layer.key]?.hidden]),
      model.info?.unmapped, model.comparison]);
    if (tag === layersTag && !force) return;
    layersTag = tag;
    $("layer-count").textContent = layers.length;
    $("layer-empty").hidden = layers.length > 0;
    const list = $("layer-list");
    list.replaceChildren();
    for (const item of layers) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "layer-choice";
      button.setAttribute("aria-pressed", String(item.key === key));
      const kind = document.createElement("span");
      kind.className = "layer-kind";
      kind.textContent = kindNames[item.kind];
      const label = document.createElement("span");
      label.className = "layer-label";
      label.textContent = itemName(item).replaceAll("\n", " ");
      button.title = label.textContent + (item.outsideDraw ? " · 本帧未绘制" : "");
      button.append(kind, label);
      if (map[item.key] || item.outsideDraw) {
        const marked = document.createElement("span");
        marked.className = "layer-change";
        marked.textContent = map[item.key]?.hidden ? "隐藏" : item.outsideDraw ? "未绘制" : "已改";
        button.append(marked);
      }
      button.addEventListener("click", () => {
        pause();
        model.selected = item.key;
        renderLayers(true);
        rememberFocus();
      });
      list.append(button);
    }
    $("edit-panel").hidden = !chosen;
    $("unmapped").hidden = !model.info?.unmapped;
    if (model.info?.unmapped) $("unmapped").textContent = model.info.unmapped + " 项改动等待匹配新版图层";
    const movable = Boolean(chosen?.matrix && !model.comparison);
    surface.classList.toggle("drag-enabled", movable);
    $("drag-hint").hidden = !movable;
    if (!chosen) return;
    const patch = map[key] || {};
    const picture = chosen.kind === "image" || chosen.kind === "overlay-image";
    const text = chosen.kind === "text" || chosen.kind === "lyric" || chosen.kind === "overlay-text";
    const absolute = key.startsWith("overlay:");
    $("target-title").textContent = itemName(chosen);
    $("reset").textContent = absolute ? "移除" : "还原";
    $("reset").disabled = !map[key];
    $("text-row").hidden = !text;
    $("image-row").hidden = !picture;
    $("scale-row").hidden = chosen.kind === "lyric";
    $("trim-row").hidden = !absolute;
    $("x-label").textContent = $("y-label").textContent = absolute ? "坐标 px" : "位移 px";
    $("replacement-name").textContent = patch.replacement?.name || chosen.sourceAsset || "";
    fill("text-value", patch.text ?? chosen.original ?? "");
    fill("position-x", absolute ? patch.x : patch.dx ?? 0);
    fill("position-y", absolute ? patch.y : patch.dy ?? 0);
    fill("scale", patch.scale ?? 1);
    fill("start", patch.start);
    fill("end", patch.end);
    $("layer-hidden").checked = patch.hidden || false;
  }

  function fill(id, value) {
    if (document.activeElement !== $(id)) $(id).value = value ?? "";
  }

  function selected() {
    return model.seen.find(layer => layer.key === model.selected);
  }

  async function loadPictures(keep = () => true) {
    const ids = new Set(Object.values(editMap()).map(item => item.replacement?.id).filter(Boolean));
    await Promise.all([...ids].map(async id => {
      if (pictures.has(id)) return;
      try {
        const asset = await CanvasLayers.loadImage(fileUrl(id));
        if (keep()) pictures.set(id, asset);
      } catch (error) {
        if (keep()) status("部分替换图片无法载入。", true);
      }
    }));
  }

  function refreshPatches() {
    model.bridge?.updatePatches(editMap(), !model.comparison);
    if (model.bridge) model.info = model.bridge.info();
    paintOverlays();
    renderLayers(true);
  }

  function queueEdit(item, fields, save = true) {
    const map = editMap();
    const previous = map[item.key];
    const target = previous?.target || targetOf(item);
    if (fields === null) delete map[item.key];
    else map[item.key] = {...previous, ...fields, target};
    refreshPatches();
    if (!save) return;
    clearTimeout(focusTimer);
    const id = model.project.id;
    const key = JSON.stringify([id, model.scope, item.key]);
    const before = pending.get(key);
    pending.set(key, {id, body: {scope: model.scope, key: item.key, target, focus: focus(),
      fields: fields === null ? null : {...before?.body.fields, ...fields}}});
    sync("保存改动中", "busy");
    clearTimeout(editTimer);
    editTimer = setTimeout(() => flushEdits().catch(error => status(error.message, true)), 250);
  }

  async function flushEdits() {
    clearTimeout(editTimer);
    if (pending.size) {
      const batch = [...pending.entries()];
      pending.clear();
      edition = edition.catch(() => {}).then(async () => {
        const failed = [];
        for (const [key, action] of batch) {
          try {
            await post(rest("edit", action.id), action.body, true);
          } catch (error) {
            failed.push(error);
            if (!pending.has(key)) pending.set(key, action);
          }
        }
        if (failed.length) {
          sync("改动待重试", "error");
          throw failed[0];
        }
        if (!pending.size) sync("改动已同步");
      });
    }
    return edition;
  }

  function numericEdit(input, attribute) {
    const item = selected();
    const value = $(input).valueAsNumber;
    if (!item || !Number.isFinite(value)) return;
    const isOverlay = item.key.startsWith("overlay:");
    if (attribute === "x" || attribute === "y") {
      queueEdit(item, {[isOverlay ? attribute : "d" + attribute]: lower(value, -32768, 32768)});
      return;
    }
    if (attribute === "scale") queueEdit(item, {scale: lower(value, 0.05, 12)});
    if (attribute === "start" || attribute === "end") {
      const patch = editMap()[item.key];
      const mark = lower(value, model.first, model.end);
      if ((attribute === "start" && mark >= patch.end) || (attribute === "end" && mark <= patch.start)) {
        $(input).value = patch[attribute];
        status("结束时间应晚于开始时间。", true);
        return;
      }
      queueEdit(item, {[attribute]: mark});
    }
  }

  async function upload(file) {
    if (file.size > 32 * 1024 * 1024) throw new Error("替换图片最多 32 MB。");
    const generation = model.generation;
    const result = await api(rest("upload") + "?name=" + encodeURIComponent(file.name), {method: "POST", body: file});
    const asset = await CanvasLayers.loadImage(fileUrl(result.id));
    if (generation !== model.generation) throw new Error("工程已切换，请重新选择图片。");
    pictures.set(result.id, asset);
    return result;
  }

  async function replaceImage(file) {
    if (!file) return;
    const item = selected();
    if (!item) return;
    const picture = await upload(file);
    if (model.bridge) {
      const next = {...editMap(), [item.key]: {...editMap()[item.key], replacement: picture}};
      await model.bridge.setPatches(next, !model.comparison, model.project.id);
    }
    queueEdit(item, {replacement: picture});
  }

  function addOverlay(picture = null) {
    if (!model.ready) return;
    pause();
    if (model.comparison) {
      $("compare").checked = false;
      model.comparison = false;
    }
    const key = "overlay:" + crypto.randomUUID();
    const item = {key, kind: picture ? "overlay-image" : "overlay-text",
      original: picture ? picture.name : "新字幕"};
    const start = round(model.time);
    const end = Math.min(model.end, start + 3);
    const patch = {start, end, x: Math.round(model.width / 2), scale: 1};
    if (picture) {
      const asset = pictures.get(picture.id);
      const height = Math.min(model.height * .42, model.width * .55 * asset.naturalHeight / asset.naturalWidth);
      Object.assign(patch, {y: Math.round(model.height / 2), height: Math.round(height),
        width: Math.max(1, Math.round(height * asset.naturalWidth / asset.naturalHeight)), replacement: picture});
    } else {
      Object.assign(patch, {y: Math.round(model.height * .85), size: Math.round(Math.min(model.width, model.height) * .052), text: "新字幕"});
    }
    model.selected = key;
    queueEdit(item, patch);
    if (!picture) {
      $("text-value").focus();
      $("text-value").select();
    }
  }

  function dragStart(event) {
    const item = selected();
    if (!model.ready || !item?.matrix || model.comparison || event.button !== 0) return;
    pause();
    const patch = editMap()[item.key];
    const absolute = item.key.startsWith("overlay:");
    const x = absolute ? "x" : "dx", y = absolute ? "y" : "dy";
    const rect = overlay.getBoundingClientRect();
    model.drag = {item, id: event.pointerId, mx: event.clientX, my: event.clientY, x, y,
      startX: patch?.[x] ?? 0, startY: patch?.[y] ?? 0, scaleX: overlay.width / rect.width,
      scaleY: overlay.height / rect.height, original: patch, changed: null};
    overlay.setPointerCapture(event.pointerId);
    event.preventDefault();
  }

  function dragMove(event) {
    const drag = model.drag;
    if (!drag || drag.id !== event.pointerId) return;
    const {a, b, c, d} = drag.item.matrix;
    const determinant = a * d - b * c;
    if (Math.abs(determinant) < 0.000001) return;
    const dx = (event.clientX - drag.mx) * drag.scaleX;
    const dy = (event.clientY - drag.my) * drag.scaleY;
    drag.changed = {[drag.x]: lower(Math.round(drag.startX + (d * dx - c * dy) / determinant), -32768, 32768),
      [drag.y]: lower(Math.round(drag.startY + (a * dy - b * dx) / determinant), -32768, 32768)};
    if (drag.changed[drag.x] !== drag.startX || drag.changed[drag.y] !== drag.startY || editMap()[drag.item.key]) {
      queueEdit(drag.item, drag.changed, false);
    }
  }

  function dragEnd(event, cancelled = false) {
    const drag = model.drag;
    if (!drag || drag.id !== event.pointerId) return;
    model.drag = null;
    if (!cancelled && drag.changed && (drag.changed[drag.x] !== drag.startX || drag.changed[drag.y] !== drag.startY)) {
      queueEdit(drag.item, drag.changed);
    } else {
      if (drag.original) editMap()[drag.item.key] = drag.original;
      else delete editMap()[drag.item.key];
      refreshPatches();
    }
  }

  function frameImage() {
    const output = document.createElement("canvas");
    const ratio = Math.min(1, 1400 / Math.max(model.width, model.height));
    output.width = Math.round(model.width * ratio);
    output.height = Math.round(model.height * ratio);
    const image = output.getContext("2d");
    const original = isTimeline() ? iframe.contentDocument.querySelector("#out") : inspection.hidden ? video : inspection;
    image.drawImage(original, 0, 0, output.width, output.height);
    image.drawImage(overlay, 0, 0, output.width, output.height);
    return output.toDataURL("image/jpeg", 0.84).split(",", 2)[1];
  }

  function bindForm(id, onSubmit) {
    const form = $(id + "-form");
    form.addEventListener("submit", async event => {
      event.preventDefault();
      const errorBox = $(id + "-error");
      errorBox.textContent = "";
      const button = form.querySelector('button[type="submit"]');
      button.disabled = true;
      try {
        await onSubmit();
      } catch (error) {
        errorBox.textContent = error.message;
      } finally {
        button.disabled = false;
      }
    });
  }

  function handoffPrompt(project, revision, note, progressWorkspace) {
    const command = ["-B", runtime.entry];
    if (runtime.dataDirectory) command.push("--data", runtime.dataDirectory);
    command.push("status", "--project", project);
    const lines = [
      revision == null
        ? "请用 mv-preview-review skill 查看工程 " + project + " 的共享进度并接手。"
        : "请用 mv-preview-review skill 读取工程 " + project + " 的交接（修订 " + revision + "），根据当前帧和已保存的改动继续。",
      "可直接读取这个 skill 文件。",
      runtime.skill,
      "请用本机 Python 执行以下参数（JSON 数组）读取当前状态。",
      JSON.stringify(command),
    ];
    if (progressWorkspace) {
      lines.push(
        "这个工程有共享进度。协作时请先读取当前任务、负责人和最新版本。",
        JSON.stringify(["-B", runtime.entry, "progress", "--workspace", progressWorkspace, "show"]),
      );
    }
    if (note) lines.push("本轮关注 " + note);
    return lines.join("\n");
  }

  function setCollaborationProject(project) {
    const button = $("collaboration");
    if (button) button.disabled = !project || !collaborationPanel;
    collaborationPanel?.setProject(project);
  }

  function openHandoff({note = "", workspace = null} = {}) {
    const withFrame = Boolean(model.ready && model.view);
    if (!model.project || (!withFrame && !workspace)) return;
    handoffContext = {id: model.project.id, withFrame, workspace};
    if (withFrame) pause();
    $("handoff-at").textContent = withFrame
      ? model.project.name + " · " + currentVersionText() + " · " + timecode(model.time)
      : model.project.name + " · 共享工程进度";
    $("copy-wrap").hidden = true;
    $("handoff-note").value = note;
    $("handoff-image").disabled = !withFrame;
    $("handoff-image").closest("label").hidden = !withFrame;
    $("handoff-form").querySelector('button[type="submit"]').textContent = withFrame ? "保存并复制交接" : "复制交接";
    $("handoff-dialog").showModal();
  }

  function bindButtons() {
    let importNameTouched = false;
    let createNameTouched = false;
    let folderInspectTimer;
    let folderInspectToken = 0;
    let folderInspectResult = null;

    function syncImportModeCards() {
      for (const card of document.querySelectorAll(".import-mode-card")) {
        const radio = card.querySelector('input[type="radio"]');
        card.classList.toggle("is-selected", Boolean(radio?.checked));
      }
    }

    function syncImportVideoName() {
      if (importNameTouched && $("import-video-name").value.trim()) return;
      const stem = fileStem($("import-video-path").value);
      if (stem) $("import-video-name").value = stem;
    }

    function openImportVideoDialog() {
      pause();
      $("import-video-form").reset();
      importNameTouched = false;
      $("import-video-error").textContent = "";
      syncImportModeCards();
      $("import-video-dialog").showModal();
      $("import-video-path").focus();
    }

    function syncCreateOptionsDisabled() {
      const usingTimeline = folderInspectResult?.state === "timeline" && $("use-detected-timeline").checked;
      $("asset-files").disabled = usingTimeline;
      $("aspect-select").disabled = usingTimeline;
      $("create-fps").disabled = usingTimeline;
      $("asset-files-field").classList.toggle("is-muted", usingTimeline);
      $("create-media-options").classList.toggle("is-muted", usingTimeline);
    }

    function renderFolderDetect(info) {
      folderInspectResult = info;
      const banner = $("folder-detect-banner");
      const toggleWrap = $("use-detected-timeline-wrap");
      if (!info || info.state === "empty") {
        banner.hidden = true;
        banner.dataset.state = "idle";
        toggleWrap.hidden = true;
        syncCreateOptionsDisabled();
        return;
      }
      banner.hidden = false;
      banner.dataset.state = info.state;
      if (info.state === "timeline") {
        $("folder-detect-title").textContent = "已识别工程时间线：" + info.timelineFile;
        $("folder-detect-meta").textContent = timecode(info.duration) + " · " + info.fps + " fps · " +
          info.width + "×" + info.height + " · " + info.summary + " — 将直接导入完整时间线";
        toggleWrap.hidden = false;
        if (info.suggestedName && (!createNameTouched || !$("create-name").value.trim())) {
          $("create-name").value = info.suggestedName;
        }
      } else if (info.state === "media") {
        $("folder-detect-title").textContent = "未检测到时间线 JSON";
        $("folder-detect-meta").textContent = info.summary ?
          "检测到 " + info.summary + " — 将按文件名顺序加载顶层图片/视频" :
          "当前文件夹顶层暂无图片或视频，可在下方手动填写素材路径";
        toggleWrap.hidden = true;
        if (info.suggestedName && (!createNameTouched || !$("create-name").value.trim())) {
          $("create-name").value = info.suggestedName;
        }
      } else {
        $("folder-detect-title").textContent = info.timelineFile ? "时间线校验未通过" : "无法识别文件夹";
        $("folder-detect-meta").textContent = info.error || "请检查路径是否正确。";
        toggleWrap.hidden = true;
      }
      syncCreateOptionsDisabled();
    }

    async function inspectCreateFolder() {
      clearTimeout(folderInspectTimer);
      const folder = stripPathQuotes($("asset-folder").value);
      const token = ++folderInspectToken;
      if (!folder) {
        renderFolderDetect(null);
        return;
      }
      try {
        const info = await post("/api/inspect-folder", {folder});
        if (token !== folderInspectToken) return;
        renderFolderDetect(info);
      } catch (_error) {
        if (token !== folderInspectToken) return;
        renderFolderDetect(null);
      }
    }

    function openCreateDialog() {
      pause();
      $("create-form").reset();
      $("create-error").textContent = "";
      $("use-detected-timeline").checked = true;
      createNameTouched = false;
      folderInspectToken++;
      renderFolderDetect(null);
      $("create-dialog").showModal();
      $("asset-folder").focus();
    }

    $("project").addEventListener("change", () => fileAction(() =>
      openProject(model.projects.find(item => item.id === $("project").value))));
    $("rescan").addEventListener("click", () => fileAction(() => refreshLibrary(true)));
    $("import-video").onclick = openImportVideoDialog;
    $("empty-import-video").onclick = openImportVideoDialog;
    $("empty-new-project").onclick = openCreateDialog;
    $("new-project").onclick = openCreateDialog;
    $("switch-to-import-video").onclick = () => {
      $("create-dialog").close();
      openImportVideoDialog();
    };
    $("import-video-path").addEventListener("input", () => {
      const raw = $("import-video-path").value;
      const cleaned = stripPathQuotes(raw);
      if (cleaned !== raw && /^["'].*["']$/.test(raw.trim())) $("import-video-path").value = cleaned;
      syncImportVideoName();
    });
    for (const eventName of ["change", "blur"]) {
      $("import-video-path").addEventListener(eventName, () => {
        $("import-video-path").value = stripPathQuotes($("import-video-path").value);
        syncImportVideoName();
      });
    }
    $("import-video-name").addEventListener("input", () => {
      importNameTouched = Boolean($("import-video-name").value.trim());
    });
    for (const radio of document.querySelectorAll('input[name="import-mode"]')) {
      radio.addEventListener("change", syncImportModeCards);
    }
    $("import-video-browse").onclick = async () => {
      $("import-video-browse").disabled = true;
      $("import-video-error").textContent = "";
      try {
        const result = await post("/api/pick-video", {});
        if (result.path) {
          $("import-video-path").value = stripPathQuotes(result.path);
          syncImportVideoName();
        }
      } catch (error) {
        $("import-video-error").textContent = error.message;
      } finally {
        $("import-video-browse").disabled = false;
      }
    };
    bindForm("import-video", async () => {
      const path = stripPathQuotes($("import-video-path").value);
      if (!path) throw new Error("请先选择或粘贴本地视频文件路径。");
      $("import-video-path").value = path;
      const mode = document.querySelector('input[name="import-mode"]:checked')?.value || "timeline";
      const name = $("import-video-name").value.trim();
      const submit = $("import-video-submit");
      const label = submit.textContent;
      submit.textContent = "正在导入…";
      try {
        const result = await post("/api/projects/import-video", {path, name, mode});
        $("import-video-dialog").close();
        $("import-video-form").reset();
        importNameTouched = false;
        syncImportModeCards();
        await readProjects(result.id);
        status("已导入视频 · " + result.name, true);
      } finally {
        submit.textContent = label;
      }
    });
    $("create-name").addEventListener("input", () => {
      createNameTouched = Boolean($("create-name").value.trim());
    });
    $("use-detected-timeline").addEventListener("change", syncCreateOptionsDisabled);
    $("asset-folder").addEventListener("input", () => {
      const raw = $("asset-folder").value;
      const cleaned = stripPathQuotes(raw);
      if (cleaned !== raw && /^["'].*["']$/.test(raw.trim())) $("asset-folder").value = cleaned;
      clearTimeout(folderInspectTimer);
      folderInspectTimer = setTimeout(() => { inspectCreateFolder(); }, 220);
    });
    for (const eventName of ["change", "blur"]) {
      $("asset-folder").addEventListener(eventName, () => {
        $("asset-folder").value = stripPathQuotes($("asset-folder").value);
        inspectCreateFolder();
      });
    }
    $("watch-folder").onclick = () => {
      $("watched-paths").textContent = (model.library?.watch || []).join("\n");
      $("watch-dialog").showModal();
    };
    function toggleAudioForm() {
      const mode = $("audio-mode").value;
      $("audio-file-row").hidden = mode !== "file";
      $("audio-path").required = mode === "file";
      $("audio-tip").textContent = mode === "file" ? "播放此文件时会盖过时间线音频及视频内嵌音轨。" :
        mode === "mute" ? "关闭工程声音。" : "混合时间线上的音频片段与视频内嵌音轨。";
    }
    $("sound-settings").onclick = () => fileAction(async () => {
      pause();
      const settings = await api(rest("audio"));
      $("audio-options").replaceChildren(...settings.paths.map(path => new Option(path)));
      $("audio-mode").value = settings.choice.mode;
      $("audio-path").value = settings.choice.path || "";
      $("audio-error").textContent = "";
      toggleAudioForm();
      $("audio-dialog").showModal();
    });
    $("audio-mode").onchange = toggleAudioForm;
    $("browse-audio").onclick = () => fileAction(async () => {
      $("browse-audio").disabled = true;
      try {
        const result = await post("/api/pick-audio", {});
        if (result.path) $("audio-path").value = result.path;
      } finally {
        $("browse-audio").disabled = false;
      }
    });
    bindForm("audio", async () => {
      await chooseAudio($("audio-mode").value, $("audio-path").value.trim());
      $("audio-dialog").close();
    });
    $("restore-timeline-audio")?.addEventListener("click", () => fileAction(async () => {
      if (model.audio.mode === "auto") return;
      pause();
      await chooseAudio("auto");
    }));
    for (const button of document.querySelectorAll("[data-close]")) button.onclick = () => $(button.dataset.close).close();
    for (const [button, field] of [["browse-assets", "asset-folder"], ["browse-watch", "watch-path"]]) {
      $(button).onclick = () => fileAction(async () => {
        $(button).disabled = true;
        try {
          const result = await post("/api/pick-directory", {});
          if (result.path) {
            $(field).value = stripPathQuotes(result.path);
            if (field === "asset-folder") await inspectCreateFolder();
          }
        } finally {
          $(button).disabled = false;
        }
      });
    }
    bindForm("create", async () => {
      const folder = stripPathQuotes($("asset-folder").value);
      $("asset-folder").value = folder;
      const useTimeline = folderInspectResult?.state === "timeline" ? $("use-detected-timeline").checked : true;
      const files = useTimeline && folderInspectResult?.state === "timeline" ? [] :
        $("asset-files").value.split("\n").map(file => stripPathQuotes(file)).filter(Boolean);
      const [width, height] = $("aspect-select").value.split(",").map(Number);
      const result = await post("/api/create", {
        name: $("create-name").value.trim(),
        folder,
        fps: Number($("create-fps").value),
        width,
        height,
        files,
        useTimeline,
      });
      $("create-dialog").close();
      $("create-form").reset();
      createNameTouched = false;
      renderFolderDetect(null);
      await readProjects(result.id);
      status("已创建工程 · " + result.name, true);
    });
    bindForm("watch", async () => {
      await post(rest("watch"), {folder: $("watch-path").value.trim()});
      $("watch-dialog").close();
      $("watch-path").value = "";
      await refreshLibrary();
    });
    $("jump").onclick = () => {
      $("jump-value").value = timecode(model.time).replace("−", "-");
      $("jump-dialog").showModal();
      $("jump-value").select();
    };
    bindForm("jump", async () => {
      const raw = $("jump-value").value.trim();
      const frame = /^f\s*(\d+)$/i.exec(raw);
      if (frame) {
        if (!model.pts && !isTimeline()) throw new Error("请等待帧索引就绪。");
        await seekFrame(Number(frame[1]));
      } else {
        const time = /^(-)?(?:(\d+):)?(\d+(?:\.\d+)?)$/.exec(raw);
        if (!time) throw new Error("请输入秒数、分:秒，或 F 加帧号。");
        const seconds = ((Number(time[2]) || 0) * 60 + Number(time[3])) * (time[1] ? -1 : 1);
        await seekTo(seconds);
      }
      $("jump-dialog").close();
    });
    $("collaboration")?.addEventListener("click", () => collaborationPanel?.open(model.project));
    $("handoff").onclick = () => openHandoff();
    bindForm("handoff", async () => {
      const {id, withFrame, workspace} = handoffContext;
      const note = $("handoff-note").value.trim();
      let result;
      if (withFrame) {
        clearTimeout(focusTimer);
        await flushEdits();
        if (model.project?.id !== id || !model.ready) throw new Error("当前工程或画面已切换，请重新打开交接。");
        const current = focus();
        result = await post(rest("handoff", id), {focus: {...current, note}, image: $("handoff-image").checked ? frameImage() : null});
        lastFocusKey = id + JSON.stringify(current);
      }
      const prompt = handoffPrompt(id, result?.revision, note, result?.progressWorkspace || workspace);
      $("copy-wrap").hidden = false;
      $("copy-text").value = prompt;
      $("copy-text").select();
      try {
        await navigator.clipboard.writeText(prompt);
        status(withFrame ? "交接已保存，提示已复制。" : "协作交接已复制。", true);
      } catch (error) {
        status(withFrame ? "交接已保存，可复制上面的提示。" : "可手动复制上面的协作交接。", true);
      }
      if (withFrame) sync("交接已保存");
    });
    $("follow").checked = localStorage.getItem("mvFollow") !== "false";
    $("follow").onchange = () => {
      localStorage.setItem("mvFollow", String($("follow").checked));
      if ($("follow").checked) fileAction(() => refreshLibrary());
    };
    $("compare").onchange = () => {
      model.comparison = $("compare").checked;
      refreshPatches();
      rememberFocus();
    };
    $("play").onclick = () => fileAction(togglePlay);
    $("previous").onclick = () => fileAction(() => step(-1));
    $("next").onclick = () => fileAction(() => step(1));
    $("seek").oninput = () => fileAction(() => seekFrame(Number($("seek").value)));
    $("fps").onchange = () => {
      const t = model.time;
      model.fps = Number($("fps").value);
      setTimeGrid();
      updateControls();
      fileAction(() => seekTo(t));
    };
    for (const [button, index] of [["in-point", 0], ["out-point", 1]]) {
      $(button).onclick = () => {
        model.range[index] = model.time;
        if (model.range[0] != null && model.range[1] != null && model.range[0] >= model.range[1]) model.range[1 - index] = null;
        renderPlayback();
      };
    }
    $("add-text").onclick = () => addOverlay();
    $("add-image").onclick = () => $("overlay-image-input").click();
    $("overlay-image-input").onchange = event => {
      const file = event.target.files[0];
      event.target.value = "";
      if (file) fileAction(async () => addOverlay(await upload(file)));
    };
    $("replace-image").onclick = () => $("image-input").click();
    $("image-input").onchange = event => {
      const file = event.target.files[0];
      event.target.value = "";
      if (file) fileAction(() => replaceImage(file));
    };
    $("reset").onclick = () => {
      const item = selected();
      if (!item) return;
      if (item.key.startsWith("overlay:")) model.selected = null;
      queueEdit(item, null);
    };
    $("layer-hidden").onchange = () => {
      const item = selected();
      if (item) queueEdit(item, {hidden: $("layer-hidden").checked});
    };
    $("text-value").addEventListener("input", () => {
      const item = selected();
      if (item) queueEdit(item, {text: $("text-value").value});
    });
    for (const [id, key] of [["position-x", "x"], ["position-y", "y"], ["scale", "scale"], ["start", "start"], ["end", "end"]]) {
      $(id).addEventListener("change", () => numericEdit(id, key));
    }
    overlay.addEventListener("pointerdown", dragStart);
    overlay.addEventListener("pointermove", dragMove);
    overlay.addEventListener("pointerup", dragEnd);
    overlay.addEventListener("pointercancel", event => dragEnd(event, true));
    video.addEventListener("ended", () => { alternateAudio.pause(); renderPlayback(); rememberFocus(); });
    document.addEventListener("keydown", event => {
      if (document.querySelector("dialog[open]") || event.target.closest("#collaboration-panel") ||
        event.target.matches("input:not([type=range]),textarea,select,[contenteditable]") ||
        event.ctrlKey || event.altKey || event.metaKey) return;
      if (event.code === "Space") {
        if (event.target.matches("button")) return;
        event.preventDefault();
        fileAction(togglePlay);
      } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        fileAction(() => step((event.key === "ArrowLeft" ? -1 : 1) * (event.shiftKey ? 10 : 1)));
      } else if (model.ready && (event.key === "Home" || event.key === "End")) {
        event.preventDefault();
        fileAction(() => seekFrame(event.key === "Home" ? 0 : (model.pts?.length || model.count) - 1));
      }
    });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") flushEdits().catch(() => {});
    });
    bindFileDrop();
  }

  // ---------- 把文件拖进窗口 ----------
  function upload(url, file, progress) {
    // The browser only hands over file contents, not paths, so dropped files are streamed to the local server.
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest();
      request.open("POST", url);
      request.setRequestHeader("Content-Type", "application/octet-stream");
      request.upload.onprogress = event => {
        if (event.lengthComputable) progress?.(Math.floor(event.loaded / event.total * 100));
      };
      request.onload = () => {
        let body = {};
        try { body = JSON.parse(request.responseText || "{}"); } catch {}
        if (request.status >= 200 && request.status < 300) resolve(body);
        else reject(new Error(body.error || "上传失败（" + request.status + "）"));
      };
      request.onerror = () => reject(new Error("上传失败，请检查预览台是否还在运行。"));
      request.send(file);
    });
  }

  function bindFileDrop() {
    const overlay = $("drop-overlay");
    let depth = 0;
    let dropping = false;
    const carriesFiles = event => [...(event.dataTransfer?.types || [])].includes("Files");
    const hide = () => { depth = 0; overlay.hidden = true; };
    window.addEventListener("dragenter", event => {
      if (!carriesFiles(event) || document.querySelector("dialog[open]")) return;
      event.preventDefault();
      depth += 1;
      const editing = !$("editor-timeline").hidden;
      $("drop-title").textContent = editing ? "松开即可加入时间线" : "松开即可建立剪辑工程";
      $("drop-hint").textContent = editing
        ? "视频、音频、图片放到松手处（拖到时间线上）或播放头位置；SRT / LRC 导入为歌词字幕。"
        : "拖入一个视频，自动建立可剪辑的时间线工程。";
      overlay.hidden = false;
    });
    window.addEventListener("dragover", event => {
      if (!carriesFiles(event)) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = document.querySelector("dialog[open]") || dropping ? "none" : "copy";
    });
    window.addEventListener("dragleave", event => {
      if (!carriesFiles(event)) return;
      depth = Math.max(0, depth - 1);
      if (!depth) hide();
    });
    window.addEventListener("drop", async event => {
      if (!carriesFiles(event)) return;
      event.preventDefault();
      hide();
      if (document.querySelector("dialog[open]") || dropping) return;
      const files = [...event.dataTransfer.files];
      if (!files.length) return;
      const overTimeline = event.target instanceof Element && event.target.closest("#timeline-scroll");
      dropping = true;
      try {
        await flushEdits();
        if (await timelineEditor.dropFiles(files, overTimeline ? event.clientX : null, upload)) return;
        const video = files.find(file => /\.(mp4|mov|m4v|webm|mkv|avi)$/i.test(file.name));
        if (!video) {
          status("先打开或建立剪辑工程，再拖入音频、图片或字幕。也可以直接拖入一个视频。", true);
          return;
        }
        const stored = await upload("/api/upload-video?name=" + encodeURIComponent(video.name), video,
          percent => status(`正在导入 ${video.name} ${percent}%`, true));
        const result = await post("/api/projects/import-video", {path: stored.path, name: "", mode: "timeline"});
        await readProjects(result.id);
        status("已导入视频并建立剪辑工程 · " + result.name, true);
      } catch (error) {
        status(error.message, true);
      } finally {
        dropping = false;
      }
    });
  }

  async function start() {
    bindButtons();
    const info = await api("/health");
    runtime = {
      entry: info.entry || info.location + "/mv_review.py",
      skill: info.skill || info.location + "/mv-preview-review/SKILL.md",
      dataDirectory: info.dataDirectory,
    };
    setInterval(() => fileAction(refreshLibrary), 2400);
    requestAnimationFrame(tick);
    await readProjects();
  }

  const timelineEditor = window.createTimelineEditor({api, post, seek: seekTo, flush: flushEdits,
    apply: applyTimeline, openProject: readProjects, focus: rememberFocus});
  const collaborationPanel = window.createCollaborationPanel?.({api, post, onHandoff: openHandoff});
  start().catch(error => {
    stageHint(error.message);
    sync("连接失败", "error");
  });
})();
