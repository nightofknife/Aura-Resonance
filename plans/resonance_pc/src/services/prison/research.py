"""Link each live research-store item to the production method it really unlocks."""
from __future__ import annotations

from collections import Counter

from .catalog import load_catalog
from .model import number


def offers(s, budget, listings=None):
    """No listing is exchangeable until its item ID and remaining stock agree."""
    data = load_catalog()
    listed = Counter((r.get("commodity_id"), r.get("item_id")) for r in listings or ()
                     if r.get("remain") == 1)
    learned = set(s.get("formulas") or ())
    demand = {r.get("goods_id") for key in ("orders", "weekly") for r in s.get(key) or ()
              if r.get("state") in {"active", "available", "insufficient", "accepted", "unaccepted"}}
    choices = {"exchangeable_recipes": [], "locked_train_recipes": []}
    for key, target in (("recipes", "exchangeable_recipes"), ("train", "locked_train_recipes")):
        for rid, recipe in data[key].items():
            book = recipe.get("blueprint") or {}
            item, commodity = book.get("item_id"), book.get("commodity_id")
            if (not item or not commodity or item in learned or book.get("materials")
                    or (listings is not None and listed[commodity, item] != 1)
                    or number(s.get("research_level")) < book.get("research_level", 1)
                    or number(budget.get("coins")) < book.get("coins", 0)
                    or number(budget.get("tickets")) < book.get("tickets", 0)):
                continue
            if key == "train" and (number(s.get("train_level")) < recipe["tier"] or recipe["conflict"]
                                   or any(number((s.get("train_core") or {}).get(k)) < n
                                          for k, n in recipe["core"].items())):
                continue
            if recipe["goods_id"] not in demand and s.get("level") != s.get("level_cap"):
                continue
            choices[target].append(int(rid))
    return choices


def book_required(s, budget, capabilities):
    if "unlock_recipe" not in capabilities or not s.get("research_level"):
        return False
    choices = offers(s, budget)
    return (("schedule" in capabilities and bool(choices["exchangeable_recipes"]))
            or ("manufacture" in capabilities and bool(choices["locked_train_recipes"])))
