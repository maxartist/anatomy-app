#!/usr/bin/env python3
"""One-time import of progress.json into the SQLite progress store.

Never deletes or modifies progress.json. Safe to re-run: a populated or
already-migrated database is left unchanged.
"""

from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import logic
import progress_store


def build_parser():
    parser = argparse.ArgumentParser(
        description="Import progress.json into SQLite without modifying the JSON file."
    )
    parser.add_argument(
        "--json-path",
        default="",
        help="Path to progress.json (default: app data dir)",
    )
    parser.add_argument(
        "--db-path",
        default="",
        help="Path to progress.db (default: sibling of progress.json)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report counts and equivalence without writing the database",
    )
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    json_path = args.json_path.strip() or logic.PROGRESS_FILE
    db_path = args.db_path.strip() or logic.progress_db_path()
    report = progress_store.migrate_from_json(json_path, db_path, dry_run=args.dry_run)
    counts = report.get("counts") or {}
    line = progress_store.format_report(
        counts,
        equivalent=report.get("equivalent"),
        action="dry-run" if args.dry_run else ("skip" if report.get("skipped") else "import"),
    )
    print(line)
    if report.get("reason"):
        print(report["reason"])
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
