"""Plan and save the available portion of a Mirage Island preset."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import time

from ....aura_base.src.platform.contracts import TargetRuntimeError


_LAYOUT_DIR = Path(__file__).resolve().parents[2] / "data/meta"
_MAIN_LAYOUT = json.loads((_LAYOUT_DIR / "mirage_island_main_layout.json").read_text(encoding="utf-8"))
_ANNEX_LAYOUTS = {
    preset: json.loads((_LAYOUT_DIR / f"mirage_island_annex_{preset}.json").read_text(encoding="utf-8"))
    for preset in _MAIN_LAYOUT["presets"]
}
_MAIN_BUILT_IN = {
    row["furniture_id"]: row["position"] for row in _MAIN_LAYOUT["built_in"] if row["mode"] != "outside_design_area"
}
_STACKABLE_AQUARIUM = 81300560

def plan_available_furniture(snapshot, preset, *, main, preset_name="non_garbage", existing_only=False):
    """Use only the preset's configured floor positions."""
    width, depth = snapshot["floor_width"], snapshot["floor_depth"]
    if not (0 < width <= 128 and 0 < depth <= 128):
        raise ValueError("海岛地面尺寸无效。")
    occupied = set()
    preserved = Counter()
    reusable = Counter()
    existing = set()
    built_in = _MAIN_BUILT_IN if main else {}

    def footprint(x, y, w, d):
        return {(column, row) for column in range(x, x + w) for row in range(y, y + d)}

    def slot(x, y, w, d):
        if not (0 <= x < x + w <= width and 0 <= y < y + d <= depth):
            return set()
        cells = footprint(x, y, w, d)
        return cells if occupied.isdisjoint(cells) else set()

    occupied.update((cell["x"], cell["y"]) for cell in snapshot.get("blocked_floor_cells") or [])
    movable_facilities = []
    for item in snapshot["placements"]:
        furniture_id = item["furniture_id"]
        if item.get("removable"):
            reusable[furniture_id] += 1
            existing.add((furniture_id, item["x"], item["y"], item.get("layer", 0)))
            continue
        w, d = item.get("width"), item.get("depth")
        if not w or not d:
            return [], [{"reason": "fixed_furniture_geometry_unavailable"}], preserved
        preserved[furniture_id] += 1
        if item.get("movable") and furniture_id in built_in:
            movable_facilities.append(item)
        else:
            occupied.update(footprint(item["x"], item["y"], w, d))

    placements, missing = [], []
    fixed_floor = occupied.copy()
    # If a facility cannot move, reserve its current footprint and recheck the other destinations.
    while True:
        occupied = fixed_floor.copy()
        placements.clear()
        for item in movable_facilities:
            furniture_id = item["furniture_id"]
            x, y = built_in[furniture_id]
            w, d = item["width"], item["depth"]
            cells = slot(x, y, w, d)
            if not cells:
                fixed_floor.update(footprint(item["x"], item["y"], w, d))
                missing.append({"furniture_id": furniture_id, "quantity": 1, "reason": "preset_position_unavailable"})
                movable_facilities.remove(item)
                break
            occupied.update(cells)
            if (x, y) != (item["x"], item["y"]):
                placements.append({"instance_id": item["instance_id"], "furniture_id": furniture_id, "x": x, "y": y})
        else:
            break

    stock = {row["furniture_id"]: row for row in snapshot["inventory"]}
    layout = _MAIN_LAYOUT if main else _ANNEX_LAYOUTS[preset_name]
    anchors = {row["furniture_id"]: row for row in layout["furniture"]}
    for entry in preset:
        furniture_id = entry.furniture_id
        want = max(0, (entry.main if main else entry.annex) - preserved[furniture_id])
        if not want:
            continue
        row = stock.get(furniture_id, {})
        available = min(want, row.get("available", 0) + reusable[furniture_id])
        if available < want and not existing_only:
            missing.append({"furniture_id": furniture_id, "quantity": want - available, "reason": "inventory_shortage"})
        if not available:
            continue
        w, d = row.get("width"), row.get("depth")
        if not row.get("removable") or not w or not d:
            missing.append({"furniture_id": furniture_id, "quantity": available, "reason": "furniture_unavailable"})
            continue
        anchor = anchors.get(furniture_id, {})
        candidates = []
        for x, y in anchor.get("positions", ()):
            maximum = anchor.get("stack_height", 1)
            kept = next((layer for layer in range(maximum) if (furniture_id, x, y, layer) not in existing), maximum)
            if slot(x, y, w, d):
                candidates.append((x, y, kept, maximum))
        reserved = sum(kept for _, _, kept, _ in candidates)
        remaining = available
        for x, y, kept, maximum in sorted(candidates, key=lambda item: item[2] == 0):
            reserved -= kept
            count = kept if existing_only else min(maximum, max(kept, remaining - reserved))
            cells = slot(x, y, w, d)
            if not cells or count <= 0:
                continue
            occupied.update(cells)
            for layer in range(count):
                placement = {"furniture_id": furniture_id, "x": x, "y": y}
                if layer:
                    placement["layer"] = layer
                placements.append(placement)
            remaining -= count
        if remaining > 0 and not existing_only:
            missing.append({"furniture_id": furniture_id, "quantity": remaining, "reason": "preset_position_unavailable"})
    return placements, missing, preserved


def _open_editor(bridge, room_id, checkpoint):
    deadline = time.monotonic() + 10.0
    last_navigation = None
    opened_here = False
    while time.monotonic() < deadline:
        checkpoint()
        snapshot = bridge.read_island_inventory()
        if snapshot["status"] == "ready":
            if pending_id := snapshot.get("pending_operation_id"):
                receipt = _save_and_verify(bridge, {"status": "pending", "operation_id": pending_id}, checkpoint)
                if receipt["status"] != "applied":
                    return receipt
                continue
            if snapshot["unsaved"]:
                return {"status": "blocked", "reason": "island_editor_state_changed"}
            if snapshot["room_id"] == room_id:
                return snapshot
            if not opened_here:
                return {"status": "blocked", "reason": "island_editor_state_changed"}
            closed = bridge.close_island_editor(room_id=snapshot["room_id"], revision=snapshot["revision"])
            if closed["status"] != "closed":
                return closed
            if problem := wait_for_island_overview(bridge, checkpoint):
                return problem
            opened_here = False
            continue
        navigation = bridge.open_island_editor(room_id)
        if navigation.get("reason") == "save_pending":
            receipt = _save_and_verify(bridge, navigation | {"status": "pending"}, checkpoint)
            if receipt["status"] != "applied":
                return receipt
            continue
        if navigation["status"] != "opening":
            return navigation
        last_navigation = navigation.get("reason")
        if last_navigation == "opening_editor":
            opened_here = True
        # The camera room is updated before the game's editor target finishes switching.
        time.sleep(0.75 if last_navigation == "switching_island" else 0.25)
    return {"status": "blocked", "reason": "island_editor_timeout", "navigation": last_navigation}


def _save_and_verify(bridge, plan, checkpoint):
    if plan["status"] in {"unchanged", "blocked"} or not plan.get("operation_id"):
        return plan
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        checkpoint()
        receipt = bridge.read_island_placement_status(plan["operation_id"])
        if receipt["status"] != "pending":
            return receipt
        time.sleep(0.15)
    return {"status": "unknown", "reason": "placement_unconfirmed", "operation_id": plan["operation_id"]}


def wait_for_island_overview(bridge, checkpoint):
    deadline = time.monotonic() + 8.0
    visible_since = None
    while time.monotonic() < deadline:
        checkpoint()
        if bridge.read_island_shop_page().get("page") == "island":
            now = time.monotonic()
            if visible_since is None:
                visible_since = now
            elif now - visible_since >= 0.55:
                return None
        else:
            visible_since = None
        time.sleep(0.15)
    return {"status": "blocked", "reason": "island_overview_timeout"}


def verify_saved_island(bridge, room_id, receipt, checkpoint):
    """Reopen the applied room, verify the saved layout, then leave the editor."""
    snapshot = _open_editor(bridge, room_id, checkpoint)
    if snapshot["status"] != "ready":
        return snapshot

    actual = {item["instance_id"]: item for item in snapshot["placements"]}
    expected = receipt.get("placed", []) + receipt.get("moved", [])
    expected_stacks = Counter((item["x"], item["y"]) for item in expected
                              if item["furniture_id"] == _STACKABLE_AQUARIUM)
    for item in expected:
        saved = actual.get(item["instance_id"], {})
        if any(saved.get(field) != item[field] for field in ("furniture_id", "x", "y", "z")):
            return {"status": "blocked", "reason": "island_saved_layout_mismatch"}
        if item["furniture_id"] == _STACKABLE_AQUARIUM:
            if saved.get("stack_size") != expected_stacks[item["x"], item["y"]]:
                return {"status": "blocked", "reason": "island_saved_stack_mismatch"}
    if actual.keys() & set(receipt.get("stored", [])):
        return {"status": "blocked", "reason": "island_saved_layout_mismatch"}

    closed = bridge.close_island_editor(room_id=room_id, revision=snapshot["revision"])
    if closed["status"] != "closed":
        return closed
    return wait_for_island_overview(bridge, checkpoint)


def arrange_available_islands(bridge, rooms, preset, report, checkpoint, *, preset_name="non_garbage", existing_only=False):
    for number, room_id in rooms.items():
        snapshot = _open_editor(bridge, room_id, checkpoint)
        if snapshot["status"] != "ready":
            return snapshot
        if not all(snapshot.get(key) for key in ("floor_width", "floor_depth", "cell_width", "cell_depth")):
            return {"status": "blocked", "reason": "island_geometry_unavailable"}
        placements, missing, _ = plan_available_furniture(
            snapshot, preset, main=number == 1, preset_name=preset_name, existing_only=existing_only,
        )
        if any(item["reason"] == "fixed_furniture_geometry_unavailable" for item in missing):
            return {"status": "blocked", "reason": "fixed_furniture_geometry_unavailable"}
        identity = {"room_id": room_id, "revision": snapshot["revision"]}
        if placements or any(item.get("removable") for item in snapshot["placements"]):
            try:
                plan = bridge.arrange_island(**identity, placements=placements)
            except TargetRuntimeError as exc:
                if exc.code not in {"input_result_unknown", "island_layout_failed"}:
                    raise
                return {"status": "unknown", "reason": "placement_unconfirmed"}
            receipt = _save_and_verify(bridge, plan, checkpoint)
        else:
            receipt = {"status": "blocked", "reason": "no_placements_available"}

        if receipt["status"] != "applied":
            if receipt["status"] != "unchanged" and receipt.get("reason") != "no_placements_available":
                return receipt
            closed = bridge.close_island_editor(**identity)
            if closed["status"] != "closed":
                return closed
        missing.extend(dict(item, quantity=1) for item in receipt.get("skipped", []))
        row = {"island": number, "placed": receipt.get("placed", []), "moved": receipt.get("moved", []),
               "stored": receipt.get("stored", []), "missing": missing, "status": receipt["status"]}
        report.append(row)
        if problem := wait_for_island_overview(bridge, checkpoint):
            return problem
        if receipt["status"] == "applied":
            operation_id = receipt.get("operation_id")
            if operation_id is not None:
                row["save_operation_id"] = operation_id
            if problem := verify_saved_island(bridge, room_id, receipt, checkpoint):
                return problem
            row["save_verified"] = True
    return None
