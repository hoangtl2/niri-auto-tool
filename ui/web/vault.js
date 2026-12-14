"use strict";

function createClipboardVault(send, navigate, isVisible) {
  const byId = id => document.getElementById(id);
  const settings = [...document.querySelectorAll("[data-vault-setting]")];
  const filterButtons = [...document.querySelectorAll("[data-vault-filter]")];
  const searchInput = byId("vaultSearch");
  const titleInput = byId("vaultSnippetTitle");
  const tagInput = byId("vaultSnippetTag");
  const bodyInput = byId("vaultSnippetBody");
  const foldSearch = str => (
    typeof normalizeSearch === "function"
      ? normalizeSearch(str)
      : String(str).normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().replace(/đ/g, "d")
  );

  let snapshot = null;
  let searchTimer, matching = null;
  const cards = new WeakMap();
  function scheduleSearch() {
    if (!snapshot?.revision) return flush(true);
    clearTimeout(searchTimer);
    matching = null;
    const query = searchInput.value;
    if (!query.trim()) return flush(true);
    searchTimer = setTimeout(() => send("vault_search", {query}), 140);
  }
  let dirty = false;
  let filterMode = "all";
  let editingSnippetId = "";
  let renderedSnap = null;
  let renderedFilter = "";
  let renderedQuery = "";
  let renderedLang = "";

  const setText = (el, val) => { if (el.textContent !== val) el.textContent = val; };
  const setHidden = (el, val) => { if (el.hidden !== val) el.hidden = val; };
  const setClass = (el, cls) => { if (el.className !== cls) el.className = cls; };

  function matchesTerms(terms, ...fields) {
    if (!terms.length) return true;
    const haystack = foldSearch(fields.filter(Boolean).join(" "));
    return terms.every(term => haystack.includes(term));
  }

  let fmtLang = "", fmt = null;
  function formatNumber(n) {
    const lang = I18N.getLang();
    if (!fmt || fmtLang !== lang) {
      fmt = new Intl.NumberFormat(lang);
      fmtLang = lang;
    }
    return fmt.format(n);
  }

  function makeButton(i18nKey, onClick, extraClass = "") {
    const btn = document.createElement("button");
    btn.type = "button";
    if (extraClass) btn.className = extraClass;
    btn.textContent = I18N.t(i18nKey);
    btn.onclick = onClick;
    return btn;
  }

  function startEditSnippet(snippet) {
    editingSnippetId = snippet.id;
    titleInput.value = snippet.title || "";
    tagInput.value = snippet.tag || "";
    bodyInput.value = snippet.body || "";
    setText(byId("vaultSnippetSave"), I18N.t("vaultUpdateSnippet"));
    setHidden(byId("vaultSnippetCancel"), false);
    titleInput.focus();
  }

  function resetSnippetForm() {
    editingSnippetId = "";
    titleInput.value = "";
    tagInput.value = "";
    bodyInput.value = "";
    setText(byId("vaultSnippetSave"), I18N.t("vaultAddSnippet"));
    setHidden(byId("vaultSnippetCancel"), true);
  }

  const selected = new Set();
  const merge = byId("vaultMerge");
  const pause = byId("vaultPause");
  if (pause) pause.onchange = () => send("vault_pause", {minutes: Number(pause.value)});
  if (merge) merge.onclick = () => send("vault_merge", {ids: [...selected]});

  function renderHistory(items, queryTerms) {
    const show = filterMode !== "snippets";
    setHidden(byId("vaultHistoryPanel"), !show);
    if (!show) return;

    const filtered = items.filter(item =>
      (filterMode !== "links" || /^https?:\/\//i.test(item.text.trim())) &&
      (filterMode !== "colors" || /^#(?:[a-f0-9]{3,4}|[a-f0-9]{6}|[a-f0-9]{8})$/i.test(item.text.trim())) &&
      (filterMode !== "pinned" || item.pinned) && (matching ? matching.has(item.id) : matchesTerms(queryTerms, item.text, item.source)));
    const list = byId("vaultHistoryList");
    const nodes = filtered.map(item => {
      const cached = cards.get(item);
      if (cached?.lang === I18N.getLang()) return cached.card;
      const card = document.createElement("div");
      card.className = "vault-item";
      if (item.pinned) card.dataset.pinned = "true";

      const head = document.createElement("div");
      head.className = "vault-item-head";
      const meta = document.createElement("div");
      meta.className = "vault-item-meta";
      if (item.pinned) {
        const pinBadge = document.createElement("span");
        pinBadge.className = "pill ok";
        pinBadge.textContent = I18N.t("vaultPinned");
        meta.append(pinBadge);
      }
      const sourceBadge = document.createElement("span");
      sourceBadge.className = "pill";
      sourceBadge.textContent = item.source === "ocr" ? I18N.t("navOcr") : I18N.t("vaultSourceClip");
      const info = document.createElement("small");
      info.className = "muted";
      info.textContent = I18N.t("vaultItemMeta", {
        chars: formatNumber(item.chars ?? item.text.length),
        time: (item.updated_at || "").slice(11, 16) || item.updated_at || "",
      });
      const check = document.createElement("input");
      check.type = "checkbox";
      check.checked = selected.has(item.id);
      check.setAttribute("aria-label", I18N.t("vaultMerge") + " · " + info.textContent);
      check.onchange = () => {
        if (check.checked) selected.add(item.id);
        else selected.delete(item.id);
        merge.disabled = !selected.size;
      };
      meta.append(check, sourceBadge, info);

      const rowActions = document.createElement("div");
      rowActions.className = "actions";
      rowActions.append(
        makeButton("copy", () => send("vault_copy_clip", {id: item.id})),
        makeButton(item.pinned ? "vaultUnpin" : "vaultPin", () => send("vault_pin_clip", {id: item.id})),
        makeButton("vaultSendDrop", () => send("vault_send_to_drop", {clip_id: item.id})),
        makeButton("delete", () => send("vault_remove_clip", {id: item.id})),
      );
      head.append(meta, rowActions);

      const preview = document.createElement("p");
      preview.className = "vault-preview";
      preview.textContent = item.text.length > 420 ? item.text.slice(0, 420) + "…" : item.text;

      card.append(head, preview);
      cards.set(item, {card, lang: I18N.getLang()});
      return card;
    });
    if (list.insertBefore) {
      const keep = new Set(nodes);
      for (const child of [...list.children]) if (!keep.has(child)) child.remove();
      nodes.forEach((node, i) => {
        if (list.children[i] !== node) list.insertBefore(node, list.children[i] || null);
      });
    } else list.replaceChildren(...nodes);

    const empty = byId("vaultHistoryEmpty");
    setHidden(empty, !!filtered.length);
    setText(empty, I18N.t(items.length ? "vaultNoMatches" : "vaultEmptyHistory"));
  }

  function renderSnippets(snippets, queryTerms) {
    const show = filterMode === "all" || filterMode === "snippets";
    setHidden(byId("vaultSnippetsPanel"), !show);
    if (!show) return;

    const filtered = snippets.filter(s => matching ? matching.has(s.id) : matchesTerms(queryTerms, s.title, s.tag, s.body));
    const list = byId("vaultSnippetList");
    list.replaceChildren(...filtered.map(snippet => {
      const card = document.createElement("div");
      card.className = "vault-item";

      const head = document.createElement("div");
      head.className = "vault-item-head";
      const meta = document.createElement("div");
      meta.className = "vault-item-meta";
      const title = document.createElement("strong");
      title.textContent = snippet.title;
      meta.append(title);
      if (snippet.tag) {
        const tag = document.createElement("span");
        tag.className = "pill";
        tag.textContent = snippet.tag;
        meta.append(tag);
      }

      const rowActions = document.createElement("div");
      rowActions.className = "actions";
      rowActions.append(
        makeButton("copy", () => send("vault_copy_snippet", {id: snippet.id})),
        makeButton("vaultSendDrop", () => send("vault_send_to_drop", {snippet_id: snippet.id})),
        makeButton("vaultEdit", () => snapshot.revision ? send("vault_edit_snippet", {id: snippet.id}) : startEditSnippet(snippet)),
        makeButton("delete", () => {
          if (editingSnippetId === snippet.id) resetSnippetForm();
          send("vault_remove_snippet", {id: snippet.id});
        }),
      );
      head.append(meta, rowActions);

      const preview = document.createElement("p");
      preview.className = "vault-preview";
      preview.textContent = snippet.body.length > 320 ? snippet.body.slice(0, 320) + "…" : snippet.body;

      card.append(head, preview);
      return card;
    }));

    const empty = byId("vaultSnippetsEmpty");
    setHidden(empty, !!filtered.length);
    setText(empty, I18N.t(snippets.length ? "vaultNoMatches" : "vaultEmptySnippets"));
  }

  function renderFilterChips() {
    for (const btn of filterButtons) {
      const active = btn.dataset.vaultFilter === filterMode;
      btn.classList.toggle("active", active);
      const pressed = String(active);
      if (btn.getAttribute?.("aria-pressed") !== pressed) btn.setAttribute("aria-pressed", pressed);
    }
  }

  function flush(force = false) {
    if ((!dirty && !force) || !snapshot || !isVisible()) return;
    dirty = false;
    const {
      history = [], snippets = [], settings: config = {}, watching = false, error = "",
      total_history = 0, pinned_count = 0, total_snippets = 0,
    } = snapshot;
    if (pause) pause.value = String(snapshot.paused || 0);
    for (const id of selected) if (!history.some(item => item.id === id)) selected.delete(id);
    if (merge) merge.disabled = !selected.size;
    const rawQuery = searchInput.value;
    const lang = I18N.getLang();
    if (
      force ||
      snapshot !== renderedSnap ||
      filterMode !== renderedFilter ||
      rawQuery !== renderedQuery ||
      lang !== renderedLang
    ) {
      renderedSnap = snapshot;
      renderedFilter = filterMode;
      renderedQuery = rawQuery;
      renderedLang = lang;
      const queryTerms = foldSearch(rawQuery).trim().split(/\s+/).filter(Boolean);
      renderFilterChips();
      renderHistory(history, queryTerms);
      renderSnippets(snippets, queryTerms);
    }
    for (const input of settings) {
      const key = input.dataset.vaultSetting;
      if (config[key] === undefined) continue;
      if (input.type === "checkbox") {
        const checked = !!config[key];
        if (input.checked !== checked) input.checked = checked;
      } else if (document.activeElement !== input) {
        const nextVal = String(config[key]);
        if (input.value !== nextVal) input.value = nextVal;
      }
    }
    const pill = byId("vaultStatus");
    setText(pill, watching
      ? I18N.t("vaultWatching", {n: formatNumber(total_history)})
      : I18N.t("vaultStats", {
          items: formatNumber(total_history),
          pinned: formatNumber(pinned_count),
          snippets: formatNumber(total_snippets),
        }));
    setClass(pill, "pill" + (watching ? " ok" : ""));
    const clearBtn = byId("vaultClearUnpinned");
    const clearDisabled = total_history <= pinned_count;
    if (clearBtn.disabled !== clearDisabled) clearBtn.disabled = clearDisabled;
    const errEl = byId("vaultError");
    setHidden(errEl, !error);
    setText(errEl, error);
  }

  for (const btn of filterButtons) {
    btn.onclick = () => {
      filterMode = btn.dataset.vaultFilter;
      flush(true);
    };
  }
  searchInput.oninput = scheduleSearch;
  byId("vaultCapture").onclick = () => send("vault_capture");
  byId("vaultClearUnpinned").onclick = () => send("vault_clear_unpinned");
  byId("vaultSnippetSave").onclick = () => {
    const title = titleInput.value.trim();
    const body = bodyInput.value;
    if (!title || !body.trim()) {
      titleInput.reportValidity();
      bodyInput.reportValidity();
      return;
    }
    send("vault_save_snippet", {
      id: editingSnippetId || undefined,
      title,
      tag: tagInput.value.trim(),
      body,
    });
    resetSnippetForm();
  };
  byId("vaultSnippetCancel").onclick = resetSnippetForm;

  for (const input of settings) {
    input.onchange = () => {
      if (!input.reportValidity()) return;
      const value = input.type === "checkbox" ? input.checked : Number(input.value);
      send("edit", {section: "vault", key: input.dataset.vaultSetting, value});
    };
  }

  return {
    suspend: () => ({editingSnippetId, filterMode}),
    restore(state) {
      ({editingSnippetId, filterMode} = state);
      setHidden(byId("vaultSnippetCancel"), !editingSnippetId);
      setText(byId("vaultSnippetSave"), I18N.t(editingSnippetId ? "vaultUpdateSnippet" : "vaultAddSnippet"));
      dirty = true;
    },
    matches(data) {
      if (data.revision !== snapshot?.revision || data.query !== searchInput.value) return;
      matching = new Set(data.ids);
      flush(true);
    },
    edit: startEditSnippet,
    receive(data) {
      if (data.delta && snapshot) {
        data.snippets ??= snapshot.snippets;
        const rows = new Map(snapshot.history.map(item => [item.id, item]));
        for (const id of data.removed) rows.delete(id);
        for (const item of data.history) rows.set(item.id, item);
        const first = rows.get(data.first);
        rows.delete(data.first);
        data.history = first ? [first, ...rows.values()] : [...rows.values()];
      }
      snapshot = data;
      if (data.revision && searchInput.value.trim()) scheduleSearch();
      dirty = true;
      flush();
    },
    flush() {
      flush();
    },
    refreshI18n() {
      renderedSnap = null;
      setText(byId("vaultSnippetSave"), I18N.t(editingSnippetId ? "vaultUpdateSnippet" : "vaultAddSnippet"));
      dirty = !!snapshot;
      flush(true);
    },
    open(buttonId) {
      navigate("vault");
      byId(buttonId).click();
    },
  };
}
