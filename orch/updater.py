"""Self-update from GitHub Releases.

Installed copies (from install.sh / install.ps1) live in an app folder:

    <app>/launcher.py          stable entry point the `orcapod` command runs
    <app>/current              the version to run, e.g. "0.4.0"
    <app>/previous             the version before the last update (for rollback)
    <app>/versions/<version>/  one folder per installed version (orch/ package inside)

An update downloads `orca-pod-<version>.zip` and `SHA256SUMS` from the latest release, checks the hash, unpacks the zip
into versions/<version>/, points `current` at it and restarts Orca Pod. The old version stays on disk, so rollback is
just pointing `current` back. Running from a git checkout or a pip/pipx install, it only reports new versions
and says how to upgrade.
"""

from __future__ import annotations
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import UPDATE_REPO, __version__, config

PKG = Path(__file__).resolve().parent
CHECK_EVERY = 24 * 3600
KEEP_VERSIONS = 3
VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


class UpdateError(RuntimeError):
    pass


def repo() -> str:
    return os.environ.get("ORCH_UPDATE_REPO") or UPDATE_REPO


def api_base() -> str:
    return os.environ.get("ORCH_UPDATE_API", "https://api.github.com").rstrip("/")


def parse(v: str) -> tuple[int, int, int] | None:
    m = VERSION.match((v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def app_dir() -> Path | None:
    """The managed app folder this copy runs from, or None if it is a git checkout / pip install."""
    if PKG.parent.parent.name == "versions" and (PKG.parent.parent.parent / "current").exists():
        return PKG.parent.parent.parent
    return None


def install_kind() -> str:
    if app_dir():
        return "managed"
    if (PKG.parent / ".git").exists():
        return "source"
    return "pip"


def how_to_update(kind: str) -> str:
    return {"managed": "Update now installs it and restarts Orca Pod.",
            "source": f"This copy runs from a git checkout ({PKG.parent}). Update with: git pull",
            "pip": "Installed with pip/pipx. Update with: pipx upgrade orca-pod   (or pip install --upgrade orca-pod)"}[kind]


# fetching
def _gh_ok() -> bool:
    from . import github
    return github.installed() and github.account().get("connected", False)


def _get_json(path: str) -> dict:
    """GitHub API GET. Uses the signed-in gh account when there is one (works for private repos), else HTTPS."""
    if _gh_ok() and "ORCH_UPDATE_API" not in os.environ:
        from . import github
        try:
            return json.loads(github.gh("api", path.lstrip("/"), timeout=20))
        except github.GitHubError as e:
            if "404" in str(e):
                raise UpdateError(f"no releases found for {repo()} yet") from None
            raise UpdateError(f"GitHub said: {e}") from None
        except ValueError:
            raise UpdateError("GitHub sent a reply that is not JSON") from None
    req = urllib.request.Request(f"{api_base()}{path}", headers={
        "Accept": "application/vnd.github+json", "User-Agent": "orca-pod-updater"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError(f"no releases found for {repo()} (private repo? connect GitHub first)") from None
        raise UpdateError(f"GitHub said {e.code} {e.reason}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise UpdateError(f"could not reach GitHub: {getattr(e, 'reason', e)}") from None


def _download(url: str, dest: Path, tag: str, name: str):
    req = urllib.request.Request(url, headers={"User-Agent": "orca-pod-updater", "Accept": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r, dest.open("wb") as f:
            shutil.copyfileobj(r, f)
        return
    except (urllib.error.URLError, TimeoutError, OSError):
        if not _gh_ok():
            raise UpdateError(f"could not download {name}") from None
    from . import github  # private repo: let gh authenticate the download
    github.gh("release", "download", tag, "-R", repo(), "-p", name, "-D", str(dest.parent), "--clobber", timeout=300)


# checking
def _cache_file() -> Path:
    return config.config_dir() / "update.json"


def status(force: bool = False) -> dict:
    """What is installed, what is newest, and whether this copy can update itself. Cached for a day unless force."""
    kind = install_kind()
    out = {"current": __version__, "kind": kind, "how": how_to_update(kind), "repo": repo(),
           "previous": _previous(), "auto": config.settings()["check_updates"]}
    if not repo():
        return {**out, "available": False, "error": "", "note": "No update source is set yet (UPDATE_REPO)."}
    try:
        cached = json.loads(_cache_file().read_text())
    except (OSError, ValueError):
        cached = {}
    fresh = cached.get("repo") == repo() and time.time() - cached.get("checked", 0) < CHECK_EVERY
    if force or (not fresh and out["auto"]):
        try:
            rel = _get_json(f"/repos/{repo()}/releases/latest")
            cached = {"repo": repo(), "checked": time.time(), "tag": rel.get("tag_name", ""),
                      "notes": (rel.get("body") or "")[:4000], "url": rel.get("html_url", ""),
                      "published": rel.get("published_at", ""),
                      "assets": {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}, "error": ""}
        except UpdateError as e:
            cached = {**cached, "repo": repo(), "checked": time.time(), "error": str(e)}
        config.config_dir().mkdir(parents=True, exist_ok=True)
        _cache_file().write_text(json.dumps(cached, indent=2))
    latest = parse(cached.get("tag", ""))
    newer = bool(latest and latest > parse(__version__))
    return {**out, "latest": cached.get("tag", "").lstrip("v"), "available": newer, "notes": cached.get("notes", ""),
            "url": cached.get("url", ""), "published": cached.get("published", ""), "checked": cached.get("checked", 0),
            "error": cached.get("error", ""), "can_apply": newer and kind == "managed"}


def _previous() -> str:
    app = app_dir()
    try:
        return (app / "previous").read_text().strip() if app else ""
    except OSError:
        return ""


# installing
def _safe_extract(zf: zipfile.ZipFile, dest: Path):
    root = dest.resolve()
    for m in zf.infolist():
        target = (dest / m.filename).resolve()
        if root != target and root not in target.parents:
            raise UpdateError(f"refusing unsafe path in update: {m.filename}")
    zf.extractall(dest)


def install_zip(zip_path: Path, version: str, app: Path) -> Path:
    """Unpack a release zip into app/versions/<version>/ and check it is a working Orca Pod of that version."""
    versions = app / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{version}-", dir=versions))
    try:
        with zipfile.ZipFile(zip_path) as zf:
            _safe_extract(zf, tmp)
        init = tmp / "orch" / "__init__.py"
        if not init.exists():
            raise UpdateError("the release zip does not contain the orch package")
        m = re.search(r'__version__\s*=\s*"([^"]+)"', init.read_text(encoding="utf-8"))
        if not m or m.group(1) != version:
            raise UpdateError(f"the release zip is version {m.group(1) if m else '?'}, expected {version}")
        # load it in a clean interpreter (-I: no user site-packages or cwd) to catch a broken release
        r = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                            "import orch.cli, orch.server", str(tmp)], capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise UpdateError(f"the new version failed to load: {r.stderr.strip()[-300:]}")
        final = versions / version
        if final.exists():
            shutil.rmtree(final)
        os.replace(tmp, final)
        return final
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _switch(app: Path, version: str):
    cur = (app / "current").read_text().strip()
    if cur != version:
        (app / "previous").write_text(cur + "\n")
    tmp = app / "current.tmp"
    tmp.write_text(version + "\n")
    os.replace(tmp, app / "current")
    # keep the launcher in step with the version that just went live
    launcher = app / "versions" / version / "launcher.py"
    if launcher.exists():
        shutil.copyfile(launcher, app / "launcher.py")


def _prune(app: Path):
    keep = {(app / "current").read_text().strip(), _previous()}
    vs = sorted((p for p in (app / "versions").iterdir() if p.is_dir() and parse(p.name)), key=lambda p: parse(p.name))
    for p in vs[:-KEEP_VERSIONS]:
        if p.name not in keep:
            shutil.rmtree(p, ignore_errors=True)


def apply() -> str:
    """Download, verify and install the latest release. Returns the new version; the caller restarts Orca Pod."""
    app = app_dir()
    if not app:
        raise UpdateError(how_to_update(install_kind()))
    st = status(force=True)
    if st["error"]:
        raise UpdateError(st["error"])
    if not st["available"]:
        raise UpdateError(f"already up to date ({__version__})")
    version, tag = st["latest"], f"v{st['latest']}"
    cached = json.loads(_cache_file().read_text())
    assets, zname = cached.get("assets", {}), f"orca-pod-{version}.zip"
    if zname not in assets or "SHA256SUMS" not in assets:
        raise UpdateError(f"release {tag} is missing {zname} or SHA256SUMS")
    with tempfile.TemporaryDirectory() as d:
        z, sums = Path(d) / zname, Path(d) / "SHA256SUMS"
        _download(assets["SHA256SUMS"], sums, tag, "SHA256SUMS")
        _download(assets[zname], z, tag, zname)
        want = next((line.split()[0] for line in sums.read_text().splitlines()
                     if line.strip().endswith(zname)), "")
        got = hashlib.sha256(z.read_bytes()).hexdigest()
        if not want or want.lower() != got:
            raise UpdateError("the download does not match its SHA256 checksum; not installing it")
        install_zip(z, version, app)
    _switch(app, version)
    _prune(app)
    return version


def rollback() -> str:
    app = app_dir()
    prev = _previous()
    if not app or not prev or not (app / "versions" / prev).is_dir():
        raise UpdateError("there is no previous version to go back to")
    _switch(app, prev)
    return prev


def restart_argv() -> list[str]:
    """The command that started this process (python + script or -m orch + args)."""
    argv = list(getattr(sys, "orig_argv", [])) or [sys.executable, *sys.argv]
    return [sys.executable, *argv[1:]]
