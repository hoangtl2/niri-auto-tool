"use strict";

function createNiriHub(send, navigate, isVisible) {
  const byId = id => document.getElementById(id);
  const searchInput = byId("niriSearch");
  const wsNameInput = byId("niriWsName");
  const mNameInput = byId("niriMacroName");
  const mWsInput = byId("niriMacroWs");
  const mAppInput = byId("niriMacroApp");
  const mCmdInput = byId("niriMacroCmd");
  const foldSearch = str => (
    typeof normalizeSearch === "function"
      ? normalizeSearch(str)
      : String(str).normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().replace(/đ/g, "d")
  );

  let snapshot = null;
  let dirty = false;
  let editingMacroId = "";
  let renderedSnap = null;
  let renderedQuery = "";
  let renderedLang = "";

  const setText = (el, val) => { if (el.textContent !== val) el.textContent = val; };
  const setHidden = (el, val) => { if (el.hidden !== val) el.hidden = val; };
  const setClass = (el, cls) => { if (el.className !== cls) el.className = cls; };

  function makeButton(label, onClick, isI18n = true) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = isI18n ? I18N.t(label) : label;
    btn.onclick = onClick;
    return btn;
  }

  function resetMacroForm() {
    editingMacroId = "";
    mNameInput.value = "";
    mWsInput.value = "";
    mAppInput.value = "";
    mCmdInput.value = "";
    setText(byId("niriMacroSave"), I18N.t("niriMacroSave"));
    setHidden(byId("niriMacroCancel"), true);
  }

  function startEditMacro(macro) {
    editingMacroId = macro.id;
    mNameInput.value = macro.name || "";
    mWsInput.value = macro.workspace || "";
    mAppInput.value = macro.app_id || "";
    mCmdInput.value = macro.command || "";
    setText(byId("niriMacroSave"), I18N.t("niriMacroUpdate"));
    setHidden(byId("niriMacroCancel"), false);
    mNameInput.focus();
  }

  function renderWorkspaces(workspaces) {
    const box = byId("niriWorkspaces");
    box.replaceChildren(...workspaces.map(ws => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "niri-ws-chip" + (ws.is_focused ? " active" : "");
      const label = ws.name ? `${ws.idx} · ${ws.name}` : `#${ws.idx}`;
      btn.textContent = `${label} (${ws.window_count || 0})`;
      if (ws.output) btn.title = ws.output;
      btn.onclick = () => send("niri_focus_workspace", {ref: ws.name || ws.idx});
      return btn;
    }));
    setHidden(byId("niriWsEmpty"), !!workspaces.length);
  }

  function renderWindows(windows, workspaces, queryTerms) {
    const filtered = windows.filter(w => {
      if (!queryTerms.length) return true;
      const hay = foldSearch([w.app_id, w.title, w.workspace_name, w.output].filter(Boolean).join(" "));
      return queryTerms.every(term => hay.includes(term));
    });
    const wsChoices = workspaces.map(ws => String(ws.name || ws.idx)).filter(Boolean);
    const list = byId("niriWindowsList");
    list.replaceChildren(...filtered.map(win => {
      const card = document.createElement("div");
      card.className = "niri-card";
      if (win.is_focused) card.dataset.focused = "true";

      const head = document.createElement("div");
      head.className = "niri-card-head";
      const meta = document.createElement("div");
      meta.className = "niri-card-meta";
      if (win.is_focused) {
        const badge = document.createElement("span");
        badge.className = "pill ok";
        badge.textContent = I18N.t("niriFocused");
        meta.append(badge);
      }
      if (win.is_floating) {
        const floatBadge = document.createElement("span");
        floatBadge.className = "pill paused";
        floatBadge.textContent = I18N.t("niriFloating");
        meta.append(floatBadge);
      }
      const wsBadge = document.createElement("span");
      wsBadge.className = "pill";
      wsBadge.textContent = win.workspace_name
        ? `${win.workspace_idx} · ${win.workspace_name}`
        : `WS ${win.workspace_idx || "?"}`;
      const appTag = document.createElement("small");
      appTag.className = "muted";
      appTag.textContent = win.app_id || I18N.t("niriUnknownApp");
      meta.append(wsBadge, appTag);

      const title = document.createElement("strong");
      title.className = "niri-win-title";
      title.textContent = win.title || win.app_id || `#${win.id}`;

      const rowActions = document.createElement("div");
      rowActions.className = "actions";
      rowActions.append(
        makeButton("niriFocus", () => send("niri_focus_window", {id: win.id})),
        makeButton("niriFloat", () => send("niri_toggle_float", {id: win.id})),
      );
      if (wsChoices.length > 1) {
        const moveSel = document.createElement("select");
        moveSel.setAttribute("aria-label", I18N.t("niriMoveTo"));
        const placeholder = document.createElement("option");
        placeholder.value = "";
        placeholder.textContent = I18N.t("niriMoveTo");
        moveSel.append(placeholder);
        for (const ref of wsChoices) {
          const opt = document.createElement("option");
          opt.value = ref;
          opt.textContent = ref;
          moveSel.append(opt);
        }
        moveSel.onchange = () => {
          if (!moveSel.value) return;
          send("niri_move_window", {id: win.id, workspace: moveSel.value});
          moveSel.value = "";
        };
        rowActions.append(moveSel);
      }
      rowActions.append(makeButton("niriClose", () => send("niri_close_window", {id: win.id})));

      head.append(meta, rowActions);
      card.append(head, title);
      return card;
    }));
    const empty = byId("niriWindowsEmpty");
    setHidden(empty, !!filtered.length);
    setText(empty, I18N.t(windows.length ? "niriNoMatch" : "niriNoWindows"));
  }

  function renderMacros(macros, queryTerms) {
    const filtered = macros.filter(m => {
      if (!queryTerms.length) return true;
      const hay = foldSearch([m.name, m.workspace, m.app_id, m.command].filter(Boolean).join(" "));
      return queryTerms.every(term => hay.includes(term));
    });
    const list = byId("niriMacrosList");
    list.replaceChildren(...filtered.map(macro => {
      const card = document.createElement("div");
      card.className = "niri-card";

      const head = document.createElement("div");
      head.className = "niri-card-head";
      const meta = document.createElement("div");
      meta.className = "niri-card-meta";
      const title = document.createElement("strong");
      title.textContent = macro.name;
      meta.append(title);
      if (macro.workspace) {
        const ws = document.createElement("span");
        ws.className = "pill";
        ws.textContent = `WS ${macro.workspace}`;
        meta.append(ws);
      }
      if (macro.app_id) {
        const app = document.createElement("span");
        app.className = "pill ok";
        app.textContent = macro.app_id;
        meta.append(app);
      }

      const rowActions = document.createElement("div");
      rowActions.className = "actions";
      rowActions.append(
        makeButton("niriMacroRun", () => send("niri_run_macro", {id: macro.id})),
        makeButton("vaultEdit", () => startEditMacro(macro)),
        makeButton("delete", () => {
          if (editingMacroId === macro.id) resetMacroForm();
          send("niri_remove_macro", {id: macro.id});
        }),
      );
      head.append(meta, rowActions);
      card.append(head);
      if (macro.command) {
        const cmd = document.createElement("code");
        cmd.className = "niri-macro-cmd";
        cmd.textContent = macro.command;
        card.append(cmd);
      }
      return card;
    }));
    setHidden(byId("niriMacrosEmpty"), !!filtered.length);
  }

  function flush(force = false) {
    if ((!dirty && !force) || !snapshot || !isVisible()) return;
    dirty = false;
    const {
      available = false, workspaces = [], windows = [], macros = [],
      refreshing = false, error = "",
    } = snapshot;
    const rawQuery = searchInput.value;
    const lang = I18N.getLang();
    if (force || snapshot !== renderedSnap || rawQuery !== renderedQuery || lang !== renderedLang) {
      renderedSnap = snapshot;
      renderedQuery = rawQuery;
      renderedLang = lang;
      const terms = foldSearch(rawQuery).trim().split(/\s+/).filter(Boolean);
      renderWorkspaces(workspaces);
      renderWindows(windows, workspaces, terms);
      renderMacros(macros, terms);
    }
    const status = byId("niriStatus");
    if (available) {
      setText(status, I18N.t("niriStatusReady", {
        ws: workspaces.length, win: windows.length,
      }));
      setClass(status, "pill ok");
    } else {
      setText(status, I18N.t("niriOffline"));
      setClass(status, "pill paused");
    }
    const refreshBtn = byId("niriRefresh");
    if (refreshBtn.disabled !== !!refreshing) refreshBtn.disabled = !!refreshing;
    const errEl = byId("niriError");
    setHidden(errEl, !error);
    setText(errEl, error);
  }

  byId("niriRefresh").onclick = () => send("niri_refresh");
  searchInput.oninput = () => flush(true);
  wsNameInput.onkeydown = e => {
    if (e.key === "Enter" && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      byId("niriWsRename").click();
    }
  };
  for (const btn of document.querySelectorAll("[data-niri-action]")) {
    btn.onclick = () => send("niri_action", {name: btn.dataset.niriAction});
  }
  byId("niriWsRename").onclick = () => {
    send("niri_set_workspace_name", {name: wsNameInput.value});
    wsNameInput.value = "";
  };
  byId("niriMacroSave").onclick = () => {
    const name = mNameInput.value.trim();
    const workspace = mWsInput.value.trim();
    const app_id = mAppInput.value.trim();
    const command = mCmdInput.value.trim();
    if (!name || !(workspace || app_id || command)) {
      mNameInput.reportValidity();
      return;
    }
    send("niri_save_macro", {id: editingMacroId || undefined, name, workspace, app_id, command});
    resetMacroForm();
  };
  byId("niriMacroCancel").onclick = resetMacroForm;

  return {
    suspend: () => editingMacroId,
    restore(id) {
      editingMacroId = id;
      setHidden(byId("niriMacroCancel"), !id);
      setText(byId("niriMacroSave"), I18N.t(id ? "niriMacroUpdate" : "niriMacroSave"));
      dirty = true;
    },
    receive(data) {
      snapshot = data;
      dirty = true;
      flush();
    },
    flush() {
      flush();
    },
    refreshI18n() {
      renderedSnap = null;
      setText(byId("niriMacroSave"), I18N.t(editingMacroId ? "niriMacroUpdate" : "niriMacroSave"));
      dirty = !!snapshot;
      flush(true);
    },
    open(buttonId) {
      navigate("niri");
      byId(buttonId).click();
    },
  };
}
