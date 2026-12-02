"""离线冒烟测试：发布一致性与 Forge processor 产物收集。"""

import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bakaxl_tool as tool
import gui


class ReleaseConsistencySmokeTest(unittest.TestCase):
    def test_gui_uses_single_version_source_and_valid_date(self):
        self.assertEqual(gui._APP_VERSION(), tool.TOOL_VERSION)
        self.assertRegex(gui.BUILD_DATE, r"^\d{4}\.\d{2}\.\d{2}$")

    def test_current_release_entry_is_synchronized(self):
        entry = f"{gui.BUILD_DATE}  V{tool.TOOL_VERSION}"
        documents = {
            "GUI 读我": gui.README_TEXT,
            "README": (ROOT / "README.md").read_text(encoding="utf-8"),
            "Release 正文": (ROOT / ".github" / "release-notes.md").read_text(encoding="utf-8"),
        }
        for name, text in documents.items():
            with self.subTest(document=name):
                self.assertIn(entry, text)

    def test_project_header_is_synchronized(self):
        self.assertTrue(gui.README_TEXT.startswith(gui.README_HEADER + "\n\n"))
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        release = (ROOT / ".github" / "release-notes.md").read_text(encoding="utf-8")
        for line in gui.README_HEADER.splitlines():
            with self.subTest(line=line):
                self.assertIn(line, readme)
                self.assertIn(line, release)


class ForgeProcessorSmokeTest(unittest.TestCase):
    MC_VERSION = "1.20.1"
    LOADER_VERSION = "47.4.20"
    MCP_VERSION = "20230612.114412"

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="bakaxl-smoke-")
        self.root = Path(self._temp.name)
        self.bxl = tool.BakaXLPaths.from_root(self.root / ".BakaXL")
        self.meta = self.root / "forge.json"
        self.meta.write_text(json.dumps({
            "arguments": {"game": ["--fml.mcpVersion", self.MCP_VERSION]},
        }), encoding="utf-8")
        self.plan = tool.CorePlan(
            mc_version=self.MC_VERSION,
            loader_type="forge",
            loader_version=self.LOADER_VERSION,
        )
        versioned = f"{self.MC_VERSION}-{self.MCP_VERSION}"
        client = f"libraries/net/minecraft/client/{versioned}/client-{versioned}"
        mcp = f"libraries/de/oceanlabs/mcp/mcp_config/{versioned}/mcp_config-{versioned}"
        self.required = [
            f"{client}-srg.jar",
            f"{client}-slim.jar",
            f"{client}-extra.jar",
            f"{mcp}.zip",
            f"{mcp}-mappings.txt",
        ]

    def tearDown(self):
        self.plan.cleanup()
        self._temp.cleanup()

    def collect(self, allow_downloads):
        tool._collect_forge_processor_files(
            self.bxl,
            self.meta,
            self.plan,
            self.MC_VERSION,
            self.LOADER_VERSION,
            allow_downloads,
            lambda _: None,
        )

    def test_missing_processor_files_make_plan_incomplete(self):
        self.collect(allow_downloads=False)
        self.assertEqual(set(self.plan.missing), set(self.required))
        self.assertEqual(self.plan.entries, [])
        self.assertEqual(self.plan.temp_dirs, [])

    def test_generated_files_become_core_entries_and_are_cleaned_up(self):
        generated = self.root / "generated"
        for rel in self.required:
            path = generated / "client" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"processor-output")

        with patch.object(tool, "_run_forge_processor", return_value=generated) as run:
            self.collect(allow_downloads=True)
            run.assert_called_once()

        self.assertEqual(self.plan.missing, [])
        self.assertEqual({entry.target_rel for entry in self.plan.entries}, set(self.required))
        self.assertEqual(self.plan.temp_dirs, [generated])
        for entry in self.plan.entries:
            self.assertTrue(entry.source_path.is_file())

        self.plan.cleanup()
        self.assertFalse(generated.exists())

    def test_processor_failure_is_reported_as_missing(self):
        with patch.object(tool, "_run_forge_processor", side_effect=RuntimeError("offline")):
            self.collect(allow_downloads=True)
        self.assertEqual(set(self.plan.missing), set(self.required))
        self.assertTrue(any("offline" in warning for warning in self.plan.warnings))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-version", help="CI 传入 tag，校验与 TOOL_VERSION 一致")
    args, remaining = parser.parse_known_args()
    if args.expected_version:
        expected = args.expected_version.removeprefix("v").removeprefix("V")
        if tool.TOOL_VERSION != expected:
            raise SystemExit(
                f"版本不一致：tag={args.expected_version}, TOOL_VERSION={tool.TOOL_VERSION}"
            )
    unittest.main(argv=[sys.argv[0], *remaining])
