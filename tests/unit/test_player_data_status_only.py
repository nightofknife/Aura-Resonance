from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from packages.resonance_shared.freight_startup import PROFILE_DETAIL_LABELS
from plans.resonance_pc.src.actions import player_data_pc_actions as player_data


STATUS = {
    "cargo": {"current": 126, "max": 748},
    "clarity": {"current": 282, "max": 282},
    "fatigue": {"current": 597, "max": 848},
}
OLD_IDENTITY = {"uid": "8820206170", "nickname": "旧昵称", "level": 74}


@pytest.mark.parametrize("fail_capture", [False, True])
def test_profile_refresh_only_reads_status_and_commits_after_success(tmp_path, monkeypatch, fail_capture):
    service = PersistentDataService(tmp_path / "install")
    old = {
        "profile": OLD_IDENTITY,
        "status": {"cargo": {"current": 1, "max": 2}, "future_status": 7},
        "location": {"current_city": "修格里城"},
        "inventory": {"categories": {}},
        "metadata": {"section_updated_at": {"location": "old-location", "profile": "old-profile"}},
    }
    service.set(player_data.USER_INFO_FILE, [], old)
    captured = []
    fatigue_image = cv2.imread(str(Path(__file__).resolve().parents[1] / "fixtures/profile_status_digits/fatigue_58_864.png"))
    now = [0.0]
    monkeypatch.setattr(player_data.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(player_data.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))

    class App:
        def click(self, **kwargs):
            pass

        def capture(self, *, rect):
            captured.append(rect)
            # Any identity ROI would fail here, including the old enlarged UID crop.
            field = next(key for key, region in player_data._PROFILE_FIELD_REGIONS.items() if region == rect)
            assert field in STATUS
            if fail_capture and field == "fatigue":
                return SimpleNamespace(success=False)
            if field == "fatigue":
                return SimpleNamespace(success=True, image=fatigue_image.copy())
            return SimpleNamespace(success=True, image=np.full((rect[3], rect[2], 3), list(STATUS).index(field), dtype=np.uint8))

    class Ocr:
        fatigue_calls = 0

        def recognize_all(self, *, source_image, recognition_only=False):
            if int(source_image.max()) > 2:
                assert recognition_only is True
                text = str(STATUS["fatigue"]["current" if self.fatigue_calls % 2 == 0 else "max"])
                self.fatigue_calls += 1
                return SimpleNamespace(results=[SimpleNamespace(text=text, confidence=1.0)])
            assert recognition_only is False
            field = list(STATUS)[int(source_image[0, 0, 0])]
            value = STATUS[field]
            return SimpleNamespace(results=[SimpleNamespace(text=f"{value['current']}/{value['max']}", confidence=1.0)])

    monkeypatch.setattr(player_data, "_wait_for_any_marker", lambda *args, **kwargs: [])
    monkeypatch.setattr(player_data, "_wait_for_profile_panel", lambda *args, **kwargs: None)
    monkeypatch.setattr(player_data, "_open_profile_panel", lambda *args, **kwargs: None)
    monkeypatch.setattr(player_data, "_close_profile_panel_to_main", lambda *args: None)
    monkeypatch.setattr(player_data, "_best_effort_return_to_main", lambda *args: None)
    kwargs = dict(stages=["profile"], app=App(), ocr=Ocr(), vision=object(), persistent_data=service)
    if fail_capture:
        with pytest.raises(player_data.StopTaskException, match="capture failed"):
            player_data.resonance_pc_player_data_refresh(**kwargs)
        assert service.read(player_data.USER_INFO_FILE) == old
    else:
        result = player_data.resonance_pc_player_data_refresh(**kwargs)
        assert result["status"] == STATUS
        assert "profile" not in result
        assert result["metadata"]["executed_stages"] == ["profile"]
        assert result["metadata"]["executed_profile_sections"] == ["cargo", "clarity", "fatigue"]
        assert result["metadata"]["skipped_profile_sections"] == [
            *PROFILE_DETAIL_LABELS, "sparkling_water", "bento_count", "work_meals", "love_bentos",
        ]
        assert "recovery" not in result
        saved = service.read(player_data.USER_INFO_FILE)
        assert "profile" not in saved
        assert saved["status"] == {**STATUS, "future_status": 7}
        assert saved["location"] == old["location"]
        assert saved["inventory"] == old["inventory"]
        assert saved["metadata"]["section_updated_at"]["location"] == "old-location"
        assert saved["metadata"]["section_updated_at"]["profile"] == result["metadata"]["section_updated_at"]["profile"]
    assert captured[:2] == [player_data._PROFILE_FIELD_REGIONS[key] for key in ("cargo", "clarity")]
    assert all(region == player_data._PROFILE_FIELD_REGIONS["fatigue"] for region in captured[2:])
    assert len(captured[2:]) == (15 if fail_capture else 2)


def test_profile_retirement_preserves_unrelated_keys_and_unselected_data():
    old = {"profile": {**OLD_IDENTITY, "custom": "keep"}}
    original = copy.deepcopy(old)
    merged = player_data._merge_latest(old, {"status": STATUS}, section_updated_at={"profile": "new"}, updated_at="new")
    assert merged["profile"] == {"custom": "keep"}
    assert old == original
    location_only = player_data._merge_latest(old, {"location": {"current_city": "海角城"}}, section_updated_at={"location": "new"}, updated_at="new")
    assert location_only["profile"] == original["profile"]


@pytest.mark.parametrize("fail", [False, True])
def test_expanded_profile_persists_selected_fields_after_return(tmp_path, monkeypatch, fail):
    service = PersistentDataService(tmp_path)
    initial = {"status": {"cargo": {"current": 2, "max": 900}, "city_reputation": {"旧城": 10}},
               "metadata": {"profile_section_updated_at": {"cargo": "old"}}}
    service.set(player_data.USER_INFO_FILE, [], initial)
    fields = {"trade_level": 80, "passenger_level": 30, "manufacturing_level": 19,
              "city_reputation": {"甲城": 120, "乙城": 0}, "environmental_reputation": 2119}
    calls = []

    def scan(sections):
        assert sections == list(fields)
        calls.append("details")
        if fail:
            raise player_data.StopTaskException("Incomplete city reputation list", success=False)
        return fields

    monkeypatch.setattr(player_data, "_wait_for_any_marker", lambda *args, **kwargs: None)
    monkeypatch.setattr(player_data, "_open_profile_panel", lambda *args, **kwargs: calls.append("profile"))
    monkeypatch.setattr(player_data, "_close_profile_panel_to_main", lambda *args: calls.append("main"))
    monkeypatch.setattr(player_data, "_best_effort_return_to_main", lambda *args: calls.append("cleanup"))
    monkeypatch.setattr(player_data, "ProfileDetailsReader", lambda *args: SimpleNamespace(read=scan))
    inputs = dict(stages=["profile"], profile_sections=list(fields), app=object(), ocr=object(), vision=object(),
                  persistent_data=service)
    if fail:
        with pytest.raises(player_data.StopTaskException, match="Incomplete city"):
            player_data.resonance_pc_player_data_refresh(**inputs)
        assert calls == ["profile", "details", "cleanup"]
        assert PersistentDataService(tmp_path).read(player_data.USER_INFO_FILE) == initial
        return
    result = player_data.resonance_pc_player_data_refresh(**inputs)
    assert calls == ["profile", "details", "main"]
    assert result["status"] == fields
    assert result["metadata"]["executed_profile_sections"] == list(fields)
    saved = player_data.load_pc_user_info(PersistentDataService(tmp_path))
    assert saved["status"] == {**initial["status"], **fields}
    assert saved["metadata"]["profile_section_updated_at"] == {
        **initial["metadata"]["profile_section_updated_at"], **result["metadata"]["profile_section_updated_at"],
    }
