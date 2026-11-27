# -*- coding: utf-8 -*-
from __future__ import annotations
import argparse
import hashlib
import os
import shutil
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = ROOT / "models"
MODELS = {
    "u2net_human_seg.onnx": {
        "url": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net_human_seg.onnx",
        "md5": "c09ddc2e0104f800e3e1bb4652583d1f",
    },
    "u2net_cloth_seg.onnx": {
        "url": "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net_cloth_seg.onnx",
        "md5": "2434d1f3cb744e0e49386c906e5a08bb",
    },
}

def md5sum(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def download(name: str, url: str, expected_md5: str) -> None:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    target = MODEL_DIR / name
    if target.exists():
        actual = md5sum(target)
        if actual == expected_md5:
            print(f"[OK] 已存在且校验通过：{name}")
            return
        print(f"[warn] 校验不符，重新下载：{name} ({actual})")
        target.unlink()

    temp = target.with_suffix(target.suffix + ".part")
    if temp.exists():
        temp.unlink()
    print(f"[download] {name}")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response, temp.open("wb") as out:
            total = int(response.headers.get("Content-Length", "0") or "0")
            done = 0
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if total:
                    print(f"\r  {done / total * 100:6.2f}%  {done // (1024*1024)} / {total // (1024*1024)} MiB", end="", flush=True)
        print()
    except Exception:
        if temp.exists():
            temp.unlink()
        raise

    actual = md5sum(temp)
    if actual != expected_md5:
        temp.unlink(missing_ok=True)
        raise RuntimeError(f"{name} MD5 校验失败：{actual} != {expected_md5}")
    temp.replace(target)
    print(f"[OK] 下载并校验完成：{target}")

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    failed = False
    for name, meta in MODELS.items():
        path = MODEL_DIR / name
        if args.check_only:
            if not path.exists():
                print(f"[MISSING] {path}")
                failed = True
            else:
                actual = md5sum(path)
                ok = actual == meta["md5"]
                print(f"[{'OK' if ok else 'BAD'}] {name} md5={actual}")
                failed = failed or not ok
        else:
            try:
                download(name, meta["url"], meta["md5"])
            except Exception as exc:
                print(f"[ERROR] {name}: {exc}")
                print(f"手动下载地址：{meta['url']}")
                failed = True
    return 1 if failed else 0

if __name__ == "__main__":
    sys.exit(main())
