#!/usr/bin/env python3
"""Seed rating_history.json and condo_history.json from the January 2024 snapshot in git history.

The repo's commit 16a3f6e ("all data") holds HCRA's directory as downloaded on 2024-01-28.
This extracts that snapshot to a temporary folder, runs process_data.build() on it (the saved
2024 rows were made with the rating method used before process_data.RATING_METHOD_SINCE), and writes the resulting history
files to the repo root. Run it once, before the first build that keeps history; running
process_data.py afterwards adds the current rows.

    python tools/seed_history.py            # refuses to overwrite existing history files
    python tools/seed_history.py --force
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import process_data  # noqa: E402

SNAPSHOT = "16a3f6e25"
SNAPSHOT_DATE = date(2024, 1, 28)
FILES = (process_data.RATING_HISTORY, process_data.CONDO_HISTORY)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true", help="overwrite existing history files")
    args = ap.parse_args(argv)
    existing = [f for f in FILES if os.path.exists(os.path.join(ROOT, f))]
    if existing and not args.force:
        sys.exit(f"{', '.join(existing)} already exist; use --force to replace them")
    with tempfile.TemporaryDirectory() as tmp:
        archive = subprocess.run(["git", "-C", ROOT, "archive", SNAPSHOT, "builders.json", "Builder", "Umbrella"],
                                 check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", tmp], input=archive, check=True)
        process_data.build(root=tmp, out_dir=os.path.join(tmp, "out", "data"), today=SNAPSHOT_DATE)
        for f in FILES:
            shutil.copyfile(os.path.join(tmp, f), os.path.join(ROOT, f))
    print(f"Wrote {', '.join(FILES)} as of {SNAPSHOT_DATE}. Now run: python process_data.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
