"""Yahoo!ショッピングのカテゴリ（ジャンル）階層。

config/yahoo_categories.yaml は scripts/fetch_categories.py がカテゴリID取得 API から生成する。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CATEGORIES_FILE = Path(__file__).resolve().parent.parent / "config" / "yahoo_categories.yaml"


@dataclass
class CategoryNode:
    id: int
    name: str
    children: list[CategoryNode] = field(default_factory=list)


def _items(container: Any) -> list[Any]:
    """APIのJSONは {"0": {...}, "1": {...}, "_container": "..."} 形式。"""
    if not isinstance(container, dict):
        return []
    keys = sorted((k for k in container if k.isdigit()), key=int)
    return [container[k] for k in keys]


def parse_category_json(data: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(現在のカテゴリ{id,name,parent_id}, 子カテゴリ[{id,name,sort}])"""
    result = _items(data.get("ResultSet", {}))
    if not result:
        raise ValueError("unexpected category response")
    cats = result[0]["Result"]["Categories"]
    cur = cats["Current"]
    current = {
        "id": int(cur["Id"]),
        "name": cur["Title"]["Short"],
        "parent_id": int(cur["ParentId"]),
    }
    children = [
        {
            "id": int(c["Id"]),
            "name": c["Title"]["Short"],
            "sort": int(c.get("_attributes", {}).get("sortOrder", 0)),
        }
        for c in _items(cats.get("Children", {}))
    ]
    children.sort(key=lambda c: c["sort"])
    return current, children


def load_categories(path: Path = CATEGORIES_FILE) -> list[CategoryNode]:
    if not path.exists():
        return []
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    def build(d: dict[str, Any]) -> CategoryNode:
        return CategoryNode(
            id=int(d["id"]), name=d["name"], children=[build(c) for c in d.get("children", [])]
        )

    return [build(r) for r in doc.get("roots", [])]


def descendant_ids(node: CategoryNode) -> set[int]:
    ids = {node.id}
    for c in node.children:
        ids |= descendant_ids(c)
    return ids
