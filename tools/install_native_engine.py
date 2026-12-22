"""Install the native engine (audio.cpp + 16-bit Higgs model, ~9.3 GB).

    venv\\Scripts\\python.exe tools\\install_native_engine.py [--from DIR ...]

Interrupted downloads continue. --from uses files that were already
downloaded (hard link on the same drive). Every file is checked by SHA-256.
"""
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine import native_pin  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="sources", nargs="*", default=[])
    args = parser.parse_args()
    last = [None]

    def progress(name, done, total):
        now = (name, int(100 * done / max(1, total)))
        if now != last[0]:
            last[0] = now
            print("\r{0}: {1} %   ".format(*now), end="", flush=True)

    try:
        native_pin.install(ROOT, args.sources, progress)
    except Exception as exc:
        print("\nInstallation failed: {0}".format(exc))
        return 1
    left = native_pin.problems(ROOT)
    print("\n" + ("Native engine installed." if not left
                  else "Not ready: " + "; ".join(left)))
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
