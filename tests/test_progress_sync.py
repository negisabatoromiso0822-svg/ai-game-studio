"""Unit tests for studio/progress_sync.py (default OFF, filtering, sanitization, 5-field schema)."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from studio.progress_sync import ProgressSync, sanitize_source_url, sanitize_summary


class ProgressSyncTests(unittest.TestCase):
    def test_default_off_does_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "progress.json"
            sync = ProgressSync({"progress_sync": {"enabled": False, "local_output_path": str(out)}})
            res = asyncio.run(
                sync.record(
                    project_labels=["ロイヤルジュエル学園"],
                    task_id="S1-T1",
                    status="done",
                    summary="完了テスト",
                    source_url="https://discord.com/channels/111/222/333",
                )
            )
            self.assertIsNone(res)
            self.assertFalse(out.exists())

    def test_ignores_unrelated_project_and_disallowed_status(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "progress.json"
            sync = ProgressSync({"progress_sync": {"enabled": True, "local_output_path": str(out)}})
            # Unrelated project
            r1 = asyncio.run(
                sync.record(
                    project_labels=["Star Catcher"],
                    task_id="S1-T1",
                    status="done",
                    summary="別ゲーム",
                    source_url="https://discord.com/channels/111/222/333",
                )
            )
            self.assertIsNone(r1)
            # Disallowed status
            r2 = asyncio.run(
                sync.record(
                    project_labels=["ロイヤルジュエル学園"],
                    task_id="S1-T1",
                    status="chat",
                    summary="雑談",
                    source_url="https://discord.com/channels/111/222/333",
                )
            )
            self.assertIsNone(r2)
            self.assertFalse(out.exists())

    def test_sanitizes_secrets_raw_logs_and_non_discord_urls(self):
        raw = "完了: 採掘UI修正 sk-ant-secret123456789012\nTraceback (most recent call last):\n  File 'a.py'"
        s = sanitize_summary(raw)
        self.assertNotIn("sk-ant-", s)
        self.assertNotIn("Traceback", s)
        self.assertIn("[REDACTED]", s)
        self.assertEqual(sanitize_source_url("https://example.com/leak?token=abc"), "")
        self.assertEqual(
            sanitize_source_url("https://discord.com/channels/1/2/3?foo=bar"),
            "https://discord.com/channels/1/2/3",
        )

    def test_dummy_single_record_strict_five_fields(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "progress.json"
            sync = ProgressSync({"progress_sync": {"enabled": True, "local_output_path": str(out)}})
            fixed_now = dt.datetime(2026, 12, 14, 3, 20, 0, tzinfo=dt.timezone(dt.timedelta(hours=9)))
            entry = asyncio.run(
                sync.record(
                    project_labels=["ロイヤルジュエル学園 〜宝石の箱庭〜"],
                    task_id="S1-T3",
                    status="waiting_approval",
                    summary="Sprint 1 計画の承認待ち\n(生ログや2行目以降は記録されない)",
                    source_url="https://discord.com/channels/1234567890/2345678901/3456789012",
                    now=fixed_now,
                )
            )
            self.assertIsNotNone(entry)
            self.assertTrue(out.exists())
            doc = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(
                set(doc["latest"].keys()),
                {"updated_at", "task_id", "status", "summary", "source_url"},
            )
            self.assertEqual(len(doc["items"]), 1)
            self.assertEqual(doc["latest"]["task_id"], "S1-T3")
            self.assertEqual(doc["latest"]["status"], "waiting_approval")
            self.assertEqual(doc["latest"]["summary"], "Sprint 1 計画の承認待ち")
            self.assertEqual(
                doc["latest"]["source_url"],
                "https://discord.com/channels/1234567890/2345678901/3456789012",
            )


if __name__ == "__main__":
    unittest.main()
