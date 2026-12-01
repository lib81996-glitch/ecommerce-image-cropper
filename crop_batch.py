# -*- coding: utf-8 -*-
"""
服装分割感知批量裁剪器 v4.10

核心规则（横向居中 2026-09-22 起三种模式统一）：
- 横向居中（sy / kz / qs 全部适用，2026-10-31）：
      在每个尺寸实际可见的纵向区段内，按主体连通轮廓的左右外缘居中。
      保留伸出的袖口、手肘及成片分离面料；按人物位置、面积和宽度过滤
      角标、散点、孤立细线。识别失败或边缘框异常时沿用原有基准回退。
      裁剪窗口同时保护参照框和可见主体外缘；日志记录实际左右边距与居中受限状态。
- qs/full：人物整体框上下都留距离：顶部 55px，底部至少 250px。
- sy：上面留距离——头顶距顶部不少于 140px；
      底部锚定"面料分割识别的上衣/裤子分割线"（upper 下摆），分割线距主图底部 260px。
      如果 upper 不可信、任一主图几何条件不成立、或分割线下方真实画面不足 260px，
      三个主图统一兜底：人物底部直接贴合主图底边，只保留头顶距离（不报失败）。
- kz（2026-09-22 更新）：顶部贴合不裁剪——像素扫描出的真实内容框顶部紧贴主图顶边，
      不留顶部空白、不裁掉任何内容；底部保留白边——内容底部（鞋底）距主图底部 250px；
      左右居中——用主体连通轮廓扫出真实左右边缘，取中点对齐画布中心
      （不用宽阈值内容框中心，后者会被白底淡污渍拽偏）；同时用宽松内容框锁住裁切
      窗口，保证不裁到任何内容。缩放取高/宽约束较小值以保证内容完整入框。
      不再依赖 upper/lower 分割线锚点（裤装图里没有上衣，AI 给的 upper 是幻觉且位置随机，
      会把同款多张图裁成多个样子）。
      回退链：边缘扫描失败/边缘框过宽过窄 → 退回人物框中心；内容扫描失败 → 退回人物框；
      仍不成立则走兜底逻辑。
- 不补边、不模糊；裁剪框超出真实源画面即失败。
- 仅生成三个主图尺寸，不再生成车图。
- 主图角标固定左 80px、上 80px。
- 递归处理 input 子文件夹，并在 output 中保留对应文件夹结构。
- 三张主图任意一张失败时，将原图移动到独立失败目录，并保留输入文件夹名称及内部层级。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

PROJECT_DIR = Path(__file__).resolve().parent
from watermarking import (
    FolderWatermarks, apply_watermark, avoid_watermark, foreground_mask, is_watermark_path,
)

os.environ.setdefault("U2NET_HOME", str(PROJECT_DIR / "models"))

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps, ImageFilter

try:
    from rembg import new_session
except BaseException as exc:  # rembg may raise SystemExit when backend is missing
    new_session = None
    REMBG_IMPORT_ERROR = exc
else:
    REMBG_IMPORT_ERROR = None

SCRIPT_VERSION = "2026-10-31-v4.10-visible-contour-center-arabic-names"
SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}

MASTER_TARGETS = [
    ("2000x2000", 2000, 2000),
    ("1800x2400", 1800, 2400),
    ("2000x3000", 2000, 3000),
]
PREFIX_MAP = {
    "2000x2000": "方图", "800x800": "方图",
    "2000x3000": "长图", "800x1200": "长图",
    "1800x2400": "三比四", "750x1000": "三比四",
}
MASTER_NAMES = {name for name, _, _ in MASTER_TARGETS}
MODE_SEPARATORS = " _-.()（）[]{}"

DEFAULT_CONFIG: dict[str, Any] = {
    "mask_threshold": 8,
    "alignment_gray_threshold": 230,
    "alignment_component_min_area_ratio": 0.005,
    "sy_upper_bottom_margin": 260,
    "sy_head_min_top": 140,
    "sy_fallback_top_min": 140,
    "kz_lower_top_margin": 160,
    "kz_lower_bottom_margin": 250,
    "kz_fallback_bottom_margin": 250,
    "kz_content_gray_threshold": 245,
    "kz_content_ratio": 0.01,
    "kz_content_pad_ratio_x": 0.12,
    "kz_content_pad_ratio_y": 0.15,
    "kz_edge_run_ratio": 0.30,
    "kz_edge_min_run_frac": 0.05,
    "kz_edge_min_width_ratio": 0.35,
    "kz_edge_guard_ratio": 1.02,
    "kz_edge_min_span_ratio": 0.005,
    "qs_top_margin": 55,
    "qs_bottom_margin": 250,
    "overlay_left": 80,
    "overlay_top": 80,
    "upper_min_area_ratio_person": 0.05,
    "upper_min_height_ratio_person": 0.18,
    "lower_min_area_ratio_person": 0.06,
    "lower_min_height_ratio_person": 0.25,
    "cloth_min_dominant_share": 0.55,
    "cloth_min_bbox_overlap_person": 0.70,
    "jpeg_quality": 98,
    "jpeg_subsampling": 0,
    "jpeg_progressive": True,
    "png_compress_level": 6,
    "webp_method": 6,
    "enable_sharpen_master": True,
    "sharpen_master_radius": 1.0,
    "sharpen_master_percent": 50,
    "sharpen_master_threshold": 10,
    "enable_sharpen_small": True,
    "sharpen_small_radius": 0.8,
    "sharpen_small_percent": 45,
    "sharpen_small_threshold": 10,
    "move_failed_originals": True,
    "failed_originals_root": "裁剪失败原图",
    "generate_preview": False,
}

BBox = tuple[int, int, int, int]


@dataclass
class MaskInfo:
    bbox: BBox
    area: int
    dominant_share: float
    component_count: int

    @property
    def width(self) -> int:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> int:
        return self.bbox[3] - self.bbox[1]


@dataclass
class CropPlan:
    scale: float
    crop_box: BBox
    strategy: str
    metrics: dict[str, float]


def safe_int(value: float) -> int:
    return int(round(float(value)))


def load_config(path: Path) -> dict[str, Any]:
    config = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                config.update(loaded)
        except Exception as exc:
            print(f"[warn] config.json 读取失败，使用默认值：{exc}")
    return config


def _starts_with_mode(stem: str, marker: str) -> bool:
    if not stem.startswith(marker):
        return False
    if len(stem) == len(marker):
        return True
    next_char = stem[len(marker)]
    return next_char in MODE_SEPARATORS or next_char.isdigit()


def detect_mode_token(text: str) -> str | None:
    stem = Path(text).stem.strip().lower()
    if _starts_with_mode(stem, "sy"):
        return "sy"
    if _starts_with_mode(stem, "kz"):
        return "kz"
    if _starts_with_mode(stem, "qs"):
        return "qs"
    if _starts_with_mode(stem, "fullbody") or _starts_with_mode(stem, "full"):
        return "qs"
    normalized = re.sub(r"[\s_.\-()（）\[\]{}]+", "_", stem).strip("_")
    if normalized.startswith("halfbody_sy") or normalized.startswith("half_sy"):
        return "sy"
    if normalized.startswith("halfbody_kz") or normalized.startswith("half_kz"):
        return "kz"
    return None


def detect_mode(image_path: Path, input_dir: Path) -> tuple[str | None, str]:
    mode = detect_mode_token(image_path.name)
    if mode:
        return mode, "filename"
    try:
        rel_parent = image_path.parent.relative_to(input_dir)
        for part in reversed(rel_parent.parts):
            mode = detect_mode_token(part)
            if mode:
                return mode, f"folder:{part}"
    except ValueError:
        pass
    return None, ""


def clean_output_stem(image_path: Path) -> str:
    stem = image_path.stem.strip()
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


def keep_chinese(text: str) -> str:
    """只保留中文字符（CJK 统一表意文字），并进一步去掉尺码/货号相关词。

    先去除尺码字母(M/L/XL)、货号、数字等非中文，再删掉「货号/尺码/尺寸/码」等
    尺码与货号标记，最终只留描述性中文品名。

    例：'KZ春季新款卫衣M码AB123' -> '春季新款卫衣'
        '连衣裙S码货号KZ8821'    -> '连衣裙'
    """
    text = re.sub(r"[^\u4e00-\u9fff]", "", text)
    for token in ("货号", "尺码", "尺寸", "码"):
        text = text.replace(token, "")
    return text


def iter_image_paths(
    input_dir: Path, recursive: bool, *, exclude_watermarks: bool = False,
) -> Iterable[Path]:
    pattern = "**/*" if recursive else "*"
    for path in sorted(input_dir.glob(pattern)):
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS:
            if not exclude_watermarks or not is_watermark_path(path):
                yield path


def bbox_intersection_ratio(inner: BBox, outer: BBox) -> float:
    x1 = max(inner[0], outer[0]); y1 = max(inner[1], outer[1])
    x2 = min(inner[2], outer[2]); y2 = min(inner[3], outer[3])
    intersection = max(0, x2 - x1) * max(0, y2 - y1)
    area = max(1, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    return intersection / area


def mask_to_info(
    mask: Image.Image,
    threshold: int,
    person_bbox: BBox | None = None,
    keep_multiple: bool = False,
) -> tuple[MaskInfo | None, np.ndarray]:
    arr = np.asarray(mask.convert("L"))
    _, binary = cv2.threshold(arr, threshold, 255, cv2.THRESH_BINARY)

    if person_bbox is not None:
        clipped = np.zeros_like(binary)
        x1, y1, x2, y2 = person_bbox
        pad_x = max(2, int((x2 - x1) * 0.03))
        pad_y = max(2, int((y2 - y1) * 0.03))
        xa = max(0, x1 - pad_x); ya = max(0, y1 - pad_y)
        xb = min(binary.shape[1], x2 + pad_x); yb = min(binary.shape[0], y2 + pad_y)
        clipped[ya:yb, xa:xb] = binary[ya:yb, xa:xb]
        binary = clipped

    kernel = np.ones((3, 3), np.uint8)
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel, iterations=1)
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel, iterations=2)

    n, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    if n <= 1:
        return None, binary

    component_stats = []
    for idx in range(1, n):
        area = int(stats[idx, cv2.CC_STAT_AREA])
        if area > 0:
            component_stats.append((idx, area))
    if not component_stats:
        return None, binary

    component_stats.sort(key=lambda item: item[1], reverse=True)
    largest_area = component_stats[0][1]
    if keep_multiple:
        min_area = max(64, int(largest_area * 0.02))
        selected = [idx for idx, area in component_stats if area >= min_area]
    else:
        selected = [component_stats[0][0]]

    selected_mask = np.isin(labels, selected)
    ys, xs = np.where(selected_mask)
    if len(xs) == 0:
        return None, binary

    area = int(selected_mask.sum())
    bbox = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
    info = MaskInfo(
        bbox=bbox,
        area=area,
        dominant_share=largest_area / max(1, area),
        component_count=len(selected),
    )
    return info, (selected_mask.astype(np.uint8) * 255)


def validate_cloth_info(
    cloth: MaskInfo | None,
    person: MaskInfo,
    kind: str,
    config: dict[str, Any],
) -> tuple[bool, str, dict[str, float]]:
    if cloth is None:
        return False, f"missing_{kind}", {}

    area_ratio = cloth.area / max(1, person.area)
    height_ratio = cloth.height / max(1, person.height)
    overlap_ratio = bbox_intersection_ratio(cloth.bbox, person.bbox)
    center_y = (cloth.bbox[1] + cloth.bbox[3]) / 2
    person_top = person.bbox[1]
    person_height = person.height

    metrics = {
        "area_ratio_person": area_ratio,
        "height_ratio_person": height_ratio,
        "dominant_share": cloth.dominant_share,
        "bbox_overlap_person": overlap_ratio,
    }

    if kind == "upper":
        if area_ratio < float(config["upper_min_area_ratio_person"]):
            return False, "upper_area_too_small", metrics
        if height_ratio < float(config["upper_min_height_ratio_person"]):
            return False, "upper_height_too_small", metrics
        if center_y > person_top + person_height * 0.80:
            return False, "upper_position_abnormal", metrics
    else:
        if area_ratio < float(config["lower_min_area_ratio_person"]):
            return False, "lower_area_too_small", metrics
        if height_ratio < float(config["lower_min_height_ratio_person"]):
            return False, "lower_height_too_small", metrics
        if center_y < person_top + person_height * 0.25:
            return False, "lower_position_abnormal", metrics

    if cloth.dominant_share < float(config["cloth_min_dominant_share"]):
        return False, f"{kind}_fragmented", metrics
    if overlap_ratio < float(config["cloth_min_bbox_overlap_person"]):
        return False, f"{kind}_outside_person", metrics
    return True, "", metrics


def choose_crop_left(
    image_width: int,
    scale: float,
    ref_bbox: BBox,
    target_width: int,
    center_bbox: BBox | None = None,
) -> tuple[int | None, str]:
    """定裁切窗口的左边界。

    ref_bbox   ：**不许裁到**的范围（窗口必须完整包住它）；
    center_bbox：**用来对齐画布中心**的范围（缺省与 ref_bbox 相同）。

    2026-09-22 拆分原因：kz 需要「用紧贴裤子的左右边缘定中心」，
    但「用宽松内容框保证不裁到东西」——两者若共用同一个框，
    污渍只要混进内容框就会同时污染居中基准。
    """
    scaled_width = safe_int(image_width * scale)
    if scaled_width < target_width:
        return None, "scaled_source_width_too_small"

    ref_left = ref_bbox[0] * scale
    ref_right = ref_bbox[2] * scale
    # 合法区间：窗口既不能切掉 ref 左边，也不能切掉 ref 右边。
    low = max(0.0, ref_right - target_width)
    high = min(float(scaled_width - target_width), ref_left)
    if low > high + 1.0:
        return None, "reference_width_does_not_fit"

    if center_bbox is None:
        # 保留原有的浮点运算顺序，确保 sy/qs 等旧调用路径逐字节不变。
        desired = (ref_left + ref_right) / 2.0 - target_width / 2.0
    else:
        center_mid = (center_bbox[0] + center_bbox[2]) / 2.0 * scale
        desired = center_mid - target_width / 2.0

    crop_left = safe_int(min(max(desired, low), high))
    crop_left = max(0, min(crop_left, scaled_width - target_width))
    if ref_left < crop_left - 1.5 or ref_right > crop_left + target_width + 1.5:
        return None, "reference_width_rounding_overflow"
    return crop_left, ""


def finalize_plan(
    image_size: tuple[int, int],
    ref_bbox: BBox,
    scale: float,
    crop_top_float: float,
    target_w: int,
    target_h: int,
    strategy: str,
    metrics: dict[str, float],
    center_bbox: BBox | None = None,
) -> tuple[CropPlan | None, str]:
    if not np.isfinite(scale) or scale <= 0:
        return None, "invalid_scale"

    image_w, image_h = image_size
    scaled_w = safe_int(image_w * scale)
    scaled_h = safe_int(image_h * scale)
    crop_top = safe_int(crop_top_float)
    protected_bbox = ref_bbox
    if center_bbox is not None:
        protected_bbox = (min(ref_bbox[0], center_bbox[0]), ref_bbox[1],
                          max(ref_bbox[2], center_bbox[2]), ref_bbox[3])
    crop_left, reason = choose_crop_left(
        image_w, scale, protected_bbox, target_w, center_bbox=center_bbox
    )
    if crop_left is None:
        return None, reason

    if crop_top < 0:
        return None, "crop_top_outside_source"
    if crop_top + target_h > scaled_h:
        return None, "crop_bottom_outside_source"

    # 用最终窗口记录真实横向边距；源图边界或保护框限制居中时明确标记。
    metrics = dict(metrics)
    horizontal = center_bbox if center_bbox is not None else ref_bbox
    left_margin = horizontal[0] * scale - crop_left
    right_margin = target_w - (horizontal[2] * scale - crop_left)
    metrics.update({
        "horizontal_left_margin": left_margin,
        "horizontal_right_margin": right_margin,
        "horizontal_center_offset": (left_margin - right_margin) / 2.0,
        "horizontal_center_constrained": abs(left_margin - right_margin) > 2.0,
    })
    return CropPlan(
        scale=scale,
        crop_box=(crop_left, crop_top, crop_left + target_w, crop_top + target_h),
        strategy=strategy,
        metrics=metrics,
    ), ""


def plan_sy_cloth(
    image_size: tuple[int, int], person: MaskInfo, upper: MaskInfo,
    target_w: int, target_h: int, config: dict[str, Any],
    edge_box: tuple[int, int] | None = None,
    edge_provider: Any = None,
) -> tuple[CropPlan | None, str]:
    bottom_margin = float(config["sy_upper_bottom_margin"])
    head_min = float(config["sy_head_min_top"])
    p_top = person.bbox[1]
    u_left, _, u_right, u_bottom = upper.bbox
    # 分割线 = 面料识别出的上衣下摆（upper mask 底部）。
    gap_head_to_split = u_bottom - p_top
    if gap_head_to_split <= 0:
        return None, "upper_geometry_invalid"

    max_scale_head = (target_h - bottom_margin - head_min) / gap_head_to_split
    max_scale_width = target_w / max(1, u_right - u_left)
    scale = min(max_scale_head, max_scale_width)

    # 硬条件：分割线下方必须有足够真实源画面形成 260px 区域。
    real_source_gap = scale * (image_size[1] - u_bottom)
    if real_source_gap < bottom_margin - 0.5:
        return None, "upper_bottom_source_gap_lt_260"

    crop_top = scale * u_bottom - (target_h - bottom_margin)
    head_margin = scale * p_top - crop_top
    if head_margin < head_min - 0.5:
        return None, "head_top_margin_lt_140"

    # 2026-09-18 A 方案（顶锚优先）：头→分割线距离偏短时（拎包/短马甲等
    # upper mask 下摆偏上），底锚会把头顶留白被动拉大、人物整体下沉。
    # 此时改用顶锚：头顶固定 head_min，底部自然延伸贴内容，与方图/三比四对齐。
    top_anchor_crop_top = scale * p_top - head_min
    if top_anchor_crop_top > crop_top + 0.5:
        crop_top = top_anchor_crop_top
        head_margin = scale * p_top - crop_top
        active_anchor = "head_top"
    else:
        active_anchor = "split_bottom"

    metrics = {
        "active_anchor": active_anchor,
        "head_top_margin": head_margin,
        "upper_bottom_margin": bottom_margin,
        "real_source_gap_below_split": real_source_gap,
    }
    # 横向居中（2026-09-22）：
    # 与 kz 同源，用可见主体连通轮廓的左右外缘中点对齐画布。
    # 关键：只扫描**裁切窗口实际可见的纵向区段**——整图最宽处可能是画外的
    # 宽裤脚/地面，用它定中心会让可见主体偏位。纵向锚点逻辑完全不动。
    resolved = _pick_edge_box(edge_box, edge_provider, scale, crop_top, target_h)
    center_bbox: BBox | None = None
    if resolved is not None and resolved[1] - resolved[0] >= 4:
        min_w = max(8.0, (u_right - u_left) * float(config.get("kz_edge_min_width_ratio", 0.35)))
        if (resolved[1] - resolved[0]) >= min_w:
            center_bbox = (resolved[0], u_bottom, resolved[1], u_bottom)
            metrics["horiz_ref"] = "garment_edges"
            metrics["edge_left"] = float(resolved[0])
            metrics["edge_right"] = float(resolved[1])
            metrics["edge_mid"] = float((resolved[0] + resolved[1]) / 2.0)
    if center_bbox is None:
        metrics["horiz_ref"] = "upper_bbox"
    return finalize_plan(
        image_size, upper.bbox, scale, crop_top,
        target_w, target_h, "cloth_upper", metrics, center_bbox=center_bbox,
    )


def plan_kz_cloth(
    image_size: tuple[int, int], person: MaskInfo, lower: MaskInfo,
    upper: MaskInfo | None,
    target_w: int, target_h: int, config: dict[str, Any],
) -> tuple[CropPlan | None, str]:
    top_margin = float(config["kz_lower_top_margin"])
    bottom_margin = float(config["kz_lower_bottom_margin"])
    p_bottom = person.bbox[3]
    # 顶部锚点 = 上衣/裤子分割线（upper 下摆）；upper 缺失时退回裤子顶。
    if upper is not None:
        anchor_y = upper.bbox[3]
        anchor_name = "garment_split"
    else:
        anchor_y = lower.bbox[1]
        anchor_name = "lower_top"
    span = p_bottom - anchor_y
    if span <= 0:
        return None, "kz_anchor_invalid"

    scale_width = target_w / max(1, lower.width)

    # 标准路径：分割线距顶 160px，人物下沿（脚底）距底不少于 250px。
    scale_height = (target_h - top_margin - bottom_margin) / span
    scale = min(scale_height, scale_width)
    crop_top = scale * anchor_y - top_margin
    actual_bottom = target_h - (scale * p_bottom - crop_top)
    if actual_bottom >= bottom_margin - 0.5:
        plan, reason = finalize_plan(
            image_size, lower.bbox, scale, crop_top,
            target_w, target_h, "cloth_lower_split", metrics={
                "kz_top_anchor": anchor_name,
                "kz_top_margin": top_margin,
                "lower_bottom_margin": actual_bottom,
            },
        )
        if plan is not None:
            return plan, reason

    # 兜底路径：源图下方画面不够留 250px 时，保持顶部锚点（分割线 160px）不变，
    # 人物底部直接贴合主图底边（贴底出图，不报失败）。
    scale_fit = min((target_h - top_margin) / span, scale_width)
    crop_top_fit = scale_fit * anchor_y - top_margin
    metrics_fit = {
        "kz_top_anchor": anchor_name,
        "kz_top_margin": top_margin,
        "person_bottom_margin": target_h - (scale_fit * p_bottom - crop_top_fit),
    }
    return finalize_plan(
        image_size, lower.bbox, scale_fit, crop_top_fit,
        target_w, target_h, "cloth_lower_split_bottom_fit", metrics_fit,
    )


def detect_content_bounds(image: Image.Image, config: dict[str, Any]) -> BBox | None:
    """像素扫描真实内容外接框（kz 顶部贴合规则用）。

    - 白底图按「灰度 < kz_content_gray_threshold」判定内容像素；
    - 行/列内容占比低于 kz_content_ratio 的视为噪点（水印、灰尘、反光）忽略；
    - 先按长边 1600 缩小再扫描，坐标按比例还原，兼顾内存与耗时。
    """
    gray_thresh = float(config.get("kz_content_gray_threshold", 245))
    ratio = float(config.get("kz_content_ratio", 0.01))
    width, height = image.size
    factor = 1600.0 / max(1, max(width, height))
    if factor < 1.0:
        small = image.convert("L").resize(
            (max(1, int(width * factor)), max(1, int(height * factor))), Image.BILINEAR
        )
        inverse = 1.0 / factor
    else:
        small = image.convert("L")
        inverse = 1.0
    array = np.asarray(small)
    mask = array < gray_thresh
    rows = np.where(mask.mean(axis=1) > ratio)[0]
    cols = np.where(mask.mean(axis=0) > ratio)[0]
    if len(rows) == 0 or len(cols) == 0:
        return None
    left = int(cols[0] * inverse)
    top = int(rows[0] * inverse)
    right = int(min(width, (cols[-1] + 1) * inverse))
    bottom = int(min(height, (rows[-1] + 1) * inverse))
    if right - left < 2 or bottom - top < 2:
        return None
    return (left, top, right, bottom)


def scan_gray_array(image: Image.Image) -> tuple[np.ndarray, float, int]:
    """生成用于边缘扫描的灰度数组（长边压到 1600）。

    返回 (array, inverse, width)：inverse 为「扫描坐标 × inverse = 源图坐标」。
    同一张图三个尺寸共用一份数组，避免重复缩放。
    """
    width, height = image.size
    factor = 1600.0 / max(1, max(width, height))
    if factor < 1.0:
        array = np.asarray(image.convert("L").resize(
            (max(1, int(width * factor)), max(1, int(height * factor))), Image.BILINEAR
        ))
        return array, 1.0 / factor, width
    return np.asarray(image.convert("L")), 1.0, width


def scan_edges_in_array(
    array: np.ndarray, inverse: float, width: int,
    config: dict[str, Any], band: tuple[float, float] | None = None,
    subject_bbox: BBox | None = None,
) -> tuple[int, int] | None:
    """按可见区段内的主体连通轮廓取外缘，保留短手肘、袖口等突出部分。

    用人物框选择主体，按连通块面积和宽度排除角标、散点与孤立细线；
    同时保留人物范围内成片的分离面料。区段外的裤脚不参与居中。
    """
    top, bottom = 0, array.shape[0]
    if band is not None:
        top = max(0, int(np.floor(band[0] / inverse)))
        bottom = min(array.shape[0], int(np.ceil(band[1] / inverse)))
    if bottom - top < 4 or array.shape[1] < 4:
        return None
    rows = array[top:bottom]
    # 比旧内容框阈值略严格，减少白底淡影；浅色主体扫描不足时沿用人物框回退。
    threshold = float(config.get("alignment_gray_threshold", 230))
    binary = (rows < threshold).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    if count <= 1:
        return None
    min_width = max(3, int(rows.shape[1] * float(config.get("kz_edge_min_span_ratio", 0.005))))
    candidates = [i for i in range(1, count)
                  if stats[i, cv2.CC_STAT_WIDTH] >= min_width
                  and stats[i, cv2.CC_STAT_HEIGHT] >= 3
                  and stats[i, cv2.CC_STAT_AREA] >= 16]
    if subject_bbox is not None:
        x1, y1, x2, y2 = subject_bbox
        xa = max(0, int(np.floor(x1 / inverse)))
        xb = min(rows.shape[1], int(np.ceil(x2 / inverse)))
        ya = max(0, int(np.floor(y1 / inverse)) - top)
        yb = min(rows.shape[0], int(np.ceil(y2 / inverse)) - top)
        if xb <= xa or yb <= ya:
            return None
        inside = np.bincount(labels[ya:yb, xa:xb].ravel(), minlength=count)
        candidates = [i for i in candidates if inside[i] >= stats[i, cv2.CC_STAT_AREA] * 0.5]
    if not candidates:
        return None
    largest = max(int(stats[i, cv2.CC_STAT_AREA]) for i in candidates)
    min_area = max(16, largest * float(config.get("alignment_component_min_area_ratio", 0.005)))
    kept = [i for i in candidates if stats[i, cv2.CC_STAT_AREA] >= min_area]
    left_col = min(int(stats[i, cv2.CC_STAT_LEFT]) for i in kept)
    right_col = max(int(stats[i, cv2.CC_STAT_LEFT] + stats[i, cv2.CC_STAT_WIDTH]) for i in kept)
    left = int(left_col * inverse)
    right = min(width, int(np.ceil(right_col * inverse)))
    if right - left < max(4, int(width * 0.02)):
        return None
    return left, right


def detect_garment_edges(
    image: Image.Image, config: dict[str, Any],
    band: tuple[float, float] | None = None,
) -> tuple[int, int] | None:
    """扫描可见主体的完整连通轮廓；不按列连续长度截掉手肘等真实外缘。"""
    array, inverse, width = scan_gray_array(image)
    return scan_edges_in_array(array, inverse, width, config, band)


def make_edge_provider(
    image: Image.Image, config: dict[str, Any],
    guard_bbox: BBox, person_bbox: BBox,
):
    """构造「给纵向区段 → 返回左右边缘框」的提供器。

    内部只缩放一次灰度数组，三个尺寸复用；返回 (provider, state)，
    state 记录最后一次结果，供日志打印。
    同时做异常守卫：边缘框宽于参照框时判定为污渍连片，退回人物框中心。
    """
    array, inverse, width = scan_gray_array(image)
    guard_w = max(1, guard_bbox[2] - guard_bbox[0])
    ratio = float(config.get("kz_edge_guard_ratio", 1.02))
    state: dict[str, Any] = {"box": (person_bbox[0], person_bbox[2]), "source": "person_bbox"}

    def provider(band: tuple[float, float] | None = None):
        edge = scan_edges_in_array(array, inverse, width, config, band, subject_bbox=person_bbox)
        if edge is None:
            box, source = (person_bbox[0], person_bbox[2]), "person_bbox"
        elif (edge[1] - edge[0]) > guard_w * ratio:
            box, source = (person_bbox[0], person_bbox[2]), "person_bbox"
        else:
            box, source = edge, "subject_components"
        state["box"], state["source"] = box, source
        return box, source

    return provider, state


def resolve_center_edges(
    image: Image.Image, config: dict[str, Any],
    guard_bbox: BBox, person_bbox: BBox,
    band: tuple[float, float] | None = None,
) -> tuple[tuple[int, int], str]:
    """一次性解析「左右边缘框」（带异常守卫），供无需分尺寸的场景使用。

    guard_bbox：判断边缘框是否被污渍撑开的参照范围（一般传"内容/人物"范围）。
    边缘框宽于参照的 kz_edge_guard_ratio 倍 → 判定为污渍连片，退回人物框中心。
    """
    provider, _ = make_edge_provider(image, config, guard_bbox, person_bbox)
    return provider(band)


def _band_of(scale: float, crop_top: float, target_h: int) -> tuple[float, float]:
    """由已定的纵向裁切窗口反推源图上的可见区段（左/右居中不受其影响）。"""
    return (crop_top / scale, (crop_top + target_h) / scale)


def _pick_edge_box(
    edge_box: tuple[int, int] | None,
    edge_provider: Any,
    scale: float, crop_top: float, target_h: int,
) -> tuple[int, int] | None:
    """优先用「按可见区段扫描」的提供器，否则退回调用方直接给的边缘框。"""
    if edge_provider is not None:
        box, _ = edge_provider(_band_of(scale, crop_top, target_h))
        return box
    return edge_box


def clamp_content_to_person(content: BBox, person_bbox: BBox, config: dict[str, Any]) -> BBox:
    """把像素扫描出的内容框按人物框做「有界微调」。

    上下左右允许超出人物框的幅度受限（默认横 12% / 纵 15% 人物尺寸）：
    既容纳 mask 漏检的部分（如鞋底比人物框低百余像素），
    又挡住白底上的淡色噪点/水印把内容框拉飞到整幅图宽。
    """
    pad_ratio_x = float(config.get("kz_content_pad_ratio_x", 0.12))
    pad_ratio_y = float(config.get("kz_content_pad_ratio_y", 0.15))
    s_left, s_top, s_right, s_bottom = content
    p_left, p_top, p_right, p_bottom = person_bbox
    pad_x = max(4.0, (p_right - p_left) * pad_ratio_x)
    pad_y = max(4.0, (p_bottom - p_top) * pad_ratio_y)
    left = int(max(min(s_left, p_left), p_left - pad_x))
    right = int(min(max(s_right, p_right), p_right + pad_x))
    top = int(max(0, max(min(s_top, p_top), p_top - pad_y)))
    bottom = int(min(max(s_bottom, p_bottom), p_bottom + pad_y))
    if right - left < 2 or bottom - top < 2:
        return person_bbox
    return (left, top, right, bottom)


def plan_kz_top_fit(
    image_size: tuple[int, int], content: BBox,
    target_w: int, target_h: int, config: dict[str, Any],
    edge_box: tuple[int, int] | None = None,
    edge_provider: Any = None,
) -> tuple[CropPlan | None, str]:
    """kz 统一规则（2026-09-22 更新）：

    - 顶部：内容顶部贴合主图顶边，不留顶部空白、不裁掉任何内容；
    - 底部：内容底部（鞋底）距主图底部保留 kz_fallback_bottom_margin(250)px；
    - 左右：按**服装修档的真实左右边缘中点**对齐画布中心；同时用宽松内容框锁住
      裁切窗口，保证不裁掉任何内容。
    - 缩放取「高度约束」与「宽度约束」的较小值，保证内容完整入框。

    不再依赖 upper/lower 分割线锚点——裤装图里没有上衣，AI 给的 upper 是幻觉
    且位置随机，会把八张同款图裁成八个样子。
    """
    bottom_margin = float(config["kz_fallback_bottom_margin"])
    c_left, c_top, c_right, c_bottom = content
    content_h = max(1, c_bottom - c_top)
    content_w = max(1, c_right - c_left)
    # 内容框占源图比例过小 → 视为扫描不可信（避免把小噪点当内容放大成畸形图）。
    image_w, image_h = image_size
    if content_h < max(8.0, image_h * 0.10) or content_w < max(8.0, image_w * 0.03):
        return None, "kz_content_too_small"
    scale = min((target_h - bottom_margin) / content_h, target_w / content_w)
    if not np.isfinite(scale) or scale <= 0:
        return None, "kz_content_invalid"
    crop_top = scale * c_top

    center_bbox: BBox | None = None
    horiz_ref = "content_box"
    resolved = _pick_edge_box(edge_box, edge_provider, scale, crop_top, target_h)
    if resolved is not None:
        e_left, e_right = resolved
        if e_right - e_left >= 4:
            edge_w = e_right - e_left
            # 边缘框窄得离谱（远小于内容框）说明扫到局部，退回内容框中心更稳。
            min_w = max(8.0, content_w * float(config.get("kz_edge_min_width_ratio", 0.35)))
            if edge_w >= min_w:
                center_bbox = (e_left, c_top, e_right, c_bottom)
                horiz_ref = "garment_edges"

    metrics = {
        "kz_content_source": 1.0,
        "content_top_margin": 0.0,
        "content_bottom_margin": float(target_h) - scale * content_h,
        "content_height": float(content_h),
        "content_width": float(content_w),
        "horiz_ref": horiz_ref,
    }
    if center_bbox is not None:
        metrics["edge_left"] = float(center_bbox[0])
        metrics["edge_right"] = float(center_bbox[2])
        metrics["edge_mid"] = float((center_bbox[0] + center_bbox[2]) / 2.0)
    return finalize_plan(
        image_size, content, scale, crop_top,
        target_w, target_h, "kz_top_fit", metrics, center_bbox=center_bbox,
    )


def plan_fallback(
    image_size: tuple[int, int], person: MaskInfo, mode: str,
    target_w: int, target_h: int, config: dict[str, Any],
    edge_box: tuple[int, int] | None = None,
    edge_provider: Any = None,
) -> tuple[CropPlan | None, str]:
    p_left, p_top, p_right, p_bottom = person.bbox
    p_width = max(1, p_right - p_left)
    p_height = max(1, p_bottom - p_top)

    if mode == "sy":
        # sy 兜底：源图下方画面不够时，人物底部贴底，只保头顶距离。
        top_min = float(config["sy_fallback_top_min"])
        scale = min((target_h - top_min) / p_height, target_w / p_width)
        crop_top = scale * p_bottom - target_h  # 人物底部严格贴底
        top_margin = target_h - scale * p_height
        metrics = {"person_top_margin": top_margin, "person_bottom_margin": 0.0}
        strategy = "fallback_sy_person_bottom_fit"
    elif mode == "kz":
        # kz 最终回退：lower/upper 均不可信时，人物顶部贴顶，底部至少 250px。
        bottom_min = float(config["kz_fallback_bottom_margin"])
        scale = min((target_h - bottom_min) / p_height, target_w / p_width)
        crop_top = scale * p_top  # 人物顶部贴顶
        actual_bottom = target_h - scale * p_height
        metrics = {"person_top_margin": 0.0, "person_bottom_margin": actual_bottom}
        strategy = "fallback_kz_person_top_fit"
    elif mode == "qs":
        top_margin = float(config["qs_top_margin"])
        bottom_min = float(config["qs_bottom_margin"])
        scale = min((target_h - top_margin - bottom_min) / p_height, target_w / p_width)
        crop_top = scale * p_top - top_margin
        actual_bottom = target_h - top_margin - scale * p_height
        metrics = {"person_top_margin": top_margin, "person_bottom_margin": actual_bottom}
        strategy = "person_qs"
    else:
        return None, "unrecognized_mode"

    # 横向居中（2026-09-22）：
    # 与 kz 同源，扫真实左右边缘取中点对齐画布；只扫可见区段；纵向规则不动。
    resolved = _pick_edge_box(edge_box, edge_provider, scale, crop_top, target_h)
    center_bbox: BBox | None = None
    if resolved is not None and resolved[1] - resolved[0] >= 4:
        min_w = max(8.0, p_width * float(config.get("kz_edge_min_width_ratio", 0.35)))
        if (resolved[1] - resolved[0]) >= min_w:
            center_bbox = (resolved[0], p_top, resolved[1], p_bottom)
            metrics["horiz_ref"] = "garment_edges"
            metrics["edge_left"] = float(resolved[0])
            metrics["edge_right"] = float(resolved[1])
            metrics["edge_mid"] = float((resolved[0] + resolved[1]) / 2.0)
    if center_bbox is None:
        metrics["horiz_ref"] = "person_bbox"

    return finalize_plan(
        image_size, person.bbox, scale, crop_top,
        target_w, target_h, strategy, metrics, center_bbox=center_bbox,
    )


def apply_unsharp_mask(
    image: Image.Image,
    enabled: bool,
    radius: float,
    percent: int,
    threshold: int,
) -> Image.Image:
    if not enabled:
        return image
    radius = max(0.0, float(radius))
    percent = max(0, int(percent))
    threshold = max(0, int(threshold))
    if radius <= 0 or percent <= 0:
        return image
    return image.filter(
        ImageFilter.UnsharpMask(
            radius=radius,
            percent=percent,
            threshold=threshold,
        )
    )


def crop_with_plan(image: Image.Image, plan: CropPlan, config: dict[str, Any]) -> Image.Image:
    scaled_w = safe_int(image.width * plan.scale)
    scaled_h = safe_int(image.height * plan.scale)
    scaled = image.convert("RGB").resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
    return scaled.crop(plan.crop_box)


def load_corner_overlay(project_dir: Path, mode: str) -> Image.Image | None:
    if mode == "without":
        return None
    path = project_dir / "assets" / "corner_overlay.png"
    if not path.exists():
        print(f"[info] 角标文件未找到，已跳过：{path}")
        return None
    if mode == "ask":
        answer = input("检测到 assets/corner_overlay.png，是否叠加角标？[y/N]: ").strip().lower()
        if answer not in {"y", "yes"}:
            return None
    return Image.open(path).convert("RGBA")


def apply_corner_overlay(image: Image.Image, overlay: Image.Image | None, config: dict[str, Any]) -> Image.Image:
    if overlay is None:
        return image.convert("RGB")
    base = image.convert("RGBA")
    ov = overlay.copy()
    left = int(config["overlay_left"])
    top = int(config["overlay_top"])
    max_w = max(1, base.width - left)
    max_h = max(1, base.height - top)
    if ov.width > max_w or ov.height > max_h:
        ov.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
    base.alpha_composite(ov, (left, top))
    return base.convert("RGB")


def relative_parent(image_path: Path, input_dir: Path) -> Path:
    try:
        return image_path.parent.relative_to(input_dir)
    except ValueError:
        return Path()


def image_has_all_master_outputs(rows: list[dict[str, str]]) -> bool:
    """Only a complete set of three master images counts as a normal crop."""
    completed = {
        row.get("target", "")
        for row in rows
        if row.get("status") == "success" and row.get("target") in MASTER_NAMES
    }
    return completed == MASTER_NAMES


def resolve_failed_originals_dir(
    input_dir: Path, config: dict[str, Any],
) -> Path:
    root_text = str(config.get("failed_originals_root", "裁剪失败原图")).strip()
    root = Path(root_text or "裁剪失败原图")
    if not root.is_absolute():
        root = PROJECT_DIR / root
    folder_name = input_dir.name.strip() or "input"
    return (root / folder_name).resolve()


def make_collision_safe_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(2, 10000):
        candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"too many files with the same name: {path}")


def make_collision_safe_output_path(path: Path) -> Path:
    """同名时用阿拉伯数字后缀避免覆盖：'方图卫衣.jpg' -> '方图卫衣（2）.jpg'。"""
    if not path.exists():
        return path
    for i in range(2, 1000):
        cand = path.with_name(f"{path.stem}（{i}）{path.suffix}")
        if not cand.exists():
            return cand
    raise RuntimeError(f"too many files with the same name: {path}")


def move_failed_original(
    image_path: Path, input_dir: Path, failed_dir: Path,
) -> tuple[str, str]:
    try:
        relative_path = image_path.relative_to(input_dir)
    except ValueError:
        relative_path = Path(image_path.name)

    destination = make_collision_safe_path(failed_dir / relative_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(image_path), str(destination))
        return "moved", str(destination)
    except Exception as exc:
        return f"move_failed: {exc}", str(destination)


def tagged_output_stem(image_path: Path, mode: str | None) -> str:
    """保留模式标记的输出名干，避免同号不同模式(qs/kz/sy)撞名。

    例：qs (1).jpg -> [qs]1)；sy (1).jpg -> [sy]1)；kz (1).jpg -> [kz]1)
    """
    clean = clean_output_stem(image_path)
    if mode in ("sy", "kz", "qs"):
        return f"[{mode}]{clean}"
    return clean


def make_output_path(
    output_dir: Path, input_dir: Path, image_path: Path,
    target_name: str, category: str, mode: str | None = None,
) -> Path:
    rel = relative_parent(image_path, input_dir)
    folder = output_dir / rel / category
    # 只保留中文（去除尺码字母/货号/数字）；前缀保留中文比例档(方图/长图/三比四)以区分三种裁图
    chinese_stem = keep_chinese(tagged_output_stem(image_path, mode))
    prefix = PREFIX_MAP.get(target_name, "")
    base = folder / f"{prefix}{chinese_stem}{image_path.suffix.lower()}"
    return make_collision_safe_output_path(base)


def save_image(image: Image.Image, path: Path, quality: int, config: dict[str, Any], icc_profile: bytes | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    suffix = path.suffix.lower()
    if suffix in {".jpg", ".jpeg"}:
        image.convert("RGB").save(
            path,
            quality=max(1, min(int(quality), 100)),
            subsampling=max(0, int(config.get("jpeg_subsampling", 0))),
            optimize=True,
            progressive=bool(config.get("jpeg_progressive", True)),
            icc_profile=icc_profile,
        )
    elif suffix == ".png":
        image.save(
            path,
            optimize=True,
            compress_level=max(0, min(int(config.get("png_compress_level", 6)), 9)),
            icc_profile=icc_profile,
        )
    elif suffix == ".webp":
        image.save(
            path,
            quality=max(1, min(int(quality), 100)),
            method=max(0, min(int(config.get("webp_method", 6)), 6)),
            icc_profile=icc_profile,
        )
    else:
        image.save(path, icc_profile=icc_profile)


def draw_preview(
    image: Image.Image, person: MaskInfo, garment: MaskInfo | None,
    plan: CropPlan, path: Path, label: str,
) -> None:
    scaled_w = safe_int(image.width * plan.scale)
    scaled_h = safe_int(image.height * plan.scale)
    preview = image.convert("RGB").resize((scaled_w, scaled_h), Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(preview)

    def scale_bbox(box: BBox) -> BBox:
        return tuple(safe_int(v * plan.scale) for v in box)  # type: ignore[return-value]

    draw.rectangle(scale_bbox(person.bbox), outline=(30, 120, 255), width=max(3, int(min(preview.size) * 0.003)))
    if garment is not None:
        draw.rectangle(scale_bbox(garment.bbox), outline=(20, 210, 70), width=max(3, int(min(preview.size) * 0.003)))
    draw.rectangle(plan.crop_box, outline=(240, 30, 30), width=max(3, int(min(preview.size) * 0.003)))
    draw.text((20, 20), label, fill=(240, 30, 30))
    if max(preview.size) > 1800:
        preview.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
    path.parent.mkdir(parents=True, exist_ok=True)
    preview.save(path, quality=90, optimize=True)


def metrics_text(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def write_log(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "source", "mode", "mode_source", "target", "status", "strategy",
        "fallback_reason", "message", "person_bbox", "garment_bbox",
        "cloth_metrics", "plan_metrics", "scale", "crop_box", "output_path",
        "failed_original_action", "failed_original_path",
        "watermark", "watermark_gap", "watermark_gap_actual", "watermark_person_shift",
        "person_right_cut", "watermark_avoid_satisfied",
    ]
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def make_row(**kwargs: Any) -> dict[str, str]:
    fields = [
        "source", "mode", "mode_source", "target", "status", "strategy",
        "fallback_reason", "message", "person_bbox", "garment_bbox",
        "cloth_metrics", "plan_metrics", "scale", "crop_box", "output_path",
        "failed_original_action", "failed_original_path",
        "watermark", "watermark_gap", "watermark_gap_actual", "watermark_person_shift",
        "person_right_cut", "watermark_avoid_satisfied",
    ]
    return {field: str(kwargs.get(field, "")) for field in fields}


def initialize_sessions() -> tuple[Any, Any]:
    if new_session is None:
        raise RuntimeError(f"rembg 导入失败：{REMBG_IMPORT_ERROR}")
    human = new_session("u2net_human_seg")
    cloth = new_session("u2net_cloth_seg")
    return human, cloth


def get_segmentation_infos(
    image: Image.Image, human_session: Any, cloth_session: Any,
    config: dict[str, Any], mask_state: dict[str, np.ndarray] | None = None,
) -> tuple[MaskInfo | None, dict[str, MaskInfo | None], str]:
    try:
        human_masks = human_session.predict(image.convert("RGB"))
        if not human_masks:
            return None, {}, "human model returned no mask"
        person, selected_mask = mask_to_info(
            human_masks[0], int(config["mask_threshold"]), keep_multiple=False,
        )
        if person is None:
            return None, {}, "human mask is empty"
        if mask_state is not None:
            mask_state["person_mask"] = selected_mask
    except Exception as exc:
        return None, {}, f"human segmentation failed: {exc}"

    # 服装模型失败时保留人物框，使 sy/kz 能按旧逻辑回退，而不是整张失败。
    try:
        cloth_masks = cloth_session.predict(image.convert("RGB"))
        if len(cloth_masks) < 3:
            return person, {}, f"cloth model returned {len(cloth_masks)} masks"
        names = ("upper", "lower", "full")
        infos: dict[str, MaskInfo | None] = {}
        for name, mask in zip(names, cloth_masks[:3]):
            infos[name], _ = mask_to_info(
                mask, int(config["mask_threshold"]),
                person_bbox=person.bbox, keep_multiple=True,
            )
        return person, infos, ""
    except Exception as exc:
        return person, {}, f"cloth segmentation failed: {exc}"


def process_image(
    image_path: Path, input_dir: Path, output_dir: Path,
    quality: int, preview: bool, dry_run: bool,
    overlay: Image.Image | None, human_session: Any, cloth_session: Any,
    config: dict[str, Any], watermark_cache: FolderWatermarks | None = None,
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    mode, mode_source = detect_mode(image_path, input_dir)
    if mode is None:
        return [make_row(
            source=image_path, status="skipped",
            message="文件名或父文件夹未识别出 sy/kz/qs/full",
        )]

    watermarks = {}
    if watermark_cache is not None:
        watermarks, error = watermark_cache.load(image_path.parent)
        if error:
            return [
                make_row(source=image_path, mode=mode, mode_source=mode_source, target=target,
                         status="failed", message=error, watermark_avoid_satisfied=False)
                for target, _, _ in MASTER_TARGETS
            ]

    icc_profile: bytes | None = None
    try:
        with Image.open(image_path) as opened_image:
            icc_profile = opened_image.info.get("icc_profile")
            image = ImageOps.exif_transpose(opened_image).convert("RGB")
    except Exception as exc:
        return [make_row(source=image_path, mode=mode, mode_source=mode_source,
                         status="failed", message=f"image open failed: {exc}")]

    # 真实内容下沿在 segmentation 之后（依赖 person）于下方计算。
    mask_state = {} if watermarks else None
    person, cloth_infos, seg_error = get_segmentation_infos(
        image, human_session, cloth_session, config, mask_state,
    )
    if person is None:
        return [make_row(source=image_path, mode=mode, mode_source=mode_source,
                         status="failed", message=seg_error)]

    garment: MaskInfo | None = None
    cloth_metrics: dict[str, float] = {}
    fallback_reason = ""
    use_cloth = False

    if mode == "sy":
        garment = cloth_infos.get("upper")
        trusted, reason, cloth_metrics = validate_cloth_info(garment, person, "upper", config)
        # 横向居中：与 kz 同一套主体连通轮廓边缘扫描。
        # 用 provider 形式，让每个尺寸按自己实际可见的纵向区段扫描。
        sy_edge_provider, _sy_edge_state = make_edge_provider(
            image, config, person.bbox, person.bbox
        )
        fb_edge_provider = sy_edge_provider
        if trusted:
            plans = []
            for _, w, h in MASTER_TARGETS:
                plan, geometry_reason = plan_sy_cloth(
                    image.size, person, garment, w, h, config,  # type: ignore[arg-type]
                    edge_provider=sy_edge_provider,
                )
                if plan is None:
                    fallback_reason = geometry_reason
                    break
                plans.append(plan)
            use_cloth = len(plans) == len(MASTER_TARGETS)
        else:
            fallback_reason = seg_error or reason
        print(f"    sy edges={_sy_edge_state['box']} "
              f"mid={(_sy_edge_state['box'][0] + _sy_edge_state['box'][1]) / 2.0:.0f} "
              f"(source={_sy_edge_state['source']})")
    elif mode == "kz":
        # kz 不再依赖 AI 分割线锚点（裤装图没有上衣，
        # upper 是幻觉且位置随机，会把同款多图裁成多个样子）。
        # 改为像素扫描真实内容框：内容顶部贴合主图顶边不裁内容，
        # 内容底部（鞋底）留白 250px，左右居中。
        garment = cloth_infos.get("lower")
        content = detect_content_bounds(image, config)
        content_source = "pixel_scan"
        if content is None:
            content = person.bbox
            content_source = "person_bbox"
        else:
            content = clamp_content_to_person(content, person.bbox, config)
            content_source = "pixel_scan+person_clamp"
        # 横向居中：与 sy/qs 共用 provider（守卫参照=内容框，按各尺寸可见区段扫描）。
        kz_edge_provider, kz_edge_state = make_edge_provider(image, config, content, person.bbox)
        fb_edge_provider = kz_edge_provider

        print(f"    kz content={content} (source={content_source})")
        plans = []
        for _, w, h in MASTER_TARGETS:
            plan, geometry_reason = plan_kz_top_fit(
                image.size, content, w, h, config, edge_provider=kz_edge_provider
            )
            if plan is None:
                fallback_reason = geometry_reason
                break
            plans.append(plan)
        use_cloth = len(plans) == len(MASTER_TARGETS)
        print(f"    kz edges={kz_edge_state['box']} "
              f"mid={(kz_edge_state['box'][0] + kz_edge_state['box'][1]) / 2.0:.0f} "
              f"(source={kz_edge_state['source']})")
    else:
        # qs（全身模特）：走 plan_fallback，横向同样用边缘中点对齐画布。
        plans = []
        qs_edge_provider, qs_edge_state = make_edge_provider(
            image, config, person.bbox, person.bbox
        )
        fb_edge_provider = qs_edge_provider
        print(f"    qs edges={qs_edge_state['box']} "
              f"mid={(qs_edge_state['box'][0] + qs_edge_state['box'][1]) / 2.0:.0f} "
              f"(source={qs_edge_state['source']})")

    # 三个主图统一策略：sy 分割线规则失败（含下方不够）时回退"人物底部贴底、只保头顶距离"。
    if not use_cloth:
        plans = []
        for _, w, h in MASTER_TARGETS:
            plan, reason = plan_fallback(
                image.size, person, mode, w, h, config,
                edge_provider=fb_edge_provider,
            )
            plans.append((plan, reason))
    else:
        plans = [(plan, "") for plan in plans]

    avoidance_foreground = None
    if mask_state is not None and any(plan is not None for plan, _ in plans):
        try:
            avoidance_foreground = foreground_mask(image, mask_state["person_mask"])
        except (ValueError, KeyError, cv2.error) as exc:
            return [
                make_row(source=image_path, mode=mode, mode_source=mode_source, target=target,
                         status="failed", message=f"无法校验水印避让：{exc}",
                         watermark_avoid_satisfied=False)
                for target, _, _ in MASTER_TARGETS
            ]

    master_results: dict[str, tuple[Image.Image, CropPlan, Path]] = {}
    for (target_name, target_w, target_h), (plan, plan_error) in zip(MASTER_TARGETS, plans):
        output_path = make_output_path(output_dir, input_dir, image_path, target_name, "主图", mode)
        strategy = plan.strategy if plan else ("fallback" if fallback_reason else "")
        if plan is None:
            rows.append(make_row(
                source=image_path, mode=mode, mode_source=mode_source, target=target_name,
                status="failed", strategy=strategy, fallback_reason=fallback_reason,
                message=plan_error, person_bbox=person.bbox,
                garment_bbox=garment.bbox if garment else "",
                cloth_metrics=metrics_text(cloth_metrics), output_path=output_path,
            ))
            continue

        watermark = watermarks.get(target_name)
        watermark_metrics = {}
        if watermark is not None:
            plan, watermark_metrics, error = avoid_watermark(plan, image.size, avoidance_foreground, watermark)
            if plan is None:
                rows.append(make_row(
                    source=image_path, mode=mode, mode_source=mode_source, target=target_name,
                    strategy=strategy, status="failed", message=error, output_path=output_path,
                    **watermark_metrics,
                ))
                continue

        cropped = crop_with_plan(image, plan, config)
        sharpened = apply_unsharp_mask(
            cropped,
            bool(config.get("enable_sharpen_master", True)),
            float(config.get("sharpen_master_radius", 1.0)),
            int(config.get("sharpen_master_percent", 70)),
            int(config.get("sharpen_master_threshold", 3)),
        )
        result = (
            apply_watermark(sharpened, watermark) if watermark is not None
            else apply_corner_overlay(sharpened, overlay, config)
        )
        if not dry_run:
            save_image(result, output_path, quality, config, icc_profile)
        master_results[target_name] = (result, plan, output_path)
        rows.append(make_row(
            source=image_path, mode=mode, mode_source=mode_source, target=target_name,
            status="success", strategy=plan.strategy,
            fallback_reason=fallback_reason if not use_cloth and mode in {"sy", "kz"} else "",
            person_bbox=person.bbox, garment_bbox=garment.bbox if garment else "",
            cloth_metrics=metrics_text(cloth_metrics), plan_metrics=metrics_text(plan.metrics),
            scale=f"{plan.scale:.8f}", crop_box=plan.crop_box, output_path=output_path,
            **watermark_metrics,
        ))

        if preview and not dry_run:
            rel = relative_parent(image_path, input_dir)
            preview_path = output_dir / rel / "preview" / f"{PREFIX_MAP.get(target_name, '')}{keep_chinese(tagged_output_stem(image_path, mode))}预览.jpg"
            draw_preview(
                image, person, garment if use_cloth else None, plan, preview_path,
                f"{mode} | {target_name} | {plan.strategy} | fallback={fallback_reason or 'none'}",
            )


    return rows


def run_self_test() -> int:
    cfg = dict(DEFAULT_CONFIG)

    # ---- SY：顶部 140px；底部锚 = 分割线（upper 下摆）+ 260px ----
    person_sy = MaskInfo((750, 200, 1403, 1450), 600000, 1.0, 1)
    upper = MaskInfo((749, 350, 1403, 1100), 428887, 1.0, 1)
    for _, w, h in MASTER_TARGETS:
        plan, reason = plan_sy_cloth((2048, 1600), person_sy, upper, w, h, cfg)
        assert plan is not None, reason
        assert plan.metrics["head_top_margin"] >= 139.4
        assert plan.metrics["upper_bottom_margin"] == 260
        assert plan.metrics["active_anchor"] == "split_bottom"

    # A 方案（2026-09-18）：头→分割线偏短（sy9 真实几何：person top=685、
    # upper 下摆=3324、源图 6500x4900），底锚会令头顶留白 456px（人物下沉）；
    # 必须顶锚优先：头顶固定 140，底部自然延伸贴内容。
    person_sy9 = MaskInfo((2141, 685, 4464, 4900), 600000, 1.0, 1)
    upper_sy9 = MaskInfo((2141, 1672, 4452, 3324), 428887, 1.0, 1)
    plan, reason = plan_sy_cloth((6500, 4900), person_sy9, upper_sy9, 2000, 3000, cfg)
    assert plan is not None, reason
    assert plan.metrics["active_anchor"] == "head_top", plan.metrics
    assert abs(plan.metrics["head_top_margin"] - 140.0) < 1.0, plan.metrics

    # 分割线下方源画面不足 260px：必须触发回退原因（走"贴底只保头顶"兜底）。
    bad_upper = MaskInfo((500, 300, 1500, 1570), 300000, 1.0, 1)
    plan, reason = plan_sy_cloth((2048, 1600), person_sy, bad_upper, 2000, 2000, cfg)
    assert plan is None and reason == "upper_bottom_source_gap_lt_260", reason

    # sy 兜底：人物底部贴底，只保头顶距离。
    fallback, reason = plan_fallback((2048, 1600), person_sy, "sy", 2000, 2000, cfg)
    assert fallback is not None, reason
    assert abs(fallback.metrics["person_bottom_margin"]) < 1e-6
    assert fallback.metrics["person_top_margin"] >= 139.4

    # kz 新规则（2026-09-22 更新）：
    # 垂直=内容顶部贴合不裁、底部留白 250；横向=服装左右边缘中点对齐画布。
    content_kz = (2448, 377, 4044, 4308)
    for _, w, h in MASTER_TARGETS:
        plan, reason = plan_kz_top_fit((6500, 5175), content_kz, w, h, cfg)
        assert plan is not None, reason
        assert plan.strategy == "kz_top_fit"
        assert abs(plan.metrics["content_top_margin"]) < 1e-6
        assert abs(plan.metrics["content_bottom_margin"] - 250.0) < 1.0, plan.metrics

    # 横向居中：给一个左右边缘框，边缘中点必须落在画布正中（容差 1.5px）。
    edge_box_kz = (2500, 4000)
    for _, w, h in MASTER_TARGETS:
        plan, reason = plan_kz_top_fit((6500, 5175), content_kz, w, h, cfg, edge_box=edge_box_kz)
        assert plan is not None, reason
        assert plan.metrics["horiz_ref"] == "garment_edges", plan.metrics
        edge_mid_out = (edge_box_kz[0] + edge_box_kz[1]) / 2.0 * plan.scale - plan.crop_box[0]
        assert abs(edge_mid_out - w / 2.0) <= 1.5, (edge_mid_out, w)

    # 边缘框窄得离谱 → 视为扫到局部，退回内容框中心（不硬用坏基准）。
    narrow = plan_kz_top_fit((6500, 5175), content_kz, 2000, 2000, cfg, edge_box=(3200, 3210))[0]
    assert narrow is not None
    assert narrow.metrics["horiz_ref"] == "content_box", narrow.metrics

    # 不传 edge_box → 行为与 v4.6 一致（兼容旧调用）。
    legacy = plan_kz_top_fit((6500, 5175), content_kz, 2000, 2000, cfg)[0]
    assert legacy is not None and legacy.metrics["horiz_ref"] == "content_box"

    # 内容框退化：几何不成立时必须交给兜底，而不是产出畸形图。
    degenerate = plan_kz_top_fit((6500, 5175), (100, 100, 101, 101), 2000, 3000, cfg)[0]
    assert degenerate is None

    # 像素扫描内容框：白底 + 已知矩形，扫描框必须命中真实边界（容差 3px）。
    probe = Image.new("RGB", (800, 600), (255, 255, 255))
    ImageDraw.Draw(probe).rectangle((120, 60, 520, 480), fill=(60, 90, 140))
    bounds = detect_content_bounds(probe, cfg)
    assert bounds is not None
    assert abs(bounds[0] - 120) <= 3 and abs(bounds[1] - 60) <= 3, bounds
    assert abs(bounds[2] - 521) <= 3 and abs(bounds[3] - 481) <= 3, bounds

    # 左右边缘扫描：白底 + 实体矩形 + 一片零散污渍，必须只框住实体矩形。
    probe_edge = Image.new("RGB", (800, 600), (255, 255, 255))
    edge_draw = ImageDraw.Draw(probe_edge)
    edge_draw.rectangle((200, 50, 600, 560), fill=(60, 90, 140))
    for sx in range(700, 784):
        for sy in range(0, 600, 25):
            edge_draw.point((sx, sy), fill=(200, 200, 200))
    scanned = detect_garment_edges(probe_edge, cfg)
    assert scanned is not None, "污渍不应导致边缘扫描失败"
    assert abs(scanned[0] - 200) <= 3, scanned
    assert abs(scanned[1] - 601) <= 3, scanned

    elbow_img = Image.new("RGB", (800, 1200), "white")
    elbow_draw = ImageDraw.Draw(elbow_img)
    elbow_draw.rectangle((300, 80, 600, 1100), fill=(35, 35, 35))
    elbow_draw.rectangle((160, 380, 320, 520), fill=(35, 35, 35))
    elbow_box = detect_garment_edges(elbow_img, cfg)
    assert elbow_box == (160, 601), elbow_box
    # 左上角独立角标不能改变人物居中；人物框用于归属筛选。
    elbow_draw.rectangle((20, 20, 120, 90), fill="black")
    elbow_provider, _ = make_edge_provider(
        elbow_img, cfg, (150, 80, 620, 1100), (150, 80, 620, 1100)
    )
    assert elbow_provider()[0] == (160, 601)
    # 全是白底 → 峰值连续段太短，必须返回 None 交给上层回退。
    assert detect_garment_edges(Image.new("RGB", (800, 600), (255, 255, 255)), cfg) is None

    # ---- 连通轮廓：保留真实外缘，排除独立细线 ----
    # 主面料 x200~600（连续段 1000），x=780 处一根 320 长的窄柱（门槛 300 → 会达标）。
    stray_img = Image.new("RGB", (800, 1200), (255, 255, 255))
    stray_draw = ImageDraw.Draw(stray_img)
    stray_draw.rectangle((200, 0, 600, 1000), fill=(60, 90, 140))
    stray_draw.rectangle((780, 100, 781, 420), fill=(60, 90, 140))
    stray_box = detect_garment_edges(stray_img, cfg)
    assert stray_box is not None, "主体面料存在，不应扫描失败"
    assert abs(stray_box[0] - 200) <= 3, stray_box
    assert abs(stray_box[1] - 601) <= 3, f"孤立列被算进右边界：{stray_box}"

    # 反向：正确率不能靠"贴住主峰"换来 —— 与主体隔开的**成片**面料必须算进去，
    # 否则会像 AC98-02 那样把右侧真面料丢掉、整体偏 123px。
    # 主面料 x150~450（段长 1000），右侧另有一片宽 120 的面料 x650~770（段长 700，达标）。
    span_img = Image.new("RGB", (800, 1200), (255, 255, 255))
    span_draw = ImageDraw.Draw(span_img)
    span_draw.rectangle((150, 0, 450, 1000), fill=(60, 90, 140))
    span_draw.rectangle((650, 200, 770, 900), fill=(60, 90, 140))
    span_box = detect_garment_edges(span_img, cfg)
    assert span_box is not None
    assert abs(span_box[0] - 150) <= 3, span_box
    assert abs(span_box[1] - 771) <= 3, f"成片的分离面料被丢掉：{span_box}"

    # ---- 可见区段（band）扫描：只让"看得见的部分"决定横向基准 ----
    # 构造：上半段是窄实体(300~500)，下半段是更宽的实体(60~780)。
    # 整图扫描 → 60~780（中点 420）；只看上半段 → 300~500（中点 400）。
    band_img = Image.new("RGB", (800, 1200), (255, 255, 255))
    band_draw = ImageDraw.Draw(band_img)
    band_draw.rectangle((300, 0, 500, 600), fill=(60, 90, 140))
    band_draw.rectangle((60, 600, 780, 1200), fill=(60, 90, 140))
    band_provider, _band_state = make_edge_provider(
        band_img, cfg, (60, 0, 780, 1200), (60, 0, 780, 1200)
    )
    whole_box, whole_src = band_provider(None)
    assert whole_src == "subject_components", (whole_box, whole_src)
    assert abs(whole_box[0] - 60) <= 3 and abs(whole_box[1] - 781) <= 3, whole_box
    top_box, top_src = band_provider((0.0, 600.0))
    assert top_src == "subject_components", (top_box, top_src)
    assert abs(top_box[0] - 300) <= 3 and abs(top_box[1] - 501) <= 3, top_box
    bot_box, _ = band_provider((600.0, 1200.0))
    assert abs(bot_box[0] - 60) <= 3 and abs(bot_box[1] - 781) <= 3, bot_box
    # 两个区段的中点差 ≥ 15px —— 否则这条测试证明不了 band 真的生效。
    assert (whole_box[0] + whole_box[1]) / 2.0 - (top_box[0] + top_box[1]) / 2.0 >= 15.0
    # 区段退化（高度 < 4）→ 扫不出结果，必须退回人物框，不得硬猜。
    assert band_provider((300.0, 301.0)) == ((60, 780), "person_bbox")

    # 有界微调：白底噪点把扫描框拉到整幅宽时，必须被人物框 + pad 挡住；
    # 同时人物 mask 漏检的鞋底（低于人物框）必须保留。
    merged = clamp_content_to_person((2445, 0, 6500, 4420), (2426, 0, 4255, 4277), cfg)
    assert merged[2] <= 4255 + int(1829 * 0.12) + 1, merged
    assert merged[3] >= 4420, merged
    assert merged[1] == 0, merged

    # ---- 横向边缘居中：sy / qs 与 kz 同源（2026-09-22）----
    # 注：边缘框必须落在"各模式参照框 + 目标宽"允许的移动范围内，
    # 否则不裁内容的硬约束会合理地夹住居中动作（那属于几何不可达，不是 bug）。
    sy_edge = (775, 1375)
    for _, w, h in MASTER_TARGETS:
        plan_edge, reason = plan_sy_cloth((6500, 4900), person_sy, upper, w, h, cfg, edge_box=sy_edge)
        assert plan_edge is not None, reason
        assert plan_edge.metrics["horiz_ref"] == "garment_edges", plan_edge.metrics
        mid_out = (sy_edge[0] + sy_edge[1]) / 2.0 * plan_edge.scale - plan_edge.crop_box[0]
        assert abs(mid_out - w / 2.0) <= 1.5, (mid_out, w)
    oversized, oversized_reason = plan_sy_cloth(
        (6500, 4900), person_sy, upper, 2000, 3000, cfg, edge_box=(600, 1600)
    )
    assert oversized is None and oversized_reason == "reference_width_does_not_fit"
    # 不传 edge_box → sy 行为与旧版一致（基准仍是 upper 框中心）。
    sy_legacy = plan_sy_cloth((6500, 4900), person_sy, upper, 2000, 3000, cfg)[0]
    assert sy_legacy is not None and sy_legacy.metrics["horiz_ref"] == "upper_bbox"
    # 纵向锚点字段在两种情况下都应存在且一致（证明只换了横向基准）。
    assert sy_legacy.metrics["active_anchor"] == plan_edge.metrics["active_anchor"]

    # qs：走 plan_fallback，同样必须用边缘中点定中心。
    qs_edge = (700, 1450)
    for _, w, h in MASTER_TARGETS:
        plan_qs, reason = plan_fallback(
            (6500, 4900), person_sy, "qs", w, h, cfg, edge_box=qs_edge
        )
        assert plan_qs is not None, reason
        assert plan_qs.strategy == "person_qs"
        assert plan_qs.metrics["horiz_ref"] == "garment_edges", plan_qs.metrics
        mid_out = (qs_edge[0] + qs_edge[1]) / 2.0 * plan_qs.scale - plan_qs.crop_box[0]
        assert abs(mid_out - w / 2.0) <= 1.5, (mid_out, w)
    # qs 不传 edge_box → 回退到人物框中心，且纵向留白不变（须同尺寸对比）。
    qs_legacy = plan_fallback((6500, 4900), person_sy, "qs", 2000, 2000, cfg)[0]
    qs_same = plan_fallback((6500, 4900), person_sy, "qs", 2000, 2000, cfg, edge_box=qs_edge)[0]
    assert qs_legacy is not None and qs_same is not None
    assert qs_legacy.metrics["horiz_ref"] == "person_bbox"
    assert qs_same.metrics["horiz_ref"] == "garment_edges"
    assert qs_legacy.metrics["person_top_margin"] == qs_same.metrics["person_top_margin"]
    assert qs_legacy.metrics["person_bottom_margin"] == qs_same.metrics["person_bottom_margin"]
    assert qs_legacy.scale == qs_same.scale
    # sy 兜底同样接受边缘框。
    sy_fb = plan_fallback((6500, 4900), person_sy, "sy", 2000, 2000, cfg, edge_box=qs_edge)[0]
    assert sy_fb is not None and sy_fb.metrics["horiz_ref"] == "garment_edges"

    # 边缘框过窄 → 不得硬用，退回各模式原有基准。
    tiny = (3200, 3210)
    assert plan_sy_cloth((6500, 4900), person_sy, upper, 2000, 3000, cfg,
                         edge_box=tiny)[0].metrics["horiz_ref"] == "upper_bbox"
    assert plan_fallback((6500, 4900), person_sy, "qs", 2000, 2000, cfg,
                         edge_box=tiny)[0].metrics["horiz_ref"] == "person_bbox"

    # ---- 集成：sy/qs/kz 走 provider 时，必须把「该尺寸实际可见的纵向区段」
    # 传给扫描器（band 既不是 None 也不是整图）——这是 v4.8 的核心修复点 ----
    seen_bands: list[Any] = []

    def _recording_provider(band: Any = None):
        seen_bands.append(band)
        return (2141, 4452), "subject_components"

    def _band_matches(plan: CropPlan, target_h: int, source_h: int) -> None:
        assert len(seen_bands) == 1, seen_bands
        band = seen_bands[0]
        assert band is not None, "provider 必须收到可见区段，而不是整图"
        crop_top_band = plan.crop_box[1]
        assert abs(band[0] - crop_top_band / plan.scale) <= 0.6, (band, plan.scale)
        assert abs(band[1] - (crop_top_band + target_h) / plan.scale) <= 0.6, (band, plan.scale)
        # 可见窗口必须小于整图高度 → 证明确实按区段扫描。
        assert (band[1] - band[0]) < source_h * 0.98, band

    # sy：band 来自该尺寸自己的纵向锚点（三种尺寸各自的窗口都不同）。
    plan_band, reason = plan_sy_cloth(
        (6500, 4900), person_sy9, upper_sy9, 2000, 3000, cfg,
        edge_provider=_recording_provider,
    )
    assert plan_band is not None, reason
    assert plan_band.metrics["horiz_ref"] == "garment_edges", plan_band.metrics
    _band_matches(plan_band, 3000, 4900)

    # qs：走 plan_fallback 的 person_qs 分支，同样按可见区段扫描。
    person_qs = MaskInfo((2141, 685, 4464, 3324), 600000, 1.0, 1)
    seen_bands.clear()
    plan_qs_band, reason = plan_fallback(
        (6500, 4900), person_qs, "qs", 2000, 3000, cfg,
        edge_provider=_recording_provider,
    )
    assert plan_qs_band is not None, reason
    assert plan_qs_band.strategy == "person_qs"
    assert plan_qs_band.metrics["horiz_ref"] == "garment_edges", plan_qs_band.metrics
    _band_matches(plan_qs_band, 3000, 4900)

    # kz：内容顶部贴顶的窗口，band 同样不得是整图。
    seen_bands.clear()
    plan_kz_band, reason = plan_kz_top_fit(
        (6500, 5175), content_kz, 2000, 3000, cfg,
        edge_provider=_recording_provider,
    )
    assert plan_kz_band is not None, reason
    assert plan_kz_band.metrics["horiz_ref"] == "garment_edges", plan_kz_band.metrics
    _band_matches(plan_kz_band, 3000, 5175)
    seen_bands.clear()

    # resolve_center_edges 守卫：边缘框宽于参照框 → 退回人物框中心。
    wide_img = Image.new("RGB", (800, 600), (255, 255, 255))
    ImageDraw.Draw(wide_img).rectangle((60, 50, 740, 560), fill=(60, 90, 140))
    rbox, rsrc = resolve_center_edges(wide_img, cfg, (300, 50, 500, 560), (300, 50, 500, 560))
    assert rsrc == "person_bbox", (rbox, rsrc)
    assert rbox == (300, 500), rbox
    # 正常情形：边缘框窄于参照框 → 采用扫描结果。
    rbox2, rsrc2 = resolve_center_edges(
        Image.new("RGB", (800, 600), (255, 255, 255)), cfg, (300, 50, 500, 560), (300, 50, 500, 560)
    )
    assert rsrc2 == "person_bbox"  # 全白图扫不出边缘，也走人物框
    assert rbox2 == (300, 500)

    # ---- KZ：顶部锚 = 分割线（upper 下摆）160px；底部锚 = 人物下沿 250px ----
    person_kz = MaskInfo((700, 300, 1400, 3700), 900000, 1.0, 1)
    upper_kz = MaskInfo((720, 500, 1380, 1600), 300000, 1.0, 1)
    lower_kz = MaskInfo((800, 1550, 1320, 3650), 400000, 1.0, 1)
    for _, w, h in MASTER_TARGETS:
        plan, reason = plan_kz_cloth((4200, 4100), person_kz, lower_kz, upper_kz, w, h, cfg)
        assert plan is not None, reason
        assert plan.strategy == "cloth_lower_split"
        assert plan.metrics["kz_top_anchor"] == "garment_split"
        assert plan.metrics["kz_top_margin"] == 160
        assert plan.metrics["lower_bottom_margin"] >= 249.0

    # kz 源图下方画面不足 250px：自动贴底兜底，顶部锚（分割线 160px）不变。
    plan, reason = plan_kz_cloth((4200, 3800), person_kz, lower_kz, upper_kz, 2000, 2000, cfg)
    assert plan is not None, reason
    assert plan.strategy == "cloth_lower_split_bottom_fit"
    assert plan.metrics["kz_top_anchor"] == "garment_split"
    assert plan.metrics["kz_top_margin"] == 160
    assert plan.metrics["person_bottom_margin"] < 1.0  # 人物底部贴合

    # kz upper 缺失：顶部锚退回裤子顶。
    plan, reason = plan_kz_cloth((4200, 4100), person_kz, lower_kz, None, 2000, 2000, cfg)
    assert plan is not None, reason
    assert plan.metrics["kz_top_anchor"] == "lower_top"

    # kz 最终回退（mask 均不可信）：人物顶部贴顶，底部至少 250px。
    fallback_kz, reason = plan_fallback((4200, 4400), person_kz, "kz", 2000, 2000, cfg)
    assert fallback_kz is not None, reason
    assert abs(fallback_kz.metrics["person_top_margin"]) < 1e-6
    assert fallback_kz.metrics["person_bottom_margin"] >= 249.0

    # 混乱样例1：upper 缺失必须回退；不得自动把 full 当 upper。
    trusted, reason, _ = validate_cloth_info(None, person_sy, "upper", cfg)
    assert not trusted and reason == "missing_upper"

    # 混乱样例2：即使 lower/full 也有噪声，只要 upper 本身可信就不应过度回退。
    person_confusing = MaskInfo((500, 80, 1450, 1417), 650000, 1.0, 1)
    upper_confusing = MaskInfo((669, 351, 1326, 1238), 283767, 0.95, 2)
    trusted, reason, _ = validate_cloth_info(upper_confusing, person_confusing, "upper", cfg)
    assert trusted, reason

    print("[OK] self-test passed")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Cloth-aware sy/kz/qs batch cropper")
    parser.add_argument("--input", default="input")
    parser.add_argument("--output", default="output")
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--quality", type=int, default=None)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--recursive", action="store_true")
    parser.add_argument("--corner-overlay", choices=("ask", "with", "without"), default="without")
    parser.add_argument("--watermark", action="store_true",
                        help="叠加同目录三尺寸 PNG 水印，裁剪时避让主体")
    parser.add_argument("--self-test", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.self_test:
        return run_self_test()

    input_dir = Path(args.input).resolve()
    output_dir = Path(args.output).resolve()
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = PROJECT_DIR / config_path
    config = load_config(config_path)
    quality = int(args.quality if args.quality is not None else config["jpeg_quality"])

    # preview 改为配置开关：默认关闭；传 --preview 或 config.generate_preview=true 才生成
    if args.preview:
        config["generate_preview"] = True
    generate_preview = bool(config.get("generate_preview", False))

    print(f"Script : {Path(__file__).resolve()}")
    print(f"Version: {SCRIPT_VERSION}")
    print(f"Models : {os.environ.get('U2NET_HOME')}")
    print(f"Input  : {input_dir}")
    failed_originals_dir = resolve_failed_originals_dir(input_dir, config)
    watermark_cache = FolderWatermarks() if args.watermark else None
    move_failed_originals = not args.watermark and bool(config.get("move_failed_originals", True))

    print(f"Output : {output_dir}")
    print(f"Failed originals: {failed_originals_dir} | enabled={move_failed_originals and not args.dry_run}")
    print("SY     : head top=140 (top-anchor priority); split+260 bottom anchor when it fits; invalid => person bottom fit")
    print("KZ     : content top flush (no crop), bottom margin=250px, "
          "left/right centered on visible subject contour")
    print("QS     : person top=55, bottom>=250")
    print("Edge fill / blur: disabled")
    print(f"JPEG  : quality={quality}, subsampling={config.get('jpeg_subsampling', 0)}, progressive={bool(config.get('jpeg_progressive', True))}")
    print(f"Sharpen master: {bool(config.get('enable_sharpen_master', True))} | radius={config.get('sharpen_master_radius', 1.0)} percent={config.get('sharpen_master_percent', 70)} threshold={config.get('sharpen_master_threshold', 3)}")
    print(f"Sharpen small : {bool(config.get('enable_sharpen_small', True))} | radius={config.get('sharpen_small_radius', 0.8)} percent={config.get('sharpen_small_percent', 60)} threshold={config.get('sharpen_small_threshold', 3)}")

    if not input_dir.exists():
        print(f"[error] input directory not found: {input_dir}")
        return 2

    image_paths = list(iter_image_paths(input_dir, args.recursive, exclude_watermarks=args.watermark))
    if not image_paths:
        print("[warn] no images found")
        output_dir.mkdir(parents=True, exist_ok=True)
        write_log(output_dir / "crop_log.csv", [])
        return 0

    try:
        human_session, cloth_session = initialize_sessions()
    except Exception as exc:
        print(f"[error] 模型初始化失败：{exc}")
        print("请先运行：01_install_all.bat，或 02_download_models.bat")
        return 3

    overlay = None if args.watermark else load_corner_overlay(PROJECT_DIR, args.corner_overlay)
    print(f"Corner overlay: {'enabled' if overlay is not None else 'disabled'}")

    all_rows: list[dict[str, str]] = []
    moved_failed_originals = 0
    move_errors = 0
    for index, image_path in enumerate(image_paths, 1):
        mode, source = detect_mode(image_path, input_dir)
        print(f"[{index}/{len(image_paths)}] {image_path.relative_to(input_dir)} -> {mode or 'SKIP'} ({source})")
        image_rows = process_image(
            image_path=image_path, input_dir=input_dir, output_dir=output_dir,
            quality=quality, preview=generate_preview, dry_run=args.dry_run,
            overlay=overlay, human_session=human_session, cloth_session=cloth_session,
            config=config, watermark_cache=watermark_cache,
        )

        archive_action = ""
        archive_path = ""
        if (
            move_failed_originals
            and not args.dry_run
            and not image_has_all_master_outputs(image_rows)
        ):
            archive_action, archive_path = move_failed_original(
                image_path, input_dir, failed_originals_dir,
            )
            if archive_action == "moved":
                moved_failed_originals += 1
                print(f"  [FAILED ORIGINAL MOVED] {archive_path}")
            else:
                move_errors += 1
                print(f"  [WARN] {archive_action}")

        for row in image_rows:
            row["failed_original_action"] = archive_action
            row["failed_original_path"] = archive_path
        all_rows.extend(image_rows)

    log_name = "crop_log_dry_run.csv" if args.dry_run else "crop_log.csv"
    write_log(output_dir / log_name, all_rows)
    success = sum(row["status"] == "success" for row in all_rows)
    skipped = sum(row["status"] == "skipped" for row in all_rows)
    failed = sum(row["status"] == "failed" for row in all_rows)
    fallbacks = sum(bool(row["fallback_reason"]) and row["target"] in MASTER_NAMES for row in all_rows)
    print("Done.")
    print(f"Rows      : {len(all_rows)}")
    print(f"Success   : {success}")
    print(f"Skipped   : {skipped}")
    print(f"Failed    : {failed}")
    print(f"Fallback masters: {fallbacks}")
    print(f"Failed originals moved: {moved_failed_originals}")
    print(f"Failed-original move errors: {move_errors}")
    print(f"Failed originals folder: {failed_originals_dir}")
    print(f"Log       : {output_dir / log_name}")
    return 0 if failed == 0 and move_errors == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
