"use strict";

function createStudio(send, navigate) {
  const byId = id => document.getElementById(id);
  const grid = byId("pageGrid");
  const pages = [];
  const cards = new Map();
  const options = {fit: "original", compress: "none", format: "png", dpi: 150};
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  const EASE = "cubic-bezier(.22,1,.36,1)";
  const OP_TITLE_KEYS = {
    back: "moveLeftTitle",
    forward: "moveRightTitle",
    left: "rotateLeftTitle",
    right: "rotateRightTitle",
    duplicate: "duplicateTitle",
    delete: "deletePageTitle",
  };
  let seq = 0, busy = false, drag = null, settling = null;
  let lastEvent = "idle", lastValue = null;

  function scrollContainer() {
    const m = grid.closest("main");
    if (m && getComputedStyle(m).overflowY !== "visible") return m;
    return grid.closest(".glass-shell") || document.scrollingElement;
  }

  function summary() {
    const selected = pages.filter(p => p.selected).length;
    grid.classList.toggle("selecting", selected > 0);
    const pdf = pages.filter(p => p.kind === "pdf").length;
    byId("pageCount").textContent = pages.length;
    byId("pageSummary").textContent = I18N.t("pageSummary", {pdf, img: pages.length - pdf});
    byId("selection").textContent = selected ? I18N.t("exportSelected", {n: selected}) : I18N.t("exportAll");
    byId("selectAll").textContent = I18N.t(selected ? "deselectAll" : "selectAll");
    byId("dropPages").hidden = !!pages.length;
    for (const id of ["selectAll", "clearPages", "makePdf", "makeImages"])
      byId(id).disabled = busy || !pages.length;
    byId("pickPages").disabled = byId("dropPages").disabled = busy;
    grid.inert = byId("exportSettings").inert = busy;
  }

  function release(removed) {
    const retained = new Set(pages.map(p => p.id));
    const ids = [...new Set(removed.map(p => p.id))].filter(id => !retained.has(id));
    if (ids.length) send("pdf_release", {ids});
  }

  function syncDomOrder() {
    let node = grid.firstElementChild;
    for (const p of pages) {
      const el = cards.get(p.key);
      if (!el) continue;
      while (node && node.dataset.exiting) node = node.nextElementSibling;
      if (node === el) {
        node = node.nextElementSibling;
      } else {
        grid.insertBefore(el, node);
      }
    }
  }

  function applyRotation(card, page) {
    const image = card.querySelector("img");
    image.style.transform = "rotate(" + page.rotation + "deg)";
    card.querySelector(".paper span").textContent = page.rotation ? page.rotation + "°" : "";
  }

  function displayLabel(raw) {
    return I18N.getLang() === "en" ? raw.replace(" · tr. ", " · p. ") : raw;
  }

  function updateBadges() {
    const last = pages.length - 1;
    pages.forEach((page, index) => {
      const card = cards.get(page.key);
      if (!card) return;
      const src = card.querySelector(".source");
      if (src) src.textContent = src.title = displayLabel(page.label);
      card.querySelector("b").textContent = "#" + (index + 1);
      for (const b of card.querySelectorAll("button")) {
        const op = b.dataset.op;
        const label = I18N.t(OP_TITLE_KEYS[op] || "");
        b.title = label;
        b.setAttribute("aria-label", I18N.t("pageAria", {action: label, n: index + 1}));
        if (op === "back") b.disabled = index === 0;
        else if (op === "forward") b.disabled = index === last;
      }
      const chk = card.querySelector("input");
      if (chk) {
        const selLabel = I18N.t("selectPageTitle");
        chk.title = selLabel;
        chk.setAttribute("aria-label", selLabel);
      }
    });
  }

  function measureSlots() {
    const gridRect = grid.getBoundingClientRect();
    return pages.map(p => {
      const el = cards.get(p.key);
      const b = el.getBoundingClientRect();
      return {
        key: p.key,
        left: b.left - gridRect.left,
        top: b.top - gridRect.top,
        width: b.width,
        height: b.height,
      };
    });
  }

  function flip(mutate, {duration = 300, skip} = {}) {
    const first = new Map();
    for (const [k, el] of cards) {
      if (el !== skip) first.set(k, el.getBoundingClientRect());
    }
    mutate();
    const gridRect = grid.getBoundingClientRect();
    const slots = [];
    for (const page of pages) {
      const k = page.key;
      const el = cards.get(k);
      if (!el) continue;
      const a = first.get(k);
      el._flip?.cancel();
      const b = el.getBoundingClientRect();
      slots.push({
        key: k,
        left: b.left - gridRect.left,
        top: b.top - gridRect.top,
        width: b.width,
        height: b.height,
      });
      if (!a || el === skip || reduce.matches) continue;
      const dx = a.left - b.left, dy = a.top - b.top;
      if (!dx && !dy) continue;
      el._flip = el.animate(
        [{transform: `translate(${dx}px,${dy}px)`}, {transform: "none"}],
        {duration, easing: EASE}
      );
    }
    return slots;
  }

  function focusCard(index, op) {
    if (!pages.length) {
      byId("dropPages").focus();
      return;
    }
    const page = pages[Math.min(Math.max(0, index), pages.length - 1)];
    const target = cards.get(page.key);
    if (!target) return;
    const action = target.querySelector('[data-op="' + op + '"]');
    (action && !action.disabled ? action : target.querySelector("input")).focus();
  }

  function movePage(from, to, duration = 300) {
    if (from === to || to < 0 || to >= pages.length) return [];
    const slots = flip(() => {
      pages.splice(to, 0, pages.splice(from, 1)[0]);
      syncDomOrder();
      updateBadges();
    }, {duration});
    summary();
    return slots;
  }

  function finishSettle() {
    if (settling) settling.finish();
  }

  function startPointerDrag(e, card, page) {
    if (e.button !== 0 || busy || pages.length < 2) return;
    if (e.target.closest("button,input,a")) return;
    finishSettle();

    const startX = e.clientX, startY = e.clientY;
    const pointerId = e.pointerId;
    const originIndex = pages.indexOf(page);
    if (originIndex < 0) return;

    const state = {
      active: false,
      card,
      page,
      pointerId,
      originIndex,
      startX,
      startY,
      clientX: startX,
      clientY: startY,
      startRect: null,
      avatar: null,
      slots: [],
      rafId: 0,
      liftStart: 0,
      liftRatio: 0,
      tx: 0,
      ty: 0,
    };
    drag = state;

    function cleanupListeners() {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onCancel);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("blur", onBlur);
    }

    function activate() {
      state.active = true;
      for (const el of cards.values()) el._flip?.finish();
      const rect = card.getBoundingClientRect();
      state.startRect = rect;
      state.slots = measureSlots();

      const avatar = card.cloneNode(true);
      avatar.classList.remove("placeholder");
      avatar.classList.add("drag-avatar");
      const avCheck = avatar.querySelector("input");
      if (avCheck) avCheck.checked = page.selected;
      const avImg = avatar.querySelector("img");
      if (avImg) avImg.style.transform = "rotate(" + page.rotation + "deg)";
      avatar.style.position = "fixed";
      avatar.style.left = rect.left + "px";
      avatar.style.top = rect.top + "px";
      avatar.style.width = rect.width + "px";
      avatar.style.height = rect.height + "px";
      avatar.style.margin = "0";
      avatar.style.zIndex = "50";
      avatar.style.pointerEvents = "none";
      document.body.append(avatar);
      state.avatar = avatar;

      card.classList.add("placeholder");
      document.body.classList.add("dragging-page");
      try { card.setPointerCapture(pointerId); } catch {}
      state.liftStart = performance.now();
      state.rafId = requestAnimationFrame(tick);
    }

    function updateAvatarTransform(now) {
      if (!state.avatar) return;
      const dx = state.clientX - state.startX;
      const dy = state.clientY - state.startY;
      state.tx = dx;
      state.ty = dy;
      if (reduce.matches) {
        state.liftRatio = 1;
        state.avatar.style.transform = `translate3d(${dx}px,${dy}px,0) scale(1.02)`;
        return;
      }
      const raw = Math.min(1, (now - state.liftStart) / 180);
      const t = 1 - Math.pow(1 - raw, 3);
      state.liftRatio = t;
      const s = 1 + 0.04 * t;
      const r = -1.2 * t;
      state.avatar.style.transform = `translate3d(${dx}px,${dy}px,0) scale(${s}) rotate(${r}deg)`;
    }

    function findHitSlot() {
      const gridRect = grid.getBoundingClientRect();
      const gx = state.clientX - gridRect.left;
      const gy = state.clientY - gridRect.top;
      for (let i = 0; i < state.slots.length; i++) {
        const s = state.slots[i];
        const mx = s.width * 0.12, my = s.height * 0.12;
        if (gx >= s.left + mx && gx <= s.left + s.width - mx &&
            gy >= s.top + my && gy <= s.top + s.height - my) {
          return i;
        }
      }
      return -1;
    }

    function tick(now) {
      if (drag !== state || !state.active) return;

      const scroller = scrollContainer();
      if (scroller) {
        const sr = scroller === document.scrollingElement
          ? {top: 0, bottom: window.innerHeight}
          : scroller.getBoundingClientRect();
        const edge = 64;
        if (state.clientY < sr.top + edge) {
          const ratio = Math.min(1, (sr.top + edge - state.clientY) / edge);
          scroller.scrollTop -= Math.ceil(18 * ratio);
        } else if (state.clientY > sr.bottom - edge) {
          const ratio = Math.min(1, (state.clientY - (sr.bottom - edge)) / edge);
          scroller.scrollTop += Math.ceil(18 * ratio);
        }
      }

      updateAvatarTransform(now);

      const curIndex = pages.indexOf(state.page);
      const hit = findHitSlot();
      if (hit !== -1 && curIndex !== -1 && hit !== curIndex) {
        state.slots = movePage(curIndex, hit, 260);
      }

      state.rafId = requestAnimationFrame(tick);
    }

    function settle(restoreOrigin) {
      if (drag !== state) return;
      drag = null;
      cleanupListeners();
      cancelAnimationFrame(state.rafId);
      try {
        if (card.hasPointerCapture(pointerId)) card.releasePointerCapture(pointerId);
      } catch {}

      if (!state.active) return;

      if (restoreOrigin) {
        const curIndex = pages.indexOf(state.page);
        if (curIndex !== -1 && curIndex !== state.originIndex) {
          state.slots = movePage(curIndex, state.originIndex, 260);
        }
      }

      const avatar = state.avatar;
      const curIndex = pages.indexOf(state.page);
      const slot = curIndex >= 0 ? state.slots[curIndex] : null;
      const gridRect = grid.getBoundingClientRect();
      const endLeft = slot ? gridRect.left + slot.left : card.getBoundingClientRect().left;
      const endTop = slot ? gridRect.top + slot.top : card.getBoundingClientRect().top;
      const targetDx = endLeft - state.startRect.left;
      const targetDy = endTop - state.startRect.top;

      let done = false;
      let anim = null;
      const finalize = () => {
        if (done) return;
        done = true;
        if (settling && settling.finalize === finalize) settling = null;
        avatar.remove();
        card.classList.remove("placeholder");
        document.body.classList.remove("dragging-page");
        render();
      };

      if (reduce.matches) {
        finalize();
        return;
      }

      const fromTransform = avatar.style.transform || `translate3d(${state.tx}px,${state.ty}px,0)`;
      const toTransform = `translate3d(${targetDx}px,${targetDy}px,0) scale(1) rotate(0deg)`;
      anim = avatar.animate(
        [{transform: fromTransform}, {transform: toTransform}],
        {duration: 240, easing: EASE, fill: "forwards"}
      );
      settling = {
        finalize,
        finish() {
          try { anim.finish(); } catch {}
          finalize();
        },
      };
      anim.finished.then(finalize, finalize);
    }

    state.cancelDrag = () => settle(true);

    function onMove(ev) {
      if (ev.pointerId !== pointerId || drag !== state) return;
      state.clientX = ev.clientX;
      state.clientY = ev.clientY;
      if (!state.active && Math.hypot(ev.clientX - startX, ev.clientY - startY) >= 6) {
        activate();
      }
    }

    function onUp(ev) {
      if (ev.pointerId !== pointerId) return;
      settle(false);
    }

    function onCancel(ev) {
      if (ev.pointerId !== pointerId) return;
      settle(true);
    }

    function onKey(ev) {
      if (ev.key === "Escape" && drag === state && state.active) {
        ev.preventDefault();
        settle(true);
      }
    }

    function onBlur() {
      settle(true);
    }

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
    window.addEventListener("keydown", onKey);
    window.addEventListener("blur", onBlur);
  }

  function buildCard(page) {
    const card = byId("pageTemplate").content.firstElementChild.cloneNode(true);
    const find = selector => card.querySelector(selector);
    const image = find("img");
    image.src = page.thumb_data_url;
    image.alt = page.label;
    find(".source").textContent = find(".source").title = page.label;
    const checkbox = find("input");
    checkbox.checked = page.selected;
    checkbox.onchange = () => {
      page.selected = checkbox.checked;
      summary();
    };
    applyRotation(card, page);

    for (const b of card.querySelectorAll("button")) {
      const op = b.dataset.op;
      b.onclick = () => {
        const index = pages.indexOf(page);
        if (index < 0) return;
        if (op === "left" || op === "right") {
          page.rotation = (page.rotation + (op === "left" ? -90 : 90) + 360) % 360;
          applyRotation(card, page);
          return;
        }
        let next = index;
        if (op === "back" || op === "forward") {
          next += op === "back" ? -1 : 1;
          movePage(index, next, 300);
          focusCard(next, op);
          return;
        }
        if (op === "duplicate") {
          const clone = {...page, key: "k" + (++seq), selected: false};
          const cloneCard = buildCard(clone);
          cards.set(clone.key, cloneCard);
          next = index + 1;
          flip(() => {
            pages.splice(next, 0, clone);
            syncDomOrder();
            updateBadges();
          }, {duration: 300, skip: cloneCard});
          if (!reduce.matches) {
            cloneCard.animate(
              [{opacity: 0, transform: "scale(.94)"}, {opacity: 1, transform: "scale(1)"}],
              {duration: 220, easing: EASE}
            );
          }
          summary();
          focusCard(next, op);
          return;
        }
        if (op === "delete") {
          const left = card.offsetLeft;
          const top = card.offsetTop;
          const width = card.offsetWidth;
          const height = card.offsetHeight;
          card.dataset.exiting = "1";
          flip(() => {
            release(pages.splice(index, 1));
            cards.delete(page.key);
            card.style.position = "absolute";
            card.style.left = left + "px";
            card.style.top = top + "px";
            card.style.width = width + "px";
            card.style.height = height + "px";
            card.style.margin = "0";
            card.style.pointerEvents = "none";
            card.style.zIndex = "1";
            syncDomOrder();
            updateBadges();
          }, {duration: 300});
          if (reduce.matches) {
            card.remove();
          } else {
            const out = card.animate(
              [{opacity: 1, transform: "scale(1)"}, {opacity: 0, transform: "scale(.92)"}],
              {duration: 180, easing: EASE, fill: "forwards"}
            );
            out.finished.then(() => card.remove(), () => card.remove());
          }
          summary();
          focusCard(index, op);
        }
      };
    }

    card.onpointerdown = e => startPointerDrag(e, card, page);
    return card;
  }

  function render() {
    const activeKeys = new Set(pages.map(p => p.key));
    for (const [k, el] of [...cards.entries()]) {
      if (!activeKeys.has(k)) {
        el._flip?.cancel();
        el.remove();
        cards.delete(k);
      }
    }
    for (const page of pages) {
      let card = cards.get(page.key);
      if (!card) {
        card = buildCard(page);
        cards.set(page.key, card);
      } else {
        card.querySelector("input").checked = page.selected;
        applyRotation(card, page);
      }
    }
    syncDomOrder();
    updateBadges();
    summary();
  }

  for (const group of document.querySelectorAll("#studio [data-option]")) {
    const key = group.dataset.option;
    for (const button of group.children) {
      button.onclick = () => {
        options[key] = key === "dpi" ? Number(button.textContent) : button.value;
        for (const peer of group.children) {
          peer.classList.toggle("active", peer === button);
          peer.setAttribute("aria-pressed", String(peer === button));
        }
      };
    }
    group.firstElementChild.click();
  }
  byId("pickPages").onclick = byId("dropPages").onclick = () => send("pdf_pick_files");
  byId("pickFolder").onclick = () => send("pdf_pick_output_dir");
  byId("clearPages").onclick = () => {
    if (drag) drag.cancelDrag?.();
    finishSettle();
    release(pages.splice(0));
    for (const el of cards.values()) el._flip?.cancel();
    cards.clear();
    grid.replaceChildren();
    lastEvent = "idle";
    lastValue = null;
    byId("studioMessage").hidden = true;
    byId("studioStatus").className = "pill";
    byId("studioStatus").textContent = I18N.t("stateReady");
    byId("studioProgress").style.width = "0%";
    summary();
  };
  byId("selectAll").onclick = () => {
    const select = !pages.some(p => p.selected);
    pages.forEach(p => { p.selected = select; });
    for (const page of pages) {
      const card = cards.get(page.key);
      if (card) card.querySelector("input").checked = select;
    }
    summary();
  };
  function exportPages(action) {
    const selected = pages.filter(p => p.selected);
    const order = (selected.length ? selected : pages).map(({id, rotation}) => ({id, rotation}));
    send(action, {...options, order, filename: byId("pdfName").value, directory: byId("pdfFolder").value});
  }
  byId("makePdf").onclick = () => exportPages("pdf_export_pdf");
  byId("makeImages").onclick = () => exportPages("pdf_export_images");
  byId("openResult").onclick = () => send("pdf_open_path");
  byId("openParent").onclick = () => send("pdf_open_path", {parent: true});

  function renderStatusAndMessage() {
    const status = byId("studioStatus");
    const message = byId("studioMessage");
    if (lastEvent === "idle") {
      status.textContent = I18N.t("stateReady");
      status.className = "pill";
    } else {
      status.textContent = busy
        ? I18N.t("stateProcessing")
        : lastEvent === "error"
          ? I18N.t("stateError")
          : I18N.t("stateComplete");
      status.className = "pill " + (lastEvent === "error" ? "error" : "ok");
    }
    if (lastEvent === "complete" && lastValue) {
      message.querySelector("span").textContent = lastValue.path
        ? I18N.t("studioPdfSummary", {name: lastValue.name, pages: lastValue.pages, size: lastValue.size_mb})
        : I18N.t("studioImgSummary", {count: lastValue.count, fmt: lastValue.format.toUpperCase(), dir: lastValue.dir});
    }
  }

  function receive(event, value) {
    if (event === "directory") { byId("pdfFolder").value = value; return; }
    if (event === "show") return navigate("studio");
    const track = byId("studioProgress");
    const message = byId("studioMessage");
    if (event === "progress") {
      track.style.width = (100 * value.current / value.total) + "%";
      return;
    }
    lastEvent = event;
    lastValue = value;
    if (event === "start") {
      busy = true;
      if (drag) drag.cancelDrag?.();
      track.style.width = "0%";
      message.hidden = true;
    } else if (event === "stage") {
      message.hidden = false;
      message.querySelector("span").textContent = value;
    } else {
      busy = false;
      track.style.width = event === "error" ? "0%" : "100%";
      if (event === "append") {
        const added = [];
        for (const page of value) {
          const entry = {...page, key: "k" + (++seq), selected: false};
          pages.push(entry);
          added.push(entry);
        }
        render();
        if (!reduce.matches) {
          added.forEach((entry, i) => {
            const el = cards.get(entry.key);
            if (!el) return;
            el.animate(
              [{opacity: 0, transform: "translateY(8px)"}, {opacity: 1, transform: "none"}],
              {duration: 240, easing: EASE, delay: Math.min(i, 7) * 30, fill: "backwards"}
            );
          });
        }
        message.hidden = true;
      } else {
        message.hidden = false;
        if (event === "error") message.querySelector("span").textContent = value;
      }
    }
    byId("openResult").hidden = event !== "complete" || !value.path;
    byId("openParent").hidden = event !== "complete";
    renderStatusAndMessage();
    summary();
  }

  function refreshI18n() {
    updateBadges();
    renderStatusAndMessage();
    summary();
  }

  render();
  return {receive, refreshI18n};
}
