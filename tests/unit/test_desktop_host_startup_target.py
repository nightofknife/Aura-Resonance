import pytest

from packages.resonance_desktop_host.settings import GAME_EXECUTABLE, Settings
from packages.resonance_desktop_host.tasks import prepare_workflow


@pytest.mark.parametrize("launch_if_not_running", [True, False])
def test_startup_uses_the_selected_executable_in_place_of_the_general_launch_path(tmp_path, launch_if_not_running):
    settings = Settings(tmp_path)
    selected = tmp_path / "脚本 客户端.EXE"
    requests, _ = prepare_workflow(
        settings,
        [{"id": "startup", "inputs": {"executable_path": "", "launch_if_not_running": launch_if_not_running}},
         {"id": "close"}],
        {},
        target_executable_path=str(selected),
    )

    assert requests[0].step == "startup"
    assert requests[0].inputs["executable_path"] == str(selected)
    assert requests[0].inputs["launch_if_not_running"] is launch_if_not_running
    assert "executable_path" not in requests[1].inputs


def test_automatic_startup_preserves_normal_executable_validation(tmp_path):
    settings = Settings(tmp_path)
    with pytest.raises(ValueError, match="游戏路径为空"):
        prepare_workflow(settings, [{"id": "startup"}], {})

    renamed = tmp_path / "手动客户端.exe"
    renamed.touch()
    with pytest.raises(ValueError, match="游戏路径无效"):
        prepare_workflow(settings, [{"id": "startup", "inputs": {"executable_path": str(renamed)}}], {})

    executable = tmp_path / GAME_EXECUTABLE
    executable.touch()
    requests, _ = prepare_workflow(settings, [{"id": "startup", "inputs": {"executable_path": str(executable)}}], {})
    assert requests[0].inputs["executable_path"] == str(executable.resolve())
