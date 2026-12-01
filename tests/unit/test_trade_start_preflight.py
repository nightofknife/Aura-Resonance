from pathlib import Path
from types import SimpleNamespace

import numpy as np
from jinja2.nativetypes import NativeEnvironment
from PIL import Image
import pytest
import yaml

from plans.aura_base.src.services.vision_service import VisionService
from plans.resonance_pc.src.actions import _depart_button_vision as departure
from plans.resonance_pc.src.actions import runtime_preflight_pc_actions as preflight
from plans.resonance_pc.src.actions._train_carriage_catalog import CARRIAGE_NAMES


@pytest.mark.parametrize(("layout", "expected_error", "elapsed"), [
    ("standard", None, 2.0),
    ("oversized", "trade_start_hud_oversized", 5.0),
    ("unknown", "trade_start_screen_unconfirmed", 5.0),
])
def test_trade_start_polls_for_stable_departure_button(monkeypatch, layout, expected_error, elapsed):
    image = np.full((100, 160, 3), 17, np.uint8)
    if layout == "standard":
        fixture = Path(__file__).resolve().parents[1] / "fixtures/depart_button/actual-matched-crop.png"
        with Image.open(fixture) as template:
            image[30:72, 20:126] = np.asarray(template.convert("RGB"))
    elif layout == "oversized":
        image[20:71, 17:147] = departure._load_oversized_template()

    clock = SimpleNamespace(now=0.0)
    captures = []

    def sleep(scope, seconds):
        clock.now += min(seconds, scope.remaining)
        scope.checkpoint()

    monkeypatch.setattr(preflight, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(preflight, "POLL_INTERVAL", 0.5)
    monkeypatch.setattr(preflight.OperationScope, "sleep", sleep)

    def capture(*, rect):
        captures.append(rect)
        return SimpleNamespace(success=True, image=image)

    app = SimpleNamespace(capture=capture)
    vision = VisionService()
    if expected_error is None:
        result = preflight.resonance_pc_require_trade_start_screen(app=app, vision=vision)
        assert result["ok"] is True and result["page_state"] == "city_main"
    else:
        with pytest.raises(departure.DepartButtonError) as failure:
            preflight.resonance_pc_require_trade_start_screen(app=app, vision=vision)
        assert failure.value.code == expected_error
    assert clock.now == elapsed
    assert len(captures) > 1
    assert all(region == departure.REGION for region in captures)


@pytest.mark.parametrize("auto_passenger", [False, True])
def test_freight_waits_for_preflight_and_preflight_requires_resolution_first(auto_passenger):
    tasks = Path(__file__).resolve().parents[2] / "plans/resonance_pc/tasks"
    freight = yaml.safe_load((tasks / "auto_cycle_trade_pc.yaml").read_text(encoding="utf-8"))
    steps = freight["auto_cycle_trade_pc"]["steps"]
    assert steps["run"]["depends_on"] == "preflight"
    env = NativeEnvironment()
    preflight_step = steps["preflight"]
    assert preflight_step["action"] == "aura.run_task"
    params = preflight_step["params"]
    assert params["task_ref"] == "tasks:trade_start_preflight_pc.yaml:trade_start_preflight_pc"
    assert params["result_assertions"] == {"ok": True}
    selected = env.from_string(params["inputs"]["auto_passenger"]).render(inputs={"auto_passenger": auto_passenger})
    assert selected is auto_passenger
    guard = yaml.safe_load((tasks / "trade_start_preflight_pc.yaml").read_text(encoding="utf-8"))
    checks = guard["trade_start_preflight_pc"]["steps"]
    assert checks["require_resolution"]["action"] == "resonance_pc.require_client_resolution"
    assert checks["require_start_screen"]["depends_on"] == "require_resolution"
    assert checks["require_start_screen"]["action"] == "resonance_pc.require_trade_start_screen"
    inventory_step = checks["read_carriage_snapshot"]
    assert inventory_step["depends_on"] == "require_start_screen"
    assert env.from_string(inventory_step["when"]).render(inputs={"auto_passenger": selected}) is auto_passenger
    assert inventory_step["action"] == "aura.run_task"
    assert inventory_step["params"] == {
        "task_ref": "tasks:read_train_carriage_counts_pc.yaml:read_train_carriage_counts_pc",
        "inputs": {},
        "result_assertions": {"success": True, "page_state": "city_main", "carriage_counts.车长室": 1},
    }
    counts = dict.fromkeys(CARRIAGE_NAMES, 0)
    counts.update({"车长室": 1, "重型货厢": 2})
    receipt = {"success": True, "page_state": "city_main", "total_carriages": 3,
               "train_capacity": 9, "carriage_counts": counts}
    nodes = {"read_carriage_snapshot": {"output": receipt}} if auto_passenger else {}
    snapshot = env.from_string(guard["trade_start_preflight_pc"]["returns"]["carriage_snapshot"]).render(
        inputs={"auto_passenger": selected}, nodes=nodes)
    forwarded = env.from_string(steps["run"]["params"]["preflight_carriage_snapshot"]).render(
        nodes={"preflight": {"output": {"carriage_snapshot": snapshot}}})
    assert forwarded == (receipt if auto_passenger else None)
