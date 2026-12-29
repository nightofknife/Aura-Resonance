"""Integration replays at the typed bridge boundary. No window, network or OS input."""
import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from packages.aura_core.utils.exceptions import StopTaskException
from plans.resonance_pc.src.services.prison import controls as ui, observation, resources, workflow
from plans.resonance_pc.src.services.prison.catalog import load_catalog
from plans.resonance_pc.src.services.prison.market import MARKET, Market, quotes
from plans.resonance_pc.src.services.prison.observation import Pause, SnapshotReader
from plans.resonance_pc.src.services.prison.workflow import AutoRun

NOW = 1798551805
QUEST = 81001601
UID = "998812345"
MONEY = 11400001


class Center:
    """Simulate UI transitions and actual deltas separately from RPC success."""
    enabled = True

    def __init__(self, **values):
        self.s = {
            "account_id": UID, "realm": "test-world", "generation": 1, "session_generation": 2,
            "panel": ui.MAIN, "arrived": 2, "station_status": -1, "level": 11, "xp": 67,
            "coins": 2400000, "tickets": 7000, "warrants": 6, "balance": 1768000, "auto_top_up": 1,
            "fatigue": 5, "fatigue_max": 896, "clarity": 80, "now": NOW, "train_used": 0,
            "train_limit": 850, "raw_used": 0, "raw_limit": 50, "product_used": 0, "product_limit": 100,
            "power_used": 7900, "power_limit": 17400, "beds": 24, "population": 0, "waiting_count": 0,
            "people": [], "candidates": [], "claimed_levels": list(range(1, 12)), "workshops": [],
            "task_list": [QUEST], "quests": [{"id": QUEST, "state": "claimable"}],
            "rooms": {"87500010": {"level": 10, "finish_at": NOW + 900}}, "raw_rooms": {},
            "prepaid": {}, "stock": {"train": {}, "product": {}, "raw": {}}, **values,
        }
        self.calls = []
        self.reads = []
        self.identity = {"pid": 111, "handle": 12, "viewport_width": 1280, "viewport_height": 720}
        self.behavior = "normal"
        self.on_read = None
        self.ready = {"prison_snapshot": True, "prison_action": True}

    async def run_async(self, method, *args, **kwargs):
        return method(*args, **kwargs)

    def ensure_ready(self):
        return self.ready

    def interaction_target_identity(self):
        return dict(self.identity)

    def read_prison_snapshot(self, section):
        self.reads.append(section)
        if self.on_read:
            self.on_read(self, section)
        return {**deepcopy(self.s), "status": "ready", "section": section,
                "schema": "resonance_pc.prison_snapshot.v1"}

    def execute_prison_action(self, snapshot, command, token, **params):
        assert snapshot["panel"] == self.s["panel"]
        assert len(token) == 32 and token not in {t for _, t, _ in self.calls}
        self.calls.append((command, token, params))
        page = self.s["panel"]
        self.s["now"] += 1
        if command == "claim_task":
            assert page == ui.TASKS and params["quest_id"] == QUEST
            if self.behavior in ("duplicate_request", "panel_changed"):
                return {"status": "blocked", "reason": self.behavior}
            if self.behavior == "cancel":
                raise StopTaskException("停止", success=False)
            if self.behavior != "disconnect_before":
                self.s["quests"] = [{"id": QUEST, "state": "claimed"}]
                self.s["tickets"] += 200
                self.s["xp"] += 10
            if self.behavior.startswith("disconnect"):
                raise ConnectionError(UID)
        else:
            if command == "open_overview" and self.s["balance"] < 1600000 and self.s["auto_top_up"]:
                amount = min(self.s["coins"], 2000000 - self.s["balance"])
                assert params["quantity"] == amount
                self.s["balance"] += amount
                self.s["coins"] -= amount
            if command == "top_up":
                self.s["confirm_token"] = token
            if command == "confirm_top_up":
                assert params["confirm_token"] == self.s.pop("confirm_token")
                self.s["coins"] -= params["quantity"]
                self.s["balance"] += params["quantity"]
            self.s["panel"] = {
                (ui.MAIN, "open_profile"): ui.PROFILE,
                (ui.PROFILE, "open_overview"): ui.OVERVIEW if self.s["balance"] else resources.MARGIN,
                (ui.OVERVIEW, "open_tasks"): ui.TASKS,
                (ui.TASKS, "back"): ui.OVERVIEW,
                (ui.OVERVIEW, "back"): ui.MAIN,
                (resources.MARGIN, "top_up"): "UI/Common/Prompt/Prompt",
                ("UI/Common/Prompt/Prompt", "confirm_top_up"): resources.MARGIN,
                (resources.MARGIN, "leave_contract"): ui.OVERVIEW,
            }[page, command]
        return {"status": "sent", "request_id": token}

    @property
    def commands(self):
        return [cmd for cmd, _, _ in self.calls]


@pytest.fixture(autouse=True)
def immediate(monkeypatch):
    async def skip(_):
        return None
    monkeypatch.setattr(observation, "client_version", lambda pid: load_catalog()["version"])
    monkeypatch.setattr(asyncio, "sleep", skip)


@pytest.fixture
def store(tmp_path):
    return PersistentDataService(tmp_path)


def visit(game, store, *ops, limit=8, trial=None):
    run = AutoRun(game, store, None, trial=trial)
    run.capabilities = set(ops or ("claim_task",))
    run.max_actions = limit
    return asyncio.run(run.run())


def state(store):
    return json.loads(next((store.root / "prison").glob("*/state.json")).read_text(encoding="utf8"))


def test_task_replans_and_returns_to_main_across_runs(store):
    game = Center()
    first = visit(game, store)
    assert first["success"] and first["returned_to_start"] and first["page_after"] == "main"
    assert (first["level"], first["xp"], first["xp_delta"], first["tickets_delta"]) == (11, 77, 10, 200)
    assert first["next_check_at"] == NOW + 900
    second = visit(game, store)
    assert game.commands.count("claim_task") == 1
    assert second["confirmed"] == second["xp_delta"] == 0
    assert second["cumulative"]["xp_delta"] == 10 and second["continue_workflow"]
    saved = state(store)
    assert saved["pending_action"] is None and saved["last_run"]["returned_to_start"]
    for key in (UID, "test-world"):
        assert key not in json.dumps(saved) and key not in json.dumps(first)


@pytest.mark.parametrize("failure", ["disabled", "no_handler", "new_version", "unknown_id", "missing_stock",
                                    "unknown_level", "new_process", "new_account", "new_session", "unstable"])
def test_never_sends_on_ambiguous_snapshot_or_switched_player(store, monkeypatch, failure):
    game = Center()
    if failure == "disabled":
        game.enabled = False
    elif failure == "no_handler":
        game.ready.pop("prison_action")
    elif failure == "new_version":
        monkeypatch.setattr(observation, "client_version", lambda pid: "1.8.999")
    elif failure == "unknown_id":
        game.s["account_id"] = "0"
    elif failure == "missing_stock":
        game.s["stock"].pop("train")
    elif failure == "unknown_level":
        game.s["level"] = 61
    else:
        def update(b, section):
            if section == "production":
                target = b.identity if failure == "new_process" else b.s
                key = {"new_process": "pid", "new_account": "account_id",
                       "new_session": "session_generation", "unstable": "coins"}[failure]
                target[key] = int(target[key]) + 1
        game.on_read = update
    result = visit(game, store)
    assert not game.commands and result["status"] == "blocked" and not result["continue_workflow"]
    assert not result["returned_to_start"]


def test_retry_a_transient_missing_projection_without_repeating_write(store):
    game = Center()
    def once(b, section):
        if section == "production":
            b.on_read = None
            error = RuntimeError()
            error.code = "prison_snapshot_unavailable"
            raise error
    game.on_read = once
    assert visit(game, store)["confirmed"] == 1
    assert game.commands.count("claim_task") == 1 and game.reads.count("production") >= 2


@pytest.mark.parametrize("fault", ["disconnect_before", "disconnect_after", "duplicate_request", "panel_changed"])
def test_pending_recovers_only_on_player_and_business_evidence(store, fault):
    game = Center()
    game.behavior = fault
    first = visit(game, store)
    assert not first["success"] and not first["returned_to_start"] and not first["continue_workflow"]
    assert UID not in json.dumps(first)
    rejected = fault == "panel_changed"
    if rejected:
        assert first["pending_action"] is None
    else:
        assert set(first["pending_action"]) == {"operation", "state", "reason"}
        assert state(store)["pending_action"]["action"]["quest_id"] == QUEST
    game.behavior = "normal"
    game.s["now"] += 2
    second = visit(game, store)
    assert game.commands.count("claim_task") == 1 + int(rejected)
    if fault in {"disconnect_after", "panel_changed"}:
        assert second["cumulative"]["xp_delta"] == 10 and second["pending_action"] is None
        assert second["continue_workflow"]
    else:
        assert not second["success"] and second["pending_action"]["operation"] == "claim_task"


def test_cancellation_never_retries_the_unconfirmed_write(store):
    game = Center()
    game.behavior = "cancel"
    with pytest.raises(StopTaskException):
        visit(game, store)
    assert state(store)["last_run"]["status"] == "cancelled"
    assert not visit(game, store)["success"]
    assert game.commands.count("claim_task") == 1


def test_automatic_margin_is_reserved_before_open_and_not_booked_as_expense(store):
    game = Center(balance=1500000, quests=[])
    assert not visit(game, store)["success"] and game.commands == []
    assert not visit(game, store, "top_up", limit=0)["success"] and game.commands == []
    result = visit(game, store, "top_up")
    assert result["success"] and result["confirmed"] == 1
    assert result["wallet_delta"] == -500000 and result["realized_net"] == result["funds_delta"] == 0
    assert game.commands.count("open_overview") == 1 and "top_up" not in game.commands
    assert game.s["balance"] == 2000000


def test_manual_zero_balance_uses_verified_full_amount_only(store):
    game = Center(balance=0, auto_top_up=0, margin_max=2000000, quests=[])
    result = visit(game, store, "top_up")
    assert result["success"] and game.commands.count("confirm_top_up") == 1
    assert result["wallet_delta"] == -2000000 and result["realized_net"] == 0
    assert game.s["coins"] == 400000


def test_no_funding_or_non_coin_price_no_writes(store):
    game = Center(balance=0, coins=10, auto_top_up=0, quests=[])
    assert not visit(game, store, "top_up")["success"] and not game.commands
    for price in ([{"id": 11400011, "num": 1}], [{"id": MONEY, "num": 99999}], []):
        with pytest.raises(Pause):
            ui.check_price(price, {"coins": 55000})


def test_guard_does_not_guess_when_shape_or_screen_changes():
    game = Center()
    game.identity.update(viewport_width=1024, viewport_height=768)
    reader = SnapshotReader(game)
    asyncio.run(reader.bind())
    control = ui.Controls(reader)
    with pytest.raises(Pause, match="比例"):
        asyncio.run(control.click(ui.MAIN, 12, 20))
    with pytest.raises(Pause, match="页面"):
        asyncio.run(control.click(ui.TASKS, 12, 20))
    assert not game.commands


def market_panel():
    return dict(panel=MARKET, trade_active=True, trade_station=83000017, city_id=83000017,
                city="云岫桥基地", trade_money=1000000, coins=1000000, trade_cart=[], trade_activity_tax=0,
                market_tax=0.07, market_side="sell", now=NOW, train_limit=800,
                market=[dict(goods_id=82900165, quantity=156, id=88000001, unit_price=597, avg_price=109,
                             active=True, banned=False, is_local=False)],
                offers=[dict(goods_id=82900248, id=88000002, unit_price=655)])


def test_market_does_not_execute_a_forecast_or_doubtful_bid():
    row = market_panel()
    live = quotes(row)
    optimistic = quotes(row, include_unstocked=True)
    assert len(live) == 1 and live[0]["sell_tax_bps"] == 700 and len(optimistic) == 2
    assert optimistic[1]["projection"] and optimistic[1]["tax_basis"] == 0
    for extra in (dict(trade_money=0), dict(trade_station=1), dict(trade_activity_tax=0.01),
                  dict(market_tax=-0.01), dict(trade_cart=[{"id": 1}]), dict(trade_active=False)):
        assert not quotes(dict(row, **extra), include_unstocked=True)


def test_clear_only_the_current_unchanged_automatic_cart():
    row = market_panel()
    events = []

    async def panel():
        return row

    async def navigate(screen, cmd, **params):
        events.append((cmd, params["selection"]))
        row["trade_cart"] = []

    async def wait(page, test):
        assert page == MARKET and test(row)
        return row

    market = Market(SimpleNamespace(panel=panel, navigate=navigate, wait=wait))
    selected = dict(side="sell", station_id=row["city_id"], listing_id=88000001, quantity=22, selection="a"*32)
    row["trade_cart"] = [{"id": selected["listing_id"], "quantity": 23}]
    with pytest.raises(Pause, match="现场"):
        asyncio.run(market.clear_selection(selected))
    assert not events
    row["trade_cart"][0]["quantity"] = 22
    asyncio.run(market.clear_selection(selected))
    assert events == [("clear_selection", "a"*32)] and row["trade_cart"] == []


@pytest.mark.parametrize("first", [dict(contracted=False), dict(reason="center_unavailable"),
                                    dict(tutorial=True), dict(panel="UI/Prison/Contract/PrisonContract")])
def test_first_contract_is_not_signed_by_a_cold_task(store, first):
    game = Center(**first)
    result = visit(game, store)
    assert "合同" in result["reason"] and not game.commands and not result["continue_workflow"]


def test_prior_bids_are_not_deemed_current_and_resume_interval_is_only_a_hint():
    from plans.resonance_pc.src.services.prison.history import PlanningHistory

    bids = quotes(market_panel())
    history = PlanningHistory({}, "1.7.975", NOW)
    prior = history.export({("云岫桥基地", "sell"): bids}, NOW)
    for when in (NOW + 2, NOW + 15, NOW + 40):
        h = PlanningHistory(prior, "1.7.975", when)
        assert h.visits == [NOW] and not h.planning_times(when)
        market = Market(None)
        market.restore(h, "云岫桥基地")
        assert not market.current(when)
        market.restore(h, "修格里城")
        assert market.current(when) == bids
        assert not market.current(NOW + 180)
    assert not PlanningHistory(prior, "1.8.0", NOW + 1).last
    assert not PlanningHistory(prior, "1.7.975", NOW - 1).last
    prior["visits"] = [NOW - 2*7200, NOW - 7200, NOW]
    hint = PlanningHistory(prior, "1.7.975", NOW)
    assert hint.planning_times(NOW) == {"estimated_visit_at": NOW + 7200, "estimated_interval": 7200}
    assert "next_visit_at" not in hint.planning_times(NOW)


def test_failure_capture_also_stays_off_system_input_path(monkeypatch):
    from plans.resonance_pc.src.services.bridge_target_runtime_service import (
        ResonancePcTargetRuntimeService, TargetRuntimeError, TargetRuntimeService,
    )

    monkeypatch.setattr(TargetRuntimeService, "_capture_failure_png", lambda *args: pytest.fail("system capture"))
    runtime = object.__new__(ResonancePcTargetRuntimeService)
    runtime.bridge = SimpleNamespace(_mode="system")
    with pytest.raises(TargetRuntimeError, match="bridge capture"):
        runtime._capture_failure_png({"plan": "resonance_pc", "task": "auto_prison_management_pc"})


def test_research_links_method_specific_unlock_to_store_item():
    from plans.resonance_pc.src.services.prison.research import offers
    from plans.resonance_pc.src.services.prison.recovery import recover_receipt

    cat = load_catalog()
    formula = cat["train"]["85400116"]
    listing = dict(item_id=11400292, commodity_id=40200783, remain=1)
    s = dict(level=12, level_cap=60, now=NOW, account_key="test-character", version=cat["version"], xp=100,
             coins=250000, tickets=2000, orders=[dict(goods_id=formula["goods_id"], state="insufficient")],
             research_level=5, train_level=1, train_core=formula["core"], formulas=[], stock={"train": {}})
    good = offers(s, s, [listing])
    assert good["locked_train_recipes"] == [85400116] and good["exchangeable_recipes"] == []
    for row in ([listing]*2, [dict(listing, remain=0)], [dict(listing, item_id=11400353)]):
        assert not offers(s, s, row)["locked_train_recipes"]
    assert not offers(dict(s, research_level=4), s, [listing])["locked_train_recipes"]
    move = dict(operation="unlock_recipe", recipe_id=formula["recipe_id"], item_id=11400292,
                cost={"coins": 180000, "tickets": 1800})
    pending = {"action": move, "before": s, "state": "possibly_sent"}
    after = dict(s, now=NOW + 1, coins=70000, tickets=200, formulas=[11400292])
    assert recover_receipt(pending, after)
    assert not recover_receipt(pending, dict(after, formulas=[11400353]))


def test_basic_train_formula_requires_no_blueprint(store):
    game = Center(quests=[])
    visit(game, store)
    assert 85400127 in state(store)["observed"]["train_recipes"]


def test_wait_before_day_reset_preserves_ledger_and_resumes_safely(store):
    reset = ((NOW + 10800) // 86400 + 1) * 86400 - 10800
    game = Center(now=reset - 12)
    r = visit(game, store)
    assert r["success"] and r["returned_to_start"] and not game.commands
    assert r["next_check_at"] == state(store)["next_check_at"] == reset + 10
    assert workflow._next_cutover(reset - 300, {"operation": "travel", "duration_seconds": 185}) == reset + 10
    game.s["now"] = reset + 12
    assert visit(game, store)["confirmed"] == 1
    assert game.commands.count("claim_task") == 1


def test_resume_from_single_incident_overlay_disposes_only_after_fresh_preview(store):
    from plans.resonance_pc.src.services.prison.incidents import EVENT

    class IncidentCenter(Center):
        def execute_prison_action(self, snapshot, command, token, **params):
            page = self.s["panel"]
            if page not in (EVENT, ui.WORKSHOP) and command != "workshop":
                return super().execute_prison_action(snapshot, command, token, **params)
            assert page == snapshot["panel"]
            self.calls.append((command, token, params))
            self.s["now"] += 1
            if command in ("view_incident", "resolve_event"):
                assert params == {"event_id": 37, "workshop": 1, "row": 1, "column": 1,
                                  "single_event": True, "uid": "solo"}
            if command == "resolve_event":
                self.s["workshops"][0]["slots"][0].update(event=False, state="running")
            self.s["panel"] = {
                (ui.OVERVIEW, "workshop"): ui.WORKSHOP, (ui.WORKSHOP, "back"): ui.OVERVIEW,
                (ui.WORKSHOP, "view_incident"): EVENT, (EVENT, "resolve_event"): ui.WORKSHOP,
                (EVENT, "close_incident"): ui.WORKSHOP,
            }[page, command]
            return {"status": "sent", "request_id": token}

    slot = {"row": 1, "column": 1, "uid": "solo", "recipe_id": 84900040, "state": "event", "event": True,
            "event_id": 37, "single_event": True, "count": 2, "start_ts": NOW - 6000, "finish_at": NOW + 1200}
    person = {"uid": "solo", "personality": 12601139, "health": 100, "state": "working",
              "id": 86700041, "leave_at": NOW + 86400}
    game = IncidentCenter(panel=EVENT, event_id=37, event_position=1, event_workshop=1, workshop=1,
                          workshops=[{"index": 1, "slots": [slot]}], population=1, people=[person])
    initial = visit(game, store, "resolve_event")
    assert initial["success"] and initial["confirmed"] == 1 and initial["cumulative"]["funds_delta"] == 0
    assert game.commands[:5] == ["close_incident", "back", "workshop", "view_incident", "resolve_event"]
    assert visit(game, store, "resolve_event")["confirmed"] == 0
    assert game.commands.count("resolve_event") == 1 and state(store)["pending_action"] is None


@pytest.mark.parametrize("interrupted", [False, True])
def test_two_maturities_then_cross_warehouse_order_at_most_once(store, interrupted):
    """Cumulative profit must survive a disconnect after the 180-piece debit."""
    gid = "82900165"

    class OrderCenter(Center):
        def execute_prison_action(self, snapshot, command, token, **params):
            s = self.s
            page = s["panel"]
            if page not in (ui.WORKSHOP, ui.ORDER) and command not in ("room", "workshop"):
                return super().execute_prison_action(snapshot, command, token, **params)
            assert snapshot["panel"] == page and token not in {t for _, t, _ in self.calls}
            self.calls.append((command, token, params))
            s["now"] += 1
            if command == "room":
                assert params["room_id"] == 87500007
                s.update(panel=ui.ORDER, order_tab=0)
            elif command == "order_list":
                s.update(order_tab=1)
            elif command == "leave_orders":
                if s["order_tab"]:
                    s["order_tab"] = 0
                else:
                    s["panel"] = ui.OVERVIEW
            elif command == "workshop":
                s.update(panel=ui.WORKSHOP, workshop=1)
            elif command == "back":
                s["panel"] = ui.OVERVIEW
            elif command == "collect_products":
                slot, = [r for r in s["workshops"][0]["slots"] if r["state"] == "ready"]
                n = slot.pop("collectable")
                assert params == {"workshop": 1, "outputs": {gid: n}} and page == ui.WORKSHOP
                slot["state"] = "idle"
                s["product_used"] += n
                s["stock"]["product"][gid] = s["product_used"]
                order = s["orders"][-1]
                order["owned"] += n
                if order["owned"] >= 180:
                    order["state"] = "deliverable"
            elif command in ("order_select", "deliver"):
                assert page == ui.ORDER and s["order_tab"] == 1
                assert params["order_id"] == 86900097 and params["server_index"] == "2"
                assert params["refresh_ts"] == NOW - 500 and params["quantity"] == 180
                if command == "order_select":
                    s["order_index"] = params["index"]
                else:
                    assert s["order_index"] == 2 and s["stock"]["product"][gid] == 24
                    s["stock"] = {"train": {}, "raw": {}, "product": {}}
                    s["orders"].pop()
                    s.update(coins=s["coins"] + 121257, tickets=s["tickets"] + 900, xp=s["xp"] + 18,
                             product_used=0, train_used=0, order_index=1)
                    if interrupted:
                        raise ConnectionError("after delivery")
            else:
                raise AssertionError(command)
            return {"status": "sent", "request_id": token}

    card = {"id": 86900097, "index": 2, "server_index": "2", "refresh_ts": NOW - 500,
            "terms": {"coins": 121257, "xp": 18, "tickets": 900}, "uid": f"2/{NOW - 500}", "owned": 156, "state": "insufficient", "required": 180, "goods_id": int(gid)}
    other = {"id": 86900062, "index": 1, "server_index": "1", "refresh_ts": NOW - 600,
             "uid": f"1/{NOW - 600}", "owned": 0, "state": "insufficient", "required": 120, "goods_id": 82900251}
    slots = [{"row": i, "column": 1, "uid": str(i), "state": "running", "recipe_id": 84900040,
              "count": 2 * i, "finish_at": NOW + 200 * i} for i in (1, 2)]
    game = OrderCenter(level=12, xp=57, claimed_levels=list(range(1, 13)), quests=[], city_id=83000017,
                       city="云岫桥基地", at_base=True, orders=[other, card], order_index=1, train_used=156,
                       stock={"train": {gid: 156}, "raw": {}, "product": {}}, workshops=[{"index": 1, "slots": slots}])
    assert visit(game, store, "collect_products", "deliver", limit=0)["success"]
    doc = state(store)
    # The fixture starts after a prior paid train run and two scheduled jobs.
    doc["lots"][0].update(known_cost=15600, cost=15600)
    for row in slots:
        i = row["row"]
        doc["batches"][f"workshop:1:{i}:1"] = {"kind": "work", "source": f"fixture{i}", "inputs": [],
            "finish_at": row["finish_at"], "cost": 800 * i, "known_cost": 800 * i, "expected_outputs": {gid: 8 * i}}
    store.set(f"prison/{doc['account_key']}/state.json", None, doc)
    for i, slot in enumerate(slots, 1):
        game.s["now"] = slot["finish_at"]
        slot.update(state="ready", collectable=i * 8, exact=False)
        result = visit(game, store, "collect_products", "deliver")
        if i == 1:
            assert result["success"] and result["confirmed"] == 1 and "deliver" not in game.commands
    if interrupted:
        assert not result["success"] and state(store)["pending_action"]["operation"] == "deliver"
        result = visit(game, store, "collect_products", "deliver")
    assert result["success"] and result["returned_to_start"] and not result["pending_action"]
    assert game.commands.count("collect_products") == 2 and game.commands.count("deliver") == 1
    assert result["cumulative"]["realized_net"] == 121257 - 18000 and game.s["xp"] == 75
    assert state(store)["lots"] == [] and not state(store)["batches"]


@pytest.mark.parametrize("field", ["coins", "xp", "tickets", "tail", "deadline"])
def test_order_preview_rejects_drifted_terms_before_selecting_any_slot(field):
    weekly = field in ("tail", "deadline")
    cfg = load_catalog()
    oid = 86900006 if weekly else 86900097
    key = "weekly" if weekly else "orders"
    spec = cfg[key][str(oid)]
    terms = {k: spec[k] for k in ("coins", "xp", "tickets")}
    card = {"index": 2, "id": oid, "terms": terms, "server_index": "2", "refresh_ts": 100, "uid": "2/100"}
    op = {"index": 2, "order_id": oid, "operation": "weekly_accept" if weekly else "deliver"}
    if weekly:
        card["tail"] = deepcopy(spec["tail"])
        op.update(reserved_quantity=spec["total"], deadline=NOW + 900)
    else:
        op.update(uid="2/100", quantity=180, goods_id=82900165)
    screen = {"panel": ui.ORDER, key: [card], "weekly_deadline": NOW + 900, "order_index": 2, "weekly_index": 2}

    async def orders(weekly=False):
        return screen

    c = ui.Controls(SimpleNamespace(bridge=None))
    c.orders = orders
    result = asyncio.run(c.select_order(op))
    assert result["terms"] == terms
    if field == "tail":
        card["tail"]["coins"] -= 1
    elif field == "deadline":
        screen["weekly_deadline"] += 604800
    else:
        terms[field] -= 1
    with pytest.raises(Pause):
        asyncio.run(c.select_order(op))
