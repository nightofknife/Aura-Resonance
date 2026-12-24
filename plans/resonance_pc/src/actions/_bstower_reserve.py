"""Price scarce orbs against ordinary attacks without spending a boss reserve twice."""
from __future__ import annotations

from collections import Counter

RECOVERY_SPELLS = frozenset(("butterflyDance", "requiem", "cure", "queenMask", "banner"))


def cast_count(stock: Counter, needed: Counter) -> int:
    """Compare the first two complete casts of a recipe, including repeated colors."""
    return min(2, min((stock[k] // n for k, n in needed.items()), default=0))


def recovery_casts(player: dict) -> Counter:
    """Compare each recipe independently since different spells can share orbs."""
    stock = Counter(r["value"] for r in player.get("orbs") or () if r.get("value"))
    casts = Counter()
    for row in player.get("learned") or ():
        book = row.get("item") or {}
        name = book.get("id") or row.get("value")
        if name in RECOVERY_SPELLS and book.get("sequence"):
            casts[name] = cast_count(stock, Counter(book["sequence"]))
    return casts


def ration_orbs(s: dict, shelves: dict) -> bool:
    """Supply quotas belong to the vendor kind, not to each camp or orb color."""
    depth = s.get("floor", 0) + 1
    if depth < 18:
        return False
    if 23 <= depth <= 25:
        return True
    remaining = []
    for offers in shelves.values():
        colors = [r["remaining"] for name, r in offers.items()
                  if name.startswith("orb-") and not r.get("locked") and r.get("remaining") is not None]
        if colors:
            remaining.append(max(colors))
    return bool(remaining) and sum(remaining) < 5


def _reserve(stock: Counter, books: dict) -> tuple[set, int]:
    """Keep usable recovery recipes and at least one equivalent burst."""
    protected, size = set(), 0
    for seq, book in books.items():
        if len(seq) < 2 or not Counter(seq) <= stock:
            continue
        name = book.get("id")
        if name in RECOVERY_SPELLS:
            protected.add(name)
        elif len(seq) >= 3:
            # All four-plus combinations count as a high-tier burst. The
            # best competing recipe can change after the first orb tap.
            size = max(size, min(4, len(seq)))
    return protected, size


def opening_spell_cost(tile: dict, player: dict, physical: float) -> float:
    """Only discount an expensive fight for a native, lethal-to-enemy cast."""
    casts = (tile.get("preview") or {}).get("finishers") or ()
    hp = player["hp"]
    if (not casts or physical <= hp / 3 or tile.get("guardian") or tile.get("prisonLord")
            or tile.get("ashTrial") or tile.get("portalChallenge") or tile.get("orbLessonGuard")
            or tile.get("orbWard") or tile.get("rematch") or tile.get("type") == "mimic"):
        return physical
    inventory = {r["key"] - 1: r["value"] for r in player.get("orbs") or ()
                 if type(r.get("key")) is int and r.get("value")}
    books = {tuple(row["item"]["sequence"]): row["item"] for row in player.get("learned") or ()
             if (row.get("item") or {}).get("sequence")}
    stock = Counter(inventory.values())
    protected, _ = _reserve(stock, books)
    # Slots have value even when the preview shows no HP loss. Charge
    # one sixth of a tonic per orb and re-plan as soon as the bag changes.
    price = max(1, (player.get("tonic_heal") or .3 * (player.get("max_hp") or hp)) // 6)
    cost = physical
    for cast in casts:
        slots = cast.get("slots") or ()
        if (cast.get("lethal") or cast.get("error") or cast.get("unavailable")
                or cast.get("battleEnds") is False or (cast.get("remainingHp") or 0) <= 0
                or not 0 < (tile.get("hp") or 0) <= (cast.get("total") or 0)
                or not 2 <= len(slots) <= 4 or len(inventory) - len(slots) < 5
                or any(type(i) is not int or i not in inventory for i in slots)
                or len(set(slots)) != len(slots)):
            continue
        left = stock - Counter(inventory[i] for i in slots)
        # Don't price a side trip on spending the last copy of a healing recipe.
        if protected and protected - _reserve(left, books)[0]:
            continue
        cost = min(cost, max(0, hp - cast["remainingHp"]) + price * len(slots))
    return cost


def economical_cast(
    battle: dict, orbs: dict, chosen: list[int], current: dict, player: dict, books: dict, action: tuple,
    spare: Counter | None = None,
) -> tuple:
    """On a safe ordinary encounter, save orbs if a normal follow-up can finish.

    A new snapshot after every orb limits the alternatives to the selected
    prefix. Never cancel a cast or claim healing from a future kill.
    """
    command, best = action
    if not command.startswith("orb") or not battle.get("ration_orbs"):
        return action
    enemy = battle["enemy"]
    hp, maximum = player.get("hp", 0), player.get("max_hp", 0)
    hit = battle.get("slash_preview") if chosen else current
    if (not hit or not maximum or hp * 3 < 2 * maximum or hit.get("lethal")
            or hit.get("requiresOrbs") or hit.get("charged") or hit.get("extra")
            or enemy.get("orbWard") or enemy.get("mirrorsLeft") or enemy.get("orbLessonGuard")
            or enemy.get("guardian") or enemy.get("prisonLord") or enemy.get("ashTrial")
            or enemy.get("portalChallenge") or hit.get("moveName") or enemy.get("bossNext")):
        return action
    stats = player.get("stats") or player
    basic = min(stats.get("atk", 0) - enemy.get("def", 0), hit.get("total", 0))
    if hit.get("exposed"):
        basic = min(basic, hit.get("total", 0) * 2 // 3)
    target = enemy.get("hp", 0)
    if basic < 1 or target < 1 or hit.get("selfHeal") or best.get("selfHeal"):
        return action

    def turns(row):
        left = max(0, target - row.get("total", 0) - row.get("selfLoss", 0))
        return (left + basic - 1) // basic

    slots = best.get("slots") or [best.get("slot")]
    rest = turns(best)
    if rest > 3 or best.get("battleEnds") and rest:
        return action
    stock = Counter(orbs.values())
    kept, size = _reserve(stock - Counter(orbs[i] for i in slots), books)
    # Accept one extra finishing blow only in exchange for a full orb.
    # Price a missed finish against an unprotected ordinary counter as well.
    reply = max(0, enemy.get("atk", 0) - stats.get("def", 0), hit.get("loss", 0))
    margin = min(maximum // 18, (player.get("tonic_heal") or maximum * 3 // 10) // 5)
    minimum = best.get("remainingHp", hp) - margin
    candidates = [(chosen, current)]
    for row in battle.get("orb_previews") or ():
        seq = row.get("slots") or [row.get("slot")]
        if len(chosen) < len(seq) < len(slots) and seq[:len(chosen)] == chosen:
            candidates.append((seq, row))
    best_rank = None
    for seq, row in candidates:
        if (len(seq) >= len(slots) or not row or row.get("lethal") or row.get("unavailable")
                or row.get("error") or row.get("selfHeal") or not row.get("total")
                or any(i not in orbs for i in seq) or len(set(seq)) != len(seq)):
            continue
        after = row.get("remainingHp", 0)
        extra = turns(row)
        if (extra > max(1, rest) or after < minimum or after - extra * reply < maximum // 2
                or (extra > rest and (row.get("charged") or hit.get("stance") == "charge"))):
            continue
        spent = Counter(orbs[i] for i in seq)
        if spare is not None and not spent <= spare:
            continue
        safe, burst = _reserve(stock - spent, books)
        if not kept <= safe or burst < size:
            continue
        rank = (-len(seq), -extra, after, row["total"])
        if best_rank is None or rank > best_rank:
            best_rank = rank
            button = ("turn.enchanted" if chosen else "turn.slash") if seq == chosen else f"orb{seq[len(chosen)]}"
            action = button, row
    return action
