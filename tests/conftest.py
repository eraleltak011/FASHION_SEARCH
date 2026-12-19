import json
from pathlib import Path

import psycopg
import pytest

from app.config import MissingCredentialsError, get_settings

FIXTURES = Path(__file__).parent / "fixtures"
# 架空の値。実際の Client ID ではない
DUMMY_CLIENT_ID = "dummy-client-id-for-tests-0000"
TEST_DB = "fashion_search_test"  # 本番データ（fashion_search）には触れない


@pytest.fixture
def ok_payload() -> dict:
    return json.loads((FIXTURES / "yahoo_search_ok.json").read_text())


@pytest.fixture(autouse=True)
def _isolate_settings(monkeypatch, tmp_path):
    import app.main as m

    # ホストやコンテナの実環境変数をテストに持ち込まない
    for k in ("YAHOO_CLIENT_ID", "YAHOO_MIN_INTERVAL_SEC", "YAHOO_MAX_RETRIES"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("POSTGRES_DB", TEST_DB)
    monkeypatch.setenv("RAW_DIR", str(tmp_path / "raw"))
    get_settings.cache_clear()
    m._provider = m._service = None
    m.clear_summary_cache()  # 集計のキャッシュをテストごとに空にする
    yield
    m._provider = m._service = None
    get_settings.cache_clear()


@pytest.fixture
def db():
    """テスト用DBを空にして使う。DBに接続できない環境ではスキップ。"""
    from app.storage.repository import Repository

    try:
        repo = Repository(get_settings().database_conninfo())
        repo.migrate()
        with repo.connect() as conn:
            conn.execute(
                "TRUNCATE search_results, search_requests, products, product_variants, "
                "product_measurements, raw_products, "
                "product_processing, product_overrides, collection_runs, collection_tasks, "
                "collection_meta, legacy_migration, migration_snapshots, hidden_brands, unwanted_brands, "
                "colorme_pages, item_details, product_sizes, brand_additions"
            )
    except (psycopg.OperationalError, MissingCredentialsError) as e:
        pytest.skip(f"test DB unavailable: {type(e).__name__}")
    return repo


@pytest.fixture(autouse=True)
def _no_basic_auth(monkeypatch):
    """.env の一時共有用 Basic 認証をテストに持ち込まない（認証のテストは自分で設定する）。"""
    monkeypatch.delenv("BASIC_AUTH_USER", raising=False)
    monkeypatch.delenv("BASIC_AUTH_PASSWORD", raising=False)
