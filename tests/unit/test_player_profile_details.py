from types import SimpleNamespace

import pytest

from plans.resonance_pc.src.actions import _player_profile_details as profile


def page(names, *, first_center=328):
    return profile.CityReputationPage(tuple((f"{name}城", points) for points, name in names),
                                      tuple(first_center + 45 * i for i in range(len(names))))


def replay(reader, monkeypatch, pages):
    calls = []
    frames = iter(pages)
    def read(*_args, **_kwargs):
        calls.append("read")
        return next(frames)

    monkeypatch.setattr(reader, "_stable", read)
    reader.scope = SimpleNamespace(checkpoint=lambda: None, sleep=lambda _: None)

    def drag(x0, y0, x1, y1, **kwargs):
        assert x0 == x1 and y0 > y1
        calls.append("drag")

    reader.app.drag = drag
    return calls


def test_city_scan_checks_bottom_when_the_total_is_unreadable(monkeypatch):
    cities = list(enumerate("甲乙丙丁戊己庚辛壬", start=10))
    first, last = page(cities[:7]), page(cities[2:])
    reader = profile.ProfileDetailsReader(SimpleNamespace(), None, None)
    calls = replay(reader, monkeypatch, [first, last, last, last])
    assert reader._read_cities(None, total=None) == {f"{name}城": points for points, name in cities}
    assert calls == ["read", "drag", "read", "drag", "read", "drag", "read"]


def test_city_scan_rejects_stable_list_with_wrong_total(monkeypatch):
    cities = list(enumerate("甲乙丙丁戊己庚辛壬", start=10))
    first, last = page(cities[:7]), page(cities[2:])
    reader = profile.ProfileDetailsReader(SimpleNamespace(), None, None)
    replay(reader, monkeypatch, [first, last, last, last])
    with pytest.raises(profile.StopTaskException, match="之和"):
        reader._read_cities(None, total=999)


def test_city_scan_stops_on_the_first_confirmed_bottom_and_keeps_zero_rows(monkeypatch):
    cities = [(i + 10 if i < 10 else 0, name) for i, name in enumerate("甲乙丙丁戊己庚辛壬癸子丑")]
    first = page(cities[:7])
    middle = page(cities[3:10], first_center=319)
    last = page(cities[5:], first_center=319)
    reader = profile.ProfileDetailsReader(SimpleNamespace(), None, None)
    calls = replay(reader, monkeypatch, [first, middle, last])
    total = sum(points for points, _ in cities)

    assert reader._read_cities(SimpleNamespace(shape=(26, 26)), total=total) == {
        f"{name}城": points for points, name in cities
    }
    assert calls == ["read", "drag", "read", "drag", "read"]


def test_city_scan_leaves_a_short_list_without_dragging(monkeypatch):
    reader = profile.ProfileDetailsReader(SimpleNamespace(), None, None)
    calls = replay(reader, monkeypatch, [page([(10, "甲"), (0, "乙")])])

    assert reader._read_cities(SimpleNamespace(shape=(26, 26)), total=10) == {"甲城": 10, "乙城": 0}
    assert calls == ["read"]


@pytest.mark.parametrize(("samples", "total"), [
    (("483753", "483753"), 483753),
    (("483753", "483752"), None),
])
def test_city_total_requires_two_matching_reads_without_blocking_other_values(monkeypatch, samples, total):
    reader = profile.ProfileDetailsReader(SimpleNamespace(), None, None)
    observed_totals = iter(samples)
    monkeypatch.setattr(reader, "_match", lambda *_args: SimpleNamespace(state="present"))
    monkeypatch.setattr(reader, "_text", lambda _frame, region, _scope: (
        next(observed_totals) if region == profile._CITY_TOTAL_REGION else "LV80"
    ))

    def stable(read, *_args):
        read(None, None)
        return read(None, None)

    monkeypatch.setattr(reader, "_stable", stable)
    assert reader._read_values(["trade_level"], include_city_total=True) == ({"trade_level": 80}, total)


@pytest.mark.parametrize(("pages", "error"), [
    ([page(list(enumerate("甲乙丙丁戊己庚")))] * 3, "向下拖动后未出现"),
    ([page(list(enumerate("甲乙丙"))), page(list(enumerate("戊己庚")))], "无法连续配对"),
])
def test_city_scan_rejects_unmoved_or_disconnected_pages(monkeypatch, pages, error):
    reader = profile.ProfileDetailsReader(SimpleNamespace(), None, None)
    replay(reader, monkeypatch, pages)
    with pytest.raises(profile.StopTaskException, match=error):
        reader._read_cities(None, total=None)
