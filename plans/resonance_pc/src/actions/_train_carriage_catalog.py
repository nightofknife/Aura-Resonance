"""Distinct nonempty display names from the game's HomeCoachFactory.name field."""

from packages.resonance_shared.carriage_capacities import CARRIAGE_CAPACITIES

CARRIAGE_NAMES = tuple(CARRIAGE_CAPACITIES)
PROTECTED_HEAD_CARRIAGES = ("车长室", "护卫队车厢", "基础客厢")
