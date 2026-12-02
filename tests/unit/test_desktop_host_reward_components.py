"""WPF workflow settings and task preparation use the same commission selection as Qt."""
import pytest

from packages.resonance_desktop_host.settings import Settings
from packages.resonance_desktop_host.tasks import prepare_workflow
from packages.resonance_desktop.logic import PC_REWARD_COLLECTION_TASK_REF


@pytest.mark.parametrize(("legacy", "expected"), [
    (None, "daily_mission,battle_pass,commission_dispatch"),
    ("battle_pass", "battle_pass,commission_dispatch"),
    ("", "commission_dispatch"),
])
def test_host_enables_commission_when_loading_two_component_settings(tmp_path, legacy, expected):
    settings = Settings(tmp_path)
    if legacy is not None:
        settings.repository.set_value("workflow/reward_components", legacy)
    assert settings.get("workflow")["reward_components"] == expected
    requests, _ = prepare_workflow(settings, [{"id": "rewards"}], {})
    assert len(requests) == 1 and requests[0].task_ref == PC_REWARD_COLLECTION_TASK_REF
    assert requests[0].inputs == {key: key in expected.split(",") for key in
                                  ("daily_mission", "battle_pass", "commission_dispatch")}


def test_host_saves_explicit_commission_opt_out_in_shared_settings(tmp_path):
    settings = Settings(tmp_path)
    snapshot = {"daily_mission": False, "battle_pass": True, "commission_dispatch": False}
    assert settings.save("workflow", {"reward_components": snapshot})["reward_components"] == "battle_pass"
    reloaded = Settings(tmp_path)
    assert reloaded.storage.value("workflow/disabled_reward_components") == "daily_mission,commission_dispatch"
    requests, _ = prepare_workflow(reloaded, [{"id": "rewards"}], {})
    assert requests[0].inputs == snapshot
