# -*- coding: utf-8 -*-
"""
批量裁剪三尺寸（2000x2000 / 1800x2400 / 2000x3000）
------------------------------------------------------
素材放 D:\\脚本合集\\input（可带子文件夹，自动保留目录结构）
成图出 D:\\脚本合集\\output\\<尺寸名>\\<原目录结构>\\<原文件名>.jpg

用法：
    双击 开始裁剪.bat
    或命令行： python batch_crop_3sizes.py
    只跑一个尺寸： python batch_crop_3sizes.py --only 2000x2000
    预演不写文件： python batch_crop_3sizes.py --dry-run
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageOps

# ============================================================
#  配置区（小白只改这里就够了）
# ============================================================

# 三个目标尺寸：(宽, 高, 输出文件名)
# 成图和原图放在同一个目录里，文件名直接叫 方图 / 三比四 / 长图
SIZES = [
    (2000, 2000, "方图"),
    (1800, 2400, "三比四"),
    (2000, 3000, "长图"),
]

# 同一个文件夹有多张原图时，后几张自动加序号：
#   方图.jpg、方图（1）.jpg、方图（2）.jpg ...
SEQ_FORMAT = "{name}（{n}）"

# 原图比目标更"高"时需要砍上下，焦点位置：
#   0.0 = 保留最上面   0.5 = 上下各砍一半（居中）   1.0 = 保留最下面
# 方图（2000x2000）最容易被切到主体：
#   人台/服装被切掉下半身 -> 调大，比如 0.65
#   头顶被切掉           -> 调小，比如 0.35
FOCUS_Y = 0.5

# 原图比目标更"宽"时需要砍左右，焦点位置：0.0 左 / 0.5 居中 / 1.0 右
FOCUS_X = 0.5

# 裁剪方式：
#   "cover"   = 先裁到目标比例再缩放，不留白（电商主图常规做法）
#   "contain" = 整张图缩进目标画布，四周补白，绝不裁掉内容
MODE = "cover"

# 补白颜色（MODE = contain 时生效）
PAD_COLOR = (255, 255, 255)

# JPG 质量 / 是否输出 JPG（False 则保持原扩展名，PNG 仍为 PNG）
QUALITY = 98
SAVE_AS_JPG = True

# 同时处理几张（机器吃力就调小到 2）
WORKERS = 3

# True = 输出已存在就跳过；False = 覆盖重出
SKIP_EXISTING = False

# 支持的源图后缀
EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}

# ============================================================

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_IN = BASE_DIR / "input"
DEFAULT_OUT = BASE_DIR / "output"

Image.MAX_IMAGE_PIXELS = None  # 电商大图（6000x9500 级别）不触发解压炸弹警告


def _anchor_value(anchor: str | None, fallback: float) -> float:
    """把 top/center/bottom 映射成 0~1 的比例。"""
    if not anchor:
        return fallback
    return {"top": 0.0, "center": 0.5, "bottom": 1.0}.get(anchor.lower(), fallback)


def load_image(path: Path) -> Image.Image:
    """读图 -> 修正手机 EXIF 方向 -> 统一成 RGB（透明铺白底）。"""
    with Image.open(path) as raw:
        raw.load()
        im = ImageOps.exif_transpose(raw)

        icc = im.info.get("icc_profile")

        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            im = im.convert("RGBA")
            canvas = Image.new("RGB", im.size, PAD_COLOR)
            canvas.paste(im, mask=im.split()[-1])
            im = canvas
        elif im.mode != "RGB":
            im = im.convert("RGB")

    if icc:
        im.info["icc_profile"] = icc
    return im


def crop_and_resize(im: Image.Image, tw: int, th: int,
                    focus_x: float, focus_y: float, mode: str) -> tuple[Image.Image, dict]:
    """把任意比例的原图处理成精确 tw x th，返回(新图, 处理记录)。"""
    sw, sh = im.size
    target_ratio = tw / th
    src_ratio = sw / sh
    info = {"src": f"{sw}x{sh}", "crop": "-", "scale": "-"}

    if mode == "contain":
        k = min(tw / sw, th / sh)
        nw, nh = max(1, int(round(sw * k))), max(1, int(round(sh * k)))
        resized = im.resize((nw, nh), Image.LANCZOS)
        canvas = Image.new("RGB", (tw, th), PAD_COLOR)
        canvas.paste(resized, ((tw - nw) // 2, (th - nh) // 2))
        info["scale"] = f"{k:.4f}"
        info["pad"] = f"{tw - nw}x{th - nh}"
        return canvas, info

    # ---- cover：先裁到目标比例 ----
    if abs(src_ratio - target_ratio) < 1e-6:
        crop_box = (0, 0, sw, sh)
    elif src_ratio > target_ratio:
        # 原图更宽 -> 砍左右
        new_w = min(sw, int(round(sh * target_ratio)))
        offset = int(round((sw - new_w) * focus_x))
        offset = max(0, min(sw - new_w, offset))
        crop_box = (offset, 0, offset + new_w, sh)
    else:
        # 原图更高 -> 砍上下
        new_h = min(sh, int(round(sw / target_ratio)))
        offset = int(round((sh - new_h) * focus_y))
        offset = max(0, min(sh - new_h, offset))
        crop_box = (0, offset, sw, offset + new_h)

    cropped = im.crop(crop_box)
    out = cropped.resize((tw, th), Image.LANCZOS)

    if crop_box != (0, 0, sw, sh):
        info["crop"] = f"{crop_box[2]-crop_box[0]}x{crop_box[3]-crop_box[1]}+{crop_box[0]}+{crop_box[1]}"
    info["scale"] = f"{tw / max(1, crop_box[2] - crop_box[0]):.4f}"
    return out, info


def collect_images(src_dir: Path, out_dir: Path) -> list[Path]:
    """递归收集源图，跳过 output 自己的目录。"""
    found: list[Path] = []
    out_resolved = out_dir.resolve()
    for root, dirs, files in os.walk(src_dir):
        root_p = Path(root)
        dirs[:] = [d for d in dirs if (root_p / d).resolve() != out_resolved
                   and not d.startswith(".")]
        for name in files:
            p = root_p / name
            if p.suffix.lower() in EXTS and not name.startswith("~$"):
                found.append(p)
    return sorted(found)


def out_path_for(src: Path, in_root: Path, out_root: Path, base_name: str,
                 seq: int = 0) -> Path:
    """成图放在与原图相同的相对目录里，文件名换成 方图/三比四/长图。"""
    rel = src.relative_to(in_root)
    ext = ".jpg" if SAVE_AS_JPG else rel.suffix.lower()
    stem = base_name if seq == 0 else SEQ_FORMAT.format(name=base_name, n=seq)
    return out_root / rel.parent / f"{stem}{ext}"


def process_group(srcs: list[Path], in_root: Path, out_root: Path, sizes, args) -> list[dict]:
    """处理同一个目录下的所有原图。

    同一目录里有多张原图时，每个尺寸档独立编号：
    第一张 -> 方图.jpg，第二张 -> 方图（1）.jpg，以此类推。
    """
    rows: list[dict] = []
    seq = {name: 0 for _, _, name in sizes}

    for src in srcs:
        try:
            im = load_image(src)
        except Exception as e:  # 坏图不拖垮整批
            rows.append({"src": str(src), "size": "-", "status": f"读图失败: {e}"})
            continue

        for tw, th, base in sizes:
            n = seq[base]
            dst = out_path_for(src, in_root, out_root, base, n)
            if SKIP_EXISTING and dst.exists():
                rows.append({"src": str(src), "size": f"{tw}x{th}", "out": str(dst),
                             "status": "已存在跳过"})
                continue
            seq[base] = n + 1
            try:
                img, info = crop_and_resize(im, tw, th, args.focus_x, args.focus_y, args.mode)
                if not args.dry_run:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    save_kw = {}
                    icc = im.info.get("icc_profile")
                    if icc:
                        save_kw["icc_profile"] = icc
                    if dst.suffix.lower() == ".jpg":
                        img.save(dst, "JPEG", quality=QUALITY, subsampling=0,
                                 optimize=True, progressive=True, **save_kw)
                    else:
                        img.save(dst, **save_kw)
                    if img is not im:
                        img.close()
                rows.append({"src": str(src), "size": f"{tw}x{th}", "out": str(dst),
                             "源尺寸": info["src"], "裁剪区": info["crop"],
                             "缩放": info["scale"], "status": "OK"})
            except Exception as e:
                rows.append({"src": str(src), "size": f"{tw}x{th}", "status": f"失败: {e}"})

        im.close()
    return rows


def parse_sizes(only: str | None):
    if not only:
        return SIZES
    key = only.lower().replace("×", "x").replace("*", "x").strip()
    picked = [s for s in SIZES if f"{s[0]}x{s[1]}" == key]
    if not picked:
        valid = ", ".join(f"{w}x{h}" for w, h, _ in SIZES)
        raise SystemExit(f"尺寸 {only} 不在配置里，可选：{valid}")
    return picked


def main() -> int:
    ap = argparse.ArgumentParser(description="批量裁剪三尺寸")
    ap.add_argument("--input", default=None, help="素材目录，默认 ./input")
    ap.add_argument("--output", default=None, help="输出目录，默认 ./output")
    ap.add_argument("--only", default=None, help="只跑一个尺寸，如 2000x2000")
    ap.add_argument("--focus-y", type=float, default=FOCUS_Y,
                    help="上下裁切焦点 0~1，默认 %.2f" % FOCUS_Y)
    ap.add_argument("--focus-x", type=float, default=FOCUS_X,
                    help="左右裁切焦点 0~1，默认 %.2f" % FOCUS_X)
    ap.add_argument("--anchor", default=None, choices=["top", "center", "bottom"],
                    help="一次性指定纵向焦点：top/center/bottom")
    ap.add_argument("--mode", default=MODE, choices=["cover", "contain"],
                    help="cover=裁满不留白，contain=整图装进画布补白")
    ap.add_argument("--dry-run", action="store_true", help="只算不写文件")
    args = ap.parse_args()

    args.focus_y = _anchor_value(args.anchor, args.focus_y)
    args.focus_x = max(0.0, min(1.0, args.focus_x))
    args.focus_y = max(0.0, min(1.0, args.focus_y))

    in_root = Path(args.input).resolve() if args.input else DEFAULT_IN
    out_root = Path(args.output).resolve() if args.output else DEFAULT_OUT
    sizes = parse_sizes(args.only)

    if not in_root.exists():
        in_root.mkdir(parents=True, exist_ok=True)
        print(f"[新建] 素材目录不存在的，已创建：{in_root}")
        print("       把图片放进去，再跑一次。")
        return 1

    files = collect_images(in_root, out_root)
    if not files:
        print(f"[空] {in_root} 里没找到图片（支持 {'/'.join(sorted(EXTS))}）")
        return 1

    print("=" * 62)
    print(f"素材目录 : {in_root}")
    print(f"输出目录 : {out_root}")
    print(f"尺寸档   : {', '.join(f'{w}x{h}' for w, h, _ in sizes)}")
    print(f"裁剪模式 : {args.mode}    纵向焦点 {args.focus_y:.2f}   横向焦点 {args.focus_x:.2f}")
    print(f"图片数量 : {len(files)} 张  ->  预计出图 {len(files) * len(sizes)} 张")
    if args.dry_run:
        print("当前是预演模式，不会写任何文件。")
    print("=" * 62)

    t0 = time.time()
    all_rows: list[dict] = []
    ok = fail = 0

    # 按目录分组：同一目录的图要串行分序号，避免 方图.jpg 互相覆盖
    groups: dict[Path, list[Path]] = {}
    for f in files:
        groups.setdefault(f.parent, []).append(f)

    with ThreadPoolExecutor(max_workers=max(1, WORKERS)) as pool:
        futures = {pool.submit(process_group, sorted(v), in_root, out_root, sizes, args): k
                   for k, v in groups.items()}
        done_files = 0
        for fut in as_completed(futures):
            rows = fut.result()
            for r in rows:
                if r["status"] == "OK":
                    ok += 1
                elif r["status"] != "已存在跳过":
                    fail += 1
                    print(f"  [!] {Path(r['src']).name} {r.get('size','')} -> {r['status']}")
            all_rows.extend(rows)
            done_files += len(groups[futures[fut]])
            print(f"  进度 {done_files}/{len(files)}  成功 {ok}  失败 {fail}", flush=True)

    # 写日志
    if not args.dry_run and all_rows:
        log = out_root / "裁剪日志.csv"
        log.parent.mkdir(parents=True, exist_ok=True)
        fields = ["src", "size", "out", "源尺寸", "裁剪区", "缩放", "status"]
        prev: list[dict] = []
        if log.exists():
            try:
                with log.open("r", encoding="utf-8-sig", newline="") as f:
                    prev = [r for r in csv.DictReader(f)
                            if (r.get("src"), r.get("size")) not in
                            {(x.get("src"), x.get("size")) for x in all_rows}]
            except Exception:
                prev = []
        with log.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            for r in prev + all_rows:
                w.writerow(r)
        print(f"\n日志：{log}")

    dur = time.time() - t0
    print("=" * 62)
    print(f"完成：成功 {ok} 张，失败 {fail} 张，用时 {dur:.1f} 秒")
    if not args.dry_run:
        print(f"  成图目录：{out_root}")
        print("  每个商品文件夹里：" + " / ".join(f"{n}.jpg" for _, _, n in sizes))
    print("=" * 62)
    return 0 if fail == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
