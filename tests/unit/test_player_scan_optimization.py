"""Native matching is authoritative. Scrolling must still cover the complete grid."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS

import cv2
import numpy as np
import pytest

from packages.aura_core.utils.exceptions import StopTaskException
from plans.aura_base.src.services.ocr_onnx_pipeline import OnnxOcrPipeline
from plans.aura_base.src.services.ocr_service import OcrService
from plans.resonance_pc.src.actions import _player_catalog_search as search
from plans.resonance_pc.src.actions import _player_grid as grid
from plans.resonance_pc.src.actions import inventory_pc_actions as inventory


def test_count_masks_preserve_native_shift_scores_and_ranking():
    from plans.aura_base.src.services.vision_service import VisionService
    reader = inventory.load_inventory_digit_catalog(vision=VisionService())
    for digit, samples in reader["_templates"].items():
        glyph = samples[-1]
        ref = inventory.normalize_quantity_digit(glyph, reader)
        translations = [cv2.warpAffine(ref, np.float32([[1, 0, dx], [0, 1, dy]]),
                                       (ref.shape[1], ref.shape[0]), flags=cv2.INTER_NEAREST) > 0
                        for dx in range(-1, 2) for dy in range(-1, 2)]
        scores = {key: max(2 * int((mask & (tpl > 0)).sum()) / int(mask.sum() + (tpl > 0).sum())
                           for mask in translations for tpl in templates)
                  for key, templates in reader["_templates"].items()}
        first, second = sorted(scores, key=scores.get, reverse=True)[:2]
        hit = inventory.match_quantity_digit(glyph, reader)
        assert (hit["digit"], hit["second_digit"]) == (first, second)
        assert hit["score"] == scores[first] and hit["margin"] == scores[first] - scores[second]


@pytest.mark.parametrize("failure", ["empty", "nonfinite", "error", "no_native", "success"])
def test_shortlist_only_nominates_and_restores_catalog_order(failure):
    page = np.zeros((626, 680, 3), np.uint8)
    bank = search.CatalogSearch("equipment", [1, 2, 3], [.55] * 3)
    actual = []
    def coarse(**kw):
        if failure == "error":
            raise cv2.error("preprocessing failed")
        scores = {"empty": [0, 0, 0], "nonfinite": [.2, float('nan'), .8]}.get(failure, [.8, .1, .77])
        return [NS(confidence=x) for x in scores]
    def native(**kw):
        assert kw["threshold"] == .82 and kw["source_image"] is page
        actual.append(kw["template_images"])
        return [NS(matches=[] if failure == "no_native" and len(actual) == 1 else [ref])
                for ref in kw["template_images"]]
    vis = NS(find_all_templates_batch=native, find_templates_batch=coarse)
    result = search.find_catalog_matches(vis, bank, source_image=page, template_images=list("abc"),
                                         match_method=cv2.TM_CCOEFF_NORMED, threshold=.82)
    if failure == "success":
        assert actual == [list("ac")]
        assert [m.matches for m in result] == [["a"], [], ["c"]]
    else:
        assert actual[-1] == list("abc")
        assert [m.matches for m in result] == [["a"], ["b"], ["c"]]


def test_lab_filter_keeps_all_integer_alignments():
    rng = np.random.default_rng(123)
    ref = rng.integers(0, 256, size=(50, 120, 3), dtype=np.uint8)
    preview, limit = search._item_preview(ref, .82, 100.)
    for y in range(3):
        for x in range(3):
            page = cv2.copyMakeBorder(ref, y, 8-y, x, 8-x, cv2.BORDER_REPLICATE)
            small = search._reduce(search.lab_chroma_blur(page), 3) - search._LAB_OFFSET
            error = cv2.matchTemplate(small, preview, cv2.TM_SQDIFF).min()
            assert 1 / (1 + error / (preview.size * 100)) >= limit


def test_equipment_drag_has_overlap_and_rechecks_missed_frame():
    rng = np.random.default_rng(42)
    pixels = rng.integers(0, 256, size=(1076, 680, 3), dtype=np.uint8)
    calls = []
    bridge = NS(enabled=True, config={})
    app = NS(controller=NS(bridge=bridge), drag=lambda *p, **kw: calls.append((p, kw)))
    images = iter([np.zeros_like(pixels[:626]), pixels[450:]])
    result = grid.next_grid(app, pixels[:626], lambda: next(images), (1000, 620), (1000, 310),
                            duration=.5, hold=.5, equipment=True)
    assert np.array_equal(result, pixels[450:])
    assert calls == [((1000, 620, 1000, 170), dict(duration=.35, hold_before_release_sec=.12))]
    with pytest.raises(StopTaskException, match="重叠"):
        grid.next_grid(app, pixels[:626], lambda: np.zeros_like(pixels[:626]), (1000, 620),
                       (1000, 310), duration=.5, hold=.5, equipment=True)
    assert len(calls) == 2


def test_no_stable_capture_or_rejected_drag_never_looks_like_the_bottom(monkeypatch):
    monkeypatch.setattr(grid.time, "sleep", lambda *_: None)
    frames = iter([np.full((5, 5, 3), value, np.uint8) for value in (0, 10, 20)])
    app = NS(drag=lambda *a, **kw: NS(success=False))
    with pytest.raises(StopTaskException, match="移动"):
        grid.stable_grid(app, lambda: next(frames), attempts=2, interval=.01, max_diff=1.5)
    with pytest.raises(StopTaskException, match="拖动"):
        grid.next_grid(app, None, lambda: pytest.fail("rejected"), (1, 2), (1, 1), duration=.5, hold=.5)


def test_batch_ocr_preserves_missing_rows_and_applies_threshold(monkeypatch):
    service = OcrService()
    pipe = object.__new__(OnnxOcrPipeline)
    pipe.metadata = NS(default_score_threshold=.6)
    monkeypatch.setattr(pipe, "_recognize_crops",
                        lambda crops: (["12", "", "15", "7"], [.9, .95, .2, 1.]))
    service._engine = pipe
    rows = asyncio.run(service._recognize_lines_async([np.zeros((16, 32, 3), np.uint8)] * 4))
    assert [r.text for r in rows] == ["12", "", "", "7"]
    assert [r.found for r in rows] == [True, False, False, True]
