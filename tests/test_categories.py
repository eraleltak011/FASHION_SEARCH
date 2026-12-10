import json

import httpx
import respx

from app.categories import descendant_ids, load_categories, parse_category_json
from app.providers.yahoo import CATEGORY_ENDPOINT, YahooShoppingProvider
from tests.conftest import DUMMY_CLIENT_ID, FIXTURES


def category_payload() -> dict:
    return json.loads((FIXTURES / "yahoo_category_ok.json").read_text())


def test_parse_category_json_orders_children():
    current, children = parse_category_json(category_payload())
    assert current == {"id": 900, "name": "テスト大", "parent_id": 1}
    assert [c["id"] for c in children] == [901, 902]  # sortOrder 順


@respx.mock
def test_category_json_uses_category_endpoint():
    route = respx.get(CATEGORY_ENDPOINT).mock(
        return_value=httpx.Response(200, json=category_payload())
    )
    with YahooShoppingProvider(DUMMY_CLIENT_ID, sleep=lambda s: None) as p:
        data = p.category_json(900)
    assert route.called and route.calls.last.request.url.params["category_id"] == "900"
    assert parse_category_json(data)[0]["id"] == 900


def test_load_categories_and_descendants(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text(
        "roots:\n"
        "  - {id: 1, name: メンズ, children: [{id: 10, name: パンツ, children: "
        "[{id: 100, name: カーゴ}, {id: 101, name: デニム}]}]}\n",
        encoding="utf-8",
    )
    roots = load_categories(f)
    assert roots[0].children[0].name == "パンツ"
    assert descendant_ids(roots[0].children[0]) == {10, 100, 101}
    assert load_categories(tmp_path / "missing.yaml") == []


def test_categories_endpoint_returns_own_master():
    from fastapi.testclient import TestClient

    import app.main as m

    with TestClient(m.app) as c:
        data = c.get("/api/categories").json()
    ids = [g["id"] for g in data]
    assert "pants" in ids and "other" in ids
    pants = next(g for g in data if g["id"] == "pants")
    assert any(ch["id"] == "cargo" for ch in pants["children"])
