from collections import Counter
from itertools import count
from types import SimpleNamespace

import pytest

from packages.aura_core.utils.exceptions import StopTaskException
from plans.resonance_pc.src.actions import train_formation_pc_actions as formation


GUARD = "护卫队车厢"
FREIGHT = "重型货厢"
HEAD = ["车长室", "基础客厢", "标准货厢", GUARD]


def _frame(mounted, garage, *, counter=None, offset=0):
    return {
        "page": formation.EDIT,
        "completed": False,
        "all_selected": True,
        "garage_used": len(garage) if counter is None else counter,
        "garage_capacity": 6,
        "garage": [{"name": name, "point": (95 + 167 * index + offset, 617)}
                   for index, name in enumerate(garage)],
        "cars": [{"name": name, "number": number, "point": (250 * number + offset, 220),
                  "unload": (250 * number + offset, 322) if number > 1 else None}
                 for number, name in enumerate(mounted, 1)],
    }


def _replay(monkeypatch, before, after_click):
    clock = 0.0
    frame_ids = count()
    clicks = []

    def sleep(seconds):
        nonlocal clock
        clock += seconds

    def observe(**_):
        frame = before if not clicks else after_click(len(clicks), clock - clicks[-1][1])
        return {**frame, "frame_id": next(frame_ids)}

    def click(*, x, y):
        clicks.append(((x, y), clock))

    monkeypatch.setattr(formation, "time", SimpleNamespace(monotonic=lambda: clock))
    change = formation._CarriageChange(SimpleNamespace(click=click), SimpleNamespace(observe=observe),
                                       SimpleNamespace(checkpoint=lambda: None, sleep=sleep), GUARD, 1, FREIGHT, 1)
    change.frame = before
    change.length = len(before["cars"])
    return change, clicks


@pytest.mark.parametrize("unloading", [True, False])
def test_carriage_edit_retries_at_the_current_position_when_the_first_click_is_ignored(monkeypatch, unloading):
    mounted, garage = [*HEAD, GUARD], [FREIGHT]
    before = _frame(mounted, garage)
    shifted = _frame(mounted, garage, offset=12)
    # The saved counter sometimes stays at its old value while the draft changes.
    changed = (_frame(HEAD, [FREIGHT, GUARD], counter=1) if unloading
               else _frame([*mounted, FREIGHT], [], counter=1))
    change, clicks = _replay(monkeypatch, before, lambda attempts, _: shifted if attempts == 1 else changed)
    original = Counter(garage)

    used, cars = change._edit_carriage(unloading, 1, original)

    assert used == (2 if unloading else 0)
    assert cars == (Counter([FREIGHT, GUARD]) if unloading else Counter())
    assert original == Counter([FREIGHT])
    x, y = (1250, 322) if unloading else (95, 617)
    assert [point for point, _ in clicks] == [(x, y), (x + 12, y)]


@pytest.mark.parametrize("unloading", [True, False])
def test_carriage_edit_allows_only_three_additional_clicks(monkeypatch, unloading):
    before = _frame([*HEAD, GUARD], [FREIGHT])
    change, clicks = _replay(monkeypatch, before, lambda *_: before)

    with pytest.raises(StopTaskException, match="未确认车库数量或车厢装卸结果"):
        change._edit_carriage(unloading, 1, Counter([FREIGHT]))

    assert len(clicks) == 4
    assert change.draft_touched and not change.apply_attempted


def test_carriage_edit_waits_for_a_delayed_result_once_observed(monkeypatch):
    before = _frame([*HEAD, GUARD], [FREIGHT])
    changed = _frame(HEAD, [FREIGHT, GUARD])

    def after_click(_, elapsed):
        return changed if elapsed < .1 or elapsed >= 3 else before

    change, clicks = _replay(monkeypatch, before, after_click)

    assert change._edit_carriage(True, 1, Counter([FREIGHT])) == (2, Counter([FREIGHT, GUARD]))
    assert len(clicks) == 1


@pytest.mark.parametrize("observed_garage, counter", [
    ([FREIGHT, "标准客厢"], 2),
    (["标准客厢"], 2),
    ([FREIGHT], 1),
])
def test_carriage_edit_leaves_an_unconfirmed_changed_draft_for_inspection(monkeypatch, observed_garage, counter):
    before = _frame([*HEAD, GUARD], [FREIGHT])
    changed = _frame(HEAD, observed_garage, counter=counter)
    change, clicks = _replay(monkeypatch, before, lambda *_: changed)

    with pytest.raises(StopTaskException, match="未确认车库数量或车厢装卸结果"):
        change._edit_carriage(True, 1, Counter([FREIGHT]))

    assert len(clicks) == 1


def test_carriage_edit_refuses_a_type_present_only_in_number_four(monkeypatch):
    mounted = [*HEAD, FREIGHT]
    before = _frame(mounted, [FREIGHT])
    change, clicks = _replay(monkeypatch, before, lambda *_: before)

    with pytest.raises(StopTaskException) as refusal:
        change.plan_edits(mounted, 6, 1, 6, Counter([FREIGHT]))
    assert refusal.value.details["code"] == "formation_preflight_mounted"

    with pytest.raises(StopTaskException, match="列车上未找到可卸下的"):
        change.find_unload()
    assert not clicks
