"""Collect the licenses of everything that the packaged program contains into one file."""

import sys
from importlib import metadata
from pathlib import Path

PACKAGES = ("pillow", "mss", "sqlite-vec", "winrt-runtime", "winrt-", "typing_extensions",
            "pyinstaller")
parts = []
python_license = Path(sys.base_prefix) / "LICENSE.txt"
parts.append(f"Python {sys.version.split()[0]}\n\n{python_license.read_text(encoding='utf-8')}")
for dist in sorted(metadata.distributions(), key=lambda d: d.name.lower()):
    if not dist.name.lower().replace("_", "-").startswith(
            tuple(p.replace("_", "-") for p in PACKAGES)):
        continue
    if dist.name.lower().startswith("pyinstaller-hooks"):
        continue
    info = dist.metadata
    text = f"{dist.name} {dist.version}\nLicense: " \
           f"{info.get('License-Expression') or info.get('License') or 'see below'}\n"
    for url in [info.get("Home-page"), *(info.get_all("Project-URL") or [])]:
        if url:
            text += f"{url}\n"
    for file in dist.files or []:
        if any(word in file.name.upper() for word in ("LICENSE", "LICENCE", "COPYING", "NOTICE")):
            text += "\n" + Path(dist.locate_file(file)).read_text(encoding="utf-8",
                                                                  errors="replace")
    print(dist.name, dist.version, len(text))
    parts.append(text)
parts.append(Path(__file__).with_name("missing-licenses.txt").read_text(encoding="utf-8"))
Path(sys.argv[1]).write_text(("\n\n" + "=" * 80 + "\n\n").join(parts), encoding="utf-8")
