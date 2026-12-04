"""Exercise only the framework runner lifecycle and benchmark task."""

from __future__ import annotations

import pytest

from packages.aura_game import EmbeddedGameRunner, SubprocessGameRunner


@pytest.mark.parametrize("runner_class", [EmbeddedGameRunner, SubprocessGameRunner])
def test_runner_discovers_and_executes_tasks(runner_class) -> None:
    runner = runner_class()
    try:
        assert runner.start()["ready"] is True
        games = {row["game_name"]: row for row in runner.list_games()}
        required_games = {"aura_benchmark", "resonance_pc"}
        assert required_games.issubset(games)

        for game_name in required_games:
            assert games[game_name]["task_error_count"] == 0
            assert runner.list_tasks(game_name)

        result = runner.run_task(
            game_name="aura_benchmark",
            task_ref="tasks:single_sleep.yaml:single_sleep",
            inputs={"duration_ms": 1, "scenario": "project_smoke"},
            wait=True,
            timeout_sec=60,
        )
        assert result["run"]["detail"]["status"] == "success"
        assert runner.stop()["ready"] is False
    finally:
        runner.close()
