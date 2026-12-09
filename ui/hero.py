"""Pinned execution controls and monotonic progress display."""

import time

from gi.repository import Gtk, Pango

from .telemetry import clock, progress


class Hero(Gtk.Box):
    states = {"idle": "Đang nghỉ", "running": "Đang chạy", "countdown": "Đếm ngược", "error": "Lỗi"}

    def __init__(self, toggle, test=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.add_css_class("hero")
        row = Gtk.Box(spacing=8)
        self.append(row)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=True)
        row.append(left)
        badges = Gtk.Box(spacing=6)
        left.append(badges)
        self.badge = Gtk.Label(css_classes=["badge", "caption"])
        badges.append(self.badge)
        self.channel = Gtk.Label(ellipsize=Pango.EllipsizeMode.END, max_width_chars=18,
                                 css_classes=["channel", "caption"], visible=False)
        badges.append(self.channel)
        actions = Gtk.Box(spacing=8)
        left.append(actions)
        self.button = Gtk.Button(label="Bắt đầu", css_classes=["pill", "suggested-action"])
        self.button.connect("clicked", toggle)
        actions.append(self.button)
        if test:
            self.test = Gtk.Button(label="Gửi thử 1 tin", css_classes=["pill"])
            self.test.connect("clicked", test)
            actions.append(self.test)
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        row.append(right)
        self.total = Gtk.Label(label="0", xalign=1, css_classes=["total"])
        self.detail = Gtk.Label(xalign=1, css_classes=["dim-label", "caption"])
        right.append(self.total)
        right.append(self.detail)
        self.bar = Gtk.ProgressBar()
        self.append(self.bar)
        self.unit = "tin đã gửi" if test else "lần click"
        self.error = False
        self.finish(0)

    def state(self, name):
        self.set_css_classes(["hero", "status-" + name])
        self.badge.set_label(self.states[name])

    def show_channel(self, title):
        self.channel.set_label(title.split(" | ")[0])
        self.channel.set_tooltip_text(title)
        self.channel.set_visible(bool(title))

    def begin(self, cfg):
        self.error = False
        self.started = time.monotonic()
        self.duration = cfg.max_duration_min * 60
        self.limit = getattr(cfg, "max_clicks", 0)
        self.interval(getattr(cfg, "start_delay_sec", 0))
        self.button.set_label("Dừng")
        self.button.set_css_classes(["pill", "destructive-action"])
        self.tick(0)

    def interval(self, seconds):
        self.since = time.monotonic()
        self.delay = seconds

    def tick(self, count):
        now = time.monotonic()
        elapsed = now - self.started
        remaining = self.delay - (now - self.since)
        if self.duration:
            remaining = min(remaining, self.duration - elapsed)
        self.total.set_label(str(count))
        self.state("error" if self.error else "countdown" if remaining > 0 else "running")
        if remaining > 0:
            self.detail.set_label(f"{self.unit} · {remaining:.1f} s")
            fraction = progress(now - self.since, self.delay)
        else:
            value = clock(self.duration - elapsed) if self.duration else clock(elapsed)
            self.detail.set_label(f"{self.unit} · {value}")
            fraction = progress(elapsed, self.duration) if self.duration else progress(count, self.limit)
        self.bar.set_fraction(fraction)

    def finish(self, count):
        self.state("error" if self.error else "idle")
        self.total.set_label(str(count))
        self.detail.set_label(self.unit)
        self.bar.set_fraction(0)
        self.button.set_label("Bắt đầu")
        self.button.set_sensitive(True)
        self.button.set_css_classes(["pill", "suggested-action"])
