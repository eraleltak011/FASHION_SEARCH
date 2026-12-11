"""正規化後の商品モデル。

方針:
- 取得できない項目は推測せず None（または status="unknown"）にする。
- 抽出値は「どこから」「どの文字列を根拠に」得たかを残す（Extracted）。
- 素材（materials）と生地構造（fabric_structure）は別概念として分ける。
- 商品全体の在庫からサイズ別在庫を推測しない（Measurement.availability は常に独立）。
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr

ExtractionStatus = Literal["found", "not_found", "unknown", "not_applicable"]
# found: 根拠付きで抽出できた / not_found: 解析対象テキストはあったが該当なし
# unknown: 解析対象テキスト自体が無い・取得元が提供しない
# not_applicable: その項目を扱わない商品（服以外の実寸。2026-12-11 ユーザー判断）
SourceField = Literal["api_field", "name", "headline", "description"]


class Evidence(BaseModel):
    source_field: SourceField
    snippet: str  # 抽出根拠の原文（短い抜粋）


class MaterialComponent(BaseModel):
    material: str  # 正規化名: cotton, nylon, polyester, wool, linen, polyurethane ...
    percent: float | None = None  # 混率。記載がなければ None
    part: str | None = None  # 表地 / 裏地 / 別布 など。区別できなければ None
    evidence: Evidence


class MaterialLabel(BaseModel):
    """素材の組み合わせの表示名（config/material_labels.yaml。2026-12-11 ユーザー決定）。

    例: パンツの綿＋ポリエステル →「TC」、綿 100% →「綿100」。
    当たらなければ Product.material_label は None。
    """

    label: str
    materials: list[str]  # 判定に使った主な生地の素材（正規化名）


class FabricFeature(BaseModel):
    """特徴（2026-12-11 決定）: 生地の名前（GORE-TEX・SUPPLEX など。config/fabric_features.yaml）と
    つくり・ディテール・機能・加工（ダブルニー・ラグラン・撥水 など。config/detail_features.yaml）。

    商品名・キャッチコピー・説明文に書いてあったものだけ。素材の組み合わせ（MaterialLabel）と
    同じ「特徴」として画面・検索に出す。
    """

    label: str
    evidence: Evidence


class FabricStructure(BaseModel):
    name: str  # 正規化名: ripstop, twill, oxford, satin, jersey, french_terry, brushed_back ...
    evidence: Evidence


class Measurement(BaseModel):
    size: str
    # 正規化したサイズ（色×サイズの在庫の size と同じ書き方。「02」→「2」「F」→「FREE」）。
    # 在庫のあるサイズと実寸を同じサイズで突き合わせるのに使う（app/variants.py が入れる）
    size_key: str | None = None
    waist_cm: float | None = None
    rise_cm: float | None = None
    inseam_cm: float | None = None
    thigh_width_cm: float | None = None
    hem_width_cm: float | None = None
    length_cm: float | None = None
    chest_width_cm: float | None = None
    shoulder_cm: float | None = None
    sleeve_cm: float | None = None
    # サイズ別在庫。取得元が提供しない限り None（商品全体在庫から推測しない）
    availability: bool | None = None
    # 例: "waist_cm:range 70-106"（ゴム仕様の伸縮幅）, "thigh_width_cm:circumference"（ぐるり計測）
    notes: list[str] = Field(default_factory=list)
    evidence: Evidence | None = None


class Shop(BaseModel):
    shop_id: str | None = None
    name: str | None = None
    url: str | None = None


class Availability(BaseModel):
    # 商品全体の在庫。サイズ・カラー単位の在庫ではない
    item_in_stock: bool | None = None
    by_size: Literal["unknown"] | dict[str, bool] = "unknown"
    by_color: Literal["unknown"] | dict[str, bool] = "unknown"


class SaleInfo(BaseModel):
    """セール情報。根拠の強い順に kind を決める（推測で割引率を作らない）。

    - "sale":       priceLabel のセール価格 < 通常価格（セール期間つきのことが多い）
    - "below_list": 価格 < 定価（メーカー小売希望価格）。店の値引き・アウトレット等
    - "label_only": 商品名に「SALE」「%OFF」等とあるが、価格の根拠はない（割引率なし）
    """

    kind: Literal["sale", "below_list", "label_only"]
    discount_rate: int | None = None  # 割引率（%）。基準は sale=通常価格 / below_list=定価
    regular_price: int | None = None  # 通常価格（defaultPrice）
    sale_price: int | None = None  # セール価格（discountedPrice）
    list_price: int | None = None  # 定価（fixedPrice）
    period_start: datetime | None = None
    period_end: datetime | None = None


class CategoryAssignment(BaseModel):
    """独自カテゴリマスタ（config/category_master.yaml）への割り当て結果。"""

    id: str
    name: str
    path: list[str] = Field(default_factory=list)  # 例: ["パンツ", "カーゴパンツ"]
    matched_by: str  # 例: "yahoo_genre:メンズカーゴパンツ(36645)" / "name_keyword:イージー"


Gender = Literal["men", "women", "unisex"]


class Silhouette(BaseModel):
    """パンツのシルエット（config/silhouette.yaml。2026-12-11 ユーザー決定）。

    - source="measured": 真ん中のサイズの裾幅（・わたり幅）の実寸で判定（estimated=False）
    - source="name":     裾幅がなく、商品名の語（WIDE / テーパード など）で推定（estimated=True）
    - source="thigh":    裾幅も語もなく、わたり幅で推定（estimated=True）
    判定できなければ Product.silhouette は None（推測で埋めない）。
    """

    value: Literal["wide", "straight", "slim", "tapered"]
    source: Literal["measured", "name", "thigh"]
    estimated: bool


class Origin(BaseModel):
    """生産国（原産国）。config/origin.yaml の国だけ。生地・付属の産地は含めない。

    読めなければ Product.origin は None（origin_status が not_found / unknown）。
    ブランドの国などから推測しない。国の記載が2つ以上に分かれたときも決めない。
    """

    country: str  # 国の id（japan / china / ...）
    label: str  # 表示名（日本）
    evidence: Evidence


class Variant(BaseModel):
    """色×サイズごとの在庫（app/variants.py）。取得元の在庫の値だけを使う。

    商品全体の在庫からサイズ別の在庫を推測しない。在庫が分からない組み合わせは in_stock=None。
    """

    color: str | None = None  # 色の表記（NFKC・大文字。区切り・SOLD OUT 等の表記は除く）
    size: str | None = None  # 正規化したサイズ（「Size 1」「サイズ:M」「１」→「1」「M」）
    size_alias: str | None = None  # 併記の英字サイズ（「40サイズ(L)」の L）。なければ None
    in_stock: bool | None = None
    families: list[str] = Field(default_factory=list)  # 色の系統（config/color_families.yaml）


class Product(BaseModel):
    source: str
    source_product_id: str | None = None
    brand: str | None = None
    brand_id: int | None = None
    product_name: str | None = None
    model_number: str | None = None
    # 型番をどこから取ったか: "text"（説明文などの「品番:」表記）/ "name"（商品名の型番らしき語）
    model_number_source: Literal["text", "name"] | None = None
    jan_code: str | None = None
    # マスタ（config/brands.yaml）の正式名。brand は Yahoo! の登録のまま残す
    master_brand: str | None = None
    category: str | None = None
    category_id: int | None = None
    category_path: list[str] = Field(default_factory=list)
    price: int | None = None
    sale: SaleInfo | None = None
    condition: Literal["new", "used"] | None = None
    colors: list[str] = Field(default_factory=list)  # 本文の表記のまま（「BLACK」「ブラック」）
    color_families: list[str] = Field(default_factory=list)  # 色の系統にまとめたもの（「黒」）
    materials: list[MaterialComponent] = Field(default_factory=list)
    materials_status: ExtractionStatus = "unknown"
    fabric_structure: list[FabricStructure] = Field(default_factory=list)
    fabric_structure_status: ExtractionStatus = "unknown"
    measurements: list[Measurement] = Field(default_factory=list)
    measurements_status: ExtractionStatus = "unknown"
    # 生産国（app/origin.py。商品名・キャッチコピー・説明文の記載から）
    origin: Origin | None = None
    origin_status: ExtractionStatus = "unknown"
    # 色×サイズごとの在庫（app/variants.py。カラーミーはオプション別在庫、Yahoo! は商品詳細の
    # Inventories）。variants_as_of はその在庫を取得した日時
    # （Yahoo! は商品詳細の取得日時。取り直さないので古いことがある）
    variants: list[Variant] = Field(default_factory=list)
    variants_status: ExtractionStatus = "unknown"
    variants_as_of: datetime | None = None
    stock_sizes: list[str] = Field(
        default_factory=list
    )  # 在庫のあるサイズ（併記の英字サイズを含む）
    stock_colors: list[str] = Field(default_factory=list)  # 在庫のある色
    stock_color_families: list[str] = Field(default_factory=list)  # 在庫のある色の系統
    # パンツのシルエット（実寸・カテゴリの確定後に app/silhouette.py で付ける）
    silhouette: Silhouette | None = None
    # 素材の組み合わせの表示名（素材・カテゴリの確定後に app/material_label.py で付ける）
    material_label: MaterialLabel | None = None
    # 特徴（app/fabric_features.py。商品名・キャッチコピー・説明文の記載から）:
    # 生地の名前（GORE-TEX など）と、つくり・ディテール・機能・加工（ダブルニー・ラグラン など）。
    # アイテムで絞る特徴は、カテゴリの確定後（finalize_product）に絞る
    fabric_features: list[FabricFeature] = Field(default_factory=list)
    # 本文から読んだ特徴の候補（アイテムで絞る前。保存しない）。カテゴリが人・LLM の判断で
    # 変わったあとにも絞り直せるように持っておく
    _feature_candidates: list[FabricFeature] | None = PrivateAttr(default=None)
    shop: Shop | None = None
    product_url: str | None = None
    image_url: str | None = None
    availability: Availability = Field(default_factory=Availability)
    # 独自カテゴリ（取り込み時に変換）。category は Yahoo! のカテゴリ名（元データ）のまま残す
    own_category: CategoryAssignment | None = None
    own_category_ids: list[str] = Field(default_factory=list)  # 主カテゴリ＋該当する全カテゴリ
    gender: Gender | None = None
    # 性別を補ったときの根拠（取得元に性別がなく、商品名・店のカテゴリ・独自カテゴリから決めたとき）
    # 例: "word:women (shop_category)" / "category:dress"。取得元のカテゴリで決まったときは None
    gender_source: str | None = None
    fetched_at: datetime | None = None
