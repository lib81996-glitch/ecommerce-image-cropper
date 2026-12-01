# -*- coding: utf-8 -*-
"""自测：造多比例测试图 -> 跑 batch_crop_3sizes -> 校验成图

新规则：成图放在与原图相同的相对目录，文件名统一叫 方图/三比四/长图，
同目录多张时自动加序号 方图（1）.jpg、方图（2）.jpg ...
"""
import csv
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "batch_crop_3sizes.py"
PY = sys.executable

tmp = Path(tempfile.mkdtemp(prefix="croptest_"))
src = tmp / "in"
out = tmp / "out"
src.mkdir(parents=True)

# 根目录放 5 张不同比例，子目录放 1 张
ROOT_CASES = [
    ("tall_2x3.jpg", (1200, 1800), "RGB"),   # 正好 2:3
    ("tall_3x4.png", (1200, 1600), "RGB"),   # 3:4
    ("square.jpg", (1000, 1000), "RGB"),     # 1:1
    ("wide.jpg", (1500, 900), "RGB"),        # 横图 -> 要砍左右
    ("alpha.png", (900, 1350), "RGBA"),      # 带透明 -> 应铺白
]
SUB_CASE = ("商品A/deep_2x3.jpg", (800, 1200), "RGB")

CASES = ROOT_CASES + [SUB_CASE]
for name, size, mode in CASES:
    p = src / name
    p.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGBA" if mode == "RGBA" else "RGB", size,
                   (0, 0, 0, 0) if mode == "RGBA" else (30, 90, 160))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, size[0] - 1, 8], fill=(255, 0, 0, 255) if mode == "RGBA" else (255, 0, 0))
    d.rectangle([0, size[1] - 9, size[0] - 1, size[1] - 1],
                fill=(0, 255, 0, 255) if mode == "RGBA" else (0, 255, 0))
    im.save(p)

SIZE_MAP = {"方图": (2000, 2000), "三比四": (1800, 2400), "长图": (2000, 3000)}
fail: list[str] = []


def run(extra, outdir):
    return subprocess.run([PY, str(SCRIPT), "--input", str(src), "--output", str(outdir)] + extra,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


print("### 1) cover 模式：文件名与序号")
r = run([], out)
if r.returncode != 0:
    print(r.stdout[-2000:]); print(r.stderr[-2000:])
    fail.append("cover 运行失败")
else:
    for base, (tw, th) in SIZE_MAP.items():
        # 根目录 5 张 -> 方图 / 方图（1）..（4）
        expect = [f"{base}.jpg"] + [f"{base}（{i}）.jpg" for i in range(1, len(ROOT_CASES))]
        for n in expect:
            p = out / n
            if not p.exists():
                fail.append(f"缺 {n}")
                continue
            with Image.open(p) as im:
                if im.size != (tw, th):
                    fail.append(f"尺寸错 {n}: {im.size} != {(tw, th)}")
        # 子目录 1 张 -> 无序号
        p = out / "商品A" / f"{base}.jpg"
        if not p.exists():
            fail.append(f"缺 商品A\\{base}.jpg")
        else:
            with Image.open(p) as im:
                if im.size != (tw, th):
                    fail.append(f"子目录尺寸错 商品A\\{base}.jpg: {im.size}")

    total = len(list(out.rglob("*.jpg")))
    print(f"   产出 {total} 张（期望 {len(CASES)*3}）")
    if total != len(CASES) * 3:
        fail.append(f"总数不对 {total}")
    print("   根目录:", sorted(p.name for p in out.glob("*.jpg")))
    print("   子目录:", sorted(p.name for p in (out / "商品A").glob("*.jpg")))

    # 按文件名排序后的实际序号：alpha=0 square=1 tall_2x3=2 tall_3x4=3 wide=4
    order = sorted(n for n, _, _ in ROOT_CASES)
    print(f"   排序: {order}")

    # alpha 排第 0 位 -> 方图.jpg，检查透明是否铺白
    p = out / "方图.jpg"
    if p.exists():
        with Image.open(p) as im:
            px = im.getpixel((5, 1000))
            print(f"   alpha 铺白检查: {px}")
            if sum(px) < 600:
                fail.append(f"透明未铺白: {px}")

print("\n### 2) 横图是否走左右裁")
rows = list(csv.DictReader(open(out / "裁剪日志.csv", encoding="utf-8-sig")))
w = [r for r in rows if "wide" in r["src"] and r["size"] == "2000x2000"]
if w:
    print(f"   wide 裁剪区={w[0]['裁剪区']} 源={w[0]['源尺寸']}")
    if w[0]["裁剪区"] == "-":
        fail.append("横图未执行左右裁剪")
else:
    fail.append("日志缺 wide 记录")

print("\n### 3) contain 模式")
out2 = tmp / "out_contain"
r2 = run(["--mode", "contain"], out2)
if r2.returncode != 0:
    fail.append("contain 运行失败")
else:
    # wide 排序第 4 位 -> 方图（4）.jpg
    p = out2 / "方图（4）.jpg"
    if not p.exists():
        fail.append("contain 缺 wide 的方图")
    else:
        with Image.open(p) as im:
            print(f"   尺寸={im.size} 顶部像素={im.getpixel((1000,5))}")
            if im.size != (2000, 2000):
                fail.append(f"contain 尺寸错 {im.size}")
            if sum(im.getpixel((1000, 5))) < 700:
                fail.append("contain 未补白")

print("\n### 4) --only 单尺寸")
out3 = tmp / "out_only"
r3 = run(["--only", "2000x2000"], out3)
if r3.returncode != 0:
    fail.append("--only 失败")
else:
    names = sorted(p.name for p in out3.glob("*.jpg"))
    n = len(list(out3.rglob("*.jpg")))
    print(f"   产出 {n} 张: {names}")
    if n != len(CASES):
        fail.append(f"--only 数量不对 {n}")
    if any(not x.startswith("方图") for x in names):
        fail.append(f"--only 混入其它尺寸 {names}")

print("\n### 5) dry-run 不落盘")
out4 = tmp / "out_dry"
r4 = run(["--dry-run"], out4)
if r4.returncode != 0:
    fail.append("dry-run 失败")
elif out4.exists() and any(out4.rglob("*.jpg")):
    fail.append("dry-run 竟然写了文件")
else:
    print("   未写文件 OK")

print("\n### 6) 空目录容错")
empty = tmp / "empty"; empty.mkdir()
r5 = subprocess.run([PY, str(SCRIPT), "--input", str(empty), "--output", str(tmp / "o5")],
                    capture_output=True, text=True, encoding="utf-8", errors="replace")
print(f"   返回码={r5.returncode}（期望 1）")
if r5.returncode != 1:
    fail.append("空目录未返回 1")

print("\n" + "=" * 50)
if fail:
    print("失败项：")
    for f in fail:
        print("  x", f)
else:
    print("全部通过")
print("=" * 50)
shutil.rmtree(tmp, ignore_errors=True)
sys.exit(1 if fail else 0)
