(() => {
  "use strict";

  const descriptions = {todo: "待领取", doing: "进行中", blocked: "受阻", review: "待复核", done: "完成"};
  const identityKey = "mv-preview-collaboration-agent";
  const formFields = {
    add: ["title", "id", "segment", "dependsOn"],
    update: ["status", "segment", "note", "outputs"],
    release: ["note"],
    version: ["label", "path", "note"],
  };
  const dateFormat = new Intl.DateTimeFormat("zh-CN", {month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit"});

  function node(tag, className, value) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (value !== undefined) element.textContent = value;
    return element;
  }

  function timedLabel(value) {
    const date = new Date(value || "");
    return Number.isFinite(date.getTime()) ? dateFormat.format(date) : "";
  }

  function relativePath(input, workspace) {
    const path = input.replace(/^"(.*)"$/, "$1").replace(/\\/g, "/");
    if (!/^(?:[A-Za-z]:\/|\/)/.test(path)) return path;
    const root = workspace.replace(/\\/g, "/").replace(/\/+$/, "");
    const windows = /^(?:[A-Za-z]:|\/\/)/.test(root);
    const comparable = value => windows ? value.toLowerCase() : value;
    if (!comparable(path).startsWith(comparable(root + "/"))) throw new Error("产物须位于当前共享工程目录内。");
    return path.slice(root.length + 1);
  }

  window.createCollaborationPanel = function ({api, post, onHandoff}) {
    const byId = id => document.getElementById(id);
    const panel = byId("collaboration-panel");
    const openButton = byId("collaboration");
    const closeButton = byId("collab-close");
    const refreshButton = byId("collab-refresh");
    const errorBox = byId("collab-error");
    const statusBox = byId("collab-status");
    const locationBox = byId("collab-location");
    const initForm = byId("collab-init");
    const nameInput = byId("collab-name");
    const content = byId("collab-content");
    const agentInput = byId("collab-agent");
    const versionButton = byId("collab-register-version");
    const versionBody = byId("collab-version-body");
    const list = byId("collab-task-list");
    const editForm = byId("collab-edit");
    const cancelButton = byId("collab-cancel");
    const saveButton = byId("collab-save");
    const rebaseButton = byId("collab-rebase");
    const addButton = byId("collab-add");
    const field = name => editForm.elements.namedItem(name);
    const stateFor = project => ({project, result: null, key: "", request: 0, reading: false, saving: false, readError: "", actionError: ""});
    let state = stateFor(null);
    let draft = null;
    let poll;

    try { agentInput.value = localStorage.getItem(identityKey) || ""; } catch {}

    const identity = () => agentInput.value.trim();
    const tasks = () => state.result?.progress?.tasks || [];
    const endpoint = project => "/api/" + encodeURIComponent(project.id) + "/progress";
    const revision = () => state.result?.progress?.revision;
    const taskById = id => tasks().find(task => task.id === id);

    function updateStatus() {
      const error = state.actionError || state.readError;
      if (errorBox.textContent !== error) errorBox.textContent = error;
      errorBox.hidden = !error;
      const connected = state.result && !state.readError;
      const text = state.readError ? "读取失败" : connected
        ? (state.result.progress ? "已同步 · 修订 " + revision() : "等待建立")
        : (state.project ? "读取共享进度中…" : "请选择视频工程");
      if (statusBox.textContent !== text) statusBox.textContent = text;
      statusBox.dataset.state = state.readError ? "error" : connected ? "ready" : "waiting";
      refreshButton.disabled = !state.project || state.reading || state.saving;
      initForm.querySelector("button").disabled = state.saving;
      nameInput.disabled = state.saving;
      addButton.disabled = state.saving || Boolean(draft);
      agentInput.disabled = state.saving || Boolean(draft && draft.kind !== "add");
      versionButton.disabled = state.saving || Boolean(draft) || !identity();
      if (draft) {
        for (const control of editForm.querySelectorAll("[data-collab-field] :is(input, select, textarea)")) {
          control.disabled = state.saving || control.closest("[data-collab-field]").hidden;
        }
      }
      const stale = staleDraft();
      saveButton.disabled = state.saving || stale;
      cancelButton.disabled = state.saving;
      byId("collab-stale").hidden = !stale;
      rebaseButton.hidden = !stale;
      rebaseButton.disabled = state.saving;
    }

    function staleDraft() {
      return Boolean(draft && draft.kind !== "add" && draft.revision !== revision());
    }

    function actionButton(label, action, disabled) {
      const button = node("button", "", label);
      button.type = "button";
      button.dataset.collabAction = action;
      button.disabled = disabled;
      return button;
    }

    function renderVersion(version) {
      if (!version) {
        versionBody.replaceChildren(node("p", "collab-help", "还没有登记预览版本。"));
        return;
      }
      const meta = [version.agent, timedLabel(version.updatedAt)].filter(Boolean).join(" · ");
      versionBody.replaceChildren(
        node("strong", "collab-version-name", version.label),
        node("code", "collab-path", version.path),
        node("p", "collab-meta", meta),
      );
      if (version.note) versionBody.append(node("p", "collab-note", version.note));
    }

    function renderTasks() {
      const focused = list.contains(document.activeElement) ? document.activeElement : null;
      const focusedId = focused?.closest("[data-task-id]")?.dataset.taskId;
      const activeAction = focused?.dataset.collabAction;
      const known = new Map(tasks().map(task => [task.id, task]));
      const agent = identity();
      const cards = [];
      const activeCount = tasks().filter(task => ["doing", "review", "blocked"].includes(task.status)).length;
      const blockedCount = tasks().filter(task => task.status === "blocked").length;
      byId("collab-task-summary").textContent = tasks().length
        ? [`${tasks().length} 项任务`, `${activeCount} 项已领取`, `${blockedCount} 项受阻`].join(" · ")
        : "";
      for (const task of tasks()) {
        const card = node("article", "collab-card");
        card.dataset.taskId = task.id;
        card.dataset.state = task.status;
        card.dataset.editing = String(draft?.id === task.id);
        const header = node("div", "collab-task-header");
        const chip = node("span", "collab-chip", descriptions[task.status] || task.status);
        chip.dataset.state = task.status;
        header.append(node("h4", "", task.title), chip);
        const meta = [task.owner || "待领取", task.id];
        if (task.segment) meta.unshift(task.segment);
        card.append(header, node("p", "collab-meta", meta.join(" · ")));
        if (task.note || task.status === "blocked") card.append(node("p", "collab-note", task.note || "尚未说明受阻原因。"));
        const dependencies = task.dependsOn.map(id => known.get(id));
        const pending = dependencies.filter(item => item.status !== "done");
        if (dependencies.length) {
          const labels = (pending.length ? pending : dependencies).map(item => item.title);
          const label = (pending.length ? "等待 " : "前置已完成 ") + labels.join("、");
          card.append(node("p", pending.length ? "collab-meta collab-dependency-pending" : "collab-meta", label));
        }
        if (task.outputs.length) {
          const outputs = node("ul", "collab-outputs");
          for (const output of task.outputs) outputs.append(node("li", "collab-path", output));
          card.append(outputs);
        }
        const actions = node("div", "collab-actions");
        const disabled = state.saving || Boolean(draft);
        if (task.status === "todo") {
          actions.append(actionButton("领取", "claim", disabled || !agent || Boolean(pending.length)));
        } else if (task.owner === agent) {
          actions.append(actionButton("更新进度", "update", disabled));
          if (task.status !== "done") actions.append(actionButton("移交", "release", disabled));
        }
        actions.append(actionButton("生成交接", "handoff", disabled));
        card.append(actions);
        cards.push(card);
      }
      list.replaceChildren(...(cards.length ? cards : [node("p", "collab-help", "还没有任务。可以按镜头或制作环节新建。")]));
      if (focusedId && activeAction) {
        const nextCard = cards.find(card => card.dataset.taskId === focusedId);
        nextCard?.querySelector('button[data-collab-action="' + activeAction + '"]:enabled')?.focus({preventScroll: true});
      }
    }

    function render() {
      const result = state.result;
      const location = result?.progressFile || state.project?.root || "";
      locationBox.textContent = location;
      locationBox.title = location;
      locationBox.hidden = !location;
      initForm.hidden = !result || Boolean(result.progress) || Boolean(draft);
      content.hidden = !result?.progress && !draft;
      renderVersion(result?.progress?.latestVersion);
      renderTasks();
      updateStatus();
    }

    function receive(result) {
      const key = JSON.stringify(result);
      state.result = result;
      if (key !== state.key) {
        state.key = key;
        render();
      } else {
        updateStatus();
      }
    }

    async function refresh() {
      const current = state;
      if (panel.hidden || !current.project || current.reading || current.saving) return;
      const request = ++current.request;
      current.reading = true;
      updateStatus();
      try {
        const result = await api(endpoint(current.project), {cache: "no-store"});
        if (state !== current || request !== current.request) return;
        current.readError = "";
        receive(result);
      } catch (error) {
        if (state === current && request === current.request) current.readError = error.message;
      } finally {
        if (state === current && request === current.request) {
          current.reading = false;
          updateStatus();
        }
      }
    }

    async function mutate(body) {
      const current = state;
      if (!current.project || current.saving) return null;
      current.saving = true;
      current.request++;
      current.reading = false;
      current.actionError = "";
      renderTasks();
      updateStatus();
      let reload = false;
      try {
        const result = await post(endpoint(current.project), body);
        if (state !== current) return null;
        current.readError = "";
        receive(result);
        return result;
      } catch (error) {
        if (state === current) {
          reload = error.status === 409;
          current.actionError = error.message;
        }
        return null;
      } finally {
        if (state === current) {
          current.saving = false;
          renderTasks();
          updateStatus();
          if (reload) void refresh();
        }
      }
    }

    function setProject(project) {
      if (state.project?.id === project?.id) {
        state.project = project;
        return;
      }
      state = stateFor(project || null);
      draft = null;
      editForm.hidden = true;
      nameInput.value = project?.name || "";
      if (panel.hidden) return;
      if (!project) {
        close(false);
        return;
      }
      render();
      void refresh();
    }

    function open(project) {
      if (!project) return;
      if (!panel.hidden && project.id === state.project?.id) {
        close();
        return;
      }
      setProject(project);
      panel.hidden = false;
      openButton.setAttribute("aria-expanded", "true");
      render();
      closeButton.focus({preventScroll: true});
      void refresh();
      clearInterval(poll);
      poll = setInterval(() => { if (!document.hidden) void refresh(); }, 4500);
    }

    function close(restoreFocus = true) {
      if (panel.hidden) return;
      panel.hidden = true;
      openButton.setAttribute("aria-expanded", "false");
      clearInterval(poll);
      state.request++;
      state.reading = false;
      if (restoreFocus && !openButton.disabled) openButton.focus({preventScroll: true});
    }

    function renderDependencies() {
      const options = byId("collab-dependency-options");
      const items = tasks().map(task => {
        const option = node("label");
        const checkbox = node("input");
        checkbox.type = "checkbox";
        checkbox.name = "dependsOn";
        checkbox.value = task.id;
        option.append(checkbox, node("span", "", task.title + " · " + task.id));
        return option;
      });
      options.replaceChildren(...items);
      options.closest("fieldset").hidden = !items.length;
    }

    function edit(kind, task, trigger) {
      if (state.saving || draft || !state.result?.progress) return;
      editForm.reset();
      state.actionError = "";
      draft = {kind, id: task?.id, task, agent: identity(), revision: revision(), trigger};
      const titles = {add: "新建任务", update: "更新进度", release: "移交任务", version: "登记预览版本"};
      const labels = {add: "创建任务", update: "保存进度", release: "移交并生成交接", version: "登记版本"};
      byId("collab-edit-title").textContent = titles[kind] + (task ? " · " + task.title : "");
      byId("collab-edit-help").textContent = kind === "release" ? "任务将回到待领取，原有产物会保留。"
        : kind === "version" ? "选用已经保存到共享工程目录的预览文件。" : "";
      byId("collab-note-label").textContent = kind === "release" ? "移交说明" : kind === "version" ? "版本说明" : "进度备注";
      for (const wrapper of editForm.querySelectorAll("[data-collab-field]")) {
        const name = wrapper.dataset.collabField;
        wrapper.hidden = !formFields[kind].includes(name);
        for (const control of wrapper.querySelectorAll("input, select, textarea")) {
          control.required = !wrapper.hidden && ["title", "label", "path"].includes(name);
        }
      }
      saveButton.textContent = labels[kind];
      if (kind === "add") renderDependencies();
      if (task) {
        field("status").value = task.status;
        field("segment").value = task.segment || "";
        field("note").value = task.note || "";
      }
      editForm.hidden = false;
      renderTasks();
      updateStatus();
      editForm.querySelector("label:not([hidden]) :is(input, select, textarea)")?.focus();
    }

    function finishEdit(restoreFocus = true) {
      const trigger = draft?.trigger;
      draft = null;
      editForm.hidden = true;
      state.actionError = "";
      render();
      if (restoreFocus && !panel.hidden) {
        (trigger?.isConnected && !trigger.disabled ? trigger : addButton).focus({preventScroll: true});
      }
    }

    function rebaseDraft() {
      if (!staleDraft() || !state.result?.progress) return;
      if (draft.task) {
        const latest = taskById(draft.id);
        if (!latest || latest.owner !== draft.agent || (draft.kind === "release" && latest.status === "done")) {
          state.actionError = "任务已完成或负责人已变更。请核对最新进度后重新打开任务。";
          updateStatus();
          return;
        }
        const names = draft.kind === "release" ? ["note"] : ["status", "segment", "note"];
        for (const name of names) {
          if (field(name).value === (draft.task[name] || "")) field(name).value = latest[name] || "";
        }
        draft.task = latest;
      }
      draft.revision = revision();
      state.actionError = "";
      updateStatus();
      saveButton.focus({preventScroll: true});
    }

    function taskId() {
      const supplied = field("id").value.trim();
      if (supplied) return supplied;
      const random = crypto.getRandomValues(new Uint32Array(1))[0].toString(36);
      return "task-" + random;
    }

    function inputValue(name) { return field(name).value.trim(); }

    function payload() {
      const kind = draft.kind;
      if (kind === "add") {
        const dependsOn = Array.from(editForm.querySelectorAll('input[name="dependsOn"]:checked'), item => item.value);
        return {action: kind, id: taskId(), title: inputValue("title"), segment: inputValue("segment"), dependsOn};
      }
      const body = {action: kind, agent: draft.agent, expectedRevision: draft.revision};
      if (kind === "version") {
        return {...body, label: inputValue("label"), path: relativePath(inputValue("path"), state.result.workspace), note: inputValue("note")};
      }
      body.id = draft.id;
      const names = kind === "release" ? ["note"] : ["status", "segment", "note"];
      for (const name of names) {
        const value = inputValue(name);
        if (value !== (draft.task[name] || "")) body[name] = value;
      }
      if (kind === "update") {
        const outputs = inputValue("outputs").split("\n").map(value => value.trim()).filter(Boolean);
        if (outputs.length) body.outputs = outputs.map(value => relativePath(value, state.result.workspace));
        if (!names.some(name => Object.hasOwn(body, name)) && !body.outputs) throw new Error("请填写进度变更或新增产物。");
      }
      return body;
    }

    async function handoff(task) {
      const current = state;
      const lines = [`任务 ${task.title}（${task.id}）`];
      if (task.segment) lines.push(task.segment);
      lines.push(`${descriptions[task.status] || task.status} · ${task.owner || "待领取"}`);
      if (task.note) lines.push(task.note);
      if (task.outputs.length) lines.push("产物 " + task.outputs.join("、"));
      const version = current.result.progress.latestVersion;
      if (version) lines.push(`最新预览 ${version.label} · ${version.path}`);
      close(false);
      try {
        await onHandoff({note: lines.join("\n").slice(0, 2000), workspace: current.result.workspace});
      } catch (error) {
        if (state !== current || !panel.hidden) return;
        open(current.project);
        current.actionError = error.message;
        updateStatus();
      }
    }

    list.addEventListener("click", event => {
      const button = event.target.closest("button[data-collab-action]");
      const task = button && taskById(button.closest("[data-task-id]").dataset.taskId);
      if (!task || state.saving || draft) return;
      const action = button.dataset.collabAction;
      if (action === "claim") void mutate({action, id: task.id, agent: identity()});
      else if (action === "handoff") void handoff(task);
      else edit(action, task, button);
    });
    editForm.addEventListener("submit", async event => {
      event.preventDefault();
      if (state.saving || !draft || staleDraft()) return;
      let body;
      try {
        body = payload();
      } catch (error) {
        state.actionError = error.message;
        updateStatus();
        return;
      }
      const editing = draft;
      const result = await mutate(body);
      if (!result || draft !== editing) return;
      finishEdit(body.action !== "release");
      if (body.action === "release") {
        const task = taskById(editing.id);
        if (task) void handoff(task);
      }
    });
    initForm.addEventListener("submit", event => {
      event.preventDefault();
      void mutate({action: "init", name: nameInput.value.trim()});
    });
    agentInput.addEventListener("input", () => {
      try { localStorage.setItem(identityKey, identity()); } catch {}
      renderTasks();
      updateStatus();
    });
    addButton.addEventListener("click", () => edit("add", null, addButton));
    versionButton.addEventListener("click", () => edit("version", null, versionButton));
    cancelButton.addEventListener("click", () => finishEdit());
    rebaseButton.addEventListener("click", rebaseDraft);
    refreshButton.addEventListener("click", () => { void refresh(); });
    closeButton.addEventListener("click", () => close());
    panel.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        event.preventDefault();
        close();
      }
    });

    return {open, setProject, close};
  };
})();
