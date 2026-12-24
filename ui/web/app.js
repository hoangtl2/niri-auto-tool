"use strict";
const $ = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const setText = (el, val) => { if (el.textContent !== val) el.textContent = val; };
const setClass = (el, cls) => { if (el.className !== cls) el.className = cls; };
const setHidden = (el, hidden) => { const next = Boolean(hidden); if (el.hidden !== next) el.hidden = next; };
const setDisabled = (el, disabled) => { const next = Boolean(disabled); if (el.disabled !== next) el.disabled = next; };
const heroEls = new Map();
function send(action, data = {}) {
  const launching = action === "toggle" && data.key === "chat" && !lastState?.chat.running;
  if (launching || (action === "chat_plan" && data.op === "preview")) {
    const invalid = $("#chat input:invalid");
    if (invalid) {
      invalid.reportValidity();
      return;
    }
    data = {...data, ...planTimes()};
  }
  window.webkit.messageHandlers.niriBridge.postMessage(JSON.stringify({action, ...data}));
}
const icons = {
  studio: "M5 2h9l5 5v15H5ZM14 2v6h5M8 13h8M8 17h5",
  media: "M3 4h18v16H3ZM3 16l5-5 4 4 3-3 6 6M17 8h.01",
  ocr: "M3 8V3h5m8 0h5v5m0 8v5h-5m-8 0H3v-5m4-7h10M7 12h10m-10 3h7",
  vault: "M9 4h6M9 4a2 2 0 0 0-2 2v1h10V6a2 2 0 0 0-2-2M7 6H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-2M9 12h6M9 16h4",
  niri: "M3 4h8v7H3ZM13 4h8v7h-8ZM3 13h8v7H3ZM13 13h8v7h-8Z",
  drive: "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
  chat: "M4 4h16v13H9l-5 4Z M8 9h8 M8 13h5",
  mouse: "M5 9a7 7 0 0 1 14 0v6a7 7 0 0 1-14 0Z M12 3v6",
  log: "M4 5h16M4 12h16M4 19h11",
  keys: "M2 5h20v14H2Z M6 9h1m4 0h1m4 0h1M8 15h8",
  layers: "M2 8l10-5 10 5-10 5Z M2 12l10 5 10-5M2 16l10 5 10-5",
  pulse: "M2 12h5l3-9 4 18 3-9h5",
  link: "M9 15l6-6M7 12l-2 2a4 4 0 0 0 6 6l3-3M17 12l2-2a4 4 0 0 0-6-6l-3 3",
  edit: "M4 16 17 3l4 4L8 20l-5 1Z M14 6l4 4",
  eye: "M2 12Q12-4 22 12Q12 28 2 12ZM9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0",
  shield: "M12 3l7 4v5c0 5-3.5 8.5-7 9-3.5-.5-7-4-7-9V7l7-4Z",
  qr: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h3v3h-3zM18 18h3v3h-3zM18 14h3M14 18v3",
  send: "M22 2 11 13M22 2l-7 20-4-9-9-4 20-7Z",
  power: "M12 2v10M6 5a9 9 0 1 0 12 0",
  plus: "M12 5v14M5 12h14",
  close: "M18 6 6 18M6 6l12 12",
  search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14ZM20 20l-3.5-3.5",
};
let current = "chat", previous = "chat", model, operation, toast, lastState = null, fileIdRaw;
let historyItems = [];
let logVersion = 0, renderedLogVersion = -1, renderedLogFilter, renderedLogLang;
let logFilterTimer = null;
let driveRecentDirty = false, studioLanguageDirty = false;
const fields = {
  click: [
    ["interval_ms", "clickIntervalMs", 10, 60000],
    ["jitter_ms", "clickJitterMs", 0, 5000],
    ["start_delay_sec", "clickDelaySec", 0, 30],
    ["max_clicks", "clickMaxClicks", 0, 1000000],
    ["max_duration_min", "autoStopMin", 0, 1000000],
  ],
};
for (const key of ["chat", "click"]) {
  const chat = key === "chat";
  const box = $("#" + key + " .hero .hero-main");
  box.insertAdjacentHTML("afterbegin", `
    <div class="hero-left">
      <div class="title-row">
        <h2 data-i18n="${chat ? "autoChatTitle" : "autoClickTitle"}"></h2>
        <span class="pill"></span>
        ${chat ? '<span id="activeRules" class="hero-sub"></span>' : ""}
      </div>
      <div class="metrics">
        <div class="metric-item"><b>0</b><span data-i18n="${chat ? "sentUnit" : "clicksUnit"}"></span></div>
        <div class="metric-sep" aria-hidden="true"></div>
        <div class="metric-item"><b class="timer">00:00</b><span class="caption" data-i18n="timeLabel"></span></div>
      </div>
    </div>`);
  box.querySelector("button.primary").onclick = () => send("toggle", {key});
  if (chat) continue;
  const speeds = [50, 100, 250, 500];
  const quickKeys = ["space", "enter", "e", "f", "1", "2", "tab", "up", "down"];
  $("#" + key + "Settings").innerHTML = `
    <h3><i data-icon="pulse"></i><span data-i18n="clickSettings"></span><small data-i18n="unlimitedHint"></small></h3>
    <div>
      <div class="choices" role="group" data-i18n-aria="clickModeLabel">
        <button type="button" data-click-mode="single" data-i18n="clickModeSingle"></button>
        <button type="button" data-click-mode="double" data-i18n="clickModeDouble"></button>
        <button type="button" data-click-mode="hold" data-i18n="clickModeHold"></button>
        <button type="button" data-click-mode="key" data-i18n="clickModeKey"></button>
      </div>
    </div>
    <div id="clickMouseChoices" class="choices" role="group" data-i18n-aria="clickMouseLabel">
      <button type="button" data-mouse="left" data-i18n="btnLeft"></button>
      <button type="button" data-mouse="right" data-i18n="btnRight"></button>
      <button type="button" data-mouse="middle" data-i18n="btnMiddle"></button>
    </div>
    <section id="clickKeySettings" class="click-key-settings" aria-labelledby="clickKeyLabel" hidden>
      <label for="clickKeyName" id="clickKeyLabel" data-i18n="clickKeyLabel"></label>
      <div class="click-key-chips" role="group" data-i18n-aria="clickKeyPresets">
        ${quickKeys.map(name => `<button type="button" data-click-key="${name}">${name}</button>`).join("")}
      </div>
      <input id="clickKeyName" type="text" data-field="click.key_name" data-i18n-ph="clickKeyPh"
             autocomplete="off" autocapitalize="off" spellcheck="false" aria-describedby="clickKeyError">
      <p id="clickKeyError" class="error" role="status" data-i18n="clickKeyInvalid" hidden></p>
    </section>
    <div class="choices">${speeds.map(n => `<button data-speed="${key}" value="${n}">${n}ms</button>`).join("")}</div>
    <div class="fields">${fields[key].map(([name, i18nKey, min, max]) =>
      `<label><span data-i18n="${i18nKey}"></span><input type="number" required data-field="${key}.${name}" min="${min}" max="${max}" step="1"></label>`).join("")}
      <label id="clickHoldDuration" hidden><span data-i18n="clickHoldMs"></span>
        <input type="number" required data-field="click.hold_duration_ms" min="20" max="10000" step="1">
      </label>
    </div>
    <section class="window-lock" aria-labelledby="windowLockTitle">
      <div class="window-lock-row">
        <h4 id="windowLockTitle"><i data-icon="shield"></i><span data-i18n="windowLockTitle"></span></h4>
        <label class="switch-row">
          <input type="checkbox" role="switch" data-field="click.window_lock_enabled">
          <span data-i18n="windowLockToggle"></span>
        </label>
      </div>
      <div class="window-lock-row">
        <input type="text" data-field="click.window_lock_app_id" maxlength="120"
               data-i18n-ph="windowLockPh" data-i18n-aria="windowLockTarget">
        <button id="scanNiriWindows" type="button" aria-controls="niriWindowsList" data-i18n="scanWindows"></button>
      </div>
      <div role="status">
        <p id="niriWindowsScanning" class="window-lock-status" data-i18n="scanningWindows" hidden></p>
        <p id="niriWindowsEmpty" class="window-lock-status" data-i18n="noWindowsFound" hidden></p>
      </div>
      <div id="niriWindowsList" class="niri-window-chips" hidden></div>
    </section>
    `;
}
$("#chatPause").onclick = () => send("pause_chat");
function renderIcons(root = document) {
  for (const icon of root.querySelectorAll("i[data-icon]")) {
    const path = icons[icon.dataset.icon];
    if (!path) continue;
    icon.innerHTML = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${path}"/></svg>`;
  }
}
renderIcons(document);
let jobsTimer, jobsSignature;
function renderJobs(data) {
  $("#recovery").hidden = !data.recovery;
  const signature = I18N.getLang() + data.active.join();
  if (jobsSignature === signature) return;
  jobsSignature = signature;
  const list = $("#jobList");
  list.replaceChildren();
  if (!data.active.length) list.textContent = I18N.t("jobsEmpty");
  for (const key of data.active) {
    const row = document.createElement("div");
    row.className = "actions";
    const open = document.createElement("button");
    open.textContent = I18N.t("nav" + key[0].toUpperCase() + key.slice(1));
    open.onclick = () => navigate(key);
    const stop = document.createElement("button");
    stop.textContent = I18N.t("stop");
    stop.onclick = () => send("jobs_stop", {key});
    row.append(open, stop);
    list.append(row);
  }
}
$("#recoverYes").onclick = () => send("jobs_recover", {restore:true});
$("#recoverNo").onclick = () => send("jobs_recover", {restore:false});

const dock = $(".glass-dock");
const dockIndicator = $(".dock-indicator");
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

function updateDockScrollFade() {
  const overflow = dock.scrollWidth - dock.clientWidth;
  const left = dock.scrollLeft;
  dock.toggleAttribute("data-fade-left", overflow > 0 && left > 0.5);
  dock.toggleAttribute("data-fade-right", overflow > 0 && overflow - left > 0.5);
}

function updateDockIndicator(immediate = false) {
  if (!immediate) scheduleDockUpdate();
  const active = dock.querySelector("button.active");
  if (!active) {
    dock.classList.remove("has-indicator");
    return;
  }

  const x = active.offsetLeft;
  const width = active.offsetWidth;
  const instant = immediate || !dock.classList.contains("has-indicator");
  dockIndicator.classList.toggle("instant", instant);
  dockIndicator.style.transform = `translate3d(${x}px, 0, 0)`;
  dockIndicator.style.width = `${width}px`;
  dock.classList.add("has-indicator");
  if (instant) {
    dockIndicator.getBoundingClientRect();
    dockIndicator.classList.remove("instant");
  }

  const padding = parseFloat(getComputedStyle(dock).paddingInlineStart);
  const start = dock.scrollLeft + padding;
  const end = dock.scrollLeft + dock.clientWidth - padding;
  if (x >= start && x + width <= end) return;

  const left = x < start || width > end - start ? x - padding : x + width - dock.clientWidth + padding;
  const still = instant || reducedMotion.matches || document.body.classList.contains("window-blurred");
  dock.scrollTo({left, behavior: still ? "auto" : "smooth"});
}

let dockUpdatePending = false;
let dockUpdateRaf = 0;
let dockIndicatorDirty = false;
function scheduleDockUpdate() {
  if (dockUpdatePending) return;
  dockUpdatePending = true;
  dockUpdateRaf = requestAnimationFrame(() => {
    dockUpdatePending = false;
    dockUpdateRaf = 0;
    if (dockIndicatorDirty) {
      dockIndicatorDirty = false;
      updateDockIndicator(true);
    }
    updateDockScrollFade();
  });
}

function scheduleDockIndicatorUpdate() {
  dockIndicatorDirty = true;
  scheduleDockUpdate();
}

window.addEventListener("resize", scheduleDockIndicatorUpdate);
const dockResizeObserver = typeof ResizeObserver !== "undefined"
  ? new ResizeObserver(scheduleDockIndicatorUpdate) : null;
if (dockResizeObserver) dockResizeObserver.observe(dock);
dock.addEventListener("scroll", scheduleDockUpdate, {passive: true});
dock.addEventListener("wheel", e => {
  if (e.ctrlKey || e.metaKey || Math.abs(e.deltaX) >= Math.abs(e.deltaY)) return;
  const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? dock.clientWidth : 1;
  const left = Math.max(0, Math.min(dock.scrollWidth - dock.clientWidth, dock.scrollLeft + e.deltaY * unit));
  if (left === dock.scrollLeft) return;
  e.preventDefault();
  dock.scrollLeft = left;
}, {passive: false});

function navigate(view) {
  clearInterval(jobsTimer);
  if (view === "log") {
    send("jobs_list");
    jobsTimer = setInterval(() => {
      if (!document.hidden && !document.body.classList.contains("window-blurred")) send("jobs_list");
    }, 1200);
  }
  if (current !== "log") previous = current;
  current = view;
  send("view", {view});
  for (const tab of all("article")) tab.hidden = tab.id !== view;
  for (const b of all("[data-view]")) b.classList.toggle("active", b.dataset.view === view);
  updateDockIndicator();
  if (lastState && model) render(lastState);
  if (view === "drop") localDrop.flush();
  if (view === "media") mediaStudio.flush();
  if (view === "ocr") screenOcr.flush();
  if (view === "vault") clipboardVault.flush();
  if (view === "niri") niriHub.flush();
  if (view === "drive") flushDriveDetails();
  if (view === "studio") flushStudioLanguage();
  if (view === "log") {
    logs();
    $('[data-view="log"]').classList.remove("unread");
  }
  $("main").scrollTop = 0;
}
for (const b of all("[data-view]")) b.onclick = () => navigate(b.dataset.view);
for (const id of ["restart", "check", "setup", "quit", "close"]) {
  $("#" + id).onclick = () => send(id);
}
$("#backendCheck").onclick = () => send("backend");
$("#testNotify").onclick = () => send("test_notify");
const channelLockInput = $("#channelLock");
const windowLockInput = $('[data-field="click.window_lock_app_id"]');
const windowLockToggle = $('[data-field="click.window_lock_enabled"]');
const clickKeyInput = $("#clickKeyName");
const clickKeyError = $("#clickKeyError");
const scanNiriWindows = $("#scanNiriWindows");
const niriWindowsList = $("#niriWindowsList");
scanNiriWindows.onclick = () => {
  scanNiriWindows.disabled = true;
  niriWindowsList.hidden = true;
  $("#niriWindowsEmpty").hidden = true;
  $("#niriWindowsScanning").hidden = false;
  send("list_niri_windows");
};
function renderNiriWindows(windows) {
  const chips = [];
  for (const {app_id, title, is_focused} of windows) {
    const target = app_id.trim() || title.trim();
    if (!target) continue;
    const chip = document.createElement("button");
    chip.type = "button";
    chip.textContent = target;
    chip.title = title || target;
    chip.classList.toggle("focused", is_focused);
    chip.onclick = () => {
      edit("click", "window_lock_app_id", target);
      windowLockInput.value = model.click.window_lock_app_id;
      windowLockToggle.checked = true;
      windowLockToggle.oninput();
    };
    chips.push(chip);
  }
  niriWindowsList.replaceChildren(...chips);
  niriWindowsList.hidden = chips.length === 0;
  $("#niriWindowsEmpty").hidden = chips.length > 0;
  $("#niriWindowsScanning").hidden = true;
  scanNiriWindows.disabled = false;
}

function setChannelLock(value) {
  channelLockInput.value = value;
  channelLockInput.oninput();
  channelLockInput.value = model.chat.target_channel_lock;
}
$("#lockCurrentChannel").onclick = () => setChannelLock(lastState.channel);
$("#clearChannelLock").onclick = () => setChannelLock("");
for (const b of all("[data-copy]")) b.onclick = () => send("copy", {text: $("#" + b.dataset.copy).textContent});
document.addEventListener("click", e => {
  const menu = $("#presetMenu");
  if (menu && menu.open && !menu.contains(e.target)) menu.open = false;
});
function edit(section, key, value) {
  let modelValue = value;
  if (section === "chat" && key === "stop_keywords") {
    modelValue = String(value).split("\n").slice(0, 50);
  } else if ((section === "chat" && key === "target_channel_lock") ||
             (section === "click" && key === "window_lock_app_id")) {
    modelValue = Array.from(value.trim()).slice(0, 120).join("");
  }
  if (section === "app") model[key] = modelValue;
  else model[section][key] = modelValue;
  send("edit", {section, key, value});
  if (section === "app" && key === "lang") {
    applyLanguage();
    return;
  }
  highlights();
  if (lastState && $("#presetMenu").open) renderStats(lastState);
  if (section === "chat" && (key === "stop_guard_enabled" || key === "stop_keywords")) {
    if (lastState && lastState.chat) delete lastState.chat.guard_stop;
    renderGuard(lastState);
  }
  if (section === "chat" && key === "target_channel_lock") {
    if (lastState) delete lastState.chat.channel_locked;
    renderChannelLock(lastState);
  }
}
function highlights() {
  for (const b of all("[data-scale]")) b.classList.toggle("active", Number(b.dataset.scale) === model.gdrive.scale_factor);
  document.body.dataset.theme = model.theme;
  $("#theme").selectedIndex = model.theme;
  for (const b of all("[data-theme-pick]")) {
    const active = Number(b.dataset.themePick) === model.theme;
    b.classList.toggle("active", active);
    b.setAttribute("aria-checked", String(active));
  }
  document.body.classList.toggle("solid", !model.glass);
  $("#glass").textContent = model.glass ? "Glass" : "Matte";
  $("#lang").textContent = (model.lang || "vi").toUpperCase();
  for (const b of all("[data-mouse]")) b.classList.toggle("active", model.click.button === b.dataset.mouse);
  $("#clickMouseChoices").hidden = model.click.mode === "key";
  $("#clickKeySettings").hidden = model.click.mode !== "key";
  $("#clickHoldDuration").hidden = model.click.mode !== "hold";
  for (const b of all("[data-click-mode], [data-click-key]")) {
    const active = b.dataset.clickMode === model.click.mode || b.dataset.clickKey === model.click.key_name;
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", String(active));
  }
  for (const b of all("[data-speed]")) {
    const k = b.dataset.speed;
    b.classList.toggle("active", model[k][fields[k][0][0]] === Number(b.value));
  }
}
function syncDefaultRuleCopy() {
  if (!model || (lastState && lastState.chat && lastState.chat.running)) return;
  const toEn = (model.lang || "vi") === "en";
  for (const rule of model.chat.rules) {
    const card = cards.get(rule.id);
    if (!card) continue;
    let nextName = rule.name;
    if (toEn) {
      nextName = nextName.replace(/^Tin nhắn (\d+)/, "Message $1").replace(/ · Bản sao/g, " · Copy");
    } else {
      nextName = nextName.replace(/^Message (\d+)/, "Tin nhắn $1").replace(/ · Copy/g, " · Bản sao");
    }
    if (nextName !== rule.name) {
      rule.name = nextName;
      const nameInput = card.querySelector('[data-key="name"]');
      if (nameInput) nameInput.value = nextName;
      send("edit", {section: "chat", id: rule.id, key: "name", value: nextName});
    }
    if (rule.messages.length === 1) {
      const msg = rule.messages[0].trim();
      const nextMsg = toEn && msg === "Xin chào mọi người!" ? "Hello everyone!" :
        !toEn && msg === "Hello everyone!" ? "Xin chào mọi người!" : null;
      if (nextMsg) {
        rule.messages = [nextMsg];
        const area = card.querySelector('[data-key="messages"]');
        if (area) area.value = nextMsg;
        const prev = card.querySelector(".preview span");
        if (prev) prev.textContent = nextMsg;
        send("edit", {section: "chat", id: rule.id, key: "messages", value: nextMsg});
      }
    }
  }
}
function backendText(backend) {
  if (backend.available) return I18N.t("backendReady", {backend: backend.backend || "ydotool"});
  if (backend.backend === "ydotool") return I18N.t("backendDaemonOff");
  return I18N.t("backendMissing");
}
function applyLanguage() {
  if (current === "workflow") send("flow_list");
  if (!model) return;
  const lang = model.lang || "vi";
  if (I18N.getLang() !== lang) {
    I18N.setLang(lang);
    I18N.apply(document);
    driveRecentDirty = studioLanguageDirty = true;
    localDrop.refreshI18n();
    mediaStudio.refreshI18n();
    screenOcr.refreshI18n();
    clipboardVault.refreshI18n();
    niriHub.refreshI18n();
  }
  syncPolicy();
  syncDefaultRuleCopy();
  highlights();
  scheduleDockIndicatorUpdate();
  if (cmdPalette.open) renderPalette();
  if (current === "drive") flushDriveDetails();
  if (current === "studio") flushStudioLanguage();
  if (current === "log") logs();
  if (lastState) render(lastState);
  else if (current === "chat") {
    renderGuard(null);
    renderChannelLock(null);
  }
}
function flushStudioLanguage() {
  if (!studioLanguageDirty) return;
  studioLanguageDirty = false;
  pdfStudio.refreshI18n();
}
$("#theme").onchange = e => edit("app", "theme", e.target.selectedIndex);
for (const b of all("[data-theme-pick]")) b.onclick = () => edit("app", "theme", Number(b.dataset.themePick));
$("#glass").onclick = () => edit("app", "glass", !model.glass);
$("#lang").onclick = () => edit("app", "lang", model.lang === "en" ? "vi" : "en");
function syncPolicy() {
  const profile = model.performance_profile;
  $("#policy").value = profile;
  $("#heavyWorkers").value = String(model.heavy_workers);
  document.body.classList.toggle("eco", profile === "eco");
  const hints = {eco: "policyEco", balanced: "policyBalanced", performance: "policyPerformance"};
  setText($("#policyHelp"), I18N.t(hints[profile]));
}
$("#policy").onchange = e => {
  edit("app", "performance_profile", e.target.value);
  syncPolicy();
};
$("#heavyWorkers").onchange = e => edit("app", "heavy_workers", Number(e.target.value));
$("#resetPolicy").onclick = () => {
  edit("app", "performance_profile", "balanced");
  edit("app", "heavy_workers", 0);
  syncPolicy();
};
$("#background").onchange = e => edit("app", "background", e.target.checked);
for (const b of all("[data-mouse]")) b.onclick = () => edit("click", "button", b.dataset.mouse);
for (const b of all("[data-click-mode]")) b.onclick = () => edit("click", "mode", b.dataset.clickMode);
function clearClickKeyError() {
  clickKeyError.hidden = true;
  clickKeyInput.removeAttribute("aria-invalid");
}
function setClickKey(name) {
  clearClickKeyError();
  clickKeyInput.value = name;
  if (name !== model.click.key_name) edit("click", "key_name", name);
}
for (const b of all("[data-click-key]")) b.onclick = () => setClickKey(b.dataset.clickKey);
clickKeyInput.oninput = clearClickKeyError;
clickKeyInput.onblur = () => {
  const raw = clickKeyInput.value.trim().toLowerCase();
  if (Object.hasOwn(model.click_key_names, raw)) {
    setClickKey(model.click_key_names[raw]);
  } else {
    clickKeyInput.setAttribute("aria-invalid", "true");
    clickKeyError.hidden = false;
  }
};
clickKeyInput.onkeydown = e => {
  if (e.key === "Enter" && !e.isComposing) clickKeyInput.blur();
};
for (const b of all("[data-speed]")) b.onclick = () => {
  const k = b.dataset.speed;
  const input = $(`[data-field="${k}.${fields[k][0][0]}"]`);
  input.value = b.value;
  input.oninput();
};
for (const input of all("[data-field]")) {
  if (input === clickKeyInput) continue;
  const [section, key] = input.dataset.field.split(".");
  input.oninput = () => {
    if (input.type === "number" && (!input.value || !input.validity.valid)) return;
    edit(section, key, input.type === "checkbox" ? input.checked :
      input.type === "number" ? input.valueAsNumber : input.value);
  };
  if (input.type === "number" || input === channelLockInput || input === windowLockInput) {
    input.onblur = () => input.value = model[section][key];
  }
}
function planTimes() {
  const stamp = id => $(id).value ? new Date($(id).value).getTime() / 1000 : 0;
  return {start: stamp("#planStart"), end: stamp("#planEnd")};
}
const planAction = (op, extra = {}) => send("chat_plan", {op, ...extra});
let timelineRows;
function hideTimeline() { timelineRows = null; $("#planResults").hidden = true; }
$("#chat").addEventListener("input", hideTimeline);
$("#planClear").onclick = () => {
  $("#planStart").value = $("#planEnd").value = "";
  hideTimeline();
};
$("#planCheck").onclick = () => {
  hideTimeline();
  planAction("preview");
};
$("#planSave").onclick = () => planAction("save", {id: $("#planSource").value, name: $("#planName").value});
$("#planInsert").onclick = () => planAction("insert", {id: $("#planSource").value, name: $("#planTemplates").value});
$("#planForget").onclick = () => planAction("forget", {name: $("#planTemplates").value});
$("#planExport").onclick = () => planAction("export");
$("#planImport").onclick = () => planAction("import", {raw: $("#planRaw").value});
function setupPlan(data) {
  hideTimeline();
  const source = $("#planSource"), templates = $("#planTemplates");
  const selected = source.value;
  source.replaceChildren(...data.chat.rules.map(r => new Option(r.name, r.id)));
  if (data.chat.rules.some(r => r.id === selected)) source.value = selected;
  const names = Object.keys(data.chat.templates || {});
  templates.replaceChildren(...names.map(n => new Option(n, n)));
  $("#planInsert").disabled = $("#planForget").disabled = !names.length;
  if (names.includes($("#planName").value.trim())) {
    templates.value = $("#planName").value.trim();
    $("#planName").value = "";
  }
}
function showTimeline(rows) {
  timelineRows = rows;
  $("#planTimeline").replaceChildren(...rows.map(row => {
    const li = document.createElement("li");
    const at = document.createElement("time"), name = document.createElement("strong");
    at.textContent = new Date(row.at * 1000).toLocaleString();
    name.textContent = row.name;
    li.append(at, name, document.createTextNode(row.text));
    return li;
  }));
  $("#planResults").hidden = false;
}
let movingRule = null;
function wireRuleOrder(card, id, index) {
  const grip = card.querySelector(".ruleGrip");
  const move = target => {
    if (target >= 0 && target < cards.size && !lastState?.chat.running)
      planAction("move", {id, index: target});
  };
  card.querySelector(".ruleUp").onclick = () => move(index - 1);
  card.querySelector(".ruleDown").onclick = () => move(index + 1);
  grip.ondragstart = e => {
    if (lastState?.chat.running) return e.preventDefault();
    movingRule = id;
    e.dataTransfer.setData("application/x-chat-rule", id);
  };
  grip.ondragend = () => { movingRule = null; };
  card.ondragover = e => {
    if (movingRule && movingRule !== id) {
      e.preventDefault();
      card.classList.add("ruleTarget");
    }
  };
  card.ondragleave = () => card.classList.remove("ruleTarget");
  card.ondrop = e => {
    if (!movingRule) return;
    e.preventDefault();
    card.classList.remove("ruleTarget");
    if (movingRule !== id) planAction("move", {id: movingRule, index});
    movingRule = null;
  };
}

const cards = new Map();
$("#addRule").onclick = () => send("rule", {op: "add"});
function buildRules(rules) {
  const old = new Map(cards);
  cards.clear();
  const parent = $("#rules");
  const ids = new Set(rules.map(r => r.id));
  for (const [id, el] of old) if (!ids.has(id)) el.remove();
  for (const rule of rules) {
    const id = rule.id;
    const card = old.get(id) || $("#ruleTemplate").content.firstElementChild.cloneNode(true);
    const find = q => card.querySelector(q);
    cards.set(id, card);
    wireRuleOrder(card, id, cards.size - 1);
    const pos = cards.size - 1;
    if (parent.children[pos] !== card) parent.insertBefore(card, parent.children[pos] || null);
    setText(find(".preview span"), rule.preview || "");
    const speeds = [...card.querySelectorAll(".speeds button")];
    const highlight = () => {
      for (const b of speeds) b.classList.toggle("active", parseInt(b.textContent) === rule.interval_sec);
    };
    for (const input of card.querySelectorAll("[data-key]")) {
      const key = input.dataset.key;
      if (input.type === "checkbox") input.checked = rule[key];
      else {
        const value = key === "messages" ? rule[key].join("\n") : String(rule[key]);
        if (input.value !== value) input.value = value;
      }
      input.oninput = () => {
        if (!input.validity.valid) return;
        const value = input.type === "checkbox" ? input.checked :
          input.type === "number" ? input.valueAsNumber : input.value;
        if (key === "name") $("#planSource").options[rules.indexOf(rule)].text = value;
        rule[key] = key === "messages" ? value.split("\n") : value;
        send("edit", {section: "chat", id, key, value});
        highlight();
        if (lastState) renderRules(lastState);
      };
      if (input.type === "number") input.onblur = () => input.value = rule[key];
    }
    for (const b of speeds) b.onclick = () => {
      const input = find('[data-key="interval_sec"]');
      input.value = parseInt(b.textContent);
      input.oninput();
    };
    for (const b of card.querySelectorAll(".tokens button")) b.onclick = () => {
      const text = find("textarea");
      text.setRangeText(b.textContent, text.selectionStart, text.selectionEnd, "end");
      text.focus();
      text.oninput();
    };
    find(".preview").onclick = () => send("reroll_preview", {id});
    find(".test").onclick = () => send("test", {id});
    find(".duplicate").onclick = () => send("rule", {op: "duplicate", id});
    find(".remove").onclick = () => send("rule", {op: "delete", id});
    highlight();
  }
  renderIcons($("#rules"));
  I18N.apply($("#rules"));
}
function renderChannelLock(s) {
  const running = !!s?.chat.running;
  const status = running ? s.chat.channel_locked : null;
  channelLockInput.disabled = running;
  $("#lockCurrentChannel").disabled = running || !s?.channel;
  $("#clearChannelLock").disabled = running || !model.chat.target_channel_lock;
  const pill = $("#channelLockPill");
  pill.hidden = !status;
  const detail = status?.detail || "";
  if (pill.title !== detail) pill.title = detail;
  setText(pill, status ? I18N.t("channelLockWaiting") : "");
}
let lastGuardKey = null, lastGuardFeedback = {valid: 0, invalid: []};
function guardRegexFeedback(keywords) {
  const cacheKey = keywords.join("\0");
  if (cacheKey === lastGuardKey) return lastGuardFeedback;
  let valid = 0;
  const invalid = [];
  for (const keyword of keywords) {
    let expr, flags;
    if (keyword.slice(0, 3).toLowerCase() === "re:") {
      expr = keyword.slice(3);
      flags = "i";
    } else if (keyword.startsWith("/")) {
      const delimiter = keyword.lastIndexOf("/");
      expr = keyword.slice(1, delimiter);
      flags = keyword.slice(delimiter + 1);
    } else {
      continue;
    }
    if (!expr || Array.from(expr).length > 200 || /[^ims]/.test(flags)) {
      invalid.push(keyword);
      continue;
    }
    try {
      new RegExp(expr, [...new Set(flags)].join(""));
      valid++;
    } catch {
      invalid.push(keyword);
    }
  }
  lastGuardKey = cacheKey;
  lastGuardFeedback = {valid, invalid};
  return lastGuardFeedback;
}

function renderGuard(s) {
  if (!model || !model.chat) return;
  const running = !!(s && s.chat && s.chat.running);
  const guardStop = !running && s && s.chat ? s.chat.guard_stop : null;
  const enabled = !!model.chat.stop_guard_enabled;
  const keywords = (model.chat.stop_keywords || []).map(k => String(k).trim()).filter(Boolean);
  const count = keywords.length;
  $("#guardEnabled").disabled = running;
  $("#guardKeywords").disabled = running;
  const pill = $("#guardState");
  if (guardStop) {
    setText(pill, I18N.t("guardStoppedPill"));
    setClass(pill, "pill error");
  } else if (enabled && count > 0) {
    setText(pill, I18N.t("guardOn", {n: count}));
    setClass(pill, "pill ok");
  } else {
    setText(pill, I18N.t("guardOff"));
    setClass(pill, "pill");
  }
  const {valid, invalid} = guardRegexFeedback(keywords);
  const regexHint = $("#guardRegexHint");
  const feedback = [
    valid ? I18N.t("guardRegexCount", {n: valid}) : "",
    invalid.length ? I18N.t("guardRegexInvalid", {patterns: invalid.join(", ")}) : "",
  ].filter(Boolean).join(" ");
  regexHint.hidden = !feedback;
  regexHint.classList.toggle("error", invalid.length > 0);
  setText(regexHint, feedback);

  const alertBox = $("#guardAlert");
  if (guardStop) {
    alertBox.hidden = false;
    setText(alertBox, I18N.t("guardStoppedBanner", {
      keyword: guardStop.keyword || "",
      snippet: guardStop.snippet || "",
    }));
  } else {
    alertBox.hidden = true;
    setText(alertBox, "");
  }
}

function countActiveRules(s) {
  const rules = model.chat.rules;
  if (!s.chat.running) {
    return rules.filter(rule => rule.enabled && rule.messages.some(m => m.trim())).length;
  }
  const pending = new Set((s.chat.rules || []).filter(rule => !rule.done).map(rule => rule.id));
  return rules.filter(rule => pending.has(rule.id)).length;
}

function renderRules(s) {
  const chat = s.chat;
  setDisabled($("#planControls"), chat.running);
  const rows = chat.rules || [];
  setText($("#planStats"), chat.waiting > 0 ? I18N.t("planWait", {n: Math.ceil(chat.waiting)}) :
    I18N.t("planStats", {n: chat.count, done: rows.filter(r => r.done).length,
      total: rows.length || countActiveRules(s), errors: chat.errors || 0}));
  $("#chat .primary").disabled = s.testing || s.connecting === "restart";
  const live = new Map((chat.rules || []).map(r => [r.id, r]));
  for (const rule of model.chat.rules) {
    const card = cards.get(rule.id), item = live.get(rule.id);
    const ready = rule.enabled && rule.messages.some(m => m.trim());
    const badge = card.querySelector(".pill");
    const paused = ready && chat.running && chat.paused && !item?.done;
    setText(badge, !rule.enabled ? I18N.t("ruleDisabled") : !ready ? I18N.t("ruleEmpty") :
      item ? I18N.t("ruleCounter", {
        n: item.sent_count,
        state: item.queued && chat.running ? I18N.t("planQueue") : item.done ? I18N.t("stateComplete") :
          paused ? I18N.t("statePaused") : chat.running ? item.next_in_sec.toFixed(1) + " s" : I18N.t("ruleStopped"),
      }) : I18N.t(paused ? "statePaused" : "stateReady"));
    badge.classList.toggle("paused", !!paused);
    badge.classList.toggle("ok", !!(chat.running && !paused && item && !item.done));
    const locks = [chat.running, !!s.testing, !!s.connecting, ready, cards.size === 1].join(",");
    if (card.dataset.locks === locks) continue;
    card.dataset.locks = locks;
    for (const input of card.querySelectorAll("button,input,textarea")) input.disabled = chat.running;
    card.querySelector(".test").disabled = s.testing || !!s.connecting || chat.running || !ready;
    card.querySelector(".remove").disabled = chat.running || cards.size === 1;
  }
  $("#addRule").disabled = chat.running;
  $("#chat .hero input[data-field='chat.max_duration_min']").disabled = chat.running;
  setText($("#activeRules"), I18N.t("activeRulesCount", {n: countActiveRules(s)}));
  const upcoming = chat.upcoming || "";
  const chatCaption = $("#chat .hero .caption");
  if (chatCaption.title !== upcoming) chatCaption.title = upcoming;
}
let downloading = false;
$("#url").oninput = () => send("identify", {raw: $("#url").value});
$("#paste").onclick = () => send("paste");
$("#download").onclick = () => send(downloading ? "cancel" : "drive",
  {raw: $("#url").value, filename: $("#filename").value, page_range: $("#drivePageRange").value});
for (const b of all("[data-scale]")) b.onclick = () => edit("gdrive", "scale_factor", Number(b.dataset.scale));
function renderFileId() {
  const {count, first, invalid} = fileIdRaw;
  $("#fileId").hidden = !$("#url").value.trim();
  if (invalid || !count) $("#fileId").textContent = I18N.t("invalidLink");
  else if (count === 1) $("#fileId").textContent = "ID · " + first;
  else $("#fileId").textContent = I18N.t("driveQueueCount", {n: count});
}
function driveStateLabel(d) {
  if (d.running) return I18N.t("stateDownloading");
  const key = {complete: "stateComplete", error: "stateError", cancelled: "stateCancelled"}[d.result];
  return I18N.t(key || "stateReady");
}
function driveProgress(d, separator = "/") {
  const pages = (d.current_page || 0) + separator + (d.total_pages || 0);
  return d.queue_total > 1 ? `#${d.queue_index}/${d.queue_total} · ${pages}` : pages;
}
function renderDrivePill(d) {
  const pill = $("#drivePill");
  pill.hidden = !d.running;
  if (d.running) setText(pill, "Drive · " + driveProgress(d));
}
let lastDriveLocked = null;
function renderDrive(d) {
  downloading = !!d.running;
  const pill = $("#drive .hero .pill");
  setText(pill, driveStateLabel(d));
  setClass(pill, "pill " + (downloading || d.result === "complete" ? "ok" : d.result === "error" ? "error" : ""));
  setText($("#drive .metrics b"), driveProgress(d, d.queue_total > 1 ? "/" : " / "));
  setText($("#stage"), d.stage || I18N.t("driveIdleStage"));
  setText($("#doc"), d.doc_name || "");
  const track = $("#drive .track div");
  const width = (d.total_pages ? 100 * d.current_page / d.total_pages : 0) + "%";
  if (track.style.width !== width) track.style.width = width;
  const downloadBtn = $("#download");
  setText(downloadBtn, I18N.t(downloading ? "cancel" : "downloadPdf"));
  downloadBtn.classList.toggle("stop", downloading);
  if (lastDriveLocked !== downloading) {
    lastDriveLocked = downloading;
    for (const el of all("#url,#paste,#drive .options input,#drive .options button")) el.disabled = downloading;
  }
}
function recent(items) {
  $("#recent").replaceChildren();
  if (!items.length) $("#recent").textContent = I18N.t("noRecent");
  items.forEach((item, index) => {
    const row = document.createElement("div");
    row.className = "actions recent";
    const title = document.createElement("span");
    title.textContent = I18N.t("recentRow", {name: item.name, pages: item.pages, size: item.size_mb});
    title.title = item.path;
    row.append(title);
    for (const folder of [false, true]) {
      const b = document.createElement("button");
      b.textContent = I18N.t(folder ? "openFolder" : "openPdf");
      b.onclick = () => send("open", {index, folder});
      row.append(b);
    }
    const studio = document.createElement("button");
    studio.textContent = I18N.t("editInStudio");
    studio.onclick = () => {
      navigate("studio");
      send("pdf_add_paths", {paths: [item.path]});
    };
    const toPhone = document.createElement("button");
    toPhone.textContent = I18N.t("sendToPhone");
    toPhone.onclick = () => send("drop_share_paths", {paths: [item.path]});
    row.append(studio, toPhone);
    $("#recent").append(row);
  });
}
function flushDriveDetails() {
  if (fileIdRaw !== undefined) renderFileId();
  if (driveRecentDirty && model) {
    driveRecentDirty = false;
    recent(model.gdrive.recent_downloads);
  }
}
// Only transient controls belong here. Native settings, queues, counters and
// results arrive through the normal ready handshake. Never copy passwords.
const sessionFields = [
  "planStart", "planEnd", "planSource", "planTemplates", "planName", "planRaw",
  "url", "filename", "drivePageRange", "pageRange", "pdfName", "splitSize",
  "pdfPageNumbers", "pdfWatermark", "pdfFolder", "dropTextInput",
  "mediaStart", "mediaEnd", "mediaMute", "vaultSearch", "vaultSnippetTitle",
  "vaultSnippetTag", "vaultSnippetBody", "niriWsName", "niriSearch",
  "niriMacroName", "niriMacroWs", "niriMacroApp", "niriMacroCmd", "filter",
];
const editedFields = new WeakSet();
document.addEventListener("input", event => editedFields.add(event.target));
function suspendSession() {
  // Inactive tools may not have populated their required inputs yet.
  if (!model || movingRule || $("dialog[open], [aria-invalid=true]") ||
      all("input:invalid").some(input => editedFields.has(input))) return null;
  const studio = pdfStudio.suspend();
  if (!studio) return null;
  const fields = {};
  for (const id of sessionFields) {
    const input = document.getElementById(id);
    fields[id] = input.type === "checkbox" ? input.checked : input.value;
  }
  const scroll = {};
  for (const node of all("[id], main, .glass-dock")) {
    if (node.scrollTop || node.scrollLeft)
      scroll[node.id || (node === dock ? "dock" : "main")] = [node.scrollLeft, node.scrollTop];
  }
  return {
    current, previous, fields, scroll, studio, library: $("#chatPlan details").open,
    timeline: $("#planResults").hidden ? null : timelineRows,
    vault: clipboardVault.suspend(), niri: niriHub.suspend(),
    media: mediaStudio.suspend(), ocr: screenOcr.suspend(),
  };
}

function restoreSession({session, pages, showDrop}) {
  pdfStudio.restore(session.studio, pages);
  for (const id of sessionFields) {
    const input = document.getElementById(id);
    if (input.type === "checkbox") input.checked = session.fields[id];
    else input.value = session.fields[id];
  }
  $("#chatPlan details").open = session.library;
  if (session.timeline) showTimeline(session.timeline);
  if ($("#url").value) $("#url").oninput();
  clipboardVault.restore(session.vault);
  niriHub.restore(session.niri);
  mediaStudio.restore(session.media);
  screenOcr.restore(session.ocr);
  navigate(showDrop ? "drop" : session.current);
  previous = session.previous;
  send("restored");
  if (!showDrop) requestAnimationFrame(() => {
    if (current !== session.current) return;
    for (const [id, [x, y]] of Object.entries(session.scroll)) {
      const node = id === "dock" ? dock : id === "main" ? $("main") : document.getElementById(id);
      node?.scrollTo(x, y);
    }
  });
}

function form(data) {
  if (model && model.active !== data.active) {
    $("#planClear").click();
    $("#planRaw").value = $("#planName").value = "";
  }
  model = data;
  clearClickKeyError();
  driveRecentDirty = true;
  setupPlan(data);
  buildRules(data.chat.rules);
  $("#theme").selectedIndex = data.theme;
  $("#background").checked = data.background;
  $("#activePresetLabel").textContent = data.active;
  for (const input of all("[data-field]")) {
    const [section, key] = input.dataset.field.split(".");
    const value = data[section][key];
    if (input.type === "checkbox") input.checked = value;
    else input.value = Array.isArray(value) ? value.join("\n") : value;
  }
  $("#profiles").replaceChildren(...data.names.map(name => {
    const b = document.createElement("button");
    b.textContent = b.title = name;
    b.classList.toggle("active", name === data.active);
    b.onclick = () => {
      $("#presetMenu").open = false;
      send("preset", {op: "switch", name});
    };
    return b;
  }));
  applyLanguage();
}
const dialog = $("#presetDialog");
for (const [id, op, key] of [["add", "duplicate", "dlgDup"], ["rename", "rename", "dlgRen"], ["delete", "delete", "dlgDel"]]) {
  $("#" + id).onclick = () => {
    $("#presetMenu").open = false;
    operation = op;
    $("#heading").textContent = I18N.t(key);
    $("#hint").textContent = model.active;
    $("#name").hidden = op === "delete";
    $("#name").value = op === "rename" ? model.active : "";
    $("#confirm").textContent = I18N.t(op === "delete" ? "delete" : "save");
    dialog.showModal();
    if (op !== "delete") $("#name").select();
  };
}
$("#cancel").onclick = () => dialog.close();
$("form").onsubmit = e => {
  e.preventDefault();
  const name = $("#name").value.trim();
  if (operation !== "delete" && (!name || model.names.includes(name))) {
    $("#hint").textContent = I18N.t("dlgErr");
    return;
  }
  send("preset", {op: operation, name});
  dialog.close();
};

const cmdPalette = $("#cmdPalette");
const cmdInput = $("#cmdInput");
const cmdList = $("#cmdList");
const cmdEmpty = $("#cmdEmpty");
let paletteResults = [];
let paletteSelection = -1;

const CMD_ALIASES = {
  navDrive: "pdf google drive download",
  navStudio: "pdf merge split rotate watermark password",
  dropNavTitle: "qr wifi lan share phone",
  navMedia: "image photo video audio ffmpeg compress",
  cmdGoOcr: "snip screenshot capture tesseract text",
  navVault: "clipboard history snippet pin",
  navNiriHub: "workspace window macro wayland compositor",
  cmdOcrSnip: "screenshot region snip capture",
  cmdOcrFullscreen: "screenshot monitor screen capture",
  cmdToggleDrop: "qr wifi share",
  cmdToggleGlass: "blur matte transparency appearance",
  cmdThemePrefix: "color dark light matcha nordic",
};

function buildCommands() {
  const alternateLang = I18N.getLang() === "vi" ? "en" : "vi";
  const command = (group, key, run, vars) => ({
    group,
    label: I18N.t(key, vars),
    keywords: [I18N.t(key, vars, alternateLang), CMD_ALIASES[key] || ""].filter(Boolean).join(" "),
    run,
  });
  const actions = (key, run) => command("cmdGroupActions", key, run);
  const commands = all("[data-view]").map(tab =>
    command("cmdGroupNav", tab.dataset.view === "ocr" ? "cmdGoOcr" : tab.dataset.i18n,
      () => navigate(tab.dataset.view)));
  commands.push(actions("cmdToggleChat", () => send("toggle", {key: "chat"})));
  if (lastState?.chat?.running) {
    commands.push(actions(lastState.chat.paused ? "cmdResumeChat" : "cmdPauseChat", () => send("pause_chat")));
  }
  commands.push(
    actions("cmdToggleClick", () => send("toggle", {key: "click"})),
    actions("cmdToggleDrop", () => $("#dropToggle").click()),
    actions("cmdPickStudio", () => {
      navigate("studio");
      send("pdf_pick_files");
    }),
    actions("cmdPickMedia", () => mediaStudio.open("mediaAdd")),
    actions("cmdRunMedia", () => mediaStudio.open("mediaRun")),
    actions("mediaToDrop", () => mediaStudio.open("mediaToDrop")),
    actions("mediaToStudio", () => mediaStudio.open("mediaToStudio")),
    actions("cmdOcrSnip", () => screenOcr.open("ocrSnip")),
    actions("cmdOcrFullscreen", () => screenOcr.open("ocrFullscreen")),
    actions("cmdOcrClipboard", () => screenOcr.open("ocrClipboard")),
    actions("cmdVaultCapture", () => clipboardVault.open("vaultCapture")),
    actions("cmdNiriRefresh", () => niriHub.open("niriRefresh")),
    actions("cmdNiriOverview", () => send("niri_action", {name: "toggle-overview"})),
    actions("cmdNiriCenterCol", () => send("niri_action", {name: "center-column"})),
    actions("cmdNiriMaxCol", () => send("niri_action", {name: "maximize-column"})),
  );
  if (model) {
    commands.push(
      actions("cmdToggleGlass", () => $("#glass").click()),
      actions("cmdToggleLang", () => $("#lang").click()),
      actions("cmdToggleBg", () => $("#background").click()),
    );
  }
  commands.push(
    actions("cmdClearLogs", () => $("#clear").click()),
    actions("cmdQuit", () => $("#quit").click()),
  );
  if (model) {
    commands.push(...[...$("#theme").options].map((option, index) =>
      command("cmdGroupThemes", "cmdThemePrefix", () => edit("app", "theme", index), {name: option.text})));
    commands.push(...model.names.map(name =>
      command("cmdGroupPresets", "cmdSwitchPreset", () => send("preset", {op: "switch", name}), {name})));
  }
  return commands;
}

function selectCommand(index, reveal = false) {
  cmdList.querySelector('[aria-selected="true"]')?.setAttribute("aria-selected", "false");
  paletteSelection = index;
  const option = document.getElementById(`cmd-option-${index}`);
  if (!option) {
    cmdInput.removeAttribute("aria-activedescendant");
    return;
  }
  option.setAttribute("aria-selected", "true");
  cmdInput.setAttribute("aria-activedescendant", option.id);
  if (reveal) option.scrollIntoView({block: "nearest", inline: "nearest"});
}

function renderPalette() {
  paletteResults = filterCommands(buildCommands(), cmdInput.value);
  const groups = new Map();
  for (const [index, command] of paletteResults.entries()) {
    if (!groups.has(command.group)) {
      const group = document.createElement("div");
      const heading = document.createElement("div");
      heading.className = "cmd-group-heading";
      heading.id = `cmd-heading-${command.group}`;
      heading.textContent = I18N.t(command.group);
      group.setAttribute("role", "group");
      group.setAttribute("aria-labelledby", heading.id);
      group.append(heading);
      groups.set(command.group, group);
    }
    const option = document.createElement("div");
    option.className = "cmd-option";
    option.id = `cmd-option-${index}`;
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", "false");
    option.textContent = command.label;
    option.onclick = () => runCommand(index);
    groups.get(command.group).append(option);
  }
  cmdList.replaceChildren(...groups.values());
  cmdList.scrollTop = 0;
  cmdEmpty.hidden = paletteResults.length > 0;
  cmdInput.setAttribute("aria-expanded", String(cmdPalette.open && cmdEmpty.hidden));
  selectCommand(paletteResults.length ? 0 : -1);
}

function openPalette() {
  if (cmdPalette.open || dialog.open || $("#studioLightbox").open) return;
  $("#presetMenu").open = false;
  cmdInput.value = "";
  cmdPalette.showModal();
  renderPalette();
}

function closePalette() {
  cmdInput.setAttribute("aria-expanded", "false");
  cmdInput.removeAttribute("aria-activedescendant");
  cmdPalette.close();
}

function runCommand(index) {
  const command = paletteResults[index];
  if (!command) return;
  closePalette();
  command.run();
}

$("#cmdTrigger").onclick = openPalette;
cmdInput.oninput = renderPalette;
cmdPalette.addEventListener("cancel", e => {
  e.preventDefault();
  closePalette();
});
function isPaletteBackdrop(e) {
  if (e.target !== cmdPalette) return false;
  const {top, right, bottom, left} = cmdPalette.getBoundingClientRect();
  return e.clientX < left || e.clientX > right || e.clientY < top || e.clientY > bottom;
}
let startedOnBackdrop = false;
cmdPalette.addEventListener("pointerdown", e => { startedOnBackdrop = isPaletteBackdrop(e); });
cmdPalette.addEventListener("click", e => {
  if (startedOnBackdrop && isPaletteBackdrop(e)) closePalette();
});
cmdPalette.addEventListener("keydown", e => {
  if (e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === "Escape") closePalette();
  else if (e.key === "Enter") {
    if (!e.repeat) runCommand(paletteSelection);
  } else if (["ArrowDown", "ArrowUp"].includes(e.key)) {
    const count = paletteResults.length;
    const step = e.key === "ArrowDown" ? 1 : -1;
    if (count) selectCommand((paletteSelection + step + count) % count, true);
  } else return;
  e.preventDefault();
});

function renderHero(key, v) {
  let refs = heroEls.get(key);
  if (!refs) {
    const hero = $("#" + key + " .hero");
    refs = {
      count: hero.querySelector(".metrics b"),
      timer: hero.querySelector(".timer"),
      caption: hero.querySelector(".caption"),
      pill: hero.querySelector(".pill"),
      pause: key === "chat" ? hero.querySelector("#chatPause") : null,
      track: hero.querySelector(".track div"),
      primary: hero.querySelector("button.primary"),
    };
    heroEls.set(key, refs);
  }
  const waiting = v.running && v.remaining > 0;
  const paused = v.running && v.paused;
  const windowPaused = key === "click" && v.running && v.window_paused;
  setText(refs.count, String(v.count));
  setText(refs.timer, !v.running ? "00:00" : waiting ? v.remaining.toFixed(1) + " s" : v.timer);
  setText(refs.caption, waiting ? (key === "chat" ? v.upcoming || I18N.t("nextMsgLabel") : I18N.t("startInLabel")) : I18N.t("timeLabel"));
  setText(refs.pill, I18N.t(windowPaused ? "stateWindowPaused" : paused ? "statePaused" : v.error ? "stateError" :
    !v.running ? "stateIdle" : waiting ? "stateCountdown" : "stateRunning"));
  const pillClass = "pill " + (paused || windowPaused ? "paused" : v.error ? "error" : v.running ? "ok" : "");
  if (refs.pill.className !== pillClass) refs.pill.className = pillClass;
  if (refs.pause) {
    refs.pause.hidden = !v.running;
    refs.pause.disabled = v.waiting > 0;
    setText(refs.pause, I18N.t(paused ? "resume" : "pause"));
  }
  const width = (v.running ? v.progress * 100 : 0) + "%";
  if (refs.track.style.width !== width) refs.track.style.width = width;
  setText(refs.primary, I18N.t(v.running ? "stop" : "start"));
  refs.primary.classList.toggle("stop", v.running);
}
function render(s) {
  const chatChanged = lastState?.chat.running !== s.chat.running || lastState?.chat.paused !== s.chat.paused;
  lastState = s;
  if (chatChanged && cmdPalette.open) renderPalette();
  renderDrivePill(s.gdrive);
  const locked = s.busy || !!s.connecting;
  for (const b of all("#profiles button,#add,#rename,#delete")) setDisabled(b, locked);
  setDisabled($("#delete"), locked || model.names.length === 1);
  if ($("#presetMenu").open) renderStats(s);

  if (current === "chat") {
    const channelText = s.channel || I18N.t("notConnected");
    const channelEl = $("#channel");
    setText($("#cdp"), I18N.t(s.channel ? "cdpOnline" : "cdpOffline"));
    setText(channelEl, channelText);
    if (channelEl.title !== channelText) channelEl.title = channelText;
    channelEl.classList.toggle("ok", !!s.channel);
    $("#cdp").classList.toggle("ok", !!s.channel);
    const restartBtn = $("#restart");
    setDisabled(restartBtn, s.chat.running || !!s.connecting || s.testing);
    setText(restartBtn, I18N.t(s.connecting === "restart" ? "restartingCdp" : "restartCdp"));
    const checkBtn = $("#check");
    setDisabled(checkBtn, !!s.connecting || s.testing);
    setText(checkBtn, I18N.t(s.connecting === "check" ? "checkingCdp" : "checkCdp"));
    renderHero("chat", s.chat);
    renderChannelLock(s);
    renderRules(s);
    renderGuard(s);
  } else if (current === "click") {
    const backend = s.backend;
    const backendEl = $("#backend");
    setText(backendEl, backend.available ? backend.backend : I18N.t("clickOffline"));
    backendEl.classList.toggle("ok", backend.available);
    setText($("#detail"), backendText(backend));
    setHidden($("#setup"), backend.available);
    renderHero("click", s.click);
  } else if (current === "drive") {
    renderDrive(s.gdrive);
  }
}
function fitPresetMenu() {
  const menu = $("#presetMenu");
  if (!menu.open) return;
  const panel = menu.querySelector(".popover-panel");
  const anchor = menu.getBoundingClientRect();
  panel.style.left = Math.min(0, innerWidth - anchor.left - panel.offsetWidth - 12) + "px";
  panel.style.maxHeight = Math.max(100, innerHeight - anchor.bottom - 20) + "px";
}
window.addEventListener("resize", fitPresetMenu);
$("#presetMenu").addEventListener("toggle", () => {
  fitPresetMenu();
  if ($("#presetMenu").open && lastState) renderStats(lastState);
});
let lastStatsSignature = "";
function renderStats(s) {
  const stats = [
    [I18N.t("statProfile"), model.active],
    [I18N.t("statVesktop"), s.channel || I18N.t("notConnected")],
    [I18N.t("statAutoChat"), I18N.t("statChatVal", {
      rules: I18N.t("activeRulesCount", {n: countActiveRules(s)}), n: s.chat.count,
    })],
    [I18N.t("statAutoClick"), I18N.t("statClickVal", {ms: model.click.interval_ms, n: s.click.count})],
    [I18N.t("statDrive"), driveStateLabel(s.gdrive)],
    [I18N.t("statDrop"), s.drop && s.drop.running ? I18N.t("dropHeaderPill", {n: s.drop.received || 0}) : I18N.t("stateIdle")],
    [I18N.t("statIpc"), I18N.t(s.ipc ? "ipcActive" : "ipcOffline")],
  ];
  const signature = stats.map(([label, value]) => `${label}\0${value}`).join("\x01");
  if (signature === lastStatsSignature) return;
  lastStatsSignature = signature;
  $("#stats").replaceChildren(...stats.flatMap(([label, value]) => {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = label;
    dd.textContent = dd.title = value;
    return [dt, dd];
  }));
}
function logs() {
  if (current !== "log" || logFilterTimer !== null) return;
  const filter = $("#filter").value.toLowerCase();
  const lang = I18N.getLang();
  if (renderedLogVersion === logVersion && renderedLogFilter === filter && renderedLogLang === lang) return;
  $("#lines").textContent = historyItems.slice().reverse().map(([time, text]) => time + "  " + text)
    .filter(line => line.toLowerCase().includes(filter)).join("\n") || I18N.t("noLogs");
  renderedLogVersion = logVersion;
  renderedLogFilter = filter;
  renderedLogLang = lang;
}
$("#filter").oninput = () => {
  clearTimeout(logFilterTimer);
  logFilterTimer = setTimeout(() => {
    logFilterTimer = null;
    logs();
  }, 120);
};
function clearLog() {
  clearTimeout(logFilterTimer);
  logFilterTimer = null;
  historyItems = [];
  logVersion++;
  renderedLogVersion = -1;
  logs();
  send("clear");
}
$("#clear").onclick = clearLog;
function setWindowActive(active) {
  const blurred = !active;
  const wasBlurred = document.body.classList.contains("window-blurred");
  document.body.classList.toggle("window-blurred", blurred);
  if (blurred) {
    if (dockUpdateRaf) {
      cancelAnimationFrame(dockUpdateRaf);
      dockUpdateRaf = 0;
      dockUpdatePending = false;
    }
    if (!wasBlurred) pdfStudio.stopMotion();
    return;
  }
  if (wasBlurred && dockIndicatorDirty) scheduleDockUpdate();
}
window.addEventListener("blur", () => setWindowActive(false));
window.addEventListener("focus", () => setWindowActive(true));
document.addEventListener("visibilitychange", () => setWindowActive(!document.hidden && document.hasFocus()));
window.addEventListener("pagehide", () => {
  clearInterval(jobsTimer);
  jobsTimer = 0;
  clearTimeout(toast);
  toast = 0;
  clearTimeout(logFilterTimer);
  logFilterTimer = null;
  if (dockUpdateRaf) {
    cancelAnimationFrame(dockUpdateRaf);
    dockUpdateRaf = 0;
    dockUpdatePending = false;
  }
  dockResizeObserver?.disconnect();
  pdfStudio.stopMotion();
});
window.receive = (event, data) => {
  if (event === "workflow") return renderWorkflow(data);
  if (event === "jobs") return renderJobs(data);
  if (event === "suspend") return send("suspended", {ticket: data, session: suspendSession()});
  if (event === "restore") return restoreSession(data);
  if (event === "active") setWindowActive(data);
  if (event === "studio") pdfStudio.receive(...data);
  if (event === "drop_transfer") localDrop.receiveTransfer(data);
  if (event === "drop_notice") return window.receive("notice", I18N.t(data));
  if (event === "drop") localDrop.receive(data);
  if (event === "media") mediaStudio.receive(data);
  if (event === "media_notice") return window.receive("notice", I18N.t(data));
  if (event === "ocr") screenOcr.receive(data);
  if (event === "ocr_notice") return window.receive("notice", I18N.t(data));
  if (event === "ocr_show") navigate(data);
  if (event === "vault") clipboardVault.receive(data);
  if (event === "vault_matches") clipboardVault.matches(data);
  if (event === "vault_editor") clipboardVault.edit(data);
  if (event === "vault_notice") return window.receive("notice", I18N.t(data));
  if (event === "niri") niriHub.receive(data);
  if (event === "niri_notice") return window.receive("notice", I18N.t(data));
  if (event === "rule_order") {
    const rules = model.chat.rules;
    const byId = new Map(rules.map(r => [r.id, r]));
    if (data.length !== rules.length || data.some(id => !byId.has(id))) return;
    const focus = document.activeElement;
    const selection = focus?.selectionStart != null && [focus.selectionStart, focus.selectionEnd];
    rules.splice(0, rules.length, ...data.map(id => byId.get(id)));
    const parent = $("#rules");
    const source = $("#planSource"), selected = source.value;
    data.forEach((id, i) => {
      const card = cards.get(id);
      if (parent.children[i] !== card) parent.insertBefore(card, parent.children[i]);
      wireRuleOrder(card, id, i);
      source.options[i].value = id;
      source.options[i].text = rules[i].name;
    });
    source.value = selected;
    if (parent.contains(focus)) {
      focus.focus({preventScroll: true});
      if (selection) focus.setSelectionRange(...selection);
    }
    hideTimeline();
    return;
  }
  if (event === "form") form(data);
  if (event === "state" && model) render(data);
  if (event === "niri_windows" && model) renderNiriWindows(data);
  if (event === "chat_timeline") return showTimeline(data);
  if (event === "chat_json") {
    $("#planRaw").value = data;
    $("#planRaw").select();
    return;
  }
  if (event === "preview" && cards.has(data[0])) cards.get(data[0]).querySelector(".preview span").textContent = data[1];
  if (event === "recent") {
    if (model) model.gdrive.recent_downloads = data;
    if (current === "drive") recent(data);
    else driveRecentDirty = true;
  }
  if (event === "paste") {
    const url = $("#url");
    if (data.trim() && !url.disabled) {
      url.value = url.value.trim() ? url.value.trimEnd() + "\n" + data : data;
      url.oninput();
    }
  }
  if (event === "fileId") {
    fileIdRaw = data;
    if (current === "drive") renderFileId();
  }
  if (event === "history") {
    if (data.length !== historyItems.length || data.some(([time, text], i) =>
      time !== historyItems[i][0] || text !== historyItems[i][1])) {
      historyItems = data.slice();
      logVersion++;
    }
    logs();
  }
  if (event === "log") {
    historyItems.push(data);
    if (historyItems.length > 500) historyItems.splice(0, historyItems.length - 500);
    logVersion++;
    logs();
  }
  if ((event === "unread" || (event === "log" && data[2])) && current !== "log")
    $('[data-view="log"]').classList.add("unread");
  if (event === "notice") {
    $("output").textContent = data;
    $("output").hidden = false;
    clearTimeout(toast);
    toast = setTimeout(() => $("output").hidden = true, 4000);
  }
};
const SEARCH_INPUTS = {vault: "#vaultSearch", niri: "#niriSearch", log: "#filter", studio: "#pageRange"};
document.addEventListener("keydown", e => {
  if (e.defaultPrevented || e.isComposing || dialog.open || $("#studioLightbox").open) return;
  const key = e.key.toLowerCase();
  if (e.ctrlKey && !e.altKey && !e.metaKey && key === "k") {
    e.preventDefault();
    if (!e.repeat) {
      if (cmdPalette.open) closePalette();
      else openPalette();
    }
    return;
  }
  if (cmdPalette.open) return;
  const inEditable = !!e.target.closest("input,textarea,select");
  if (!e.ctrlKey && !e.metaKey && !e.altKey) {
    if (e.key === "Escape" && ["vaultSearch", "niriSearch", "filter"].includes(e.target.id)) {
      if (e.target.value) {
        e.target.value = "";
        e.target.oninput?.();
      } else {
        e.target.blur();
      }
      e.preventDefault();
      return;
    }
    if (e.repeat || inEditable) return;
    if (e.key === "/" && SEARCH_INPUTS[current]) {
      const target = $(SEARCH_INPUTS[current]);
      if (target && !target.disabled) {
        target.focus();
        if (target.value) target.select();
        e.preventDefault();
      }
      return;
    }
    if (current === "studio" && (e.key === "Delete" || e.key === "Backspace") && pdfStudio.hasSelection()) {
      pdfStudio.deleteSelected();
      e.preventDefault();
    }
    return;
  }
  if (!e.ctrlKey || e.repeat) return;
  if (key === "q") send("quit");
  else if (current === "studio" && !e.altKey && !e.metaKey && key === "a" && !inEditable && !$("#selectAll").disabled) $("#selectAll").click();
  else if (current === "studio" && ["z", "y"].includes(key) && !inEditable) {
    if (key === "z" && !e.shiftKey) pdfStudio.undo();
    else pdfStudio.redo();
  }
  else if (key === "1" || key === "2") navigate(key === "1" ? "chat" : "click");
  else if (key === "3") navigate("drive");
  else if (key === "4") navigate("studio");
  else if (key === "5") navigate("drop");
  else if (key === "6") navigate("media");
  else if (key === "7") navigate("ocr");
  else if (key === "8") navigate("vault");
  else if (key === "9") navigate("niri");
  else if (key === "0") navigate("workflow");
  else if (key === "enter" && current === "studio") $("#makePdf").click();
  else if (key === "l") navigate(current === "log" ? previous : "log");
  else if (key === "enter" && current === "drive") $("#download").click();
  else if (key === "enter" && current === "drop" && e.target.id === "dropTextInput") $("#dropSendText").click();
  else if (key === "enter" && current === "drop") $("#dropToggle").click();
  else if (key === "enter" && current === "media") $(`#media${$("#mediaCancel").disabled ? "Run" : "Cancel"}`).click();
  else if (key === "enter" && current === "ocr") $(`#ocr${$("#ocrCancel").disabled ? "Snip" : "Cancel"}`).click();
  else if (key === "enter" && current === "vault" && e.target.id === "vaultSnippetBody") $("#vaultSnippetSave").click();
  else if (key === "enter" && current === "vault") $("#vaultCapture").click();
  else if (key === "enter" && current === "niri") $("#niriRefresh").click();
  else if (key === "enter" && ["chat", "click"].includes(current)) send("toggle", {key: current});
  else return;
  e.preventDefault();
});
const renderWorkflow = createWorkflow(send);
const pdfStudio = createStudio(send, navigate);
const localDrop = createLocalDrop(send, navigate, () => current === "drop");
const mediaStudio = createMediaStudio(send, navigate, () => current === "media");
const screenOcr = createScreenOcr(send, navigate, () => current === "ocr");
const clipboardVault = createClipboardVault(send, navigate, () => current === "vault");
const niriHub = createNiriHub(send, navigate, () => current === "niri");
I18N.apply(document);
scheduleDockIndicatorUpdate();
send("ready");
