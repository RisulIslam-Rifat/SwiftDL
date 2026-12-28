"""Installs/uninstalls browser integration (per user, no admin rights).

What it does
------------
1. Copies the SwiftDL browser extension to a stable local folder
   (``%LOCALAPPDATA%\\SwiftDL\\extension``).
2. Writes the native messaging host manifests for Chrome/Edge/Brave/Opera/
   Vivaldi/Firefox.
3. Registers those manifests:
   - Windows: HKCU registry keys (no admin needed)
   - Linux:   JSON files in ``~/.config/<browser>/NativeMessagingHosts/``
   - macOS:   JSON files in ``~/Library/Application Support/<browser>/NativeMessagingHosts/``

The extension itself is loaded unpacked once per browser (Developer mode for
Chromium, temporary add-on for Firefox) - see the instructions returned by
``install()``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import sys
from pathlib import Path

from .config import (
    APP_NAME,
    FIREFOX_EXTENSION_ID,
    NATIVE_HOST_NAME,
    data_dir,
    executable_path,
    is_frozen,
)

# --------------------------------------------------------------------------
# extension id derivation (Chromium maps the SHA-256 of the manifest "key"
# to the letters a-p, so the id stays identical on every machine)
# --------------------------------------------------------------------------

def chrome_extension_id(key_b64: str) -> str:
    der = base64.b64decode(key_b64)
    # Chrome: first 16 bytes of SHA-256 of the SPKI key, hex encoded with
    # each hex digit mapped into the letters a-p -> 32 character id
    digest = hashlib.sha256(der).digest()[:16].hex()
    out = []
    for c in digest:
        out.append(chr(ord(c) - 48 + 97) if c.isdigit() else chr(ord(c) - 97 + 107))
    return "".join(out)


def _extension_source(kind: str) -> Path:
    """Locate bundled extension files (frozen EXE or source tree)."""
    if is_frozen():
        base = Path(sys._MEIPASS) / "swiftdl" / "integration"  # type: ignore[attr-defined]
    else:
        base = Path(__file__).resolve().parent / "integration"
    return base / f"extension_{kind}"


# --------------------------------------------------------------------------
# platform registration tables
# --------------------------------------------------------------------------

def _windows_browser_keys() -> list[str]:
    return [
        r"Software\Google\Chrome\NativeMessagingHosts",
        r"Software\Chromium\NativeMessagingHosts",
        r"Software\Microsoft\Edge\NativeMessagingHosts",
        r"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts",
        r"Software\Vivaldi\NativeMessagingHosts",
        r"Software\Opera Software\NativeMessagingHosts",
        r"Software\Mozilla\NativeMessagingHosts",
    ]


def _posix_locations() -> list[tuple[Path, str]]:
    """(directory, kind) pairs on Linux/macOS where manifests are dropped.

    kind: 'chromium' (allowed_origins) or 'firefox' (allowed_extensions)
    """
    home = Path.home()
    out: list[tuple[Path, str]] = []
    if sys.platform == "darwin":
        app_support = home / "Library" / "Application Support"
        for sub in (
            "Google/Chrome", "Chromium", "Microsoft Edge",
            "BraveSoftware/Brave-Browser", "Vivaldi", "Opera",
        ):
            out.append((app_support / sub / "NativeMessagingHosts", "chromium"))
        out.append((app_support / "Mozilla" / "NativeMessagingHosts", "firefox"))
    else:
        cfg = home / ".config"
        for sub in (
            "google-chrome", "google-chrome-beta", "chromium",
            "microsoft-edge", "BraveSoftware/Brave-Browser", "vivaldi",
            "opera",
        ):
            out.append((cfg / sub / "NativeMessagingHosts", "chromium"))
        out.append((home / ".mozilla" / "native-messaging-hosts", "firefox"))
    return out


# --------------------------------------------------------------------------
# install / uninstall
# --------------------------------------------------------------------------

def _copy_extensions(dest_root: Path) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for kind in ("chromium", "firefox"):
        src = _extension_source(kind)
        dst = dest_root / kind
        if dst.exists():
            shutil.rmtree(dst, ignore_errors=True)
        if src.exists():
            shutil.copytree(src, dst)
            result[kind] = dst
    return result


def _host_path() -> str:
    """Absolute path browsers should launch for native messaging."""
    if is_frozen():
        return str(executable_path())
    # development: a small launcher batch file next to the data dir
    launcher = data_dir() / "swiftdl-native-host.bat"
    main_py = Path(__file__).resolve().parent.parent / "main.py"
    launcher.write_text(
        f'@echo off\r\n"{sys.executable}" "{main_py}" --native-host\r\n',
        encoding="utf-8",
    )
    return str(launcher)


def install() -> list[str]:
    """Set up browser integration. Returns human-readable status lines."""
    lines: list[str] = []
    root = data_dir()
    root.mkdir(parents=True, exist_ok=True)

    ext_dirs = _copy_extensions(root / "extension")
    for kind, path in ext_dirs.items():
        lines.append(f"Extension files: {path}")

    # ---- native host manifests ------------------------------------------
    host_exe = _host_path()
    chromium_key = ""
    manifest_src = ext_dirs.get("chromium") or _extension_source("chromium")
    try:
        m = json.loads((manifest_src / "manifest.json").read_text(encoding="utf-8"))
        chromium_key = m.get("key", "")
    except Exception:
        pass
    ext_id = chrome_extension_id(chromium_key) if chromium_key else ""

    chromium_manifest = {
        "name": NATIVE_HOST_NAME,
        "description": f"{APP_NAME} download manager host",
        "path": host_exe,
        "type": "stdio",
    }
    if ext_id:
        chromium_manifest["allowed_origins"] = [f"chrome-extension://{ext_id}/"]

    firefox_manifest = {
        "name": NATIVE_HOST_NAME,
        "description": f"{APP_NAME} download manager host",
        "path": host_exe,
        "type": "stdio",
        "allowed_extensions": [FIREFOX_EXTENSION_ID],
    }

    chromium_manifest_path = root / "native-host-chromium.json"
    firefox_manifest_path = root / "native-host-firefox.json"
    chromium_manifest_path.write_text(
        json.dumps(chromium_manifest, indent=2), encoding="utf-8"
    )
    firefox_manifest_path.write_text(
        json.dumps(firefox_manifest, indent=2), encoding="utf-8"
    )
    lines.append(f"Native host executable: {host_exe}")
    if ext_id:
        lines.append(f"Chromium extension id: {ext_id}")

    # ---- registration ----------------------------------------------------
    registered = 0
    if sys.platform == "win32":
        import winreg

        for key_path in _windows_browser_keys():
            try:
                with winreg.CreateKeyEx(
                    winreg.HKEY_CURRENT_USER, key_path + "\\" + NATIVE_HOST_NAME, 0,
                    winreg.KEY_SET_VALUE,
                ) as key:
                    target = (
                        firefox_manifest_path
                        if key_path.endswith("Mozilla\\NativeMessagingHosts")
                        else chromium_manifest_path
                    )
                    winreg.SetValueEx(key, None, 0, winreg.REG_SZ, str(target))
                    registered += 1
            except OSError as e:
                lines.append(f"  ! could not register {key_path}: {e}")
        lines.append(f"Registered native messaging in {registered} browser key(s)")
    else:
        for directory, kind in _posix_locations():
            try:
                directory.mkdir(parents=True, exist_ok=True)
                src = (
                    firefox_manifest_path if kind == "firefox" else chromium_manifest_path
                )
                shutil.copyfile(src, directory / f"{NATIVE_HOST_NAME}.json")
                registered += 1
            except OSError as e:
                lines.append(f"  ! {directory}: {e}")
        lines.append(f"Wrote {registered} native messaging manifest(s)")

    # ---- per-browser load instructions ----------------------------------
    lines.append("")
    lines.append("One-time step per browser (load the extension):")
    if "chromium" in ext_dirs:
        cdir = ext_dirs["chromium"]
        lines.append(f"  Chrome/Edge/Brave/Opera:")
        lines.append(f"    1. Open chrome://extensions (or edge://extensions)")
        lines.append(f"    2. Turn on 'Developer mode'")
        lines.append(f"    3. Click 'Load unpacked' and pick: {cdir}")
    if "firefox" in ext_dirs:
        fdir = ext_dirs["firefox"]
        lines.append(f"  Firefox:")
        lines.append(f"    1. Open about:debugging#/runtime/this-firefox")
        lines.append(f"    2. Click 'Load Temporary Add-on…'")
        lines.append(f"    3. Pick: {fdir / 'manifest.json'}")
    return lines


def uninstall() -> list[str]:
    """Remove browser registration (keeps downloaded files and settings)."""
    lines: list[str] = []
    if sys.platform == "win32":
        import winreg

        for key_path in _windows_browser_keys():
            full = key_path + "\\" + NATIVE_HOST_NAME
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, full)
                lines.append(f"Removed {full}")
            except FileNotFoundError:
                pass
            except OSError as e:
                lines.append(f"  ! {full}: {e}")
    else:
        for directory, _kind in _posix_locations():
            p = directory / f"{NATIVE_HOST_NAME}.json"
            try:
                if p.exists():
                    p.unlink()
                    lines.append(f"Removed {p}")
            except OSError as e:
                lines.append(f"  ! {p}: {e}")
    if not lines:
        lines.append("Nothing to remove.")
    return lines


def status() -> dict:
    """Quick check used by the Settings dialog."""
    root = data_dir()
    chromium_manifest = root / "native-host-chromium.json"
    registered = False
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Google\Chrome\NativeMessagingHosts" + "\\" + NATIVE_HOST_NAME,
            ):
                registered = True
        except OSError:
            registered = False
    else:
        registered = chromium_manifest.exists()
    ext_present = (root / "extension" / "chromium" / "manifest.json").exists()
    return {
        "registered": registered,
        "extension_files": ext_present,
        "extension_dir": str(root / "extension" / "chromium"),
        "host_exe": _host_path(),
    }
