"""Display calculations independent of the GTK main loop."""

from core.vesktop_cdp import render_message_template


def preview(text: str) -> str:
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return render_message_template(first, 1) if first else "—"


def progress(elapsed: float, total: float) -> float:
    return min(1.0, max(0.0, elapsed / total)) if total > 0 else 0.0


def clock(seconds: float) -> str:
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    return f"{minutes:02}:{seconds:02}"
