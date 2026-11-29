from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from fenixsoft.ops import export


def write(path: Path, text: str = "x", mode: int | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mode is not None:
        path.chmod(mode)
    return path


class ExportTreeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.wanted = {
            "AGENTS.md": write(self.root / "AGENTS.md", "# contract"),
            "fenix": write(self.root / "fenix", "#!/bin/sh", mode=0o755),
            "src/fenixsoft/x.py": write(self.root / "src/fenixsoft/x.py"),
            "config/pipeline.json": write(self.root / "config/pipeline.json", "{}"),
            "assets/fonts/a.ttf": write(self.root / "assets/fonts/a.ttf"),
            "input/p/brief.json": write(self.root / "input/p/brief.json", "{}"),
            "tests/fixtures/placeholder.mp4": write(
                self.root / "tests/fixtures/placeholder.mp4", "fixture"),
        }
        self.media = {
            "assets/music/track.wav": write(self.root / "assets/music/track.wav"),
            "input/p/clips/a.mp4": write(self.root / "input/p/clips/a.mp4"),
        }
        self.excluded = {
            "config/pipeline.local.json": write(
                self.root / "config/pipeline.local.json", "{}"),
            "output/p/run/final.mp4": write(self.root / "output/p/run/final.mp4"),
            ".venv/bin/python": write(self.root / ".venv/bin/python"),
            ".cache/model.bin": write(self.root / ".cache/model.bin"),
            "dist/old.zip": write(self.root / "dist/old.zip"),
            "notes.log": write(self.root / "notes.log"),
            ".env": write(self.root / ".env", "SECRET=1"),
            "key.pem": write(self.root / "key.pem"),
            "node_modules/x.js": write(self.root / "node_modules/x.js"),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def rel(self, paths):
        return {p.relative_to(self.root).as_posix() for p in paths}

    def test_agent_mode_keeps_source_and_intent(self):
        got = self.rel(export.collect(self.root))
        for name in self.wanted:
            self.assertIn(name, got)
        self.assertNotIn("config/pipeline.local.json", got)

    def test_agent_mode_drops_media_renders_and_environment(self):
        got = self.rel(export.collect(self.root))
        for name in (*self.media, *self.excluded):
            self.assertNotIn(name, got)

    def test_agent_mode_keeps_the_tracked_test_fixture(self):
        self.assertIn("tests/fixtures/placeholder.mp4",
                      self.rel(export.collect(self.root)))

    def test_with_media_keeps_footage_and_audio(self):
        got = self.rel(export.collect(self.root, with_media=True))
        for name in (*self.media, *self.wanted):
            self.assertIn(name, got)
        for name in ("output/p/run/final.mp4", ".venv/bin/python",
                     "config/pipeline.local.json", ".env", "node_modules/x.js"):
            self.assertNotIn(name, got)


class ExportArchiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for name in ("AGENTS.md", "fenix", "src/a.py", "config/pipeline.json",
                     "input/p/brief.json", "input/p/clips/a.mp4"):
            write(self.root / name, name)
        self.files = export.collect(self.root)
        self.out = self.root / "dist" / "fenix-test.zip"

    def tearDown(self):
        self.tmp.cleanup()

    def test_archive_has_one_root_manifest_and_readme(self):
        export.write_archive(self.root, self.files, self.out, mode="agent")
        with zipfile.ZipFile(self.out) as zf:
            names = zf.namelist()
            roots = {n.split("/", 1)[0] for n in names}
            self.assertEqual(roots, {export.ROOT_NAME})
            manifest = json.loads(zf.read(
                f"{export.ROOT_NAME}/EXPORT_MANIFEST.json"))
            readme = zf.read(f"{export.ROOT_NAME}/EXPORT_README.md").decode()
        self.assertEqual(manifest["mode"], "agent")
        self.assertFalse(manifest["media_included"])
        self.assertEqual(manifest["file_count"], len(self.files))
        self.assertIn("Unpack and run", readme)
        self.assertIn("Media is NOT included", readme)
        self.assertNotIn("input/p/clips/a.mp4", names)

    def test_with_media_archive_carries_the_clip(self):
        files = export.collect(self.root, with_media=True)
        export.write_archive(self.root, files, self.out, mode="with-media")
        with zipfile.ZipFile(self.out) as zf:
            self.assertIn(f"{export.ROOT_NAME}/input/p/clips/a.mp4",
                          zf.namelist())
            manifest = json.loads(zf.read(
                f"{export.ROOT_NAME}/EXPORT_MANIFEST.json"))
        self.assertTrue(manifest["media_included"])

    def test_executable_bit_survives(self):
        (self.root / "fenix").chmod(0o755)
        files = export.collect(self.root)
        export.write_archive(self.root, files, self.out, mode="agent")
        with zipfile.ZipFile(self.out) as zf:
            mode = zf.getinfo(f"{export.ROOT_NAME}/fenix").external_attr >> 16
        self.assertEqual(mode & 0o777, 0o755)

    def test_no_part_file_is_left_behind(self):
        export.write_archive(self.root, self.files, self.out, mode="agent")
        self.assertFalse(self.out.with_name(self.out.name + ".part").exists())

    def test_dry_run_writes_nothing(self):
        out = self.root / "dist" / "dry.zip"
        buffer = StringIO()
        with redirect_stdout(buffer):
            code = export.main(
                ["--dry-run", "--json", "--out", str(out)], root=self.root)
        self.assertEqual(code, 0)
        self.assertFalse(out.exists())
        summary = json.loads(buffer.getvalue())
        self.assertTrue(summary["dry_run"])
        self.assertEqual(summary["mode"], "agent")

    def test_main_writes_a_verified_archive(self):
        out = self.root / "dist" / "agent.zip"
        buffer = StringIO()
        with redirect_stdout(buffer):
            code = export.main(["--out", str(out)], root=self.root)
        self.assertEqual(code, 0)
        self.assertTrue(out.exists())
        self.assertIn("verified", buffer.getvalue())
        with zipfile.ZipFile(out) as zf:
            self.assertIsNone(zf.testzip())


if __name__ == "__main__":
    unittest.main()
