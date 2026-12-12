"use strict";

const assert = require("node:assert/strict");
const {normalizeSearch, filterCommands} = require("../ui/web/palette.js");

assert.equal(normalizeSearch("ĐỔI Hồ Sơ Café"), "doi ho so cafe");
assert.equal(normalizeSearch("đa\u0301nh Đ"), "danh d");
assert.equal(normalizeSearch("PDF STUDIO"), "pdf studio");

const navigation = {label: "Nhật ký", keywords: "Logs"};
const clear = {label: "Xóa nhật ký", keywords: "Clear logs"};
const preset = {label: "Chuyển sang hồ sơ Đêm", keywords: "Switch to preset Đêm"};
const studio = {label: "Add files to PDF Studio", keywords: "Thêm tệp vào PDF Studio"};
const commands = [navigation, clear, preset, studio];

assert.deepEqual(filterCommands(commands, " NHAT   KÝ "), [navigation, clear]);
assert.deepEqual(filterCommands(commands, "logs"), [navigation, clear]);
assert.deepEqual(filterCommands(commands, "ky xoa"), [clear]);
assert.deepEqual(filterCommands(commands, "PRESET dem"), [preset]);
assert.deepEqual(filterCommands(commands, "them tep"), [studio]);
assert.deepEqual(filterCommands(commands, "log unrelated"), []);
assert.deepEqual(filterCommands(commands, "  "), commands);
assert.deepEqual(filterCommands([{label: "Thử"}], "thu"), [{label: "Thử"}]);
