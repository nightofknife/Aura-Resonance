from types import SimpleNamespace

import numpy as np
import pytest

from plans.resonance_pc.src.actions._train_formation_vision import TrainFormationVision, _template


@pytest.mark.parametrize("appearance, expected_page", [
    ("enabled", "station"),
    ("dimmed", "unknown"),
    ("absent", "unknown"),
])
def test_formation_station_detection_requires_only_enabled_maintenance(appearance, expected_page):
    rgb = np.full((720, 1280, 3), 24, np.uint8)
    maintenance = _template("station_maintenance")
    height, width = maintenance.shape[:2]
    x, y = 940, 656
    if appearance != "absent":
        rgb[y:y + height, x:x + width] = maintenance if appearance == "enabled" else maintenance // 2

    app = SimpleNamespace(capture=lambda **_: SimpleNamespace(success=True, image=rgb))
    result = TrainFormationVision(app, None, None).observe()

    assert result["page"] == expected_page
    maintenance_center = x + width // 2, y + height // 2
    assert result["buttons"] == ({"maintenance": maintenance_center} if expected_page == "station" else {})
