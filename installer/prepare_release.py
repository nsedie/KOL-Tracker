"""Validate the frozen payload, include dependency notices and list exact uninstall paths."""
from importlib.metadata import distribution
from pathlib import Path
import json
import sys


def write_notices(folder: Path) -> None:
    notices = ["KOL Tracker | Third-party notices\n",
               (Path(sys.base_prefix) / "LICENSE.txt").read_text(encoding="utf-8")]
    packages = ("certifi charset-normalizer CTkTable customtkinter darkdetect et_xmlfile greenlet "
                "idna numpy openpyxl packaging pandas patchright pillow pyee python-dateutil "
                "requests setuptools typing-extensions tzdata urllib3 xlrd pyinstaller")
    for name in packages.split():
        package = distribution(name)
        notices.append(f"\n{'=' * 72}\n{name} {package.version}\n")
        for file in package.files or []:
            if not file.parts[0].endswith(".dist-info"):
                continue
            if file.name.lower().startswith(("license", "licence", "copying", "notice")):
                notices.append(file.locate().read_text(encoding="utf-8", errors="replace"))
    (folder / "Third-party notices.txt").write_text("\n".join(notices), encoding="utf-8")


def prepare(folder: Path, manifest: Path) -> None:
    required = [
        "KOL Tracker.exe", "_internal/assets/icon.ico", "_internal/assets/locobuzz_icon.png",
        "_internal/patchright/driver/node.exe", "_internal/patchright/driver/package/cli.js",
        "_internal/customtkinter/assets/themes/blue.json", "_internal/certifi/cacert.pem",
        "_internal/installer/team-defaults.json",
    ]
    for name in required:
        if not (folder / name).is_file():
            raise FileNotFoundError(name)
    seed = json.loads((folder / required[-1]).read_text(encoding="utf-8"))
    if set(seed) != {"brand_groups", "brand_groups_version", "excluded_keywords", "two_wheeler_only"}:
        raise ValueError("The installer requires a reviewed team keyword file.")
    write_notices(folder)
    banned = {"user_data", "facebook_user_data", "scan_cache", "outputs", "cookies", "auth.json",
              "config.json", ".env", ".git", "local state", "login data", "history", "session storage",
              "local storage", "indexeddb", "cache", "code cache", "preferences", "storage_state.json"}
    lines = []
    dirs = []
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder)
        if (path.is_symlink() or not path.resolve().is_relative_to(folder.resolve())
                or banned.intersection(part.lower() for part in relative.parts)
                or path.name.lower().startswith("config.pre-")
                or path.suffix.lower() in {".xlsx", ".xls", ".csv", ".har", ".db", ".sqlite", ".sqlite3", ".log", ".ldb"}
                or any(c in str(relative) for c in '$*?"\n\r')):
            raise ValueError(f"Unexpected item in packaged files: {relative}")
        if path.is_dir():
            dirs.append(relative)
        else:
            lines.append(f'Delete "$INSTDIR\\{relative}"')
    lines.extend(f'RMDir "$INSTDIR\\{d}"' for d in reversed(dirs))
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
