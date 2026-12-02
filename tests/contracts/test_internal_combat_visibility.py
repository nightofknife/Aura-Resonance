from pathlib import Path

import yaml


def test_native_combat_actions_are_kept_out_of_the_user_task_catalog():
    plan = Path(__file__).resolve().parents[2] / "plans/resonance_pc"
    exports = yaml.safe_load((plan / "manifest.yaml").read_text(encoding="utf-8"))["exports"]
    private = {action["name"]: action for action in exports["actions"] if (
        action["name"].startswith("resonance_pc.bridge_combat_")
        or action["name"] == "resonance_pc.run_native_battle_scheme"
    )}
    assert len(private) == 6
    assert all(action.get("public") is False for action in private.values())
    assert all("bridge_combat_" not in str(task) and "native_battle_scheme" not in str(task)
               for task in exports["tasks"])
