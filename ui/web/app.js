"use strict";
const $ = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const send = (action, data = {}) =>
  window.webkit.messageHandlers.niriBridge.postMessage(JSON.stringify({action, ...data}));
const icons = {
  studio: "M5 2h9l5 5v15H5ZM14 2v6h5M8 13h8M8 17h5",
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
  power: "M12 2v10M6 5a9 9 0 1 0 12 0",
};
let current = "chat", previous = "chat", model, operation, toast;
let historyItems = [];
const fields = {
  click: [
    ["interval_ms","Khoảng cách (ms)",10,60000], ["jitter_ms","Độ lệch ± (ms)",0,5000],
    ["start_delay_sec","Đếm ngược (giây)",0,30], ["max_clicks","Số click tối đa",0,1000000],
    ["max_duration_min","Tự dừng (phút)",0,1000000],
  ],
};
for (const key of ["chat","click"]) {
  const chat = key === "chat";
  const hero = $("#" + key + " .hero");
  hero.innerHTML = `
    <div class="head"><h2>Auto ${chat ? "Chat" : "Click"}</h2><span class="pill">Đang nghỉ</span></div>
    <div class="metrics"><div><b>0</b><span>${chat ? "tin đã gửi" : "lần click"}</span></div>
    <div><span class="caption">Thời gian</span><b class="timer">00:00</b></div></div>
    <div class="track"><div></div></div>
    <div class="actions"><button class="primary">Bắt đầu</button>
    ${chat ? '<span id="activeRules"></span><label>Tự dừng (phút)<input data-field="chat.max_duration_min" type="number" min="0" max="1000000"></label>' : ""}</div>`;
  hero.querySelector("button").onclick = () => send("toggle", {key});
  if (chat) continue;
  const speeds = [50,100,250,500];
  $("#" + key + "Settings").innerHTML = `
    <h3><i data-icon="pulse"></i>Thiết lập click<small>0 = không giới hạn</small></h3>
    ${chat ? "" : '<div class="choices"><button data-mouse="left">Trái</button><button data-mouse="right">Phải</button><button data-mouse="middle">Giữa</button></div>'}
    <div class="choices">${speeds.map(n => `<button data-speed="${key}" value="${n}">${n}ms</button>`).join("")}</div>
    <div class="fields">${fields[key].map(([name,label,min,max]) =>
      `<label>${label}<input type="number" required data-field="${key}.${name}" min="${min}" max="${max}" step="1"></label>`).join("")}</div>
    `;
}
for (const icon of all("i")) {
  icon.innerHTML = `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${icons[icon.dataset.icon]}"/></svg>`;
}
function navigate(view) {
  if (current !== "log") previous = current;
  current = view;
  for (const tab of all("article")) tab.hidden = tab.id !== view;
  for (const b of all("[data-view]")) b.classList.toggle("active", b.dataset.view === view);
  $("main").scrollTop = 0;
  if (view === "log") $('[data-view="log"]').classList.remove("unread");
}
for (const b of all("[data-view]")) b.onclick = () => navigate(b.dataset.view);
for (const id of ["restart","check","clear","setup","quit","close"]) {
  $("#" + id).onclick = () => send(id);
}
$("#backendCheck").onclick = () => send("backend");
for (const b of all("[data-copy]")) b.onclick = () => send("copy",{text:$("#"+b.dataset.copy).textContent});
function edit(section,key,value) {
  if (section === "app") model[key] = value;
  else model[section][key] = value;
  send("edit",{section,key,value});
  highlights();
}
function highlights() {
  for (const b of all("[data-scale]")) b.classList.toggle("active",Number(b.dataset.scale) === model.gdrive.scale_factor);
  document.body.dataset.theme = model.theme;
  document.body.classList.toggle("solid", !model.glass);
  $("#glass").textContent = model.glass ? "Glass" : "Matte";
  for (const b of all("[data-mouse]")) b.classList.toggle("active",model.click.button === b.dataset.mouse);
  for (const b of all("[data-speed]")) {
    const k = b.dataset.speed;
    b.classList.toggle("active",model[k][fields[k][0][0]] === Number(b.value));
  }
}
$("#theme").onchange = e => edit("app","theme",e.target.selectedIndex);
$("#glass").onclick = () => edit("app","glass",!model.glass);
$("#background").onchange = e => edit("app","background",e.target.checked);
for (const b of all("[data-mouse]")) b.onclick = () => edit("click","button",b.dataset.mouse);
for (const b of all("[data-speed]")) b.onclick = () => {
  const k = b.dataset.speed;
  const input = $(`[data-field="${k}.${fields[k][0][0]}"]`);
  input.value = b.value;
  input.oninput();
};
for (const input of all("[data-field]")) {
  const [section,key] = input.dataset.field.split(".");
  input.oninput = () => {
    if (input.type === "number" && (!input.value || !input.validity.valid)) return;
    edit(section,key,input.type === "checkbox" ? input.checked :
      input.type === "number" ? input.valueAsNumber : input.value);
  };
  if (input.type === "number") input.onblur = () => input.value = model[section][key];
}
const cards = new Map();
$("#addRule").onclick = () => send("rule",{op:"add"});
function buildRules(rules) {
  cards.clear();
  $("#rules").replaceChildren();
  for (const rule of rules) {
    const id = rule.id;
    const card = $("#ruleTemplate").content.firstElementChild.cloneNode(true);
    const find = q => card.querySelector(q);
    cards.set(id,card);
    $("#rules").append(card);
    const speeds = [...card.querySelectorAll(".speeds button")];
    const highlight = () => {
      for (const b of speeds) b.classList.toggle("active",parseInt(b.textContent) === rule.interval_sec);
    };
    for (const input of card.querySelectorAll("[data-key]")) {
      const key = input.dataset.key;
      if (input.type === "checkbox") input.checked = rule[key];
      else input.value = key === "messages" ? rule[key].join("\n") : rule[key];
      input.oninput = () => {
        if (!input.validity.valid) return;
        const value = input.type === "checkbox" ? input.checked :
          input.type === "number" ? input.valueAsNumber : input.value;
        rule[key] = key === "messages" ? value.split("\n") : value;
        send("edit",{section:"chat",id,key,value});
        highlight();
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
      text.setRangeText(b.textContent,text.selectionStart,text.selectionEnd,"end");
      text.focus();
      text.oninput();
    };
    find(".test").onclick = () => send("test",{id});
    find(".duplicate").onclick = () => send("rule",{op:"duplicate",id});
    find(".remove").onclick = () => send("rule",{op:"delete",id});
    highlight();
  }
}
function renderRules(s) {
  const chat = s.chat;
  $("#chat .primary").disabled = s.testing || s.connecting === "restart";
  const live = new Map((chat.rules || []).map(r => [r.id,r]));
  let active = 0;
  for (const rule of model.chat.rules) {
    const card = cards.get(rule.id), item = live.get(rule.id);
    const ready = rule.enabled && rule.messages.some(m => m.trim());
    if (chat.running ? item && !item.done : ready) active++;
    const badge = card.querySelector(".pill");
    badge.textContent = !rule.enabled ? "Đã tắt" : !ready ? "Trống" :
      item ? item.sent_count+" tin · "+(item.done ? "Hoàn tất" :
        chat.running ? item.next_in_sec.toFixed(1)+" s" : "Đã dừng") : "Sẵn sàng";
    badge.classList.toggle("ok",!!(chat.running && item && !item.done));
    for (const input of card.querySelectorAll("button,input,textarea")) input.disabled = chat.running;
    card.querySelector(".test").disabled = s.testing || !!s.connecting || chat.running || !ready;
    card.querySelector(".remove").disabled = chat.running || cards.size === 1;
  }
  $("#addRule").disabled = chat.running;
  $("#chat .hero input").disabled = chat.running;
  $("#activeRules").textContent = active+" kịch bản";
  $("#chat .caption").title = chat.upcoming || "";
}
let downloading = false;
$("#url").oninput = () => send("identify",{raw:$("#url").value});
$("#paste").onclick = () => send("paste");
$("#download").onclick = () => send(downloading ? "cancel" : "drive",
  {raw:$("#url").value, filename:$("#filename").value});
for (const b of all("[data-scale]")) b.onclick = () => edit("gdrive","scale_factor",Number(b.dataset.scale));
function renderDrive(d) {
  downloading = d.running;
  $("#drivePill").hidden = !d.running;
  $("#drivePill").textContent = "Drive · "+(d.current_page || 0)+"/"+(d.total_pages || 0);
  $("#drive .hero .pill").textContent = d.running ? "Đang tải" :
    ({complete:"Hoàn tất",error:"Lỗi",cancelled:"Đã hủy"})[d.result] || "Sẵn sàng";
  $("#drive .hero .pill").className = "pill "+(d.running || d.result === "complete" ? "ok" : d.result === "error" ? "error" : "");
  $("#drive .metrics b").textContent = (d.current_page || 0)+" / "+(d.total_pages || 0);
  $("#stage").textContent = d.stage || "Dán liên kết tài liệu Google Drive để bắt đầu.";
  $("#doc").textContent = d.doc_name || "";
  $("#drive .track div").style.width = (d.total_pages ? 100*d.current_page/d.total_pages : 0)+"%";
  $("#download").textContent = downloading ? "Hủy" : "Tải PDF";
  $("#download").classList.toggle("stop",downloading);
  for (const el of all(".options input,.options button")) el.disabled = downloading;
}
function recent(items) {
  $("#recent").replaceChildren();
  if (!items.length) $("#recent").textContent = "Chưa có tài liệu nào.";
  items.forEach((item,index) => {
    const row = document.createElement("div");
    row.className = "actions recent";
    const title = document.createElement("span");
    title.textContent = item.name+" · "+item.pages+" trang · "+item.size_mb+" MB";
    title.title = item.path;
    row.append(title);
    for (const folder of [false,true]) {
      const b = document.createElement("button");
      b.textContent = folder ? "Mở thư mục" : "Mở PDF";
      b.onclick = () => send("open",{index,folder});
      row.append(b);
    }
    const studio = document.createElement("button");
    studio.textContent = "Sửa / Nén PDF";
    studio.onclick = () => {
      navigate("studio");
      send("pdf_add_paths", {paths:[item.path]});
    };
    row.append(studio);
    $("#recent").append(row);
  });
}
function form(data) {
  model = data;
  buildRules(data.chat.rules);
  recent(data.gdrive.recent_downloads);
  $("#theme").selectedIndex = data.theme;
  $("#background").checked = data.background;
  for (const input of all("[data-field]")) {
    const [section,key] = input.dataset.field.split(".");
    const value = data[section][key];
    if (input.type === "checkbox") input.checked = value;
    else input.value = Array.isArray(value) ? value.join("\n") : value;
  }
  $("#profiles").replaceChildren(...data.names.map(name => {
    const b = document.createElement("button");
    b.textContent = b.title = name;
    b.classList.toggle("active",name === data.active);
    b.onclick = () => send("preset",{op:"switch",name});
    return b;
  }));
  highlights();
}
const dialog = $("dialog");
for (const [id,op,title] of [["add","duplicate","Nhân bản hồ sơ"],["rename","rename","Đổi tên hồ sơ"],["delete","delete","Xóa hồ sơ?"]]) {
  $("#" + id).onclick = () => {
    operation = op;
    $("#heading").textContent = title;
    $("#hint").textContent = model.active;
    $("#name").hidden = op === "delete";
    $("#name").value = op === "rename" ? model.active : "";
    $("#confirm").textContent = op === "delete" ? "Xóa" : "Lưu";
    dialog.showModal();
    if (op !== "delete") $("#name").select();
  };
}
$("#cancel").onclick = () => dialog.close();
$("form").onsubmit = e => {
  e.preventDefault();
  const name = $("#name").value.trim();
  if (operation !== "delete" && (!name || model.names.includes(name))) {
    $("#hint").textContent = "Nhập tên mới chưa được sử dụng.";
    return;
  }
  send("preset",{op:operation,name});
  dialog.close();
};
function render(s) {
  const backend = s.backend;
  $("#cdp").textContent = s.channel ? "CDP online" : "CDP offline";
  $("#backend").textContent = backend.available ? backend.backend : "Click offline";
  $("#channel").textContent = $("#channel").title = s.channel || "Chưa kết nối";
  $("#channel").classList.toggle("ok",!!s.channel);
  $("#cdp").classList.toggle("ok",!!s.channel);
  $("#backend").classList.toggle("ok",backend.available);
  $("#detail").textContent = backend.detail;
  $("#setup").hidden = backend.available;
  const locked = s.busy || !!s.connecting;
  for (const b of all("#profiles button,#add,#rename,#delete")) b.disabled = locked;
  $("#delete").disabled = locked || model.names.length === 1;
  $("#restart").disabled = s.chat.running || !!s.connecting || s.testing;
  $("#restart").textContent = s.connecting === "restart" ? "Đang khởi động lại…" : "Khởi động lại & Kết nối CDP";
  $("#check").disabled = !!s.connecting || s.testing;
  $("#check").textContent = s.connecting === "check" ? "Đang kiểm tra…" : "Kiểm tra kết nối";
  for (const k of ["chat","click"]) {
    const v = s[k], hero = $("#" + k + " .hero");
    const find = q => hero.querySelector(q);
    const waiting = v.running && v.remaining > 0;
    find(".metrics b").textContent = v.count;
    find(".timer").textContent = !v.running ? "00:00" : waiting ? v.remaining.toFixed(1)+" s" : v.timer;
    find(".caption").textContent = waiting ? (k === "chat" ? v.upcoming || "Tin tiếp theo" : "Bắt đầu sau") : "Thời gian";
    find(".pill").textContent = v.error ? "Lỗi" : !v.running ? "Đang nghỉ" : waiting ? "Đếm ngược" : "Đang chạy";
    find(".pill").className = "pill " + (v.error ? "error" : v.running ? "ok" : "");
    find(".track div").style.width = (v.running ? v.progress*100 : 0)+"%";
    find("button").textContent = v.running ? "Dừng" : "Bắt đầu";
    find("button").classList.toggle("stop",v.running);
  }
  renderRules(s);
  renderDrive(s.gdrive);
  const stats = [
    ["Hồ sơ",model.active],["Vesktop",s.channel || "Chưa kết nối"],
    ["Auto Chat",$("#activeRules").textContent+" · "+s.chat.count+" tin"],
    ["Auto Click",model.click.interval_ms+" ms · "+s.click.count+" click"],
    ["Tải Drive",$("#drive .hero .pill").textContent],
    ["IPC socket",s.ipc ? "Đang hoạt động" : "Ngoại tuyến"],
  ];
  $("#stats").replaceChildren(...stats.flatMap(([label,value]) => {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = label;
    dd.textContent = dd.title = value;
    return [dt,dd];
  }));
}
function logs() {
  const filter = $("#filter").value.toLowerCase();
  $("#lines").textContent = historyItems.slice().reverse().map(([time,text]) => time+"  "+text)
    .filter(line => line.toLowerCase().includes(filter)).join("\n") || "Không có nhật ký";
}
$("#filter").oninput = logs;
window.receive = (event,data) => {
  if (event === "studio") pdfStudio.receive(...data);
  if (event === "form") form(data);
  if (event === "state" && model) render(data);
  if (event === "preview" && cards.has(data[0])) cards.get(data[0]).querySelector(".preview span").textContent = data[1];
  if (event === "recent") recent(data);
  if (event === "paste") { $("#url").value = data; $("#url").oninput(); }
  if (event === "fileId") {
    $("#fileId").hidden = !$("#url").value;
    $("#fileId").textContent = data ? "ID · "+data : "Liên kết không hợp lệ";
  }
  if (event === "history") { historyItems = data; logs(); }
  if (event === "log") { historyItems.push(data); historyItems = historyItems.slice(-500); logs(); }
  if ((event === "unread" || (event === "log" && data[2])) && current !== "log")
    $('[data-view="log"]').classList.add("unread");
  if (event === "notice") {
    $("output").textContent = data;
    $("output").hidden = false;
    clearTimeout(toast);
    toast = setTimeout(() => $("output").hidden = true,4000);
  }
};
document.addEventListener("keydown", e => {
  if (!e.ctrlKey || e.repeat) return;
  const key = e.key.toLowerCase();
  if (key === "q") send("quit");
  else if (dialog.open) return;
  else if (key === "1" || key === "2") navigate(key === "1" ? "chat" : "click");
  else if (key === "3") navigate("drive");
  else if (key === "4") navigate("studio");
  else if (key === "enter" && current === "studio") $("#makePdf").click();
  else if (key === "l") navigate(current === "log" ? previous : "log");
  else if (key === "enter" && current === "drive") $("#download").click();
  else if (key === "enter" && ["chat","click"].includes(current)) send("toggle",{key:current});
  else return;
  e.preventDefault();
});
const pdfStudio = createStudio(send, navigate);
send("ready");
