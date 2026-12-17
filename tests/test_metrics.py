"""Prometheus exposition: sample names, labels, escaping and honesty.

The payload here is what ``/api/usage`` returns; ``render`` must expose exactly
those numbers, keep an account's stale flag visible, and never invent a reset
instant the provider did not publish.
"""

from __future__ import annotations

import unittest
from datetime import datetime

from quota_rings import metrics


def epoch(value: str) -> int:
    return int(datetime.fromisoformat(value).timestamp())


PAYLOAD = {
    "generated_at": "2026-01-01T00:00:00+00:00",
    "ttl_seconds": 60,
    "vendor_actions_enabled": False,
    "accounts": [
        {
            "id": "claude-max",
            "provider": "claude",
            "name": "Claude",
            "ok": True,
            "stale": False,
            "last_success_at": "2026-01-01T00:00:00+00:00",
            "windows": [
                {
                    "key": "short",
                    "label": "5 hour",
                    "used": 42.5,
                    "remaining": 57.5,
                    "reset_at": "2026-01-01T05:00:00+00:00",
                    "window_seconds": 18000,
                    "sub": None,
                }
            ],
        },
        {
            "id": "codex",
            "provider": "codex",
            "name": "Codex",
            "ok": False,
            "stale": True,
            "last_success_at": "2025-12-31T23:00:00+00:00",
            "windows": [
                {
                    "key": "week",
                    "label": "Week",
                    "used": 100.0,
                    "remaining": 0.0,
                    "reset_at": None,
                    "window_seconds": 604800,
                    "sub": "12/13 credits",
                }
            ],
        },
        {
            "id": "empty",
            "provider": "mistral",
            "name": "Mistral",
            "ok": True,
            "stale": False,
            "last_success_at": None,
            "windows": [],
        },
    ],
    "monthly_total": 120.0,
}


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.text = metrics.render(PAYLOAD)
        self.lines = self.text.splitlines()

    def test_used_and_remaining_percent_with_labels(self):
        self.assertIn(
            'quota_rings_window_used_percent{account="claude-max",provider="claude",'
            'window="short",label="5 hour",sub=""} 42.5',
            self.lines,
        )
        self.assertIn(
            'quota_rings_window_remaining_percent{account="claude-max",provider="claude",'
            'window="short",label="5 hour",sub=""} 57.5',
            self.lines,
        )

    def test_sub_label_is_carried_when_present(self):
        self.assertIn(
            'quota_rings_window_used_percent{account="codex",provider="codex",'
            'window="week",label="Week",sub="12/13 credits"} 100',
            self.lines,
        )

    def test_reset_instant_only_when_the_provider_published_one(self):
        self.assertIn(
            "quota_rings_window_reset_timestamp_seconds{"
            'account="claude-max",provider="claude",window="short",label="5 hour",sub=""} '
            f"{epoch('2026-01-01T05:00:00+00:00')}",
            self.lines,
        )
        codex_resets = [line for line in self.lines if line.startswith("quota_rings_window_reset") and '"codex"' in line]
        self.assertEqual(codex_resets, [], "a window with no reset_at must not get an invented instant")

    def test_account_ok_and_stale_flags(self):
        self.assertIn('quota_rings_account_ok{account="claude-max",provider="claude"} 1', self.lines)
        self.assertIn('quota_rings_account_ok{account="codex",provider="codex"} 0', self.lines)
        self.assertIn('quota_rings_account_stale{account="codex",provider="codex"} 1', self.lines)
        self.assertIn('quota_rings_account_stale{account="claude-max",provider="claude"} 0', self.lines)

    def test_last_success_timestamp_and_generated_at(self):
        self.assertIn(
            'quota_rings_account_last_success_timestamp_seconds{account="codex",provider="codex"} '
            f"{epoch('2025-12-31T23:00:00+00:00')}",
            self.lines,
        )
        self.assertIn(
            f"quota_rings_generated_at_timestamp_seconds {epoch('2026-01-01T00:00:00+00:00')}",
            self.lines,
        )
        empty_lines = [line for line in self.lines if line.startswith("quota_rings_account_last_success") and '"empty"' in line]
        self.assertEqual(empty_lines, [], "an account that never succeeded has no timestamp to report")

    def test_an_account_with_no_windows_still_reports_its_health(self):
        self.assertIn('quota_rings_account_ok{account="empty",provider="mistral"} 1', self.lines)
        self.assertEqual(
            [line for line in self.lines if line.startswith("quota_rings_window_") and '"empty"' in line],
            [],
        )

    def test_subscription_price_total(self):
        self.assertIn('quota_rings_subscription_price_total{period="month"} 120', self.lines)

    def test_each_family_is_declared_once_help_before_type(self):
        for name, _, kind in metrics.FAMILIES:
            self.assertEqual(self.lines.count(f"# TYPE {name} {kind}"), 1, name)
            helps = [i for i, line in enumerate(self.lines) if line.startswith(f"# HELP {name} ")]
            self.assertEqual(len(helps), 1, name)
            self.assertLess(helps[0], self.lines.index(f"# TYPE {name} {kind}"), name)

    def test_every_non_comment_line_is_a_sample_of_a_declared_family(self):
        families = {name for name, _, _ in metrics.FAMILIES}
        for line in self.lines:
            if line.startswith("#"):
                continue
            name = line.split("{")[0].split(" ")[0]
            self.assertIn(name, families, line)
            value = line.rsplit(" ", 1)[1]
            self.assertRegex(value, r"^-?[0-9]+(\.[0-9]+)?$", "value must be a bare number: " + line)


class LabelEscapingTests(unittest.TestCase):
    def test_quotes_backslashes_newlines_and_tabs_are_escaped(self):
        payload = {
            "generated_at": "2026-01-01T00:00:00+00:00",
            "accounts": [
                {
                    "id": "a\\b",
                    "provider": "claude",
                    "ok": True,
                    "stale": False,
                    "windows": [
                        {
                            "key": "short",
                            "label": 'he said "hi"\nnext\tline',
                            "used": 1.0,
                            "remaining": 99.0,
                            "reset_at": None,
                            "sub": None,
                        }
                    ],
                }
            ],
            "monthly_total": 0,
        }
        text = metrics.render(payload)
        for line in text.splitlines():
            self.assertTrue(line.startswith("#") or line.startswith("quota_rings_"), repr(line))
        self.assertIn('account="a\\\\b"', text)
        self.assertIn('label="he said \\"hi\\"\\nnext\\tline"', text)

    def test_escaping_a_none_value_is_empty(self):
        self.assertEqual(metrics.escape_label(None), "")

    def test_fractional_timestamps_are_emitted_as_whole_seconds(self):
        payload = {
            "generated_at": "2026-01-01T00:00:00.437000+00:00",
            "accounts": [
                {
                    "id": "a",
                    "provider": "claude",
                    "ok": True,
                    "stale": False,
                    "last_success_at": "2026-01-01T00:00:00.437000+00:00",
                    "windows": [
                        {
                            "key": "short",
                            "label": "5 hour",
                            "used": 1.0,
                            "remaining": 99.0,
                            "reset_at": "2026-01-01T05:00:00.437000+00:00",
                            "sub": None,
                        }
                    ],
                }
            ],
            "monthly_total": 0,
        }
        text = metrics.render(payload)
        self.assertNotIn("e+", text, "a timestamp must not be rendered in scientific notation")
        self.assertIn(f"quota_rings_generated_at_timestamp_seconds {epoch('2026-01-01T00:00:00+00:00')}", text.splitlines())
        self.assertIn(
            f"{epoch('2026-01-01T05:00:00+00:00')}",
            [line.rsplit(" ", 1)[1] for line in text.splitlines() if line.startswith("quota_rings_window_reset")],
        )

    def test_missing_optional_fields_do_not_crash_the_scrape(self):
        text = metrics.render({})
        self.assertIn("# TYPE quota_rings_account_ok gauge", text)
        self.assertIn('quota_rings_subscription_price_total{period="month"} 0', text)
        samples = [line for line in text.splitlines() if not line.startswith("#")]
        self.assertFalse(
            [line for line in samples if line.startswith("quota_rings_generated_at_timestamp_seconds")],
            "no generated_at means no timestamp sample, not a zero",
        )


if __name__ == "__main__":
    unittest.main()
