import asyncio

import pytest

from plans.resonance_pc.src.actions import _deep_dive_choice_target as choices
from plans.resonance_pc.src.actions import _deep_dive_event_flow as healing
from plans.resonance_pc.src.actions import _deep_dive_runtime_events as events
from plans.resonance_pc.src.actions import _deep_dive_vortex_flow as vortex
from plans.resonance_pc.src.actions import consciousness_deep_dive_pc_actions as entry
from plans.resonance_pc.src.actions._deep_dive_native_choices import observe_choice


CARD_IDS = (89500080, 89500061, 89500128)


def snapshot(recommended=(), selected=None, revision=3):
    return dict(status="ready", kind="cards", revision=revision, subject_id=86100156,
                rows=[dict(id=id_, index=index, selected=id_ == selected, disabled=False,
                           recommended=index in recommended)
                      for index, id_ in enumerate(CARD_IDS, 1)])


@pytest.mark.parametrize("recommended,initial,expected", [
    ((), None, 2),
    ((3,), CARD_IDS[1], 3),
    ((1, 2), CARD_IDS[1], 1),
])
def test_opening_boon_prefers_recommended_then_confirms_the_same_card(monkeypatch, recommended, initial, expected):
    calls, draws = [], []

    def draw(cards):
        draws.append([card["native"]["index"] for card in cards])
        return cards[0]

    async def pause(_):
        pass

    class Bridge:
        selected = initial

        def read_deep_dive_choice(self):
            return snapshot(recommended, self.selected)

        def execute_deep_dive_choice(self, target):
            calls.append(target)
            if target["command"] == "select":
                self.selected = target["id"]
                return "applied"
            assert self.selected == target["id"]
            return "submitted"

    monkeypatch.setattr(choices.random, "choice", draw)
    monkeypatch.setattr(entry, "aura_sleep", pause)
    result = asyncio.run(entry._submit_opening_boon(Bridge()))

    assert [call["command"] for call in calls] == ["select", "confirm"]
    assert [call["index"] for call in calls] == [expected] * 2
    assert [call["id"] for call in calls] == [CARD_IDS[expected - 1]] * 2
    assert draws == ([list(recommended)] if recommended else [])
    assert result["boon_slot"] == expected
    assert result["recommended"] == bool(recommended)


@pytest.mark.parametrize("owner", ["battle", "healing", "vortex"])
def test_reward_context_uses_one_random_pick_and_keeps_it_through_confirmation(monkeypatch, owner):
    draws = []

    def draw(cards):
        draws.append([card["native"]["index"] for card in cards])
        return cards[0]

    monkeypatch.setattr(choices.random, "choice", draw)
    if owner == "battle":
        state = events.create_context("passive_reward", "board", 0)
        step = events.advance_context
    else:
        flow = healing if owner == "healing" else vortex
        state = {}
        flow.start(state, {"click": [1050, 540]}, 0)
        step = flow.step

    def stable(selected, now):
        observation = observe_choice({}, snapshot((1, 2), selected), None)
        step(state, observation, now)
        result = step(state, observation, now + .4)
        return result["native"] if isinstance(result, dict) else result[1]

    select = stable(CARD_IDS[1], 1)
    assert select["command"] == "select" and select["id"] == CARD_IDS[0]
    confirm = stable(CARD_IDS[0], 2)
    assert confirm["command"] == "confirm" and confirm["id"] == select["id"]
    assert confirm["revision"] == select["revision"]
    assert draws == [[1, 2]]


def test_opening_boon_claims_the_extra_pick_before_confirming(monkeypatch):
    selected = set()
    calls = []

    class Bridge:
        def read_deep_dive_choice(self):
            frame = snapshot()
            frame["required_count"] = 2
            for row in frame["rows"]:
                row["selected"] = row["id"] in selected
            return frame

        def execute_deep_dive_choice(self, target):
            calls.append(target["command"])
            if target["command"] == "select":
                assert target["id"] not in selected
                selected.add(target["id"])
                return "applied"
            assert target["id"] in selected and len(selected) == 2
            return "submitted"

    async def pause(_):
        pass

    monkeypatch.setattr(entry, "aura_sleep", pause)
    result = asyncio.run(entry._submit_opening_boon(Bridge()))
    assert calls == ["select", "select", "confirm"]
    assert result["boon_id"] in selected and set(result["boon_ids"]) == selected


@pytest.mark.parametrize("owner", ["battle", "healing", "vortex"])
@pytest.mark.parametrize("ids,required", [(CARD_IDS, 2), (tuple(range(21, 28)), 1)])
def test_native_inventory_and_bonus_picks_finish_one_panel_once(owner, ids, required):
    if owner == "battle":
        state = events.create_context("passive_reward", "board", 0)
        step = events.advance_context
    else:
        flow = healing if owner == "healing" else vortex
        state = {}
        flow.start(state, {"native_entry_submitted": True}, 0)
        step = flow.step
    selected, commands = [], []
    for tick in range(14):
        frame = dict(kind="cards", status="ready", subject_id=86100156, revision=17,
                     required_count=required, rows=[
                         dict(index=i, id=id_, selected=id_ in selected, disabled=False)
                         for i, id_ in enumerate(ids, 1)])
        result = step(state, observe_choice({}, frame, None), 1 + tick * .4)
        command = result.get("native") if isinstance(result, dict) else result[1]
        if not command:
            continue
        assert command["revision"] == 17
        commands.append(command["command"])
        if command["command"] == "select":
            assert command["id"] not in selected
            selected.append(command["id"])
        else:
            assert command["id"] in selected and len(selected) == required
    assert commands == ["select"] * required + ["confirm"]


@pytest.mark.parametrize("flow,prefix", [(healing, "event"), (vortex, "vortex")])
def test_wrong_native_ending_after_accepted_choice_does_not_dismiss(flow, prefix):
    event_id, ids = (89800097, (86100110, 86100435)) if flow is healing else (89800085, (86100297, 86100298))
    state = {}
    flow.start(state, {"native_entry_submitted": True}, 0)
    kind = "healing" if flow is healing else "vortex"

    def options(selection):
        frame = dict(kind="options", status="ready", subject_id=event_id, revision=1,
                     rows=[dict(index=i, id=id_, selected=id_ == selection, disabled=False)
                           for i, id_ in enumerate(ids, 1)])
        return observe_choice({}, frame, kind)

    page = options(None)
    flow.step(state, page, 1)
    _, target = flow.step(state, page, 2)
    page = options(target["id"])
    flow.step(state, page, 3)
    assert flow.step(state, page, 4)[0] == prefix + "_option_submit"
    wrong = observe_choice({}, dict(kind="event_end", status="ready", revision=2, subject_id=89800014,
                                   rows=[dict(index=1, id=89800014, selected=False, disabled=False)]), kind)
    flow.step(state, wrong, 5)
    assert flow.step(state, wrong, 6) == (prefix + "_blocked", None)


@pytest.mark.parametrize("result", ["battle_defeat", "battle_victory"])
def test_native_battle_result_needs_the_active_level(result):
    context = events.create_context("battle", "player_move_node", 0)
    context.update(battle_level=20101955, phase="battle_wait")
    page = observe_choice({}, dict(kind=result, status="ready", revision=5, subject_id=20101954,
                          rows=[dict(index=1, id=20101954, selected=False, disabled=False)]), "battle")
    assert events.advance_context(context, page, 1) == {"status": "blocked", "reason": "battle_result_level_mismatch"}
    assert context["victory"] is False


def test_won_sub_battle_can_return_directly_to_its_declared_next_options():
    context = events.create_context("battle", "vortex_sub_battle", 0)
    context.update(battle_level=20101978, phase="battle_rewards", victory=True, next_event_id=89800090)

    def after_win(subject):
        return dict(scene="event_options", valid=True, event_option_id=subject)

    for t in (1, 2, 3):
        assert events.advance_context(context, after_win(89800091), t)["status"] == "waiting"
    observed = after_win(89800090)
    statuses = [events.advance_context(context, observed, t)["status"] for t in (4, 5, 6)]
    assert "completed" in statuses
