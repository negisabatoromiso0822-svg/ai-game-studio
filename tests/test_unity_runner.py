"""Unit tests for studio/unity_runner.py."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from studio.unity_runner import (
    UnityReport,
    check_and_clean_lock,
    find_unity_editor,
    parse_editor_log,
    parse_nunit_xml,
    read_project_unity_version,
)


class UnityRunnerUnitTests(unittest.TestCase):
    def test_parse_editor_log_extracts_cs_errors_and_exceptions(self):
        sample_log = """
Initialize engine version: 6000.6.9f1
Assets/Scripts/Mining/MiningManager.cs(42,15): error CS1002: ; expected
Assets/Scripts/Mining/MiningManager.cs(42,15): error CS1002: ; expected
Assets/Scripts/Core/Story/AcademyEventDirector.cs(108,9): error CS0103: The name 'foo' does not exist in the current context
Some normal log line
NullReferenceException: Object reference not set to an instance of an object
  at MiningManager.Update () [0x00010] in Assets/Scripts/Mining/MiningManager.cs:55
  at UnityEngine.MonoBehaviour.Invoke () (at <abc>:0)

Scripts have compiler errors.
"""
        c_errs, excs, warns = parse_editor_log(sample_log)
        self.assertEqual(len(c_errs), 2)
        self.assertIn("error CS1002", c_errs[0])
        self.assertIn("error CS0103", c_errs[1])
        self.assertEqual(len(excs), 1)
        self.assertIn("NullReferenceException", excs[0])
        self.assertIn("MiningManager.Update", excs[0])
        # Since compile_errors is non-empty, fatal marker shouldn't duplicate warning
        self.assertEqual(warns, [])

    def test_parse_nunit_xml(self):
        xml = """<?xml version="1.0" encoding="utf-8"?>
<test-run total="3" passed="2" failed="1" skipped="0">
  <test-suite name="EditMode">
    <test-case fullname="Tests.PassA" result="Passed" />
    <test-case fullname="Tests.PassB" result="Passed" />
    <test-case fullname="Tests.FailC" result="Failed">
      <failure>
        <message><![CDATA[Expected: 10, But was: 0]]></message>
        <stack-trace><![CDATA[at Tests.FailC () in Assets/Tests/EditMode/Sample.cs:20]]></stack-trace>
      </failure>
    </test-case>
  </test-suite>
</test-run>
"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "results.xml"
            p.write_text(xml, encoding="utf-8")
            total, passed, failed, skipped, failures = parse_nunit_xml(p)
            self.assertEqual((total, passed, failed, skipped), (3, 2, 1, 0))
            self.assertEqual(len(failures), 1)
            self.assertIn("Tests.FailC", failures[0])
            self.assertIn("Expected: 10", failures[0])

    def test_report_summary_pass_and_fail(self):
        ok_rep = UnityReport(stage="compile", returncode=0, duration_sec=4.2)
        self.assertTrue(ok_rep.ok)
        self.assertIn("✅ PASS", ok_rep.summary())

        ng_rep = UnityReport(
            stage="compile",
            returncode=1,
            duration_sec=12.5,
            compile_errors=["Assets/A.cs(1,1): error CS0103: nope"],
        )
        self.assertFalse(ng_rep.ok)
        self.assertIn("❌ FAIL", ng_rep.summary())
        self.assertIn("CS0103", ng_rep.summary())

    def test_stale_lockfile_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            lock = proj / "Temp" / "UnityLockfile"
            lock.parent.mkdir(parents=True)
            lock.write_text("", encoding="utf-8")
            can_run, msg = check_and_clean_lock(proj)
            self.assertTrue(can_run)
            self.assertFalse(lock.exists())
            self.assertIn("削除", msg)

    def test_detect_real_royal_jewel_academy_editor(self):
        rja = Path(r"c:\Users\syou4\RoyalJewelAcademy")
        if rja.exists():
            ver = read_project_unity_version(rja)
            self.assertEqual(ver, "6000.6.9f1")
            exe = find_unity_editor(rja)
            self.assertTrue(exe.exists())
            self.assertIn("6000.6.9f1", str(exe))


if __name__ == "__main__":
    unittest.main()
