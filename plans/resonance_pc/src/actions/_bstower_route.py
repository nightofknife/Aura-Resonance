"""Choose the next Winter Tower board target, leaving movement to the native UI."""
from __future__ import annotations

from collections import Counter
from heapq import heappop, heappush
from typing import NamedTuple

from ._bstower_events import (
    NERO_SHIELD_PRICE, final_room_cleared, forge_ready, ground_orb_trade, needs_nero_shield, orb_shortage,
)
from ._bstower_reserve import opening_spell_cost, ration_orbs, recovery_casts
from ._bstower_supply import camp_choices, continue_trip, observe_camps, start_trip


_WALK_ON = {'key', 'gem', 'orb', 'potion', 'orbCase', 'soulFragment', 'up', 'down'}
_VENDORS = {'merchant', 'polarBear', 'mabelRest', 'livia', 'whiteCrow'}


class _GuardianSetup(NamedTuple):
    gear: tuple
    stats: tuple
    health: int
    orb_stock: int
    recovery: Counter
    tools: tuple


def _guardian_setup(player: dict) -> _GuardianSetup:
    # Equipment with the same numerical stats can have different combat perks.
    gear = tuple(sorted((row.get('key'), row.get('value')) for row in player.get('equipped') or ()))
    stats = player.get('stats') or {}
    maximum = player.get('max_hp', 0)
    panel = (maximum, *(stats.get(k, player.get(k, 0)) for k in ('atk', 'def', 'critChance')))
    supplies = player.get('supplies') or {}
    tonic = player.get('tonic_heal') or max(1, maximum * 30 // 100)
    large = player.get('large_tonic_heal') or 2 * tonic
    health = player.get('hp', 0) + supplies.get('tonics', 0) * tonic + supplies.get('largeTonics', 0) * large
    stock = supplies.get('starOrbBoxes', 0) + len(player.get('orbs') or ())
    tools = (supplies.get('wines', 0), supplies.get('watches', 0), len(player.get('learned') or ()))
    return _GuardianSetup(gear, panel, health, stock, recovery_casts(player), tools)


def _improved(player: dict, previous: _GuardianSetup) -> bool:
    """An extra step, more gold or a few points of leftover HP cannot fix a losing fight."""
    now = _guardian_setup(player)
    if now.gear != previous.gear or any(x > y for x, y in zip(now.stats, previous.stats)):
        return True
    # Include carried recovery in the HP comparison. A death restores HP
    # but normally consumes the potions needed to get to the second phase.
    tonic = player.get('tonic_heal') or max(1, player.get('max_hp', 0) * 30 // 100)
    if now.health >= previous.health + max(1, tonic // 2):
        return True
    if any(x > y for x, y in zip(now.tools, previous.tools)):
        return True
    # Filling a missing color can add a second heal at constant bag size.
    # Compare per spell so swapping back and forth never counts as progress.
    return (now.health >= previous.health and now.recovery >= previous.recovery
            and (now.recovery > previous.recovery or now.orb_stock >= previous.orb_stock + 2))


def _track_guardian(s: dict, state: dict) -> None:
    """Record the starting loadout, including resets of portal and trial enemies."""
    progress = s.get('progress') or {}
    fight = state.get('fight')
    dead = progress.get('dead') or s.get('scene') == 'death'
    if fight and (dead or progress.get('deathCount', 0) > state.get('deaths', 0)):
        key, setup, start_hp = state.pop('fight')
        state.setdefault('failures', {}).setdefault(key, []).append((setup, start_hp))
        fight = None
    if dead:
        return
    battle = s.get('battle') or {}
    enemy = battle.get('enemy') or {}
    p = battle.get('p')
    if enemy.get('type') and type(p) is int and 0 <= p < 64:
        name = 'ashMabel' if s['map'].get('terminalRoom') == 'ash' else enemy['type']
        key = (s['floor'], p, name)
        if not fight or fight[0] != key:
            # RunActions.resetEncounters restores the failed guardian. An
            # ordinary monster can still be wounded on the next attempt.
            tile = s['map']['tiles'][p]
            persistent = (tile['kind'] == 'enemy' and not tile.get('guardian')
                          and not enemy.get('guardian') and not enemy.get('portalChallenge')
                          and not enemy.get('ashTrial') and name != 'ashMabel')
            start_hp = enemy.get('hp', tile.get('hp')) if persistent else None
            state['fight'] = (key, _guardian_setup(s['player']), start_hp)
        return
    if not battle:
        state.pop('fight', None)
    for (floor, p, name), failures in state.get('failures', {}).items():
        if floor != s['floor'] or len(failures) < 2:
            continue
        tile = s['map']['tiles'][p]
        portal = tile['kind'] == 'up' and (tile.get('base_kind') == 'enemy' or tile.get('portalChallenge'))
        trial = (name == 'ashMabel' and s['map'].get('terminalRoom') == 'ash'
                 and tile['kind'] == 'mabelRest' and not progress.get('rushCleared'))
        if tile.get('type') != name and not portal and not trial:
            continue
        hp = tile.get('hp')
        stalled = [setup for setup, initial in failures if initial is None or hp is None or hp >= initial]
        if len(stalled) >= 2 and any(not _improved(s['player'], setup) for setup in stalled):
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
    shop_menu = False
    if rows and type(seat) is int and 0 <= seat < len(tiles) and tiles[seat]['kind'] in _VENDORS:
        if state.get('shop_seat') != (floor, seat):
            state['shop_seat'] = (floor, seat)
            state['tabs'], state['visited_tabs'] = [], []
        for row in rows:
            tab = row.get('tab')
            if row.get('shop') == seat and tab:
                shop_menu = True
                if tab not in state['tabs']:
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
        # With nothing to buy or forge we leave from the root menu. The
        # farewell resets walk retries, so remember this visit here too.
        if seat == p and (shop_menu or ui.get('service_tab')):
            shops[key] = (balance, gear, stock)
        if key in shops:
            previous, old_gear, old_stock = shops[key]
            shortage = not candy and balance >= 25 and any(a and not b for a, b in zip(old_stock, stock))
            if balance < previous + (1 if candy else 25) and gear == old_gear and not shortage:
                s.setdefault('visited_shops', []).append(p)


def _recovery_trip(s: dict, state: dict) -> None:
    """After revival, return to the earliest *uncollected* gain once, not to every floor."""
    floor, board = s['floor'], s['map']
    deepest = s['progress'].get('deepest', floor)
    state.pop('sweep_from', None)
    state.pop('sweep_to', None)
    if floor >= deepest or not board.get('campLit'):
        return
    camps = state['camps']
    # Replaying an unchanged detour after every revival wastes time and
    # consumables. Only repeat it if another resource has become reachable.
    swept = state.setdefault('recovered', set())
    remaining = [f for f, items in state.get('unfinished', {}).items()
                 if floor < f < deepest and (f, items) not in swept]
    limit = min(remaining, default=deepest)
    destination = max((c for c in camps if c <= limit), default=floor)
    state['sweep_to'] = deepest
    if destination != floor:
        state['travel'] = (floor, destination)


def _field_key(s: dict) -> tuple:
    player = s['player']
    stock = player.get('supplies') or {}
    return (s['floor'], s.get('pos'), player.get('hp'), player.get('max_hp'),
            stock.get('tonics'), stock.get('largeTonics'), stock.get('mysteryMeats'))


def prepare_route(s: dict, state: dict) -> None:
    """Observe each new frame, including menus, while keeping plans local to the current game."""
    board, progress = s.get('map') or {}, s.get('progress') or {}
    floor = s.get('floor')
    dead = progress.get('dead') or s.get('scene') == 'death'
    if dead:
        state['saw_death'] = True
        for name in ('trip', 'travel', 'preparing', 'field_attempt', 'field_failed', 'shop_seat'):
            state.pop(name, None)
    if type(floor) is not int or len(board.get('tiles') or ()) != 64 or not s.get('player'):
        return
    _track_guardian(s, state)
    if dead:
        return
    deaths = progress.get('deathCount', 0)
    deepest = progress.get('deepest', floor)
    observe_camps(s, state)
    unfinished = state.setdefault('unfinished', {})
    # Neither an imprisoned boss's treasure nor a key we do not own is a
    # reliable reason to walk the whole tower again.
    if not any(t.get('prisonGate') for t in board['tiles']):
        gains = tuple(p for p, t in enumerate(board['tiles'])
                      if (t['kind'] in ('gem', 'orbCase', 'soulFragment', 'gearDrop', 'altar', 'book')
                          or t['kind'] == 'enemy' and _defense_gain(t))
                      and not (t.get('used') or t.get('opened') or t.get('read') or t.get('prisonLoot'))
                      and type(t.get('guard')) is not int)
        if gains:
            unfinished[floor] = gains
        else:
            unfinished.pop(floor, None)
    previous = state.get('deaths', deaths if floor > 0 else 0)
    state['deaths'] = deaths
    if state.pop('saw_death', False) or deaths > previous:
        state.pop('trip', None)
        state.pop('travel', None)
        state.pop('shops', None)
        _recovery_trip(s, state)
    # A warp can land on another floor, and a new death can interrupt a
    # sweep. Only a completed ascent counts against this floor's next retry.
    departed = state.pop('sweep_from', None)
    if (departed is not None and floor == departed + 1 and departed in unfinished
            and not state.get('travel') and not state.get('trip')):
        state.setdefault('recovered', set()).add((departed, unfinished[departed]))
    if floor >= state.get('sweep_to', -1):
        state.pop('sweep_to', None)
    if 'sweep_to' in state:
        s['sweep'] = True
    _remember_shops(s, state)
    # A resumed task or an interrupted walk can already be at checkout.
    # Reserve only matching pickups we can walk to on the way out.
    ui = s['ui']
    s.pop('shop_pickups', None)
    if ui.get('service_tab') == 'buySupplies' or ui.get('purchase') or ui.get('vendor'):
        # Resuming at a lower shop loses the old in-memory trip, but the
        # lit return camp is still visible on this floor.
        returning = state.get('trip') or floor < deepest and board.get('campLit')
        camp = board.get('camp_position') if returning else None
        s['shop_pickups'] = [board['tiles'][p]['element'] for p in _orb_stops(s, camp)]
    if 'travel' in state:
        source, destination = state['travel']
        if floor == source:
            available = camp_choices(s)
            if available and destination not in available:
                destination = max((c for c in available if c <= destination), default=min(available))
                state['travel'] = source, destination
            s['target_floor'] = destination
        else:
            state.pop('travel')
    if state.get('trip'):
        s.pop('camp_pickups', None)
        pickup = state['trip'].get('pickup')
        if pickup and pickup[0] == floor:
            p = pickup[1]
            # The remembered floor may have changed during travel. Recheck
            # the exact color, distance and unobstructed return to the camp.
            stops = _orb_stops(s, board.get('camp_position'))
            if p in stops and stops[p][1] <= 2:
                s['camp_pickups'] = {p: board['tiles'][p]['element']}
            state.get('camp_orbs', {}).pop(floor, None)
        continue_trip(s, state)
    if (s.get('sweep') and floor in unfinished and not state.get('travel')
            and not state.get('trip') and not camp_choices(s)):
        state['sweep_from'] = floor
    if s.get('battle'):
        state.pop('preparing', None)
        if ration_orbs(s, state.get('shelves') or {}):
            s['battle']['ration_orbs'] = True
        elif 17 <= floor <= 21 and (s.get('difficulty_index') or 0) >= 3:
            player = s['player']
            supplies = player.get('supplies') or {}
            if (player.get('hp', 0) * 3 >= 2 * player.get('max_hp', 0) > 0
                    and supplies.get('tonics', 0) + 2 * supplies.get('largeTonics', 0) >= 8):
                s['battle']['reserve_volley'] = True
        return
    if s['ui'].get('menu') == 'inventory' and state.get('preparing') == (floor, s.get('pos')):
        s['prepare_guardian'] = True
    if s.get('scene') == 'map':
        state.pop('preparing', None)
    if state.get('field_failed') == _field_key(s):
        s['skip_field_heal'] = True
    player = s['player']
    if player.get('hp', 0) <= .55 * player.get('max_hp', 0) and _free_heal_available(s):
        s['field_recovery'] = True
    if (player.get('hp', 0) >= .6 * player.get('max_hp', 0)
            and any(t['kind'] == 'altar' and not t.get('used') for t in board['tiles'])
            and _free_heal_target(s, allow_full=True) is not None):
        s['altar_recovery'] = True


def remember_field_action(s: dict, state: dict, button: str) -> None:
    """A bag that cannot use the requested item must not be reopened every frame."""
    if s.get('battle') or not s.get('player'):
        return
    if button == 'inv.bag':
        state['field_attempt'] = _field_key(s)
        if s.get('prepare_guardian'):
            state['preparing'] = (s['floor'], s.get('pos'))
    elif button == 'inv.close':
        if state.pop('field_attempt', None) == _field_key(s):
            state['field_failed'] = _field_key(s)


def prepare_move(s: dict, state: dict, command: str | None) -> str | None:
    """Prepare immediately before a dangerous move, after picking up safe local upgrades."""
    board = s['map']
    dest = int(command[4:]) if command and command.startswith('cell') else None
    tile = board['tiles'][dest] if dest is not None else {}
    kind = tile.get('interaction') or tile.get('kind')
    if board.get('campLit') and kind in ('up', 'campfire', 'down'):
        # A full bag on the first ascent may leave ingredients by a shop.
        # Only use these hints to rank viable shops, never as inventory.
        # Re-read the map and recheck the walk after travel.
        camp = board.get('camp_position')
        if type(camp) is int and 0 <= camp < 64:
            # One optional stop per paid trip, within two steps of a lit
            # camp. A full bag now may have room after the next guardian.
            near_camp = _orb_stops(s, camp, origin=camp)
            state.setdefault('camp_orbs', {})[s['floor']] = {
                p: (board['tiles'][p]['element'], steps)
                for p, (_, steps) in near_camp.items() if steps <= 2
            }
            for p, t in enumerate(board['tiles']):
                if t['kind'] in _VENDORS:
                    nearby = _orb_stops(s, p, origin=camp)
                    state.setdefault('shop_orbs', {})[s['floor'], p] = Counter(
                        board['tiles'][q]['element'] for q in nearby)
    if s.get('target_floor') is not None or s.get('supply_store') is not None or state.get('trip'):
        return command
    leaving = kind == 'up'
    guardian = bool(s.get('blocked_guardian') or tile.get('guardian') or tile.get('portalChallenge')
                    or tile.get('prisonLord') or tile.get('ashTrial')
                    or kind in ('up', 'lever') and _portal(board)
                    or dest is not None and dest in _trigger_squares(board)
                    or board.get('terminalRoom') == 'ash' and kind == 'mabelRest')
    if not (guardian or leaving):
        return command
    depth = s['floor'] + 1
    frontier = (s.get('progress') or {}).get('deepest', s['floor']) + 1
    # One trip before the guardian, another only when leaving after it has
    # consumed supplies. Include the upcoming unlit floors in the budget.
    if not s.get('sweep') or s['floor'] == board.get('highest_camp'):
        budget_depth = max(frontier, depth if guardian else depth + 1)
        if start_trip(s, state, 'guard' if guardian else 'exit', budget_depth):
            s.pop('blocked_guardian', None)
            return choose_route(s)
    if guardian and not s.get('blocked_guardian'):
        s['prepare_guardian'] = True
        player = s['player']
        gap = player.get('max_hp', player['hp']) - player['hp']
        if gap * 2 >= (player.get('potion_heal') or 30) and (heal := _free_heal_target(s)) is not None:
            s['field_recovery'] = True
            return f'cell{heal}'
    return command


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


_PERMANENT_GAINS = {'gem', 'orbCase', 'soulFragment', 'gearDrop', 'book'}


def _defense_gain(tile: dict) -> int:
    # Archived blue gems granted 3–5 defense. The cellar drink also boosts
    # attack and restores HP, even though its map tile is a wall.
    if tile['kind'] == 'gem' and tile.get('color') == 'blue':
        return tile.get('gem_gain') or 4
    if (tile['kind'] == 'enemy' and tile.get('drop_kind') == 'gem' and tile.get('drop_color') == 'blue'
            and not (tile.get('guardian') or tile.get('prisonLord') or tile.get('ashTrial')
                     or tile.get('lootClaimed') or tile.get('rematch'))):
        # This is only a planning benefit. The next snapshot confirms
        # whether the drop survived story actions on the enemy's square.
        return tile.get('drop_gain') or 4
    if tile.get('cellarProp') == 14 and not tile.get('drained'):
        return 3
    return 0


def _defense_priority(player: dict, tiles: list, gain: int, first: int) -> int:
    """Value the next defense threshold without assuming all hits reach zero.

    CombatMagic.counterBase applies a difficulty-specific minimum to ordinary
    monsters. A native counter already above the attack gap can retain damage.
    """
    defense = (player.get('stats') or {}).get('def', player.get('def', 0))
    bonus = 0
    for p, enemy in enumerate(tiles):
        if p == first or enemy['kind'] != 'enemy' or enemy.get('prisonLord'):
            continue
        gap = enemy.get('atk', 0) - defense
        floor = enemy.get('counter_floor') or 0
        if 0 < gap - floor <= gain:
            slash = ((enemy.get('preview') or {}).get('modes') or {}).get('slash') or {}
            if not slash.get('battleEnds') and 0 < slash.get('counter', gap) <= gap:
                bonus += 2 if floor else 4
    return 192 + 2 * gain + min(12, bonus)


def _route_locks(board: dict) -> set[int]:
    # On modern maps a marked path can cross an optional door. The native
    # doorKey rule falls back to membership in route only on legacy saves.
    tiles = board['tiles']
    route = set() if board.get('routeLocksVersion') else set(board.get('route') or ())
    locks = {p for p, t in enumerate(tiles) if t['kind'] == 'door' and not t.get('prisonGate')
             and (t.get('route_lock') or p in route)}
    pending = list(locks)
    while pending:
        p = tiles[pending.pop()].get('after_gate')
        if (type(p) is int and 0 <= p < len(tiles) and p not in locks
                and tiles[p]['kind'] == 'door' and not tiles[p].get('prisonGate')):
            locks.add(p)
            pending.append(p)
    return locks


def _portal(board: dict) -> bool:
    return any(t['kind'] == 'up' and (t.get('base_kind') == 'enemy' or t.get('portalChallenge') == 'waiting')
               for t in board['tiles'])


def _next_loss(p: int, damage: float, losses: dict, opening: dict | None) -> float:
    """Only the first costly fight can spend the current hand of orbs."""
    if not damage and opening and p in opening and p in losses:
        return opening[p]
    return losses.get(p, 0)


def _routes(tiles: list, pos: int, scores: dict, losses: dict, hp: int, opening: dict | None = None):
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
                    # A clear path across 64 cells always wins. Beyond it, an
                    # additional fight is worthwhile if it saves ~16% HP.
                    loss = _next_loss(anchor, damage, losses, opening)
                    next_cost += 64 + (400 * loss / hp if anchor in losses else 30)
                    next_damage += loss
            elif not tiles[q].get('can_transit'):
                continue
            if next_cost < distance.get(q, float('inf')):
                distance[q] = next_cost
                heappush(queue, (next_cost, steps + 1, q, blocker, next_damage))
    if pos in scores:
        targets[pos] = (0, None, 0)
    return targets


def _sustained_heal(player: dict) -> int:
    """Flat recovery on ordinary slashes, even if the first hit was at full HP."""
    heal = 0
    for row in player.get('equipped') or ():
        item = row.get('item') or {}
        perk = item.get('combatPerk') or {}
        if perk.get('kind') == 'nightSky':
            heal += perk.get('regenFlat', 0)
        if item.get('id') == 'moonGreatsword':
            heal += (item.get('traits') or {}).get('heal', 0)
    return heal


def _battle_cost(tile: dict, player: dict) -> float:
    """Estimate ordinary physical exchanges, without assuming a crit or using orbs."""
    modes = (tile.get('preview') or {}).get('modes') or {}
    strike = modes.get('slash') or {}
    if strike.get('error') or strike.get('unavailable'):
        strike = {}
    hp = player['hp']
    opening = max(0, hp - strike['remainingHp']) if 'remainingHp' in strike else strike.get('loss')
    if strike.get('battleEnds'):
        return hp if strike.get('lethal') else opening or 0
    stats = player.get('stats') or {}
    attack = max(1, stats.get('atk', player.get('atk', 1)) - tile.get('def', 0))
    defense = stats.get('def', player.get('def', 0))
    # The difficulty floor is a raw value. A usable counter preview already
    # includes equipment reductions and can legitimately be lower or zero.
    retaliation = max(tile.get('counter_floor') or 0, tile.get('atk', 0) - defense)
    damage = strike.get('total', attack) + strike.get('selfLoss', 0) - strike.get('selfHeal', 0)
    if strike.get('stance') == 'attack' and not strike.get('charged') and not strike.get('exposed'):
        attack = max(1, damage)
        if strike.get('counter') is not None:
            retaliation = max(0, strike['counter'])
            # The opener already accounts for the HP cap. Only discount
            # later ordinary exchanges. Keep half of each predicted counter
            # in the budget because enemy stances can change between turns.
            if ('remainingHp' in strike and not strike.get('lethal')
                    and not any(tile.get(k) for k in ('guardian', 'prisonLord', 'ashTrial', 'portalChallenge'))):
                retaliation -= min(_sustained_heal(player), retaliation // 2)
    remaining = max(0, tile.get('hp', 1) - damage)
    if opening is None:
        opening = tile.get('first', 0) + (retaliation if remaining else 0)
    loss = max(hp if strike.get('lethal') else 0, opening + max(0, (remaining - 1) // attack) * retaliation)
    # A successful break creates one exposed hit. Its initial bonus does not
    # repeat every turn, nor does the enemy's initial guard reduction.
    interrupt = modes.get('break') or {}
    if (interrupt.get('interrupt') and not interrupt.get('lethal') and not interrupt.get('error')
            and not interrupt.get('unavailable')):
        # Older snapshots omit equipment bonuses. A successful guard break
        # then gives a better baseline than the unequipped attack stat.
        if not stats and strike.get('stance') == 'guard':
            attack = max(attack, interrupt.get('total', 0))
        hit = interrupt.get('total', 0) + attack * 3 // 2
        replies = max(0, (tile.get('hp', 1) - hit + attack - 1) // attack)
        success_loss = interrupt.get('loss', 0) + replies * retaliation
        # A displayed interrupt is conditional on the enemy's resistance.
        # A lethal opener must not become an affordable detour on a lucky roll.
        chance = 0 if interrupt.get('breakResisted') else interrupt.get('breakChance', 100)
        if chance >= 100 or not strike.get('lethal'):
            loss -= max(0, loss - success_loss) * max(0, min(100, chance)) // 100
    return loss


def _trigger_squares(board: dict) -> set[int]:
    """Some fights start on approach, without an explicit fight selection."""
    landing = board.get('exit')
    if board.get('gateOpen') and type(landing) is int and 0 <= landing < 64 and _portal(board):
        return set(_neighbors(landing))
    mary = board.get('marySeat')
    if (board.get('terminalRoom') == 'mary' and type(mary) is int and 0 <= mary < 64
            and mary + 8 < 64 and board['tiles'][mary].get('type') == 'worm'):
        return {mary + 7, mary + 8}
    return set()


def _approach_risks(s: dict, targets: dict) -> set[int]:
    """Include every shortest walk the native pathfinder could choose."""
    board = s['map']
    triggers = _trigger_squares(board)
    if not triggers:
        return set()
    tiles, pos = board['tiles'], s['pos']
    steps = {p: n for p, (n, first, _) in targets.items() if first is None}
    danger = triggers & steps.keys()
    crossings = {q: 1 for q in triggers if q != pos and tiles[q].get('can_transit')}
    for q, (length, _, _) in _routes(tiles, pos, crossings, {}, 1).items():
        onward = _routes(tiles, q, steps, {}, 1)
        danger.update(p for p, (n, first, _) in onward.items() if first is None and length + n == steps[p])
    return danger


def _orb_stops(s: dict, destination: int | None, *, origin: int | None = None) -> dict[int, tuple[int, int]]:
    """Price a free pickup by extra walking to the shop or back to the camp."""
    board = s['map']
    pos = s.get('pos') if origin is None else origin
    if (type(pos) is not int or not 0 <= pos < 64 or s.get('battle') or board.get('terminalRoom') or board.get('cellar')
            or _trigger_squares(board) or board.get('openingLessonRoute')):
        return {}
    tiles = board['tiles']
    avoid = s.get('avoid_cells') or ()
    spots = {p: 1 for p, t in enumerate(tiles)
             if t['kind'] == 'orb' and t.get('interaction', 'orb') == 'orb' and t.get('element') and t.get('can_transit')
             and t.get('anchor', p) == p and type(t.get('guard')) is not int and p != pos and p not in avoid}
    if not spots:
        return {}
    # Passing only pickup/goal scores to _routes forbids crossing a door
    # or an enemy, regardless of our keys and estimated damage.
    if type(destination) is not int or not 0 <= destination < 64:
        destination = pos
    paths = _routes(tiles, pos, {**spots, destination: 1}, {}, 1)
    if destination not in paths:
        return {}
    onward = paths if destination == pos else _routes(tiles, destination, spots, {}, 1)
    direct = paths[destination][0]
    return {p: (extra, paths[p][0]) for p in spots.keys() & paths.keys() & onward.keys()
            if (extra := paths[p][0] + onward[p][0] - direct) <= 8}


def _orb_before_supply(s: dict, destination: int) -> int | None:
    """A committed supply trip normally overrides every pickup on that floor."""
    tiles = s['map']['tiles']
    tile = tiles[destination]
    transfer = s.get('target_floor') is not None and tile['kind'] in ('campfire', 'down')
    if not (transfer or tile['kind'] in _VENDORS):
        return None
    needs = orb_shortage(s)
    player = s['player']
    room = (player.get('orbCapacity') or 0) - len(player.get('orbs') or ())
    # A supply run can finish its shopping list with several empty slots.
    # Pick up a neighboring orb on the way back, without taking the space
    # needed for missing colors or initiating another camp visit.
    returning = (transfer and s.get('supply_depth') and s['target_floor'] > s['floor']
                 and room > len(needs) + 1)
    if not needs and not returning:
        return None
    stops = _orb_stops(s, destination)
    eligible = [p for p in stops if tiles[p]['element'] in needs]
    if eligible:
        return min(eligible, key=lambda p: (stops[p], needs.index(tiles[p]['element']), p))
    if returning:
        return min((p for p in stops if stops[p][0] <= 2), key=lambda p: (stops[p], p), default=None)
    return None


def _free_heal_target(s: dict, *, allow_full: bool = False) -> int | None:
    """Return only healing that is reachable without a fight, a key or a purchase."""
    board, player = s.get('map') or {}, s.get('player') or {}
    tiles = board.get('tiles') or []
    pos, hp = s.get('pos'), player.get('hp', 0)
    if (len(tiles) != 64 or type(pos) is not int or not 0 <= pos < 64 or hp <= 0
            or (not allow_full and hp >= player.get('max_hp', hp)) or s.get('battle')):
        return None
    avoid = s.get('avoid_cells') or ()
    spots = {}
    for p, t in enumerate(tiles):
        if p in avoid or type(t.get('guard')) is int or t.get('anchor', p) != p:
            continue
        kind = t.get('interaction') or t['kind']
        if kind == 'potion' and p != pos and t.get('can_transit'):
            spots[p] = 1
        elif kind == 'campfire' and not board.get('campLit'):
            spots[p] = 2
        elif board.get('cellar') and t.get('cellarProp') == 14 and not t.get('drained'):
            spots[p] = 3
    if not spots:
        return None
    paths = _routes(tiles, pos, spots, {}, hp)
    safe = paths.keys() - _approach_risks(s, paths)
    return max(safe, key=lambda p: (spots[p], -paths[p][0], -p), default=None)


def _free_heal_available(s: dict) -> bool:
    return _free_heal_target(s) is not None


def _protect_lock_order(s: dict, scores: dict, locks: set[int], reserved: Counter) -> None:
    """With one key and several locks, prefer a provably completable order.

    Like the client's routePossible, visit each opened-door set once. Count
    only visible, guaranteed keys. An enemy's drop is never spent in advance.
    If we cannot prove a solution, leave every actual option available.
    """
    board, keys = s['map'], s['player'].get('keys') or {}
    tiles = board['tiles']
    choices = locks & scores.keys()
    if not 2 <= len(choices) <= len(locks) <= 8 or not reserved - Counter(keys):
        return
    goals = {p for p, t in enumerate(tiles)
             if t['kind'] == 'up' or (t['kind'] == 'lever' and not board.get('gateOpen'))
             or (t.get('guardian') and board.get('boss_guards_gate') and not t.get('prisonLord'))}
    if not goals:
        return

    def region(opened):
        pending = [s['pos']]
        visited, reached = set(pending), set(pending)
        while pending:
            for q in _neighbors(pending.pop()):
                if q in visited:
                    continue
                visited.add(q)
                p = tiles[q].get('anchor', q)
                reached.add(p)
                if p in opened or tiles[q].get('can_transit') or (
                    tiles[p]['kind'] == 'enemy' and p in scores
                ):
                    pending.append(q)
        return reached

    visited = {}

    def winning(opened):
        if opened in visited:
            return visited[opened]
        reached = region(opened)
        if goals <= reached:
            return True
        held = Counter(keys)
        held.subtract(tiles[p]['color'] for p in opened)
        for p in reached:
            t = tiles[p]
            if (p not in scores or t.get('prisonLoot') or t.get('vaultLoot')
                    or t.get('lootClaimed') or t.get('rematch') or t.get('noKeyDrop')):
                continue
            if t['kind'] == 'key':
                held[t.get('color')] += 1
            elif t['kind'] in ('bloodWriting', 'fallenHero') and t.get('bloodKey'):
                held['blood'] += 1
        accessible = (reached & locks) - opened
        visited[opened] = any(
            held[tiles[p]['color']] > 0 and tiles[p].get('after_gate') not in locks - opened
            and winning(opened | {p}) for p in accessible
        )
        return visited[opened]

    starts = choices & region(frozenset())
    if len(starts) >= 2:
        viable = {p for p in starts if winning(frozenset({p}))}
        if viable:
            for p in starts - viable:
                scores.pop(p)


def _reserve_side_keys(s: dict, scores: dict, losses: dict, doors: dict, reserved: Counter,
                       opening: dict | None = None) -> None:
    """Compare optional branches before spending the last key of a color.

    An enemy's gateKey alone is not a guaranteed replacement. A nearby chest
    can otherwise cost the only key for a pair of gems beyond a guardian.
    """
    player = s['player']
    board = s['map']
    tiles = board['tiles']
    for color, options in doors.items():
        spare = player['keys'][color] - reserved[color]
        chests = [p for p in scores if tiles[p].get('chest_key') == color and tiles[p].get('chest_cost')]
        if not 0 < spare < len(options) + sum(tiles[p]['chest_cost'] for p in chests):
            continue
        # A compulsory guardian will be fought either way. Ignore that cost
        # only when reserving a key, never when deciding to start the fight.
        costs = {p: v for p, v in losses.items()
                 if not (board.get('boss_guards_gate') and tiles[p].get('guardian'))}
        base = {p: v for p, v in scores.items() if p not in options}
        reachable = _routes(tiles, s['pos'], base, costs, player['hp'], opening)
        values = {}
        for door in options:
            unlocked = _routes(tiles, s['pos'], base | {door: scores[door]}, costs, player['hp'], opening)
            gains = unlocked.keys() - reachable.keys()
            # A lever can be off the marked route on generated floors.
            progress = any(tiles[p]['kind'] in ('up', 'lever') for p in gains)
            useful = [p for p in gains
                      if unlocked[p][2] + _next_loss(p, unlocked[p][2], costs, opening) < .5 * player['hp']]
            upgrades = sum(tiles[p]['kind'] in _PERMANENT_GAINS or tiles[p]['kind'] == 'altar'
                           for p in useful)
            defense = sum(_defense_gain(tiles[p]) for p in useful)
            values[door] = progress, 3 * upgrades + defense, defense
        # Never spend the same key twice in a plan (e.g. opening a sealed
        # chest now would forfeit the gems beyond a nearby blue door).
        for p in chests:
            left = spare - tiles[p]['chest_cost']
            if left < sum(1 for value in values.values() if any(value)) or (not left and p not in reachable):
                scores.pop(p)
        if spare >= len(options):
            continue
        threshold = sorted(values.values(), reverse=True)[spare - 1]
        for door, value in values.items():
            if value < threshold:
                scores.pop(door)


def _lesson_orb_step(s: dict, target: int, steps: int) -> int:
    """Walk around Emma's remnant before asking the client to resume the orb route."""
    lesson = (s.get('progress') or {}).get('firstOrbLesson') or {}
    if lesson.get('stage') != 'waiting' or steps <= 1:
        return target
    tiles = s['map']['tiles']
    nearby = tuple(_neighbors(s['pos']))
    # Native routing sees the empty tile under the remnant, but stepping
    # onto it stops the walk for inspection. Send one legal step instead.
    if not any(tiles[p]['kind'] == 'emmaRemnant' for p in nearby):
        return target
    avoid = s.get('avoid_cells') or ()
    spots = {p: 1 for p in nearby if p not in avoid and tiles[p]['kind'] in ('empty', 'orb')
             and tiles[p].get('can_transit') and not tiles[p].get('decoration')
             and tiles[p].get('anchor', p) == p and type(tiles[p].get('guard')) is not int}
    # Search backwards without allowing doors or enemies. Only take a
    # neighbor on a shortest passable path, never a step back into a loop.
    onward = _routes(tiles, target, spots, {}, 1)
    return next((p for p, (n, _, _) in onward.items() if n == steps - 1), target)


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


def _loss_limits(s: dict) -> tuple[float, float, int]:
    """Optional gold fights, permanent upgrades and healing after a kill.

    A small tonic restores 30% of max HP. Ordinary farming should cost
    substantially less than one tonic, especially before a long boss fight.
    These limits never veto a necessary encounter.
    """
    player = s['player']
    hp = player['hp']
    maximum = player.get('max_hp') or hp
    progress = s.get('progress') or {}
    depth = s.get('floor', 0)
    stock = player.get('supplies') or {}
    tonics = stock.get('tonics', 0) + 2 * stock.get('largeTonics', 0)
    short = tonics < (8 if depth >= 18 else 3)
    boss = s.get('prepare_guardian') or s['map'].get('boss_guards_gate') or _portal(s['map'])
    reserve = .6 if short and boss else .5 if short or boss else .4
    available = max(0, hp - maximum * reserve)
    strategy = s.get('strategy', 'balanced')
    normal = {'fast': .09, 'rewards': .26}.get(strategy, .17)
    upgrade = .4 if depth < 17 or s.get('sweep') else .32
    if depth >= 18 or boss:
        normal *= .6
    if short:
        normal *= .5
        upgrade = min(upgrade, .24)
    healing = 0
    if depth >= 15 and progress.get('lievJoined') and not progress.get('lievWaiting'):
        healing = int(maximum * progress.get('lievHealPercent', 5) / 100 + .5)
    return min(available, maximum * normal), min(available, maximum * upgrade), healing


def _yellow_reward(player: dict, tile: dict) -> bool:
    """A yellow soul only grants crit chance up to the run's collection limit."""
    limit = player.get('yellowSoulLimit')
    crit = (player.get('stats') or {}).get('critChance', player.get('critChance', 0))
    return (not tile.get('soulClaimed') and crit < 100
            and (limit is None or player.get('yellowSoulsCollected', 0) < limit))


def _rabbit_reward(tile: dict) -> bool:
    return (tile['kind'] == 'nordenWatch' or tile.get('rabbitKey') is True
            or tile['kind'] == 'rabbitDrop' and tile.get('id') in ('rabbitKey', 'rabbitWatch'))


def _priorities(s: dict, tiles: list, losses: dict, opening: dict | None = None) -> dict[int, float]:
    board = s['map']
    player = s['player']
    hp = player['hp']
    ratio = hp / max(1, player.get('max_hp') or hp)
    avoid = set(s.get('avoid_cells') or ()).union(s.get('defer_guardians') or ())
    progress = s.get('progress') or {}
    lesson = progress.get('firstOrbLesson') or {}
    tutorial = board.get('openingLessonRoute') or {}
    taught = lesson.get('stage') == 'taught'
    floor = s.get('floor', board.get('index', 0))
    learning = floor == 0 and bool(tutorial or lesson) and not taught
    guard_alive = any(t.get('orbLessonGuard') for t in tiles)
    court = board.get('terminalRoom') == 'ash'
    mary = board.get('marySeat')
    # The two squares directly below Mary's room trigger her story and
    # encounter. Only loot on the starting side can help with that fight.
    before_mary = (board.get('terminalRoom') == 'mary' and type(mary) is int
                   and 0 <= mary < len(tiles) and tiles[mary].get('type') == 'worm'
                   and s['pos'] // 8 > mary // 8)
    portal = _portal(board)
    # In a normal revival the first floor's down tile is also the first camp.
    highest = board.get('highest_camp', progress.get('deepest', 0))
    sweep = s.get('sweep', False)
    transfer = s.get('target_floor') is not None or (
        not sweep and floor == 0 and s.get('supply_store') is None and progress.get('deathCount') and highest > floor
    )
    keys = player.get('keys') or {}
    orbs = player.get('orbs') or ()
    slots = (player.get('orbCapacity') or 999) - len(orbs)
    full = slots <= 0 and not learning
    wanted, surplus = ground_orb_trade(s) if full else (set(), {})
    # Prefer the nearest orb unless taking it could crowd out a needed color.
    limited = 0 < slots < sum(t['kind'] == 'orb' for t in tiles)
    missing = set(orb_shortage(s)) if limited else set()
    locks = _route_locks(board)
    reserved = Counter(tiles[p].get('color') for p in locks)
    farming, upgrade, heal = _loss_limits(s)
    maximum = player.get('max_hp') or hp
    tonic_heal = player.get('tonic_heal') or .3 * maximum
    preparing = s.get('prepare_guardian') or board.get('boss_guards_gate') or portal
    side_doors = {}
    chest_keys = {t['chest_key'] for t in tiles
                  if t.get('chest_key') and t.get('chest_cost') and not t.get('opened')}
    guarded = {t['guard'] for t in tiles if type(t.get('guard')) is int}
    guards_growth = {t['guard'] for t in tiles if type(t.get('guard')) is int
                     and (t['kind'] in _PERMANENT_GAINS or t['kind'] in ('key', 'lever', 'up') or t.get('bloodKey'))}
    guards_defense = {t['guard'] for t in tiles if type(t.get('guard')) is int and _defense_gain(t)}
    bosses = {board.get(k) for k in ('eyeSeat', 'marySeat', 'dreamSeat')}
    scores = {}
    for p, tile in enumerate(tiles):
        kind = tile.get('interaction') or tile['kind']
        if p in avoid or type(tile.get('guard')) is int or tile.get('anchor', p) != p:
            continue
        if before_mary and p != mary and p // 8 <= mary // 8:
            continue
        # New snapshots explicitly distinguish visiting depth 21 from
        # actually picking up the key. Older bridges only report depth.
        if kind == 'nordenWatch' and player.get('rabbitKey', progress.get('deepest', floor) >= 20) is not True:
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
            score = 249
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
            main_door = p in locks
            if not key or tile.get('prisonGate'):
                continue
            if not main_door:
                if keys.get(key, 0) <= reserved[key]:
                    continue
                side_doors.setdefault(key, []).append(p)
            score = 94 if main_door else 32
        elif kind == 'enemy':
            cost = losses[p]
            # A premium spell may buy a permanent upgrade, but is not an
            # invitation to farm every high-HP monster for a little gold.
            if opening and (p in guards_growth or _defense_gain(tile)):
                cost = opening.get(p, cost)
            net = max(0, cost - heal)
            safe = cost == 0 or hp - cost >= .2 * maximum
            cheap = safe and net <= farming
            affordable = safe and net <= upgrade
            score = 65 - min(60, 70 * net / hp)
            ordinary = not (tile.get('guardian') or tile.get('prisonLord') or tile.get('ashTrial'))
            # Rough replacement cost: 30 gold buys a small tonic. Unlike
            # gold, stats, gear and new spell slots persist for the run.
            spent = tile.get('lootClaimed') or tile.get('rematch')
            yellow = tile.get('type') == 'yellowSoul'
            gold = tile.get('gold', 0)
            if (ordinary and not spent and not yellow and cheap
                    and net <= max(.04 * maximum, gold * tonic_heal / 30)):
                score = 106 + min(12, gold / 3) - 25 * net / maximum
            if tile.get('orbLessonGuard') or p == tutorial.get('guard') or p in bosses:
                score += 48 if not learning else -75
            if p in guards_defense and ordinary and affordable:
                score = max(score, 184)
            elif p in guarded and ordinary and (cheap or p in guards_growth and affordable):
                score = max(score, 129 if p in guards_growth else 117)
            # A returnKey grants a blue key independently of the normal drop.
            drops = {'blue'} if tile.get('returnKey') else set()
            key = tile.get('gateKey') or ('blood' if tile.get('type') == 'knight' else None)
            if (key and not tile.get('noKeyDrop') and not (floor == 2 and key == 'blood')
                    and not (key == 'blue' and tile.get('deferMasterKey'))):
                drops.add(key)
            if spent:
                drops.clear()
            if any(keys.get(k, 0) < reserved[k] for k in drops):
                score = max(score, 125 if affordable else 78)
            elif cheap and any(k in chest_keys and keys.get(k, 0) == reserved[k] for k in drops):
                score = max(score, 116)
            if yellow and not spent and affordable and _yellow_reward(player, tile):
                score = max(score, 136)
            if affordable and not learning and (gain := _defense_gain(tile)):
                score = max(score, _defense_priority(player, tiles, gain, p) - 55 * net / maximum)
            if cost >= hp:
                score -= 80
        elif kind == 'gem':
            score = 240 + min(9, _defense_gain(tile))
        elif kind in ('key', 'book', 'gearDrop', 'orbCase', 'soulFragment'):
            score = 220
        elif kind == 'orb':
            if full and (not surplus or tile.get('element') not in wanted):
                continue
            score = 165 if tile.get('element') in missing else 160
            if learning and p == tutorial.get('orb'):
                score = 250
        elif kind in ('fallenHero', 'bloodWriting', 'karlLetter', 'storyDiary', 'lievBear',
                      'nordenWatch', 'rabbitDrop', 'bearDrop'):
            if tile.get('searched') or tile.get('read') or tile.get('writingRead'):
                continue
            score = 235 if _rabbit_reward(tile) else 225 if tile.get('bloodKey') else 175
        elif kind == 'potion':
            if ratio >= 1:
                continue
            score = 215 if ratio < .55 else (113 if ratio < .8 or board.get('gate_ready') or preparing else 26)
        elif kind == 'spring':
            if (ratio >= .8 or tile.get('used') or tile.get('spring_remaining', 1) < 1
                    or player.get('gold', 0) < tile.get('spring_cost', 1)):
                continue
            score = 155 if ratio < .55 else 97
        elif kind == 'campfire':
            if board.get('campLit'):
                continue
            # Light after low-risk fights when healthy to avoid wasting the
            # full heal. Keep every camp available for later recovery trips.
            score = 185 if ratio < .8 or preparing or board.get('terminalRoom') else 101
        elif kind in ('woodChest', 'goldChest', 'sealedChest'):
            if tile.get('opened'):
                continue
            key = tile.get('chest_key')
            count = tile.get('chest_cost', 0)
            if count and keys.get(key, 0) < reserved[key] + count:
                continue
            # An unopened chest may contain a mimic. Keep the last blue key
            # for an upgrade door instead of gambling it on late random loot.
            if tile.get('rabbitKey'):
                score = 205
            elif tile.get('ambushCleared'):
                score = 145
            elif ratio < .5 or (preparing and ratio < .65):
                continue
            elif count and key == 'blue' and keys.get(key, 0) <= reserved[key] + count and floor >= 11:
                score = 68
            elif floor >= 18 and preparing and kind != 'goldChest':
                score = 74
            else:
                score = 132 if kind == 'goldChest' else 104
        elif kind == 'livia' and learning:
            score = 270
        elif kind == 'mabelRest' and court and not progress.get('arrivedByTrain'):
            # Talk before the trial and again after it to leave the cellar.
            score = 125
        elif kind in _VENDORS:
            if p in (s.get('visited_shops') or ()):
                continue
            score = 96 if tile.get('fifthVisit') or player.get('gold', 0) >= 20 else 30
            if kind in ('mabelRest', 'polarBear') and forge_ready(s):
                score = 125
            if kind == 'whiteCrow' and (player.get('supplies') or {}).get('candies'):
                score = 135
        elif kind == 'altar':
            if tile.get('used'):
                continue
            supplies = player.get('supplies') or {}
            tonics = supplies.get('tonics', 0) + 2 * supplies.get('largeTonics', 0)
            if ratio >= .6 and s.get('altar_recovery'):
                # Save the unlit camp for the recovery after the sacrifice.
                score = 186
            elif sweep and ratio >= .5 and (tonics or player.get('gold', 0) >= 90):
                score = 130
            elif ratio >= .6 and tonics >= (5 if preparing else 2):
                score = 130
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
    _protect_lock_order(s, scores, locks, reserved)
    _reserve_side_keys(s, scores, losses, side_doors, reserved, opening)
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
    danger = (s.get('prepare_guardian') or board.get('boss_guards_gate')
              or any(losses.get(p, 0) >= .35 * hp for p in keep)
              or any(t.get('guardian') or t.get('base_kind') == 'enemy' for t in tiles
                     if not t.get('prisonLord')))
    stock = player.get('supplies') or {}
    healing = stock.get('tonics', 0) + 2 * stock.get('largeTonics', 0)
    # The late shield needs 49 candies and cuts damage on every hit.
    # Skipping all rabbit drops saves a few walks but can cost the shield.
    need_candy = stock.get('candies', 0) < NERO_SHIELD_PRICE and needs_nero_shield(player)
    floor = s.get('floor', 0)
    low_healing = healing < (18 if floor >= 19 else 10 if floor >= 12 else 6)
    low_orbs = len(player.get('orbs') or ()) < min(6, player.get('orbCapacity') or 6)
    ingredients = set(orb_shortage(s))
    returning = floor < (s.get('progress') or {}).get('deepest', floor) and board.get('campLit')
    on_return = _orb_stops(s, board.get('camp_position')) if returning and ingredients else {}
    locks = Counter(tiles[p].get('color') for p in _route_locks(board))
    missing = locks - Counter(player.get('keys') or {})
    for p in candidates:
        t = tiles[p]
        kind = t.get('interaction') or t['kind']
        steps = targets[p][0]
        # Count the actual walk to the pickup, then estimate the remaining
        # distance to the objective. Allow one square out and back.
        nearby = steps <= 2 or any(steps + _distance(p, q) <= targets[q][0] + 2 for q in goals)
        if candidates[p][0] >= 125 and kind in ('enemy', 'door'):
            # A cheap fight for permanent growth pays off on every later floor.
            keep.add(p)
        elif _rabbit_reward(t) or kind in ('campfire', 'gearDrop', 'mabel') or t.get('fifthVisit'):
            keep.add(p)
        elif kind == 'rabbitDrop' and t.get('id') == 'candy' and need_candy and targets[p][1] is None:
            keep.add(p)
        elif kind == 'altar' or t.get('cellarProp') == 14:
            keep.add(p)
        elif kind == 'mabelRest' and board.get('campLit'):
            # Late-game resupply only starts after checking the local shop.
            keep.add(p)
        elif kind in ('potion', 'spring') and (hurt or danger or nearby):
            keep.add(p)
        elif kind in ('key', 'bloodWriting') and (nearby or t.get('bloodKey') or t.get('color') in missing):
            keep.add(p)
        elif kind in ('fallenHero', 'karlLetter'):
            # A search can pay for two orbs without the mimic risk of a
            # chest. Collect nearby finds before the late weapon upgrade.
            if (floor < 24 and (s.get('difficulty_index') or 0) >= 3
                    and not returning and steps <= 2 and targets[p][1] is None):
                keep.add(p)
                # Passing an adjacent letter for a gem can put it outside
                # the two-step search radius. Leave urgent objectives first.
                if (steps <= 1 and not hurt and not s.get('prepare_guardian')
                        and floor >= (s.get('progress') or {}).get('deepest', floor)):
                    score, distance, order = candidates[p]
                    candidates[p] = (max(score, 251), distance, order)
        elif kind in ('gem', 'orbCase', 'soulFragment') or kind == 'book' and (nearby or danger or floor < 9):
            keep.add(p)
        elif kind in ('orb', 'bearDrop') and (nearby or (danger and low_orbs)
                                             or kind == 'orb' and (low_orbs or steps <= 4 or p in on_return)
                                             and t.get('element') in ingredients):
            keep.add(p)
        elif kind == 'goldChest':
            # Short routes can reach the last market almost broke. Take
            # a nearby unlocked chest without adding a fight or a key to
            # the approach. Leave room for a mimic in the chest itself.
            cheap_gold = (9 <= floor < 22 and (s.get('difficulty_index') or 0) >= 3
                          and not hurt and not returning and not t.get('chest_cost')
                          and steps <= 3 and targets[p][1] is None
                          and (low_healing or low_orbs or player.get('gold', 0) < 250))
            if floor < 9 or nearby and p in route or cheap_gold:
                keep.add(p)
        elif kind == 'enemy' and floor < 9 and low_healing and losses[p] <= .04 * hp:
            keep.add(p)
        elif kind in ('mabelRest', 'polarBear') and forge_ready(s):
            keep.add(p)
        elif kind == 'whiteCrow':
            if stock.get('candies', 0) >= NERO_SHIELD_PRICE and needs_nero_shield(player):
                keep.add(p)
        elif kind in _VENDORS and (hurt or missing or low_healing or (danger and low_orbs)):
            keep.add(p)
        elif t.get('decoration') == 'mabelTrace' or t.get('orbLessonGuard'):
            keep.add(p)
    return {p: rank for p, rank in candidates.items() if p in keep} or candidates


def _defense_budget(s: dict, normal: float) -> float:
    """Spend spare recovery on permanent defense before leaving a cleared floor."""
    board, player = s['map'], s['player']
    stock = player.get('supplies') or {}
    hp = player['hp']
    maximum = player.get('max_hp') or hp
    if (s.get('strategy') == 'fast' or not board.get('gate_ready') or board.get('terminalRoom')
            or board.get('boss_guards_gate') or _portal(board) or s.get('prepare_guardian')
            or s.get('supply_store') is not None or s.get('target_floor') is not None
            or s.get('floor', 0) >= 21 or hp < .8 * maximum
            or stock.get('tonics', 0) < 12 or len(player.get('orbs') or ()) < 5):
        return normal
    spot = _free_heal_target(s, allow_full=True)
    if spot is None:
        return normal
    # Count just one reachable heal and one small tonic. They pay for the
    # detour afterwards, never for surviving it. Keep a full fifth of HP.
    free = player.get('potion_heal') or 0
    tonic = min(player.get('tonic_heal') or 0, .3 * maximum)
    return max(normal, min(hp - .2 * maximum, normal + tonic + free))


def _rank_branches(s: dict, targets: dict, scores: dict, losses: dict,
                   opening: dict | None = None) -> dict:
    """Promote the first obstacle only if the whole detour is worth taking.

    A score above the stairs (92) is an optional detour. Keep the main path
    available even when a mandatory fight exceeds the discretionary budget.
    """
    board, player = s['map'], s['player']
    tiles, hp = board['tiles'], player['hp']
    maximum = player.get('max_hp') or hp
    farming, upgrade, heal = _loss_limits(s)
    rewards = s.get('strategy') == 'rewards' and not s.get('sweep') and not board.get('terminalRoom')
    locks = _route_locks(board)
    priority = {p: scores[p] for p, (_, blocker, _) in targets.items() if blocker is None}
    # If the stairs are already accessible, a leftover lock is a side trip.
    exit_cell = board.get('exit')
    if board.get('gate_ready') and exit_cell in priority:
        for p in locks & priority.keys():
            priority[p] = 32
    # Early equipment, books and stat gems improve every subsequent floor.
    # A well supplied character can afford a little more for several at once.
    clusters = Counter()
    defense_budget = None
    if (s.get('floor', 0) < 17 and not board.get('boss_guards_gate') and not _portal(board)
            and not s.get('prepare_guardian') and upgrade >= .35 * maximum):
        clusters.update(first for p, (_, first, damage) in targets.items()
                        if first is not None and tiles[p]['kind'] in _PERMANENT_GAINS
                        and damage <= min(.52 * maximum, hp - .4 * maximum))
    for p, (_, blocker, damage) in targets.items():
        first = p if blocker is None else blocker
        if first not in priority:
            continue
        tile, step = tiles[p], tiles[first]
        kind = tile['kind']
        if kind in ('up', 'lever') or scores[p] >= 500 or (
            tile.get('guardian') and not tile.get('prisonLord') and board.get('boss_guards_gate')
        ):
            if blocker is not None or tile.get('guardian'):
                # Clear the lever path before a separate guardian. Its side
                # of the map can contain supplies needed for that battle.
                urgent = scores[p] >= 500 or kind == 'lever' and not step.get('guardian')
                priority[first] = max(priority[first], 93 if urgent else 91)
            continue
        if step.get('guardian') or step.get('prisonLord') or tile.get('guardian'):
            continue
        if blocker is None:
            if (rewards and kind in ('goldChest', 'sealedChest', 'woodChest')
                    and scores[p] > 92 and hp >= .7 * maximum):
                priority[p] = 195
            continue
        damage += _next_loss(p, damage, losses, opening)
        # Credit at most one guaranteed Liev heal, and never rely on it to
        # survive the fight that must trigger it.
        net = max(0, damage - heal) if step['kind'] == 'enemy' else damage
        budget = upgrade
        if kind in _PERMANENT_GAINS and clusters[first] >= 2:
            budget = min(.52 * maximum, hp - .4 * maximum)
        if net > budget and _defense_gain(tile) and hp - damage >= .2 * maximum:
            if defense_budget is None:
                defense_budget = _defense_budget(s, upgrade)
            budget = max(budget, defense_budget)
        if (damage > 0 and hp - damage < .2 * maximum) or net > budget:
            continue
        if gain := _defense_gain(tile):
            value = _defense_priority(player, tiles, gain, first) - 55 * net / maximum
        elif kind == 'altar' and net <= farming and hp - damage >= (.5 if s.get('sweep') else .6) * maximum:
            # The offering itself costs half the current HP. Preserve the
            # same eligibility check after paying for the approach.
            value = 150 if s.get('altar_recovery') else 131
        elif _rabbit_reward(tile) and net <= farming:
            value = 160
        elif kind in _PERMANENT_GAINS or tile.get('bloodKey'):
            value = 155 - 55 * net / maximum
        elif kind == 'campfire' or kind in _VENDORS and scores[p] >= 125:
            value = 126
        elif kind == 'enemy' and tile.get('type') == 'yellowSoul' and scores[p] >= 136:
            value = 134
        elif net <= farming and scores[p] > 92 and (
            kind in ('goldChest', 'woodChest', 'sealedChest', 'key', 'bearDrop', 'rabbitDrop', 'fallenHero')
            or kind == 'enemy' and tile.get('gold', 0) > 0
        ):
            value = 120 if rewards else 101
        else:
            continue
        priority[first] = max(priority[first], value)
    return {p: (score, -targets[p][0], -p) for p, score in priority.items()}


def choose_route(s: dict) -> str | None:
    """Select one reachable event. Always replan after the UI finishes moving."""
    tiles = (s.get('map') or {}).get('tiles') or []
    pos = s.get('pos')
    hp = (s.get('player') or {}).get('hp', 0)
    if len(tiles) != 64 or not isinstance(pos, int) or not 0 <= pos < 64 or hp <= 0:
        return None
    losses = {p: _battle_cost(t, s['player']) for p, t in enumerate(tiles) if t['kind'] == 'enemy'}
    opening = {p: cost for p, raw in losses.items()
               if (cost := opening_spell_cost(tiles[p], s['player'], raw)) < raw}
    scores = _priorities(s, tiles, losses, opening)
    deferred = s.get('defer_guardians') or {}
    # Unknown guardian phases cannot be priced as a zero-damage shortcut to
    # loot. Keep approaching the guardian itself legal.
    path_cost = {p: max(hp, loss) if tiles[p].get('guardian') else loss for p, loss in losses.items()}
    targets = _routes(tiles, pos, scores, path_cost, hp, opening)
    candidates = _rank_branches(s, targets, scores, losses, opening)
    if s.get('field_recovery') or hp <= .55 * s['player'].get('max_hp', hp) or s.get('prepare_guardian'):
        heal = _free_heal_target(s)
        if heal in candidates:
            candidates[heal] = (380, -targets[heal][0], -heal)
    board = s['map']
    guardian = board.get('marySeat') if board.get('terminalRoom') == 'mary' else board.get('exit')
    if guardian in deferred or guardian in candidates:
        # Enter these encounters through prepare_move explicitly. Picking a
        # rabbit or bear on the far side would silently start the same fight.
        for p in _approach_risks(s, targets):
            if p != guardian and (guardian in deferred or scores[p] < 500):
                candidates.pop(p, None)
    if deferred:
        # A lost guardian fight is a reason to resupply. Don't turn a
        # low-value, high-loss monster into a mandatory fallback instead.
        candidates = {p: rank for p, rank in candidates.items()
                      if tiles[p]['kind'] != 'enemy' or rank[0] >= 91 or tiles[p].get('ashTrial')}
    if not candidates:
        if deferred:
            s['blocked_guardian'] = next(iter(deferred.values()))
            return None
        return _approach_exit(s)
    # A scripted HP drop after the Eye can otherwise send the hero all
    # around the empty room. Keep the rescue, persistent rewards and exit.
    if final_room_cleared(s):
        finish = {p: rank for p, rank in candidates.items()
                  if tiles[p]['kind'] not in ('potion', 'spring', 'gem', 'orb', 'orbCase', 'altar')}
        if any(tiles[p]['kind'] in ('ironMaiden', 'mabel', 'up') for p in finish):
            candidates = finish
    # Keep the proven tutorial, recovery, resupply and scripted finale routes
    # in every mode. Both alternatives only rank already legal interactions.
    strategy = s.get('strategy', 'balanced')
    if (strategy == 'fast' and not deferred and not s.get('sweep')
            and s.get('target_floor') is None and s.get('supply_store') is None
            and not s['map'].get('terminalRoom') and not s['map'].get('openingLessonRoute')
            and not (s.get('floor') == 0 and (s.get('progress') or {}).get('firstOrbLesson'))):
        candidates = _fast_candidates(s, targets, candidates, losses)
    target = max(candidates, key=candidates.get)
    if s.get('floor') == 0 and tiles[target]['kind'] == 'orb':
        return f"cell{_lesson_orb_step(s, target, targets[target][0])}"
    pickup = _orb_before_supply(s, target)
    return f"cell{pickup if pickup is not None else target}"
