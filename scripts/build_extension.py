"""Build hush-chrome-extension.zip from chrome-extension/ (runtime files only).

    python scripts/build_extension.py [--out PATH]

The zip lists exactly the files the manifest needs, so notes and docs never ship in it.
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "chrome-extension"
DEFAULT_OUT = ROOT / "hush-chrome-extension.zip"


def runtime_files(manifest: dict) -> list[str]:
    """Every file the manifest references, plus the manifest itself."""
    files = {"manifest.json", manifest["background"]["service_worker"], manifest["action"]["default_popup"]}
    for script in manifest.get("content_scripts", []):
        files.update(script.get("js", []))
        files.update(script.get("css", []))
    files.update(manifest.get("icons", {}).values())
    files.update(manifest.get("action", {}).get("default_icon", {}).values())
    # Scripts the popup page loads.
    popup = (SRC / manifest["action"]["default_popup"]).read_text(encoding="utf-8")
    for name in ("popup.js",):
        if name in popup:
            files.add(name)
    return sorted(files)


def build(out: Path) -> list[str]:
    manifest = json.loads((SRC / "manifest.json").read_text(encoding="utf-8"))
    names = runtime_files(manifest)
    missing = [n for n in names if not (SRC / n).is_file()]
    if missing:
        raise SystemExit(f"manifest references missing files: {missing}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name in names:
            z.write(SRC / name, name)
    return names


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = ap.parse_args()
    names = build(args.out)
    print(f"wrote {args.out} ({len(names)} files)")
    for n in names:
        print("  ", n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
