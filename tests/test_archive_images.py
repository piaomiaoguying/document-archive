#!/usr/bin/env python3
"""Pure-function tests for archive_images.py; no browser or network required."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "archive_images.py"
SPEC = importlib.util.spec_from_file_location("archive_images", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


class ArchiveImagesTests(unittest.TestCase):
    def test_normalize_removes_markdown_markup(self):
        self.assertEqual(
            MODULE.normalize("**Introduction** [details](https://example.com)  "),
            "Introductiondetails",
        )

    def test_safe_basename_keeps_readable_source_name(self):
        self.assertEqual(
            MODULE.safe_basename("https://example.com/assets/%E6%9E%B6%E6%9E%84%E7%A4%BA%E6%84%8F%E5%9B%BE.png"),
            "架构示意图",
        )
        self.assertEqual(MODULE.safe_basename("https://example.com/12345.png"), "")
        self.assertEqual(MODULE.safe_basename("https://example.com/assets/%E5%9B%BE%E7%89%87.png"), "")

    def test_strip_own_references_is_idempotent(self):
        text = (
            "Before\n"
            "![doc 文档图片 1](../图片/doc/01-abc__image.png)\n"
            "![doc 文档图片 2](../图片/doc/02-def__image.png)\n"
            "After\n"
        )
        cleaned = MODULE.strip_own_references(text, "doc")
        self.assertNotIn("文档图片", cleaned)
        self.assertIn("Before", cleaned)
        self.assertIn("After", cleaned)
        self.assertEqual(MODULE.strip_own_references(cleaned, "doc"), cleaned)

    def test_strip_old_local_image_section(self):
        text = "Body\n\n---\n## 本地文档图片\n![old](old.png)\n"
        cleaned = MODULE.strip_local_image_section(text)
        self.assertEqual(cleaned.strip(), "Body")

    def test_place_image_after_previous_text(self):
        lines = ["Introduction paragraph", "", "Following paragraph"]
        seq = [
            {"type": "T", "text": "Introduction paragraph"},
            {"type": "IMG", "src": "https://example.com/a.png"},
            {"type": "T", "text": "Following paragraph"},
        ]
        target, cursor = MODULE.place_image(lines, seq, 1, 0, set())
        self.assertEqual(target, ("after", 0))
        self.assertEqual(cursor, 1)

    def test_place_image_before_following_text_when_no_previous_anchor(self):
        lines = ["", "Following paragraph"]
        seq = [
            {"type": "IMG", "src": "https://example.com/a.png"},
            {"type": "T", "text": "Following paragraph"},
        ]
        target, cursor = MODULE.place_image(lines, seq, 0, 0, set())
        self.assertEqual(target, ("before", 1))
        self.assertEqual(cursor, 0)

    def test_cloak_fetch_conf_env_override(self):
        handle = tempfile.NamedTemporaryFile("w", suffix=".conf", delete=False)
        handle.write("/tmp/python\n")
        handle.close()
        self.addCleanup(lambda: os.unlink(handle.name))
        old = os.environ.get("CLOAK_FETCH_CONF")
        os.environ["CLOAK_FETCH_CONF"] = handle.name
        self.addCleanup(
            lambda: os.environ.__setitem__("CLOAK_FETCH_CONF", old)
            if old is not None
            else os.environ.pop("CLOAK_FETCH_CONF", None)
        )
        self.assertEqual(MODULE.cloak_fetch_conf(), Path(handle.name))

    def test_help_works_without_cloakbrowser(self):
        env = os.environ.copy()
        for key in ("CLOAK_FETCH_EXEC", "CLOAKBROWSER_PYTHON", "CLOAK_FETCH_CONF"):
            env.pop(key, None)
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"],
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage:", result.stdout.lower())


if __name__ == "__main__":
    unittest.main()
