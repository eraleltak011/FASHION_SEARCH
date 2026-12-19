import logging

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app.config import MissingCredentialsError, Settings, get_settings
from app.extraction import extract_all, extract_measurements
from app.logging_setup import RedactSecretsFilter
from app.providers.base import (
    AuthenticationError,
    BadRequestError,
    InvalidResponseError,
    RateLimitError,
    SearchQuery,
    TransientError,
)
from app.providers.yahoo import ENDPOINT, YahooShoppingProvider, to_product
from tests.conftest import DUMMY_CLIENT_ID


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def provider(clock):
    p = YahooShoppingProvider(
        DUMMY_CLIENT_ID, min_interval=1.5, max_retries=2, sleep=clock.sleep, clock=clock.now
    )
    yield p
    p.close()


Q = SearchQuery(keyword="TEST", results=5, condition="new", in_stock=True)


def error_body(msg: str) -> dict:
    return {"Error": {"Message": msg}}


# ---------------------------------------------------------------- 認証情報
def test_missing_client_id_raises():
    with pytest.raises(MissingCredentialsError) as ei:
        Settings().require_yahoo_client_id()
    assert "YAHOO_CLIENT_ID" in str(ei.value)


def test_blank_client_id_raises(monkeypatch):
    monkeypatch.setenv("YAHOO_CLIENT_ID", "   ")
    with pytest.raises(MissingCredentialsError):
        Settings().require_yahoo_client_id()


@pytest.mark.parametrize("quote", ['"', "'"])
def test_quoted_client_id_is_unquoted(monkeypatch, quote):
    # docker run --env-file は .env の引用符を値に残す
    monkeypatch.setenv("YAHOO_CLIENT_ID", f"{quote}{DUMMY_CLIENT_ID}{quote}")
    assert Settings().require_yahoo_client_id() == DUMMY_CLIENT_ID
    monkeypatch.setenv("YAHOO_CLIENT_ID", f"{quote}{quote}")
    with pytest.raises(MissingCredentialsError):
        Settings().require_yahoo_client_id()


def test_settings_repr_hides_secret(monkeypatch):
    monkeypatch.setenv("YAHOO_CLIENT_ID", DUMMY_CLIENT_ID)
    s = Settings()
    assert DUMMY_CLIENT_ID not in repr(s)
    assert DUMMY_CLIENT_ID not in str(s.model_dump())


def test_min_interval_below_official_limit_rejected():
    with pytest.raises(ValueError):
        YahooShoppingProvider(DUMMY_CLIENT_ID, min_interval=0.5)


# ---------------------------------------------------------------- パラメータ
def test_build_params_maps_official_names():
    q = SearchQuery(
        keyword="x",
        brand_ids=(1, 2),
        category_ids=(3,),
        shop_id="s",
        condition="new",
        in_stock=True,
        price_from=100,
        price_to=200,
        sort="+price",
    )
    p = YahooShoppingProvider.build_params(q)
    assert p == {
        "results": "20",
        "start": "1",
        "query": "x",
        "brand_id": "1,2",
        "genre_category_id": "3",
        "seller_id": "s",
        "condition": "new",
        "in_stock": "true",
        "price_from": "100",
        "price_to": "200",
        "sort": "+price",
    }
    assert "appid" not in p


def test_build_params_position_limit():
    with pytest.raises(ValueError):
        YahooShoppingProvider.build_params(SearchQuery(keyword="x", start=990, results=20))


# ---------------------------------------------------------------- 正常系
@respx.mock
def test_parse_ok_response(provider, ok_payload):
    route = respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    r = provider.search(Q)
    assert route.called
    sent = route.calls.last.request.url.params
    assert sent["appid"] == DUMMY_CLIENT_ID
    assert sent["condition"] == "new" and sent["in_stock"] == "true"
    assert r.total_available == 123 and r.returned == 2
    p = r.products[0]
    assert p.brand == "TEST BRAND" and p.brand_id == 11111
    assert p.shop.shop_id == "teststore"
    assert p.source_product_id == "teststore_tb-0001"
    assert p.image_url.endswith("600.jpg")
    assert p.category_path == ["ファッション", "パンツ"]
    assert p.availability.item_in_stock is True
    # 商品全体の在庫からサイズ別在庫を推測しない
    assert p.availability.by_size == "unknown"


@respx.mock
def test_missing_fields_become_none(provider, ok_payload):
    respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    p = provider.search(Q).products[1]
    assert p.brand is None and p.price is None and p.shop is None
    assert p.product_url is None and p.source_product_id is None
    assert p.availability.item_in_stock is False


def test_first_result_position_alias(provider, ok_payload):
    ok_payload.pop("firstResultsPosition")
    ok_payload["firstResultPosition"] = 21
    with respx.mock:
        respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
        assert provider.search(Q).first_position == 21


# ---------------------------------------------------------------- エラー系
@pytest.mark.parametrize(
    ("status", "exc"),
    [(400, BadRequestError), (401, AuthenticationError), (403, AuthenticationError)],
)
@respx.mock
def test_non_retryable_errors_stop_immediately(provider, clock, status, exc):
    route = respx.get(ENDPOINT).mock(
        return_value=httpx.Response(status, json=error_body("something wrong"))
    )
    with pytest.raises(exc) as ei:
        provider.search(Q)
    assert route.call_count == 1  # 再試行しない
    assert ei.value.status_code == status
    assert clock.sleeps == []


@respx.mock
def test_429_retries_then_raises(provider, clock):
    route = respx.get(ENDPOINT).mock(
        return_value=httpx.Response(429, json=error_body("Too Many Requests"))
    )
    with pytest.raises(RateLimitError):
        provider.search(Q)
    assert route.call_count == 3  # 初回 + 再試行2回
    assert len(clock.sleeps) >= 2


@respx.mock
def test_429_respects_retry_after(provider, clock, ok_payload):
    respx.get(ENDPOINT).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "180"}),
            httpx.Response(200, json=ok_payload),
        ]
    )
    provider.search(Q)
    assert 180 in clock.sleeps  # Retry-After が既定の待ち時間より長ければそれに従う


@respx.mock
def test_429_waits_long_enough(provider, clock, ok_payload):
    respx.get(ENDPOINT).mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json=ok_payload)]
    )
    provider.search(Q)
    assert max(clock.sleeps) >= 30  # 同一URLの短時間再送を避ける


@pytest.mark.parametrize("status", [500, 502, 503, 504])
@respx.mock
def test_5xx_retries_then_succeeds(provider, ok_payload, status):
    route = respx.get(ENDPOINT).mock(
        side_effect=[httpx.Response(status), httpx.Response(200, json=ok_payload)]
    )
    assert provider.search(Q).returned == 2
    assert route.call_count == 2


@respx.mock
def test_5xx_retry_limit(provider):
    route = respx.get(ENDPOINT).mock(return_value=httpx.Response(503))
    with pytest.raises(TransientError) as ei:
        provider.search(Q)
    assert route.call_count == 3
    assert ei.value.status_code == 503


@respx.mock
def test_timeout_retry_limit(provider):
    route = respx.get(ENDPOINT).mock(side_effect=httpx.ReadTimeout("timed out"))
    with pytest.raises(TransientError, match="timed out"):
        provider.search(Q)
    assert route.call_count == 3


@respx.mock
def test_connect_error_retries(provider, ok_payload):
    respx.get(ENDPOINT).mock(
        side_effect=[httpx.ConnectError("boom"), httpx.Response(200, json=ok_payload)]
    )
    assert provider.search(Q).returned == 2


@respx.mock
def test_invalid_json(provider):
    respx.get(ENDPOINT).mock(return_value=httpx.Response(200, content=b"<html>not json"))
    with pytest.raises(InvalidResponseError, match="invalid JSON"):
        provider.search(Q)


@respx.mock
def test_schema_mismatch(provider):
    respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json={"hits": "oops"}))
    with pytest.raises(InvalidResponseError, match="schema"):
        provider.search(Q)


# ---------------------------------------------------------------- レート制御
@respx.mock
def test_rate_limiter_spaces_requests(provider, clock, ok_payload):
    respx.get(ENDPOINT).mock(return_value=httpx.Response(200, json=ok_payload))
    provider.search(Q)
    provider.search(Q)
    assert clock.sleeps and clock.sleeps[0] == pytest.approx(1.5)


# ---------------------------------------------------------------- 漏洩防止
@pytest.mark.parametrize("status", [400, 401, 403, 429, 500])
@respx.mock
def test_client_id_not_leaked_in_errors_or_logs(provider, caplog, status):
    # サーバーがエラー本文に Client ID を含めて返してきた場合も伏せ字にする
    respx.get(ENDPOINT).mock(
        return_value=httpx.Response(status, json=error_body(f"bad appid={DUMMY_CLIENT_ID}"))
    )
    caplog.set_level(logging.DEBUG)
    with pytest.raises(Exception) as ei:
        provider.search(Q)
    assert DUMMY_CLIENT_ID not in str(ei.value)
    assert ei.value.__cause__ is None  # httpx の例外（URLを含む）を連鎖させない
    assert ei.value.__suppress_context__ is True
    assert DUMMY_CLIENT_ID not in caplog.text


@respx.mock
def test_client_id_not_leaked_on_timeout(provider, caplog):
    respx.get(ENDPOINT).mock(side_effect=httpx.ReadTimeout("timed out"))
    caplog.set_level(logging.DEBUG)
    with pytest.raises(TransientError) as ei:
        provider.search(Q)
    assert DUMMY_CLIENT_ID not in str(ei.value)
    assert ei.value.__suppress_context__ is True
    assert DUMMY_CLIENT_ID not in caplog.text


def test_redact_filter():
    rec = logging.LogRecord(
        "x", logging.INFO, __file__, 1, "url=%s", (f"?appid={DUMMY_CLIENT_ID}",), None
    )
    RedactSecretsFilter([DUMMY_CLIENT_ID]).filter(rec)
    assert DUMMY_CLIENT_ID not in rec.getMessage()


# ---------------------------------------------------------------- 正規化・抽出
def test_extraction_from_fixture(ok_payload):
    from app.providers.yahoo import YHit

    hit = YHit.model_validate(ok_payload["hits"][0])
    ex = extract_all(hit.name, hit.head_line, hit.description)
    mats = {(m.material, m.percent, m.part) for m in ex.materials}
    assert ("nylon", 100.0, "表地") in mats
    assert ("polyester", 100.0, "裏地") not in mats  # 裏地は保存しない
    assert "ripstop" in {f.name for f in ex.fabric_structure}
    sizes = {m.size: m for m in ex.measurements}
    assert sizes["M"].hem_width_cm == 21 and sizes["L"].thigh_width_cm == 33
    assert all(m.availability is None for m in ex.measurements)  # サイズ別在庫は推測しない
    assert ex.model_number == "TB-0001"
    assert ex.measurements[0].evidence.source_field == "description"


def test_extraction_unknown_when_no_text():
    ex = extract_all(None, None, None)
    assert ex.materials_status == "unknown"
    assert ex.measurements_status == "unknown"


def test_extraction_not_found_vs_unknown():
    ex = extract_all("ただの商品名", None, None)
    assert ex.materials_status == "not_found"
    assert ex.measurements_status == "unknown"  # 説明文が無いので判定不能


def test_ura_ke_is_not_wool():
    ex = extract_all(None, None, "裏毛 綿100%")
    assert {m.material for m in ex.materials} == {"cotton"}
    assert "french_terry" in {f.name for f in ex.fabric_structure}


def test_to_product_condition_unknown_value():
    from app.providers.yahoo import YHit

    assert to_product(YHit(condition="other")).condition is None


# ---------------------------------------------------------------- FastAPI
def test_health_without_credentials():
    from app.main import app

    with TestClient(app) as c:
        r = c.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "yahoo_client_id_configured": False}


def test_extraction_percent_first_and_english():
    ex = extract_all(None, None, "素材:FACE:100% Polyester 別布:Nylon92%、Polyester8%")
    mats = {(m.material, m.percent, m.part) for m in ex.materials}
    assert ("polyester", 100.0, "FACE") in mats
    assert ("nylon", 92.0, "別布") in mats
    assert ("polyester", 8.0, "別布") in mats
    assert len(ex.materials) == 3  # 同じ箇所を二重に数えない


def test_model_number_variants():
    assert extract_all(None, None, "品番 ｜FNI30242B0001 / X").model_number == "FNI30242B0001"
    assert (
        extract_all(None, None, "ブランド品番:FTT36261B0003 素材").model_number == "FTT36261B0003"
    )
    assert extract_all(None, None, "型番 / ID:FNI30251B0001").model_number == "FNI30251B0001"


# 以下の説明文は、実測で確認した「書き方のパターン」を再現した架空の文字列（数値も架空）
def test_measurements_parenthesized_size_labels():
    text = (
        "素材:コットン100% 1(S/28インチ相当):股上30cm 股下70cm ウエスト76cm 裾幅20cm "
        "2(M/30インチ相当):股上31cm 股下71cm ウエスト80cm 裾幅21cm MADE IN JAPAN"
    )
    ms, ambiguous = extract_measurements(text, "description")
    assert [m.size for m in ms] == ["1", "2"]
    assert ms[0].hem_width_cm == 20 and ms[1].waist_cm == 80
    assert ambiguous is False


def test_measurements_glued_numbers_are_not_guessed():
    # 改行が消えて次サイズの「46」が裾幅に連結しているケース
    text = (
        "■size44 ウエスト70 股上30 股下60 わたり幅30 裾幅20.546 ウエスト74 股上31 裾幅21 ■Made in"
    )
    ms, ambiguous = extract_measurements(text, "description")
    assert ambiguous is True
    assert len(ms) == 1 and ms[0].size == "44"
    assert ms[0].waist_cm == 70 and ms[0].thigh_width_cm == 30
    assert ms[0].hem_width_cm is None  # 20.5 か 20.546 かを推測しない


def test_measurements_circumference_and_range_notes():
    text = "■size1 ウエスト(ぐるり)60-80cm わたり(ぐるり)70cm 股上30cm 裾幅20cm ■Made in"
    ms, _ = extract_measurements(text, "description")
    assert ms[0].waist_cm == 60
    assert "waist_cm:range 60-80" in ms[0].notes
    # わたり(ぐるり)70cm は一周なので2で割る（2026-12-11 ユーザー判断）
    assert ms[0].thigh_width_cm == 35 and "thigh_width_cm:from_circumference" in ms[0].notes


def test_size_list_without_measurements_is_ignored():
    ms, _ = extract_measurements("■サイズ:2(M),3(L),4(XL) ■素材:コットン100%", "description")
    assert ms == []


# ---------------------------------------------------------------- Web画面・/api/search
@pytest.fixture
def web_client(monkeypatch, db):
    import app.main as m

    monkeypatch.setenv("YAHOO_CLIENT_ID", DUMMY_CLIENT_ID)
    get_settings.cache_clear()
    with TestClient(m.app) as c:
        yield c


def test_index_page_has_credit_and_csp(web_client):
    r = web_client.get("/")
    assert r.status_code == 200
    assert "Webサービス by Yahoo! JAPAN" in r.text
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert web_client.get("/static/js/search.js").status_code == 200


def test_options_only_confirmed_ids(web_client):
    data = web_client.get("/api/options").json()
    names = {b["name"] for b in data["brands"]}
    assert "STILL BY HAND" in names
    assert "ARAN" not in names  # brand_id 未確認のブランドは出さない
    assert all(b["brand_ids"] for b in data["brands"])
    assert all(s["seller_id"] for s in data["shops"])


@pytest.mark.parametrize(
    "params",
    [
        {"q": "x", "sort": "-score"},
        {"q": "x", "brand_ids": "a,b"},
        {"seller_id": "../etc"},
        {"category": "nope"},
        {"results": 101},
    ],
)
def test_api_search_validation(web_client, params):
    assert web_client.get("/api/search", params=params).status_code in (400, 422)


def test_material_part_far_from_label_and_order():
    ex = extract_all(
        None,
        None,
        "■material＜表地＞毛60% ポリエステル30% アクリル4% レーヨン3% ナイロン3%"
        "＜裏地＞ポリエステル100%",
    )
    got = [(m.material, m.percent, m.part) for m in ex.materials]
    assert got == [
        ("wool", 60.0, "表地"),
        ("polyester", 30.0, "表地"),
        ("acrylic", 4.0, "表地"),
        ("rayon", 3.0, "表地"),
        ("nylon", 3.0, "表地"),
    ]


def test_image_size_validation():
    p = YahooShoppingProvider.build_params(SearchQuery(keyword="x", image_size=300))
    assert p["image_size"] == "300"
    with pytest.raises(ValueError):
        YahooShoppingProvider.build_params(SearchQuery(keyword="x", image_size=500))
