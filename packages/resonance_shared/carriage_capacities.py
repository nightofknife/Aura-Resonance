"""Per-carriage base cargo space and passenger seats in the CN client."""

# Patch/BinaryConfig/HomeCoachFactory.bin, client 1.7.905
# SHA-256: 7177c834dc2a7a6cd9019ab2a5b7927c6440512b1161127a36c9cc22b999de8a
# Keys are the displayed name. Values are (space, passengerCapacity).
# Initial and buildable variants with the same name have the same capacities.
CARRIAGE_CAPACITIES: dict[str, tuple[int, int]] = {
    "车长室": (25, 0),
    "护卫队车厢": (50, 0),
    "基础客厢": (50, 64),
    "标准客厢": (50, 64),
    "轻型货厢": (80, 0),
    "标准货厢": (100, 0),
    "重型货厢": (120, 0),
    "武装车厢": (25, 0),
    "采矿车厢": (100, 0),  # The Train Battle variant.
}
