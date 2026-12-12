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
vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/web/drop.js"), "utf8"), context);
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
assert.equal(byId("dropTransferBar").style.width, undefined);
assert.equal(listRenders, 0);

visible = true;
drop.flush();
assert.equal(byId("dropRecvCount").textContent, "0");
assert.equal(byId("dropTransferName").textContent, "vi:dropReceiving:example.pdf");
assert.equal(byId("dropTransferBar").style.width, "50%");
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
