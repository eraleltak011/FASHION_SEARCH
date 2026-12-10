"""収集基盤の実行環境（設定・DB・生JSON・API）。app.main（Web）には依存しない。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.config import Settings, get_settings
from app.providers.yahoo import YahooShoppingProvider
from app.storage.raw_store import RawStore
from app.storage.repository import Repository
from collection.collectors.rate_limit import CollectionLock, make_provider
from collection.config import CONFIG_DIR, CollectionConfig, load_config
from collection.repository import CollectionRepository


@dataclass
class Context:
    settings: Settings
    cfg: CollectionConfig
    repo: Repository  # products などの既存テーブル（Web と共通）
    db: CollectionRepository  # RAW・加工状態・収集の進捗
    raw: RawStore  # 生JSONファイル（data/raw）
    _provider: YahooShoppingProvider | None = field(default=None, repr=False)

    def provider(self) -> YahooShoppingProvider:
        if self._provider is None:
            self._provider = make_provider(self.settings, self.cfg)
        return self._provider

    def lock(self) -> CollectionLock:
        return CollectionLock(self.settings.database_conninfo())

    def close(self) -> None:
        if self._provider is not None:
            self._provider.close()
            self._provider = None


def secrets_of(s: Settings) -> list[str]:
    return [
        v.get_secret_value()
        for v in (s.yahoo_client_id, s.postgres_password)
        if v is not None and v.get_secret_value()
    ]


def open_context(config_dir: Path = CONFIG_DIR) -> Context:
    s = get_settings()
    repo = Repository(s.database_conninfo())
    repo.migrate()
    return Context(
        settings=s,
        cfg=load_config(config_dir),
        repo=repo,
        db=CollectionRepository(repo),
        raw=RawStore(s.raw_dir, secrets=secrets_of(s)),
    )
