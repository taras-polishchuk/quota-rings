"""Prometheus text exposition for the snapshot the dashboard shows.

``GET /metrics`` serves the same numbers as ``GET /api/usage`` in the
Prometheus text format (version 0.0.4). No client library is involved: the
format is a few lines of text and the escaping rules are the whole
specification.

What is exposed is exactly what the JSON API already carries -- percentages,
reset instants, freshness and the operator-supplied labels. A credential, a
vendor payload or an account identifier never appears here, and an account that
failed still shows its last good reading, flagged ``stale``, the same way the
UI does.

Sample families
---------------
``quota_rings_account_ok``               1 when the last fetch succeeded
``quota_rings_account_stale``            1 when the numbers are the last good reading
``quota_rings_account_last_success_timestamp_seconds``
``quota_rings_window_used_percent``      consumed percent, 0..100
``quota_rings_window_remaining_percent`` 100 minus the consumed percent
``quota_rings_window_reset_timestamp_seconds``  only when the provider gives an instant
``quota_rings_generated_at_timestamp_seconds``
``quota_rings_subscription_price_total`` sum of the configured subscription prices
"""

from __future__ import annotations

from typing import Any

from .model import parse_iso

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

# (family name, help text, type) in emission order.
FAMILIES: tuple[tuple[str, str, str], ...] = (
    ("quota_rings_account_ok", "1 when the last fetch for this account succeeded.", "gauge"),
    ("quota_rings_account_stale", "1 when the numbers shown are the last successful reading.", "gauge"),
    (
        "quota_rings_account_last_success_timestamp_seconds",
        "Unix time of the last successful fetch for this account.",
        "gauge",
    ),
    (
        "quota_rings_window_used_percent",
        "Consumed percent of a quota window, 0..100, as reported by the provider.",
        "gauge",
    ),
    (
        "quota_rings_window_remaining_percent",
        "Remaining percent of a quota window, 100 minus the consumed percent.",
        "gauge",
    ),
    (
        "quota_rings_window_reset_timestamp_seconds",
        "Unix time the window resets, when the provider publishes an instant.",
        "gauge",
    ),
    (
        "quota_rings_generated_at_timestamp_seconds",
        "Unix time this snapshot was collected.",
        "gauge",
    ),
    (
        "quota_rings_subscription_price_total",
        "Sum of the operator-supplied subscription prices as configured. "
        "Currencies are not converted.",
        "gauge",
    ),
)


def escape_label(value: Any) -> str:
    """Escape a label value: backslash, double quote, newline, CR and tab.

    One escaper for every label, because a single unescaped newline splits a
    sample line and breaks the whole scrape.
    """
    text = "" if value is None else str(value)
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )


def _labels(pairs: list[tuple[str, Any]]) -> str:
    if not pairs:
        return ""
    return "{" + ",".join(f'{key}="{escape_label(value)}"' for key, value in pairs) + "}"


def _num(value: Any) -> str:
    """Render a number for Prometheus: integers without a decimal point."""
    if value is None:
        return "0"
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.6g}"


def _timestamp(value: Any) -> int | None:
    """Parse an instant to whole seconds.

    ``%g`` on a fractional epoch (``1797552674.437``) becomes ``1.79755e+09``
    and loses the second, so timestamps are rounded to an int first.
    """
    parsed = parse_iso(value)
    return None if parsed is None else int(round(parsed))


class _Samples:
    """Collects sample lines per family, then emits HELP/TYPE once each."""

    def __init__(self) -> None:
        self.by_family: dict[str, list[str]] = {name: [] for name, _, _ in FAMILIES}

    def add(self, family: str, labels: list[tuple[str, Any]], value: Any) -> None:
        self.by_family[family].append(f"{family}{_labels(labels)} {_num(value)}")

    def render(self) -> str:
        lines: list[str] = []
        for name, help_text, kind in FAMILIES:
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} {kind}")
            lines.extend(self.by_family[name])
        return "\n".join(lines) + "\n"


def render(payload: dict[str, Any]) -> str:
    """Render one snapshot (the /api/usage payload) as Prometheus text."""
    samples = _Samples()

    for account in payload.get("accounts") or []:
        base = [("account", account.get("id")), ("provider", account.get("provider"))]
        samples.add("quota_rings_account_ok", base, 1 if account.get("ok") else 0)
        samples.add("quota_rings_account_stale", base, 1 if account.get("stale") else 0)

        last_success = _timestamp(account.get("last_success_at"))
        if last_success is not None:
            samples.add("quota_rings_account_last_success_timestamp_seconds", base, last_success)

        for window in account.get("windows") or []:
            labels = base + [
                ("window", window.get("key")),
                ("label", window.get("label")),
                ("sub", window.get("sub") or ""),
            ]
            samples.add("quota_rings_window_used_percent", labels, window.get("used"))
            samples.add("quota_rings_window_remaining_percent", labels, window.get("remaining"))
            reset_at = _timestamp(window.get("reset_at"))
            if reset_at is not None:
                samples.add("quota_rings_window_reset_timestamp_seconds", labels, reset_at)

    generated = _timestamp(payload.get("generated_at"))
    if generated is not None:
        samples.add("quota_rings_generated_at_timestamp_seconds", [], generated)
    samples.add(
        "quota_rings_subscription_price_total",
        [("period", "month")],
        payload.get("monthly_total") or 0,
    )
    return samples.render()
