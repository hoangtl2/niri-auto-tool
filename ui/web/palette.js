"use strict";

function normalizeSearch(str) {
  return str.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().replace(/đ/g, "d");
}

function filterCommands(commands, query) {
  const normalized = normalizeSearch(query).trim();
  if (!normalized) return commands;

  const terms = normalized.split(/\s+/);
  return commands.filter(({label, keywords = ""}) => {
    const text = normalizeSearch(`${label} ${keywords}`);
    return terms.every(term => text.includes(term));
  });
}

if (typeof module !== "undefined") module.exports = {normalizeSearch, filterCommands};
