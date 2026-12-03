"""Export display strings for board events and reward receipts from the game configuration."""
import argparse
import json
from pathlib import Path

from tools.build_deep_dive_event_templates import decode_factory


def build(config: Path) -> dict:
    source_hashes = {}

    def records(factory):
        rows, source_hashes[factory] = decode_factory(config, factory)
        # Live reward pools also reference records flagged isInformalData.
        # The observed option/item ID determines what is shown in the UI.
        return rows

    def entry(name, description, **extra):
        return {"name": name, "description": (description or "").replace(r"\n", "\n"), **extra}

    events, options, rewards = {}, {}, {}
    option_ids = set()
    for row in records("RogueEventFactory"):
        if row.get("name"):
            events[row["id"]] = entry(row["name"], row.get("des") or row.get("bookDes"))
        option_ids.update(option["id"] for option in row.get("optionList", ()))
    for row in records("ActivityListFactory"):
        if row["id"] in option_ids and row.get("optionName"):
            options[row["id"]] = entry(row["optionName"], row.get("optionDes"))
    for factory, category in (("RogueEquipmentFactory", "dice"), ("RogueBuffFactory", "buff")):
        for row in records(factory):
            if row.get("name"):
                rewards[row["id"]] = entry(row["name"], row.get("des"), category=category)
    return {"source_hashes": source_hashes, "events": events, "options": options, "rewards": rewards}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="Installed Patch/BinaryConfig directory")
    parser.add_argument("--output", type=Path, default=Path("plans/resonance_pc/data/meta/deep_dive_display.json"))
    args = parser.parse_args()
    args.output.write_text(json.dumps(build(args.config), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
