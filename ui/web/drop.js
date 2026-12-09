"use strict";

function createLocalDrop(send, navigate) {
  const byId = id => document.getElementById(id);
  let lastSnap = null;

  function fmtSize(bytes) {
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / 1048576).toFixed(2) + " MB";
  }

  function clearEl(el, text) {
    el.replaceChildren();
    const p = document.createElement("p");
    p.className = "muted empty-note";
    p.textContent = text;
    el.append(p);
  }

  function renderShared(items) {
    const box = byId("dropSharedList");
    if (!items.length) {
      clearEl(box, I18N.t("dropEmptyShared"));
      return;
    }
    box.replaceChildren(...items.map(item => {
      const row = document.createElement("div");
      row.className = "actions drop-row";
      const meta = document.createElement("div");
      meta.className = "drop-meta";
      const name = document.createElement("strong");
      name.textContent = item.name;
      name.title = item.path || item.name;
      const sub = document.createElement("small");
      sub.textContent = `${fmtSize(item.size_bytes)} · ${item.added_at}`;
      meta.append(name, sub);
      const rm = document.createElement("button");
      rm.textContent = I18N.t("removeFile");
      rm.onclick = () => send("drop_unshare", {id: item.id});
      row.append(meta, rm);
      return row;
    }));
  }

  function renderReceived(items) {
    const box = byId("dropReceivedList");
    if (!items.length) {
      clearEl(box, I18N.t("dropEmptyReceived"));
      return;
    }
    box.replaceChildren(...items.map(item => {
      const row = document.createElement("div");
      row.className = "actions drop-row";
      const meta = document.createElement("div");
      meta.className = "drop-meta";
      const name = document.createElement("strong");
      name.textContent = item.name;
      name.title = item.path || item.name;
      const sub = document.createElement("small");
      sub.textContent = `${fmtSize(item.size_bytes)} · ${item.received_at}`;
      meta.append(name, sub);

      const openBtn = document.createElement("button");
      openBtn.textContent = I18N.t("openFile");
      openBtn.onclick = () => send("drop_open_file", {id: item.id, folder: false});

      const dirBtn = document.createElement("button");
      dirBtn.textContent = I18N.t("openFolder");
      dirBtn.onclick = () => send("drop_open_file", {id: item.id, folder: true});

      row.append(meta, openBtn, dirBtn);
      if (item.is_studio_compatible) {
        const studioBtn = document.createElement("button");
        studioBtn.className = "accent-btn";
        studioBtn.textContent = I18N.t("sendToStudio");
        studioBtn.onclick = () => send("drop_to_studio", {id: item.id});
        row.append(studioBtn);
      }
      return row;
    }));
  }

  function renderNotes(items) {
    const box = byId("dropNotesList");
    if (!items.length) {
      clearEl(box, I18N.t("dropEmptyNotes"));
      return;
    }
    box.replaceChildren(...items.map(note => {
      const row = document.createElement("div");
      row.className = "actions drop-row";
      const meta = document.createElement("div");
      meta.className = "drop-meta";
      const top = document.createElement("div");
      top.className = "drop-note-head";
      const pill = document.createElement("span");
      pill.className = "pill " + (note.sender === "phone" ? "ok" : "");
      pill.textContent = I18N.t(note.sender === "phone" ? "dropFromPhone" : "dropFromLaptop");
      const at = document.createElement("small");
      at.textContent = note.created_at;
      top.append(pill, at);
      const body = document.createElement("span");
      body.className = "drop-note-body";
      body.textContent = note.text;
      meta.append(top, body);

      const copyBtn = document.createElement("button");
      copyBtn.textContent = I18N.t("copy");
      copyBtn.onclick = () => send("copy", {text: note.text});
      row.append(meta, copyBtn);
      return row;
    }));
  }

  function render() {
    const s = lastSnap || {
      running: false, url: "", qr_data_url: "", save_dir: "~/Downloads/LocalDrop",
      shared: [], received: [], notes: [], connected_clients: 0,
    };
    const running = !!s.running;
    const status = byId("dropStatus");
    status.textContent = I18N.t(running ? "dropRunning" : "stateIdle");
    status.className = "pill " + (running ? "ok" : "");

    const pill = byId("dropPill");
    pill.hidden = !running;
    pill.textContent = I18N.t("dropHeaderPill", {n: s.received.length});

    byId("dropRecvCount").textContent = String(s.received.length);
    byId("dropShareCount").textContent = String(s.shared.length);

    const toggle = byId("dropToggle");
    toggle.textContent = I18N.t(running ? "stop" : "start");
    toggle.classList.toggle("stop", running);

    const urlBar = byId("dropUrlBar");
    urlBar.hidden = !running;
    byId("dropUrl").textContent = s.url || "";

    const qr = byId("dropQr");
    const emptyQr = byId("dropEmptyQr");
    if (running && s.qr_data_url) {
      qr.src = s.qr_data_url;
      qr.hidden = false;
      emptyQr.hidden = true;
    } else {
      qr.removeAttribute("src");
      qr.hidden = true;
      emptyQr.hidden = false;
    }
    byId("dropQrHint").textContent = running
      ? I18N.t("dropQrScanHint", {ip: s.lan_ip, port: s.port})
      : I18N.t("dropQrIdleHint");

    byId("dropDir").value = s.save_dir || "";
    byId("dropClear").disabled = !s.received.length && !s.notes.length;

    renderShared(s.shared);
    renderReceived(s.received);
    renderNotes(s.notes);
  }

  byId("dropToggle").onclick = () => send("drop_toggle");
  byId("copyDropUrl").onclick = () => {
    const url = byId("dropUrl").textContent;
    if (url) send("copy", {text: url});
  };
  byId("dropPickDir").onclick = () => send("drop_pick_dir");
  byId("dropPickFiles").onclick = () => send("drop_pick_files");
  byId("dropClear").onclick = () => send("drop_clear_history");
  byId("dropSendText").onclick = () => {
    const area = byId("dropTextInput");
    const text = area.value.trim();
    if (!text) return;
    send("drop_send_text", {text});
    area.value = "";
  };

  function receive(snap) {
    lastSnap = snap;
    if (snap && snap.show) navigate("drop");
    render();
  }

  function refreshI18n() {
    render();
  }

  render();
  return {receive, refreshI18n};
}
