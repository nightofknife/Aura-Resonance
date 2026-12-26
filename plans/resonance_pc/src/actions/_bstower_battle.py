"""Choose one visible Winter Tower battle control from the latest native forecasts."""

from __future__ import annotations

from collections import Counter

from ._bstower_reserve import RECOVERY_SPELLS, cast_count, economical_cast

_TURN_MODES = ("evade", "slash", "break", "defend")
_TONICS = ("tonic", "largeTonic")
_BOSS_RECIPES = ("butterflyDance", "queenMask", "banner", "cure", "heavySoulArrow",
                 "calamityMoon", "jackMask", "runningThunder", "soulArrow", "firebreak")
_CORE_RECIPES = frozenset(_BOSS_RECIPES) | {
    "requiem", "heavySoulVolley", "starRain", "soulVolley", "rollingThunder",
    "bloodBloom", "frostfall", "rime",
}


def _safe(row: dict | None) -> bool:
    if not row or row.get("unavailable") or row.get("error"):
        return False
    # Requiem can keep the player in combat at zero HP. The native lethal
    # flag also accounts for its expiry and takes precedence over the HP bar.
    if "lethal" in row:
        return not row["lethal"]
    return (row.get("remainingHp", 0) > 0 or
            (row.get("songLeft", 0) > 0 and not row.get("songExpires")))


def _finishes(row: dict, enemy_hp: int) -> bool:
    # Some enemies concede or change phase before reaching zero HP.
    return row.get("battleEnds", 0 < enemy_hp <= row.get("total", 0))


def _boss(enemy: dict, row: dict) -> bool:
    return bool(enemy.get("guardian") or enemy.get("portalChallenge") or enemy.get("prisonLord")
                or enemy.get("ashTrial") or row.get("moveName") or row.get("stance") in ("ritual", "finale"))


def _damage(row: dict) -> int:
    # Support moves such as soulLight heal the enemy after the displayed
    # hit. Sealing that move can be more valuable than a larger first hit.
    return row.get("total", 0) + row.get("selfLoss", 0) - row.get("selfHeal", 0)


def _risky_break(enemy: dict, strike: dict, interrupt: dict) -> bool:
    """The game rolls resistance on commit, while the preview assumes success."""
    if enemy.get("mirrorsLeft") or _finishes(interrupt, enemy.get("hp", 0)):
        return False
    chance = interrupt.get("breakChance")
    if interrupt.get("breakResisted") or chance == 0:
        return True
    if chance is None:
        # Older bridges omit the chance. Bosses can resist even when the
        # preview promises an interrupt and shows no counter.
        if not _boss(enemy, interrupt):
            return False
    elif chance >= 100:
        return False
    if interrupt.get("songLeft", 0) > 0 and not interrupt.get("songExpires"):
        return False
    # The oni's draw can deal 52 counter damage plus another 10 from
    # bleeding. Don't subtract an opening loss already in the break preview.
    extra = max(strike.get("counter", 0), strike.get("loss", 0) - interrupt.get("loss", 0))
    return bool(strike.get("lethal")) or (extra > 0 and extra >= interrupt.get("remainingHp", 0))


def _ward_cut(enemy: dict, row: dict) -> int:
    # A ward is a floor for physical damage. Orb contacts lower the floor at
    # the same time as HP. Soul Arrow contacts can lower it three times as fast.
    ward = enemy.get("orbWard", 0)
    return max(0, ward - row.get("orbWardAfter", ward))


def _owl_encore(enemy: dict) -> bool:
    # The prison lord and its arena rematch both reset to full at half HP.
    return not enemy.get("owlRenewed") and (
        bool(enemy.get("prisonLord")) or bool(enemy.get("ashTrial") and enemy.get("type") == "owl")
    )


def _owl_needs_heal(player: dict, enemy: dict, slash: dict) -> bool:
    # There are no player actions between the 20 hits of the second opening.
    # Keep enough health for this turn's retaliation and that entire sequence.
    hit = enemy.get("opening_hit", 0)
    hp = player.get("hp", 0)
    return (_owl_encore(enemy) and hit > 0 and hp < player.get("max_hp", 0)
            and hp <= 20 * hit + slash.get("loss", 0))


def _box_turn(player: dict, enemy: dict, slash: dict, box: dict) -> bool:
    """Spend a turn on replenishment only when there is time to use the orbs."""
    if not _safe(box) or enemy.get("mirrorsLeft"):
        return False
    orbs = player.get("orbs") or ()
    if len(orbs) > 1 or len(orbs) >= player.get("orbCapacity", 64):
        return False
    # A sealed strike and a ward at the physical floor need an orb even when
    # no quiet move is coming. Avoid using a box to hit a mirror or a finale.
    blocked = (slash.get("error") in ("slashSealed", "unbeatable", "orbWardActive")
               or slash.get("requiresOrbs")
               or (enemy.get("orbWard", 0) > 0 and _damage(slash) <= 0))
    if blocked and not orbs:
        return True
    if not _boss(enemy, slash) or slash.get("charged") or slash.get("exposed"):
        return False
    hit = _damage(slash)
    if enemy.get("hp", 0) <= 4 * max(1, hit):
        return False
    # At high defense, an ordinary swing can finish the last stretch
    # with less risk than giving up a turn to draw a random element.
    hp, maximum = player.get("hp", 0), player.get("max_hp", 0)
    if (_safe(slash) and hit > 0 and not enemy.get("orbWard")
            and 3 * hp >= 2 * maximum > 0 and enemy.get("hp", 0) <= 10 * hit
            and max(slash.get("loss", 0), hp - slash.get("remainingHp", hp)) * 100 <= maximum):
        return False
    # Save the last two boxes for a seal or a worse phase if repeated
    # ordinary replies would still leave at least two thirds of max HP.
    boxes = (player.get("supplies") or {}).get("starOrbBoxes")
    if (boxes in (1, 2) and _safe(slash) and hit > 0 and not enemy.get("orbWard")
            and 4 * hp >= 3 * maximum > 0 and enemy.get("hp", 0) <= 20 * hit
            and "remainingHp" in slash and enemy.get("type") != "abyssEye"):
        replies = max(0, (enemy["hp"] - 1) // hit)
        net = max(0, hp - slash["remainingHp"])
        if 3 * (hp - replies * net) >= 2 * maximum:
            return False
    if orbs and not any(len(seq) == 2 and orbs[0].get("value") in seq
                        for book in player.get("learned") or ()
                        if (seq := (book.get("item") or {}).get("sequence"))):
        return False
    # A box can yield just one orb. Spending a full counter to open it can
    # cost more HP than two regular attacks. Try to build a pair on a lull.
    loss = box.get("loss", 0)
    return (loss * 5 < player.get("hp", 0)
            and loss * 20 <= player.get("max_hp", 0)
            and (not orbs or not loss))


def _tonics(player: dict, enemy: dict, modes: dict, preheal: bool) -> list[str]:
    """Use the smallest effective dose, allowing for damage on the item turn."""
    hp, maximum = player.get("hp", 0), player.get("max_hp", 0)
    slash = modes["slash"]
    loss = slash.get("loss", 0)
    no_escape = not any(_safe(modes.get(k)) for k in _TURN_MODES)
    danger = slash.get("lethal") or 2 * loss >= hp or slash.get("remainingHp") == 0
    # When two safe swings suffice, avoid paying another enemy reply to heal.
    brief = (_safe(slash) and _damage(slash) > 0 and enemy.get("hp", 0) <= 2 * _damage(slash)
             and not enemy.get("orbWard") and hp > 2 * loss)
    if not (no_escape or preheal or danger or
            (_boss(enemy, slash) and hp * 3 <= maximum and not brief)):
        return []
    wanted = max(maximum // 3, 2 * loss)
    if preheal:
        wanted = max(wanted, 20 * enemy["opening_hit"] + loss)
    candidates = []
    for item, field in zip(_TONICS, ("tonic_heal", "large_tonic_heal")):
        row = modes.get(item, {})
        if not _safe(row):
            continue
        after = row.get("remainingHp", 0)
        if after <= hp and not no_escape:
            continue
        # When an incoming attack would erase nearly the whole dose, wait
        # for a quieter turn if the current action still leaves a margin.
        nominal = player.get(field, 0)
        if not (preheal or danger or no_escape) and (after - hp) * 4 < nominal:
            continue
        candidates.append((item, after))
    candidates.sort(key=lambda pair: (pair[1] <= wanted,
                                      pair[1] if pair[1] > wanted else -pair[1]))
    return [item for item, _ in candidates]


def _supplies(player: dict, enemy: dict, modes: dict) -> list[str]:
    """Combat supplies that could improve a dangerous turn, in preference order."""
    hp = player.get("hp", 0)
    stock = player.get("supplies") or {}
    slash = modes.get("slash", {})
    if not slash or slash.get("error") == "owlActs" or slash.get("stance") == "finale":
        return []
    # During a wine follow-up the selected spirit has no wineTurn field.
    # The real lock belongs to Mabel and applies to every inventory action.
    if (enemy.get("wineTurn") or slash.get("extra")
            or any(row.get("error") == "followupBusy" for row in modes.values())):
        return []
    preheal = _owl_needs_heal(player, enemy, slash)
    if not preheal and _safe(slash) and _finishes(slash, enemy.get("hp", 0)):
        return []
    tonics = _tonics(player, enemy, modes, preheal)
    if preheal and tonics:
        return tonics
    items = []
    # The watch resets break's cooldown and wine grants an extra action.
    # Both are blocked while the owl is taking its opening actions.
    useful_reset = (slash.get("stance") in ("guard", "charge")
                    and (_boss(enemy, slash) or hp <= 3 * slash.get("loss", 0)))
    if (modes.get("break", {}).get("error") == "breakCooling" and
            (enemy.get("mirrorsLeft") or useful_reset) and
            stock.get("watches") and enemy.get("watchLeft", not enemy.get("watchUses"))):
        items.append("rabbitWatch")
    if (not slash.get("error") and slash.get("stance") != "ritual" and not enemy.get("mirrorsLeft")
            and 0 < hp <= slash.get("loss", 0) * 2 and stock.get("wines") and
            enemy.get("wineLeft", not enemy.get("wineUses"))):
        items.append("wine")
    items.extend(tonics)
    if _box_turn(player, enemy, slash, modes.get("starOrbBox", {})):
        items.append("starOrbBox")
    return items


def _inventory_control(ui: dict, controls: set[str], supplies: list[str]) -> str | None:
    for item in supplies:
        for i, row in enumerate(ui.get("inventory") or (), 1):
            action = f"inv.use.{row.get('index', i)}"
            if (action in controls and row.get("id") == item and row.get("use")
                    and not row.get("reason")):
                return action
    return "inv.close" if "inv.close" in controls else None


def _orb_controls(player: dict, controls: set[str]) -> dict[int, str]:
    # Lua arrays use 1-based keys. The UI and battle.chosen both use 0-based
    # slots, including when multiple orbs have identical elements.
    return {row["key"] - 1: row["value"] for row in player.get("orbs") or ()
            if isinstance(row.get("key"), int) and row.get("value")
            and f"orb{row['key'] - 1}" in controls}


def _aura_gain(book: dict, enemy: dict, player: dict) -> float:
    """Estimate lasting bonuses that the immediate damage display omits."""
    name = book.get("id")
    stats = player.get("stats") or player
    if name == "firebreak":
        base = stats.get("atk", 0)
    elif name == "thornCage":
        base = enemy.get("atk", 0) + enemy.get("def", 0)
    elif name == "soulShield":
        base = stats.get("def", 0)
    elif name in ("iceRain", "rime", "iceLance", "flashCorona"):
        base = max(0, enemy.get("atk", 0) - stats.get("def", 0))
    else:
        return 0
    # Refreshing the same effect only adds its uncovered turns. Limit the
    # estimate to a short horizon because a boss can change stance or phase.
    turns = book.get("auraTurns", 0) - enemy.get(name + "Turns", 0)
    return base * book.get("auraValue", 0) / 100 * min(3, max(0, turns))


def _future_healing(book: dict, row: dict, enemy: dict, maximum: int, gain: int) -> int:
    """Only count pulses after this turn, net of the effect already in play."""
    name = row.get("recipe") or book.get("id")
    if name == "banner":
        turns = row.get("bannerTurns", 2) - 1
        pulse = gain
    else:
        # Older forecasts lack book metadata. Butterfly Dance was observed
        # restoring HP on the casting turn and the next two regular turns.
        duration = book.get("regenTurns", 3 if name == "butterflyDance" else 0)
        turns = duration - max(1, enemy.get("regenTurns", 0))
        pulse = maximum * book.get("regenRate", 0) // 100 or gain
    missing = max(0, maximum - row.get("remainingHp", 0))
    return min(missing, max(0, min(2, turns)) * pulse)


def _spare_orbs(orbs: dict, books: dict, *, reserve_volley: bool = False) -> Counter:
    """Reserve full high-damage casts before spending duplicate elements."""
    free = Counter(orbs.values())
    recipes = {book.get("id"): Counter(seq) for seq, book in books.items()}
    if reserve_volley and (volley := recipes.get("heavySoulVolley")) and volley <= free:
        # Keep the actual opening casts purchased for the lake and prison.
        # Greedily setting aside every other book first can leave the fourth
        # light orb marked as spare even though it completes the volley.
        free -= volley
        for choices in (("heavySoulVolley", "starRain"), ("butterflyDance", "queenMask", "banner", "cure")):
            for name in choices:
                if (needed := recipes.get(name)) and needed <= free:
                    free -= needed
                    break
        return free
    # The upper floors introduce four- and five-orb books. Reserve those
    # casts before splitting them into smaller recipes on ordinary enemies.
    large = sorted((seq for seq in books if len(seq) >= 4), key=len, reverse=True)
    for name in ("queenMask", *(books[seq].get("id") for seq in large),
                 "jackMask", "soulVolley", "calamityMoon", "rollingThunder",
                 "runningThunder", "bloodBloom", "butterflyDance", "frostfall", "rime", "firebreak"):
        needed = recipes.get(name)
        while needed and needed <= free:
            free -= needed
    # The next floor may supply the last missing color.
    partial = free & recipes.get("queenMask", Counter())
    if sum(partial.values()) >= 2:
        free -= partial
    return free


def _boss_spares(orbs: dict, books: dict) -> Counter:
    """Keep one complete healing or burst recipe for the next hard turn."""
    stock = Counter(orbs.values())
    recipes = {book.get("id"): seq for seq, book in books.items()}
    for name in _BOSS_RECIPES:
        if name in recipes and (needed := Counter(recipes[name])) <= stock:
            return stock - needed
    return stock


def _burst_stock(orbs: dict, books: dict, *, banner_ready: bool, provisioned: bool) -> Counter:
    """Keep a sustained heal and protect the second when supplies are tight."""
    stock = Counter(orbs.values())
    recipes = {book.get("id"): Counter(seq) for seq, book in books.items()}
    dance, banner, mask = (recipes.get(name) for name in ("butterflyDance", "banner", "jackMask"))
    if not dance or not dance <= stock:
        for needed in (banner, recipes.get("cure")):
            if needed and needed <= stock:
                return stock - needed
        return stock
    keep = dance + dance if dance + dance <= stock else dance
    if mask and mask <= stock and not mask + keep <= stock:
        # Dance and Jack both need lightning. Two light orbs and ice can
        # replace a Dance when the game confirms Banner is off cooldown.
        if banner_ready and banner and mask + dance + banner <= stock:
            keep = dance + banner
        elif provisioned and mask + dance <= stock:
            keep = dance
        elif provisioned and banner_ready and banner and mask + banner <= stock:
            keep = banner
    return stock - keep


def _followup_damage(book: dict, enemy: dict, basic: int, hit: int, target: int) -> int:
    """Estimate only the additional damage of the next few ordinary swings."""
    # CombatMagic doubles each slash contact once, even if both effects
    # are active. Spending the same recipe again would replace the counter.
    if enemy.get("doubleUses") or enemy.get("doubleTurns"):
        return 0
    double = max(book.get("doubleUses", 0), book.get("doubleTurns", 0))
    if double:
        # The target must survive the cast and the ordinary portion of
        # the follow-up hits. Never count this estimate as an instant kill.
        return max(0, min(min(3, double) * basic, (target - hit) // 2))
    if book.get("spearTurns") and not enemy.get("spearTurns"):
        # The spear adds one elemental contact per swing. Scale the extra
        # hit from this enemy's resisted spell preview, not the attack stat.
        return min(3, book["spearTurns"]) * min(basic, hit // 2)
    return 0


def _books(player: dict) -> dict:
    return {tuple(row["item"]["sequence"]): row["item"] for row in player.get("learned") or ()
            if (row.get("item") or {}).get("sequence")}


def _remaining_casts(orbs: dict, spent: list[int], books: dict) -> Counter:
    """Compare the next two uses of each key spell and the largest available burst."""
    stock = Counter(orbs.values()) - Counter(orbs[i] for i in spent)
    casts = Counter()
    for sequence, book in books.items():
        name = book.get("id")
        if len(sequence) < 4 and name not in _CORE_RECIPES:
            continue
        need = Counter(sequence)
        if name in _CORE_RECIPES:
            casts[name] = cast_count(stock, need)
        if name == "queenMask":
            casts["queenColors"] = sum((stock & need).values())
        if len(sequence) >= 4 and need <= stock:
            casts["burst"] = max(casts["burst"], len(sequence))
    return casts


def _quick_finish(
    battle: dict, orbs: dict, chosen: list[int], books: dict, baseline: dict, replies: int
) -> tuple[str, dict] | None:
    """Clear a short fight with spare colors only when the native cast ends it."""
    enemy = battle["enemy"]
    if (not replies or baseline.get("extra") or baseline.get("charged")
            or enemy.get("orbLessonGuard") or enemy.get("bossNext") or enemy.get("mirrorsLeft")
            or enemy.get("rematch") or (battle.get("ration_orbs") and replies == 1)):
        return None
    # One tap can beat two ordinary swings. A second tap needs a longer
    # fight. Late on a supply-limited floor spend at most one orb.
    limit = 1 if replies == 1 or battle.get("ration_orbs") else 2
    if len(chosen) >= limit:
        return None
    stock = Counter(orbs.values())
    kept = _remaining_casts(orbs, [], books)
    reserve_volley = bool(battle.get("reserve_volley") and kept["heavySoulVolley"])
    spare = _spare_orbs(orbs, books, reserve_volley=reserve_volley)
    protected = RECOVERY_SPELLS | {"jackMask", "burst"}
    options = []
    for row in battle.get("orb_previews") or ():
        slots = row.get("slots") or [row.get("slot")]
        if (not len(chosen) < len(slots) <= limit or slots[:len(chosen)] != chosen
                or len(orbs) - len(slots) < 3 or len(set(slots)) != len(slots)
                or any(i not in orbs for i in slots) or not _safe(row)
                or row.get("battleEnds") is not True or _damage(row) < enemy.get("hp", 0)
                or row.get("remainingHp", 0) < max(1, baseline.get("remainingHp", 0))):
            continue
        spent = Counter(orbs[i] for i in slots)
        duplicate = len(slots) == 1 and stock[orbs[slots[0]]] > 1
        if not spent <= spare and (not duplicate or reserve_volley):
            continue
        left = _remaining_casts(orbs, slots, books)
        if any(left[name] < kept[name] for name in protected):
            continue
        # The general reserve packs every possible large spell. A duplicate
        # can still be free when the next two casts of every core recipe,
        # Queen's partial set and the strongest burst all remain available.
        if not spent <= spare and not kept <= left:
            continue
        # Prefer duplicates so the next pickup can complete a new recipe.
        excess = min(spare[k] - n for k, n in spent.items())
        options.append(((len(slots), -excess, -row["remainingHp"]), slots, row))
    if options:
        _, slots, row = min(options, key=lambda item: item[0])
        return f"orb{slots[len(chosen)]}", row
    return None


def _swap_last_orb(
    original: dict, previews: list, orbs: dict, books: dict, target: int, *, spare: Counter | None = None
) -> dict:
    """Improve a spare cast without changing its prefix, cost or important reserves."""
    slots = original["slots"]
    if len(slots) > 1 and (original.get("recipe") or tuple(orbs[i] for i in slots) in books):
        return original
    best = original
    best_rank = min(target, _damage(original)), original["remainingHp"]
    reserve = None
    for row in previews:
        other = row.get("slots")
        if (not other or len(other) != len(slots) or other[:-1] != slots[:-1]
                or other[-1] not in orbs or other[-1] in slots or not _safe(row)
                or row.get("remainingHp", 0) < original["remainingHp"]
                or row.get("orbWardAfter", 0) > original.get("orbWardAfter", 0)):
            continue
        if spare is not None and not Counter(orbs[i] for i in other) <= spare:
            continue
        rank = min(target, _damage(row)), row["remainingHp"]
        if rank <= best_rank:
            continue
        if reserve is None:
            reserve = _remaining_casts(orbs, slots, books)
        if reserve <= _remaining_casts(orbs, other, books):
            best, best_rank = row, rank
    return best


def _hold_single(
    enemy: dict, current: dict, cast: dict, hp: int, maximum: int, color: str, books: dict
) -> bool:
    """Save the last orb when ordinary hits can build a stronger combination."""
    basic = _damage(current)
    return (basic > 0 and enemy.get("hp", 0) > 6 * basic
            and hp * 3 > maximum and current.get("loss", 0) * 4 < hp
            and not current.get("exposed") and not current.get("charged")
            and not current.get("extra") and not enemy.get("orbWard")
            and not current.get("requiresOrbs") and not _finishes(cast, enemy["hp"])
            and _damage(cast) <= 3 * basic
            and cast.get("remainingHp", 0) <= current.get("remainingHp", hp)
            and any(2 <= len(seq) <= 3 and color in seq for seq in books))


def _build_combo(
    enemy: dict, player: dict, slash: dict, orbs: dict, books: dict, single: int
) -> bool:
    """Build a small pool for three-orb spells while ordinary strikes are still safe."""
    hp, maximum = player.get("hp", 0), player.get("max_hp", 0)
    basic = _damage(slash)
    if (not 0 < len(orbs) <= 4 or (player.get("orbCapacity") or 0) < 8
            or not _safe(slash) or not 0 < basic < single
            or enemy.get("hp", 0) <= max(24 * basic, 9 * single)
            or hp * 3 < 2 * maximum or not maximum or 2 * slash.get("remainingHp", 0) <= maximum
            or slash.get("loss", 0) * 7 > hp or slash.get("extra") or slash.get("exposed")
            or slash.get("requiresOrbs") or enemy.get("orbWard") or enemy.get("mirrorsLeft")
            or slash.get("stance") in ("ritual", "finale")):
        return False
    colors = set(orbs.values())
    return any(len(seq) == 3 and colors.intersection(seq) for seq in books)


def _attack(
    battle: dict, orbs: dict, chosen: list[int], current: dict, player: dict
) -> tuple[str, dict] | None:
    """Follow the best legal recipe prefix, one visible tap per snapshot."""
    enemy = battle.get("enemy") or {}
    target = enemy.get("hp", 0)
    encore = _owl_encore(enemy)
    if encore:
        target = max(1, target - (enemy.get("maxHp") or target) // 2)
    hp, maximum = player.get("hp", 0), player.get("max_hp", 0)
    action = ("turn.enchanted" if chosen else "turn.slash", current) if current else None
    if not orbs:
        return action
    # Save orbs on easy fights. Exposure lasts one hit, so use a lower
    # estimate for the following attacks and allow for normal retaliation.
    # Selecting an orb replaces the slash tab. Keep the same baseline when
    # pricing a partially selected recipe, even if its first orb is weak.
    baseline = battle.get("slash_preview") if chosen else None
    if baseline is None:
        baseline = current
    elif not _safe(baseline):
        baseline = {}
    basic = _damage(baseline)
    boss = _boss(enemy, baseline or current)
    capacity = player.get("orbCapacity") or 0
    books = _books(player)
    ward = enemy.get("orbWard", 0)
    needs_orbs = baseline.get("requiresOrbs") or (ward > 0 and (target <= ward or basic <= 0))
    conserve = (not boss and basic > 0 and hp * 3 > maximum
                and not ward and not baseline.get("requiresOrbs"))
    if target > 0 and conserve:
        following = max(1, basic * 2 // 3) if baseline.get("exposed") else basic
        replies = max(0, (target - basic + following - 1) // following)
        defense = (player.get("stats") or player).get("def", 0)
        loss = max(baseline.get("loss", 0), enemy.get("atk", 0) - defense, 1)
        if replies <= 4 and replies * loss <= hp // 6:
            if capacity and len(orbs) >= capacity and (not chosen or "slash_preview" in battle):
                if current and _finishes(current, target):
                    return action
                if quick := _quick_finish(battle, orbs, chosen, books, baseline, replies):
                    return quick
            if not chosen:
                return action
        conserve = replies * loss <= hp // 3
    # The native list also includes maximum-size same-color and mixed casts.
    # A cast may match a book even if a duplicate preview was omitted.
    previews = battle.get("orb_previews") or ()
    strength = (player.get("stats") or player).get("atk", 0)
    # The last bosses resist most spells. Price an orb by the observed single
    # hits against this particular target, capped by the ordinary attack stat.
    singles = [row.get("total", 0) for row in previews if row.get("slot") is not None]
    single = sum(singles) // len(singles) if singles else strength
    # In a long fight, casting each drop separately can cost more turns
    # than building a triple. Re-evaluate after every drop and spend at five.
    build = (boss and not chosen and not encore and bool(singles)
             and _build_combo(enemy, player, baseline, orbs, books, single))
    orb_cost = 0 if needs_orbs else max(strength // 10, min(strength, single) // 2)
    long_fight = boss and target > 4 * max(1, strength)
    resistant = boss and bool(singles) and max(singles) * 4 < strength
    physical_hp = baseline.get("remainingHp", hp - baseline.get("loss", 0))
    recovering = (physical_hp > hp and physical_hp * 8 > maximum
                  and (enemy.get("regenTurns") or baseline.get("bannerTurns")))
    # A full bag blocks further elemental drops. Against the spirits a
    # sustained heal can save several turns of retaliation even when the
    # spell itself does very little damage. Do not overwrite active healing.
    crowded = (resistant and long_fight and 0 < hp < maximum and physical_hp < hp
               and capacity >= 5 and len(orbs) >= capacity - 2 and not ward and not encore
               and not enemy.get("regenTurns") and not baseline.get("bannerTurns")
               and not any(baseline.get(k) for k in ("exposed", "charged", "extra"))
               and baseline.get("stance") != "finale")
    # With no dark or lightning a full bag can lock out Jack for dozens of
    # attacks. Use a spare Banner once its first pulse fits, leaving enough
    # light and ice for a second Banner and the next lightning drop.
    open_for_drop = clear_ice = spare_dance = False
    if (crowded and len(orbs) == capacity and target > 12 * basic > 0
            and hp * 12 <= 11 * maximum and not enemy.get("doubleUses") and not enemy.get("doubleTurns")):
        stock = Counter(orbs.values())
        open_for_drop = (stock["light"] >= 5 and stock["ice"] >= 3
                         and not (stock["dark"] and stock["lightning"]))
        # A full mixed bag can also stall for dozens of swings. Spend one
        # Dance if two more and the other two colors of Jack will remain.
        # Only an actual healing forecast can justify giving up the swing.
        spare_dance = (min(stock["ice"], stock["fire"]) >= 3 and stock["lightning"] >= 4
                       and bool(stock["light"]) != bool(stock["dark"])
                       and ("lightning", "light", "dark") in books)
        # A full pack of ice can lock out both Dance and Jack for an
        # entire spirit fight. Block a hit while making room for four
        # drops. Keep two of Jack's colors for the next missing drop.
        clear_ice = (stock["ice"] >= 8 and 3 * stock["ice"] >= 2 * capacity
                     and stock["lightning"] > 0 and not stock["fire"]
                     and bool(stock["dark"]) != bool(stock["light"])
                     and hp * 3 > maximum and baseline.get("loss", 0) > 0)
    # Only the native forecast can establish a free swing. Some enemies still
    # deal minimum damage at high defense. A small hit fully offset by this
    # turn's healing is also acceptable, provided health isn't already low.
    steady = (boss and not resistant and not encore and not ward and not needs_orbs
              and basic > 0 and hp * 3 >= 2 * maximum > 0 and physical_hp >= hp
              and "remainingHp" in baseline
              and baseline.get("loss", 0) * 40 <= maximum
              and not any(baseline.get(k) for k in ("exposed", "charged", "extra"))
              and baseline.get("stance") not in ("ritual", "finale")
              and (not chosen or "slash_preview" in battle))
    budget = _boss_spares(orbs, books) if steady else None
    # A nearly full bag can accept few new drops. A local orb tap takes a
    # fraction of a regular turn. Price the cast animation and taps separately.
    crowded_bag = 3 * len(orbs) >= 2 * capacity
    early_mask = resistant and target >= 8 * basic and len(orbs) >= 9 and 2 * len(orbs) >= capacity
    stocked = (boss and not encore and not ward and not needs_orbs and basic > 0
               and capacity >= 6 and (crowded_bag or early_mask)
               and hp * 3 > maximum > 0 and not enemy.get("mirrorsLeft")
               and enemy.get("type") != "ashMabel" and not baseline.get("exposed")
               and not baseline.get("charged") and not baseline.get("extra")
               and baseline.get("stance") != "finale" and (not chosen or "slash_preview" in battle))
    # After the first orb tap the UI only returns previews extending the
    # selected prefix. Keep the same allocation while completing the cast.
    banner_ready = stocked and resistant and not baseline.get("bannerTurns") and (
        bool(chosen) or any(row.get("recipe") == "banner" and _safe(row)
                            and row.get("bannerTurns", 0) >= 2 for row in previews)
    )
    meds = player.get("supplies") or {}
    provisioned = (stocked and resistant and long_fight and enemy.get("type") != "abyssEye"
                   and physical_hp * 2 >= maximum and baseline.get("loss", 0) * 6 <= hp
                   and meds.get("tonics", 0) + 2 * meds.get("largeTonics", 0) >= 18)
    surplus = (_burst_stock(orbs, books, banner_ready=banner_ready, provisioned=provisioned)
               if stocked else None)
    spare = _spare_orbs(orbs, books, reserve_volley=battle.get("reserve_volley", False)) if conserve else None
    if spare is not None and not Counter(orbs.get(slot) for slot in chosen) <= spare:
        # The last tap may have exchanged a spare for another color. Keep the
        # original limit so the next snapshot cannot grow it into a bigger cast.
        if current and "slash_preview" in battle:
            return action
        # Continue a cast that was started to survive an otherwise costly turn.
        spare = None

    def burst(row: dict, slots: list[int]) -> int | None:
        if (surplus is None or not slots or len(orbs) - len(slots) < 3
                or row.get("remainingHp", 0) < max(maximum // 3, 2 * row.get("loss", 0), physical_hp - maximum // 20)
                or not Counter(orbs.get(i) for i in slots) <= surplus):
            return None
        hit = min(target, _damage(row))
        book = books.get(tuple(orbs.get(i) for i in slots), {})
        if not crowded_bag and book.get("id") != "jackMask":
            return None
        extra = _followup_damage(book, enemy, basic, hit, target)
        if 10 * (hit + extra) >= basic * (15 + len(slots)):
            return extra
        return None

    def score(row: dict, slots: list[int], extra: int | None) -> tuple:
        damage = _damage(row)
        finish = damage >= target if encore else _finishes(row, target)
        remaining = row.get("remainingHp", hp - row.get("loss", 0))
        gain = remaining - hp
        reserve = 0
        refill = False
        if len(slots) > 1 and not finish:
            book = books.get(tuple(orbs.get(slot) for slot in slots), {})
            damage += _aura_gain(book, enemy, player)
            if gain > 0 and long_fight and not recovering:
                # The confirmed enchanted preview can omit the recipe ID.
                recipe = row.get("recipe") or book.get("id")
                reserve = _future_healing(book, row, enemy, maximum, gain)
                # A no-loss Awakening opens five slots even if the last ice
                # orb is gone and Butterfly Dance can no longer be cast.
                refill = (crowded and hp <= .8 * maximum and (
                    (reserve > 0 and (gain + reserve) * 8 >= maximum)
                    or (len(orbs) >= capacity - 1 and not row.get("loss") and recipe == "awakening")
                ))
                if (open_for_drop and recipe == "banner"
                        and row.get("bannerTurns", 0) >= 2 and gain * 16 >= maximum):
                    refill = True
                if (spare_dance and recipe == "butterflyDance"
                        and len(slots) == 3 and gain * 16 >= maximum):
                    refill = True
        urgent = hp * 3 <= maximum and ((gain + reserve) * 10 >= maximum or hp <= 2 * baseline.get("loss", 0))
        recovery = (maximum > 0 and gain > 0 and not recovering
                    and (refill or urgent or (reserve > 0 and physical_hp * 3 <= maximum and resistant)))
        if (clear_ice and row.get("recipe") == "iceRampart" and len(slots) == 4
                and row.get("loss") == 0 and remaining >= hp):
            recovery = True
        # With heavily resisted magic a modest edge over the displayed slash
        # can vanish on a critical swing. Keep a full cast in reserve and
        # require two swings' damage unless the spell protects HP or cuts a ward.
        worthwhile = (not slots or not resistant or basic <= 0 or ward > 0 or extra is not None
                      or remaining + reserve - physical_hp >= max(1, maximum // 8)
                      or (len(orbs) >= len(slots) + 5 and _damage(row) >= 2 * basic))
        if needs_orbs:
            # Once ordinary swings cannot progress, the native ward change
            # matters even if the displayed HP damage is rounded down to zero.
            worthwhile = _ward_cut(enemy, row) > 0 or _damage(row) > 0
        # Ignore overkill and prefer the cheaper recipe for equal outcomes.
        value = remaining + reserve
        retained = 0
        if finish:
            # A few points of incidental healing should not cost an entire
            # second recipe. At critical HP a substantial drain is valuable.
            value -= len(slots) * max(1, maximum // 25)
            if slots and books and all(i in orbs for i in slots):
                # Among equally safe and equally expensive kills, preserve
                # the last cast of each recovery recipe for a later fight.
                kept = _remaining_casts(orbs, slots, books)
                retained = sum(kept[key] > 0 for key in RECOVERY_SPELLS)
        else:
            value += min(target or damage, damage + (extra or 0))
            if ward:
                # Reward progress toward unlocking the remaining HP, without
                # treating the ward as a second independent health bar.
                value += _ward_cut(enemy, row) * ward // max(ward, target)
        if boss and not finish and len(slots) > 1 and target > damage:
            cost = min(orb_cost, basic // 10) if steady and extra is not None else orb_cost
            value -= (len(slots) - 1) * cost
        survives = not (encore and finish and remaining <= 20 * enemy.get("opening_hit", 0))
        return survives, finish, remaining > 0, recovery, worthwhile, value, -len(slots), retained

    best = score(current, chosen, burst(current, chosen)) if current else None
    # With just three drops, a two-orb recipe can nearly match the plain
    # three-color attack. Compare the same inventory and the same retaliation
    # before relaxing the hold for a pair. Named triples keep their effects.
    mixed = None
    if build and len(orbs) == 3:
        mixed = next((v for v in previews if not v.get("recipe") and _safe(v)
                      and len(v.get("slots") or ()) == 3 and set(v["slots"]) == set(orbs)
                      and tuple(orbs[i] for i in v["slots"]) not in books
                      and not _finishes(v, target)), None)
    for row in previews:
        slots = row.get("slots") or [row.get("slot")]
        if (not _safe(row) or len(slots) <= len(chosen) or slots[:len(chosen)] != chosen
                or any(slot not in orbs for slot in slots[len(chosen):])):
            continue
        # Only a break removes a mirror. A cooldown turn can still be used
        # to heal, but ordinary spells cannot lower the mirrored HP floor.
        if (current and enemy.get("mirrorsLeft") and _damage(row) <= 0
                and row.get("remainingHp", 0) <= current.get("remainingHp", hp)):
            continue
        if (boss and not chosen and len(orbs) == 1 and len(slots) == 1
                and _hold_single(enemy, current, row, hp, maximum, orbs[slots[0]], books)):
            continue
        if (build and len(slots) < 3 and not _finishes(row, target)
                and 4 * _damage(row) <= 5 * single * len(slots)
                and row.get("remainingHp", 0) < physical_hp + max(1, maximum // 20)):
            if not (mixed and len(slots) == 2 and row.get("recipe") and _damage(row) >= 4 * basic
                    and 2 * (_damage(mixed) - _damage(row)) <= basic
                    and row.get("remainingHp", 0) >= mixed.get("remainingHp", hp)):
                continue
        if spare is not None and not Counter(orbs.get(slot) for slot in slots) <= spare:
            continue
        extra = burst(row, slots)
        if extra is None and budget is not None and row.get("remainingHp", 0) <= physical_hp + maximum // 40:
            # Each orb needs a separate tap. Save at least one regular swing
            # per tap, or two if this cast would break the last useful set.
            # Against very large HP pools let efficient bursts spend the set.
            spends_reserve = (len(orbs) - len(slots) < 3
                              or not Counter(orbs.get(i) for i in slots) <= budget)
            rate = 2 if spends_reserve and target <= 12 * basic else 1
            if min(target, _damage(row)) < basic * (1 + rate * len(slots)):
                continue
        candidate = score(row, slots, extra)
        if best is None or candidate > best:
            action = f"orb{slots[len(chosen)]}", row
            best = candidate
    if (spare is not None and action and action[0].startswith("orb") and target > 0
            and action[1].get("slots") and action[1].get("remainingHp", 0) > 0
            and not _finishes(action[1], target) and not baseline.get("extra")
            and not enemy.get("mirrorsLeft")):
        row = _swap_last_orb(action[1], previews, orbs, books, target,
                             spare=spare if battle.get("reserve_volley") else None)
        action = f"orb{row['slots'][len(chosen)]}", row
    if not boss and action and battle.get("ration_orbs"):
        return economical_cast(battle, orbs, chosen, current, player, books, action, spare)
    return action


def _last_resort(modes: dict) -> str | None:
    # A displayed lethal evade still has a chance to dodge. If it is on
    # cooldown, prefer an attack that could crit over a guaranteed fatal block.
    for name in _TURN_MODES:
        row = modes.get(name) or {}
        if row.get("lethal") and not row.get("error") and not row.get("unavailable"):
            return name
    return None


def _living_spirit(controls: set[str]) -> str | None:
    return next((button for button in ("ash.sleepGod", "ash.lakeGod", "ash.blackGoat")
                 if button in controls), None)


def choose_battle(s: dict) -> str | None:
    """Select a single action. Re-read after every tap, including orb selection."""
    ui = s.get("ui") or {}
    battle = s.get("battle") or {}
    if (not battle or ui.get("busy") or ui.get("playback") or ui.get("pending_turn")
            or ui.get("moving") or ui.get("animation")):
        return None
    controls = set(ui.get("controls") or ())
    player = s.get("player") or {}
    enemy = battle.get("enemy") or {}
    progress = s.get("progress") or {}
    modes = (s.get("preview") or {}).get("modes") or {}
    supplies = _supplies(player, enemy, modes)
    if ui.get("confirming") or "confirmTurn" in controls:
        # Session:turn requests confirmation only for a lethal move. Recheck
        # the new snapshot so a dialog left open by a player is safe to resume.
        alternative = (battle.get("chosen") or any(_safe(modes.get(k)) for k in _TURN_MODES)
                       or any(_safe(row) for row in battle.get("orb_previews") or ()))
        if not alternative:
            if supplies and "turnItems" in controls:
                return "turnItems"
            if ("confirmTurn" in controls and not supplies and ui.get("confirm")
                    and ui["confirm"] == _last_resort(modes)):
                return "confirmTurn"
        return next((b for b in ("cancelTurn", "turnClose") if b in controls), None)
    if ui.get("menu") == "inventory":
        return _inventory_control(ui, controls, supplies)
    # Portal challenges and opening dialogue keep rendering the orb slots
    # behind the foreground choices until the fight can actually begin.
    if (s.get("scene") != "battle" or not modes or ui.get("menu") or ui.get("choices")
            or modes.get("slash", {}).get("error") == "owlActs"
            or ui.get("storyBeat") or ui.get("opening") or ui.get("dialogId")
            or not any(button.startswith("turn.") for button in controls)):
        return None
    visible = {name: row for name, row in modes.items() if "turn." + name in controls}
    available = {name: row for name, row in visible.items() if _safe(row)}
    chosen = [row["value"] for row in battle.get("chosen") or () if "value" in row]
    orbs = _orb_controls(player, controls)
    hp = player.get("hp", 0)
    displayed = modes.get("enchanted" if chosen else "slash") or {}
    stance = displayed.get("stance") or (battle.get("slash_preview") or {}).get("stance")
    if enemy.get("type") == "ashMabel" and stance == "finale":
        # On rounds 8 and 9 of each cycle an attack triggers a billion-point
        # counter. Passing these turns advances the cycle without triggering it.
        if chosen and f"orb{chosen[-1]}" in controls:
            return f"orb{chosen[-1]}"
        spirit = _living_spirit(controls)
        if spirit:
            return spirit
        passes = [k for k in ("defend", "evade") if k in available]
        if passes:
            return "turn." + max(passes, key=lambda k: available[k].get("remainingHp", 0))
    if chosen:
        if progress.get("magicGuidePending") and "enchanted" in available:
            return "turn.enchanted"
        attack = _attack(battle, orbs, chosen, available.get("enchanted", {}), player)
        if attack:
            return attack[0]
        # An invalid or lethal recipe can be undone one slot at a time.
        undo = f"orb{chosen[-1]}"
        return undo if undo in controls else None

    if progress.get("magicGuidePending") and orbs:
        previews = battle.get("orb_previews") or ()
        legal = [r["slot"] for r in previews if r.get("slot") in orbs and _safe(r)]
        if not previews and enemy.get("orbLessonGuard"):
            legal = list(orbs)
        if legal:
            slot = max(legal, key=lambda slot: orbs[slot] == enemy.get("weakness"))
            return f"orb{slot}"

    slash = available.get("slash", {})
    target_hp = enemy.get("hp", 0)
    if (supplies and supplies[0] in _TONICS and "inv.battle" in controls
            and _owl_needs_heal(player, enemy, modes.get("slash", {}))):
        return "inv.battle"
    if slash and (_finishes(slash, target_hp) or
                  (progress.get("slashGuidePending") and not progress.get("kills")) or
                  (enemy.get("breakGuideFollowUp") and enemy.get("exposed"))):
        return "turn.slash"

    interrupt = available.get("break", {})
    bonus = displayed.get("extra") or enemy.get("wineTurn") == "ready"
    breakable = interrupt.get("interrupt") or interrupt.get("stance") in ("guard", "charge")
    if interrupt and (enemy.get("mirrorsLeft") or (not bonus and breakable)):
        # A full bag cannot receive the orb from a break. A confirmed
        # single-orb kill skips the exposed follow-up and frees one slot.
        if (not _boss(enemy, displayed) and not enemy.get("orbWard") and not enemy.get("mirrorsLeft")
                and not progress.get("breakGuidePending") and not enemy.get("breakGuideFollowUp")
                and not _finishes(interrupt, target_hp) and len(orbs) == player.get("orbCapacity")
                and (quick := _quick_finish(battle, orbs, [], _books(player), interrupt, 1))):
            return quick[0]
        if not _risky_break(enemy, displayed, interrupt):
            return "turn.break"
        # Prefer a surviving cast, potion or defensive turn. Keep the
        # probabilistic break as a fallback if every other move is fatal.
        available.pop("break")
    if enemy.get("mirrorsLeft"):
        # The old king locks his last 1% HP until six breaks have landed.
        # Spend the intervening cooldown turns on healing or damage reduction.
        if supplies and "inv.battle" in controls:
            return "inv.battle"
        if "defend" in available and (not slash or available["defend"].get("loss", 0) <= slash.get("loss", 0)):
            return "turn.defend"
        if slash:
            return "turn.slash"

    attack = _attack(battle, orbs, chosen, slash, player)
    if attack and _finishes(attack[1], target_hp):
        return attack[0]

    # The arena only exposes living summons. Removing them suppresses their
    # individual counters and defeating all three makes Mabel concede.
    if enemy.get("type") == "ashMabel" and (spirit := _living_spirit(controls)):
        return spirit

    if attack:
        after = attack[1].get("remainingHp", 0)
        # A tiny drain at zero HP may leave Requiem expiring within one hit.
        emergency = (after <= max(player.get("max_hp", 0) // 8, 2 * displayed.get("loss", 0))
                     and attack[1].get("songLeft", 0) <= 1)
        if bonus or (after > hp and not emergency):
            return attack[0]
        if emergency and supplies and supplies[0] in _TONICS and "inv.battle" in controls:
            if modes[supplies[0]].get("remainingHp", 0) > after:
                return "inv.battle"
    # Take a low-health refill on a quiet turn before the next boss move.
    # Keep the exposed hit for a spell while the enemy's guard is down.
    free_heal = (supplies and supplies[0] in _TONICS and
                 not slash.get("exposed") and not modes[supplies[0]].get("loss", 0))
    if (supplies and "inv.battle" in controls and
            (not attack or attack[0] == "turn.slash" or free_heal
             or supplies[0] in ("rabbitWatch", "starOrbBox") or hp <= 2 * attack[1].get("loss", 0))):
        return "inv.battle"
    if attack:
        action, row = attack
        if (row.get("charged") and row.get("loss", 0) > hp // 3 and "defend" in available
                and available["defend"].get("loss", 0) < row["loss"]):
            return "turn.defend"
        return action
    if available:
        # Sealed attacks or an exhausted ward can leave only defensive turns.
        return "turn." + max(available, key=lambda name: available[name].get("remainingHp", 0))
    if interrupt:
        return "turn.break"
    desperate = _last_resort(visible)
    return "turn." + desperate if desperate else None
