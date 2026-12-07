"""Assemble verified full and portal-lite submission ZIP bundles for NHAI Hackathon 8.0."""

from __future__ import annotations

import hashlib
import re
import shutil
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
STAGING_DIR = REPO_ROOT / "submission_staging"
EXTERNAL_INPUTS_DIR = STAGING_DIR / "external_inputs"

ARCHIVE_TOP_DIR = "ChainageVerify_NHAI_Hackathon_8.0_Submission"
FULL_ZIP_NAME = "ChainageVerify_NHAI_Hackathon_8.0_Submission_Full.zip"
LITE_ZIP_NAME = "ChainageVerify_NHAI_Hackathon_8.0_Submission_Lite_Portal.zip"

EXCLUDED_SOURCE_DIRS: frozenset[str] = frozenset({
    ".git",
    "data",
    "data_e2e_tmp",
    "submission_staging",
    "submission_stagingexternal_inputs",
    "node_modules",
    ".next",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "playwright-report",
    "test-results",
    ".agents",
    ".tools",
    ".vscode",
    "dist",
    "build",
})

EXCLUDED_SOURCE_FILENAMES: frozenset[str] = frozenset({
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    ".ds_store",
    "thumbs.db",
    "antigravity_master_prompt.md",
    "antigravity_frontend_design_rules.md",
    "chainageverify_prd.md",
    "logo (2).jpg",
})

EXCLUDED_SOURCE_SUFFIXES: frozenset[str] = frozenset({
    ".zip",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".sqlite-wal",
    ".sqlite-shm",
    ".mp4",
})

FORBIDDEN_RAW_DPR_FRAGMENTS: tuple[str, ...] = (
    "schedule b",
    "schedule d",
    "draft dpr",
    "pavement design report",
    "curve reports",
    "cost estimate",
    "patsc ppt",
    "tcs schedule",
    "nh 753b",
    "nh-753b",
)

SECRET_SIGNATURE_RE = re.compile(
    r"(?:"
    + "|".join([
        "sk" + "-proj-",
        "sk" + "-ant-",
        "AIza" + "Sy",
        "BEGIN PRIVATE " + "KEY",
        "ghp" + "_",
        "github_" + "pat_",
    ])
    + r")"
)

TEXT_SCAN_SUFFIXES: frozenset[str] = frozenset({
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".json",
    ".md",
    ".yaml",
    ".yml",
    ".toml",
    ".sql",
    ".txt",
    ".sh",
    ".ps1",
    ".dockerfile",
    ".example",
    ".css",
    ".html",
})

STAGED_DELIVERABLES: tuple[str, ...] = (
    "00_README_Submission_Index.pdf",
    "01_Concept_Note/ChainageVerify_Concept_Note.pdf",
    "02_Technical_Documentation/ChainageVerify_Technical_Documentation.pdf",
    "02_Technical_Documentation/ChainageVerify_System_Architecture.png",
    "03_Sample_Outputs_NH753B/ChainageVerify_NH753B_Scrutiny_Report.pdf",
    "03_Sample_Outputs_NH753B/ChainageVerify_NH753B_Observation_Matrix.xlsx",
    "03_Sample_Outputs_NH753B/ChainageVerify_NH753B_Officer_Reviewed_Sample.xlsx",
    "04_Prototype_Demo/ChainageVerify_Demo_Video.mp4",
    "04_Prototype_Demo/Demo_Video_Link.txt",
    "04_Prototype_Demo/ChainageVerify_Pitch_Deck.pdf",
)


def sha256_file(path: Path) -> str:
    """Compute hex SHA-256 digest of a file using buffered reads."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def stage_external_deliverables() -> None:
    """Ensure verbatim architecture PNG and demo MP4 exist in deliverable folders and clean QA dirs."""
    for tmp_dir in (STAGING_DIR / "_pdf_qa", STAGING_DIR / "_html"):
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir)

    arch_src = EXTERNAL_INPUTS_DIR / "ChainageVerify_System_Architecture.png"
    arch_dst = STAGING_DIR / "02_Technical_Documentation" / "ChainageVerify_System_Architecture.png"
    video_src = EXTERNAL_INPUTS_DIR / "ChainageVerify_Demo_Video.mp4"
    video_dst = STAGING_DIR / "04_Prototype_Demo" / "ChainageVerify_Demo_Video.mp4"

    for src, dst in ((arch_src, arch_dst), (video_src, video_dst)):
        if not src.exists():
            raise FileNotFoundError(f"Missing external input: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists() or dst.stat().st_size != src.stat().st_size:
            shutil.copy2(src, dst)

    for rel in STAGED_DELIVERABLES:
        p = STAGING_DIR / rel
        if not p.exists() or p.stat().st_size == 0:
            raise FileNotFoundError(f"Missing or empty deliverable: {p}")


def collect_sanitized_source_files() -> list[tuple[Path, str]]:
    """Collect clean repository files for 05_Source_Code/ with hard-fail security guards."""
    collected: list[tuple[Path, str]] = []
    for path in sorted(REPO_ROOT.rglob("*")):
        rel = path.relative_to(REPO_ROOT)
        if any(part in EXCLUDED_SOURCE_DIRS for part in rel.parts):
            continue
        if not path.is_file():
            continue

        fname = path.name
        fname_lower = fname.lower()
        if fname_lower in EXCLUDED_SOURCE_FILENAMES:
            continue
        if fname_lower.startswith(".env.") and fname_lower != ".env.example":
            continue
        if path.suffix.lower() in EXCLUDED_SOURCE_SUFFIXES or ".sqlite" in fname_lower:
            continue

        rel_posix = rel.as_posix()
        for frag in FORBIDDEN_RAW_DPR_FRAGMENTS:
            if frag in fname_lower:
                raise RuntimeError(
                    f"Hard-fail compliance violation: raw NH-753B pattern '{frag}' "
                    f"matched source filename '{rel_posix}'"
                )

        if path.suffix.lower() in TEXT_SCAN_SUFFIXES or fname in {"Dockerfile", "Makefile"}:
            text = path.read_text(encoding="utf-8", errors="ignore")
            m = SECRET_SIGNATURE_RE.search(text)
            if m:
                raise RuntimeError(
                    f"Hard-fail secret scan violation in '{rel_posix}': "
                    f"matched signature '{m.group(0)}'"
                )

        collected.append((path, rel_posix))
    return collected


def build_manifest_sha256(items: list[tuple[Path, str]], archive_label: str) -> str:
    """Format MANIFEST_SHA256.txt for deliverables 00_ through 04_ included in an archive."""
    lines = [
        f"# ChainageVerify - NHAI Innovation Hackathon 8.0 ({archive_label})",
        "# Format: <SHA-256>  <Size Bytes>  <Archive Path>",
        "",
    ]
    for src_path, rel in items:
        digest = sha256_file(src_path)
        size_bytes = src_path.stat().st_size
        arc = f"{ARCHIVE_TOP_DIR}/{rel}"
        lines.append(f"{digest}  {size_bytes:>12d}  {arc}")
    lines.append("")
    return "\n".join(lines)


def write_submission_zip(
    out_zip: Path,
    *,
    video_src: Path,
    archive_label: str,
    source_files: list[tuple[Path, str]],
) -> int:
    """Write a compliant ZIP bundle with POSIX separators and return total archived file count."""
    deliverable_items: list[tuple[Path, str]] = [
        (video_src if rel.endswith(".mp4") else STAGING_DIR / rel, rel)
        for rel in STAGED_DELIVERABLES
    ]
    manifest_txt = build_manifest_sha256(deliverable_items, archive_label)

    tmp_zip = out_zip.with_suffix(".zip.tmp")
    total_files = 0
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for src, rel in deliverable_items:
            arcname = f"{ARCHIVE_TOP_DIR}/{rel}"
            comp = zipfile.ZIP_STORED if src.suffix.lower() == ".mp4" else zipfile.ZIP_DEFLATED
            zf.write(src, arcname=arcname, compress_type=comp)
            total_files += 1

        zf.writestr(f"{ARCHIVE_TOP_DIR}/MANIFEST_SHA256.txt", manifest_txt.encode("utf-8"))
        total_files += 1

        for src_path, rel_posix in source_files:
            arcname = f"{ARCHIVE_TOP_DIR}/05_Source_Code/ChainageVerify-for-NHAI/{rel_posix}"
            zf.write(src_path, arcname=arcname, compress_type=zipfile.ZIP_DEFLATED)
            total_files += 1

    if out_zip.exists():
        out_zip.unlink()
    tmp_zip.rename(out_zip)
    return total_files


def main() -> None:
    """Stage final deliverables and build both Full and Lite Portal submission ZIPs."""
    stage_external_deliverables()
    source_files = collect_sanitized_source_files()

    full_zip = REPO_ROOT / FULL_ZIP_NAME
    lite_zip = REPO_ROOT / LITE_ZIP_NAME

    master_video = STAGING_DIR / "04_Prototype_Demo" / "ChainageVerify_Demo_Video.mp4"
    portal_video = EXTERNAL_INPUTS_DIR / "ChainageVerify_Demo_Video_Portal.mp4"
    if not portal_video.exists():
        raise FileNotFoundError(f"Missing portal-optimized video: {portal_video}")

    full_count = write_submission_zip(
        full_zip,
        video_src=master_video,
        archive_label="Primary Full Submission Archive",
        source_files=source_files,
    )
    lite_count = write_submission_zip(
        lite_zip,
        video_src=portal_video,
        archive_label="Portal Upload Edition (with 1080p MP4 Demo)",
        source_files=source_files,
    )

    print(
        f"BUILT FULL ZIP: {full_zip.name} ({full_zip.stat().st_size:,} bytes, "
        f"{full_zip.stat().st_size / (1024 * 1024):.2f} MiB, {full_count} entries, "
        f"source_files={len(source_files)})"
    )
    print(
        f"BUILT LITE ZIP: {lite_zip.name} ({lite_zip.stat().st_size:,} bytes, "
        f"{lite_zip.stat().st_size / (1024 * 1024):.2f} MiB, {lite_count} entries, "
        f"source_files={len(source_files)})"
    )


if __name__ == "__main__":
    main()
