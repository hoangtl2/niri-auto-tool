"use strict";

function createMediaStudio(send, navigate, isVisible) {
  const byId = id => document.getElementById(id);
  const settings = [...document.querySelectorAll("[data-media-setting]")];
  const modes = [...document.querySelectorAll("[data-media-mode]")];
  const source = byId("mediaSource");
  let snapshot;
  let dirty = false;
  let mode = "images", restoredSource;
  let renderedQueue, renderedResult, renderedSettings;
  const actions = {
    mediaAdd: "media_pick_files", mediaClear: "media_clear",
    mediaPickDir: "media_pick_dir", mediaOpenDir: "media_open_dir", mediaCancel: "media_cancel",
    mediaToDrop: "media_send_to_drop", mediaToStudio: "media_send_to_studio",
  };

  const formatters = new Map();
  function number(value, options = {}) {
    const lang = I18N.getLang();
    const digits = options.maximumFractionDigits ?? 2;
    const key = `${lang}|${options.style || ""}|${options.unit || ""}|${digits}`;
    let fmt = formatters.get(key);
    if (!fmt) {
      fmt = new Intl.NumberFormat(lang, {maximumFractionDigits: digits, ...options});
      formatters.set(key, fmt);
    }
    return fmt.format(value);
  }

  function savings(percent) {
    const n = number(Math.abs(percent), {maximumFractionDigits: 1});
    return percent < 0 ? I18N.t("mediaLarger", {n}) : I18N.t("mediaSaved", {n});
  }

  function size(bytes) {
    const unit = bytes >= 1000000 ? "megabyte" : bytes >= 1000 ? "kilobyte" : "byte";
    const value = bytes / (unit === "megabyte" ? 1000000 : unit === "kilobyte" ? 1000 : 1);
    return number(value, {style: "unit", unit});
  }

  function row(item, details) {
    const el = document.createElement("div");
    el.className = "actions drop-row";
    const meta = document.createElement("div");
    meta.className = "drop-meta";
    const name = document.createElement("strong");
    name.textContent = item.name;
    name.title = item.path || item.output;
    const sub = document.createElement("small");
    sub.textContent = details.filter(Boolean).join(" · ");
    meta.append(name, sub);
    el.append(meta);
    return el;
  }

  function renderQueue(items) {
    const selected = restoredSource || source.value;
    restoredSource = null;
    source.replaceChildren(...items.filter(item => item.kind !== "image").map(item => {
      const option = document.createElement("option");
      option.value = item.id;
      option.textContent = item.name;
      option.title = item.path;
      return option;
    }));
    if (items.some(item => item.id === selected)) source.value = selected;
    source.disabled = !source.options.length;
    byId("mediaQueue").replaceChildren(...items.map(item => {
      const el = row(item, [
        item.width && item.height && `${item.width} × ${item.height}`,
        item.duration_s != null && I18N.t("mediaSeconds", {n: number(item.duration_s)}),
        item.size_bytes != null && size(item.size_bytes),
        item.probing && I18N.t("mediaProbing"),
        item.probe_error && I18N.t("mediaProbeFailed"),
      ]);
      if (item.probe_error) el.title = item.probe_error;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = I18N.t("mediaRemove");
      remove.setAttribute("aria-label", I18N.t("mediaRemoveNamed", {name: item.name}));
      remove.onclick = () => send("media_remove", {id: item.id});
      el.append(remove);
      return el;
    }));
  }

  function renderOutputs(result) {
    const items = result?.items || [];
    byId("mediaEmptyOutputs").hidden = !!items.length;
    byId("mediaSavings").hidden = !items.length;
    if (items.length) byId("mediaSavings").textContent = savings(result.saved_pct);
    byId("mediaOutputs").replaceChildren(...items.map(item => row(item, [
      `${size(item.before_bytes)} → ${size(item.after_bytes)}`, savings(item.saved_pct), item.encoder?.toUpperCase(),
    ])));
    const errors = result?.errors || [];
    const list = byId("mediaFailures");
    list.hidden = !errors.length;
    list.replaceChildren(...errors.map(item => {
      const error = document.createElement("li");
      error.textContent = `${item.source.split("/").pop()} · ${item.error}`;
      return error;
    }));
  }

  function renderControls() {
    const busy = !!snapshot?.operation;
    const canRun = mode === "images" ? snapshot?.queue.some(item => item.kind === "image") : !!source.value;
    byId("mediaRun").disabled = busy || !canRun;
    byId("mediaCancel").disabled = !busy || snapshot.status === "mediaCancelling";
    byId("mediaClear").disabled = !snapshot?.queue.length;
    byId("mediaImages").hidden = mode !== "images";
    byId("mediaClips").hidden = mode !== "media";
    for (const button of modes) {
      const selected = button.dataset.mediaMode === mode;
      button.classList.toggle("active", selected);
      button.setAttribute("aria-pressed", String(selected));
    }
    const preset = settings.find(input => input.dataset.mediaSetting === "media_preset").value;
    const video = ["mp4", "webm"].includes(preset);
    for (const input of settings) {
      if (["media_crf", "media_max_height"].includes(input.dataset.mediaSetting)) input.disabled = !video;
    }
    byId("mediaMute").disabled = !video;
    byId("mediaEncoder").disabled = byId("mediaTarget").disabled = preset !== "mp4" || busy;
  }

  function queueSignature(items) {
    return items.map(item => [
      item.id, item.path ?? "", item.name ?? "", item.kind ?? "", item.width ?? "", item.height ?? "",
      item.duration_s ?? "", item.size_bytes ?? "", item.probing ? 1 : 0, item.probe_error ?? "",
    ].join("\x1f")).join("\0");
  }

  function resultSignature(result) {
    if (!result) return "";
    const items = (result.items || []).map(item => [
      item.output ?? "", item.name ?? "", item.before_bytes ?? "", item.after_bytes ?? "", item.saved_pct ?? "",
    ].join("\x1f")).join("\x1e");
    const errors = (result.errors || []).map(item => `${item.source ?? ""}\x1f${item.error ?? ""}`).join("\x1e");
    return `${result.saved_pct ?? ""}\0${items}\0${errors}`;
  }

  function flush() {
    if (!dirty || !isVisible()) return;
    dirty = false;
    const {queue, settings: config, status, progress, result, error} = snapshot;
    const nextQueue = queueSignature(queue);
    const nextResult = resultSignature(result);
    if (nextQueue !== renderedQueue) renderQueue(queue);
    if (nextResult !== renderedResult) renderOutputs(result);
    renderedQueue = nextQueue;
    renderedResult = nextResult;
    for (const input of settings) {
      const key = input.dataset.mediaSetting;
      if (config[key] === renderedSettings?.[key]) continue;
      if (input.type === "checkbox") input.checked = config[key];
      else input.value = config[key];
    }
    renderedSettings = config;
    const dirEl = byId("mediaDir");
    if (dirEl.value !== config.output_dir) dirEl.value = config.output_dir;
    const [done, total] = progress;
    const pct = total ? Math.round(100 * done / total) : 0;
    const statusLabel = byId("mediaStatus");
    const label = I18N.t(status);
    const statusText = status === "mediaWorking" && total ? `${label} · ${pct}%` : label;
    if (statusLabel.textContent !== statusText) statusLabel.textContent = statusText;
    const tone = status === "mediaDone" ? " ok" : status === "mediaFailed" ? " error" :
      ["mediaWorking", "mediaPartial", "mediaCancelling"].includes(status) ? " paused" : "";
    if (statusLabel.className !== `pill${tone}`) statusLabel.className = `pill${tone}`;
    const progressEl = byId("mediaProgress");
    const pctText = `${pct}%`;
    if (progressEl.getAttribute?.("aria-valuenow") !== String(pct)) progressEl.setAttribute("aria-valuenow", pct);
    if (progressEl.firstElementChild.style.width !== pctText) progressEl.firstElementChild.style.width = pctText;
    const errEl = byId("mediaError");
    if (errEl.hidden !== !error) errEl.hidden = !error;
    if (errEl.textContent !== error) errEl.textContent = error;
    renderControls();
  }

  for (const [id, action] of Object.entries(actions)) byId(id).onclick = () => send(action);
  for (const button of modes) button.onclick = () => {
    mode = button.dataset.mediaMode;
    renderControls();
  };
  source.onchange = renderControls;
  for (const input of settings) input.onchange = () => {
    if (!input.reportValidity()) return;
    const value = input.type === "checkbox" ? input.checked : input.value;
    send("edit", {section: "media", key: input.dataset.mediaSetting, value});
    renderControls();
  };
  byId("mediaRun").onclick = () => {
    if (settings.includes(document.activeElement)) document.activeElement.blur();
    const panel = byId(mode === "images" ? "mediaImages" : "mediaClips");
    if ([...panel.querySelectorAll("[data-media-setting]")].some(input => !input.reportValidity())) return;
    send("media_run", mode === "images" ? {mode} : {
      mode, id: source.value, start: byId("mediaStart").value, end: byId("mediaEnd").value,
      ...(!byId("mediaEncoder").disabled && byId("mediaEncoder").value ? {
        encoder: byId("mediaEncoder").value, target_mib: Number(byId("mediaTarget").value || 0)
      } : {}),
      mute: !byId("mediaMute").disabled && byId("mediaMute").checked,
    });
  };

  return {
    suspend: () => ({mode, source: restoredSource || source.value}),
    restore(state) {
      mode = state.mode;
      restoredSource = state.source;
      renderedQueue = undefined;
      dirty = true;
    },
    receive(data) {
      snapshot = data;
      dirty = true;
      flush();
    },
    flush,
    refreshI18n() {
      renderedQueue = renderedResult = undefined;
      dirty = !!snapshot;
      flush();
    },
    open(button) {
      navigate("media");
      byId(button).click();
    },
  };
}
