// Exercise the actual Studio handlers with a minimal, reduced-motion DOM.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

class Element {
  constructor() {
    this.nodes = new Map();
    this.dataset = {};
    this.style = {};
    this.classList = {toggle() {}};
  }
  querySelector(key) {
    if (!this.nodes.has(key)) this.nodes.set(key, new Element());
    return this.nodes.get(key);
  }
  showModal() { this.open = true; }
  close() { this.open = false; this.onclose(); }
  removeAttribute(key) { delete this[key]; }
  querySelectorAll() { return []; }
  insertBefore() {}
  replaceChildren() {}
  remove() {}
  getBoundingClientRect() { return {top: 0, left: 0, width: 100, height: 100}; }
  setAttribute() {}
}

const root = new Element();
const el = key => root.querySelector(key);
const builtCards = [];
el("pageTemplate").content = {firstElementChild: {cloneNode() {
  const card = new Element();
  builtCards.push(card);
  return card;
}}};
const context = vm.createContext({
  document: {getElementById: el, querySelectorAll: () => []},
  I18N: {t: key => key, getLang: () => "en"},
  matchMedia: () => ({matches: true}),
});
vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/web/studio.js"), "utf8"), context);
const range = (text, count) => Array.from(context.parseStudioRange(text, count)).sort((a, b) => a - b);
assert.deepEqual(range("4-2; 2, 6 8-10000000000", 9), [1, 2, 3, 5, 7, 8]);
assert.deepEqual(range("abc 999 0", 9), []);

let layout;
const released = [];
const requests = [];
const studio = context.createStudio((event, data) => {
  if (event.startsWith("pdf_preview")) requests.push([event, data]);
  if (event === "pdf_release") released.push(...data.ids);
  if (event === "pdf_sync") layout = Array.from(data.pages, p => ({...p}));
}, () => {});
const append = (...ids) => studio.receive("append", ids.map(id => ({id, label: id})));
append("A", "B", "C");
el("selectOdd").onclick();
el("reversePages").onclick();
assert.deepEqual(layout.map(p => p.id), ["C", "B", "A"]);
el("rotateSelectedRight").onclick();
assert.deepEqual(layout.map(p => p.rotation), [90, 0, 90]);
el("deleteSelected").onclick();
assert.deepEqual(layout.map(p => p.id), ["B"]);
assert.equal(studio.hasSelection(), false);
studio.deleteSelected();
assert.deepEqual(layout.map(p => p.id), ["B"]);
el("selectAll").onclick();
assert.equal(studio.hasSelection(), true);
studio.deleteSelected();
assert.deepEqual(layout, []);
studio.undo();
assert.deepEqual(layout.map(p => p.id), ["B"]);
el("clearPages").onclick();
assert.deepEqual(layout, []);
studio.undo();
assert.deepEqual(layout.map(p => p.id), ["B"]);
studio.redo();
assert.deepEqual(layout, []);
assert.deepEqual(released, []);
append("D");
studio.undo();
assert.deepEqual(released, []);
append("E"); // Replacing the redo branch releases D.
assert.deepEqual(released, ["D"]);
append("E"); // Both entries refer to one native source.
for (let i = 0; i < 31; i++) el("reversePages").onclick();
assert.deepEqual([...released].sort(), ["A", "B", "C", "D"]);
for (let i = 0; i < 30; i++) studio.undo();
assert.equal(el("undoPages").disabled, true);
assert.equal(el("redoPages").disabled, false);

append("portrait", "landscape");
builtCards.at(-2).querySelector(".paper").ondblclick({target: {closest: () => null}});
const first = requests.at(-1)[1];
assert.equal(first.id, "portrait");
el("previewNext").onclick();
const next = requests.at(-1)[1];
assert.equal(next.id, "landscape");
assert.ok(next.token > first.token);
studio.receive("preview", {...first, url: "stale"});
assert.notEqual(el("previewImage").src, "stale");
studio.receive("preview", {...next, url: "high-res"});
assert.equal(el("previewImage").src, "high-res");
el("previewRight").onclick();
el("previewSelect").onclick();
assert.equal(layout.at(-1).rotation, 90);
assert.equal(layout.at(-1).selected, true);
assert.equal(requests.at(-1)[1], next);
el("previewDelete").onclick();
assert.equal(requests.at(-1)[1].id, "portrait");
el("previewClose").onclick();
assert.equal(requests.at(-1)[0], "pdf_preview_close");
assert.equal(el("previewImage").src, undefined);
studio.undo();
assert.equal(layout.at(-1).id, "landscape");
studio.undo();
assert.equal(layout.at(-1).rotation, 0);

// Opening preview then undoing or resetting closes the lightbox and releases images.
builtCards.at(-1).querySelector(".paper").ondblclick({target: {closest: () => null}});
assert.equal(el("studioLightbox").open, true);
const staleOnUndo = requests.at(-1)[1];
studio.undo();
assert.equal(el("studioLightbox").open, false);
assert.equal(el("previewImage").src, undefined);
studio.receive("preview", {...staleOnUndo, url: "stale-after-undo"});
assert.equal(el("previewImage").src, undefined);

studio.redo();
const lastCardImg = builtCards.at(-1).querySelector("img");
assert.equal(lastCardImg.src, undefined); // Cleared card released src on undo/render rebuild.
append("F");
const cardF = builtCards.at(-1);
assert.equal(cardF.querySelector("img").src, undefined); // No thumb_data_url when omitted, set explicitly to verify release:
cardF.querySelector("img").src = "niri-thumb://f.jpg";
cardF.querySelector(".paper").ondblclick({target: {closest: () => null}});
const reqF = requests.at(-1)[1];
el("clearPages").onclick();
assert.equal(el("studioLightbox").open, false);
assert.equal(el("previewImage").src, undefined);
assert.equal(cardF.querySelector("img").src, undefined);
studio.receive("preview", {...reqF, url: "late-preview"});
assert.equal(el("previewImage").src, undefined);

// A fresh WebView must be able to reach a deleted page after suspension.
el("pdfPassword").value = "synthetic";
assert.equal(studio.suspend(), null);
el("pdfPassword").value = "";
const saved = JSON.parse(JSON.stringify(studio.suspend()));
const revived = context.createStudio((event, data) => {
  if (event === "pdf_sync") layout = Array.from(data.pages, p => ({...p}));
}, () => {});
revived.restore(saved, []);
revived.undo();
assert.equal(layout.at(-1).id, "F");
revived.redo();
assert.deepEqual(layout, []);
