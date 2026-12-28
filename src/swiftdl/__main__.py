"""``python -m swiftdl`` - command line entry with mode switches."""

from __future__ import annotations

import argparse
import sys

from . import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="swiftdl",
        description="SwiftDL - free multi-connection download manager",
    )
    parser.add_argument("--version", action="version", version=f"SwiftDL {__version__}")
    parser.add_argument(
        "--native-host", action="store_true",
        help="run as a browser native messaging host (used by extensions)",
    )
    parser.add_argument(
        "--selftest", action="store_true",
        help="run built-in download tests and exit (no GUI)",
    )
    parser.add_argument(
        "--install-browser-integration", action="store_true",
        help="register the native messaging host and copy extension files",
    )
    parser.add_argument(
        "--uninstall-browser-integration", action="store_true",
        help="remove browser registration",
    )
    args = parser.parse_args(argv)

    if args.native_host:
        from .native_host import run

        return run()

    if args.selftest:
        from .selftest import run_selftest

        return run_selftest()

    if args.install_browser_integration:
        from .install_integration import install

        for line in install():
            print(line)
        return 0

    if args.uninstall_browser_integration:
        from .install_integration import uninstall

        for line in uninstall():
            print(line)
        return 0

    # default: GUI
    from .ui.app import run_gui

    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
