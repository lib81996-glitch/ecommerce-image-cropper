# -*- coding: utf-8 -*-
"""Preflight check for the single-folder crop launcher.

It detects output-name collisions caused by the current cropper removing leading
sy/kz/qs/full markers from generated filenames.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from pathlib import Path

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}
MODE_SEPARATORS = " _-.()（）[]{}"


def starts_with_mode(stem: str, marker: str) -> bool:
    if not stem.startswith(marker):
        return False
    if len(stem) == len(marker):
        return True
    next_char = stem[len(marker)]
    return next_char in MODE_SEPARATORS or next_char.isdigit()


def detect_mode_token(text: str) -> str | None:
    stem = Path(text).stem.strip().lower()
    if starts_with_mode(stem, "sy"):
        return "sy"
    if starts_with_mode(stem, "kz"):
        return "kz"
    if starts_with_mode(stem, "qs"):
        return "qs"
    if starts_with_mode(stem, "fullbody") or starts_with_mode(stem, "full"):
        return "qs"
    normalized = re.sub(r"[\s_.\-()（）\[\]{}]+", "_", stem).strip("_")
    if normalized.startswith("halfbody_sy") or normalized.startswith("half_sy"):
        return "sy"
    if normalized.startswith("halfbody_kz") or normalized.startswith("half_kz"):
        return "kz"
    return None


def clean_output_stem(path: Path) -> str:
    stem = path.stem.strip()
    lowered = stem.lower()
    patterns = (
        r"^half(?:body)?[\s_.\-()（）\[\]{}]+(?:sy|kz)[\s_.\-()（）\[\]{}]*",
        r"^(?:fullbody|full|sy|kz|qs)[\s_.\-()（）\[\]{}]*",
    )
    for pattern in patterns:
        cleaned = re.sub(pattern, "", stem, count=1, flags=re.IGNORECASE)
        if cleaned != stem:
            return cleaned or stem
    for marker in ("sy", "kz", "qs"):
        if lowered.startswith(marker) and len(stem) > len(marker) and stem[len(marker)].isdigit():
            return stem[len(marker):]
    return stem


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("input_dir")
    parser.add_argument("report_path")
    args = parser.parse_args()

    root = Path(args.input_dir).resolve()
    report = Path(args.report_path).resolve()
    if not root.is_dir():
        print(f"[ERROR] Not a folder: {root}")
        return 2

    files = sorted(
        p for p in root.rglob("*")
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )
    if not files:
        print("[ERROR] No supported images found in the selected folder.")
        return 3

    keys: dict[tuple[str, str, str], list[Path]] = defaultdict(list)
    unrecognized: list[Path] = []
    for path in files:
        rel_parent = path.parent.relative_to(root)
        mode = detect_mode_token(path.name)
        if mode is None:
            for part in reversed(rel_parent.parts):
                mode = detect_mode_token(part)
                if mode:
                    break
        if mode is None:
            unrecognized.append(path)

        # 保留模式标记，使同号不同模式(qs/kz/sy)不再被判为撞名
        key = (
            str(rel_parent).casefold(),
            (mode or "").casefold(),
            clean_output_stem(path).casefold(),
            path.suffix.lower(),
        )
        keys[key].append(path)

    conflicts = [group for group in keys.values() if len(group) > 1]
    lines: list[str] = []
    lines.append(f"Input folder: {root}")
    lines.append(f"Images found: {len(files)}")
    lines.append(f"Unrecognized mode: {len(unrecognized)}")
    lines.append(f"Output-name conflict groups: {len(conflicts)}")
    lines.append("")

    if unrecognized:
        lines.append("[UNRECOGNIZED MODE]")
        lines.extend(str(p.relative_to(root)) for p in unrecognized)
        lines.append("")

    if conflicts:
        lines.append("[OUTPUT NAME CONFLICTS]")
        for index, group in enumerate(conflicts, 1):
            lines.append(f"Group {index}:")
            lines.extend(f"  - {p.relative_to(root)}" for p in group)
        lines.append("")
        lines.append("同名同模式且同后缀的图片会互相覆盖；qs/kz/sy 不同模式已用 [qs]/[kz]/[sy] 区分，不再算冲突。")

    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n".join(lines), encoding="utf-8-sig")

    print(f"Images found       : {len(files)}")
    print(f"Unrecognized mode  : {len(unrecognized)}")
    print(f"Name conflicts     : {len(conflicts)}")
    print(f"Preflight report   : {report}")

    if conflicts:
        print("[STOP] Output filenames would overwrite each other.")
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
