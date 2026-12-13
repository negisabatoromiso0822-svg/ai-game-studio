"""Unit tests for studio/context_selector.py."""
from __future__ import annotations

import unittest
from pathlib import Path

from studio.context_selector import (
    build_project_overview,
    is_unity_project,
    scan_unity_sources,
    select_relevant_files,
)


class ContextSelectorUnitTests(unittest.TestCase):
    def test_scan_and_select_on_royal_jewel_academy(self):
        rja = Path(r"c:\Users\syou4\RoyalJewelAcademy")
        if not rja.exists():
            self.skipTest("RoyalJewelAcademy not present")

        self.assertTrue(is_unity_project(rja))
        entries = scan_unity_sources(rja)
        self.assertGreater(len(entries), 30)
        # Ensure TutorialInfo / TextMesh Pro are skipped
        self.assertFalse(any("TutorialInfo" in e.rel_path for e in entries))
        self.assertFalse(any("TextMesh Pro" in e.rel_path for e in entries))

        overview = build_project_overview(rja)
        self.assertIn("6000.6.9f1", overview)
        self.assertIn("MiningManager.cs", overview)

        selected, snap = select_relevant_files(
            rja,
            query="MiningManager の採掘バランス調整と MiningInventory のバグ修正",
            max_chars=30000,
        )
        self.assertTrue(any("MiningManager.cs" in p for p in selected))
        self.assertTrue(any("MiningInventory.cs" in p for p in selected))
        self.assertLessEqual(len(snap), 45000)


if __name__ == "__main__":
    unittest.main()
