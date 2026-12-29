"""Check hosted app folders against the app rules of one core release, as an env's admission holds them.

Outside an instance repo that is the release the installed jarvis came from, and inside one the
release the env pins; its first line says which. Each problem is listed under its app, and exit 1
says there was one (core/feature/app-hosting/CONTRACT.md).
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from jarvis.cli.core import release
from jarvis.paths import PRODUCT_ROOT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jarvis app check", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folders", metavar="folder", nargs="+", type=Path,
                        help="An app's folder, named after it: app.yaml, and deploy/ unless it runs a chart")  # fmt: skip
    folders = [Path(os.path.abspath(folder)) for folder in parser.parse_args(argv).folders]
    if missing := [str(folder) for folder in folders if not folder.is_dir()]:
        parser.error(f"not a folder: {', '.join(missing)}")
    # Here, since an installed jarvis, which holds no core trees to check against, prints this command's options too.
    from jarvis.features.app_hosting.app_file import check_folder

    print(f"app check: core {release(PRODUCT_ROOT)}", flush=True)
    failed = False
    for folder in folders:
        problems = check_folder(folder)
        failed = failed or bool(problems)
        print("\n  ".join([f"{'FAIL' if problems else 'PASS'} {folder.name}", *problems]), flush=True)
    if failed:
        # As the API server does, the Kyverno CLI stops at each policy's first refusal of an object.
        print("app check: each policy reports its first refusal per object; fix it and run again for the next")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
