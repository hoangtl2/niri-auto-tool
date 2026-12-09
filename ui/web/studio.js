"use strict";

function createStudio(send, navigate) {
  const byId = id => document.getElementById(id);
  const grid = byId("pageGrid");
  const pages = [];
  const options = {fit:"original", compress:"none", format:"png", dpi:150};
  let busy = false, dragging = null;

  function summary() {
    const selected = pages.filter(p => p.selected).length;
    const pdf = pages.filter(p => p.kind === "pdf").length;
    byId("pageCount").textContent = pages.length;
    byId("pageSummary").textContent = pdf+" trang PDF · "+(pages.length-pdf)+" ảnh";
    byId("selection").textContent = selected ? "Sẽ xuất "+selected+" trang đã chọn" : "Xuất toàn bộ";
    byId("selectAll").textContent = selected ? "Bỏ chọn" : "Chọn tất cả";
    byId("dropPages").hidden = !!pages.length;
    for (const id of ["selectAll","clearPages","makePdf","makeImages"])
      byId(id).disabled = busy || !pages.length;
    byId("pickPages").disabled = byId("dropPages").disabled = busy;
    grid.inert = byId("exportSettings").inert = busy;
  }

  function release(removed) {
    const retained = new Set(pages.map(p => p.id));
    const ids = [...new Set(removed.map(p => p.id))].filter(id => !retained.has(id));
    if (ids.length) send("pdf_release",{ids});
  }

  function move(from, to) {
    if (from === to || to < 0 || to >= pages.length) return;
    pages.splice(to, 0, pages.splice(from,1)[0]);
    draw();
  }

  function clearDrag() {
    dragging = null;
    for (const card of grid.children) card.classList.remove("moving","destination");
  }

  function draw() {
    const fragment = document.createDocumentFragment();
    pages.forEach((page,index) => {
      const card = byId("pageTemplate").content.firstElementChild.cloneNode(true);
      const find = selector => card.querySelector(selector);
      const image = find("img");
      image.src = page.thumb_data_url;
      image.alt = page.label;
      find(".source").textContent = find(".source").title = page.label;
      find("b").textContent = "#"+(index+1);
      const checkbox = find("input");
      checkbox.checked = page.selected;
      checkbox.onchange = () => {
        page.selected = checkbox.checked;
        summary();
      };
      function rotate(delta) {
        page.rotation = (page.rotation+delta+360)%360;
        image.style.transform = "rotate("+page.rotation+"deg)";
        find(".paper span").textContent = page.rotation ? page.rotation+"°" : "";
      }
      rotate(0);
      for (const b of card.querySelectorAll("button")) {
        const op = b.dataset.op;
        b.setAttribute("aria-label",b.title+" · trang "+(index+1));
        b.disabled = (op === "back" && !index) || (op === "forward" && index === pages.length-1);
        b.onclick = () => {
          if (op === "left" || op === "right") return rotate(op === "left" ? -90 : 90);
          let next = index;
          if (op === "back" || op === "forward") {
            next += op === "back" ? -1 : 1;
            move(index,next);
          } else {
            if (op === "duplicate") pages.splice(++next,0,{...page,selected:false});
            else release(pages.splice(index,1));
            draw();
          }
          const target = grid.children[Math.min(next,pages.length-1)];
          if (target) {
            const action = target.querySelector('[data-op="'+op+'"]');
            (action.disabled ? target.querySelector("input") : action).focus();
          } else byId("dropPages").focus();
        };
      }
      card.ondragstart = e => {
        dragging = index;
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain",String(index));
        card.classList.add("moving");
      };
      card.ondragover = e => {
        if (dragging === null) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = "move";
        card.classList.toggle("destination",dragging !== index);
      };
      card.ondragleave = e => {
        if (!card.contains(e.relatedTarget)) card.classList.remove("destination");
      };
      card.ondrop = e => {
        if (dragging === null) return;
        e.preventDefault();
        const from = dragging;
        clearDrag();
        move(from,index);
      };
      card.ondragend = clearDrag;
      fragment.append(card);
    });
    grid.replaceChildren(fragment);
    summary();
  }

  for (const group of document.querySelectorAll("#studio [data-option]")) {
    const key = group.dataset.option;
    for (const button of group.children) {
      button.onclick = () => {
        options[key] = key === "dpi" ? Number(button.textContent) : button.value;
        for (const peer of group.children) {
          peer.classList.toggle("active",peer === button);
          peer.setAttribute("aria-pressed",String(peer === button));
        }
      };
    }
    group.firstElementChild.click();
  }
  byId("pickPages").onclick = byId("dropPages").onclick = () => send("pdf_pick_files");
  byId("pickFolder").onclick = () => send("pdf_pick_output_dir");
  byId("clearPages").onclick = () => {
    release(pages.splice(0));
    byId("studioMessage").hidden = true;
    byId("studioStatus").className = "pill";
    byId("studioStatus").textContent = "Sẵn sàng";
    byId("studioProgress").style.width = "0%";
    draw();
  };
  byId("selectAll").onclick = () => {
    const select = !pages.some(p => p.selected);
    pages.forEach(p => p.selected = select);
    draw();
  };
  function exportPages(action) {
    const selected = pages.filter(p => p.selected);
    const order = (selected.length ? selected : pages).map(({id,rotation}) => ({id,rotation}));
    send(action,{...options,order,filename:byId("pdfName").value,directory:byId("pdfFolder").value});
  }
  byId("makePdf").onclick = () => exportPages("pdf_export_pdf");
  byId("makeImages").onclick = () => exportPages("pdf_export_images");
  byId("openResult").onclick = () => send("pdf_open_path");
  byId("openParent").onclick = () => send("pdf_open_path",{parent:true});

  function receive(event, value) {
    if (event === "directory") { byId("pdfFolder").value = value; return; }
    if (event === "show") return navigate("studio");
    const track = byId("studioProgress"), status = byId("studioStatus");
    const message = byId("studioMessage");
    if (event === "progress") {
      track.style.width = (100*value.current/value.total)+"%";
      return;
    }
    if (event === "start") {
      busy = true;
      track.style.width = "0%";
      message.hidden = true;
    } else if (event === "stage") {
      message.hidden = false;
      message.querySelector("span").textContent = value;
    } else {
      busy = false;
      track.style.width = event === "error" ? "0%" : "100%";
      if (event === "append") {
        for (const page of value) pages.push({...page,selected:false});
        draw();
        message.hidden = true;
      } else {
        message.hidden = false;
        message.querySelector("span").textContent = event === "error" ? value :
          value.path ? value.name+" · "+value.pages+" trang · "+value.size_mb+" MB" :
          value.count+" ảnh "+value.format.toUpperCase()+" · "+value.dir;
      }
    }
    byId("openResult").hidden = event !== "complete" || !value.path;
    byId("openParent").hidden = event !== "complete";
    status.textContent = busy ? "Đang xử lý" : event === "error" ? "Lỗi" : "Hoàn tất";
    status.className = "pill "+(event === "error" ? "error" : "ok");
    summary();
  }
  draw();
  return {receive};
}
