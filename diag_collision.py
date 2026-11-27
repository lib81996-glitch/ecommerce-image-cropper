# -*- coding: utf-8 -*-
"""诊断：用 crop_batch.py 自身的命名逻辑，检测 input 树是否会产出重复输出路径。"""
import re
from pathlib import Path

SUPPORTED = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}
MODE_SEP = " _-.()（）[]{}"
PREFIX_MAP = {"2000x2000": "方图", "2000x3000": "长图", "1800x2400": "三比四"}
TARGETS = ["2000x2000", "1800x2400", "2000x3000"]


def starts_with_mode(stem, marker):
    if not stem.startswith(marker):
        return False
    if len(stem) == len(marker):
        return True
    n = stem[len(marker)]
    return n in MODE_SEP or n.isdigit()


def detect_mode_token(text):
    stem = Path(text).stem.strip().lower()
    if starts_with_mode(stem, "sy"):
        return "sy"
    if starts_with_mode(stem, "kz"):
        return "kz"
    if starts_with_mode(stem, "qs"):
        return "qs"
    if starts_with_mode(stem, "fullbody") or starts_with_mode(stem, "full"):
        return "qs"
    norm = re.sub(r"[\s_.\-()（）\[\]{}]+", "_", stem).strip("_")
    if norm.startswith("halfbody_sy") or norm.startswith("half_sy"):
        return "sy"
    if norm.startswith("halfbody_kz") or norm.startswith("half_kz"):
        return "kz"
    return None


def detect_mode(image_path, input_dir):
    m = detect_mode_token(image_path.name)
    if m:
        return m, "filename"
    try:
        rel = image_path.parent.relative_to(input_dir)
        for part in reversed(rel.parts):
            m2 = detect_mode_token(part)
            if m2:
                return m2, f"folder:{part}"
    except ValueError:
        pass
    return None, ""


def clean_output_stem(image_path):
    stem = image_path.stem.strip()
    lowered = stem.lower()
    for pattern in (
        r"^half(?:body)?[\s_.\-()（）\[\]{}]+(?:sy|kz)[\s_.\-()（）\[\]{}]*",
        r"^(?:fullbody|full|sy|kz|qs)[\s_.\-()（）\[\]{}]*",
    ):
        cleaned = re.sub(pattern, "", stem, count=1, flags=re.IGNORECASE)
        if cleaned != stem:
            return cleaned or stem
    for marker in ("sy", "kz", "qs"):
        if lowered.startswith(marker) and len(stem) > len(marker) and stem[len(marker)].isdigit():
            return stem[len(marker):]
    return stem


INPUT = Path("input").resolve()
OUTPUT = Path("output").resolve()

paths = sorted(p for p in INPUT.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED)
print(f"input 图片总数: {len(paths)}")

out_map = {}
same_clean_groups = {}

unrecognized = []
for p in paths:
    mode, src = detect_mode(p, INPUT)
    if mode is None:
        unrecognized.append(p.relative_to(INPUT))
        continue
    rel = p.parent.relative_to(INPUT)
    clean = clean_output_stem(p)
    tagged = f"[{mode}]{clean}" if mode in ("sy", "kz", "qs") else clean
    key = (str(rel).casefold(), (mode or "").casefold(), clean.casefold(), p.suffix.lower())
    same_clean_groups.setdefault(key, []).append(p)
    for t in TARGETS:
        prefix = PREFIX_MAP.get(t, "")
        out = OUTPUT / rel / "主图" / f"{prefix}{tagged}_{t}{p.suffix.lower()}"
        out_map.setdefault(out, []).append((p, mode, t))

if unrecognized:
    print("\n[未能识别模式(会被 skip)] 数量:", len(unrecognized))
    for u in unrecognized[:30]:
        print("   ", u)

print("\n===== A. 输出路径完全相同的冲突 (后写覆盖前写) =====")
dup = {o: s for o, s in out_map.items() if len(s) > 1}
if not dup:
    print("无：每个输出路径都唯一。")
else:
    for o, s in dup.items():
        print(f"  {o}")
        for p, mode, t in s:
            print(f"      <- {p.relative_to(INPUT)}  mode={mode} target={t}")

print("\n===== B. 同父目录+同clean_stem+同后缀 (single-folder preflight 会判冲突停跑) =====")
g = {k: v for k, v in same_clean_groups.items() if len(v) > 1}
if not g:
    print("无。")
else:
    for k, v in g.items():
        # 重新识别每个文件的模式，方便看"混了哪几种"
        modes = {}
        for p in v:
            m, _ = detect_mode(p, INPUT)
            modes.setdefault(m or "未识别", []).append(p.name)
        mode_desc = " / ".join(f"{m}:{names}" for m, names in modes.items())
        print(f"  rel={k[0]} 序号='{k[1]}' ext={k[2]} -> {len(v)} 个 [混了 {mode_desc}]")
