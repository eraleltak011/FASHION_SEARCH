"""設定の読み込み。

認証情報は環境変数（ローカルでは .env を compose の env_file で注入）から読む。
将来 OCI Secret Management / AWS SSM などに移す場合も、
コンテナへ環境変数として渡せばこのモジュールは変更不要。
"""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MissingCredentialsError(RuntimeError):
    """必要な認証情報が設定されていない。"""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    # SecretStr にしておくと repr / ログに値が出ない
    yahoo_client_id: SecretStr | None = None

    # 公式上限は 1クエリ/秒。初期検証では余裕を持たせる
    yahoo_min_interval_sec: float = 1.5
    yahoo_timeout_sec: float = 10.0
    yahoo_max_retries: int = 2

    log_level: str = "INFO"

    # ローカルDB（compose の db サービス）
    postgres_host: str = "db"
    postgres_port: int = 5432
    postgres_db: str = "fashion_search"
    postgres_user: str = "fashion"
    postgres_password: SecretStr | None = None

    # 取得データの扱い（ローカル保存。2026-12-11 ユーザー判断: 7日で消さず残す）
    # retention_days: 0 = 自動で削除しない。1以上にするとその日数で削除する
    cache_ttl_hours: float = 24.0
    retention_days: int = 0
    raw_dir: str = "/app/data/raw"

    # デバッグ・管理用のページ（/debug。メニューの「デバッグ」）。
    # 既定はオフ（.env で DEBUG_PAGES=true にするとオン）
    debug_pages: bool = False

    def database_conninfo(self, dbname: str | None = None) -> str:
        if self.postgres_password is None or not self.postgres_password.get_secret_value():
            raise MissingCredentialsError(
                "POSTGRES_PASSWORD が設定されていません。.env.example を参考に設定してください。"
            )
        from psycopg.conninfo import make_conninfo

        return make_conninfo(
            host=self.postgres_host,
            port=self.postgres_port,
            dbname=dbname or self.postgres_db,
            user=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            connect_timeout=5,
        )

    def require_yahoo_client_id(self) -> str:
        if self.yahoo_client_id is None or not self.yahoo_client_id.get_secret_value().strip():
            raise MissingCredentialsError(
                "YAHOO_CLIENT_ID が設定されていません。"
                ".env.example を参考に .env を作成してください。"
            )
        return self.yahoo_client_id.get_secret_value().strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()
