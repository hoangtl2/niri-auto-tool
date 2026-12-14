"use strict";

function createScreenOcr(send, navigate, isVisible) {
  const byId = id => document.getElementById(id);
  const settings = [...document.querySelectorAll("[data-ocr-setting]")];
  const selectLanguage = settings.find(input => input.dataset.ocrSetting === "lang");
  const editor = byId("ocrText");
  const image = byId("ocrImage");
  const captureActions = {
    ocrSnip: "ocr_snip", ocrFullscreen: "ocr_fullscreen",
    ocrClipboard: "ocr_clipboard", ocrPickFile: "ocr_pick_file",
  };
  const imageActions = {
    ocrReocr: "ocr_reocr", ocrSnipToDrop: "ocr_send_snip_to_drop",
    ocrToMedia: "ocr_send_to_media", ocrToStudio: "ocr_send_to_studio",
  };
  const actions = {
    ...captureActions, ...imageActions,
    ocrCancel: "ocr_cancel", ocrPickDir: "ocr_pick_dir", ocrClear: "ocr_clear_history",
  };
  const captureLabels = {snip: "ocrSnip", fullscreen: "ocrFullscreen", clipboard: "ocrClipboard"};
  const languageLabels = {"vie+eng": "ocrLangBoth", vie: "ocrLangVi", eng: "ocrLangEn"};
  let snapshot, renderedId, renderedHistory, renderedLanguages;
  let dirty = false, draft;

  function imageLabel(item) {
    return item.capture ? I18N.t(captureLabels[item.capture]) : item.name;
  }

  let fmtLang = "", fmt = null;
  function number(value) {
    const lang = I18N.getLang();
    if (!fmt || fmtLang !== lang) {
      fmt = new Intl.NumberFormat(lang);
      fmtLang = lang;
    }
    return fmt.format(value);
  }

  function renderCount() {
    const text = editor.value;
    const cleaned = text.trim();
    byId("ocrCount").textContent = I18N.t("ocrCounts", {
      chars: number(Array.from(text).length),
      words: number(cleaned ? cleaned.split(/\s+/u).length : 0),
    });
    byId("ocrCopy").disabled = byId("ocrTextToDrop").disabled = !cleaned;
  }

  function renderHistory(items, activeId) {
    const historyEl = byId("ocrHistory");
    for (const img of historyEl.querySelectorAll?.("img") || []) img.removeAttribute("src");
    historyEl.replaceChildren(...items.map(item => {
      const row = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("aria-pressed", String(item.id === activeId));
      if (item.preview) {
        const thumb = document.createElement("img");
        thumb.src = item.preview;
        thumb.alt = "";
        thumb.loading = "lazy";
        button.append(thumb);
      }
      const meta = document.createElement("span");
      const label = document.createElement("strong");
      label.textContent = imageLabel(item);
      const details = document.createElement("small");
      details.textContent = I18N.t("ocrHistoryMeta", {time: item.time, chars: number(item.chars)});
      meta.append(label, details);
      button.append(meta);
      button.onclick = () => send("ocr_select_history", {id: item.id});
      row.append(button);
      return row;
    }));
    byId("ocrEmptyHistory").hidden = !!items.length;
    byId("ocrClear").disabled = !items.length;
  }

  function renderSettings(config, detected) {
    const choices = [...new Set([...Object.keys(languageLabels), ...detected, config.lang])];
    const signature = choices.join("\0");
    if (signature !== renderedLanguages) {
      selectLanguage.replaceChildren(...choices.map(lang => {
        const option = document.createElement("option");
        option.value = lang;
        option.textContent = Object.hasOwn(languageLabels, lang) ? I18N.t(languageLabels[lang]) : lang;
        return option;
      }));
      renderedLanguages = signature;
    }
    for (const input of settings) {
      const value = config[input.dataset.ocrSetting];
      if (input.type === "checkbox") {
        if (input.checked !== Boolean(value)) input.checked = Boolean(value);
      } else {
        const next = String(value);
        if (input.value !== next) input.value = next;
      }
    }
    const dirEl = byId("ocrDir");
    if (dirEl.value !== config.save_dir) dirEl.value = config.save_dir;
  }

  function historySignature(activeId, items) {
    return [
      activeId ?? "",
      ...items.map(item => [
        item.id, item.name ?? "", item.capture ?? "", item.preview ?? "", item.time ?? "", item.chars ?? "",
      ].join("\x1f")),
    ].join("\0");
  }

  function flush() {
    if (!dirty || !isVisible()) return;
    dirty = false;
    const {result, history, settings: config, languages, operation, status, error} = snapshot;
    const id = result?.id;
    const signature = historySignature(id, history);
    if (signature !== renderedHistory) {
      renderHistory(history, id);
      renderedHistory = signature;
    }
    if (id !== renderedId) {
      editor.value = draft && draft.id === id ? draft.text : result?.text || "";
      draft = null;
      if (result?.preview) image.src = result.preview;
      else image.removeAttribute("src");
      renderedId = id;
    }
    image.hidden = !result?.preview;
    image.alt = result ? imageLabel(result) : "";
    const emptyImage = byId("ocrEmptyImage");
    emptyImage.hidden = !!result?.preview;
    emptyImage.textContent = I18N.t(result ? "ocrPreviewUnavailable" : "ocrDropHint");
    const meta = byId("ocrImageMeta");
    meta.hidden = !result;
    meta.textContent = result ? I18N.t("ocrImageMeta", {
      name: imageLabel(result), width: number(result.width), height: number(result.height),
    }) : "";
    renderSettings(config, languages);
    renderCount();

    for (const id of Object.keys(captureActions)) byId(id).disabled = !!operation;
    for (const id of Object.keys(imageActions)) byId(id).disabled = !result;
    byId("ocrReocr").disabled = !!operation || !result;
    byId("ocrCancel").disabled = !operation || status === "ocrCancelling";
    const statusLabel = byId("ocrStatus");
    const label = I18N.t(status);
    if (statusLabel.textContent !== label) statusLabel.textContent = label;
    const tone = status === "ocrDone" ? " ok" : status === "ocrFailed" ? " error" :
      ["ocrSelecting", "ocrCapturing", "ocrReading", "ocrRecognizing", "ocrCancelling", "ocrNoText"]
        .includes(status) ? " paused" : "";
    if (statusLabel.className !== `pill${tone}`) statusLabel.className = `pill${tone}`;
    const errEl = byId("ocrError");
    if (errEl.hidden !== !error) errEl.hidden = !error;
    if (errEl.textContent !== error) errEl.textContent = error;
  }

  for (const [id, action] of Object.entries(actions)) byId(id).onclick = () => send(action);
  for (const input of settings) input.onchange = () => {
    const value = input.type === "checkbox" ? input.checked : input.value;
    send("edit", {section: "ocr", key: input.dataset.ocrSetting, value});
  };
  editor.oninput = renderCount;
  byId("ocrCopy").onclick = () => send("ocr_copy", {text: editor.value});
  byId("ocrTextToDrop").onclick = () => send("ocr_send_to_drop", {text: editor.value});

  return {
    suspend: () => draft || {id: renderedId, text: editor.value},
    restore(state) {
      draft = state;
      if (state.id === renderedId) {
        editor.value = state.text;
        draft = null;
        renderCount();
      }
    },
    receive(data) {
      snapshot = data;
      dirty = true;
      flush();
    },
    flush,
    refreshI18n() {
      renderedHistory = renderedLanguages = undefined;
      dirty = !!snapshot;
      flush();
    },
    open(button) {
      navigate("ocr");
      byId(button).click();
    },
  };
}
