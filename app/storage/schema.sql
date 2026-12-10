-- 取得データの保存（2026-12-10 ユーザー判断: ローカルのみ・7日で削除）
-- 起動時に毎回実行される（冪等）

CREATE TABLE IF NOT EXISTS search_requests (
    id              bigserial PRIMARY KEY,
    provider        text        NOT NULL,
    cache_key       text        NOT NULL,          -- appid を含まないパラメータのハッシュ
    params          jsonb       NOT NULL,          -- appid を含まない
    total           integer     NOT NULL,
    returned        integer     NOT NULL,
    first_position  integer     NOT NULL,
    raw_path        text,                          -- 生JSONファイル（data/raw 配下の相対パス）
    fetched_at      timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS search_requests_lookup
    ON search_requests (provider, cache_key, fetched_at DESC);
CREATE INDEX IF NOT EXISTS search_requests_fetched ON search_requests (fetched_at);

CREATE TABLE IF NOT EXISTS products (
    source             text        NOT NULL,
    source_product_id  text        NOT NULL,
    brand              text,
    brand_id           integer,
    shop_id            text,
    price              integer,
    condition          text,
    in_stock           boolean,
    product            jsonb       NOT NULL,       -- 正規化 Product（抽出結果・根拠を含む）
    raw_hit            jsonb       NOT NULL,       -- APIの hit そのもの（再抽出用）
    first_seen_at      timestamptz NOT NULL,
    fetched_at         timestamptz NOT NULL,
    PRIMARY KEY (source, source_product_id)
);
-- 独自カテゴリ（config/category_master.yaml。マスタ変更後は scripts/reclassify.py で再変換）
ALTER TABLE products ADD COLUMN IF NOT EXISTS own_category_id  text;
ALTER TABLE products ADD COLUMN IF NOT EXISTS own_category_ids text[] NOT NULL DEFAULT '{}';
ALTER TABLE products ADD COLUMN IF NOT EXISTS gender           text;
CREATE INDEX IF NOT EXISTS products_own_category ON products USING gin (own_category_ids);
-- マスタのブランド正式名（ID のないブランドもこれで絞り込む）
ALTER TABLE products ADD COLUMN IF NOT EXISTS master_brand text;
CREATE INDEX IF NOT EXISTS products_master_brand ON products (master_brand);
-- セール（app/models/product.py SaleInfo）。絞り込み・割引率順の並べ替え用
ALTER TABLE products ADD COLUMN IF NOT EXISTS sale_kind       text;
ALTER TABLE products ADD COLUMN IF NOT EXISTS discount_rate   integer;
ALTER TABLE products ADD COLUMN IF NOT EXISTS sale_period_end timestamptz;
CREATE INDEX IF NOT EXISTS products_brand ON products (brand_id);
CREATE INDEX IF NOT EXISTS products_shop ON products (shop_id);
CREATE INDEX IF NOT EXISTS products_fetched ON products (fetched_at);

CREATE TABLE IF NOT EXISTS search_results (
    request_id         bigint  NOT NULL REFERENCES search_requests (id) ON DELETE CASCADE,
    position           integer NOT NULL,
    source             text    NOT NULL,
    source_product_id  text    NOT NULL,
    PRIMARY KEY (request_id, position),
    FOREIGN KEY (source, source_product_id)
        REFERENCES products (source, source_product_id) ON DELETE CASCADE
);

-- 同じ商品のグループ（scripts/group_products.py が作り直す。app/grouping.py の判定）
CREATE TABLE IF NOT EXISTS product_groups (
    id            bigserial   PRIMARY KEY,
    group_key     text        NOT NULL UNIQUE,  -- jan:… / model:<ブランド>:<型番> / item:<商品>
    method        text        NOT NULL,         -- jan / model / decision / single（+decision）
    brand         text,
    model_number  text,
    name          text,                         -- 最安の出品の商品名
    image_url     text,
    min_price     integer,
    max_price     integer,
    offer_count   integer     NOT NULL,
    shop_count    integer     NOT NULL,
    updated_at    timestamptz NOT NULL
);
ALTER TABLE products ADD COLUMN IF NOT EXISTS group_id     bigint;
ALTER TABLE products ADD COLUMN IF NOT EXISTS group_method text;   -- product_groups.method と同じ
ALTER TABLE products ADD COLUMN IF NOT EXISTS group_status text;   -- confirmed / pending / single
CREATE INDEX IF NOT EXISTS products_group ON products (group_id);

-- 自動ではまとめられない「同じ商品かもしれない」組（未確定）。バッチのたびに作り直す
CREATE TABLE IF NOT EXISTS group_candidates (
    id          bigserial   PRIMARY KEY,
    a_key       text        NOT NULL,  -- "yahoo:<source_product_id>"（a_key < b_key）
    b_key       text        NOT NULL,
    score       real        NOT NULL,
    reason      text        NOT NULL,  -- model_prefix:… / name_similar
    created_at  timestamptz NOT NULL,
    UNIQUE (a_key, b_key)
);

-- 候補への判断記録（Claude / 人）。商品IDと判断だけを持つ。
-- 2026-12-10 ユーザー判断: 商品（7日）より長く残す。DECISION_RETENTION_DAYS（180日）で削除
CREATE TABLE IF NOT EXISTS group_decisions (
    a_key       text        NOT NULL,
    b_key       text        NOT NULL,
    decision    text        NOT NULL CHECK (decision IN ('same', 'different')),
    decided_by  text        NOT NULL,  -- claude / user
    note        text,
    decided_at  timestamptz NOT NULL,
    PRIMARY KEY (a_key, b_key)
);

-- ブランドには複数の分類タグを付けられる。
CREATE TABLE IF NOT EXISTS brand_tags (
    brand_name text NOT NULL,
    tag text NOT NULL
);
CREATE INDEX IF NOT EXISTS brand_tags_name ON brand_tags (brand_name);
