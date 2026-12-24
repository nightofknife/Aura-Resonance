"""Camp travel for Winter Tower. One shopping trip per objective, priced from the live shelves."""
from __future__ import annotations

from ._bstower_events import final_room_cleared, supply_budget, supply_needs


_SELLERS = {"livia", "mabelRest", "polarBear", "merchant", "whiteCrow"}
_SMITHS = {"mabelRest", "polarBear"}


def camp_choices(s: dict) -> set[int]:
    return {action["floor"] for row in s.get("ui", {}).get("choices") or ()
            if isinstance(row, dict) and not row.get("disabled") and isinstance((action := row.get("action")), dict)
            and action.get("kind") == "campTravel" and type(action.get("floor")) is int}


def observe_camps(s: dict, state: dict) -> None:
    """Keep partial observations for older snapshots and sessions resumed mid-floor."""
    board, floor = s["map"], s["floor"]
    camps = state.setdefault("camps", {0})
    camps.update(board.get("camps") or ())
    camps.update(camp_choices(s))
    if board.get("campLit"):
        camps.add(floor)
    camps.add(board.get("highest_camp", 0))
    # A newer bridge reports the actual sellers on each lit floor. During
    # combat and animation it can omit this part of the map.
    if "shops" in board:
        state["vendors"] = {(v["floor"], v["p"]): v["kind"] for v in board["shops"] or ()
                            if v.get("kind") in _SELLERS}
    vendors = state.setdefault("vendors", {})
    if board.get("campLit") and not board.get("cellar"):
        for p, tile in enumerate(board["tiles"]):
            if tile["kind"] in _SELLERS and not tile.get("twentySecondGuest"):
                vendors[floor, p] = tile["kind"]
            else:
                vendors.pop((floor, p), None)
    # After the rabbit key drops, the already lit camp by Norden has
    # one free, two-step pickup. Include it even when the shop is empty.
    watch = board.get("watch") or {}
    if (type(watch.get("floor")) is int and type(watch.get("p")) is int
            and 0 <= watch["p"] < 64 and watch["floor"] in camps):
        vendors[watch["floor"], watch["p"]] = "rabbitWatch"
    shelves = state.setdefault("shelves", {})
    for kind, offers in (board.get("vendor_stock") or {}).items():
        shelves[kind] = dict(offers)
    ui = s["ui"]
    if ui.get("service_tab") in ("buySupplies", "candyExchange") and ui.get("vendor") in _SELLERS:
        for row in ui.get("choices") or ():
            offer = row.get("product") or {}
            if (offer.get("kind") == "supply" and not offer.get("candy") and offer.get("id")
                    or offer.get("id") == "neroShield"):
                shelves.setdefault(ui["vendor"], {})[offer["id"]] = offer


def _destinations(s: dict, state: dict) -> set[int]:
    available = camp_choices(s)
    if available:
        return available
    board = s["map"]
    destinations = board.get("camp_destinations")
    # World.campDestinations returns [] whenever the player is *away*
    # from the camp. Plan the walk using lit camps, then revalidate the
    # actual list on arrival before selecting any destination.
    if destinations is None or (not destinations and board.get("campLit")
                                and type(board.get("camp_position")) is int and board["camp_position"] >= 0
                                and s.get("pos") != board.get("camp_position")):
        destinations = state["camps"]
    return set(destinations) - {s["floor"]}


def _useful(s: dict, kind: str, offers: dict, needs: dict, spare: int) -> int:
    """Score replenishment actually for sale. All colors share one shop's orb quota."""
    player = s["player"]
    inventory = player.get("supplies") or {}
    cash = player.get("gold", 0)
    if kind == "rabbitWatch":
        return 85 if not inventory.get("watches") else 0
    if kind == "whiteCrow":
        shield = offers.get("neroShield") or {}
        # Enough candy does not unlock the shield. Shelf.rows checks the
        # actual deepest floor, which can be below the upcoming supply depth.
        deepest = max(s["floor"], (s.get("progress") or {}).get("deepest", 0)) + 1
        if (shield.get("locked") or shield.get("owned") or shield.get("depth", 1) > deepest
                or "neroShield" not in needs or inventory.get("candies", 0) < shield.get("price", 49)):
            return 0
        return 90
    score = 0
    if kind == "mabelRest":
        if "rest" in needs and cash >= (player.get("mabel_heal_cost") or 40):
            score += 75
        if "level" in needs and spare >= player["level_cost"]:
            score += 26
    if kind in _SMITHS and "forge" in needs:
        weapon = next((w.get("item") or {} for w in player.get("equipped") or ()
                       if w.get("key") == "weapon"), {})
        if weapon.get("forgeCost") and weapon["forgeCost"] <= spare:
            score += 24
    heals = orbs = 0
    quota = player.get("orbCapacity", 0)
    for item, count in needs.items():
        row = offers.get(item) or {}
        price, left = row.get("price"), row.get("remaining")
        if (row.get("locked") or left == 0 or not isinstance(price, (int, float))
                or not 0 <= price <= cash):
            continue
        amount = min(count, left if isinstance(left, int) and left > 0 else count,
                     int(cash // price) if price else count)
        if item in ("tonic", "largeTonic"):
            heals += amount * (2 if item == "largeTonic" else 1)
        elif item.startswith("orb-"):
            orbs += amount
            if isinstance(left, int) and left > 0:
                quota = min(quota, left)
        elif item == "starOrbBox":
            score += min(amount, 3) * 5
    carried = inventory.get("tonics", 0) + 2 * inventory.get("largeTonics", 0)
    if heals:
        score += min(heals, needs.get("tonic", heals)) * 9 + (50 if carried <= 2 else 0)
    return score + min(orbs, quota) * 6


def _shop_target(s: dict, state: dict, trip: dict) -> tuple[int, int, str] | None:
    needs = supply_needs(s)
    spare = s["player"].get("gold", 0) - supply_budget(s)
    available = _destinations(s, state) | {s["floor"]}
    ranked = {}
    for (floor, p), kind in state["vendors"].items():
        if kind in trip["seen"] or floor not in available or floor in trip["unavailable"]:
            continue
        if floor == s["floor"] and (p in (s.get("visited_shops") or ()) or p in (s.get("avoid_cells") or ())):
            continue
        utility = _useful(s, kind, state["shelves"].get(kind, {}), needs, spare)
        if utility:
            # Prefer the shop already on this floor, then the fullest match.
            ranked[floor, p, kind] = (floor == s["floor"], utility, floor, -p)
    return max(ranked, key=ranked.get, default=None)


def start_trip(s: dict, state: dict, phase: str, depth: int) -> bool:
    """Start only at a lit camp with a concrete purchase, never on a guessed floor."""
    board, floor = s["map"], s["floor"]
    if (not board.get("campLit") or state.get("travel") or state.get("trip") or floor < 2
            or final_room_cleared(s)
            or not _destinations(s, state) or board.get("camp_position") in (s.get("avoid_cells") or ())):
        return False
    key = (floor, phase, state.get("deaths", 0))
    if key in state.setdefault("prepared", set()):
        return False
    trip = {"home": floor, "depth": depth, "seen": set(), "unavailable": set()}
    s["supply_depth"] = depth
    if not _shop_target(s, state, trip):
        return False
    state["prepared"].add(key)
    state["trip"] = trip
    continue_trip(s, state)
    return True


def continue_trip(s: dict, state: dict) -> None:
    """Honor a selected vendor until its UI closes. Re-price the next stop after shopping."""
    trip = state.get("trip")
    if not trip:
        return
    s["supply_depth"] = trip["depth"]
    if s.get("battle") or s["scene"] != "map":
        return
    floor, ui = s["floor"], s["ui"]
    if trip.get("returning") and floor == trip["home"]:
        state.pop("trip")
        return
    if not s["map"].get("campLit"):
        state.pop("trip")
        return
    if trip.get("target"):
        where, p, kind = trip["target"]
        if floor != where:
            if where in _destinations(s, state):
                s["target_floor"] = where
                return
            trip["unavailable"].add(where)
        else:
            if kind == "rabbitWatch":
                # Opening the chest consumes the key and *replaces* it with
                # a second interactable tile. Neither step is a shop visit.
                tile = s["map"]["tiles"][p]
                watch = tile["kind"] == "rabbitDrop" and tile.get("id") == "rabbitWatch"
                chest = tile["kind"] == "nordenWatch" and s["player"].get("rabbitKey")
                if (watch or chest) and p not in (s.get("avoid_cells") or ()) and type(tile.get("guard")) is not int:
                    s["supply_store"] = p
                    return
                trip["at_shop"] = True
            # Exiting the vendor without a purchase must also end this visit.
            if (ui.get("vendor") == kind or state.get("shop_seat") == (floor, p)
                    or ui.get("choices") and ui.get("inspected") == p):
                trip["at_shop"] = True
                return
            if (not trip.get("at_shop") and p not in (s.get("avoid_cells") or ())
                    and s["map"]["tiles"][p]["kind"] == kind):
                s["supply_store"] = p
                return
            trip["seen"].add(kind)
        trip.pop("target")
        trip.pop("at_shop", None)
    target = None if trip.get("returning") else _shop_target(s, state, trip)
    if target:
        trip["target"] = target
        where, p, _ = target
        if where == floor:
            s["supply_store"] = p
        else:
            s["target_floor"] = where
    elif floor != trip["home"] and trip["home"] in _destinations(s, state):
        trip["returning"] = True
        s["target_floor"] = trip["home"]
    else:
        state.pop("trip")
