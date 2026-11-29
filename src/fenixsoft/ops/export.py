#!/usr/bin/env python3
"""export — a portable zip of the repo that a fresh agent can open and run.

The repository already states the policy: **source and intent travel, media
does not**. This op turns that policy into one archive:

    fenix export                       # dist/fenix-<version>-<stamp>.zip
    fenix export --out /tmp/fenix.zip
    fenix export --with-media          # + footage/VO/music/SFX (big)
    fenix export --dry-run             # plan and size, write nothing
    fenix export --json

The default (agent) mode is the git working tree — tracked plus untracked,
non-ignored files — with media, renders, caches and the machine-local config
removed. That is exactly what a clone plus a local `git add -A` would carry,
so the archive can seed a new checkout without shipping 900 MB of `.venv`.

`--with-media` is the hand-off mode: it walks the tree instead of asking git and
keeps footage, voiceovers, music beds and SFX samples so another machine can
render the same projects. Renders, environments and caches still stay out.

Every archive contains `EXPORT_MANIFEST.json` and `EXPORT_README.md` inside a
single top-level `fenix-<version>/` folder, so `unzip` can never spray files
into the current directory.

Exit 0 = written (or dry-run planned), 1 = nothing to export / write failed.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .. import __version__, context

ROOT_NAME = f"fenix-{__version__}"

# Directories that never belong in a snapshot, at any depth. They are either
# rebuildable (env, caches), generated per render (output, dist), or VCS state.
EXCLUDE_DIRS = {
    ".git", ".venv", "venv", "env", ".cache", "output", "dist",
    "__pycache__", "node_modules", "build", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".fenix-label", ".hyperframes",
}

# Exact repo-relative files. ``pipeline.local.json`` carries Windows paths and
# personal asset locations; an export must stay portable.
EXCLUDE_FILES = {
    "config/pipeline.local.json",
    ".DS_Store",
    "Thumbs.db",
}

EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".log", ".swp", ".swo", ".tmp", ".part"}

# Excluded only in agent mode: binary media is provisioned locally. PNGs are
# NOT here because the motion textures and fonts are tracked repo assets.
MEDIA_SUFFIXES = {
    ".mp4", ".mov", ".m4v", ".webm", ".mkv",
    ".wav", ".mp3", ".m4a", ".flac", ".aiff", ".aif", ".ogg",
}

# A tracked 50-byte fixture that the unit tests need to exist.
KEEP = {"tests/fixtures/placeholder.mp4"}


def _git(root: Path, *args: str) -> str | None:
    """Run a read-only git command; ``None`` when git or the repo is absent."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _allowed(rel: Path, with_media: bool) -> bool:
    """One filter for both the git and the filesystem listing paths."""
    if any(part in EXCLUDE_DIRS for part in rel.parts[:-1]):
        return False
    posix = rel.as_posix()
    if posix in EXCLUDE_FILES:
        return False
    if posix in KEEP:
        return True
    name = rel.name
    if name == ".git" or name.startswith(".env") or name.endswith((".pem", ".key")):
        return False
    suffix = rel.suffix.lower()
    if suffix in EXCLUDE_SUFFIXES:
        return False
    if not with_media and suffix in MEDIA_SUFFIXES:
        return False
    return True


def _walk(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDE_DIRS)
        base = Path(dirpath)
        for name in sorted(filenames):
            yield base / name


def collect(root: Path, with_media: bool = False) -> list[Path]:
    """Every file the archive should carry, sorted, with duplicates removed.

    Agent mode trusts ``.gitignore`` through git so a new ignore rule does not
    need a second list. With media (or outside a git repo) it falls back to a
    filesystem walk with the same hard exclusions.
    """
    root = Path(root).resolve()
    found: list[Path] = []
    if not with_media:
        listed = _git(root, "ls-files", "-z", "--cached", "--others",
                      "--exclude-standard")
        if listed is not None:
            found = [root / rel for rel in listed.split("\0") if rel]
    if not found:
        found = list(_walk(root))

    seen: set[Path] = set()
    out: list[Path] = []
    for path in found:
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        if not path.is_file() or not _allowed(rel, with_media):
            continue
        key = rel.as_posix()
        if key in seen:
            continue
        seen.add(key)
        out.append(path)
    out.sort(key=lambda p: p.relative_to(root).as_posix())
    return out


def source_info(root: Path) -> dict | None:
    """The commit the snapshot came from, or ``None`` outside a git repo."""
    commit = _git(root, "rev-parse", "--short", "HEAD")
    if commit is None:
        return None
    status = _git(root, "status", "--porcelain") or ""
    return {
        "branch": (_git(root, "rev-parse", "--abbrev-ref", "HEAD") or "").strip(),
        "commit": commit.strip(),
        "subject": (_git(root, "log", "-1", "--pretty=%s") or "").strip(),
        "dirty": bool(status.strip()),
    }


def _human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _readme(mode: str, files: list[Path], root: Path, created: str,
            archive_name: str) -> str:
    included = sorted({p.relative_to(root).parts[0] for p in files
                       if p.relative_to(root).parts})
    media = ("Footage, voiceovers, music beds and SFX samples ARE included, so "
             "this export can render the same projects on another machine."
             if mode == "with-media" else
             "Media is NOT included (footage, voiceovers, music beds, SFX "
             "samples). Provision it locally; `fenix job` lists what a project "
             "still needs.")
    return f"""# Fenix agent export

Portable snapshot of the video pipeline (`fenix {__version__}`), created
{created}. It carries the source, project intent, docs and tracked assets — not
renders, caches or Python environments.

## Unpack and run

```bash
unzip {archive_name}
cd {ROOT_NAME}
bash tools/setup_wsl.sh      # .venv + requirements (ffmpeg must already exist)
./fenix doctor               # resolved paths + environment
./fenix test                 # fast unit tests
./fenix job <project>        # the state card for a piece
```

Open `AGENTS.md` before touching a project: it is the contract for the loop
(brief → storyboard → assets → edit/motion → review → deliver), the command
surface and the gate you must pass. `docs/architecture.md` is the map.

## What is inside

{", ".join(included)}

## What is outside

- `output/` renders and `.cache/` model/ASR data.
- `.venv/`, `build/`, `dist/` and `__pycache__/`.
- `.git/` history, `config/pipeline.local.json` and any `.env`/key material.
- {media}

## First commands

1. `./fenix doctor` — confirm ffmpeg, fonts, GSAP and the asset roots.
2. `./fenix test` — the unit suite.
3. `./fenix job <project>` — mode, missing inputs, required skills, next command.

`EXPORT_MANIFEST.json` records the file count, the source commit and the exact
exclusion rules used for this archive.
"""


def _write_text(zf: zipfile.ZipFile, name: str, text: str) -> None:
    info = zipfile.ZipInfo(name, date_time=time.localtime()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, text)


def write_archive(root: Path, files: list[Path], out: Path, *,
                  mode: str, verify: bool = True) -> dict:
    """Write a verified zip atomically; the manifest and readme go in first."""
    root = Path(root).resolve()
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    total_bytes = sum(p.stat().st_size for p in files)
    readme = _readme(mode, files, root, created, out.name)
    manifest = {
        "tool": "fenix export",
        "pipeline_version": __version__,
        "created_at": created,
        "mode": mode,
        "source": source_info(root),
        "root": ROOT_NAME,
        "file_count": len(files),
        "uncompressed_bytes": total_bytes,
        "roots": sorted({p.relative_to(root).parts[0] for p in files
                         if p.relative_to(root).parts}),
        "excluded_dirs": sorted(EXCLUDE_DIRS),
        "excluded_files": sorted(EXCLUDE_FILES),
        "excluded_suffixes": sorted(EXCLUDE_SUFFIXES),
        "media_included": mode == "with-media",
        "first_commands": [
            "bash tools/setup_wsl.sh",
            "./fenix doctor",
            "./fenix test",
            "./fenix job <project>",
        ],
    }
    payload = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=9, allowZip64=True) as zf:
            _write_text(zf, f"{ROOT_NAME}/EXPORT_MANIFEST.json", payload)
            _write_text(zf, f"{ROOT_NAME}/EXPORT_README.md", readme)
            for path in files:
                arcname = f"{ROOT_NAME}/{path.relative_to(root).as_posix()}"
                zf.write(path, arcname)
        if verify:
            with zipfile.ZipFile(tmp) as zf:
                bad = zf.testzip()
                if bad:
                    raise RuntimeError(f"corrupt entry in archive: {bad}")
                if not zf.namelist():
                    raise RuntimeError("archive is empty")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    manifest["archive"] = str(out)
    manifest["archive_bytes"] = out.stat().st_size
    return manifest


def _summary(root: Path, files: list[Path], out: Path, mode: str) -> dict:
    return {
        "out": str(out),
        "mode": mode,
        "files": len(files),
        "bytes": sum(p.stat().st_size for p in files),
        "roots": sorted({p.relative_to(root).parts[0] for p in files
                         if p.relative_to(root).parts}),
    }


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fenix export",
        description="Portable zip of the source, intent, docs and tracked "
                    "assets, ready for a fresh agent checkout.")
    parser.add_argument("--out", help="target .zip (default: dist/fenix-<version>-<stamp>.zip)")
    parser.add_argument("--with-media", action="store_true",
                        help="also include footage, voiceovers, music and SFX from input/ and assets/")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan and size without writing the zip")
    parser.add_argument("--json", action="store_true", help="machine-readable summary")
    args = parser.parse_args(argv)

    repo = Path(root).resolve() if root else context.REPO_ROOT
    mode = "with-media" if args.with_media else "agent"
    files = collect(repo, args.with_media)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if args.out:
        out = Path(args.out).expanduser()
        out = out if out.is_absolute() else Path.cwd() / out
    else:
        out = context.DIST_DIR / f"fenix-{__version__}-{stamp}.zip"
    out = out.resolve()

    # A custom --out inside the repo must not try to archive itself.
    skip = {out, out.with_name(out.name + ".part")}
    files = [p for p in files if p.resolve() not in skip]

    if not files:
        message = f"nothing to export from {repo}"
        print(f"[export] {message}", file=sys.stderr)
        return 1

    summary = _summary(repo, files, out, mode)
    if args.dry_run:
        summary["dry_run"] = True
    else:
        try:
            manifest = write_archive(repo, files, out, mode=mode)
        except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
            print(f"[export] failed: {exc}", file=sys.stderr)
            return 1
        summary.update({
            "archive_bytes": manifest["archive_bytes"],
            "source_commit": (manifest.get("source") or {}).get("commit"),
            "dirty": (manifest.get("source") or {}).get("dirty"),
            "verified": True,
        })

    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0

    print(f"export      {context.display_path(out)}  (mode: {mode})")
    print(f"files       {summary['files']} ({_human(summary['bytes'])})")
    print(f"roots       {', '.join(summary['roots'])}")
    if mode == "agent":
        print("excluded    media, output/, .venv/, .cache/, .git/, "
              "config/pipeline.local.json")
    else:
        print("excluded    output/, .venv/, .cache/, .git/, "
              "config/pipeline.local.json")
    if args.dry_run:
        print("dry-run     nothing written")
    else:
        print(f"archive     {_human(summary['archive_bytes'])}  verified")
        print(f"next        unzip {out.name} && cd {ROOT_NAME} && "
              "bash tools/setup_wsl.sh")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
