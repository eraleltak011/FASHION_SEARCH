"""collect-all: 取得元を順に取り、最後に1回だけ加工する（取得・加工は差し替えて、順番と終了コードだけ見る）。"""

from __future__ import annotations

import pytest

from collection import cli


@pytest.fixture
def calls(monkeypatch):
    seen: list[str] = []
    codes = {"yahoo": 0, "colorme": 0, "shopify": 0, "details": 0}

    def rec(name, result):
        def f(*a, **k):
            seen.append(name)
            if name in ("colorme", "shopify"):
                assert k.get("finish") is False  # 加工は最後に1回だけ
            return codes[name], result

        return f

    monkeypatch.setattr(cli, "select_shops", lambda ctx, ids: ["s1"])
    monkeypatch.setattr(cli, "due", lambda ctx, shops, force: (shops, []))
    monkeypatch.setattr(cli, "do_collect", rec("yahoo", {"status": "completed"}))
    monkeypatch.setattr(cli, "do_colorme", rec("colorme", {"shops": [{}, {}], "stored": 3}))
    monkeypatch.setattr(cli, "do_shopify", rec("shopify", {"shops": []}))
    monkeypatch.setattr(cli, "do_details", rec("details", {"targets": 0}))
    monkeypatch.setattr(cli, "do_process", lambda ctx, **k: seen.append("process") or {})
    monkeypatch.setattr(cli, "run_grouping", lambda repo, db, **k: seen.append("group") or {})
    monkeypatch.setattr(cli, "status", lambda ctx: {"shop_warnings": [], "review_pending": 0})
    return seen, codes


class Ctx:
    repo = db = None


def test_default_sources_skip_shopify_and_process_once(calls):
    seen, _ = calls
    code, res = cli.do_collect_all(Ctx(), cli.DEFAULT_SOURCES)
    assert code == 0 and seen == ["yahoo", "colorme", "details", "process", "group"]
    assert res["colorme"] == {"stored": 3, "shops": 2} and "shopify" not in res


def test_yahoo_stop_skips_details_and_worst_code_wins(calls):
    seen, codes = calls
    codes.update(yahoo=2, colorme=5)
    code, res = cli.do_collect_all(Ctx(), cli.ALL_SOURCES)
    assert seen == ["yahoo", "colorme", "shopify", "process", "group"]
    assert "skipped" in res["details"] and code == 2 and "next" in res
    codes.update(yahoo=0, colorme=5, shopify=0, details=0)
    assert cli.do_collect_all(Ctx(), cli.ALL_SOURCES)[0] == 5
    codes.update(details=4)
    assert cli.do_collect_all(Ctx(), cli.ALL_SOURCES)[0] == 4


def test_unknown_source_is_input_error(capsys):
    assert cli.main(["collect-all", "--sources", "yahoo,amazon"]) == 1
