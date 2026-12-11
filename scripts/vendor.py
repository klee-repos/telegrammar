#!/usr/bin/env python3
"""Put the built telegrammar wheel into each app, and check that every app runs the same build.

    python3 scripts/vendor.py ~/dev/trax ~/dev/zigg-tg ~/dev/quiver

An app with `deploy/gcp/vm_install.sh` (trax, zigg) gets `vendor/<wheel>` and
`vendor/telegrammar.sha256`. An app with `requirements.lock.txt` and a `deploy/gcp/sync.sh`
(quiver, a public repo) gets no wheel: its lock line names the file on the box with its hash,
`telegrammar @ file:///opt/quiver-vendor/<wheel>#sha256=<hex>`.

It stops when the wheel's version, `telegrammar.__version__` and the README disagree, when an
app already holds a different build of the same version ("Bump the version"), and when the
apps' pins differ afterwards.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOX_DIR = "/opt/quiver-vendor"


def die(text: str) -> None:
    print(text, file=sys.stderr)
    raise SystemExit(1)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wheel() -> tuple[Path, str]:
    init = (ROOT / "telegrammar" / "__init__.py").read_text()
    version = re.search(r'__version__ = "([^"]+)"', init).group(1)
    whl = ROOT / "dist" / f"telegrammar-{version}-py3-none-any.whl"
    if not whl.exists():
        die(f"no wheel {whl}. Run: python3 -m pip wheel --no-deps -w dist .")
    return whl, version


def pin_of(app: Path) -> tuple[str, str] | None:
    """(version, sha256) that an app holds now, or None."""
    lock = app / "requirements.lock.txt"
    if lock.exists() and (app / "deploy/gcp/sync.sh").exists():
        m = re.search(r"telegrammar @ file://\S+/telegrammar-([\d.]+)-py3-none-any\.whl"
                      r"#sha256=([0-9a-f]{64})", lock.read_text())
        return (m.group(1), m.group(2)) if m else None
    f = app / "vendor" / "telegrammar.sha256"
    if f.exists():
        h, name = f.read_text().split()
        m = re.search(r"telegrammar-([\d.]+)-py3", name)
        return (m.group(1), h) if m else None
    return None


def vendor(app: Path, whl: Path, version: str, hexd: str) -> None:
    old = pin_of(app)
    if old and old[0] == version and old[1] != hexd and TAGGED:
        die(f"telegrammar {version} changed (old {old[1]}, new {hexd}). Bump the version.")
    lock = app / "requirements.lock.txt"
    if lock.exists() and (app / "deploy/gcp/sync.sh").exists():
        line = f"telegrammar @ file://{BOX_DIR}/{whl.name}#sha256={hexd}"
        text = lock.read_text()
        if re.search(r"^telegrammar @ .*$", text, re.M):
            text = re.sub(r"^telegrammar @ .*$", line, text, flags=re.M)
        else:
            text = re.sub(r"^-e \.[ \t]*$", line + "\n-e .", text, count=1, flags=re.M) \
                if re.search(r"^-e \.[ \t]*$", text, re.M) else text.rstrip("\n") + "\n" + line + "\n"
        lock.write_text(text if text.endswith("\n") else text + "\n")
        print(f"{app.name}: lock -> {line}")
        return
    vdir = app / "vendor"
    vdir.mkdir(exist_ok=True)
    for f in vdir.glob("telegrammar-*.whl"):
        if f.name != whl.name:
            f.unlink()
    shutil.copy2(whl, vdir / whl.name)
    (vdir / "telegrammar.sha256").write_text(f"{hexd}  {whl.name}\n")
    print(f"{app.name}: vendor/{whl.name} {hexd[:12]}")


TAGGED = True


def main(argv: list[str]) -> int:
    global TAGGED
    whl, version = wheel()
    import subprocess
    # Before the tag, a rebuild of the same version may replace the vendored one.
    TAGGED = bool(subprocess.run(["git", "-C", str(ROOT), "tag", "-l", f"v{version}"],
                                 capture_output=True, text=True).stdout.strip())
    if f"telegrammar {version}" not in (ROOT / "CHANGELOG.md").read_text() and \
            f"## {version}" not in (ROOT / "CHANGELOG.md").read_text():
        die(f"CHANGELOG.md has no entry for {version}")
    hexd = sha(whl)
    apps = [Path(a).expanduser().resolve() for a in argv]
    for app in apps:
        vendor(app, whl, version, hexd)
    pins = {app.name: pin_of(app) for app in apps}
    if len({p for p in pins.values()}) > 1:
        die("pin mismatch: " + " ".join(f"{n}={p[0] if p else None}" for n, p in pins.items())
            + ". Run scripts/vendor.py " + " ".join(argv) + ".")
    print(f"all apps: telegrammar {version} sha256 {hexd}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
