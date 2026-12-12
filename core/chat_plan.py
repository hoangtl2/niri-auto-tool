"""Offline validation, portable rules and schedule simulation for Auto Chat."""
import json
import math
import random
import re
import time
from dataclasses import asdict
from datetime import datetime

from .config import ChatRule


def decode_rules(raw):
    if not isinstance(raw, str) or len(raw.encode()) > 1_048_576:
        raise ValueError("JSON > 1 MiB")
    obj = json.loads(raw)
    if not isinstance(obj, dict) or obj.get("format") != "auto-chat/1":
        raise ValueError("auto-chat/1")
    json.dumps(obj, ensure_ascii=False).encode("utf-8")
    rows = obj.get("rules")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 200:
        raise ValueError("1–200 rules")
    rules = []
    for index, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or set(row) != set(ChatRule.__annotations__) - {"id"}
                or not isinstance(row["name"], str) or not row["name"].strip()
                or len(row["name"]) > 80 or type(row["enabled"]) is not bool
                or type(row["random_order"]) is not bool or type(row["max_count"]) is not int
                or not 0 <= row["max_count"] <= 100000
                or not isinstance(row["messages"], list)
                or not all(isinstance(m, str) and "\n" not in m and "\r" not in m for m in row["messages"])
                or any(type(row[k]) not in (float, int) or not lo <= row[k] <= hi
                       for k, lo, hi in (("interval_sec", 1, 3600), ("jitter_sec", 0, 120)))):
            raise ValueError(f"rules[{index}]")
        rules.append(ChatRule(**row))
    return rules


def encode_rules(rules):
    rows = [asdict(r) for r in rules]
    for row in rows:
        del row["id"]
    raw = json.dumps(dict(format="auto-chat/1", rules=rows), ensure_ascii=False, indent=2)
    decode_rules(raw)
    return raw


def validate(cfg, lang="vi"):
    from .vesktop_cdp import find_invalid_stop_patterns
    def fail(vi, en):
        raise ValueError(en if lang == "en" else vi)

    now = time.time()
    start = cfg.start_at or now
    if not math.isfinite(start) or start < now - 1:
        fail("Chọn giờ bắt đầu trong tương lai.", "Choose a future start time.")
    if cfg.stop_at and (not math.isfinite(cfg.stop_at) or cfg.stop_at <= max(start, now)):
        fail("Giờ kết thúc phải sau giờ bắt đầu.", "End time must follow start time.")
    active = [r for r in cfg.rules if r.enabled]
    if not active:
        fail("Hãy bật ít nhất một kịch bản có nội dung.", "Enable at least one rule.")
    for i, rule in enumerate(active):
        if not rule.lines():
            fail(f"{rule.name} · Chưa có tin nhắn", f"{rule.name} · Add a message")
        if cfg.sequential and i < len(active)-1 and not rule.max_count:
            fail(f"{rule.name} · Đặt số lần gửi để chuyển tiếp", f"{rule.name} · Set a send limit before the next rule")
        if any(re.search(r"\{rand_num:[^}]*\d{101}", m) for m in rule.messages):
            fail(f"{rule.name} · Số quá dài", f"{rule.name} · Number too long")
    if cfg.stop_guard_enabled and not cfg.active_stop_keywords():
        fail("Thêm từ khóa tự dừng.", "Add a stop keyword.")
    invalid = find_invalid_stop_patterns(cfg.active_stop_keywords())
    if invalid:
        fail(f"Regex không hợp lệ · {invalid[0]}", f"Invalid regex · {invalid[0]}")
    return active


def next_item(items, sequential):
    pending = (s for s in items if not s.done)
    return next(pending, None) if sequential else min(pending, key=lambda s: s.next_run_at, default=None)


def simulate(cfg, lang="vi"):
    from .vesktop_cdp import Schedule, compute_next_delay, render_message_template
    active = validate(cfg, lang)
    start = cfg.start_at or time.time()
    end = min(cfg.stop_at or math.inf, start + cfg.max_duration_min * 60 if cfg.max_duration_min else math.inf)
    items = [Schedule(r, r.lines(), start + i * .5, 0) for i, r in enumerate(active)]
    earliest = start
    result = []
    for _ in range(10):
        item = next_item(items, cfg.sequential)
        if not item:
            break
        at = max(earliest, item.next_run_at)
        if at >= end:
            break
        rule = item.rule
        line = random.choice(item.lines) if rule.random_order else item.lines[item.sent_count % len(item.lines)]
        item.sent_count += 1
        result.append(dict(at=at, name=rule.name, text=render_message_template(line, item.sent_count, datetime.fromtimestamp(at))))
        earliest = at + .35
        item.next_run_at = at + compute_next_delay(rule.interval_sec, rule.jitter_sec)
    return result
