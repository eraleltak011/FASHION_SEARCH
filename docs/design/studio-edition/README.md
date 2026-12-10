# Wardrobe Atlas / FASHION SEARCH Studio Edition

検索を急ぐときはすぐ検索、服を眺めたいときは表紙と素材ノートから。落ち着いたワイン色、温かい紙色、明朝の和文見出し、等幅の価格・実寸で統一した別案です。

![左：検索トップ、中央：素材ノート、右：2着の実寸比較](studio-screens.jpg)

## 触ってみる

このフォルダ一式を保存し、`index.html` をブラウザで開きます。ビルド・ネット接続不要。商品は架空のデータです。

1. 表紙の「ワイドパンツを見る」→ 試作商品の検索。
2. 一覧の「比較」を選び、画面下のボタンから2着の比較へ。同じ尺度で裾幅を見比べられます。実寸不明の値は推測しません。
3. 商品欄の下にある「素材ノート」→ 収蔵品の写真を見て、「綿の服を探す」から条件を適用。資料画像は販売商品に紐づけません。

## 素材の出典

- 素材ノート：The Metropolitan Museum of Art, [Sashiko Jacket](https://www.metmuseum.org/art/collection/search/50805), Japan, second half of the 19th century. Seymour Fund, 1967. Object number 67.172.1. 画像は収蔵品ページで Public Domain 表示を確認し、[The Met Open Access（CC0）](https://www.metmuseum.org/hubs/open-access)から取得。配信用に縮小・再エンコードのみ。
- 表紙・商品欄のイメージ：この試作向けの生成素材。販売されている服の写真ではありません。
- 英文ラベルは [Barlow Condensed](https://github.com/jpt/barlow)、等幅数字は [IBM Plex Mono](https://github.com/IBM/plex) の試作用サブセット（内部名を変更）。元のSIL OFLを `fonts/` に同梱。和文は端末の明朝／ゴシック。

## 検証と範囲

Chromiumで320・390・768・1280pxの横はみ出しなしを確認。表紙からの検索、素材ノートの開閉と綿フィルター、商品詳細、比較表と裾幅グラフ、ブランドからの検索を操作確認。外部への通信はなし（出典リンクを自分で開く場合を除く）。アプリ本体・API・収集処理・設定・外部公開は変更していません。PR #1の別案とは別ブランチです。
