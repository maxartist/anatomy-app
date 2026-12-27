#!/usr/bin/env python3
"""Verify static/images files against ops/static_images_manifest.tsv.

The diagram/skeleton tree is intentionally excluded from git and mounted
read-only in production. This helper checks that every manifest path exists
and matches its recorded SHA-256.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

MANIFEST_NAME = "static_images_manifest.tsv"
IMAGE_PREFIX = "static/images/"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REPORT_LIMIT = 20
HASH_CHUNK_SIZE = 1024 * 1024


class ManifestError(ValueError):
    """Raised when the checksum manifest is missing or malformed."""


def ops_dir():
    return Path(__file__).resolve().parent


def repo_root():
    return ops_dir().parent


def default_manifest_path():
    return ops_dir() / MANIFEST_NAME


def parse_manifest(manifest_path):
    """Return [(relative_path, sha256), ...] or raise ManifestError."""
    path = Path(manifest_path)
    if not path.is_file():
        raise ManifestError(f"manifest not found: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ManifestError(f"manifest unreadable: {path}") from exc

    entries = []
    seen = set()
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip("\n")
        if not line.strip():
            raise ManifestError(f"line {line_no}: blank line")
        if line.count("\t") != 1:
            raise ManifestError(f"line {line_no}: expected path<TAB>sha256")
        rel, digest = line.split("\t", 1)
        rel = rel.strip()
        digest = digest.strip().lower()
        if not rel or not digest:
            raise ManifestError(f"line {line_no}: empty path or hash")
        if "\x00" in rel or "\x00" in digest:
            raise ManifestError(f"line {line_no}: unsafe path {rel}")
        parts = Path(rel).parts
        canonical = Path(rel).as_posix()
        if (
            rel.startswith("/")
            or "\\" in rel
            or ".." in parts
            or "." in parts
            or "//" in rel
            or "/./" in f"/{rel}/"
            or rel != canonical
        ):
            raise ManifestError(f"line {line_no}: unsafe path {rel}")
        if not rel.startswith(IMAGE_PREFIX) or rel == IMAGE_PREFIX:
            raise ManifestError(f"line {line_no}: path must be under {IMAGE_PREFIX}")
        if not SHA256_RE.fullmatch(digest):
            raise ManifestError(f"line {line_no}: invalid sha256")
        if canonical in seen:
            raise ManifestError(f"line {line_no}: duplicate path {rel}")
        seen.add(canonical)
        entries.append((canonical, digest))
    if not entries:
        raise ManifestError("manifest is empty")
    return entries


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(HASH_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _resolved_image_path(root, rel):
    root_path = Path(root).resolve()
    images_root = (root_path / "static" / "images").resolve()
    candidate = (root_path / rel).resolve()
    try:
        candidate.relative_to(images_root)
    except ValueError as exc:
        raise ManifestError(f"path escapes {IMAGE_PREFIX}: {rel}") from exc
    return candidate


def verify_static_images(root=None, manifest_path=None):
    """Check every manifest file exists under root and matches its SHA-256."""
    root_path = Path(root) if root is not None else repo_root()
    manifest = Path(manifest_path) if manifest_path is not None else default_manifest_path()
    entries = parse_manifest(manifest)
    missing = []
    mismatched = []
    unreadable = []
    for rel, expected in entries:
        try:
            path = _resolved_image_path(root_path, rel)
        except ManifestError:
            missing.append(rel)
            continue
        if not path.is_file():
            missing.append(rel)
            continue
        try:
            actual = sha256_file(path)
        except OSError:
            unreadable.append(rel)
            continue
        if actual != expected:
            mismatched.append(rel)
    return {
        "ok": not missing and not mismatched and not unreadable,
        "checked": len(entries),
        "missing": missing,
        "mismatched": mismatched,
        "unreadable": unreadable,
    }


def format_summary(result, limit=REPORT_LIMIT):
    missing = list(result.get("missing") or [])
    mismatched = list(result.get("mismatched") or [])
    unreadable = list(result.get("unreadable") or [])
    if result.get("ok"):
        return f"verified {int(result.get('checked') or 0)} static images"
    parts = [
        "static images verification failed:",
        f"{len(missing)} missing,",
        f"{len(mismatched)} mismatch,",
        f"{len(unreadable)} unreadable",
    ]
    lines = [" ".join(parts)]
    for label, items in (
        ("missing", missing),
        ("mismatch", mismatched),
        ("unreadable", unreadable),
    ):
        shown = items[: max(int(limit), 0)]
        for item in shown:
            lines.append(f"{label}: {item}")
        remaining = len(items) - len(shown)
        if remaining > 0:
            lines.append(f"{label}: ... {remaining} more")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Verify static/images files against the SHA-256 manifest."
    )
    parser.add_argument(
        "--root",
        default=str(repo_root()),
        help="Repository or image root that contains static/images/",
    )
    parser.add_argument(
        "--manifest",
        default=str(default_manifest_path()),
        help="Path to static_images_manifest.tsv",
    )
    args = parser.parse_args(argv)
    try:
        result = verify_static_images(root=args.root, manifest_path=args.manifest)
    except ManifestError as exc:
        print(f"static images manifest invalid: {exc}", file=sys.stderr)
        return 1
    summary = format_summary(result)
    if result["ok"]:
        print(summary)
        return 0
    print(summary, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
