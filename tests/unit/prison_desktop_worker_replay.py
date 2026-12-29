"""Spawn a real plan engine with an in-memory prison bridge client, never a game."""
import asyncio
from importlib import import_module
import json
import os
from pathlib import Path
import sys

from packages.aura_game import SubprocessGameRunner


class PrisonScreens:
    process_created = 123
    host_instance = "offline"

    def __init__(self, controls, claimed, scenario):
        self.controls = controls
        self.page = controls.MAIN
        self.claimed = claimed
        self.scenario = scenario
        self.requests = []

    def click(self, x, y):
        ui = self.controls
        self.requests.append("click")
        self.page = {
            (ui.MAIN, 152, 657): ui.PROFILE,
            (ui.PROFILE, 612, 613): ui.OVERVIEW,
            (ui.PROFILE, 825, 316): ui.MAIN,
        }[self.page, x, y]

    def request(self, operation, args, **options):
        ui = self.controls
        assert options["viewport"]["width"] == 1280
        if operation == "prison_snapshot":
            self.requests.append(args["section"])
            result = {
                "status": "ready", "schema": "resonance_pc.prison_snapshot.v1", "section": args["section"],
                "account_id": "10101", "realm": "offline", "generation": 1, "panel": self.page,
                "arrived": 2, "station_status": -1, "level": 11, "xp": 65 if self.claimed else 55,
                "coins": 50000, "tickets": 7200 if self.claimed else 7000, "warrants": 109, "balance": 1768000,
                "fatigue": 0, "fatigue_max": 896, "clarity": 294, "now": 1798551805 + int(self.claimed),
                "train_used": 0, "train_limit": 858, "raw_used": 0, "raw_limit": 50,
                "product_used": 0, "product_limit": 50, "power_used": 7950, "power_limit": 17400,
                "beds": 24, "population": 0, "waiting_count": 0, "people": [], "candidates": [],
                "claimed_levels": list(range(1, 12)), "workshops": [], "task_list": [81001581],
                "quests": [{"id": 81001581, "state": "claimed" if self.claimed else "claimable"}],
                "rooms": {"87500010": {"level": 10, "finish_at": 1798552705}},
                "raw_rooms": {}, "prepaid": {}, "stock": {"train": {}, "product": {}, "raw": {}},
            }
        else:
            assert operation == "prison_action" and args["panel"] == self.page
            command = args["command"]
            self.requests.append(command)
            if command == "claim_task":
                assert not self.claimed and self.page == ui.TASKS and args["quest_id"] == 81001581
                self.claimed = True
                if self.scenario == "lost_receipt":
                    raise TimeoutError("Offline server accepted the claim but the reply was lost")
            else:
                self.page = {
                    (ui.MAIN, "open_profile"): ui.PROFILE,
                    (ui.PROFILE, "open_overview"): ui.OVERVIEW,
                    (ui.PROFILE, "close_profile"): ui.MAIN,
                    (ui.OVERVIEW, "open_tasks"): ui.TASKS,
                    (ui.TASKS, "back"): ui.OVERVIEW,
                    (ui.OVERVIEW, "back"): ui.MAIN,
                }[self.page, command]
            result = {"schema": "resonance_pc.prison_action.v1", "status": "sent",
                      "request_id": args["request_id"]}
        return {"result": {"prison": result}}


def _worker(home, record, task_ref, cid, inputs, claimed, scenario):
    # Only the staged package may supply the action, bridge service and planner.
    stage = Path(os.environ["AURA_BASE_PATH"])
    sys.path.insert(0, str(stage))
    from packages.aura_core.api import ACTION_REGISTRY, ActionDefinition
    from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
    from packages.aura_core.context.persistence.store_service import StateStoreService
    from packages.aura_core.observability.events import EventBus
    from packages.aura_core.packaging.manifest import ManifestParser
    from packages.aura_core.scheduler.orchestrator import Orchestrator
    from plans.resonance_pc.src.services.prison import controls, observation

    plan = stage / "plans/resonance_pc"
    manifest = ManifestParser.parse(plan / "manifest.yaml")
    entry = next(row for row in manifest.exports.actions if row.name == "resonance_pc.auto_prison_management")
    service = next(row for row in manifest.exports.services if row.name == "resonance_pc_input_bridge")
    action = getattr(import_module(entry.module), entry.function_name)
    cls = getattr(import_module(service.module), service.class_name)
    meta = action._aura_action_meta
    ACTION_REGISTRY.register(ActionDefinition(func=action, name=entry.name, public=entry.public, read_only=entry.read_only,
        plugin=manifest, is_async=meta["is_async"], service_deps=meta["services"]))
    bridge = cls(config={"resonance_pc.input.mode": "system"})
    # The production service validates the request IDs, mode and snapshot schema.
    # Replace OS discovery, the native pipe, and pointer gestures at their boundary.
    client = PrisonScreens(controls, claimed, scenario)
    bridge._client, bridge._ready, bridge.click = client, lambda: None, client.click
    bridge._identity = (101, 202, 0, 0)
    bridge._session_generation = 1
    bridge._viewport = {"width": 1280, "height": 720, "generation": 1}
    bridge._capabilities = {"prison_snapshot": True, "prison_action": scenario != "old_bridge"}
    observation.client_version = lambda pid: observation.load_catalog()["version"]
    events = []

    async def replay():
        async def collect(event):
            events.append(event.to_dict())

        bus = EventBus()
        await bus.subscribe("task.resonance_pc_auto_prison_management_progress", collect)
        gate = asyncio.Event()
        gate.set()
        store = StateStoreService({})
        await store.initialize()
        services = {"event_bus": bus, "core/event_bus": bus, "state_store": store, "config": {},
                    "core/persistent_data": PersistentDataService(home), service.name: bridge}
        engine = Orchestrator(str(stage), "resonance_pc", gate, loaded_package=manifest, runtime_services=services)
        _, filename, task = task_ref.split(":")
        return await engine.execute_task(task_file_path=f"tasks/{filename}", task_key=task, cid=cid, inputs=inputs)

    result = asyncio.run(replay())
    for name in (entry.module, service.module, "plans.resonance_pc.src.services.prison.workflow",
                 "plans.resonance_pc.src.services.prison.ledger", "plans.resonance_pc.src.services.prison.planner"):
        assert Path(sys.modules[name].__file__).resolve().is_relative_to(plan)
    record.write_text(json.dumps({"events": events, "result": result, "requests": client.requests,
                                  "mode": bridge._mode}, ensure_ascii=False), encoding="utf-8")


class StagedPrisonRunner(SubprocessGameRunner):
    """Keep the desktop worker's spawn environment while isolating target discovery."""

    def __init__(self, stage, home, *, scenario="normal"):
        super().__init__(startup_timeout_sec=1, env_overrides={"AURA_BASE_PATH": str(stage),
                                                               "AURA_LOG_ROOT": str(home / "logs")})
        self.home, self.records, self.scenario = home, [], scenario
        self.home.mkdir(parents=True, exist_ok=True)

    def run_task(self, *, game_name, task_ref, inputs, wait, timeout_sec):
        assert game_name == "resonance_pc" and inputs == {} and not wait
        cid = f"prison-replay-{len(self.records)}"
        path = self.home / f"{cid}.json"
        process = self._ctx.Process(target=_worker, args=(self.home, path, task_ref, cid, inputs,
                                                        bool(self.records), self.scenario))
        self._start_process_with_env(process)
        process.join(45)
        if process.is_alive():
            process.terminate()
            process.join(10)
        assert process.exitcode == 0
        self.records.append(json.loads(path.read_text(encoding="utf-8")))
        self.events = self.records[-1]["events"][:]
        return {"status": "queued", "cid": cid}

    def poll_events(self, **_):
        events, self.events = self.events, []
        return events

    def get_run_for_poll(self, cid):
        final = self.records[-1]["result"]
        return {"cid": cid, "status": final["status"].lower(), "final_result": final}

    def target_status(self, **_):
        return {}

    def list_runs(self, **_):
        return []

    def close_task_input(self, cid):
        return True
