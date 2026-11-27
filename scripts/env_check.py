# -*- coding: utf-8 -*-
from __future__ import annotations
import argparse
import importlib
import hashlib
import os
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = ROOT / "models"
REQUIRED_MODELS = {
    "u2net_human_seg.onnx": "c09ddc2e0104f800e3e1bb4652583d1f",
    "u2net_cloth_seg.onnx": "2434d1f3cb744e0e49386c906e5a08bb",
}

def md5sum(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-missing-models", action="store_true")
    args = parser.parse_args()
    errors = []
    print("=" * 64)
    print("Cloth-aware cropper environment check")
    print("=" * 64)
    print(f"Python : {sys.version.split()[0]} ({sys.executable})")
    print(f"System : {platform.platform()}")
    print(f"Project: {ROOT}")
    if not ((3, 11) <= sys.version_info[:2] < (3, 14)):
        errors.append("Python 必须为 3.11 / 3.12 / 3.13")

    for name in ("numpy", "PIL", "cv2", "onnxruntime", "rembg"):
        try:
            module = importlib.import_module(name)
            version = getattr(module, "__version__", "unknown")
            print(f"[OK] {name}: {version}")
        except BaseException as exc:
            print(f"[ERROR] {name}: {exc}")
            errors.append(f"缺少依赖：{name}")

    try:
        import onnxruntime as ort
        print(f"Providers: {ort.get_available_providers()}")
    except Exception:
        pass

    for name, expected_md5 in REQUIRED_MODELS.items():
        path = MODEL_DIR / name
        if path.exists() and path.stat().st_size > 10_000_000:
            actual_md5 = md5sum(path)
            if actual_md5 == expected_md5:
                print(f"[OK] model: {name} ({path.stat().st_size / 1024 / 1024:.1f} MiB, md5 OK)")
            else:
                print(f"[BAD] model: {name} md5={actual_md5}")
                if not args.allow_missing_models:
                    errors.append(f"模型损坏或版本不符：{name}")
        else:
            print(f"[MISSING] model: {path}")
            if not args.allow_missing_models:
                errors.append(f"缺少模型：{name}")

    if not (ROOT / "input").exists():
        errors.append("缺少 input 文件夹")
    if not (ROOT / "assets").exists():
        errors.append("缺少 assets 文件夹")

    if not errors:
        result = subprocess.run([sys.executable, str(ROOT / "crop_batch.py"), "--self-test"], check=False)
        if result.returncode != 0:
            errors.append("裁剪几何自检失败")

    print("-" * 64)
    if errors:
        print("Environment check FAILED:")
        for item in errors:
            print(f"  - {item}")
        return 1
    print("Environment check PASSED")
    return 0

if __name__ == "__main__":
    sys.exit(main())
