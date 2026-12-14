"use strict";

function createWorkflow(send) {
  const el = name => document.getElementById("flow" + name);
  const choices = ["snip", "resize", "strip", "pdf", "searchable", "ocr", "compact", "vault", "video"];
  let state = {files: [], steps: []};
  const change = steps => send("flow_steps", {steps});
  for (const key of ["Pick", "Media", "Drop", "Clear", "Run", "Cancel", "Open"]) {
    el(key).onclick = () => send("flow_" + key.toLowerCase());
  }
  el("Save").onclick = () => send("flow_save", {name: el("Name").value});
  el("Load").onclick = () => send("flow_load", {name: el("Saved").value});
  el("Delete").onclick = () => send("flow_delete", {name: el("Saved").value});
  el("Scan").onclick = () => change(["searchable"]);
  el("Capture").onclick = () => change(["snip", "ocr", "compact", "vault"]);
  el("Clip").onclick = () => change(["video"]);
  el("Add").onclick = () => {
    const step = el("Select").value;
    if (step && !state.steps.includes(step)) change([...state.steps, step]);
  };

  function renderList(files) {
    const items = files ? state.files.map(f => f.id) : state.steps;
    const list = el(files ? "Files" : "Steps");
    let dragged = -1;
    function move(from, to) {
      if (from < 0 || to < 0 || to >= items.length || from === to || state.running) return;
      const order = items.slice();
      order.splice(to, 0, ...order.splice(from, 1));
      if (files) send("flow_order", {ids: order});
      else change(order);
    }
    list.replaceChildren(...items.map((id, i) => {
      const row = document.createElement("li");
      const label = document.createElement("span");
      label.textContent = (i + 1) + ". " + (files ? state.files[i].name : I18N.t("flow_" + id));
      row.append(label);
      row.draggable = !state.running;
      row.ondragstart = event => {
        dragged = i;
        event.dataTransfer.setData("application/x-workflow-step", String(i));
      };
      row.ondragover = event => { if (dragged >= 0) event.preventDefault(); };
      row.ondrop = event => { event.preventDefault(); move(dragged, i); };
      row.ondragend = () => { dragged = -1; };
      function button(text, title, action, disabled = false) {
        const b = document.createElement("button");
        b.type = "button";
        b.textContent = text;
        b.title = I18N.t(title);
        b.setAttribute("aria-label", b.title + " · " + label.textContent);
        b.onclick = action;
        b.disabled = disabled || state.running;
        row.append(b);
      }
      button("↑", "flowUp", () => move(i, i-1), !i);
      button("↓", "flowDown", () => move(i, i+1), i === items.length-1);
      button("×", "mediaRemove", () => files ? send("flow_remove", {id}) : change(items.filter(x => x !== id)));
      return row;
    }));
    if (!items.length && files) list.textContent = I18N.t("flowEmpty");
  }

  return data => {
    state = data;
    for (const key of ["Pick", "Media", "Drop", "Clear", "Run", "Scan", "Clip", "Capture", "Select", "Add"]) {
      el(key).disabled = data.running;
    }
    const saved = el("Saved");
    const previous = saved.value;
    saved.replaceChildren(...data.presets.map(name => new Option(name, name)));
    if (data.presets.includes(previous)) saved.value = previous;
    saved.parentElement.hidden = !data.presets.length;
    el("Save").disabled = el("Load").disabled = el("Delete").disabled = data.running;
    el("Cancel").disabled = !data.running;
    el("Open").hidden = !data.output;
    el("Status").textContent = [I18N.t(data.status), data.detail, data.output].filter(Boolean).join(" · ");
    const select = el("Select");
    const current = select.value;
    select.replaceChildren(...choices.filter(x => !data.steps.includes(x)).map(id => new Option(I18N.t("flow_" + id), id)));
    if ([...select.options].some(opt => opt.value === current)) select.value = current;
    renderList(true);
    renderList(false);
  };
}
