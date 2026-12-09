"use strict";
const $ = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const send = (action, data = {}) =>
  window.webkit.messageHandlers.niriBridge.postMessage(JSON.stringify({action, ...data}));
const icons = {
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
  chat: [
    ["interval_sec","Khoảng cách (giây)",1,3600], ["jitter_sec","Độ lệch ± (giây)",0,120],
    ["max_count","Số tin tối đa",0,100000], ["max_duration_min","Tự dừng (phút)",0,1000000],
  ],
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
    ${chat ? '<button id="test">Gửi thử 1 tin</button>' : ""}</div>`;
  hero.querySelector("button").onclick = () => send("toggle", {key});
  const speeds = chat ? [5,15,30,60] : [50,100,250,500];
  $("#" + key + "Settings").innerHTML = `
    <h3><i data-icon="pulse"></i>${chat ? "Lịch gửi" : "Thiết lập click"}<small>0 = không giới hạn</small></h3>
    ${chat ? "" : '<div class="choices"><button data-mouse="left">Trái</button><button data-mouse="right">Phải</button><button data-mouse="middle">Giữa</button></div>'}
    <div class="choices">${speeds.map(n => `<button data-speed="${key}" value="${n}">${n}${chat ? "s" : "ms"}</button>`).join("")}</div>
    <div class="fields">${fields[key].map(([name,label,min,max]) =>
      `<label>${label}<input type="number" required data-field="${key}.${name}" min="${min}" max="${max}" step="${name.endsWith("_sec") && chat ? 0.1 : 1}"></label>`).join("")}</div>
    ${chat ? '<label class="random"><input type="checkbox" data-field="chat.random_order">Chọn câu ngẫu nhiên</label>' : ""}`;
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
for (const id of ["restart","check","test","clear","setup","quit","close"]) {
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
  document.body.dataset.theme = model.theme;
  document.body.classList.toggle("solid", !model.glass);
  $("#glass").textContent = model.glass ? "Glass" : "Solid";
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
for (const chip of all("#chips button")) chip.onclick = () => {
  const text = $("#messages");
  text.setRangeText(chip.textContent,text.selectionStart,text.selectionEnd,"end");
  text.focus();
  text.oninput();
};
function form(data) {
  model = data;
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
  $("#check").disabled = $("#test").disabled = !!s.connecting || s.testing;
  $("#check").textContent = s.connecting === "check" ? "Đang kiểm tra…" : "Kiểm tra kết nối";
  for (const k of ["chat","click"]) {
    const v = s[k], hero = $("#" + k + " .hero");
    const find = q => hero.querySelector(q);
    const waiting = v.running && v.remaining > 0;
    find(".metrics b").textContent = v.count;
    find(".timer").textContent = !v.running ? "00:00" : waiting ? v.remaining.toFixed(1)+" s" : v.timer;
    find(".caption").textContent = waiting ? (k === "chat" ? "Tin tiếp theo" : "Bắt đầu sau") : "Thời gian";
    find(".pill").textContent = v.error ? "Lỗi" : !v.running ? "Đang nghỉ" : waiting ? "Đếm ngược" : "Đang chạy";
    find(".pill").className = "pill " + (v.error ? "error" : v.running ? "ok" : "");
    find(".track div").style.width = (v.running ? v.progress*100 : 0)+"%";
    find("button").textContent = v.running ? "Dừng" : "Bắt đầu";
    find("button").classList.toggle("stop",v.running);
  }
  const stats = [
    ["Hồ sơ",model.active],["Vesktop",s.channel || "Chưa kết nối"],
    ["Auto Chat",model.chat.interval_sec+" s · "+s.chat.count+" tin"],
    ["Auto Click",model.click.interval_ms+" ms · "+s.click.count+" click"],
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
  if (event === "form") form(data);
  if (event === "state" && model) render(data);
  if (event === "preview") $("#preview").textContent = data;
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
  else if (key === "l") navigate(current === "log" ? previous : "log");
  else if (key === "enter" && fields[current]) send("toggle",{key:current});
  else return;
  e.preventDefault();
});
send("ready");
