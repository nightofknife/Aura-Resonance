"""Shared template matching for deep-dive event text and selection cards."""

import cv2
import numpy as np


def score_option_text(roi, reference):
    if roi.shape[0] < reference.shape[0] or roi.shape[1] < reference.shape[1]:
        return None
    height, width = reference.shape[:2]
    response = cv2.matchTemplate(roi, reference, cv2.TM_CCOEFF_NORMED)
    if not np.isfinite(response).all():
        return None
    _, ncc, _, (x, y) = cv2.minMaxLoc(response)
    patch = roi[y:y + height, x:x + width]
    mae = np.abs(patch.astype(float) - reference.astype(float)).mean()
    means = [image.mean(axis=(0, 1)) for image in (patch, reference)]
    chroma = [(mean - mean.mean()) / max(mean.mean(), 1.0) for mean in means]
    similarity = max(0.0, 1.0 - float(np.abs(chroma[0] - chroma[1]).sum()))
    score = 0.65 * float(ncc) + 0.20 * max(0.0, 1.0 - float(mae) / 64.0) + 0.15 * similarity
    return score, [x + width // 2, y + 12]


def find_selection_cards(gray, template):
    left, top, right, bottom = 90, 470, 1190, 575
    found = []
    for name, selected in (("card_unselected", False), ("card_selected", True)):
        reference = template(name)
        response = cv2.matchTemplate(gray[top:bottom, left:right], reference, cv2.TM_CCOEFF_NORMED)
        if not np.isfinite(response).all():
            return []
        for _ in range(5):
            _, score, _, (x, y) = cv2.minMaxLoc(response)
            if score < 0.85:
                break
            point = [x + left + reference.shape[1] // 2, y + top + reference.shape[0] // 2 - 180]
            found.append({"point": point, "selected": selected, "score": score})
            response[max(0, y - 40):y + 41, max(0, x - 90):x + 91] = -1
    unique = []
    for card in sorted(found, key=lambda card: -card["score"]):
        if all(abs(card["point"][0] - other["point"][0]) > 100 for other in unique):
            unique.append(card)
    return sorted(unique, key=lambda card: card["point"][0])
