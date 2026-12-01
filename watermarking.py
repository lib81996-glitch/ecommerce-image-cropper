"""Per-photo-folder PNG overlays; move only the horizontal crop after planning."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

TARGETS = {'2000x2000': ('方图', (2000, 2000)),
           '1800x2400': ('三比四', (1800, 2400)),
           '2000x3000': ('长图', (2000, 3000))}


def is_watermark_path(path: Path) -> bool:
    return path.suffix.lower() == '.png' and any(tag in path.stem for tag, _ in TARGETS.values())


def row_bounds(mask: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    has = mask.any(axis=1)
    left = np.argmax(mask, axis=1)
    right = mask.shape[1] - np.argmax(mask[:, ::-1], axis=1)
    return has, left, right


@dataclass
class Watermark:
    path: Path
    image: Image.Image
    pixels: np.ndarray
    left_has: np.ndarray
    left_right: np.ndarray
    right_has: np.ndarray
    right_left: np.ndarray
    gap: int


class FolderWatermarks:
    """Bound memory to one folder's three overlays, never inherit a sibling's."""
    def __init__(self, gap: int = 10):
        self.gap = max(0, int(gap))
        if self.gap > 500:
            raise ValueError('watermark_gap 必须在0到500像素之间')
        self.folder: Path | None = None
        self.assets: dict[str, Watermark] = {}
        self.error = ''

    def load(self, folder: Path) -> tuple[dict[str, Watermark], str]:
        folder = folder.resolve()
        if folder == self.folder:
            return self.assets, self.error
        self.folder, self.assets, self.error = folder, {}, ''
        try:
            files = sorted(p for p in folder.iterdir() if p.is_file() and is_watermark_path(p))
            for path in files:
                if sum(tag in path.stem for tag, _ in TARGETS.values()) != 1:
                    raise ValueError(f'水印名称同时含有多个尺寸字样：{path.name}')
            for target, (tag, size) in TARGETS.items():
                matches = [p for p in files if tag in p.stem]
                if not matches:
                    raise ValueError(f'缺少名称含“{tag}”的PNG水印（请放在照片同一文件夹）')
                if len(matches) != 1:
                    raise ValueError(f'“{tag}”水印重复，请只保留一张：' + '、'.join(p.name for p in matches))
                path = matches[0]
                with Image.open(path) as opened:
                    if 'A' not in opened.getbands() and 'transparency' not in opened.info:
                        raise ValueError(f'水印没有透明通道：{path.name}')
                    image = opened.convert('RGBA')
                if image.size != size:
                    raise ValueError(f'{path.name} 尺寸为{image.width}×{image.height}，要求{size[0]}×{size[1]}，不会自动缩放')
                alpha = np.asarray(image.getchannel('A'))
                pixels = alpha > 0
                if not pixels.any() or not (alpha == 0).any():
                    raise ValueError(f'水印必须有可见内容和完全透明的背景：{path.name}')
                half = size[0] // 2
                left = pixels.copy()
                left[:, half:] = False
                right = pixels.copy()
                right[:, :half] = False
                kernel = np.ones((self.gap*2+1, self.gap*2+1), np.uint8)
                left = cv2.dilate(left.astype(np.uint8), kernel).astype(bool)
                right = cv2.dilate(right.astype(np.uint8), kernel).astype(bool)
                left_has, _, left_right = row_bounds(left)
                right_has, right_left, _ = row_bounds(right)
                self.assets[target] = Watermark(path, image, pixels, left_has, left_right,
                                                right_has, right_left, self.gap)
        except Exception as exc:
            self.assets = {}
            self.error = f'{folder.name}：{exc}'
            print(f'[水印错误] {self.error}')
        return self.assets, self.error


def foreground_mask(image: Image.Image, selected_person: np.ndarray, gray_threshold: int = 245) -> np.ndarray:
    """Same conservative foreground union used in the accepted sample tests."""
    if selected_person is None or selected_person.shape != (image.height, image.width):
        raise ValueError('人物轮廓缺失或尺寸不匹配')
    gray = cv2.cvtColor(np.asarray(image.convert('RGB')), cv2.COLOR_RGB2GRAY)
    binary = (gray <= max(0, min(254, int(gray_threshold)))).astype(np.uint8)
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    if count > 1:
        largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        combined = np.logical_or(selected_person > 0, labels == largest)
    else:
        combined = selected_person > 0
    if not combined.any():
        raise ValueError('人物轮廓为空，无法确认避让间距')
    return combined.astype(np.uint8)*255


def avoid_watermark(plan: Any, image_size: tuple[int, int], foreground: np.ndarray,
                    wm: Watermark) -> tuple[Any | None, dict[str, Any], str]:
    """Preserve the chosen strategy, scale and vertical crop; only change left."""
    x0, top, x1, bottom = plan.crop_box
    width, height = x1-x0, bottom-top
    scaled_w, scaled_h = (int(round(v*plan.scale)) for v in image_size)
    metadata: dict[str, Any] = {
        'watermark': str(wm.path), 'watermark_gap': wm.gap,
        'watermark_avoid_satisfied': False, 'watermark_gap_actual': '',
        'watermark_person_shift': '', 'person_right_cut': '',
    }
    if wm.image.size != (width, height) or not (0 <= top < bottom <= scaled_h) or scaled_w < width:
        return None, metadata, 'watermark_geometry_invalid'
    scaled_mask = np.asarray(Image.fromarray(foreground).resize((scaled_w, scaled_h), Image.Resampling.NEAREST)) > 0
    band = scaled_mask[top:bottom, :]
    has, left_edges, right_edges = row_bounds(band)
    if not has.any():
        return None, metadata, 'watermark_person_not_visible'
    left_active, right_active = has & wm.left_has, has & wm.right_has
    high = min(scaled_w-width, int((left_edges[left_active]-wm.left_right[left_active]).min())) if left_active.any() else scaled_w-width
    low = max(0, int((right_edges[right_active]-wm.right_left[right_active]).max())) if right_active.any() else 0
    metadata.update(watermark_crop_left_min=low, watermark_crop_left_max=high)
    if low > high:
        return None, metadata, 'watermark_avoidance_unreachable：真实源画面空间不足，无法同时避让左右水印并留足间距'
    left = max(low, min(x0, high))
    cropped_person = band[:, left:left+width]
    if not cropped_person.any():
        return None, metadata, 'watermark_person_not_visible'
    distance = cv2.distanceTransform((~wm.pixels).astype(np.uint8), cv2.DIST_C, 3)
    nearest = float(distance[cropped_person].min())
    overlap = int(np.logical_and(cropped_person, wm.pixels).sum())
    metadata.update({
        'watermark_person_shift': x0-left,
        'person_right_cut': max(0, int(right_edges[has].max())-left-width),
        'watermark_gap_actual': max(-1, nearest-1),
        'watermark_overlap_pixels': overlap,
        'watermark_avoid_satisfied': overlap == 0 and nearest >= wm.gap+1,
    })
    if not metadata['watermark_avoid_satisfied']:
        return None, metadata, 'watermark_clearance_check_failed'
    metrics = dict(plan.metrics)
    delta = x0-left
    if 'horizontal_left_margin' in metrics:
        metrics['horizontal_left_margin'] += delta
        metrics['horizontal_right_margin'] -= delta
        metrics['horizontal_center_offset'] = (metrics['horizontal_left_margin']-metrics['horizontal_right_margin'])/2
        metrics['horizontal_center_constrained'] = abs(metrics['horizontal_left_margin']-metrics['horizontal_right_margin']) > 2
    metrics.update(metadata)
    metrics['original_crop_box'] = plan.crop_box
    adjusted = type(plan)(plan.scale, (left, top, left+width, bottom), plan.strategy, metrics)
    return adjusted, metadata, ''


def apply_watermark(image: Image.Image, wm: Watermark) -> Image.Image:
    if image.size != wm.image.size:
        raise ValueError('成图与水印尺寸不一致')
    base = image.convert('RGB').convert('RGBA')
    base.alpha_composite(wm.image, (0, 0))
    return base.convert('RGB')
