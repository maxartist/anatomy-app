import hashlib
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "ops" / "static_images_manifest.tsv"
VERIFIER_PATH = ROOT / "ops" / "verify_static_images.py"


def _load_verifier():
    spec = importlib.util.spec_from_file_location("verify_static_images", VERIFIER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verify_static_images = _load_verifier()


def _sha256_bytes(payload):
    return hashlib.sha256(payload).hexdigest()


def _write_manifest(path, rows):
    path.write_text(
        "".join(f"{rel}\t{digest}\n" for rel, digest in rows),
        encoding="utf-8",
    )


def test_committed_static_images_manifest_is_well_formed():
    entries = verify_static_images.parse_manifest(MANIFEST)
    assert len(entries) == 836
    paths = [rel for rel, _digest in entries]
    assert len(set(paths)) == 836
    assert all(rel.startswith("static/images/") for rel in paths)
    assert all(len(digest) == 64 for _rel, digest in entries)
    raw = MANIFEST.read_text(encoding="utf-8")
    assert "\r" not in raw
    assert raw.endswith("\n")


def test_verifier_passes_on_valid_tmp_files(tmp_path):
    payload = b"diagram-bytes"
    digest = _sha256_bytes(payload)
    image_dir = tmp_path / "static" / "images"
    image_dir.mkdir(parents=True)
    (image_dir / "ok.jpeg").write_bytes(payload)
    manifest = tmp_path / "manifest.tsv"
    _write_manifest(manifest, [("static/images/ok.jpeg", digest)])

    result = verify_static_images.verify_static_images(root=tmp_path, manifest_path=manifest)
    assert result["ok"] is True
    assert result["checked"] == 1
    assert result["missing"] == []
    assert result["mismatched"] == []
    assert verify_static_images.main(["--root", str(tmp_path), "--manifest", str(manifest)]) == 0


def test_verifier_catches_missing_files(tmp_path):
    digest = _sha256_bytes(b"missing")
    manifest = tmp_path / "manifest.tsv"
    _write_manifest(manifest, [("static/images/gone.jpeg", digest)])
    (tmp_path / "static" / "images").mkdir(parents=True)

    result = verify_static_images.verify_static_images(root=tmp_path, manifest_path=manifest)
    assert result["ok"] is False
    assert result["missing"] == ["static/images/gone.jpeg"]
    summary = verify_static_images.format_summary(result)
    assert "1 missing" in summary
    assert "static/images/gone.jpeg" in summary
    assert verify_static_images.main(["--root", str(tmp_path), "--manifest", str(manifest)]) == 1


def test_verifier_catches_hash_mismatches(tmp_path):
    image_dir = tmp_path / "static" / "images"
    image_dir.mkdir(parents=True)
    (image_dir / "changed.jpeg").write_bytes(b"actual-bytes")
    manifest = tmp_path / "manifest.tsv"
    _write_manifest(manifest, [("static/images/changed.jpeg", _sha256_bytes(b"expected-bytes"))])

    result = verify_static_images.verify_static_images(root=tmp_path, manifest_path=manifest)
    assert result["ok"] is False
    assert result["mismatched"] == ["static/images/changed.jpeg"]
    summary = verify_static_images.format_summary(result)
    assert "1 mismatch" in summary
    assert "static/images/changed.jpeg" in summary


def test_manifest_rejects_noncanonical_duplicate_paths(tmp_path):
    digest = _sha256_bytes(b"diagram")
    manifest = tmp_path / "dup.tsv"
    manifest.write_text(
        "static/images/diagram.png\t{digest}\n"
        "static/images/./diagram.png\t{digest}\n".format(digest=digest),
        encoding="utf-8",
    )
    with pytest.raises(verify_static_images.ManifestError):
        verify_static_images.parse_manifest(manifest)

    slash_manifest = tmp_path / "slash.tsv"
    slash_manifest.write_text(
        f"static/images//diagram.png\t{digest}\n",
        encoding="utf-8",
    )
    with pytest.raises(verify_static_images.ManifestError):
        verify_static_images.parse_manifest(slash_manifest)


def test_manifest_rejects_null_bytes_and_undecodable_text(tmp_path):
    digest = _sha256_bytes(b"diagram")
    nul_manifest = tmp_path / "nul.tsv"
    nul_manifest.write_bytes(f"static/images/ok.jpeg\x00\t{digest}\n".encode("utf-8"))
    with pytest.raises(verify_static_images.ManifestError):
        verify_static_images.parse_manifest(nul_manifest)

    bad_utf = tmp_path / "badutf.tsv"
    bad_utf.write_bytes(b"static/images/ok.jpeg\t" + (b"a" * 64) + b"\n\xff")
    with pytest.raises(verify_static_images.ManifestError):
        verify_static_images.parse_manifest(bad_utf)


def test_malformed_manifest_is_rejected(tmp_path):
    manifest = tmp_path / "bad.tsv"
    manifest.write_text("static/images/ok.jpeg not-a-hash\n", encoding="utf-8")
    with pytest.raises(verify_static_images.ManifestError):
        verify_static_images.parse_manifest(manifest)
    completed = subprocess.run(
        [
            sys.executable,
            str(VERIFIER_PATH),
            "--root",
            str(tmp_path),
            "--manifest",
            str(manifest),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 1
    assert "manifest invalid" in completed.stderr


def test_optional_full_image_tree_matches_manifest_when_present():
    images_dir = ROOT / "static" / "images"
    if not images_dir.is_dir():
        pytest.skip("static/images is not present in this checkout")
    result = verify_static_images.verify_static_images(root=ROOT, manifest_path=MANIFEST)
    assert result["ok"] is True, verify_static_images.format_summary(result)
