"""Choose the next Winter Tower board target, leaving movement to the native UI."""
from __future__ import annotations

from collections import Counter
from heapq import heappop, heappush


_WALK_ON = {'key', 'gem', 'orb', 'potion', 'orbCase', 'soulFragment', 'up', 'down'}
_UPGRADES = {'gem', 'orbCase', 'soulFragment', 'gearDrop', 'goldChest', 'sealedChest'}
_VENDORS = {'merchant', 'polarBear', 'mabelRest', 'livia', 'whiteCrow'}


def _forge_ready(player: dict) -> bool:
    weapon = next((row for row in player.get('equipped') or () if row.get('key') == 'weapon'), {})
    item = weapon.get('item') or {}
    if not weapon.get('value') and not item:
        return False
    return (item.get('forged', 0) < item.get('forgeLimit', 5)
            and player.get('gold', 0) >= item.get('forgeCost', 64))


def _strength(player: dict) -> tuple:
    """Comparable resources at the start of a guardian fight."""
    stats = player.get('stats') or {}
    supplies = player.get('supplies') or {}
    return (
        player.get('hp', 0), player.get('max_hp', 0),
        *(stats.get(k, player.get(k, 0)) for k in ('atk', 'def', 'critChance')),
        *(supplies.get(k, 0) for k in ('tonics', 'largeTonics', 'starOrbBoxes', 'wines', 'watches')),
        len(player.get('orbs') or ()), len(player.get('learned') or ()),
    )


def _guardian_setup(player: dict) -> tuple:
    # Equipment with the same numerical stats can have different combat perks.
    gear = tuple((row.get('key'), row.get('value')) for row in player.get('equipped') or ())
    return gear, _strength(player)


def _track_guardian(s: dict, state: dict) -> None:
    """A failed guardian resets to full HP. Do not retry identical losing setups forever."""
    progress = s.get('progress') or {}
    fight = state.get('fight')
    if fight and (progress.get('dead') or progress.get('deathCount', 0) > state.get('deaths', 0)):
        key, setup = state.pop('fight')
        state.setdefault('failures', {}).setdefault(key, []).append(setup)
    if progress.get('dead'):
        return
    battle = s.get('battle') or {}
    enemy = battle.get('enemy') or {}
    p = battle.get('p')
    if (enemy.get('type') and type(p) is int and 0 <= p < 64
            and (enemy.get('guardian') or enemy.get('portalChallenge'))):
        key = (s['floor'], p, enemy['type'])
        if not fight or fight[0] != key:
            state['fight'] = (key, _guardian_setup(s['player']))
        return
    if not battle:
        state.pop('fight', None)
    for (floor, p, name), failures in state.get('failures', {}).items():
        if floor != s['floor'] or len(failures) < 2:
            continue
        tile = s['map']['tiles'][p]
        portal = tile['kind'] == 'up' and tile.get('base_kind') == 'enemy'
        if tile.get('type') != name and not portal:
            continue
        gear, strength = _guardian_setup(s['player'])
        if any(gear == worn and all(now <= before for now, before in zip(strength, old))
               for worn, old in failures):
            s.setdefault('defer_guardians', {})[p] = name


def _remember_shops(s: dict, state: dict) -> None:
    """Return to a visited vendor only after a material change in buying power."""
    player, ui, floor = s['player'], s.get('ui') or {}, s['floor']
    tiles = s['map']['tiles']
    rows = [row for row in ui.get('choices') or () if isinstance(row, dict)]
    seat = ui.get('inspected')
    if type(seat) is not int:
        seat = next((row[k] for row in rows for k in ('shop', 'returnShop') if type(row.get(k)) is int), None)
    # The root menu and each service page share one visit. Remember the
    # available and visited tabs until the player returns to the board.
    if rows and type(seat) is int and 0 <= seat < len(tiles) and tiles[seat]['kind'] in _VENDORS:
        if state.get('shop_seat') != (floor, seat):
            state['shop_seat'] = (floor, seat)
            state['tabs'], state['visited_tabs'] = [], []
        for row in rows:
            tab = row.get('tab')
            if row.get('shop') is not None and tab and tab not in state['tabs']:
                state['tabs'].append(tab)
        tab = ui.get('service_tab')
        if tab and tab not in state['visited_tabs']:
            state['visited_tabs'].append(tab)
        s['shop_tabs'] = list(state['tabs'])
        s['shop_tabs_visited'] = list(state['visited_tabs'])
    elif not ui.get('purchase') and not ui.get('service_tab'):
        state.pop('shop_seat', None)

    shops = state.setdefault('shops', {})
    weapon = next((row.get('value') for row in player.get('equipped') or ()
                   if row.get('key') == 'weapon'), None)
    keys = player.get('keys') or {}
    supplies = player.get('supplies') or {}
    stock = (bool(keys.get('gold')), bool(keys.get('blue')),
             bool(supplies.get('tonics') or supplies.get('largeTonics')))
    for p, tile in enumerate(tiles):
        kind = tile['kind']
        if kind not in _VENDORS or s['map'].get('terminalRoom'):
            continue
        candy = kind == 'whiteCrow'
        balance = supplies.get('candies', 0) if candy else player.get('gold', 0)
        gear = weapon if kind in ('mabelRest', 'polarBear') else None
        key = (floor, p)
        if ui.get('service_tab') and seat == p:
            shops[key] = (balance, gear, stock)
        if key in shops:
            previous, old_gear, old_stock = shops[key]
            shortage = not candy and balance >= 25 and any(a and not b for a, b in zip(old_stock, stock))
            if balance < previous + (1 if candy else 25) and gear == old_gear and not shortage:
                s.setdefault('visited_shops', []).append(p)


def _restock(s: dict, state: dict) -> None:
    """Use lit camps to shop and upgrade weapons before long guardian fights.

    The guest at depth 22 looks like a merchant but can disappear after
    talking. Stores of one kind share stock, even across different floors.
    """
    floor, board, player = s["floor"], s["map"], s["player"]
    if not board.get("campLit") or state.get("travel") or s.get("sweep"):
        return
    if s.get("battle") or s.get("scene") != "map" or s["ui"].get("service_tab"):
        return
    tiles = board["tiles"]
    stock = player.get("supplies") or {}
    gold = player.get("gold", 0)
    healing = stock.get("tonics", 0) + 2 * stock.get("largeTonics", 0)
    orbs = len(player.get("orbs") or ())
    upgrade = _forge_ready(player)
    exchange = stock.get("candies", 0) >= 49 and not any(
        g.get("value") == "neroShield" for g in player.get("gear") or ())
    trip = state.get("restock")
    if not trip:
        mary = board.get("terminalRoom") == "mary"
        if (floor not in (19, 21) and not mary) or floor != board.get("highest_camp"):
            return
        if gold < 300 and not (upgrade or exchange):
            return
        guardian = any(t.get("guardian") and t["kind"] == "enemy" for t in tiles)
        if not guardian and ((floor != 21 and not mary) or not board.get("gate_ready")):
            return
        # The prison can drop a new unenhanced weapon. Mary's fight itself
        # generates orbs, so use the forge first and avoid needless shopping.
        if mary and not (upgrade or exchange or healing < 18 or (not guardian and orbs < 12)):
            return
        if not guardian and any(t["kind"] == "gearDrop" for t in tiles):
            return  # Pick up and equip the boss weapon before revisiting the forge.
        if any(t["kind"] == "mabelRest" and t["p"] not in (s.get("visited_shops") or ()) for t in tiles):
            return
        phase = (floor, guardian, state.get("deaths", 0))
        attempts = state.setdefault("restocked", set())
        if phase in attempts or (healing >= 18 and orbs >= 12 and stock.get("starOrbBoxes", 0) >= 3
                                 and not (upgrade or exchange)):
            return
        attempts.add(phase)
        trip = state["restock"] = {"home": floor, "away": False, "seen": set(),
                                   "after_king": not guardian, "mary": mary}
    home = trip["home"]
    if floor == home and trip["away"]:
        state.pop("restock")
        return
    if floor != home:
        trip["away"] = True
        trip["seen"].add(floor)
        for t in tiles:
            if t["kind"] not in _VENDORS:
                continue
            if t["kind"] == "mabelRest":
                trip["seen"].update((4, 12))
            if (gold >= 25 or t["kind"] == "whiteCrow") and t["p"] not in (s.get("visited_shops") or ()):
                s["supply_store"] = t["p"]
                return
    choices = s["ui"].get("choices") or ()
    available = {a.get("floor") for row in choices if isinstance(row, dict)
                 and isinstance((a := row.get("action")), dict)
                 and a.get("kind") == "campTravel" and not row.get("disabled")}
    # Prefer the full supply shop, then a separate healer and elemental stock.
    # After the king, the same shops may be sold out. Visit independent
    # light/dark stock first, then fill any remaining slots with elements.
    if trip["mary"]:
        plan = ((10, True), (12, upgrade or healing < 18), (4, upgrade or healing < 18),
                (0, orbs < 12 or healing < 18), (7, orbs < 14))
    elif trip["after_king"]:
        plan = ((0, orbs < 14), (7, orbs < 16), (10, upgrade or healing < 24 or orbs < 15),
                (12, upgrade or healing < 18), (4, upgrade or healing < 18))
    else:
        plan = ((12, True), (4, True), (10, healing < 23 or orbs < 16), (0, orbs < 12), (7, orbs < 14))
    plan = ((14, exchange),) + plan
    for target, needed in plan:
        if available and target not in available:
            trip["seen"].add(target)
        if needed and (target == 14 or gold >= 25) and target not in trip["seen"]:
            s["target_floor"] = target
            return
    if floor != home and (not available or home in available):
        s["target_floor"] = home
    else:
        state.pop("restock")


def prepare_route(s: dict, state: dict) -> None:
    """Remember unfinished floors and plan a single recovery trip per death.

    The runner owns state for one journey. The same travel target must survive
    while walking to the camp and while choosing a destination in its menu.
    """
    board = s.get('map') or {}
    progress = s.get('progress') or {}
    floor = s.get('floor')
    if progress.get('dead') or s.get('scene') == 'death':
        state['saw_death'] = True
        state.pop('restock', None)
    if not isinstance(floor, int) or len(board.get('tiles') or ()) != 64 or not s.get('player'):
        return
    _track_guardian(s, state)
    if progress.get('dead') or s.get('scene') == 'death':
        return
    deaths = progress.get('deathCount', 0)
    deepest = progress.get('deepest', floor)
    highest = board.get('highest_camp', 0)
    camps = state.setdefault('camps', {0})
    if board.get('campLit'):
        camps.add(floor)
    camps.add(highest)
    forges = state.setdefault('forges', set())
    if any(t['kind'] in ('mabelRest', 'polarBear') for t in board['tiles']):
        forges.add(floor)
    unfinished = state.setdefault('unfinished', set())
    # The optional owl prison uses its own late-game reward depth. Its visible
    # chests are not an opportunity to power up for early guardians.
    prison = any(t.get('prisonGate') for t in board['tiles'])
    if not prison and any(
        (t['kind'] in _UPGRADES and not t.get('opened') and type(t.get('guard')) is not int)
        or (t['kind'] == 'altar' and not t.get('used')) for t in board['tiles']
    ):
        unfinished.add(floor)
    else:
        unfinished.discard(floor)

    # A resumed session can already have a nonzero death counter. Its first
    # live snapshot is a baseline, except at the usual depth-1 revival point.
    previous_deaths = state.get('deaths', deaths if floor > 0 else 0)
    state['deaths'] = deaths
    revived = state.pop('saw_death', False) or deaths > previous_deaths
    if revived and floor < deepest:
        state['sweep_to'] = deepest
        state.pop('shops', None)
        # Prefer the earliest remaining stat upgrade. If attached just after a
        # revival, older maps are unknown. Start at the first non-starter camp
        # (depth 3) and revisit the depth-5 forge on the way back.
        remaining = [f for f in unfinished if 0 < f < deepest]
        if deepest >= 5 and _forge_ready(s.get('player') or {}):
            remaining.append(max((f for f in forges if f < deepest), default=4))
        if len(camps) <= 2 and highest >= 2 and deaths == 1:
            destination = 2
        else:
            limit = min(remaining, default=highest)
            destination = max(c for c in camps if c <= limit)
        if floor in (0, highest) and floor != destination and board.get('campLit'):
            state['travel'] = (floor, destination)

    _remember_shops(s, state)
    if floor > state.get('sweep_to', -1):
        state.pop('sweep_to', None)
    if 'sweep_to' in state:
        s['sweep'] = True
    _restock(s, state)
    if 'travel' in state:
        source, destination = state['travel']
        if floor == source:
            choices = (s.get('ui') or {}).get('choices') or ()
            available = [a['floor'] for row in choices if isinstance(row, dict)
                         and isinstance((a := row.get('action')), dict)
                         and a.get('kind') == 'campTravel' and isinstance(a.get('floor'), int)]
            if available:
                camps.update(available)
                if destination not in available:
                    destination = max((c for c in available if c < destination), default=min(available))
                    state['travel'] = (source, destination)
            s['target_floor'] = destination
        else:
            # One transfer only. Walk upward through the previous floors to
            # collect upgrades instead of bouncing between lit camps.
            del state['travel']


def _neighbors(p: int):
    if p >= 8:
        yield p - 8
    if p % 8:
        yield p - 1
    if p % 8 != 7:
        yield p + 1
    if p < 56:
        yield p + 8


def _distance(p: int, q: int) -> int:
    return abs(p // 8 - q // 8) + abs(p % 8 - q % 8)


def _routes(tiles: list, pos: int, scores: dict, losses: dict, hp: int):
    """Find each target's first blocking door or enemy, favoring cheaper battles.

    A clear path always wins over a hypothetical shortcut. Never ask the game
    to cross a blocker. It can only route to the first interaction on a path.
    """
    queue = [(0, 0, pos, None, 0)]
    distance = {pos: 0}
    targets = {}
    while queue:
        cost, steps, p, first, damage = heappop(queue)
        if cost != distance[p]:
            continue
        for q in _neighbors(p):
            anchor = tiles[q].get('anchor', q)
            tile = tiles[anchor]
            if anchor in scores and anchor not in targets:
                targets[anchor] = (steps + 1, first, damage)
            next_cost, blocker, next_damage = cost + 1, first, damage
            if tile['kind'] in ('door', 'enemy'):
                if anchor not in scores:
                    continue
                if blocker is None:
                    blocker = anchor
                if tiles[p].get('anchor', p) != anchor:
                    next_cost += 64 + (100 * losses[anchor] / hp if anchor in losses else 30)
                    next_damage += losses.get(anchor, 0)
            elif not tiles[q].get('can_transit'):
                continue
            if next_cost < distance.get(q, float('inf')):
                distance[q] = next_cost
                heappush(queue, (next_cost, steps + 1, q, blocker, next_damage))
    if pos in scores:
        targets[pos] = (0, None, 0)
    return targets


def _battle_cost(tile: dict, player: dict) -> float:
    """Compare routes using opening risk and estimated later exchanges."""
    strike = (tile.get('preview') or {}).get('modes', {}).get('slash', {})
    if strike.get('battleEnds'):
        return strike.get('loss', 0)
    stats = player.get('stats') or {}
    attack = max(1, stats.get('atk', player.get('atk', 1)) - tile.get('def', 0))
    defense = stats.get('def', player.get('def', 0))
    retaliation = max(0, tile.get('atk', 0) - defense)
    # A native preview also accounts for the enemy's attack art. Avoid
    # extrapolating opening-only effects or a charged blow to every round.
    if strike.get('stance') == 'attack' and not strike.get('charged'):
        attack = max(1, strike.get('total', attack))
        retaliation = strike.get('counter', retaliation)
    remaining = max(0, tile.get('hp', 1) - strike.get('total', attack))
    replies = max(0, (remaining - 1) // attack)
    return strike.get('loss', retaliation if remaining else 0) + replies * retaliation


def _reserve_side_keys(s: dict, scores: dict, losses: dict, doors: dict, reserved: Counter) -> None:
    """Compare optional branches before spending the last key of a color.

    An enemy's gateKey alone is not a guaranteed replacement. A nearby chest
    can otherwise cost the only key for a pair of gems beyond a guardian.
    """
    player = s['player']
    tiles = s['map']['tiles']
    for color, options in doors.items():
        spare = player['keys'][color] - reserved[color]
        if not 0 < spare < len(options):
            continue
        base = {p: v for p, v in scores.items() if p not in options}
        reachable = _routes(tiles, s['pos'], base, losses, player['hp'])
        values = {}
        for door in options:
            unlocked = _routes(tiles, s['pos'], base | {door: scores[door]}, losses, player['hp'])
            gains = unlocked.keys() - reachable.keys()
            # A lever can be off the marked route on generated floors.
            progress = any(tiles[p]['kind'] in ('up', 'lever') for p in gains)
            upgrades = sum(1 for p in gains if tiles[p]['kind'] in _UPGRADES
                           and not (tiles[p].get('chest_key') == color
                                    and tiles[p].get('chest_cost', 0) >= spare))
            values[door] = progress, upgrades
        threshold = sorted(values.values(), reverse=True)[spare - 1]
        for door, value in values.items():
            if value < threshold:
                scores.pop(door)


def _approach_exit(s: dict) -> str | None:
    """Recover from a long walk interrupted by a late clue or reward dialog."""
    board = s['map']
    exit_cell = board.get('exit')
    avoid = s.get('avoid_cells') or ()
    if not board.get('gate_ready') or exit_cell not in avoid or not isinstance(exit_cell, int):
        return None
    tiles = board['tiles']
    nearby = set(_neighbors(exit_cell))
    if s['pos'] in nearby:
        return None
    # Only use an empty approach tile. Never force another fight or key use
    # for a retry, and stop repositioning once the stairs are adjacent.
    spots = {p: 1 for p in nearby if p not in avoid and tiles[p]['kind'] == 'empty'
             and tiles[p].get('can_transit') and not tiles[p].get('decoration')}
    paths = _routes(tiles, s['pos'], spots, {}, s['player']['hp'])
    if not paths:
        return None
    p = min(paths, key=lambda q: (paths[q][0], q))
    s['route_waypoint'] = p
    return f'cell{p}'


def _priorities(s: dict, tiles: list, losses: dict) -> dict[int, float]:
    board = s['map']
    player = s['player']
    hp = player['hp']
    ratio = hp / max(1, player.get('max_hp') or hp)
    avoid = set(s.get('avoid_cells') or ()).union(s.get('defer_guardians') or ())
    route = {p for p in board.get('route') or () if type(p) is int}
    progress = s.get('progress') or {}
    lesson = progress.get('firstOrbLesson') or {}
    opening = board.get('openingLessonRoute') or {}
    taught = lesson.get('stage') == 'taught'
    floor = s.get('floor', board.get('index', 0))
    learning = floor == 0 and bool(opening or lesson) and not taught
    guard_alive = any(t.get('orbLessonGuard') for t in tiles)
    court = board.get('terminalRoom') == 'ash'
    mary = board.get('marySeat')
    # The two squares directly below Mary's room trigger her story and
    # encounter. Only loot on the starting side can help with that fight.
    before_mary = (board.get('terminalRoom') == 'mary' and type(mary) is int
                   and 0 <= mary < len(tiles) and tiles[mary].get('type') == 'worm'
                   and s['pos'] // 8 > mary // 8)
    portal = any(t['kind'] == 'up' and (t.get('base_kind') == 'enemy'
                 or t.get('portalChallenge') == 'waiting') for t in tiles)
    # In a normal revival the first floor's down tile is also the first camp.
    highest = board.get('highest_camp', progress.get('deepest', 0))
    sweep = s.get('sweep', False)
    transfer = s.get('target_floor') is not None or (
        not sweep and floor == 0 and s.get('supply_store') is None and progress.get('deathCount') and highest > floor
    )
    keys = player.get('keys') or {}
    orbs = player.get('orbs') or ()
    elements = [orb['value'] for orb in orbs if isinstance(orb, dict) and orb.get('value')]
    can_replace = len(elements) > len(set(elements))
    reserved = Counter(t.get('color') for p, t in enumerate(tiles) if t['kind'] == 'door'
                       and (t.get('route_lock') or p in route))
    side_doors = {}
    chest_keys = {t['chest_key'] for t in tiles
                  if t.get('chest_key') and t.get('chest_cost') and not t.get('opened')}
    guarded = {t['guard'] for t in tiles if type(t.get('guard')) is int}
    bosses = {board.get(k) for k in ('eyeSeat', 'marySeat', 'dreamSeat')}
    scores = {}
    for p, tile in enumerate(tiles):
        kind = tile.get('interaction') or tile['kind']
        if p in avoid or type(tile.get('guard')) is int or tile.get('anchor', p) != p:
            continue
        if before_mary and p != mary and p // 8 <= mary // 8:
            continue
        if p == s.get('supply_store'):
            scores[p] = 500
            continue
        if transfer and board.get('campLit') and (
            kind == 'campfire' or kind == 'down' and p == board.get('camp_position', board.get('start'))
        ):
            scores[p] = 500
            continue
        # Session.inspect can open a chest, corpse, book, etc. under the hero.
        # Automatic pickups, on the other hand, only run on a movement step.
        if p == s['pos'] and (kind in _WALK_ON or kind == 'rabbitDrop' and tile.get('id') == 'candy'):
            continue
        if tile.get('nordenHole') and not tile.get('holeRead'):
            score = 98
        elif tile.get('decoration') == 'mabelTrace' and not tile.get('traceRead'):
            score = 98
        elif tile.get('decoration') in ('memoryBear', 'greenBear') and not tile.get('read'):
            # The resulting drop can refill orbs for an automatic portal fight.
            score = 180
        elif (board.get('terminalRoom') == 'arena' and not tile.get('searched')
              and tile.get('decoration') in ('courtBrazier', 'courtMourner')):
            score = 130
        elif tile.get('cellarProp') == 14 and not tile.get('drained'):
            score = 185
        elif kind in ('empty', 'wall', 'unknown', 'emmaRemnant', 'down'):
            continue
        elif kind == 'up':
            # A waiting portal guardian is presented as stairs. The stair
            # click itself starts the encounter before gateReady becomes true.
            if (court and not progress.get('rushCleared')) or learning or guard_alive:
                continue
            if not board.get('gate_ready', board.get('gateOpen')) and not (
                board.get('gateOpen') and (portal or floor == 1 and board.get('emmaFound'))
            ):
                continue
            score = 92
        elif kind == 'lever':
            if board.get('gateOpen') or board.get('lever_guarded') or learning or guard_alive:
                continue
            # With a waiting portal guardian, merely passing the landing after
            # pulling the lever starts combat. Shop and gather upgrades first.
            score = 92 if portal else 190
        elif kind == 'door':
            key = tile.get('available_key')
            main_door = tile.get('route_lock') or p in route
            if not key or (tile.get('prisonGate') and not main_door):
                continue
            exchange = key == 'gold' and tile.get('keyExchange') and tile.get('spareKeyOrigin') is not None
            if not main_door and not exchange and keys.get(key, 0) <= reserved[key]:
                continue
            if not main_door and not exchange:
                side_doors.setdefault(key, []).append(p)
            score = 94 if main_door else (102 if sweep else 32)
        elif kind == 'enemy':
            cost = losses[p]
            score = 84 - min(75, 70 * cost / max(hp, 1))
            # Collect cheap permanent gains on the first climb too. Be more
            # willing to clear side rooms when deliberately resupplying.
            if not tile.get('guardian') and cost < (.65 if sweep else .30) * hp:
                score = max(score, 105)
            if tile.get('orbLessonGuard') or p == opening.get('guard') or p in bosses:
                score += 48 if not learning else -75
            if p in guarded or p in route:
                score += 16
            # A returnKey grants a blue key independently of the normal drop.
            drops = {'blue'} if tile.get('returnKey') else set()
            key = tile.get('gateKey') or ('blood' if tile.get('type') == 'knight' else None)
            if (key and not tile.get('noKeyDrop') and not (floor == 2 and key == 'blood')
                    and not (key == 'blue' and tile.get('deferMasterKey'))):
                drops.add(key)
            if any(keys.get(k, 0) < reserved[k] for k in drops):
                score += 30
            elif any(k in chest_keys and keys.get(k, 0) == reserved[k] for k in drops):
                score += 23
            if tile.get('type') == 'yellowSoul':
                score += 26
            if cost >= hp:
                score -= 80
        elif kind == 'gem':
            score = 240
        elif kind in ('key', 'book', 'gearDrop', 'orbCase', 'soulFragment'):
            score = 220
        elif kind == 'orb':
            if len(orbs) >= player.get('orbCapacity', 999) and not learning:
                # The replacement menu can exchange a duplicate for a missing
                # element. Skip all other full-bag prompts.
                if not can_replace or not tile.get('element') or tile['element'] in elements:
                    continue
            score = 250 if learning and p == opening.get('orb') else 160
        elif kind in ('fallenHero', 'bloodWriting', 'karlLetter', 'storyDiary', 'lievBear',
                      'nordenWatch', 'rabbitDrop', 'bearDrop'):
            if tile.get('searched') or tile.get('read') or tile.get('writingRead'):
                continue
            # The watch on depth 11 requires the rabbit key from depth 21.
            if kind == 'nordenWatch' and progress.get('deepest', floor) < 20:
                continue
            score = 225 if tile.get('bloodKey') else 175
        elif kind == 'potion':
            if ratio >= 1:
                continue
            score = 215 if ratio < .55 else (113 if ratio < .8 or board.get('gate_ready') or portal else 26)
        elif kind == 'spring':
            if (ratio >= .8 or tile.get('used') or tile.get('spring_remaining', 1) < 1
                    or player.get('gold', 0) < tile.get('spring_cost', 1)):
                continue
            score = 155 if ratio < .55 else 97
        elif kind == 'campfire':
            if board.get('campLit'):
                continue
            score = 185
        elif kind in ('woodChest', 'goldChest', 'sealedChest'):
            if tile.get('opened'):
                continue
            key = tile.get('chest_key')
            count = tile.get('chest_cost', 0)
            if count and keys.get(key, 0) < reserved[key] + count:
                continue
            score = 140 if not count else 105
        elif kind == 'livia' and learning:
            score = 270
        elif kind == 'mabelRest' and court and not progress.get('arrivedByTrain'):
            # Talk before the trial and again after it to leave the cellar.
            score = 125
        elif kind in _VENDORS:
            if p in (s.get('visited_shops') or ()):
                continue
            score = 96 if tile.get('fifthVisit') or player.get('gold', 0) >= 20 else 30
            if kind in ('mabelRest', 'polarBear') and _forge_ready(player):
                score = 125
            if kind == 'whiteCrow' and (player.get('supplies') or {}).get('candies'):
                score = 135
        elif kind == 'altar':
            if tile.get('used'):
                continue
            supplies = player.get('supplies') or {}
            tonics = supplies.get('tonics', 0) + supplies.get('largeTonics', 0)
            if sweep and ratio >= .5 and (tonics or player.get('gold', 0) >= 90):
                score = 116
            elif ratio >= .6 and tonics >= 2:
                score = 95
            else:
                continue
        elif kind == 'doll':
            # Once kicked its pickup option is the doll shield.
            score = 140 if tile.get('kicked') else 96
        elif kind in ('mabel', 'ironMaiden', 'sanctumClot'):
            if board.get('terminalRoom') == 'blood' and kind in ('mabel', 'ironMaiden'):
                # Before the rescue, Mabel only replays the arrival dialog
                # and the maiden has no break action. Let the eye fight run.
                if any(t.get('type') == 'abyssEye' for t in tiles):
                    continue
            score = 146
        else:
            score = 68
        scores[p] = score
    _reserve_side_keys(s, scores, losses, side_doors, reserved)
    return scores


def _fast_candidates(s: dict, targets: dict, candidates: dict, losses: dict) -> dict:
    """Keep the first interaction on each exit path and useful supplies along it."""
    board, player = s['map'], s['player']
    tiles = board['tiles']
    route = set(board.get('route') or ())
    goals = set()
    hp = player['hp']
    for p, (_, _, damage) in targets.items():
        t = tiles[p]
        if t['kind'] in ('up', 'lever') or (
            t.get('guardian') and not t.get('prisonLord') and not board.get('gate_ready')
            and (p in route or p == board.get('dreamSeat') or board.get('boss_guards_gate'))
        ):
            goals.add(p)
        elif t['kind'] == 'campfire' and damage <= .25 * hp:
            # A short fight can unlock a full heal and a later return trip.
            goals.add(p)
    if not goals:
        # A missing key, scripted visit or unmarked switch can hide the whole
        # path. Use the ordinary exploration policy until it becomes reachable.
        return candidates
    keep = {p if targets[p][1] is None else targets[p][1] for p in goals}
    hurt = hp < .7 * (player.get('max_hp') or hp)
    danger = (board.get('boss_guards_gate') or any(losses.get(p, 0) >= .35 * hp for p in keep)
              or any(t.get('guardian') or t.get('base_kind') == 'enemy' for t in tiles
                     if not t.get('prisonLord')))
    stock = player.get('supplies') or {}
    healing = stock.get('tonics', 0) + 2 * stock.get('largeTonics', 0)
    floor = s.get('floor', 0)
    low_healing = healing < (18 if floor >= 19 else 10 if floor >= 12 else 6)
    low_orbs = len(player.get('orbs') or ()) < min(6, player.get('orbCapacity') or 6)
    locks = Counter(t.get('color') for p, t in enumerate(tiles) if t['kind'] == 'door'
                    and (t.get('route_lock') or p in route))
    missing = locks - Counter(player.get('keys') or {})
    for p in candidates:
        t = tiles[p]
        kind = t.get('interaction') or t['kind']
        steps = targets[p][0]
        # Count the actual walk to the pickup, then estimate the remaining
        # distance to the objective. Allow one square out and back.
        nearby = steps <= 2 or any(steps + _distance(p, q) <= targets[q][0] + 2 for q in goals)
        if kind in ('gearDrop', 'mabel') or t.get('fifthVisit'):
            keep.add(p)
        elif kind == 'mabelRest' and board.get('campLit'):
            # Late-game resupply only starts after checking the local shop.
            keep.add(p)
        elif kind in ('potion', 'spring') and (hurt or danger or nearby):
            keep.add(p)
        elif kind in ('key', 'bloodWriting') and (nearby or t.get('bloodKey') or t.get('color') in missing):
            keep.add(p)
        elif kind in ('gem', 'orbCase', 'soulFragment', 'book') and (nearby or danger):
            keep.add(p)
        elif kind in ('orb', 'bearDrop') and (nearby or (danger and low_orbs)):
            keep.add(p)
        elif kind == 'goldChest' and nearby and p in route:
            keep.add(p)
        elif kind in ('mabelRest', 'polarBear') and _forge_ready(player):
            keep.add(p)
        elif kind == 'whiteCrow':
            if stock.get('candies', 0) >= 49:
                keep.add(p)
        elif kind in _VENDORS and (hurt or missing or low_healing or (danger and low_orbs)):
            keep.add(p)
        elif t.get('decoration') == 'mabelTrace' or t.get('orbLessonGuard'):
            keep.add(p)
    return {p: rank for p, rank in candidates.items() if p in keep} or candidates


def _favor_rewards(s: dict, targets: dict, candidates: dict, losses: dict) -> None:
    """Promote affordable branches without admitting any previously excluded doors."""
    tiles, player = s['map']['tiles'], s['player']
    hp = player['hp']
    maximum = player.get('max_hp') or hp
    stock = player.get('supplies') or {}
    reserve = .4 if stock.get('tonics') or stock.get('largeTonics') else .55
    if any(t.get('guardian') or t.get('base_kind') == 'enemy' for t in tiles):
        reserve = max(reserve, .55)
    budget = min(.5 * hp, hp - reserve * maximum)
    if budget < 0:
        return
    for p, (_, blocker, damage) in targets.items():
        first = p if blocker is None else blocker
        if first not in candidates or damage + losses.get(p, 0) > budget:
            continue
        if any(tiles[q].get('guardian') or tiles[q].get('prisonLord') or tiles[q].get('prisonGate')
               for q in (first, p)):
            continue
        kind = tiles[p]['kind']
        if kind in ('goldChest', 'sealedChest', 'woodChest'):
            priority = 195 if blocker is None and hp >= .7 * maximum else 145
        elif kind == 'enemy':
            priority = 112
        elif blocker is not None and (kind in _UPGRADES or kind in (
                'book', 'key', 'bearDrop', 'rabbitDrop', 'bloodWriting', 'fallenHero')):
            priority = 120
        else:
            continue
        score, steps, order = candidates[first]
        candidates[first] = max(score, priority), steps, order


def choose_route(s: dict) -> str | None:
    """Select one reachable event. Always replan after the UI finishes moving."""
    tiles = (s.get('map') or {}).get('tiles') or []
    pos = s.get('pos')
    hp = (s.get('player') or {}).get('hp', 0)
    if len(tiles) != 64 or not isinstance(pos, int) or not 0 <= pos < 64 or hp <= 0:
        return None
    losses = {p: _battle_cost(t, s['player']) for p, t in enumerate(tiles) if t['kind'] == 'enemy'}
    scores = _priorities(s, tiles, losses)
    deferred = s.get('defer_guardians') or {}
    targets = _routes(tiles, pos, scores, losses, hp)
    # Prefer branches leading to a switch, exit, or stat boost over dead ends.
    # Count the best reward only, so a cluster of incidental loot cannot turn
    # a lethal encounter into an attractive one.
    bonus = {}
    for p, (_, blocker, damage) in targets.items():
        if blocker is None:
            continue
        kind = tiles[p]['kind']
        if kind in ('up', 'lever'):
            value = 55
        elif kind in _UPGRADES or kind in ('book', 'key', 'woodChest'):
            # Spend spare keys on permanent gains when the entire detour is
            # affordable. The door itself has a lower base score than a fight.
            value = (78 if tiles[blocker]['kind'] == 'door' else 47) - 30 * damage / hp
        else:
            value = scores[p] / 7
        bonus[blocker] = max(bonus.get(blocker, 0), value)
    candidates = {p: (scores[p] + bonus.get(p, 0), -steps, -p)
                  for p, (steps, blocker, _) in targets.items() if blocker is None}
    exit_cell = s['map'].get('exit')
    if exit_cell in deferred and tiles[exit_cell]['kind'] == 'up' and s['map'].get('gateOpen'):
        # RunActions starts a portal encounter on *any* step beside the
        # stairs. The native UI chooses among equal-length paths. Keep only
        # trips too short to possibly pass a landing before resupplying.
        for p in list(candidates):
            if any(_distance(pos, q) + _distance(q, p) <= targets[p][0] for q in _neighbors(exit_cell)):
                del candidates[p]
    if not candidates:
        if deferred:
            s['blocked_guardian'] = next(iter(deferred.values()))
            return None
        return _approach_exit(s)
    # Keep the proven tutorial, recovery, resupply and scripted finale routes
    # in every mode. Both alternatives only rank already legal interactions.
    strategy = s.get('strategy', 'balanced')
    if (strategy in ('fast', 'rewards') and not deferred and not s.get('sweep')
            and s.get('target_floor') is None and s.get('supply_store') is None
            and not s['map'].get('terminalRoom') and not s['map'].get('openingLessonRoute')
            and not (s.get('floor') == 0 and (s.get('progress') or {}).get('firstOrbLesson'))):
        if strategy == 'fast':
            candidates = _fast_candidates(s, targets, candidates, losses)
        else:
            _favor_rewards(s, targets, candidates, losses)
    return f"cell{max(candidates, key=candidates.get)}"
