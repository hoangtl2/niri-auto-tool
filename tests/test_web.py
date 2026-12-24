"""Offline tests for local launcher selection and WebKit messages."""

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import Mock, call, patch

from core import vesktop_cdp as cdp
from core.config import AppConfig, load_config, save_config
from ui.bridge import edit, form_state, script


class WebTranslationKeys(HTMLParser):
    def __init__(self):
        super().__init__()
        self.keys = set()

    def handle_starttag(self, tag, attrs):
        self.keys.update(value for attr, value in attrs
                         if attr.startswith("data-i18n") and value)


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.target = cdp.CdpTarget("1", "#chung", "local", "ws://localhost")
        self.discover = self.enterContext(patch.object(cdp, "discover_vesktop_target"))
        self.which = self.enterContext(patch.object(cdp.shutil, "which", return_value="installed"))
        self.run = self.enterContext(patch.object(cdp.subprocess, "run"))
        self.launch = self.enterContext(patch.object(cdp.subprocess, "Popen"))
        self.sleep = self.enterContext(patch.object(cdp.time, "sleep"))
        self.run.return_value = Mock(returncode=0, stdout="")

    def test_reuse(self):
        self.discover.return_value = self.target
        self.assertIs(cdp.restart_vesktop_with_cdp(), self.target)
        self.run.assert_not_called()
        self.launch.assert_not_called()

    def test_flatpak_wait_and_retry(self):
        self.discover.side_effect = [cdp.CdpError(), cdp.CdpError(), self.target]
        self.run.side_effect = [Mock(returncode=0), Mock(), Mock(stdout="dev.vencord.Vesktop"), Mock(stdout="")]
        self.assertIs(cdp.restart_vesktop_with_cdp(9555), self.target)
        self.assertEqual(self.run.call_args_list[1].args[0], ("flatpak", "kill", "dev.vencord.Vesktop"))
        self.assertEqual(self.launch.call_args.args[0], [
            "flatpak", "run", "dev.vencord.Vesktop", "--remote-debugging-port=9555"])
        self.assertTrue(self.launch.call_args.kwargs["start_new_session"])
        self.assertEqual(self.sleep.call_args_list, [call(.1), call(.5)])

    def test_native_if_flatpak_app_missing(self):
        self.run.return_value.returncode = 1
        self.discover.side_effect = [cdp.CdpError(), self.target]
        cdp.restart_vesktop_with_cdp()
        commands = [c.args[0] for c in self.run.call_args_list]
        self.assertIn(("pkill", "-x", "vesktop.bin"), commands)
        self.assertIn(("pkill", "-x", "vesktop"), commands)
        self.assertEqual(self.launch.call_args.args[0], ["vesktop", "--remote-debugging-port=9222"])

    def test_timeout(self):
        self.discover.side_effect = cdp.CdpError()
        with self.assertRaisesRegex(cdp.CdpError, "9222"):
            cdp.restart_vesktop_with_cdp(wait_timeout=0)

    def test_missing_install(self):
        self.which.return_value = None
        self.discover.side_effect = cdp.CdpError()
        with self.assertRaisesRegex(cdp.CdpError, "Không tìm thấy"):
            cdp.restart_vesktop_with_cdp()
        self.launch.assert_not_called()


class BridgeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_log_filter_debounces_and_skips_unchanged_renders(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        app = (web / "app.js").read_text()
        state = app[app.index("let historyItems"):app.index("let driveRecentDirty")]
        logs = app[app.index("function logs()"):app.index("function setWindowActive")]
        receive_logs = app[app.index('  if (event === "history")'):app.index('  if ((event === "unread"')]
        code = """
const assert = require("node:assert/strict");
let current = "log", lang = "en", writes = 0, filters = 0, displayed;
const I18N = {getLang: () => lang, t: key => lang + ":" + key};
const elements = {"#filter": {value: ""}, "#clear": {}, "#lines": {
  set textContent(value) { displayed = value; writes++; },
}};
const $ = id => elements[id];
const sent = [];
const send = action => sent.push(action);
const timers = new Map();
let nextTimer = 0;
const setTimeout = (callback, delay) => {
  assert.equal(delay, 120);
  timers.set(++nextTimer, callback);
  return nextTimer;
};
const clearTimeout = id => timers.delete(id);
const flushTimer = () => {
  assert.equal(timers.size, 1);
  const [id, callback] = timers.entries().next().value;
  timers.delete(id);
  callback();
};
const originalFilter = Array.prototype.filter;
Array.prototype.filter = function (...args) {
  filters++;
  return originalFilter.apply(this, args);
};
""" + state + logs + "\nfunction receive(event, data) {\n" + receive_logs + """}
const original = ["12:00", "Alpha", false];
receive("history", [original]);
assert.equal(displayed, "12:00  Alpha");
for (const value of ["a", "al", "alpha"]) {
  $("#filter").value = value;
  $("#filter").oninput();
}
receive("log", ["12:01", "Beta", false]);
assert.equal(writes, 1);
assert.equal(filters, 1);
flushTimer();
assert.equal(displayed, "12:00  Alpha");
assert.equal(writes, 2);
assert.equal(filters, 2);

current = "chat";
logs();
current = "log";
logs();
receive("history", [original.slice(), ["12:01", "Beta", false]]);
$("#filter").value = "ALPHA";
$("#filter").oninput();
flushTimer();
assert.equal(writes, 2);
assert.equal(filters, 2);

receive("history", [original, ["12:01", "Alphabet", false]]);
assert.equal(displayed, "12:01  Alphabet\\n12:00  Alpha");
assert.equal(writes, 3);
$("#filter").value = "unmatched";
$("#filter").oninput();
$("#clear").onclick();
assert.equal(timers.size, 0);
assert.equal(historyItems.length, 0);
assert.equal(displayed, "en:noLogs");
assert.deepEqual(sent, ["clear"]);
receive("history", []);
assert.equal(writes, 4);
lang = "vi";
logs();
assert.equal(displayed, "vi:noLogs");
assert.equal(writes, 5);
"""
        subprocess.run(["node", "-"], input=code, text=True, check=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_palette_search(self):
        subprocess.run(["node", Path(__file__).with_name("palette_check.js")], check=True)

    def test_html_translation_keys_exist_in_both_languages(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        parser = WebTranslationKeys()
        parser.feed((web / "index.html").read_text(encoding="utf-8"))
        source = (web / "i18n.js").read_text(encoding="utf-8")
        for path in web.glob("*.js"):
            if path.name == "i18n.js":
                continue
            js = path.read_text(encoding="utf-8")
            parser.keys.update(key for _, key in re.findall(
                r"""\bdata-i18n[\w-]*\s*=\s*(["'])([\w.-]+)\1""", js,
            ))
            parser.keys.update(key for _, key in re.findall(
                r"""\bI18N\.t\(\s*(["'])([\w.-]+)\1\s*[,)]""", js,
            ))
        # app.js also builds data-i18n attributes and a status label from expressions.
        parser.keys.update({
            "autoChatTitle", "autoClickTitle", "sentUnit", "clicksUnit",
            "clickIntervalMs", "clickJitterMs", "clickDelaySec", "clickMaxClicks",
            "autoStopMin", "stateWindowPaused",
        })
        # Native tool snapshots and notices send translation keys.
        for tool in ("media", "ocr"):
            native = (web.parent / f"{tool}.py").read_text(encoding="utf-8")
            parser.keys.update(re.findall(rf'"({tool}[A-Z]\w+)"', native))
        parser.keys.update({
            "cmdGoOcr", "cmdOcrSnip", "cmdOcrClipboard", "ocrPreviewUnavailable",
            "ocrLangBoth", "ocrLangVi", "ocrLangEn",
        })
        self.assertTrue(parser.keys)
        dictionaries = {}
        for locale in ("vi", "en"):
            table = re.search(rf"^    {locale}: {{\n(.*?)^    }},$", source, re.M | re.S)
            self.assertIsNotNone(table, locale)
            dictionaries[locale] = set(re.findall(r'^      (\w+): "', table[1], re.M))
        vi_keys, en_keys = dictionaries["vi"], dictionaries["en"]
        self.assertSetEqual(vi_keys, en_keys)
        for locale, translated in dictionaries.items():
            with self.subTest(locale=locale):
                self.assertSetEqual(parser.keys - translated, set())

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_studio_selection_and_history(self):
        subprocess.run(["node", Path(__file__).with_name("studio_history.js")], check=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_drop_defers_hidden_updates(self):
        subprocess.run(["node", Path(__file__).with_name("drop_rendering.js")], check=True)

    def test_media_dock_and_shortcut_wiring(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        html = (web / "index.html").read_text()
        app = (web / "app.js").read_text()
        self.assertRegex(html, r'<button data-view="media"[^>]*aria-keyshortcuts="Control\+6"')
        self.assertIn('<article id="media" class="view" hidden>', html)
        self.assertIn('data-i18n="scMedia"', html)
        self.assertLess(html.index('src="media.js"'), html.index('src="app.js"'))
        self.assertIn('key === "6") navigate("media")', app)
        self.assertIn('() => current === "media"', app)
        self.assertIn('view === "media") mediaStudio.flush()', app)
        self.assertIn('actions("cmdPickMedia", () => mediaStudio.open("mediaAdd"))', app)
        self.assertIn('actions("cmdRunMedia", () => mediaStudio.open("mediaRun"))', app)

    def test_ocr_dock_and_shortcut_wiring(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        html = (web / "index.html").read_text()
        app = (web / "app.js").read_text()
        dock = re.search(r'<nav class="glass-dock".*?</nav>', html, re.S)[0]
        self.assertEqual(len(re.findall(r"<button data-view=", dock)), 11)
        self.assertIn('data-view="workflow"', dock)
        self.assertIn('key === "0") navigate("workflow")', app)
        self.assertRegex(dock, r'<button data-view="ocr"[^>]*aria-keyshortcuts="Control\+7"')
        self.assertIn('data-icon="ocr"', dock)
        self.assertRegex(html, r'<button id="helpTrigger"[^>]*data-view="help"')
        self.assertIn('<article id="ocr" class="view" hidden>', html)
        self.assertIn('data-i18n="scOcr"', html)
        self.assertLess(html.index('src="ocr.js"'), html.index('src="app.js"'))
        self.assertIn('key === "7") navigate("ocr")', app)
        self.assertIn('current === "ocr") $(`#ocr${$("#ocrCancel").disabled ? "Snip" : "Cancel"}`).click()', app)
        self.assertIn('() => current === "ocr"', app)
        self.assertIn('view === "ocr") screenOcr.flush()', app)
        self.assertIn('actions("cmdOcrSnip", () => screenOcr.open("ocrSnip"))', app)
        self.assertIn('actions("cmdOcrClipboard", () => screenOcr.open("ocrClipboard"))', app)

    def test_vault_dock_and_shortcut_wiring(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        html = (web / "index.html").read_text()
        app = (web / "app.js").read_text()
        dock = re.search(r'<nav class="glass-dock".*?</nav>', html, re.S)[0]
        self.assertRegex(dock, r'<button data-view="vault"[^>]*aria-keyshortcuts="Control\+8"')
        self.assertIn('data-icon="vault"', dock)
        self.assertIn('<article id="vault" class="view" hidden>', html)
        self.assertIn('data-i18n="scVault"', html)
        self.assertLess(html.index('src="vault.js"'), html.index('src="app.js"'))
        self.assertIn('key === "8") navigate("vault")', app)
        self.assertIn('current === "vault") $("#vaultCapture").click()', app)
        self.assertIn('() => current === "vault"', app)
        self.assertIn('view === "vault") clipboardVault.flush()', app)
        self.assertIn('actions("cmdVaultCapture", () => clipboardVault.open("vaultCapture"))', app)

    def test_niri_dock_and_shortcut_wiring(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        html = (web / "index.html").read_text()
        app = (web / "app.js").read_text()
        dock = re.search(r'<nav class="glass-dock".*?</nav>', html, re.S)[0]
        self.assertRegex(dock, r'<button data-view="niri"[^>]*aria-keyshortcuts="Control\+9"')
        self.assertIn('data-icon="niri"', dock)
        self.assertIn('<article id="niri" class="view" hidden>', html)
        self.assertIn('data-i18n="scNiriHub"', html)
        self.assertLess(html.index('src="niri_hub.js"'), html.index('src="app.js"'))
        self.assertIn('key === "9") navigate("niri")', app)
        self.assertIn('current === "niri") $("#niriRefresh").click()', app)
        self.assertIn('() => current === "niri"', app)
        self.assertIn('view === "niri") niriHub.flush()', app)
        self.assertIn('actions("cmdNiriRefresh", () => niriHub.open("niriRefresh"))', app)
        self.assertIn('actions("cmdNiriOverview", () => send("niri_action", {name: "toggle-overview"}))', app)

    def test_keyboard_workflows_wiring(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        html = (web / "index.html").read_text()
        app = (web / "app.js").read_text()
        studio = (web / "studio.js").read_text()
        for key in ("scQuickSearch", "scStudioSelect", "scStudioDelete"):
            self.assertIn(f'data-i18n="{key}"', html)
        self.assertIn("deleteSelected:", studio)
        self.assertIn("hasSelection:", studio)
        self.assertIn("const SEARCH_INPUTS =", app)
        self.assertIn('["vaultSearch", "niriSearch", "filter"]', app)
        self.assertIn("pdfStudio.hasSelection()", app)
        self.assertIn('key === "a"', app)
        self.assertIn('e.target.id === "dropTextInput"', app)
        self.assertIn('e.target.id === "vaultSnippetBody"', app)
        for cmd in ("cmdOcrFullscreen", "cmdNiriCenterCol", "cmdNiriMaxCol"):
            self.assertIn(cmd, app)
        ocr = (web / "ocr.js").read_text()
        self.assertIn("const setText =", app)
        self.assertIn("const setClass =", app)
        self.assertIn("let lastGuardKey = null", app)
        self.assertIn("if (lastDriveLocked !== downloading)", app)
        self.assertIn("const heroEls = new Map();", app)
        self.assertIn("if (dirEl.value !== config.save_dir)", ocr)
        for ph in ("vaultSearchPh", "niriSearchPh", "filterPh"):
            self.assertIn(f'data-i18n-aria="{ph}"', html)
        self.assertIn('<output role="status" aria-live="polite" hidden></output>', html)
        self.assertIn("const CMD_ALIASES =", app)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_niri_defers_render_filters_and_sends_actions(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        code = (web / "palette.js").read_text() + "\n" + (web / "niri_hub.js").read_text() + """
const assert = require("node:assert/strict");
const elements = new Map();
function element() {
  return {
    value: "", dataset: {}, style: {}, className: "", children: [], options: [],
    classList: {toggle() {}}, setAttribute() {},
    reportValidity: () => true, focus() {},
    append(...children) { this.children = this.children.concat(children); },
    replaceChildren(...children) { this.children = this.options = children; },
    click() { if (!this.disabled) this.onclick(); },
  };
}
const overviewBtn = element();
overviewBtn.dataset.niriAction = "toggle-overview";
global.document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  },
  createElement: element,
  querySelectorAll: selector => selector.includes("niri-action") ? [overviewBtn] : [],
};
global.I18N = {getLang: () => "en", t: (key, vars) => key + (vars ? JSON.stringify(vars) : "")};
const get = document.getElementById;
let visible = false;
const sent = [];
const hub = createNiriHub((...args) => sent.push(args), view => {
  assert.equal(view, "niri");
  visible = true;
  hub.flush();
}, () => visible);
const snap = {
  available: true, refreshing: false, error: "",
  workspaces: [
    {id: 1, idx: 1, name: "code", output: "eDP-1", is_focused: true, window_count: 1},
    {id: 2, idx: 2, name: "web", output: "eDP-1", is_focused: false, window_count: 1},
  ],
  windows: [
    {id: 11, title: "Niri Tiếng Việt", app_id: "code", workspace_idx: 1, workspace_name: "code", is_focused: true, is_floating: false},
    {id: 12, title: "Browser", app_id: "firefox", workspace_idx: 2, workspace_name: "web", is_focused: false, is_floating: true},
  ],
  macros: [{id: "m1", name: "Dev Code", workspace: "code", app_id: "code", command: ""}],
};
hub.receive(snap);
assert.equal(elements.has("niriStatus"), false);
hub.open("niriRefresh");
assert.deepEqual(sent.pop(), ["niri_refresh"]);
assert.equal(get("niriWorkspaces").children.length, 2);
assert.equal(get("niriWindowsList").children.length, 2);
get("niriSearch").value = "tieng viet";
get("niriSearch").oninput();
assert.equal(get("niriWindowsList").children.length, 1);
overviewBtn.click();
assert.deepEqual(sent.pop(), ["niri_action", {name: "toggle-overview"}]);
get("niriMacroName").value = "Shell";
get("niriMacroCmd").value = "foot";
get("niriMacroSave").click();
assert.deepEqual(sent.pop(), ["niri_save_macro", {id: undefined, name: "Shell", workspace: "", app_id: "", command: "foot"}]);
get("niriWsName").value = "dev";
get("niriWsName").onkeydown({key: "Enter", preventDefault() {}});
assert.deepEqual(sent.pop(), ["niri_set_workspace_name", {name: "dev"}]);
let statusWrites = 0;
let statusText = get("niriStatus").textContent;
Object.defineProperty(get("niriStatus"), "textContent", {
  get() { return statusText; },
  set(v) { statusWrites++; statusText = v; },
});
hub.receive({...snap});
assert.equal(statusWrites, 0);
"""
        subprocess.run(["node", "-"], input=code, text=True, check=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_vault_defers_render_filters_and_sends_actions(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        code = (web / "palette.js").read_text() + "\n" + (web / "vault.js").read_text() + """
const assert = require("node:assert/strict");
const elements = new Map();
function element() {
  return {
    value: "", dataset: {}, style: {}, className: "", children: [],
    classList: {toggle() {}}, setAttribute() {},
    reportValidity: () => true, focus() {},
    append(...children) { this.children = this.children.concat(children); },
    replaceChildren(...children) { this.children = children; },
    click() { if (!this.disabled) this.onclick(); },
  };
}
const watchToggle = element();
watchToggle.type = "checkbox";
watchToggle.dataset.vaultSetting = "watch_clipboard";
const pinChip = element();
pinChip.dataset.vaultFilter = "pinned";
global.document = {
  activeElement: null,
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  },
  createElement: element,
  querySelectorAll: selector => selector.includes("setting") ? [watchToggle] : [pinChip],
};
global.I18N = {getLang: () => "en", t: (key, vars) => key + (vars ? JSON.stringify(vars) : "")};
const get = document.getElementById;
let visible = false;
const sent = [];
const vault = createClipboardVault((...args) => sent.push(args), view => {
  assert.equal(view, "vault");
  visible = true;
  vault.flush();
}, () => visible);
const snap = {
  history: [
    {id: "c1", text: "Đặng Tiếng Việt", pinned: true, source: "ocr", chars: 15, updated_at: "2026-12-11 08:00:00"},
    {id: "c2", text: "Plain clip", pinned: false, source: "clipboard", chars: 10, updated_at: "2026-12-11 08:01:00"},
  ],
  snippets: [{id: "s1", title: "Chào buổi sáng", tag: "work", body: "Hi {date}"}],
  total_history: 2, pinned_count: 1, total_snippets: 1,
  settings: {watch_clipboard: false, max_items: 80, ignore_sensitive: true},
  watching: false, error: "",
};
vault.receive(snap);
assert.equal(elements.has("vaultStatus"), false);
vault.open("vaultCapture");
assert.deepEqual(sent.pop(), ["vault_capture"]);
assert.equal(get("vaultHistoryList").children.length, 2);
get("vaultSearch").value = "dang";
get("vaultSearch").oninput();
assert.equal(get("vaultHistoryList").children.length, 1);
pinChip.click();
assert.equal(get("vaultSnippetsPanel").hidden, true);
get("vaultSnippetTitle").value = "Standup";
get("vaultSnippetBody").value = "Done {date}";
get("vaultSnippetSave").click();
assert.deepEqual(sent.pop(), ["vault_save_snippet", {id: undefined, title: "Standup", tag: "", body: "Done {date}"}]);
watchToggle.checked = true;
watchToggle.onchange();
assert.deepEqual(sent.pop(), ["edit", {section: "vault", key: "watch_clipboard", value: true}]);
let vaultStatusWrites = 0;
let vaultStatusText = get("vaultStatus").textContent;
Object.defineProperty(get("vaultStatus"), "textContent", {
  get() { return vaultStatusText; },
  set(v) { vaultStatusWrites++; vaultStatusText = v; },
});
vault.receive({...snap});
assert.equal(vaultStatusWrites, 0);
"""
        subprocess.run(["node", "-"], input=code, text=True, check=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_dock_scroll_fades_follow_overflow(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        app = (web / "app.js").read_text()
        dock_code = app[app.index('const dock = $(".glass-dock")'):app.index("function navigate(")]
        code = """
const assert = require("node:assert/strict");
const frames = [], attributes = new Set(), dockEvents = {}, windowEvents = {};
let active = null;
const classes = new Set();
const dockElement = {
  scrollWidth: 240, clientWidth: 100, scrollLeft: 0,
  classList: {
    add(name) { classes.add(name); },
    contains(name) { return classes.has(name); },
    remove(name) { classes.delete(name); },
  },
  querySelector: () => active,
  scrollTo({left}) { this.scrollLeft = left; },
  toggleAttribute(name, enabled) {
    if (enabled) attributes.add(name);
    else attributes.delete(name);
  },
  addEventListener(name, callback, options) { dockEvents[name] = {callback, options}; },
};
const indicator = {style: {}, classList: {toggle() {}}};
const $ = selector => selector === ".glass-dock" ? dockElement : indicator;
const window = {
  matchMedia: () => ({matches: false}),
  addEventListener(name, callback) { windowEvents[name] = callback; },
};
const document = {body: {classList: {contains: () => false}}};
const getComputedStyle = () => ({paddingInlineStart: "4px"});
const requestAnimationFrame = callback => frames.push(callback);
""" + dock_code + """
function checkFades(...expected) {
  assert.equal(frames.length, 1);
  frames.shift()();
  assert.deepEqual(attributes, new Set(expected));
}

const scroll = dockEvents.scroll;
assert.deepEqual(scroll.options, {passive: true});
windowEvents.resize();
scroll.callback();
checkFades("data-fade-right");

dockElement.scrollLeft = 70;
scroll.callback();
scroll.callback();
checkFades("data-fade-left", "data-fade-right");

dockElement.scrollLeft = 139.75;
scroll.callback();
checkFades("data-fade-left");

// Switching to an offscreen tab updates the fade even before a scroll event.
active = {offsetLeft: 4, offsetWidth: 40};
dock.classList.add("has-indicator");
updateDockIndicator();
assert.equal(dock.scrollLeft, 0);
checkFades("data-fade-right");

active = null;
dockElement.clientWidth = 240;
windowEvents.resize();
checkFades();
"""
        subprocess.run(["node", "-"], input=code, text=True, check=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_pagehide_and_blur_cleanup_timers_and_dock_raf(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        app = (web / "app.js").read_text()
        dock_sched = app[app.index("let dockUpdatePending"):app.index("function navigate(")]
        lifecycle = app[app.index("function setWindowActive"):app.index("window.receive =")]
        code = """
const assert = require("node:assert/strict");
const clearedTimeouts = [], canceledFrames = [], windowEvents = {};
let rafSeq = 0, blurred = false, stopMotionCalls = 0, disconnected = false, indicatorCalls = 0;
const dock = {addEventListener() {}};
function updateDockIndicator() { indicatorCalls++; }
function updateDockScrollFade() {}
class ResizeObserver {
  constructor(cb) { this.cb = cb; }
  observe() {}
  disconnect() { disconnected = true; }
}
const document = {
  hidden: false,
  hasFocus: () => true,
  addEventListener() {},
  body: {classList: {
    contains() { return blurred; },
    toggle(name, force) { blurred = Boolean(force); return blurred; },
  }},
};
const window = {addEventListener(name, cb) { windowEvents[name] = cb; }};
const requestAnimationFrame = () => ++rafSeq;
const cancelAnimationFrame = id => canceledFrames.push(id);
const clearTimeout = id => clearedTimeouts.push(id);
const pdfStudio = {stopMotion() { stopMotionCalls++; }};
const clearedIntervals = [];
const clearInterval = id => clearedIntervals.push(id);
let toast = 71, logFilterTimer = 72, jobsTimer = 73;
""" + dock_sched + "\n" + lifecycle + """
scheduleDockIndicatorUpdate();
assert.equal(dockUpdateRaf, 1);
windowEvents.blur();
assert.deepEqual(canceledFrames, [1]);
assert.equal(dockUpdateRaf, 0);
assert.equal(stopMotionCalls, 1);

windowEvents.blur();
assert.equal(stopMotionCalls, 1);

windowEvents.focus();
assert.equal(dockUpdateRaf, 2);
assert.equal(stopMotionCalls, 1);

windowEvents.pagehide();
assert.deepEqual(clearedIntervals, [73]);
assert.equal(jobsTimer, 0);
assert.deepEqual(clearedTimeouts, [71, 72]);
assert.deepEqual(canceledFrames, [1, 2]);
assert.equal(dockUpdateRaf, 0);
assert.equal(logFilterTimer, null);
assert.equal(disconnected, true);
assert.equal(stopMotionCalls, 2);
"""
        subprocess.run(["node", "-"], input=code, text=True, check=True)

    def test_dock_mask_and_motion_guards(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        css = (web / "style.css").read_text()
        clean_css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)

        def rule(selectors, source=clean_css):
            pattern = r"\s*,\s*".join(re.escape(selector) for selector in selectors)
            match = re.search(rf"(?:^|[{{}}])\s*{pattern}\s*{{([^{{}}]*)}}", source)
            self.assertIsNotNone(match, selectors)
            return match[1]

        mask = rule((".glass-dock[data-fade-left]", ".glass-dock[data-fade-right]"))
        self.assertIn("-webkit-mask-image: var(--dock-mask);", mask)
        self.assertIn("\n  mask-image: var(--dock-mask);", mask)
        self.assertIn("animation: dialogIn", rule(("dialog[open]",)))
        progress = rule(("#mediaProgress > div", ".track > div"))
        self.assertIn("transition: width 0.18s cubic-bezier(.22,1,.36,1);", progress)
        live = rule((".drop-hero:has(#dropTransfer:not([hidden]))",))
        self.assertIn("backdrop-filter: none;", live)
        self.assertIn("-webkit-backdrop-filter: none;", live)
        self.assertIn("transition: none;", rule(("#dropTransferBar",)))
        self.assertIn("transition:", rule((".dropzone",)))
        self.assertIn("transform 0.12s ease", rule(("button", "select")))
        self.assertIn("--dock-shadow:", rule((":root",)))
        self.assertIn("--dock-shadow:", rule(('body[data-theme="4"]',)))
        self.assertIn("var(--dock-shadow)", rule((".glass-dock",)))
        self.assertIn("will-change: transform;", rule((".dock-indicator",)))
        self.assertIn("contain: layout style;", rule((".glass-panel",)))
        self.assertIn("transition:", rule((".cmd-option",)))
        self.assertIn("transition:", rule((".pill",)))
        for selector in (".drop-url-bar", ".drop-pin-row", ".ocr-preview"):
            self.assertIn("box-shadow: inset 0 1px 0 var(--specular);", rule((selector,)))
        self.assertIn("--indicator-shadow:", rule((":root",)))
        self.assertIn("--indicator-shadow:", rule(('body[data-theme="4"]',)))
        self.assertIn("var(--indicator-shadow)", rule((".dock-indicator",)))
        self.assertIn(".vault-composer-row, .niri-macro-row, .ocr-options { grid-template-columns: 1fr; }", css)
        self.assertIn("rgba(24, 35, 28,", rule(('body[data-theme="4"] dialog::backdrop',)))
        self.assertIn("var(--specular)", rule(("dialog", "output")))
        toast_rule = rule(("output",))
        self.assertIn("backdrop-filter: blur(16px);", toast_rule)
        toast_disabled = rule(("body.solid output", "body.window-blurred output"))
        self.assertIn("backdrop-filter: none;", toast_disabled)
        self.assertIn("border: 1px solid var(--border);", rule((".preview-stage",)))
        self.assertIn("transition:", rule((".preview-chip",)))
        dropzone_rule = rule((".media-dropzone",))
        self.assertIn("box-shadow: inset 0 1px 0 var(--specular);", dropzone_rule)
        self.assertIn("transition:", dropzone_rule)
        self.assertIn("box-shadow: inset 0 1px 0 var(--specular);", rule(("#ocrHistory button",)))
        self.assertIn("background: var(--tint);", rule(('#ocrHistory button[aria-pressed="true"]',)))
        self.assertIn("border-radius: 6px;", rule(("#ocrHistory img",)))
        self.assertIn("transition:", rule((".sheetTools button",)))
        for selector in (".ruleName", ".token-row button", ".preview", ".glass-dock button",
                         ".glass-pill", "#profiles button", ".icon-btn"):
            self.assertIn("transition:", rule((selector,)))
        self.assertIn("box-shadow: inset 0 1px 0 var(--specular);", rule((".drop-thumb",)))
        self.assertIn("box-shadow: inset 0 1px 0 var(--specular);", rule((".section-bar button",)))
        self.assertIn("transition:", rule(("input", "textarea")))
        disabled_inputs = rule(("input:disabled", "textarea:disabled", "select:disabled"))
        self.assertIn("opacity: 0.5;", disabled_inputs)
        self.assertIn("cursor: default;", disabled_inputs)
        self.assertIn("background:", rule(("button:hover:not(:disabled)", "select:hover:not(:disabled)")))
        self.assertIn("border-color:", rule(("input[type=checkbox]:not(:disabled):hover",)))

        reduced_motion = css.split("@media (prefers-reduced-motion: reduce)", 1)[1]
        reduced = rule(("*", "*::before", "*::after", "*::backdrop"), reduced_motion)
        self.assertIn("animation: none !important;", reduced)
        self.assertIn("transition: none !important;", reduced)
        blurred = rule(("body.window-blurred", "body.window-blurred *",
                        "body.window-blurred *::before", "body.window-blurred *::after"))
        self.assertIn("transition-duration: 0s !important;", blurred)
        self.assertIn("animation: none !important;", rule(("body.window-blurred dialog",)))
        hover_motion = re.search(
            r"@media \(hover: hover\) and \(prefers-reduced-motion: no-preference\)\s*"
            r"{\s*body:not\(\.window-blurred\) :is\(([^)]+)\):hover[^{}]*"
            r"{\s*transform: translateY\(-1px\);\s*}\s*}", css,
        )
        self.assertIsNotNone(hover_motion)
        self.assertCountEqual(hover_motion[1].split(", "), (
            ".media-dropzone", ".dropzone", "#ocrHistory button", "button.primary",
            ".vault-item", ".niri-card", ".niri-ws-chip",
        ))

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_studio_and_stats_dom_write_guards(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        app = (web / "app.js").read_text()
        stats_code = app[app.index("let lastStatsSignature ="):app.index("function logs()")]
        code = (web / "studio.js").read_text() + "\n" + stats_code + """
const assert = require("node:assert/strict");
let lang = "en";
const I18N = {t: (key, vars) => `${lang}:${key}:${JSON.stringify(vars || {})}`, getLang: () => lang};
const elements = new Map();
function makeEl() {
  return {
    nodes: new Map(), dataset: {}, style: {},
    classList: {toggle() {}},
    querySelector(key) {
      if (!this.nodes.has(key)) this.nodes.set(key, makeEl());
      return this.nodes.get(key);
    },
    querySelectorAll() { return []; },
    insertBefore() {}, replaceChildren() {}, remove() {}, setAttribute() {}, removeAttribute() {},
    getBoundingClientRect() { return {top: 0, left: 0, width: 100, height: 100}; },
  };
}
function getEl(id) {
  if (!elements.has(id)) elements.set(id, makeEl());
  return elements.get(id);
}
const document = {
  getElementById: getEl,
  querySelectorAll: () => [],
  createElement: makeEl,
  getAnimations: () => [],
};
const matchMedia = () => ({matches: true});
getEl("pageTemplate").content = {firstElementChild: {cloneNode: makeEl}};

const studio = createStudio(() => {}, () => {});
function countWrites(el, prop) {
  let count = 0, current = el[prop];
  Object.defineProperty(el, prop, {
    get() { return current; },
    set(v) { count++; current = v; },
  });
  return () => count;
}
const pageCountWrites = countWrites(getEl("pageCount"), "textContent");
const dropHiddenWrites = countWrites(getEl("dropPages"), "hidden");
const makePdfDisabledWrites = countWrites(getEl("makePdf"), "disabled");
const unlockNameWrites = countWrites(getEl("unlockPdfName"), "textContent");

studio.refreshI18n();
assert.equal(pageCountWrites(), 0);
assert.equal(dropHiddenWrites(), 0);
assert.equal(makePdfDisabledWrites(), 0);
assert.equal(unlockNameWrites(), 0);

studio.receive("append", [{id: "p1", label: "Page 1"}]);
assert.equal(pageCountWrites(), 1);
assert.equal(dropHiddenWrites(), 1);
assert.equal(makePdfDisabledWrites(), 1);
studio.refreshI18n();
assert.equal(pageCountWrites(), 1);
assert.equal(dropHiddenWrites(), 1);
assert.equal(makePdfDisabledWrites(), 1);
assert.equal(unlockNameWrites(), 0);

const statsEl = {rebuilds: 0, replaceChildren() { this.rebuilds++; }};
const $ = selector => { assert.equal(selector, "#stats"); return statsEl; };
const model = {active: "Default", click: {interval_ms: 100}};
const countActiveRules = s => s.activeRules;
const driveStateLabel = d => d.state;
const state = {
  activeRules: 1, channel: "#general",
  chat: {count: 3}, click: {count: 9},
  gdrive: {state: "Idle"}, drop: {running: false, received: 0}, ipc: true,
};
renderStats(state);
assert.equal(statsEl.rebuilds, 1);
renderStats({...state, chat: {count: 3}});
assert.equal(statsEl.rebuilds, 1);
state.chat.count = 4;
renderStats(state);
assert.equal(statsEl.rebuilds, 2);
lang = "vi";
renderStats(state);
assert.equal(statsEl.rebuilds, 3);
"""
        subprocess.run(["node", "-"], input=code, text=True, check=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_ocr_defers_render_preserves_edits_and_sends_actions(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        ocr_source = (web / "ocr.js").read_text()
        self.assertNotIn("JSON.stringify", ocr_source)
        code = ocr_source + """
const assert = require("node:assert/strict");
const element = () => ({
  children: [], dataset: {}, textContent: "", value: "", className: "", attributes: {},
  append(...nodes) { this.children.push(...nodes); },
  replaceChildren(...nodes) { this.rebuilds = (this.rebuilds || 0) + 1; this.children = nodes; },
  querySelectorAll() {
    const imgs = [];
    const walk = node => {
      if (Object.hasOwn(node, "src")) imgs.push(node);
      for (const child of node.children || []) walk(child);
    };
    for (const child of this.children) walk(child);
    return imgs;
  },
  setAttribute(name, value) { this.attributes[name] = value; },
  removeAttribute(name) { delete this[name]; },
  click() { if (!this.disabled) this.onclick?.(); },
});
const elements = new Map();
const get = id => {
  if (!elements.has(id)) elements.set(id, element());
  return elements.get(id);
};
const language = element(), autoCopy = element();
language.dataset.ocrSetting = "lang";
autoCopy.dataset.ocrSetting = "auto_copy";
autoCopy.type = "checkbox";
global.document = {
  getElementById: get,
  querySelectorAll: () => [language, autoCopy],
  createElement: element,
};
let locale = "en";
global.I18N = {
  getLang: () => locale,
  t: (key, vars) => [locale, key, ...Object.values(vars || {})].join(":"),
};
let visible = false;
const sent = [];
const ocr = createScreenOcr((...args) => sent.push(args), view => {
  assert.equal(view, "ocr");
  visible = true;
  ocr.flush();
}, () => visible);
const result = {
  id: "a", name: "<scan>.png", preview: "niri-thumb://ocr/a.jpg",
  time: "12:10:00", chars: 8, width: 300, height: 250, text: "OCR text",
};
const snap = {
  result, history: [result], languages: ["eng", "fra"], operation: null, status: "ocrDone", error: "",
  settings: {lang: "fra", auto_copy: true, save_dir: "/Snips"},
};
ocr.receive({...snap, result: {...result, text: "stale"}});
ocr.receive(snap);
assert.equal(elements.has("ocrStatus"), false);
ocr.open("ocrSnip");
assert.deepEqual(sent.pop(), ["ocr_snip"]);
assert.equal(get("ocrText").value, "OCR text");
assert.equal(get("ocrImage").src, result.preview);
assert.equal(get("ocrDir").value, "/Snips");
assert.equal(language.value, "fra");
assert.deepEqual(language.children.map(option => option.value), ["vie+eng", "vie", "eng", "fra"]);
assert.equal(autoCopy.checked, true);
autoCopy.checked = false;
autoCopy.onchange();
assert.deepEqual(sent.pop(), ["edit", {section: "ocr", key: "auto_copy", value: false}]);

get("ocrText").value = "Edited 😀";
get("ocrText").oninput();
assert.equal(get("ocrCount").textContent, "en:ocrCounts:8:2");
get("ocrCopy").click();
assert.deepEqual(sent.pop(), ["ocr_copy", {text: "Edited 😀"}]);
get("ocrTextToDrop").click();
assert.deepEqual(sent.pop(), ["ocr_send_to_drop", {text: "Edited 😀"}]);
ocr.receive({...snap, operation: "snip", status: "ocrRecognizing"});
assert.equal(get("ocrSnip").disabled, true);
assert.equal(get("ocrReocr").disabled, true);
get("ocrCancel").click();
assert.deepEqual(sent.pop(), ["ocr_cancel"]);
assert.equal(get("ocrText").value, "Edited 😀");
const historyButton = get("ocrHistory").children[0].children[0];
assert.equal(historyButton.attributes["aria-pressed"], "true");
assert.equal(historyButton.children[1].children[0].textContent, "<scan>.png");
historyButton.click();
assert.deepEqual(sent.pop(), ["ocr_select_history", {id: "a"}]);

visible = false;
locale = "vi";
ocr.refreshI18n();
ocr.receive({...snap, result: {...result, id: "b", text: "New text"}});
assert.equal(get("ocrText").value, "Edited 😀");
assert.equal(get("ocrStatus").textContent, "en:ocrRecognizing");
visible = true;
ocr.flush();
assert.equal(get("ocrText").value, "New text");
assert.equal(get("ocrStatus").textContent, "vi:ocrDone");
for (const [id, action] of [
  ["ocrClipboard", "ocr_clipboard"], ["ocrReocr", "ocr_reocr"], ["ocrPickDir", "ocr_pick_dir"],
  ["ocrToMedia", "ocr_send_to_media"], ["ocrToStudio", "ocr_send_to_studio"],
  ["ocrSnipToDrop", "ocr_send_snip_to_drop"], ["ocrClear", "ocr_clear_history"],
]) {
  get(id).click();
  assert.deepEqual(sent.pop(), [action]);
}
for (const [status, className] of [
  ["ocrSelecting", "pill paused"], ["ocrCapturing", "pill paused"], ["ocrReading", "pill paused"],
  ["ocrRecognizing", "pill paused"], ["ocrCancelling", "pill paused"], ["ocrNoText", "pill paused"],
  ["ocrDone", "pill ok"], ["ocrFailed", "pill error"], ["ocrCancelled", "pill"], ["stateIdle", "pill"],
]) {
  ocr.receive({...snap, status});
  assert.equal(get("ocrStatus").className, className, status);
}
const rebuildsBefore = get("ocrHistory").rebuilds;
ocr.receive({...snap, status: "ocrDone"});
assert.equal(get("ocrHistory").rebuilds, rebuildsBefore);
const oldThumb = get("ocrHistory").children[0].children[0].children[0];
assert.equal(oldThumb.src, result.preview);
ocr.receive({...snap, history: [{...result, id: "b"}]});
assert.equal(get("ocrHistory").rebuilds, rebuildsBefore + 1);
assert.equal(oldThumb.src, undefined);
"""
        subprocess.run(["node", "-"], input=code, text=True, check=True)

    @unittest.skipUnless(shutil.which("node"), "Node.js unavailable")
    def test_media_defers_render_and_sends_actions(self):
        web = Path(__file__).resolve().parents[1] / "ui" / "web"
        media_source = (web / "media.js").read_text()
        self.assertNotIn("JSON.stringify", media_source)
        code = media_source + """
const assert = require("node:assert/strict");
const elements = new Map();
function element() {
  return {
    value: "", dataset: {}, style: {}, className: "", classList: {toggle() {}}, setAttribute() {},
    reportValidity: () => true, querySelectorAll: () => [], options: [],
    append(...children) { this.children = (this.children || []).concat(children); },
    replaceChildren(...children) {
      this.rebuilds = (this.rebuilds || 0) + 1;
      this.children = this.options = children;
      this.value = children[0]?.value || "";
    },
    click() { if (!this.disabled) this.onclick(); },
  };
}
const preset = element();
preset.dataset.mediaSetting = "media_preset";
const clips = element();
clips.dataset.mediaMode = "media";
global.document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  },
  createElement: element,
  querySelectorAll: selector => selector.includes("setting") ? [preset] : [clips],
};
global.I18N = {getLang: () => "en", t: (key, vars) => key + (vars?.n ?? "")};
const get = document.getElementById;
get("mediaProgress").firstElementChild = element();
let visible = false;
const sent = [];
const media = createMediaStudio((...args) => sent.push(args), view => {
  assert.equal(view, "media");
  visible = true;
  media.flush();
}, () => visible);
const snap = {
  queue: [{id: "clip", name: "<clip>.mp4", kind: "video"}],
  settings: {output_dir: "/out", media_preset: "mp4"},
  status: "mediaWorking", progress: [1, 4], operation: null, error: "",
  result: {items: [{name: "out.mp4", before_bytes: 100, after_bytes: 75, saved_pct: 25}],
           saved_pct: 25, errors: []},
};
media.receive({...snap, progress: [1, 2]});
media.receive(snap);
assert.equal(elements.has("mediaStatus"), false);
media.open("mediaAdd");
assert.deepEqual(sent.pop(), ["media_pick_files"]);
assert.equal(get("mediaDir").value, "/out");
assert.equal(get("mediaProgress").firstElementChild.style.width, "25%");
assert.equal(get("mediaSavings").textContent, "mediaSaved25");
assert.equal(get("mediaSource").options[0].textContent, "<clip>.mp4");
assert.equal(get("mediaRun").disabled, true);
clips.click();
get("mediaStart").value = "1";
get("mediaEnd").value = "2";
get("mediaMute").checked = true;
get("mediaRun").click();
assert.deepEqual(sent.pop(), ["media_run", {mode: "media", id: "clip", start: "1", end: "2", mute: true}]);
media.receive({...snap, operation: "media"});
get("mediaCancel").click();
assert.deepEqual(sent.pop(), ["media_cancel"]);
get("mediaToDrop").click();
assert.deepEqual(sent.pop(), ["media_send_to_drop"]);
get("mediaToStudio").click();
assert.deepEqual(sent.pop(), ["media_send_to_studio"]);
for (const [status, className] of [
  ["mediaWorking", "pill paused"], ["mediaPartial", "pill paused"], ["mediaCancelling", "pill paused"],
  ["mediaDone", "pill ok"], ["mediaFailed", "pill error"], ["mediaCancelled", "pill"], ["stateIdle", "pill"],
]) {
  media.receive({...snap, status});
  assert.equal(get("mediaStatus").className, className, status);
}
const queueRebuilds = get("mediaQueue").rebuilds;
media.receive({...snap, progress: [3, 4]});
assert.equal(get("mediaQueue").rebuilds, queueRebuilds);
media.receive({...snap, queue: [{...snap.queue[0], duration_s: 12}]});
assert.equal(get("mediaQueue").rebuilds, queueRebuilds + 1);
"""
        subprocess.run(["node", "-"], input=code, text=True, check=True)

    def test_serialization_and_settings(self):
        cfg = AppConfig()
        text = 'Chào "bạn"\n</script> {count} 🪷'
        edit(cfg, "chat", "messages", text)
        edit(cfg, "app", "theme", 3)
        edit(cfg, "app", "glass", False)
        edit(cfg, "app", "lang", "en")
        edit(cfg, "click", "interval_ms", 250)
        cfg.duplicate_preset("Default", "Phụ")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(cfg, path)
            state = form_state(load_config(path))
        payload = json.loads(script("form", state).removeprefix('window.receive("form", ')[:-1])
        self.assertEqual(payload["names"], ["Default", "Phụ"])
        self.assertEqual(payload["chat"]["messages"], text.splitlines())
        self.assertEqual(payload["click"]["interval_ms"], 250)
        self.assertEqual(payload["theme"], 3)
        self.assertEqual(payload["lang"], "en")
        self.assertFalse(payload["glass"])

    def test_window_lock_settings_round_trip(self):
        cfg = AppConfig()
        edit(cfg, "click", "window_lock_enabled", 1)
        edit(cfg, "click", "window_lock_app_id", "  " + "x" * 125 + "\t")
        self.assertIs(cfg.click.window_lock_enabled, True)
        self.assertEqual(cfg.click.window_lock_app_id, "x" * 120)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(cfg, path)
            loaded = load_config(path)
        self.assertEqual(form_state(loaded)["click"], form_state(cfg)["click"])
        edit(loaded, "click", "window_lock_enabled", False)
        self.assertFalse(loaded.click.window_lock_enabled)
        self.assertEqual(loaded.click.window_lock_app_id, "x" * 120)

    def test_click_modes_and_settings_round_trip(self):
        cfg = AppConfig()
        for mode in ("single", "double", "hold", "key"):
            edit(cfg, "click", "mode", mode)
            self.assertEqual(form_state(cfg)["click"]["mode"], mode)
        edit(cfg, "click", "key_name", " Control ")
        edit(cfg, "click", "hold_duration_ms", "725")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            save_config(cfg, path)
            state = form_state(load_config(path))
        self.assertEqual(state["click"], form_state(cfg)["click"])
        self.assertEqual(state["click"]["key_name"], "ctrl")
        self.assertEqual(state["click"]["hold_duration_ms"], 725)
        self.assertEqual(state["click_key_names"]["control"], "ctrl")
        self.assertEqual(state["click_key_names"]["space"], "space")

    def test_invalid_click_settings_leave_config_intact(self):
        cfg = AppConfig()
        click = form_state(cfg)["click"]
        for key, value in (("mode", "spam"), ("key_name", "ctrl+f"), ("hold_duration_ms", 19),
                           ("hold_duration_ms", 10001), ("hold_duration_ms", float("nan"))):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                edit(cfg, "click", key, value)
        self.assertEqual(form_state(cfg)["click"], click)
        for duration in (20, 10000):
            edit(cfg, "click", "hold_duration_ms", duration)
            self.assertEqual(cfg.click.hold_duration_ms, duration)

    def test_invalid_patch_rejected(self):
        cfg = AppConfig()
        for key, value in [("cdp_port", 0), ("interval_sec", float("nan")), ("cdp_host", "remote")]:
            with self.assertRaises(ValueError):
                edit(cfg, "chat", key, value)
        with self.assertRaises(ValueError):
            edit(cfg, "app", "lang", "fr")
        self.assertEqual(cfg, AppConfig())


class LowMemoryWindowTests(unittest.TestCase):
    def test_media_and_ocr_initial_snapshots_routing_and_cleanup(self):
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.closing = False
        win.studio = Mock(operation=None, sources={})
        win.studio.restore_payload.return_value = []
        win.media = Mock()
        win.ocr = Mock()
        win.vault = Mock()
        win.niri_hub = Mock()
        win.drop = Mock()
        win.drive = Mock()
        win._show_drop_on_ready = False
        win.workers = {}
        win.testing = False
        win.logs = []
        win.emit = win.refresh = win.form = win.publish = win.save = Mock()
        win.is_active = Mock(return_value=True)
        win._cancel_idle_hibernate = Mock()
        win.timer = win.poll = win.pending = 0
        win.ipc = win.web = None
        win._web_signals = ()
        win.handle({"action": "init"})
        win.media.push_state.assert_called_once_with()
        win.ocr.push_state.assert_called_once_with()
        win.vault.push_state.assert_called_once_with()
        win.niri_hub.push_state.assert_called_once_with()
        data = {"action": "media_cancel"}
        win.handle(data)
        win.media.handle.assert_called_once_with(data)
        data = {"action": "ocr_cancel"}
        win.handle(data)
        win.ocr.handle.assert_called_once_with(data)
        data = {"action": "vault_capture"}
        win.handle(data)
        win.vault.handle.assert_called_once_with(data)
        win.cfg = AppConfig()
        with patch("ui.window.GLib.timeout_add", return_value=0):
            win.handle({"action": "edit", "section": "ocr", "key": "lang", "value": "eng"})
            win.handle({"action": "edit", "section": "vault", "key": "max_items", "value": 40})
        self.assertEqual(win.cfg.ocr.lang, "eng")
        self.assertEqual(win.cfg.vault.max_items, 40)
        win.drop.set_lang.assert_not_called()
        self.assertEqual(win.ocr.push_state.call_count, 2)
        win.vault.apply_settings.assert_called_once_with()
        with patch("random.choice", return_value="Hi {rand:a|b}"):
            win.handle({"action": "reroll_preview", "id": win.cfg.chat.rules[0].id})
        self.assertEqual(win.emit.call_args.args[0], "preview")
        self.assertEqual(win.emit.call_args.args[1][0], win.cfg.chat.rules[0].id)
        win.ipc = Mock()
        win.workers = {"chat": Mock(), "click": Mock()}
        with (
            patch("ui.window.GLib.idle_add", side_effect=lambda fn: (fn(), 1)[1]),
            patch("ui.window.status", return_value={"text": "Idle"}),
        ):
            reply = win._dispatch("ocr-snip")
        self.assertEqual(reply, {"text": "Idle"})
        win.ocr.handle.assert_called_with({"action": "ocr_snip"})
        win.shutdown()
        win.shutdown()
        win.media.cleanup.assert_called_once_with()
        win.ocr.cleanup.assert_called_once_with()
        win.vault.cleanup.assert_called_once_with()
        win.niri_hub.cleanup.assert_called_once_with()

    def test_native_drop_routes_to_media_and_ocr_views(self):
        from ui.studio import Studio

        win = Mock(web=None, active_view="media")
        studio = Studio(win)
        studio.load = Mock()
        files = Mock(get_files=Mock(return_value=[Mock(get_path=Mock(return_value="/tmp/image.png"))]))
        self.assertTrue(studio.drop(None, files, 0, 0))
        win.media.add_paths.assert_called_once_with(["/tmp/image.png"])
        win.active_view = "ocr"
        self.assertTrue(studio.drop(None, files, 0, 0))
        win.ocr.add_paths.assert_called_once_with(["/tmp/image.png"])
        studio.load.assert_not_called()

    def test_close_in_background_while_ocr_runs(self):
        from ui.window import MainWindow

        win = Mock(cfg=AppConfig())
        win.cfg.background = True
        win.studio.operation = win.media.operation = None
        win.drive.is_running = win.drop.is_running = win.vault.watcher.is_running = False
        win.ocr.is_running = True
        win.busy.return_value = False
        with patch("ui.window.save_config") as save:
            self.assertTrue(MainWindow.close_request(win, win))
        save.assert_called_once_with(win.cfg)
        win.set_visible.assert_called_once_with(False)
        win.hibernate_ui.assert_called_once_with()
        win.shutdown.assert_not_called()

    def test_list_niri_windows_dispatches_on_idle_and_respects_shutdown(self):
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.closing = False
        win.emit = Mock()
        windows = [{"id": 1, "app_id": "firefox", "title": "Browser", "is_focused": True}]
        with (
            patch("ui.window.threading.Thread") as thread,
            patch("ui.window.list_niri_windows", return_value=windows) as scan,
            patch("ui.window.GLib.idle_add") as idle,
        ):
            win.handle({"action": "list_niri_windows"})
            self.assertIs(thread.call_args.kwargs["daemon"], True)
            thread.return_value.start.assert_called_once_with()
            scan.assert_not_called()

            work = thread.call_args.kwargs["target"]
            work()
            scan.assert_called_once_with()
            win.emit.assert_not_called()
            deliver, payload = idle.call_args.args
            self.assertFalse(deliver(payload))
            win.emit.assert_called_once_with("niri_windows", windows)

            win.closing = True
            win.emit.reset_mock()
            self.assertFalse(deliver(payload))
            win.emit.assert_not_called()
            idle.reset_mock()
            work()
            idle.assert_not_called()

    def test_low_memory_webview_settings(self):
        import gi
        gi.require_version("Gdk", "4.0")
        gi.require_version("WebKit", "6.0")
        from gi.repository import Gdk, WebKit
        if Gdk.Display.get_default() is None:
            self.skipTest("No graphical display available")
        from ui.window import build_low_memory_webview

        web, ctx, session, manager, signals = build_low_memory_webview(
            lambda *a: None, lambda *a: False, lambda *a: None
        )
        try:
            self.assertEqual(ctx.get_cache_model(), WebKit.CacheModel.DOCUMENT_VIEWER)
            self.assertFalse(ctx.get_spell_checking_enabled())
            self.assertTrue(session.is_ephemeral())
            settings = web.get_settings()
            for prop in (
                "enable-page-cache", "enable-offline-web-application-cache",
                "enable-webgl", "enable-webaudio",
                "enable-webrtc", "enable-media", "enable-mediasource",
                "enable-media-stream", "enable-encrypted-media",
                "enable-site-specific-quirks", "enable-2d-canvas-acceleration",
            ):
                self.assertFalse(settings.get_property(prop), prop)
        finally:
            for obj, hid in signals:
                obj.disconnect(hid)
            web.terminate_web_process()

    def test_publish_deduplicates_delivered_state(self):
        from core.autoclick import ClickBackendInfo
        from core.ipc import status as real_status
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.workers = {k: Mock(is_running=False, count=0) for k in ("chat", "click")}
        win.testing = win.connecting = win.closing = win.hibernated = False
        win.backend = ClickBackendInfo(None, False, "")
        win.ipc = win._last_state = None
        win.runs, win.download = {}, {}
        win.channel = ""
        win.drop = Mock(is_running=False)
        win.drop.server.received_files = win.drop.server.shared_files = []
        win.web = Mock()
        win.ready = False
        with patch("ui.window.status", wraps=real_status) as mocked_status:
            win.publish()
            win.ready = True
            win.hibernated = True
            win.publish()
            mocked_status.assert_not_called()
        win.hibernated = False
        win.publish()
        win.publish()
        win.web.evaluate_javascript.assert_called_once()
        win.channel = "new"
        win.publish()
        self.assertEqual(win.web.evaluate_javascript.call_count, 2)

        win.workers["click"].is_running = True
        win.event("click", "window_paused", True)
        self.assertTrue(win.runs["click"]["window_paused"])
        self.assertIn('"window_paused": true', win._last_state)
        win.event("click", "window_paused", False)
        self.assertIn('"window_paused": false', win._last_state)

        win.event("click", "window_paused", True)
        win.workers["click"].is_running = False
        win.publish()
        self.assertIn('"window_paused": false', win._last_state)

        win.workers["click"].is_running = True
        win.toggle("click")
        win.workers["click"].stop.assert_called_once_with()
        self.assertNotIn("window_paused", win.runs["click"])

    def test_poll_backs_off_without_copying_rules(self):
        from ui.window import MainWindow
        win = MainWindow.__new__(MainWindow)
        win.connecting = win.testing = win.closing = False
        win.cfg = AppConfig()
        win.probe = 0
        win.publish = Mock()
        win._ensure_tick = Mock()
        win.log = Mock()
        win.tr = Mock(return_value="test")
        with (patch("ui.window.threading.Thread", side_effect=lambda target, daemon: Mock(start=target)),
              patch("ui.window.GLib.idle_add", side_effect=lambda fn, *args: fn(*args)),
              patch("ui.window.discover_vesktop_target", side_effect=OSError("offline")) as discover,
              patch("ui.window.time.monotonic") as now, patch("ui.window.deepcopy") as copy):
            for tick in range(0, 300, 6):
                now.return_value = tick
                win.connect_cdp("poll")
            self.assertEqual(discover.call_count, 7)
            win.connect_cdp("check")
            self.assertEqual(discover.call_count, 8)
            copy.assert_not_called()

    def test_refresh_by_view(self):
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.connecting = win.testing = False
        win.workers = {"chat": Mock(is_running=False)}
        win.connect_cdp = Mock()
        win.publish = Mock()
        with patch("ui.window.detect_click_backend") as detect:
            win.active_view = "studio"
            win.refresh()
            win.connect_cdp.assert_not_called()
            detect.assert_not_called()
            win.active_view = "click"
            win.refresh()
            detect.assert_called_once()
            win.connect_cdp.assert_not_called()
            win.workers["chat"].is_running = True
            win.refresh()
            win.connect_cdp.assert_called_once_with("poll")
            win.workers["chat"].is_running = False
            win.active_view = "chat"
            win.refresh()
            self.assertEqual(win.connect_cdp.call_count, 2)
            self.assertEqual(detect.call_count, 2)
            win._window_active = False
            win.active_view = "click"
            win.refresh()
            self.assertEqual(detect.call_count, 2)
            self.assertEqual(win.connect_cdp.call_count, 2)
            win.workers["chat"].is_running = True
            win.active_view = "chat"
            win.refresh()
            self.assertEqual(win.connect_cdp.call_count, 3)

    def test_unfocused_hibernation_and_refocus(self):
        from ui.window import IDLE_HIBERNATE_SECONDS, MainWindow

        win = MainWindow.__new__(MainWindow)
        win.cfg = AppConfig()
        win.cfg.background = False
        win.closing = win.hibernated = False
        win.poll = 42
        win.is_active = Mock(return_value=False)
        win.hibernate_ui = Mock()
        win.wake_ui = Mock()
        with patch("ui.window.GLib.timeout_add_seconds", return_value=17) as schedule, patch(
            "ui.window.GLib.source_remove"
        ) as remove:
            win._on_active_changed()
            schedule.assert_not_called()
            win.cfg.background = True
            win._on_active_changed()
            win._on_active_changed()
            schedule.assert_called_once_with(IDLE_HIBERNATE_SECONDS, win._hibernate_if_idle)
            win.is_active.return_value = True
            win._on_active_changed()
            remove.assert_called_once_with(17)
            win.hibernate_ui.assert_not_called()
            self.assertEqual(win._idle_hibernate, 0)
            win.is_active.return_value = False
            win._on_active_changed()
            self.assertFalse(win._hibernate_if_idle())
            win.hibernate_ui.assert_called_once()
            win.hibernated = True
            win.poll = 0
            win.is_active.return_value = True
            win._on_active_changed()
            win.wake_ui.assert_called_once()
            schedule.assert_called_with(6, win.refresh)

    def test_focus_changes_notify_ready_webview(self):
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.cfg = AppConfig()
        win.cfg.background = False
        win.closing = win.hibernated = False
        win.poll = 42
        win.is_active = Mock(return_value=False)
        win.web = Mock()
        win._on_active_changed()
        win.web.evaluate_javascript.assert_not_called()

        win.ready = True
        win._on_active_changed()
        win.is_active.return_value = True
        win._on_active_changed()
        self.assertEqual(win.web.evaluate_javascript.call_args_list, [
            call(script("active", False), -1, None, None, None, None, None),
            call(script("active", True), -1, None, None, None, None, None),
        ])

    def test_sleep_veto_and_late_responses_cannot_discard_view(self):
        from ui.window import MainWindow
        win = MainWindow.__new__(MainWindow)
        win.closing = win.hibernated = False
        win.ready = True
        win.cfg = AppConfig()
        win.cfg.background = True
        win.web = Mock()
        win.is_active = Mock(return_value=False)
        win.studio = Mock(operation=None)
        win.emit = Mock()
        with (patch("ui.window.GLib.timeout_add_seconds", return_value=9),
              patch("ui.window.GLib.source_remove")):
            win.hibernate_ui()
            win.hibernate_ui()
            win.emit.assert_called_once_with("suspend", win._sleep_ticket)
            win._suspended({"ticket": win._sleep_ticket, "session": None})
            self.assertTrue(win.ready)
            self.assertEqual(win._idle_hibernate, 9)
            win.hibernate_ui()
            ticket = win._sleep_ticket
            win.wake_ui()
            win._suspended({"ticket": ticket, "session": {"current": "chat"}})
            self.assertFalse(win.hibernated)
            win.web.terminate_web_process.assert_not_called()
            win._user_content_manager = object()
            win.handle = Mock()
            self.assertFalse(win._deliver_message(object(), "stale"))
            win.handle.assert_not_called()

    def test_dynamic_tick_and_hibernation_lifecycle(self):
        from ui import window as win_mod
        from ui.window import MainWindow

        win = MainWindow.__new__(MainWindow)
        win.cfg = AppConfig()
        win.cfg.background = True
        win.ready = True
        win.closing = win.testing = win.connecting = win.hibernated = False
        win.timer = 0
        win.poll = 200
        win.was_busy = True
        win.workers = {"chat": Mock(is_running=False), "click": Mock(is_running=False)}
        win.studio = Mock(operation=None)
        win.media = Mock(operation=None)
        win.ocr = Mock(is_running=False)
        win.vault = Mock(watcher=Mock(is_running=False))
        win.drive = Mock(is_running=False)
        win.drop = Mock(is_running=False)
        sig_obj = Mock()
        fake_web = Mock()
        win.web = fake_web
        win._web_context = object()
        win._network_session = object()
        win._user_content_manager = object()
        win._web_signals = ((sig_obj, 77),)
        win.set_content = Mock()
        win.set_visible = Mock()
        win.publish = Mock()
        win._mount_webview = Mock()

        with (
            patch.object(win_mod.GLib, "timeout_add", return_value=101) as add_tick,
            patch.object(win_mod.GLib, "timeout_add_seconds", return_value=202) as add_poll,
            patch.object(win_mod.GLib, "source_remove") as remove_src,
            patch.object(win_mod, "save_config") as save_cfg,
        ):
            win._ensure_tick()
            self.assertEqual(win.timer, 101)
            win._ensure_tick()
            add_tick.assert_called_once_with(250, win.tick)

            # Once workers are idle, tick publishes final state and stops itself
            self.assertFalse(win.tick())
            self.assertEqual(win.timer, 0)
            win.publish.assert_called_once()

            # Close in background while busy -> hides window and hibernates WebView
            win.workers["chat"].is_running = True
            win.timer = 105
            self.assertTrue(win.close_request(win))
            save_cfg.assert_called_once()
            win.set_visible.assert_called_once_with(False)
            self.assertTrue(win.ready)
            self.assertFalse(win.hibernated)
            ticket = win._sleep_ticket
            self.assertTrue(ticket)
            win.handle({"action": "suspended", "ticket": "stale", "session": {"current": "chat"}})
            self.assertTrue(win.ready)
            win.handle({"action": "suspended", "ticket": ticket, "session": {"current": "studio"}})
            self.assertEqual(win._session, {"current": "studio"})
            self.assertTrue(win.hibernated)
            self.assertFalse(win.ready)
            self.assertIsNone(win.web)
            sig_obj.disconnect.assert_called_once_with(77)
            fake_web.terminate_web_process.assert_called_once()
            remove_src.assert_any_call(105)
            remove_src.assert_any_call(200)

            # Tick must not start while hibernated
            win._ensure_tick()
            self.assertEqual(win.timer, 0)

            # Waking up while busy remounts webview, restarts poll & tick
            win.wake_ui()
            self.assertFalse(win.hibernated)
            win._mount_webview.assert_called_once()
            self.assertEqual(add_poll.call_args_list, [call(5, win._retry_sleep), call(6, win.refresh)])
            self.assertEqual(win.poll, 202)
            self.assertEqual(win.timer, 101)

    def test_startup_defers_heavy_optional_modules(self):
        import sys

        core_probe = (
            "import json, sys, core.vesktop_cdp, core.gdrive_pdf, core.local_drop, "
            "core.media_studio, core.screen_ocr, core.clipboard_vault, core.niri_hub;"
            "heavy = [m for m in ('PIL', 'playwright', 'websockets', 'asyncio', 'zipfile') if m in sys.modules];"
            "print(json.dumps(heavy))"
        )
        ui_probe = (
            "import json, sys, ui.window;"
            "heavy = [m for m in ('PIL', 'playwright', 'websockets', 'zipfile') if m in sys.modules];"
            "print(json.dumps(heavy))"
        )
        for probe in (core_probe, ui_probe):
            out = subprocess.check_output([sys.executable, "-c", probe], text=True)
            self.assertEqual(json.loads(out), [])

    def test_handle_returns_false_and_shutdown_stops_ipc_before_controllers(self):
        from ui.window import MainWindow

        order = []
        win = MainWindow.__new__(MainWindow)
        win.closing = True
        self.assertIs(win.handle({"action": "clear"}), False)

        win.closing = False
        win.logs = []
        win.publish = Mock()
        win.emit = Mock()
        win.studio = Mock(handle=Mock())
        self.assertIs(win.handle({"action": "pdf_sync"}), False)
        win.studio.handle.assert_called_once_with({"action": "pdf_sync"})
        self.assertIs(win.handle({"action": "clear"}), False)
        win.publish.assert_called_once()

        win.timer = win.poll = win.pending = win._idle_hibernate = 0
        win.web = None
        win._web_signals = ()
        win.save = Mock(side_effect=lambda: order.append("save"))
        win.ipc = Mock(stop=Mock(side_effect=lambda: order.append("ipc")))
        win.studio = Mock(cleanup=Mock(side_effect=lambda: order.append("studio")))
        win.media = Mock(cleanup=Mock(side_effect=lambda: order.append("media")))
        win.ocr = Mock(cleanup=Mock(side_effect=lambda: order.append("ocr")))
        win.vault = Mock(cleanup=Mock(side_effect=lambda: order.append("vault")))
        win.niri_hub = Mock(cleanup=Mock(side_effect=lambda: order.append("niri_hub")))
        win.drive = Mock(stop=Mock(side_effect=lambda: order.append("drive")))
        win.drop = Mock(stop=Mock(side_effect=lambda: order.append("drop")))
        win.workers = {"chat": Mock(stop=Mock(side_effect=lambda: order.append("worker")))}

        win.shutdown()
        self.assertTrue(win.closing)
        self.assertIsNone(win.ipc)
        self.assertEqual(order[0], "ipc")
        self.assertEqual(order[-1], "save")
        self.assertLess(order.index("ipc"), order.index("studio"))
        self.assertLess(order.index("ipc"), order.index("drop"))
