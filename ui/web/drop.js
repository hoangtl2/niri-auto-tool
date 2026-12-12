"use strict";

function createLocalDrop(send, navigate, isVisible = () => true) {
  const byId = id => document.getElementById(id);
  let lastSnap = null;
  let dirty = false;
  let renderedShared, renderedReceived, renderedNotes, renderedPending, renderedApproved, renderedIps, renderedQr;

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

  function appendThumb(row, kind, item) {
    if (!item.has_preview) return;
    const thumb = document.createElement("img");
    thumb.className = "drop-thumb";
    thumb.loading = "lazy";
    thumb.decoding = "async";
    thumb.alt = "";
    thumb.src = `niri-thumb://drop/${kind}/${item.id}.jpg`;
    row.append(thumb);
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
      appendThumb(row, "shared", item);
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

  function dismiss(action, id, label) {
    const button = document.createElement("button");
    button.textContent = "×";
    button.title = I18N.t(label);
    button.setAttribute("aria-label", button.title);
    button.onclick = () => send(action, {id});
    return button;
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
      appendThumb(row, "received", item);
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
      row.append(dismiss("drop_remove_received", item.id, "dropDismissReceived"));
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
      const actions = document.createElement("div");
      actions.className = "actions";
      if (note.url) {
        const open = document.createElement("button");
        open.textContent = I18N.t("dropOpenLink");
        open.onclick = () => send("drop_open_url", {url: note.url});
        actions.append(open);
      }
      actions.append(copyBtn, dismiss("drop_remove_note", note.id, "dropDeleteNote"));
      row.append(meta, actions);
      return row;
    }));
  }

  function renderClipboard(clip, autoCopy) {
    const text = clip?.text || "";
    const preview = byId("dropClipPreview");
    if (preview) {
      preview.textContent = text.length > 360 ? text.slice(0, 360) + "…" : text || I18N.t("dropClipEmpty");
      preview.classList.toggle("muted", !text);
    }
    const meta = byId("dropClipMeta");
    if (meta) meta.hidden = !text;
    const sender = byId("dropClipSender");
    if (sender && text) {
      const fromPhone = clip.sender === "phone";
      sender.classList.toggle("ok", fromPhone);
      sender.textContent = fromPhone ? I18N.t("dropFromPhone") : I18N.t("dropFromLaptop");
    }
    const time = byId("dropClipTime");
    if (time) time.textContent = clip?.updated_at || "";
    if (clipCopy) clipCopy.disabled = !text;
    if (clipAuto) clipAuto.checked = !!autoCopy;
  }

  function renderTransfer(transfer) {
    byId("dropTransfer").hidden = !transfer?.active;
    if (!transfer?.active) return;
    const direction = transfer.direction === "upload" ? "dropReceiving" : "dropSending";
    byId("dropTransferName").textContent = I18N.t(direction, {name: transfer.name});
    byId("dropTransferStats").textContent =
      `${fmtSize(transfer.speed_bps)}/s · ${fmtSize(transfer.transferred)} / ${fmtSize(transfer.total)}`;
    byId("dropTransferBar").style.width = (transfer.total ? 100 * transfer.transferred / transfer.total : 0) + "%";
  }

  function updateHeaderPill(s) {
    const pill = byId("dropPill");
    pill.hidden = !s?.running;
    pill.textContent = I18N.t("dropHeaderPill", {n: s?.received.length ?? 0});
  }

  function renderClients(listId, clients, pending) {
    const box = byId(listId);
    if (!clients.length) {
      clearEl(box, I18N.t("dropNoClients"));
      return;
    }
    box.replaceChildren(...clients.map(client => {
      const row = document.createElement("div");
      row.className = "actions drop-row";
      const meta = document.createElement("div");
      meta.className = "drop-meta";
      const ip = document.createElement("strong");
      ip.textContent = client.ip;
      const agent = document.createElement("small");
      agent.textContent = client.agent;
      meta.append(ip, agent);
      row.append(meta);
      if (pending) {
        const approve = document.createElement("button");
        approve.textContent = I18N.t("dropApproveClient");
        approve.onclick = () => send("drop_approve_client", {id: client.id});
        row.append(approve);
      }
      const deny = document.createElement("button");
      deny.textContent = I18N.t(pending ? "dropDenyClient" : "dropRevokeClient");
      deny.onclick = () => send("drop_deny_client", {id: client.id});
      row.append(deny);
      return row;
    }));
  }

  function renderSecurity(s) {
    byId("dropRequirePin").checked = !!s.require_pin;
    byId("dropApproveClients").checked = !!s.approve_clients;
    byId("dropPinRow").hidden = !s.require_pin || !s.pin_code;
    byId("dropPinCode").textContent = s.require_pin ? s.pin_code || "" : "";
    byId("dropClientLists").hidden = !s.approve_clients;
    const pending = s.pending_clients || [];
    const approved = s.approved_clients || [];
    const pendingSig = JSON.stringify(pending);
    const approvedSig = JSON.stringify(approved);
    if (pendingSig !== renderedPending) {
      renderClients("dropPendingList", pending, true);
      renderedPending = pendingSig;
    }
    if (approvedSig !== renderedApproved) {
      renderClients("dropApprovedList", approved, false);
      renderedApproved = approvedSig;
    }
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
      if (s.qr_data_url !== renderedQr) {
        qr.src = s.qr_data_url;
        renderedQr = s.qr_data_url;
      }
      qr.hidden = false;
      emptyQr.hidden = true;
    } else {
      if (renderedQr !== "") {
        qr.removeAttribute("src");
        renderedQr = "";
      }
      qr.hidden = true;
      emptyQr.hidden = false;
    }
    const ips = s.lan_ips || [];
    const selector = byId("dropIpSelect");
    byId("dropIpLabel").hidden = !running || ips.length < 2;
    if (!byId("dropIpLabel").hidden) {
      const ipsSig = JSON.stringify(ips);
      if (ipsSig !== renderedIps) {
        selector.replaceChildren(...ips.map(({ip, iface}) => new Option(iface ? iface + " · " + ip : ip, ip)));
        renderedIps = ipsSig;
      }
      selector.value = s.lan_ip;
    }
    byId("dropQrHint").textContent = running
      ? I18N.t("dropQrScanHint", {ip: s.lan_ip, port: s.port})
      : I18N.t("dropQrIdleHint");

    byId("dropDir").value = s.save_dir || "";
    const shared = s.shared || [];
    const received = s.received || [];
    const notes = s.notes || [];
    byId("dropClear").disabled = !received.length && !notes.length && !s.clipboard?.text;

    renderTransfer(s.transfer);
    renderSecurity(s);
    byId("dropClearShared").disabled = !shared.length;
    const sharedSig = JSON.stringify(shared);
    const receivedSig = JSON.stringify(received);
    const notesSig = JSON.stringify(notes);
    if (sharedSig !== renderedShared) {
      renderShared(shared);
      renderedShared = sharedSig;
    }
    if (receivedSig !== renderedReceived) {
      renderReceived(received);
      renderedReceived = receivedSig;
    }
    renderClipboard(s.clipboard, s.auto_copy_clipboard);
    if (notesSig !== renderedNotes) {
      renderNotes(notes);
      renderedNotes = notesSig;
    }
  }

  byId("dropToggle").onclick = () => send("drop_toggle");
  byId("dropRequirePin").onchange = e => send("drop_set_security", {require_pin: e.target.checked});
  byId("dropApproveClients").onchange = e => send("drop_set_security", {approve_clients: e.target.checked});
  byId("dropRegenPin").onclick = () => send("drop_regen_pin");
  byId("copyDropUrl").onclick = () => {
    const url = byId("dropUrl").textContent;
    if (url) send("copy", {text: url});
  };
  byId("dropIpSelect").onchange = e => send("drop_set_ip", {ip: e.target.value});
  byId("dropOpenDir").onclick = () => send("drop_open_save_dir");
  byId("dropClearShared").onclick = () => send("drop_clear_shared");
  byId("dropPickDir").onclick = () => send("drop_pick_dir");
  byId("dropPickFiles").onclick = () => send("drop_pick_files");
  byId("dropClear").onclick = () => send("drop_clear_history");
  byId("dropPasteSend").onclick = () => send("drop_paste_send");
  const clipPush = byId("dropClipPush");
  const clipCopy = byId("dropClipCopy");
  const clipAuto = byId("dropClipAuto");
  if (clipPush) clipPush.onclick = () => send("drop_clip_push");
  if (clipCopy) clipCopy.onclick = () => send("drop_clip_copy");
  if (clipAuto) clipAuto.onchange = () => send("drop_clip_auto", {enabled: clipAuto.checked});
  byId("dropSendText").onclick = () => {
    const area = byId("dropTextInput");
    const text = area.value.trim();
    if (!text) return;
    send("drop_send_text", {text});
    area.value = "";
  };

  function receive(snap) {
    lastSnap = snap;
    dirty = false; // This snapshot supersedes any pending render during navigation.
    if (snap && snap.show) navigate("drop");
    refresh();
  }

  function receiveTransfer(transfer) {
    if (lastSnap) lastSnap.transfer = transfer;
    if (isVisible()) renderTransfer(transfer);
    else dirty = true;
  }

  function flush() {
    if (dirty && isVisible()) {
      dirty = false;
      render();
    }
  }

  function refresh() {
    updateHeaderPill(lastSnap);
    dirty = true;
    flush();
  }

  function refreshI18n() {
    renderedShared = renderedReceived = renderedNotes = renderedPending = renderedApproved = renderedIps = undefined;
    refresh();
  }

  refresh();
  return {receive, receiveTransfer, refreshI18n, flush};
}
