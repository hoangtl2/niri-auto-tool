const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

let visible = false;
let lang = "en";
let listRenders = 0;
const elements = new Map();
function element() {
  return {
    style: {},
    classList: {toggle() {}},
    append() {},
    replaceChildren() {},
    removeAttribute() {},
  };
}
const byId = id => {
  if (!elements.has(id)) elements.set(id, element());
  return elements.get(id);
};
byId("dropSharedList").replaceChildren = () => listRenders++;
const context = vm.createContext({
  document: {getElementById: byId, createElement: element},
  I18N: {t: (key, vars) => [lang, key, ...Object.values(vars || {})].join(":")},
});
const dropSource = fs.readFileSync(path.join(__dirname, "../ui/web/drop.js"), "utf8");
assert.equal(dropSource.includes("JSON.stringify"), false);
vm.runInContext(dropSource, context);
const drop = context.createLocalDrop(() => {}, view => {
  assert.equal(view, "drop");
  visible = true;
  drop.flush();
}, () => visible);
const snapshot = {running: true, shared: [], received: [], notes: []};
const transfer = {active: true, direction: "upload", name: "example.pdf", speed_bps: 1024, transferred: 512, total: 1024};

drop.receive({...snapshot, received: [{name: "old.pdf"}]});
drop.receive({...snapshot});
drop.receiveTransfer(transfer);
lang = "vi";
drop.refreshI18n();
drop.flush();
assert.equal(byId("dropPill").hidden, false);
assert.equal(byId("dropPill").textContent, "vi:dropHeaderPill:0");
assert.equal(byId("dropTransferBar").style.transform, undefined);
assert.equal(listRenders, 0);

visible = true;
drop.flush();
assert.equal(byId("dropRecvCount").textContent, "0");
assert.equal(byId("dropTransferName").textContent, "vi:dropReceiving:example.pdf");
const bar = byId("dropTransferBar");
assert.equal(bar.style.transform, "scaleX(0.5)");
assert.doesNotMatch(byId("dropTransferStats").textContent, /dropRemaining/);
drop.receiveTransfer({...transfer, transferred: 2048, total: 67 * 1024});
assert.match(byId("dropTransferStats").textContent, /vi:dropRemaining:1:05$/);
drop.receiveTransfer({...transfer, speed_bps: 0});
assert.doesNotMatch(byId("dropTransferStats").textContent, /dropRemaining|Infinity|NaN/);
for (const [transferred, total, fraction] of [[0, 0, 0], [1, 4, 0.25], [4, 4, 1], [5, 4, 1]]) {
  drop.receiveTransfer({...transfer, name: "clip.mp4", transferred, total});
  assert.equal(bar.style.transform, `scaleX(${fraction})`);
  assert.equal(bar.style.width, undefined);
}
drop.flush();
assert.equal(listRenders, 1);

visible = false;
drop.receiveTransfer({active: false});
assert.equal(byId("dropTransfer").hidden, false);
visible = true;
drop.flush();
assert.equal(byId("dropTransfer").hidden, true);
assert.equal(listRenders, 1);

visible = false;
drop.receive({...snapshot, running: false});
assert.equal(byId("dropPill").hidden, true);
drop.receive({...snapshot, shared: [{id: "a", name: "a.pdf", size_bytes: 100, added_at: "12:00"}], show: true});
assert.equal(visible, true);
assert.equal(byId("dropPill").hidden, false);
assert.equal(listRenders, 2);
drop.refreshI18n();
assert.equal(listRenders, 3);

// Unchanged shared/received/notes snapshots skip rebuilds, while changed shared releases old thumbs.
const sharedNode = byId("dropSharedList");
let children = [];
let releasedSrc = false;
sharedNode.replaceChildren = (...nodes) => {
  listRenders++;
  children = nodes;
};
sharedNode.querySelectorAll = () => [{removeAttribute(attr) { if (attr === "src") releasedSrc = true; }}];
drop.receive({...snapshot, shared: [{id: "a", name: "a.pdf", size_bytes: 100, added_at: "12:00", has_preview: true}]});
assert.equal(listRenders, 4);
assert.equal(releasedSrc, true);
assert.equal(children.length, 1);
drop.receive({...snapshot, shared: [{id: "a", name: "a.pdf", size_bytes: 100, added_at: "12:00", has_preview: true}]});
assert.equal(listRenders, 4);
drop.receive({...snapshot, shared: [{id: "b", name: "b.pdf", size_bytes: 200, added_at: "12:01", has_preview: true}]});
assert.equal(listRenders, 5);
