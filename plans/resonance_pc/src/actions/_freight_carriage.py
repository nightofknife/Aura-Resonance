"""Planning inventory for the current freight run. Only confirmed swaps move stock."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from packages.resonance_shared.carriage_capacities import CARRIAGE_CAPACITIES
from packages.resonance_shared.carriage_parameters import CARRIAGE_TYPES, normalize_carriage_pool

from ._freight_action_journal import FreightJournalError
from ._train_carriage_catalog import CARRIAGE_NAMES, PROTECTED_HEAD_CARRIAGE_COUNT


COUNT_TASK = "tasks:read_train_carriage_counts_pc.yaml:read_train_carriage_counts_pc"
SWAP_TASK = "tasks:replace_train_carriage_pc.yaml:replace_train_carriage_pc"
_PREFLIGHT_CODES = {
    "formation_preflight_mounted", "formation_preflight_train_limit",
    "formation_preflight_garage_limit", "formation_preflight_stock",
    "formation_preflight_no_free_slot",
}


class CarriageUnavailable(RuntimeError):
    """The child refused this request before entering the formation editor."""


class CarriageReturnUnconfirmed(RuntimeError):
    """The confirmed swap is already booked. Only navigation needs repair."""


class _PreflightRefusal(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _business_code(error):
    details = getattr(error, "task_error", None) or getattr(error, "details", None)
    while isinstance(details, Mapping):
        code = details.get("code")
        if code in _PREFLIGHT_CODES or code == "formation_saved_return_unconfirmed":
            return code
        details = details.get("cause")
    return None


def _formation_id(counts):
    return ".".join(map(str, counts))


def _validate_mounted_counts(counts):
    if (not isinstance(counts, Mapping) or set(counts) != set(CARRIAGE_NAMES)
            or any(type(n) is not int or n < 0 for n in counts.values())
            or counts["车长室"] != 1):
        raise ValueError("开局列车编组不完整")


def _validate_train_capacity(capacity, total):
    if type(capacity) is not int or capacity < total:
        raise ValueError("开局盘点返回的列车节数上限无效")


def validate_carriage_snapshot(result):
    """Extract both rosters and the physical limits from a confirmed count receipt."""
    if (not isinstance(result, Mapping) or result.get("success") is not True
            or result.get("page_state") != "city_main"
            or type(result.get("total_carriages")) is not int):
        raise RuntimeError("列车盘点未确认编组和回站")
    total = result["total_carriages"]
    if total < 1:
        raise ValueError("开局盘点返回的列车总节数无效")
    counts = result.get("carriage_counts")
    _validate_mounted_counts(counts)
    if sum(counts.values()) != total:
        raise ValueError("开局盘点的车型数量与列车总节数不符")
    if "protected_carriage_counts" in result:
        protected = result["protected_carriage_counts"]
        if (not isinstance(protected, Mapping) or protected.get("车长室") != 1
                or any(name not in counts or type(count) is not int or not 0 <= count <= counts[name]
                       for name, count in protected.items())
                or sum(protected.values()) not in (min(total, 3), min(total, PROTECTED_HEAD_CARRIAGE_COUNT))):
            raise ValueError("开局盘点返回的固定车厢数量无效")
    train_capacity = result.get("train_capacity")
    _validate_train_capacity(train_capacity, total)
    garage = result.get("garage_counts")
    used, capacity = result.get("garage_used"), result.get("garage_capacity")
    if (not isinstance(garage, Mapping) or set(garage) != set(CARRIAGE_NAMES)
            or any(type(n) is not int or n < 0 for n in garage.values())
            or type(used) is not int or type(capacity) is not int or capacity <= 0
            or not 0 <= used <= capacity or sum(garage.values()) != used):
        raise ValueError("开局车库盘点不完整，或车型数量与车库占用不一致")
    return dict(counts), dict(garage), train_capacity, capacity - used


def _capacity(counts):
    cargo = seats = 0
    for name, count in zip(CARRIAGE_NAMES, counts):
        space, places = CARRIAGE_CAPACITIES[name]
        cargo += count * space
        seats += count * places
    return cargo, seats


def _swap_batch(journal, segment, visit, before_id, action):
    latest = journal.latest_action(segment, visit, prefix="swap/")
    if latest is None:
        return 0
    previous_action, batch, confirmed = latest
    if previous_action == action:
        return batch
    key = (journal.run_id, segment, visit, previous_action, batch)
    if not confirmed:
        raise FreightJournalError("freight_action_result_unknown", key)
    if previous_action.rsplit("/", 1)[-1] != before_id:
        raise FreightJournalError("freight_swap_state_conflict", key)
    return batch + 1


@dataclass(frozen=True)
class _FormationLimits:
    minimum: int
    maximum: int
    rejected: frozenset

    def cost(self, start, target):
        if start == target:
            return 0
        if self.minimum == self.maximum:
            return None
        if not self.rejected:
            unloading = sum(have > want for have, want in zip(start, target))
            installing = sum(have < want for have, want in zip(start, target))
            if not unloading or not installing or max(unloading, installing) == 1:
                return max(unloading, installing)
        edits = self.edits(start, target)
        return None if edits is None else len(edits)

    def edits(self, start, target):
        """Pair whole type deltas where possible, respecting intermediate length."""
        if start == target:
            return []
        if not self.minimum <= sum(target) <= self.maximum or self.minimum == self.maximum:
            return None
        current = start
        result = []
        while current != target:
            unload = [(i, n - goal) for i, (n, goal) in enumerate(zip(current, target)) if n > goal]
            install = [(i, goal - n) for i, (n, goal) in enumerate(zip(current, target)) if n < goal]
            length = sum(current)
            best = None
            # A one-sided batch can free space for a subsequent different type.
            for left, available in [*unload, (None, 0)]:
                for right, needed in [*install, (None, 0)]:
                    take = min(available, needed + length - self.minimum)
                    put = min(needed, available + self.maximum - length)
                    if not (take or put):
                        continue
                    next_counts = list(current)
                    if take:
                        next_counts[left] -= take
                    if put:
                        next_counts[right] += put
                    next_counts = tuple(next_counts)
                    if (current, next_counts) in self.rejected:
                        continue
                    finished = int(take > 0 and take == available) + int(put > 0 and put == needed)
                    priority = (finished, take + put)
                    if best is None or priority > best[0]:
                        left_name = CARRIAGE_NAMES[left if take else right]
                        right_name = CARRIAGE_NAMES[right if put else left]
                        request = dict(unload_type=left_name, unload_count=take,
                                       install_type=right_name, install_count=put)
                        best = priority, request, next_counts
            if best is None:
                return None
            _, request, current = best
            result.append((request, current))
        return result


class _TransitionRow(Mapping):
    """Avoid a square graph allocation when only a few formations get expanded."""

    def __init__(self, source, formations, limits):
        self.source = source
        self.formations = formations
        self.limits = limits

    def __getitem__(self, key):
        target = self.formations[key]
        cost = self.limits.cost(self.source, target)
        if cost is None:
            raise KeyError(key)
        return cost

    def __iter__(self):
        if not self.limits.rejected and self.limits.minimum != self.limits.maximum:
            return iter(self.formations)
        return (key for key in self.formations if self.get(key) is not None)

    def __len__(self):
        if self.limits.minimum == self.limits.maximum:
            return 1
        if not self.limits.rejected:
            return len(self.formations)
        return sum(1 for _ in self)


class CarriageStock:
    def __init__(self, snapshot, carriage_pool, *, cargo_capacity, seat_capacity=None):
        pool = normalize_carriage_pool(carriage_pool)
        counts, garage, train_capacity, garage_free = validate_carriage_snapshot(snapshot)
        protected = snapshot.get("protected_carriage_counts", {})
        if sum(protected.values()) != min(snapshot["total_carriages"], PROTECTED_HEAD_CARRIAGE_COUNT):
            # Older receipts cannot identify the full protected group by position.
            protected = counts
        self.mounted = tuple(counts[name] for name in CARRIAGE_NAMES)
        self.fixed = []
        self.stock = []
        for name, have in zip(CARRIAGE_NAMES, self.mounted):
            entry = pool.get(name, 0) if pool else None
            if isinstance(entry, dict):
                unload_limit, install_limit = entry["mounted"], entry["reserve"]
            elif entry is None and name in CARRIAGE_TYPES:
                unload_limit, install_limit = have, garage[name]
            else:
                unload_limit = install_limit = entry or 0
            removable = min(max(0, have - protected.get(name, 0)), unload_limit)
            self.fixed.append(have - removable)
            self.stock.append(removable + min(garage[name], install_limit))
        self.minimum = max(sum(self.fixed), sum(self.mounted) - garage_free)
        self.maximum = train_capacity
        base_cargo, base_seats = _capacity(self.mounted)
        self.extra_cargo = cargo_capacity - base_cargo
        self.extra_seats = 0 if seat_capacity is None else seat_capacity - base_seats
        self.rejected = set()
        self._excluded_targets = {}
        self._formations = {}
        self._catalog_limits = None
        self._catalog = []
        self._uncertain = False
        self._protected_counts = {}

    @property
    def current_id(self):
        return _formation_id(self.mounted)

    def protect_passenger_carriages(self):
        self._protected_counts = {i: self.mounted[i] for i, name in enumerate(CARRIAGE_NAMES)
                                  if CARRIAGE_CAPACITIES[name][1]}
        self._catalog_limits = None

    def confirm_passenger_capacity(self, seats, *, occupied):
        self.extra_seats = seats - _capacity(self.mounted)[1]
        self._protected_counts = dict(enumerate(self.mounted)) if occupied else {}
        self._catalog_limits = None

    def _limits(self):
        return _FormationLimits(self.minimum, self.maximum, frozenset(self.rejected))

    def _counts(self, fixed, stock, index, slots, chosen, check_cancelled):
        if index == len(stock):
            if check_cancelled is not None:
                check_cancelled()
            if sum(chosen) >= self.minimum:
                yield tuple(chosen)
            return
        for movable in range(min(slots, stock[index]) + 1):
            chosen.append(fixed[index] + movable)
            yield from self._counts(fixed, stock, index + 1, slots - movable, chosen, check_cancelled)
            chosen.pop()

    def exclude_target(self, formation_id):
        self._excluded_targets.setdefault(self.current_id, set()).add(formation_id)

    def candidates(self, *, check_cancelled=None):
        # The limits and row lookup are snapshots. A later partial swap cannot
        # mutate a graph already submitted to the solver.
        if check_cancelled is not None:
            check_cancelled()
        limits = self._limits()
        current_id = self.current_id
        excluded_targets = frozenset(self._excluded_targets.get(current_id, ()))
        catalog_key = (limits, tuple(self.stock), excluded_targets)
        if catalog_key != self._catalog_limits:
            self._build_catalog(limits, excluded_targets, check_cancelled)
            self._catalog_limits = catalog_key
        result = []
        current_costs = _TransitionRow(self.mounted, self._formations, limits)
        for form in self._catalog:
            if check_cancelled is not None:
                check_cancelled()
            result.append({**form, "swap_count": current_costs.get(form["id"], -1),
                           "requires_swap_confirmation": form["id"] != current_id})
        return result

    def _build_catalog(self, limits, excluded_targets, check_cancelled):
        formations = {}
        catalog = []
        fixed = tuple(self._protected_counts.get(i, count) for i, count in enumerate(self.fixed))
        stock = tuple(0 if i in self._protected_counts else count for i, count in enumerate(self.stock))
        counts_by_formation = ((self.mounted,) if limits.minimum == limits.maximum else
                               self._counts(fixed, stock, 0, limits.maximum - sum(fixed), [], check_cancelled))
        for counts in counts_by_formation:
            base_cargo, base_seats = _capacity(counts)
            cargo = base_cargo + self.extra_cargo
            if cargo < 0:
                continue
            form_id = _formation_id(counts)
            if form_id in excluded_targets:
                continue
            formations[form_id] = counts
            catalog.append({"id": form_id, "cargo_capacity": cargo,
                            "seat_capacity": max(0, base_seats + self.extra_seats),
                            "mounted": dict(zip(CARRIAGE_NAMES, counts)),
                            "transitions": _TransitionRow(counts, formations, limits)})
        self._formations = formations
        self._catalog = catalog

    def _reject(self, code, next_counts, request):
        length = sum(next_counts)
        self.rejected.add((self.mounted, next_counts))
        if code == "formation_preflight_stock" and request["install_count"] > 0:
            index = CARRIAGE_NAMES.index(request["install_type"])
            # The requested total exceeds physical stock for this subtype.
            self.stock[index] = min(self.stock[index], next_counts[index] - self.fixed[index] - 1)
        elif code == "formation_preflight_garage_limit":
            self.minimum = max(self.minimum, length + 1)
        elif code == "formation_preflight_train_limit":
            self.maximum = min(self.maximum, length - 1)
        elif code == "formation_preflight_no_free_slot":
            self.minimum = self.maximum = sum(self.mounted)

    async def apply(self, formation_id, *, context, engine, journal=None, segment=0, visit=0):
        if self._uncertain:
            raise RuntimeError("上一批装卸结果未确认，不能继续换厢")
        if formation_id == self.current_id:
            return []
        if formation_id not in self._formations:
            raise ValueError("目标编组不在本轮候选中")
        target = self._formations[formation_id]
        if any(target[index] != count for index, count in self._protected_counts.items()):
            raise CarriageUnavailable("目标编组会改动受保护的车厢")
        if any(want < fixed for want, fixed in zip(target, self.fixed)):
            raise CarriageUnavailable("目标编组会卸下固定车厢或超出可卸数量")
        if any(want > fixed + movable for want, fixed, movable in zip(target, self.fixed, self.stock)):
            raise CarriageUnavailable("目标编组超过已确认的可用车厢库存")
        receipts = []
        while self.mounted != target:
            edits = self._limits().edits(self.mounted, target)
            if not edits:
                raise CarriageUnavailable("目标编组在当前列车及车库空间下不可达")
            request, next_counts = edits[0]
            before_id = self.current_id
            after_id = _formation_id(next_counts)
            action = f"swap/{before_id}/{after_id}"

            async def execute():
                try:
                    reply = await engine.bind_execution(context).run_task(SWAP_TASK, request)
                except Exception as exc:
                    code = _business_code(exc)
                    if code in _PREFLIGHT_CODES:
                        raise _PreflightRefusal(code) from exc
                    if code != "formation_saved_return_unconfirmed":
                        raise
                    # This specific child code is produced only after the saved
                    # full consist matched the requested draft.
                    return {"changed": True, "formation_saved": True,
                            "page_state": "unknown", "code": code,
                            "unload_type": request["unload_type"], "unloaded_count": request["unload_count"],
                            "install_type": request["install_type"], "installed_count": request["install_count"]}
                if (not isinstance(reply, dict) or reply.get("success") is not True
                        or reply.get("changed") is not True or reply.get("page_state") != "city_main"
                        or reply.get("unload_type") != request["unload_type"]
                        or reply.get("install_type") != request["install_type"]
                        or type(reply.get("unloaded_count")) is not int
                        or type(reply.get("installed_count")) is not int
                        or reply["unloaded_count"] != request["unload_count"]
                        or reply["installed_count"] != request["install_count"]):
                    raise RuntimeError("换厢回执与本批请求不符，编组状态待确认")
                return reply

            batch = _swap_batch(journal, segment, visit, before_id, action) if journal is not None else 0
            self._uncertain = True
            try:
                if journal is None:
                    receipt = await execute()
                else:
                    receipt = await journal.run(segment, visit, action, execute, batch=batch, intent=request)
            except _PreflightRefusal as exc:
                self._reject(exc.code, next_counts, request)
                if journal is not None:
                    journal.release_unsubmitted(segment, visit, action, batch=batch)
                self._uncertain = False
                raise CarriageUnavailable(f"换厢任务已在编辑前拒绝本批装卸（{exc.code}）") from exc
            self.mounted = next_counts
            self._uncertain = False
            train_capacity = receipt.get("train_capacity")
            garage_free = receipt.get("garage_free_slots")
            if type(train_capacity) is int and train_capacity >= sum(next_counts):
                self.maximum = min(self.maximum, train_capacity)
            if type(garage_free) is int and garage_free >= 0:
                self.minimum = max(self.minimum, sum(next_counts) - garage_free)
            receipts.append(receipt)
            if receipt.get("code") == "formation_saved_return_unconfirmed":
                raise CarriageReturnUnconfirmed("换厢已保存，需先确认回到站场")
        return receipts
