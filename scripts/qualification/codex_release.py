"""Resolve an official stable release and optionally activate a verified Linux pair."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from artifacts import verify

UPSTREAM = "https://api.github.com/repos/openai/codex/releases/latest"
BINARIES = (("cli", "codex"), ("host", "codex-code-mode-host"))
VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"


def version_key(version):
    if not re.fullmatch(VERSION, version):
        raise ValueError("Expected a stable Codex release version")
    return tuple(map(int, version.split(".")))


def latest_release(reference, known, *, windows=False):
    # Resolve on every online run. Never fall back to a cached answer or an
    # unverified URL from release metadata. Download URLs are built locally.
    raw = subprocess.check_output([
        "curl", "-q", "-fsSL", "--proto", "=https", "--retry", "3", "--max-time", "60",
        "-H", "Cache-Control: no-cache", UPSTREAM,
    ])
    data = json.loads(raw)
    tag = data.get("tag_name", "")
    if (data.get("prerelease") is not False or data.get("draft") is not False
            or not isinstance(tag, str) or not tag.startswith("rust-v")):
        raise ValueError("Expected an official stable Codex CLI release")
    version = tag.removeprefix("rust-v")
    if version_key(version) < version_key(reference):
        raise ValueError("Upstream returned an older release than the verified reference")
    release = {} if windows else known.get(version, {}).copy()
    for key, binary in BINARIES:
        name = binary + ("-x86_64-pc-windows-msvc.exe" if windows else "-x86_64-unknown-linux-musl.tar.gz")
        assets = [item for item in data["assets"] if item["name"] == name]
        if len(assets) != 1 or not re.fullmatch(r"sha256:[a-f0-9]{64}", assets[0].get("digest") or ""):
            raise ValueError(f"Missing or ambiguous release digest for {name}")
        digest = assets[0]["digest"].split(":")[1]
        field = key if windows else key + "_archive"
        if field in release and digest != release[field]:
            raise ValueError(f"Published digest changed for {name}")
        release[field] = digest
    return version, release


def activate(root, version, source, release):
    """Atomically switch a private, opt-in runtime. Never modify a system CLI."""
    import fcntl

    target = "rust-v" + version
    version_key(version)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError("Use an owner-only runtime directory (mode 0700)")
    current = root / "current"
    # Serialize promotion, including the no-downgrade check. A reader sees one
    # complete pair and old paths remain usable by already running processes.
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if current.is_symlink():
            old = os.readlink(current)
            if not old.startswith("rust-v") or version_key(old[6:]) > version_key(version):
                raise ValueError("Refusing an unmanaged runtime or a downgrade")
        elif current.exists():
            raise ValueError("Refusing to replace an unmanaged current path")
        destination = root / target
        if destination.is_symlink():
            raise ValueError("Unexpected runtime symlink")
        with tempfile.TemporaryDirectory(dir=root) as scratch:
            staging = Path(scratch) / target
            staging.mkdir(mode=0o700)
            for key, binary in BINARIES:
                shutil.copyfile(source / binary, staging / binary)
                verify(staging / binary, release[key])
                (staging / binary).chmod(0o500)
            if destination.exists():
                if {p.name for p in destination.iterdir()} != {b for _, b in BINARIES}:
                    raise ValueError("Unrecognized runtime directory")
                for key, binary in BINARIES:
                    verify(destination / binary, release[key])
                    if not os.access(destination / binary, os.X_OK):
                        raise ValueError("Existing runtime binary is not executable")
            else:
                staging.rename(destination)
            link = Path(scratch) / "current"
            link.symlink_to(target, target_is_directory=True)
            link.replace(current)
    finally:
        os.close(fd)
    return current / "codex"
