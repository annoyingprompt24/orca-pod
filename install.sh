#!/bin/sh
# Install Orca Pod on macOS or Linux:
#   curl -fsSL https://raw.githubusercontent.com/annoyingprompt24/orca-pod/main/install.sh | sh
# Installs the latest release into a per-user folder (no sudo) and adds an `orcapod` command (plus the short alias `orch`) to ~/.local/bin.
# Re-running it installs the latest release again. Orca Pod then updates itself from the overview.
set -eu

REPO="${ORCH_REPO:-annoyingprompt24/orca-pod}"
API="${ORCH_UPDATE_API:-https://api.github.com}"
case "$(uname -s)" in
  Darwin) APP="${ORCH_APP_DIR:-$HOME/Library/Application Support/orca-pod/app}" ;;
  *)      APP="${ORCH_APP_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/orca-pod/app}" ;;
esac
BIN="${ORCH_BIN_DIR:-$HOME/.local/bin}"

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    PY="$(command -v "$c")"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Orca Pod needs Python 3.10 or newer. Install it (macOS: https://www.python.org/downloads/ ;" >&2
  echo "Linux: your package manager, e.g. sudo apt install python3) and run this again." >&2
  exit 1
fi

echo "Installing Orca Pod from github.com/$REPO into $APP"
mkdir -p "$APP" "$BIN"
ORCH_REPO="$REPO" ORCH_API="$API" ORCH_APP="$APP" "$PY" -I - <<'PYEOF'
import hashlib, json, os, re, shutil, sys, tempfile, urllib.request, zipfile
from pathlib import Path

repo, api, app = os.environ["ORCH_REPO"], os.environ["ORCH_API"].rstrip("/"), Path(os.environ["ORCH_APP"])
def get(url, accept="application/vnd.github+json"):
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "orca-pod-installer"})
    return urllib.request.urlopen(req, timeout=120)
try:
    rel = json.load(get(f"{api}/repos/{repo}/releases/latest"))
except Exception as e:
    sys.exit(f"could not read the latest release of {repo}: {e}")
tag = rel["tag_name"]
version = tag.lstrip("v")
if not re.match(r"^\d+\.\d+\.\d+$", version):
    sys.exit(f"unexpected release tag {tag}")
assets = {a["name"]: a["browser_download_url"] for a in rel.get("assets", [])}
zname = f"orca-pod-{version}.zip"
if zname not in assets or "SHA256SUMS" not in assets:
    sys.exit(f"release {tag} is missing {zname} or SHA256SUMS")
with tempfile.TemporaryDirectory() as d:
    z = Path(d) / zname
    with get(assets[zname], "application/octet-stream") as r, z.open("wb") as f:
        shutil.copyfileobj(r, f)
    sums = get(assets["SHA256SUMS"], "application/octet-stream").read().decode()
    want = next((l.split()[0] for l in sums.splitlines() if l.strip().endswith(zname)), "")
    if not want or hashlib.sha256(z.read_bytes()).hexdigest() != want.lower():
        sys.exit("download does not match its SHA256 checksum; nothing was installed")
    dest = app / "versions" / version
    tmp = Path(tempfile.mkdtemp(dir=app))
    with zipfile.ZipFile(z) as zf:
        for m in zf.infolist():
            t = (tmp / m.filename).resolve()
            if tmp.resolve() not in t.parents and t != tmp.resolve():
                sys.exit(f"unsafe path in release zip: {m.filename}")
        zf.extractall(tmp)
    (app / "versions").mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    os.replace(tmp, dest)
cur = app / "current"
if cur.exists() and cur.read_text().strip() != version:
    (app / "previous").write_text(cur.read_text())
cur.write_text(version + "\n")
shutil.copyfile(dest / "launcher.py", app / "launcher.py")
print(f"installed Orca Pod {version}")
PYEOF

for cmd in orcapod orch; do
  cat > "$BIN/$cmd" <<EOF
#!/bin/sh
exec "$PY" "$APP/launcher.py" "\$@"
EOF
  chmod +x "$BIN/$cmd"
done

case ":$PATH:" in
  *":$BIN:"*) echo "Done. Run: orcapod" ;;
  *) echo "Done. $BIN is not on your PATH; add it (e.g. in ~/.profile or fish_add_path $BIN), then run: orcapod" ;;
esac
