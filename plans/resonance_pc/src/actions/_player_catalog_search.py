"""Per-refresh shortlists for the three expensive player-data template banks."""
from __future__ import annotations

from dataclasses import dataclass
import math

import cv2
import numpy as np

from packages.aura_core.observability.logging.core_logger import logger
from ....aura_base.src.services.vision_service import MultiMatchResult, lab_chroma_blur


_LAB_OFFSET = np.float32([25, 128, 128])


def _reduce(image, factor):
    height, width = image.shape[:2]
    height -= height % factor
    width -= width % factor
    return cv2.resize(image[:height, :width].astype(np.float32, copy=False),
                      (width // factor, height // factor), interpolation=cv2.INTER_AREA)


def _item_preview(rgb, threshold, scale):
    # Any integer match aligns with one of these nine phases on a 3x3 grid.
    # For block means, the norm of the residual is at most the original norm
    # divided by 3. Add the worst phase shift and roundoff before rejecting.
    lab = lab_chroma_blur(rgb)
    h, w = lab.shape[:2]
    h, w = (h - 2) // 3 * 3, (w - 2) // 3 * 3
    core = _reduce(lab[1:1 + h, 1:1 + w], 3)
    shift = max(cv2.norm(core, _reduce(lab[y:y + h, x:x + w], 3))
                for y in range(3) for x in range(3))
    radius = math.sqrt((1 / threshold - 1) * scale * lab.size + 2048) / 3
    limit = (radius + shift) ** 2 * 1.005 + 10
    # VisionService reports 1 / (1 + mean squared error / scale).
    return core - _LAB_OFFSET, 1 / (1 + limit / (core.size * scale))


@dataclass(frozen=True)
class CatalogSearch:
    category: str
    images: list
    cutoffs: list

    @classmethod
    def prepare(cls, category, images, layout):
        # Keep non-native catalogs on the original path. These cutoffs were
        # calibrated for these specific templates, scales and match profiles.
        if len(images) < 32 or category not in ("items", "equipment", "characters"):
            return None
        size = {"items": (50, 120), "equipment": (60, 100), "characters": (140, 140)}[category]
        if any(im.shape != (*size, 3) or im.dtype != np.uint8 for im in images):
            return None
        threshold = layout["character_match_threshold" if category == "characters" else "match_threshold"]
        if threshold != .82:
            return None
        if category == "items":
            if (layout.get("preprocess"), layout.get("match_method"), layout.get("score_scale")) != (
                    "lab_chroma_blur", "sqdiff", 100):
                return None
            candidates = [_item_preview(im, threshold, layout["score_scale"]) for im in images]
            return cls(category, [im for im, _ in candidates], [limit for _, limit in candidates])
        # Only a nomination threshold. The final native threshold stays at .82.
        return cls(category, [_reduce(im, 5) for im in images], [.55] * len(images))

    def shortlist(self, vision, options):
        page = options["source_image"]
        shape = (650, 1280) if self.category == "characters" else (626, 680)
        if (page.shape != (*shape, 3) or page.dtype != np.uint8 or
                len(self.images) != len(options["template_images"]) or
                not callable(getattr(vision, "find_templates_batch", None))):
            return None
        is_item = self.category == "items"
        small = _reduce(lab_chroma_blur(page), 3) - _LAB_OFFSET if is_item else _reduce(page, 5)
        matches = vision.find_templates_batch(
            source_image=small, template_images=self.images, threshold=0,
            use_grayscale=False, match_method=options["match_method"],
            preprocess="none", score_scale=options.get("score_scale"),
        )
        if len(matches) != len(self.images):
            return None
        selected = []
        for i, (match, cutoff) in enumerate(zip(matches, self.cutoffs)):
            if getattr(match, "debug_info", {}).get("error") or not math.isfinite(match.confidence):
                return None
            if match.confidence >= cutoff:
                selected.append(i)
        return selected


def find_catalog_matches(vision, search, **options):
    """Keep catalog order, including lookalikes, through the native NMS pass."""
    images = options["template_images"]
    if search is not None:
        try:
            selected = search.shortlist(vision, options)
        except (cv2.error, ValueError, FloatingPointError) as exc:
            logger.warning("Player catalog preview failed, using full search: %s", exc)
            selected = None
        if selected and len(selected) < len(images):
            subset = [images[index] for index in selected]
            results = vision.find_all_templates_batch(**{**options, "template_images": subset})
            if len(results) == len(selected) and any(row.matches for row in results):
                ordered = [MultiMatchResult() for _ in images]
                for index, result in zip(selected, results):
                    ordered[index] = result
                logger.debug("Player catalog %s: native templates=%d/%d",
                             search.category, len(selected), len(images))
                return ordered
    # Empty, invalid or unconfirmed preview results must not count as an empty page.
    return vision.find_all_templates_batch(**options)
