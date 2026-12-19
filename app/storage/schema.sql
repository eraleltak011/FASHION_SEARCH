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

-- 検索用の列と子テーブル（2026-12-11）。products.product（JSON）を検索のたびに展開すると遅いので、
-- 加工バッチが保存のときに書き出す（app/storage/search_index.py）。古い行は
-- `python -m collection reindex` で入れる
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_materials            text[] NOT NULL DEFAULT '{}';
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_materials_known      boolean NOT NULL DEFAULT false;
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_material_label       text;
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_features             text[] NOT NULL DEFAULT '{}';
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_fabrics              text[] NOT NULL DEFAULT '{}';
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_fabrics_known        boolean NOT NULL DEFAULT false;
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_colors               text[] NOT NULL DEFAULT '{}';
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_color_text           text NOT NULL DEFAULT '';
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_color_families       text[] NOT NULL DEFAULT '{}';
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_silhouette           text;
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_silhouette_estimated boolean;
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_origin               text;
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_stock_sizes          text[] NOT NULL DEFAULT '{}';
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_sizes_known          boolean NOT NULL DEFAULT false;
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_variant_colors       boolean NOT NULL DEFAULT false;
ALTER TABLE products ADD COLUMN IF NOT EXISTS s_measures_on_variants boolean NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS products_s_stock_sizes ON products USING gin (s_stock_sizes);
CREATE INDEX IF NOT EXISTS products_s_color_families ON products USING gin (s_color_families);
CREATE INDEX IF NOT EXISTS products_s_materials ON products USING gin (s_materials);
CREATE INDEX IF NOT EXISTS products_s_features ON products USING gin (s_features);
CREATE TABLE IF NOT EXISTS product_variants (     -- 色×サイズの在庫（products.product.variants）
    source            text NOT NULL,
    source_product_id text NOT NULL,
    color             text,
    size              text,
    size_alias        text,
    in_stock          boolean,
    families          text[] NOT NULL DEFAULT '{}',
    FOREIGN KEY (source, source_product_id) REFERENCES products ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS product_variants_product ON product_variants (source, source_product_id);
CREATE TABLE IF NOT EXISTS product_measurements ( -- サイズ別の実寸（products.product.measurements）
    source            text NOT NULL,
    source_product_id text NOT NULL,
    size              text NOT NULL,
    size_key          text,                       -- 在庫の表と同じ書き方のサイズ
    waist_cm numeric, rise_cm numeric, inseam_cm numeric, thigh_width_cm numeric,
    hem_width_cm numeric, length_cm numeric, chest_width_cm numeric, shoulder_cm numeric,
    sleeve_cm numeric,
    FOREIGN KEY (source, source_product_id) REFERENCES products ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS product_measurements_product
    ON product_measurements (source, source_product_id);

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

-- ===================================================================================
-- 収集基盤（collection/。2026-12-10 リファクタリング）
-- RAW（API の商品をそのまま）と、加工済みマスター（products ＋ 加工状態）を分ける
-- ===================================================================================
-- products は加工済み（画面が読む）。生の hit は raw_products に置く（以前の行は raw_hit を持つ）
ALTER TABLE products ALTER COLUMN raw_hit DROP NOT NULL;

-- RAW 商品。商品ごとに1行（取得のたびに INSERT しない）。最終取得から RETENTION_DAYS で削除
CREATE TABLE IF NOT EXISTS raw_products (
    provider               text        NOT NULL,
    product_id             text        NOT NULL,  -- products.source_product_id と同じ（<店舗ID>_<hits.code>）
    external_shop_id       text        NOT NULL,  -- seller.sellerId
    external_product_code  text        NOT NULL,  -- hits.code（加工しない）
    brand_id               integer,
    brand_name             text,
    name                   text,
    description            text,
    headline               text,
    jan_code               text,
    genre_id               integer,
    genre_name             text,
    condition              text,
    price                  integer,
    in_stock               boolean,
    price_label            jsonb,
    url                    text,
    image_url              text,
    raw_json               jsonb       NOT NULL,  -- API の hit そのもの
    content_hash           text        NOT NULL,  -- 加工に使う項目のハッシュ（価格・在庫・日時は含めない）
    market_hash            text        NOT NULL,  -- 価格・在庫・セール・URL・画像のハッシュ
    first_seen_at          timestamptz NOT NULL,
    last_seen_at           timestamptz NOT NULL,
    fetched_at             timestamptz NOT NULL,  -- 今の内容を取得した日時（古い取得で上書きしない）
    PRIMARY KEY (provider, product_id),
    UNIQUE (provider, external_shop_id, external_product_code)
);
CREATE INDEX IF NOT EXISTS raw_products_last_seen ON raw_products (last_seen_at);
CREATE INDEX IF NOT EXISTS raw_products_shop ON raw_products (external_shop_id);

-- 加工状態（加工済みマスターの管理情報）。掲載しない商品の状態もここに残す
CREATE TABLE IF NOT EXISTS product_processing (
    source             text        NOT NULL,
    source_product_id  text        NOT NULL,
    input_hash         text        NOT NULL,  -- 加工に使った raw_products.content_hash
    market_hash        text,
    rules_version      text        NOT NULL,  -- 加工ルール（コード・マスタ）のバージョン
    units              jsonb       NOT NULL DEFAULT '{}',  -- 加工単位ごとの {status, source, input_hash}
    publish            boolean     NOT NULL,  -- 画面（products）に載せるか
    publish_reason     text,
    needs_process      boolean     NOT NULL DEFAULT false,  -- 判断の反映・失敗の再試行
    last_seen_at       timestamptz NOT NULL,
    processed_at       timestamptz NOT NULL,
    PRIMARY KEY (source, source_product_id)
);
CREATE INDEX IF NOT EXISTS product_processing_last_seen ON product_processing (last_seen_at);

-- 人・LLM による加工結果（加工単位ごと）。入力（input_hash）が変わったら使わない
CREATE TABLE IF NOT EXISTS product_overrides (
    source             text        NOT NULL,
    source_product_id  text        NOT NULL,
    unit               text        NOT NULL,  -- measurements / materials / category
    input_hash         text        NOT NULL,
    status             text        NOT NULL CHECK (status IN ('processed', 'unknown')),
    value              jsonb,
    evidence           text,
    decided_by         text        NOT NULL CHECK (decided_by IN ('llm', 'user')),
    note               text,
    decided_at         timestamptz NOT NULL,
    PRIMARY KEY (source, source_product_id, unit)
);

-- 収集の実行と進捗（キャッシュとは別。中断した収集を続きから再開する）
CREATE TABLE IF NOT EXISTS collection_runs (
    id             bigserial   PRIMARY KEY,
    status         text        NOT NULL,  -- running / completed / interrupted / failed
    shops          text[]      NOT NULL DEFAULT '{}',
    request_count  integer     NOT NULL DEFAULT 0,  -- 再試行を含む実際の HTTP リクエスト数
    stats          jsonb       NOT NULL DEFAULT '{}',
    error          text,
    started_at     timestamptz NOT NULL,
    finished_at    timestamptz
);
CREATE TABLE IF NOT EXISTS collection_tasks (
    id             bigserial   PRIMARY KEY,
    run_id         bigint      NOT NULL REFERENCES collection_runs (id) ON DELETE CASCADE,
    shop_id        text        NOT NULL,
    partition_key  text        NOT NULL,
    partition      jsonb       NOT NULL,  -- {categories, brands, price_from, price_to}
    parent_id      bigint,
    status         text        NOT NULL,  -- pending / running / done / split / truncated / failed
    total          integer,
    next_start     integer     NOT NULL DEFAULT 1,
    pages          integer     NOT NULL DEFAULT 0,
    items          integer     NOT NULL DEFAULT 0,
    error          text,
    updated_at     timestamptz NOT NULL,
    UNIQUE (run_id, shop_id, partition_key)
);
CREATE INDEX IF NOT EXISTS collection_tasks_shop ON collection_tasks (shop_id, status);

-- 店舗ごとの最終完了日時・グループ化の入力の署名など
CREATE TABLE IF NOT EXISTS collection_meta (
    key         text        PRIMARY KEY,
    value       jsonb       NOT NULL,
    updated_at  timestamptz NOT NULL
);

-- 加工状態の店舗（判断待ちの集計用。RAW が消えても残る）
ALTER TABLE product_processing ADD COLUMN IF NOT EXISTS shop_id text;

-- 旧データ（products.raw_hit）の移行の記録（python -m collection migrate ...）
-- 段階: copy（RAW へコピー）→ verify-copy（照合）→ baseline（加工状態の初期化）→ verify（整合性）→
--       clear-raw-hit（照合済みで、照合後に変わっていない raw_hit だけを空にする）
CREATE TABLE IF NOT EXISTS legacy_migration (
    source              text        NOT NULL,
    source_product_id   text        NOT NULL,
    legacy_fetched_at   timestamptz NOT NULL,  -- raw_hit を取得した日時（保持期限の起点。延ばさない）
    raw_hit_hash        text        NOT NULL,  -- コピーした raw_hit の md5（照合後の変更を見分ける）
    copy_status         text        NOT NULL,  -- copied / superseded（RAW に既に別の取得がある） / invalid
    copied_at           timestamptz NOT NULL,
    verify_status       text,                  -- verified / mismatch:<項目>
    verified_hash       text,                  -- 照合したときの raw_products.content_hash
    verified_at         timestamptz,
    baseline_status     text,                  -- current（今のルールの結果と同じ）/ stale:<項目>（要再加工）/ skipped:<理由>
    baseline_at         timestamptz,
    cleared_at          timestamptz,
    PRIMARY KEY (source, source_product_id)
);

-- 移行前後の比較用（商品ごとの項目のハッシュだけ。API の値そのものは持たない）
CREATE TABLE IF NOT EXISTS migration_snapshots (
    name               text        NOT NULL,  -- before / after
    source             text        NOT NULL,
    source_product_id  text        NOT NULL,
    fields             jsonb       NOT NULL,
    created_at         timestamptz NOT NULL,
    PRIMARY KEY (name, source, source_product_id)
);

-- 非表示ブランド（検索画面から追加。2026-12-10 ユーザー要望）
-- 商品は products に残し、画面の読み出しで除く（解除したらすぐ戻る）。
-- グループの出品数・価格帯の数え直しは非同期で行う（status: pending → done）
CREATE TABLE IF NOT EXISTS hidden_brands (
    brand_name   text        PRIMARY KEY,  -- マスタ（brands.yaml）の正式名
    status       text        NOT NULL DEFAULT 'pending',  -- pending / done / failed
    removed      integer     NOT NULL DEFAULT 0,          -- 一覧から外した商品の数
    hidden_at    timestamptz NOT NULL,
    finished_at  timestamptz
);

-- 不要ブランド（2026-12-19 ユーザー要望: DB に持ち、デバッグ画面 /debug/brands から登録・解除する）
-- - 登録したブランドの商品は検索に出さない（publish_reason = hidden_brand。商品データは消さない）
-- - 収集の対象外: Yahoo!・Shopify は保存しない、カラーミーは保存済みの商品を取り直さない
-- - config/hidden_brands.yaml の行は読み込み時に取り込む（source = yaml）。解除した行は
--   unwanted = false で残し、yaml から取り込み直さない
CREATE TABLE IF NOT EXISTS unwanted_brands (
    brand_name  text        PRIMARY KEY,                -- ブランド名（マスタの正式名か取得元のブランド名）
    aliases     text[]      NOT NULL DEFAULT '{}',      -- 別名（yaml の aliases）
    unwanted    boolean     NOT NULL DEFAULT true,      -- false = 解除した
    reason      text        NOT NULL DEFAULT 'unneeded', -- unneeded（不要）/ not_brand（ブランドではない名前）
    note        text,                                   -- 判断のメモ（yaml の decided など）
    source      text        NOT NULL,                   -- yaml / screen（デバッグ画面）
    removed     integer     NOT NULL DEFAULT 0,         -- 画面で登録したときに外した掲載中の商品の数
    updated_at  timestamptz NOT NULL
);

-- 商品詳細（商品コード検索 API itemLookup。2026-12-10 ユーザー判断で導入）
-- itemSearch の説明文にサイズ表がない店舗があるため、実寸が取れなかった商品だけ別に取る
-- （python -m collection details）。RAW と同じく最終取得から保持期限（7日）で削除する
CREATE TABLE IF NOT EXISTS item_details (
    provider        text        NOT NULL,
    product_id      text        NOT NULL,  -- raw_products.product_id と同じ
    status          text        NOT NULL,  -- found / not_found（API が返さなかった）
    caption         text,                  -- Caption（商品説明）
    sp_additional   text,                  -- SpAdditional（スマホ用フリースペース）
    additional      text,                  -- Additional1〜3 をつないだもの
    abstract        text,
    raw_json        jsonb,                 -- API の Hit そのもの（appid は含まない）
    detail_hash     text,                  -- 加工に使う文章のハッシュ（変わったら加工し直す）
    fetched_at      timestamptz NOT NULL,
    PRIMARY KEY (provider, product_id)
);
CREATE INDEX IF NOT EXISTS item_details_fetched ON item_details (fetched_at);

-- サイズ別の在庫（itemLookup の Inventories。API の値だけ。推測しない）
CREATE TABLE IF NOT EXISTS product_sizes (
    provider        text        NOT NULL,
    product_id      text        NOT NULL,
    sub_code        text        NOT NULL,  -- SubCode（サイズ・色ごとのコード）
    position        integer     NOT NULL,  -- API の並び順
    size_label      text,                  -- オプション「サイズ」の値（なければ NULL）
    options         jsonb       NOT NULL DEFAULT '{}',  -- {オプション名: 値}（色など）
    availability    text,                  -- instock / outofstock
    quantity        integer,               -- 在庫数（空 = 無制限・不明は NULL）
    fetched_at      timestamptz NOT NULL,
    PRIMARY KEY (provider, product_id, sub_code)
);

-- カラーミーショップの商品ページの取得状況（python -m collection colorme。2026-12-10 ユーザー判断で導入）
-- 商品の中身は raw_products（provider = 'colorme'）。ここは「いつ見たか・結果」だけ（7日で削除）
CREATE TABLE IF NOT EXISTS colorme_pages (
    shop_id     text        NOT NULL,  -- config/colorme_shops.yaml の id
    pid         text        NOT NULL,  -- カラーミーの商品ID（?pid=）
    status      text        NOT NULL,  -- stored / not_found / no_data
    checked_at  timestamptz NOT NULL,
    PRIMARY KEY (shop_id, pid)
);

-- 自動で追加したブランド（2026-12-10 ユーザー判断: ショップ駆動の商品でマスタにないブランドは追加して表示）
-- config/brands.yaml（人が管理）と合わせて読む（app/brand_master.py）。商品データではないので期限で消さない
CREATE TABLE IF NOT EXISTS brand_additions (
    name        text        PRIMARY KEY,            -- 表示名
    aliases     jsonb       NOT NULL DEFAULT '[]',  -- 別の書き方（カナ表記など）
    source      text        NOT NULL,               -- colorme など
    shop_id     text,                               -- 最初に見つけた店舗
    products    integer     NOT NULL DEFAULT 0,     -- 見つけたときの商品数
    added_at    timestamptz NOT NULL DEFAULT now()
);
-- ブランドの対象（2026-12-11 追加。men / women / unisex。未設定は NULL。まだ判定には使わない）
ALTER TABLE brand_additions ADD COLUMN IF NOT EXISTS gender text
    CHECK (gender IN ('men', 'women', 'unisex'));

-- ブランドマスタ（2026-12-19 ユーザー判断: DB に一本化。app/brand_master.py）
-- 人が登録したもの（manual。以前の config/brands.yaml）・自動追加（auto。以前の brand_additions）・
-- マスタに出さず不要の印だけの名前（name_only）を1つの表に持つ。不要ブランドは unwanted 列
-- （以前の unwanted_brands・config/hidden_brands.yaml）。商品データではないので期限で消さない
CREATE TABLE IF NOT EXISTS brands (
    name             text        PRIMARY KEY,                -- 表示名（正式名）
    aliases          text[]      NOT NULL DEFAULT '{}',      -- 別の書き方（カナ表記など）
    origin           text        NOT NULL CHECK (origin IN ('manual', 'auto', 'name_only')),
    source           text,        -- manual: yaml / screen / cli、auto: colorme / shopify / yahoo
    brand_group      text,        -- 分類（config/brand_groups.yaml のタグID）
    priority         text        NOT NULL DEFAULT 'normal',  -- top / pick / normal
    yahoo_brand_ids  integer[]   NOT NULL DEFAULT '{}',
    gender           text        CHECK (gender IN ('men', 'women', 'unisex')),
    description      text,
    feature          text,
    unwanted         boolean     NOT NULL DEFAULT false,     -- 不要（検索に出さず、収集の対象外）
    unwanted_reason  text,        -- unneeded / not_brand（解除しても残す＝解除した記録）
    note             text,        -- 判断のメモ
    shop_id          text,        -- auto: 最初に見つけた店舗
    products         integer,     -- auto: 見つけたときの商品数
    extra            jsonb       NOT NULL DEFAULT '{}',      -- そのほかの項目（verified・added・position など）
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS brands_group ON brands (brand_group);

-- ブランドマスタの変更記録（前後の値。誰が: screen / cli / collect / import）
CREATE TABLE IF NOT EXISTS brand_changes (
    id          bigserial   PRIMARY KEY,
    brand_name  text        NOT NULL,
    action      text        NOT NULL,
    before      jsonb,
    after       jsonb,
    actor       text        NOT NULL,
    at          timestamptz NOT NULL DEFAULT now()
);

