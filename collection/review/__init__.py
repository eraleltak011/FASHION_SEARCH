"""LLM・人の判断の作業口: 機械では決められなかった項目だけを出し、判断を検証して反映する。

  python -m collection review list --type extraction|category|grouping|brand --limit 20 --json
  python -m collection review apply decisions.json [--by llm|user]
  python -m collection review status

出力は判断に必要な最小限（ID・入力のハッシュ・判断材料・許される出力の形）。全商品や生JSONは出さない。
反映するときに機械的に確かめること:
- ID の商品が存在し、今も判断待ち（または判断済みの更新）であること
- input_hash が今の入力と同じこと（判断した後に商品名・説明が変わっていたら受け付けない）
- 値が許された形・範囲であること。実寸・素材は evidence（入力の原文）に値の数字が入っていること
- 同じ判断の二重登録はしない。人（user）の判断は LLM の判断で上書きしない
- 機械の加工で決まった項目は LLM の判断で上書きしない（人の判断だけが上書きできる）
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from app.category_master import FALLBACK_ID, get_master
from app.extraction import MATERIALS
from app.grouping import BrandResolver
from app.masters import NO_BRAND, brand_key
from app.storage.repository import MEASURE_FIELDS, Repository
from collection.config import CollectionConfig, stable_hash
from collection.processors.common import (
    DECIDABLE_UNITS,
    MATERIAL_WORDS,
    MEASURE_WORDS,
    norm_text,
    unit_hash,
    unit_text,
)
from collection.repository import CollectionRepository

TYPES = ("extraction", "category", "grouping", "brand")
TYPE_UNITS = {"extraction": ("measurements", "materials"), "category": ("category",)}
EXCERPT_CHARS = 1500
WINDOW = 160

OUTPUT_FORMATS: dict[str, Any] = {
    "extraction": {
        "id": "list の id をそのまま",
        "input_hash": "list の input_hash をそのまま",
        "status": "processed（値を読めた） / unknown（入力に情報がない）",
        "value": {
            "measurements": "[{size: 文字列, " + ", ".join(MEASURE_FIELDS) + ": 数値(cm)}]",
            "materials": "[{material: "
            + "/".join(MATERIALS)
            + ", percent: 数値 or null, part: 文字列 or null}]",
        },
        "evidence": "input.text の原文をそのまま抜き出す（value の数字・サイズ名を含むこと）",
        "note": "任意",
        "rules": "推測で埋めない。読めない値は書かない。unknown のとき value は null",
    },
    "category": {
        "id": "list の id",
        "input_hash": "list の input_hash",
        "status": "processed / unknown",
        "value": "allowed_values のカテゴリID（unknown のとき null）",
        "note": "任意",
    },
    "grouping": {
        "id": "list の id",
        "input_hash": "list の input_hash",
        "decision": "same（同じ商品。色違いを含む） / different（別の商品）",
        "note": "判断の理由",
        "rules": "迷うものは書かない（保留）。推測で same にしない",
    },
}


class ReviewError(ValueError):
    pass


def _excerpt(text: str, words: tuple[str, ...]) -> str:
    """判断に使う部分だけ（キーワードの前後）を抜き出す。"""
    spans = []
    for w in words:
        for m in re.finditer(re.escape(w), text):
            spans.append((max(0, m.start() - WINDOW // 4), min(len(text), m.end() + WINDOW)))
    if not spans:
        return text[:EXCERPT_CHARS]
    spans.sort()
    merged = [list(spans[0])]
    for a, b in spans[1:]:
        if a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return " … ".join(text[a:b] for a, b in merged)[:EXCERPT_CHARS]


def pair_hash(info: dict[str, dict[str, Any]], a: str, b: str) -> str | None:
    if a not in info or b not in info:
        return None
    return stable_hash([info[a], info[b]], n=32)


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------
def list_items(
    repo: Repository,
    db: CollectionRepository,
    cfg: CollectionConfig,
    kind: str,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    if kind not in TYPES:
        raise ReviewError(f"type は {TYPES} のどれか")
    # 本文を出してよいか: 種類（extraction など）か、加工単位（measurements など）で指定する
    shared_units = {u for u in TYPE_UNITS.get(kind, ()) if u in cfg.share_input_types}
    share = kind in cfg.share_input_types or bool(shared_units)
    out: dict[str, Any] = {"type": kind, "input_shared": share}
    if kind == "grouping":
        total, cands = repo.pending_candidates(limit, offset)
        items = []
        for c in cands:
            a, b = (c["a"] or {}).get("key"), (c["b"] or {}).get("key")
            if not a or not b:
                continue
            info = db.grouping_info([a, b])
            item: dict[str, Any] = {
                "id": f"grouping:{a}|{b}",
                "input_hash": pair_hash(info, a, b),
                "score": c["score"],
                "reason": c["reason"],
            }
            if share:
                item["input"] = {"a": c["a"], "b": c["b"]}
            items.append(item)
        out.update(total=total, items=items, output_format=OUTPUT_FORMATS["grouping"])
    elif kind == "brand":
        cands = unknown_brands(db)
        out.update(total=len(cands), items=cands[offset : offset + limit] if share else [])
        out["note"] = (
            "未知ブランドの採用・除外・タグ付けは brands.yaml の編集で行う（apply はない）"
        )
    else:
        units = TYPE_UNITS[kind]
        if kind not in cfg.share_input_types and shared_units:
            # 一部の単位だけ本文を出してよいとき（例: measurements）は、その単位だけを出す
            units = tuple(u for u in units if u in shared_units)
            out["units"] = list(units)
        total, rows = db.review_rows(units, limit, offset)
        master = get_master()
        items = []
        for source, pid, unit, h, hit, shop in rows:
            item = {"id": f"{unit}:{source}:{pid}", "unit": unit, "input_hash": h, "shop": shop}
            if kind in cfg.share_input_types or unit in shared_units:
                if kind == "category":
                    names = [
                        g.get("name")
                        for g in [
                            hit.get("genreCategory") or {},
                            *(hit.get("parentGenreCategories") or []),
                        ]
                        if isinstance(g, dict)
                    ]
                    item["input"] = {"name": hit.get("name"), "genres": names}
                else:
                    words = MEASURE_WORDS if unit == "measurements" else MATERIAL_WORDS
                    item["input"] = {
                        "name": hit.get("name"),
                        "text": _excerpt(unit_text(hit), words),
                    }
            items.append(item)
        out.update(total=total, items=items, output_format=OUTPUT_FORMATS[kind])
        if kind == "category":
            out["allowed_values"] = {
                cid: " > ".join(master.path(cid)) for cid in master.nodes if cid != FALLBACK_ID
            }
    if not share:
        out["withheld"] = (
            "商品の本文は出していません。この種類を LLM に渡すかは config/collection.yaml の "
            "review.share_input_types で決めます（ユーザーと確認してから変更）"
        )
    return out


def unknown_brands(db: CollectionRepository, top: int = 200) -> list[dict[str, Any]]:
    """マスタにないブランド（RAW から集計）。表記揺れ・派生ラインらしい既存ブランドを添える。"""
    import yaml

    from collection.config import CONFIG_DIR

    brands = yaml.safe_load((CONFIG_DIR / "brands.yaml").read_text(encoding="utf-8"))["brands"]
    resolver = BrandResolver(brands)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT brand_name, brand_id, count(*), count(DISTINCT external_shop_id), "
            "(array_agg(DISTINCT external_shop_id))[1:5] FROM raw_products "
            "GROUP BY brand_name, brand_id"
        ).fetchall()
    agg: dict[str, dict[str, Any]] = {}
    for name, bid, n, _shops, shop_ids in rows:
        k = brand_key(name)
        if k in NO_BRAND or (bid is not None and bid in resolver.by_id) or k in resolver.by_name:
            continue
        a = agg.setdefault(k, {"brand": name, "brand_ids": [], "items": 0, "shops": set()})
        a["items"] += n
        a["shops"] |= set(shop_ids or [])
        if bid is not None and bid not in a["brand_ids"]:
            a["brand_ids"].append(bid)
    out = []
    for k, a in sorted(agg.items(), key=lambda kv: -kv[1]["items"])[:top]:
        related = sorted(
            {
                resolver.display[c]
                for m, c in resolver.by_name.items()
                if len(m) >= 4 and (k.startswith(m) or m in k)
            }
        )
        out.append(
            {
                "brand": a["brand"],
                "brand_ids": a["brand_ids"],
                "items": a["items"],
                "shops": sorted(a["shops"])[:5],
                "maybe_related_to": related[:3],
            }
        )
    return out


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------
def _num_in(text: str, v: float) -> bool:
    s = str(int(v)) if float(v).is_integer() else str(v)
    return re.search(rf"(?<![\d.]){re.escape(s)}(?![\d])", text) is not None


def validate_value(unit: str, d: dict[str, Any], hit: dict[str, Any]) -> tuple[Any, str | None]:
    """(保存する値, 根拠)。誤りは ReviewError。"""
    status, value = d.get("status"), d.get("value")
    if status not in ("processed", "unknown"):
        raise ReviewError("status は processed / unknown")
    if status == "unknown":
        if value not in (None, [], ""):
            raise ReviewError("unknown のとき value は null")
        return None, None
    if unit == "category":
        master = get_master()
        if not isinstance(value, str) or value not in master.nodes or value == FALLBACK_ID:
            raise ReviewError("value は allowed_values のカテゴリID")
        return value, None
    evidence = d.get("evidence")
    if not isinstance(evidence, str) or not evidence.strip():
        raise ReviewError("evidence（入力の原文）が必要です")
    ev = norm_text(evidence)
    if ev.lower() not in norm_text(unit_text(hit)).lower():
        raise ReviewError("evidence が入力の文章にありません")
    if not isinstance(value, list) or not value:
        raise ReviewError("value は1件以上のリスト")
    out = []
    if unit == "measurements":
        allowed = {"size", *MEASURE_FIELDS}
        for m in value:
            if not isinstance(m, dict) or set(m) - allowed:
                raise ReviewError(f"実寸の項目は {sorted(allowed)} だけ")
            size = m.get("size")
            if not isinstance(size, str) or not 0 < len(size) <= 20:
                raise ReviewError("size は20文字以内の文字列")
            if size.lower() not in ev.lower() and size not in ("不明",):
                raise ReviewError(f"サイズ「{size}」が evidence にありません")
            nums = {k: v for k, v in m.items() if k != "size"}
            if not nums:
                raise ReviewError("実寸の値がありません")
            for k, v in nums.items():
                if isinstance(v, bool) or not isinstance(v, int | float) or not 1 <= v <= 300:
                    raise ReviewError(f"{k} は 1〜300 の数値（cm）")
                if not _num_in(ev, v):
                    raise ReviewError(f"{k}={v} が evidence にありません")
            out.append({"size": size, **{k: float(v) for k, v in nums.items()}})
    elif unit == "materials":
        for m in value:
            if not isinstance(m, dict) or set(m) - {"material", "percent", "part"}:
                raise ReviewError("素材の項目は material / percent / part だけ")
            mat = m.get("material")
            if mat not in MATERIALS:
                raise ReviewError(f"material は {sorted(MATERIALS)} のどれか")
            if not any(w.lower() in ev.lower() for w in MATERIALS[mat]):
                raise ReviewError(f"素材「{mat}」の表記が evidence にありません")
            pct = m.get("percent")
            if pct is not None:
                if isinstance(pct, bool) or not isinstance(pct, int | float) or not 0 < pct <= 100:
                    raise ReviewError("percent は 0〜100 の数値か null")
                if not _num_in(ev, pct):
                    raise ReviewError(f"percent={pct} が evidence にありません")
            part = m.get("part")
            if part is not None and (not isinstance(part, str) or part not in ev):
                raise ReviewError("part は evidence にある語か null")
            out.append({"material": mat, "percent": pct, "part": part})
    return out, evidence.strip()[:500]


def apply_decisions(
    repo: Repository, db: CollectionRepository, decisions: list[dict[str, Any]], by: str
) -> dict[str, Any]:
    if by not in ("llm", "user"):
        raise ReviewError("by は llm / user")
    if not isinstance(decisions, list):
        raise ReviewError("判断は JSON の配列で渡してください")
    result: dict[str, Any] = {"accepted": 0, "duplicate": 0, "rejected": [], "keys": []}
    seen: set[str] = set()
    for d in decisions:
        did = d.get("id") if isinstance(d, dict) else None
        try:
            if not isinstance(did, str):
                raise ReviewError("id がありません")
            if did in seen:
                raise ReviewError("同じ id が2回あります")
            seen.add(did)
            if did.startswith("grouping:"):
                outcome = _apply_grouping(repo, db, d, by)
            else:
                outcome = _apply_unit(db, d, by)
                if outcome == "accepted":
                    _, source, pid = did.split(":", 2)
                    result["keys"].append((source, pid))
            result[outcome] += 1
        except ReviewError as e:
            result["rejected"].append({"id": did, "reason": str(e)})
    return result


def _apply_unit(db: CollectionRepository, d: dict[str, Any], by: str) -> str:
    parts = d["id"].split(":", 2)
    if len(parts) != 3 or parts[0] not in DECIDABLE_UNITS:
        raise ReviewError(f"id は <{'/'.join(DECIDABLE_UNITS)}>:<取得元>:<商品ID>")
    unit, source, pid = parts
    state = db.unit_state(source, pid)
    hit = db.unit_hit(source, pid)  # 商品詳細の文章を足したもの（加工の入力と同じ）
    if state is None or hit is None or unit not in state["units"]:
        raise ReviewError("商品が見つかりません（期限切れで削除された可能性）")
    current = unit_hash(hit, unit)
    if d.get("input_hash") != current or state["units"][unit].get("input_hash") != current:
        raise ReviewError("input_hash が今の入力と違います（判断の後に商品情報が変わった）")
    st = state["units"][unit]
    if (
        by == "llm"
        and st.get("source") in ("batch", "shop_parser")
        and st.get("status") == "processed"
    ):
        raise ReviewError("機械の加工で決まっている項目です（人の判断だけが上書きできる）")
    value, evidence = validate_value(unit, d, hit)
    prev = db.override(source, pid, unit)
    if prev is not None:
        if prev["decided_by"] == "user" and by == "llm":
            raise ReviewError("人の判断があるため LLM の判断では上書きしません")
        if (
            prev["input_hash"] == current
            and prev["status"] == d["status"]
            and prev["value"] == value
            and prev["decided_by"] == by
        ):
            return "duplicate"
    db.save_override(source, pid, unit, current, d["status"], value, evidence, by, d.get("note"))
    return "accepted"


def _apply_grouping(repo: Repository, db: CollectionRepository, d: dict[str, Any], by: str) -> str:
    body = d["id"][len("grouping:") :]
    a, sep, b = body.partition("|")
    if not sep or not a or not b or a == b:
        raise ReviewError("id は grouping:<商品A>|<商品B>")
    decision = d.get("decision")
    if decision not in ("same", "different"):
        raise ReviewError("decision は same / different")
    info = db.grouping_info([a, b])
    h = pair_hash(info, a, b)
    if h is None:
        raise ReviewError("商品が見つかりません（期限切れで削除された可能性）")
    if d.get("input_hash") != h:
        raise ReviewError("input_hash が今の商品情報と違います")
    prev = db.group_decision(a, b)
    if prev is not None:
        prev_decision, prev_by = prev
        if prev_by == "user" and by == "llm":
            raise ReviewError("人の判断があるため LLM の判断では上書きしません")
        if prev_decision == decision and (prev_by == by or {prev_by, by} <= {"llm", "claude"}):
            return "duplicate"
    repo.save_decision(a, b, decision, by, d.get("note"))
    return "accepted"


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------
def review_status(repo: Repository, db: CollectionRepository) -> dict[str, Any]:
    units = db.unit_counts()
    with db.connect() as conn:
        (cands,) = conn.execute("SELECT count(*) FROM group_candidates").fetchone()
        by = dict(
            conn.execute("SELECT decided_by, count(*) FROM product_overrides GROUP BY 1").fetchall()
        )
        gd = dict(
            conn.execute("SELECT decided_by, count(*) FROM group_decisions GROUP BY 1").fetchall()
        )
    pending = Counter()
    for kind, us in TYPE_UNITS.items():
        for u in us:
            pending[kind] += units.get(u, {}).get("review", 0)
    return {
        "pending": {**dict(pending), "grouping": cands},
        "units": units,
        "overrides": by,
        "group_decisions": gd,
    }
