"""Freeze local source and independently compare release paths and bytes."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
SLUG = "scriptorium-ai-provider-for-codex"
PROBE = Path("sidecar/scripts/offline-tool-surface-probe")
HARNESS = Path("scripts/qualification")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(path, expected):
    if path.is_symlink() or not path.is_file() or sha256(path) != expected:
        raise ValueError(f"Missing or incorrect SHA-256: {path}")


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def fetch(path, url, digest, offline):
    """Never execute, install or unpack a partial download or a stale cached input."""
    if not path.exists() and not offline:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as temp:
            partial = Path(temp) / "download"
            subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--retry", "3",
                            "--max-time", "600", "-o", partial, url], check=True)
            verify(partial, digest)
            partial.replace(path)
    verify(path, digest)
    return path


def manifest(root):
    return {p.relative_to(root).as_posix(): sha256(p) for p in sorted(root.rglob("*")) if p.is_file()}


def write_manifest(path, files):
    path.write_text("".join(f"{digest}  {name}\n" for name, digest in files.items()), encoding="utf-8")


def git(*args, env=None):
    return subprocess.check_output(["git", "-c", "core.autocrlf=input", "-c", "core.safecrlf=false", "-c", "core.filemode=false",
                                    *args], cwd=ROOT, env=env)


def export(tree, destination, archive, timestamp, env=None):
    git("-c", "core.autocrlf=false", "archive", "--format=tar", "--mtime=@" + timestamp,
        "--output", str(archive), tree, env=env)
    with tarfile.open(archive) as tar:
        if any(not (member.isfile() or member.isdir()) for member in tar):
            raise ValueError("Expected plain files and directories in the source tree")
        tar.extractall(destination, filter="data")


def freeze(temp, out):
    """Read the checkout without writing the user's index, objects, refs or files."""
    revision = git("rev-parse", "HEAD").decode().strip()
    timestamp = git("show", "-s", "--format=%ct", revision).decode().strip()
    objects = temp / "objects"
    objects.mkdir()
    original = git("rev-parse", "--path-format=absolute", "--git-path", "objects").decode().strip()
    env = dict(os.environ, GIT_INDEX_FILE=str(temp / "index"), GIT_OBJECT_DIRECTORY=str(objects),
               GIT_ALTERNATE_OBJECT_DIRECTORIES=original)
    git("read-tree", revision, env=env)
    git("add", "-u", "--", ".", env=env)
    # Allow running before the new harness has been committed. Never add arbitrary
    # local notes, credentials or untracked files to the Docker context or ZIP.
    extras = [HARNESS / name for name in (
        "artifacts.py", "codex_release.py", "run.py", "test_runner.py", "inputs.json", "Dockerfile", "site.sh",
        "registry.php", "fixture.php", "consumers.php", "features.php", "checks.sh", "bridge.py",
        "browser.Dockerfile", "browser.sh", "browser.php", "browser.js", "browser-setup.php", "workflows.php",
    )] + [PROBE / name for name in (
        "releases.json", "interfaces.py", "sdk-lock.json", "sdk_clients.py", "sdk_client.mjs", "fixture-tls.sh", "delivery.py",
    )] + [Path("docs/compatibility-2026-12-20.md")] + [Path(name) for name in (
        # Workspace and image editing candidate files, named one by one until committed.
        "src/Workspace/DecisionCodec.php", "src/Workspace/History.php", "src/Workspace/Integration.php",
        "src/Workspace/ConversationLock.php", "src/Workspace/InputTooLarge.php", "src/Workspace/RequestAttempt.php",
        "src/Workspace/ModelClient.php", "src/Workspace/Policy.php", "src/Workspace/Round.php", "src/Workspace/ToolSet.php",
        "src/Provider/WorkflowCapabilities.php", "src/Provider/ImageEditing.php", "src/Provider/LegacyImageGenerationAbility.php",
        "src/Models/ImageReference.php", "src/Models/ImageReferenceException.php",
        "sidecar/app/image_edit.py", "sidecar/scripts/image-edit-requirements.lock",
        "scripts/test-image-edit.php", "scripts/test-workspace.php",
        "sidecar/scripts/test-image-edit.py", "sidecar/scripts/test-workspace.py",
    )]
    git("add", "--", *(str(p) for p in extras if (ROOT / p).is_file()), env=env)
    tree = git("write-tree", env=env).decode().strip()
    patch = out / "source.patch"
    patch.write_bytes(git("diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", revision, env=env))
    source = temp / "source"
    export(tree, source, temp / "source.tar", timestamp, env)
    # Run the LF copy of the repository guard against the original checkout (also on WSL),
    # read through the candidate index: an untracked release file outside the explicit
    # extras above would be silently missing from the candidate, so it still fails.
    git_dir = git("rev-parse", "--absolute-git-dir").decode().strip()
    subprocess.run(["bash", "scripts/check-untracked-release-paths.sh"], check=True, cwd=source,
                   env=dict(env, GIT_DIR=git_dir, GIT_WORK_TREE=str(ROOT)))
    write_manifest(out / "source.sha256", manifest(source))
    save(out / "source.json", {"revision": revision, "tree": tree, "timestamp": int(timestamp),
                               "patch_sha256": sha256(patch), "manifest_sha256": sha256(out / "source.sha256")})
    return source


def verify_zip(package, source, output):
    """Independent release allowlist. A passing build alone is insufficient."""
    expected = {name: digest for name, digest in manifest(source).items()
                if name in ("LICENSE", "readme.txt", f"{SLUG}.php", "uninstall.php")
                or (name.startswith(("assets/", "src/", "languages/", "sidecar/"))
                    and not name.startswith("sidecar/scripts/") and not name.endswith(".test.mjs"))}
    prefix = f"{SLUG}/"
    actual = {}
    names = set()
    with zipfile.ZipFile(package) as archive:
        for item in archive.infolist():
            name = item.filename
            key = name.casefold().rstrip("/")
            if (key in names or not name.startswith(prefix) or "\\" in name
                    or any(p in ("", ".", "..") for p in name.rstrip("/").split("/"))
                    or stat.S_ISLNK(item.external_attr >> 16)):
                raise ValueError(f"Unsafe or duplicate ZIP member: {name}")
            names.add(key)
            path = name[len(prefix):]
            if item.is_dir():
                if path and not any(f.startswith(path) for f in expected):
                    raise ValueError(f"Unexpected ZIP directory: {name}")
                continue
            if path not in expected or item.file_size != (source / path).stat().st_size:
                raise ValueError(f"Unexpected ZIP file or size: {name}")
            actual[path] = hashlib.sha256(archive.read(item)).hexdigest()
    if expected != actual:
        raise ValueError(f"Missing or changed ZIP files: {sorted(k for k in expected if actual.get(k) != expected[k])}")
    write_manifest(output, expected)
    return {"file": package.name, "sha256": sha256(package), "bytes": package.stat().st_size,
            "files": len(actual), "manifest_sha256": sha256(output)}


def codex_assets(cache, dest, version, release, offline, bundled_models=None):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Invalid Codex release")
    dest.mkdir()
    url = f"https://github.com/openai/codex/releases/download/rust-v{version}"
    for key, binary in (("cli", "codex"), ("host", "codex-code-mode-host")):
        member = f"{binary}-x86_64-unknown-linux-musl"
        name = f"{member}.tar.gz"
        archive = fetch(cache / version / name, f"{url}/{name}", release[key + "_archive"], offline)
        with tarfile.open(archive) as tar:
            info = tar.getmember(member)
            if not info.isfile():
                raise ValueError(f"Expected a regular file: {member}")
            with tar.extractfile(info) as stream, (dest / binary).open("xb") as out:
                shutil.copyfileobj(stream, out)
        # New releases are authenticated by the two publisher archive digests.
        # Retain the extracted file hashes for the separate offline probe.
        if key not in release and not offline:
            release[key] = sha256(dest / binary)
        verify(dest / binary, release[key])
        (dest / binary).chmod(0o755)
    if "models" not in release and not offline and bundled_models:
        path = dest / "models.json"
        path.write_bytes(bundled_models(dest))
        catalog = json.loads(path.read_bytes())
        if not isinstance(catalog.get("models"), list) or not catalog["models"]:
            raise ValueError("Codex returned no bundled models")
        release["models"] = sha256(path)
        release["catalog_source"] = "verified CLI debug models --bundled"
        return
    models_url = f"https://raw.githubusercontent.com/openai/codex/{release['commit']}/codex-rs/models-manager/models.json"
    models = fetch(cache / version / "models.json", models_url, release["models"], offline)
    shutil.copyfile(models, dest / "models.json")
    verify(dest / "models.json", release["models"])
