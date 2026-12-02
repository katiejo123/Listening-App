"""Saved recipes, and turning "I want to make baked potato soup" into grocery items you don't already have."""
from __future__ import annotations

import json
import re

from . import lists as L
from .config import data_path


def _path(cfg: dict):
    return data_path(cfg, "recipes.json")


def load(cfg: dict) -> list[dict]:
    try:
        return json.loads(_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def save_all(cfg: dict, recipes: list[dict]) -> None:
    _path(cfg).write_text(json.dumps(recipes, indent=1, ensure_ascii=False), encoding="utf-8")


def clean_ingredients(raw) -> list[dict]:
    out = []
    for r in raw or []:
        item = L.clean(r.get("item"), 60)
        if not item:
            continue
        out.append({"item": item, "qty": L.clean(r.get("qty"), 30), "store": L.clean(r.get("store"), 40),
                    "staple": bool(r.get("staple"))})
    return out[:60]


def validate(name: str, ingredients, notes: str = "") -> dict:
    name = L.clean(name, 60)
    ing = clean_ingredients(ingredients)
    if not name:
        raise ValueError("Give the recipe a name.")
    if not ing:
        raise ValueError("Add at least one ingredient.")
    return {"name": name, "ingredients": ing, "notes": (notes or "").strip()[:600]}


def upsert(cfg: dict, recipe: dict, old_name: str | None = None) -> None:
    rs = load(cfg)
    target = L.norm_text(old_name or recipe["name"])
    rs = [r for r in rs if L.norm_text(r["name"]) != target and L.norm_text(r["name"]) != L.norm_text(recipe["name"])]
    rs.append(recipe)
    rs.sort(key=lambda r: r["name"].lower())
    save_all(cfg, rs)


def delete(cfg: dict, name: str) -> bool:
    rs = load(cfg)
    keep = [r for r in rs if L.norm_text(r["name"]) != L.norm_text(name)]
    save_all(cfg, keep)
    return len(keep) != len(rs)


def find(cfg: dict, name: str) -> dict | None:
    """Match 'baked potato soup' to a saved 'Baked Potato Soup', ignoring word order, plurals and 'the'."""
    want = set(L.norm_text(name).split())
    best, score = None, 0.0
    for r in load(cfg):
        have = set(L.norm_text(r["name"]).split())
        if not have or not want:
            continue
        s = len(have & want) / max(len(have | want), 1)
        if s > score:
            best, score = r, s
    return best if score >= 0.67 else None


def _line(ing: dict) -> str:
    return ing["item"] + (f" - {ing['qty']}" if ing.get("qty") else "")


def plan(cfg: dict, ingredients: list[dict], include_staples: bool = False) -> dict:
    """Which ingredients would be added, and which are already on the grocery list."""
    items = L.read(cfg, "grocery")
    need, have = [], []
    for ing in ingredients:
        if ing.get("staple") and not include_staples:
            continue
        n = L.norm_text(ing["item"])
        same = [i for i in items if L.norm_text(i["text"]) == n]
        (have if any(not i["done"] for i in same) else need).append(ing)
    return {"need": need, "have": have}


def apply(cfg: dict, con, recipe: dict, include_staples: bool = False, now: float | None = None) -> dict:
    """Put what's missing on the grocery list, keeping each ingredient's store and remembered aisle."""
    p = plan(cfg, recipe["ingredients"], include_staples)
    added = []
    for ing in p["need"]:
        action, _ = L.add_or_restock(cfg, "grocery", _line(ing), ing.get("store", ""), con=con, now=now)
        if action != "already":
            added.append(ing["item"])
    return {"added": added, "already": [i["item"] for i in p["have"]]}


def save_suggested(cfg: dict, recipe: dict) -> None:
    """A recipe Claude spelled out is kept so it's saved for next time (never overwrites one you wrote)."""
    if recipe.get("name") and not find(cfg, recipe["name"]):
        try:
            upsert(cfg, {**validate(recipe["name"], recipe.get("ingredients")), "source": "suggested"})
        except ValueError:
            pass
