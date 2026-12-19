// 検索以外のページ（HOME / ブランド / ショップ / 商品詳細 / セール / お気に入り）。
// すべて保存データの API（/api/*）だけを使う。Yahoo! API は呼ばない。
// 紹介文などはマスタに登録されたものだけを表示し、ないものは「未登録」と表示する（作文しない）。
import {
  productList, productKey, $, $$, el, icon, getJSON, yen, fmtDate, ageText, norm, debounce, fav, store, isHttps,
  productCard, productHref, productImage, priceNodes, activeSale, brandSlug, brandName, skeletonCards,
  notice, emptyState, favStar, hiddenBrands, hideBrandButton, showToast, initChrome, refreshFavButtons, savedSearches,
  MATERIALS, FABRICS, TABLE_COLUMNS,
  SALE_BASIS, platformOf, shopPlatform, variantSizeLabel, monthDay, paletteNode, decodeEntities,
} from "./core.js";

const root = $("#main");

// ---------------------------------------------------------------- 共通の部品
function setTitle(text) { document.title = text ? `${text} | KLEP 服検索` : "KLEP 服検索 — ブランド・素材・実寸から探す"; }

function sectionHead(en, ja, link) {
  return el("div", { class: "section-head" },
    el("div", {}, el("p", { class: "eyebrow" }, en), el("h2", { class: "section-title" }, ja)),
    link ? el("a", { class: "more-link", href: link.href }, link.text, icon("arrow")) : null);
}

function breadcrumb(...items) {
  return el("nav", { class: "breadcrumb", "aria-label": "パンくずリスト" },
    el("ol", {}, ...items.map(([text, href]) => el("li", {}, href ? el("a", { href }, text) : el("span", { "aria-current": "page" }, text)))));
}

// opts.groups: {「取得元:ID」: まとめ}（あればカードに出品数・在庫のカラーパレットを出す）
function grid(products, opts = {}) {
  const g = el("div", { class: `grid ${opts.rail ? "rail" : ""}` });
  g.append(...products.map((p) => productCard(p, { ...opts, group: opts.groups ? opts.groups[productKey(p)] : opts.group })));
  return g;
}

// 商品一覧（API の結果）を box に入れて読み込む。通信の制御は core.js の productList
function productSection(box, params, opts = {}) {
  const list = productList(opts);
  box.append(list.el);
  list.load(params);
  return list;
}

function loadingFailed(e, retry) {
  root.replaceChildren(el("div", { class: "page-wrap" }, notice(e.message, retry)));
}

function notFound(what, back) {
  setTitle("見つかりません");
  root.replaceChildren(el("div", { class: "page-wrap" }, emptyState(`${what}が見つかりませんでした`,
    "ショップで販売が終わったか、URLが正しくない可能性があります。",
    el("a", { class: "btn btn-outline", href: back[1] }, back[0]))));
}

// ---------------------------------------------------------------- HOME
async function renderHome() {
  setTitle("");
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "hero-skeleton" })));
  let data;
  try {
    const ex = hiddenBrands.apply(new URLSearchParams()).toString();
    data = await getJSON(ex ? `/api/home?${ex}` : "/api/home");
  } catch (e) { loadingFailed(e, renderHome); return; }
  const totalItems = data.item_total ?? data.brands.reduce((a, b) => a + b.count, 0);
  const hiddenCount = hiddenBrands.names().length;

  // ヒーロー: 見出し・検索・よく使う条件。イラストは装飾（文字を重ねない）
  const hero = el("section", { class: "hero", "aria-labelledby": "hero-title" },
    el("div", { class: "hero-copy" },
      el("p", { class: "hero-kicker" }, "Clothing Search Platform"),
      el("h1", { id: "hero-title", class: "hero-title" }, "好きな服に、", el("br", { class: "only-narrow" }), "もっと出会う。"),
      el("p", { class: "hero-lead" }, "ブランド・素材・生地・実寸から横断検索。"),
      el("form", { class: "hero-search", action: "/search", method: "get", role: "search" },
        icon("search", "icon hero-search-icon"),
        el("label", { class: "visually-hidden", for: "hero-q" }, "キーワード"),
        el("input", { type: "search", id: "hero-q", name: "q", maxlength: "100", placeholder: "ブランド・アイテム・素材で探す" }),
        el("input", { type: "hidden", name: "gender", value: "all" }),
        el("button", { type: "submit", class: "btn btn-primary" }, "検索")),
      el("ul", { class: "quick-links", "aria-label": "よく使う条件" },
        ...[["ストレートのパンツ", "/search?category=pants&silhouette=straight&gender=all"], ["裾幅20cm以下", "/search?category=pants&hem_max=20&gender=all"],
          ["ウール", "/search?material=wool&gender=all"], ["リップストップ", "/search?fabric=ripstop&gender=all"],
          ["カーゴパンツ", "/search?category=cargo&gender=all"], ["値引き中", "/sale"]].map(([t, h]) => el("li", {}, el("a", { class: "chip", href: h }, t))))),
    el("figure", { class: "hero-art" },
      el("img", { src: "/static/img/klep/hero-night.webp", alt: "", width: "455", height: "238", decoding: "async", fetchpriority: "low" }),
      el("figcaption", { class: "hero-stats" },
        el("dl", {},
          el("div", {}, el("dt", {}, "Brands"), el("dd", {}, (data.brand_total ?? data.brands.length).toLocaleString())),
          el("div", {}, el("dt", {}, "Shops"), el("dd", {}, (data.shop_total ?? data.shops.length).toLocaleString())),
          el("div", {}, el("dt", {}, "Items"), el("dd", {}, totalItems.toLocaleString()))),
        el("p", {}, data.latest_fetched_at ? `最新の取得: ${ageText(data.latest_fetched_at)}` : "",
          hiddenCount ? el("a", { href: "/favorites#hidden" }, ` ・ 非表示 ${hiddenCount}ブランド`) : null))));

  // 探し方のガイド（小バナー）。文字は HTML で描く
  const guides = el("nav", { class: "guides", "aria-label": "探し方" },
    ...[["/brands", "brand-record", "Brand Index", "ブランドから探す"],
      ["#materials", "material-texture", "Material Guide", "素材・生地から探す"],
      ["#fit", "size-blueprint", "Size Guide", "実寸から探す"]].map(([href, img, en, ja]) => el("a", { class: "guide", href },
      el("img", { src: `/static/img/klep/${img}.webp`, alt: "", width: "180", height: "123", loading: "lazy", decoding: "async" }),
      el("span", { class: "guide-text" }, el("strong", {}, en), el("small", {}, ja, icon("arrow"))))));

  const sections = [hero, guides];

  sections.push(el("section", { class: "home-section" },
    sectionHead("New Arrivals", "新着アイテム", { href: "/search", text: "すべて見る" }),
    data.new_items.length ? grid(data.new_items.slice(0, 12), { rail: true, groups: data.groups }) : emptyState("まだ商品がありません", "収集スクリプトで商品を取得すると表示されます。")));

  if (data.categories.length) {
    sections.push(el("section", { class: "home-section", id: "category" },
      sectionHead("Category", "カテゴリから探す", { href: "/search?gender=all", text: "すべての商品" }),
      el("div", { class: "category-grid" }, ...data.categories.map((c) => el("a", { class: "category-tile", href: `/search?category=${encodeURIComponent(c.id)}&gender=all` },
        el("span", { class: "category-media" }, productImage(c.cover, "", { alts: c.covers || [] })),
        el("span", { class: "category-name" }, c.name), el("span", { class: "category-count" }, `${c.count.toLocaleString()}点`))))));
  }

  // 実寸から探す（サイズ表を読み取った商品だけが当たる）
  const fits = [
    ["Straight", "ストレートのパンツ", "裾幅とわたり幅から判定", "/search?category=pants&silhouette=straight&gender=all"],
    ["Wide", "ワイドパンツ", "裾幅24cm以上が目安", "/search?category=pants&silhouette=wide&gender=all"],
    ["Tapered", "テーパードパンツ", "裾に向かって細くなる", "/search?category=pants&silhouette=tapered&gender=all"],
    ["Hem ≤ 20", "裾幅20cm以下", "すっきりした裾", "/search?category=pants&hem_max=20&gender=all"],
    ["Chest ≥ 60", "身幅60cm以上のトップス", "ゆったりした身幅", "/search?category=tops&chest_min=60&gender=all"],
    ["Length ≤ 68", "着丈68cm以下のトップス", "短めの着丈", "/search?category=tops&length_max=68&gender=all"],
  ];
  sections.push(el("section", { class: "home-section", id: "fit" },
    sectionHead("Size Guide", "実寸から探す", { href: "/search?category=pants&gender=all", text: "実寸で絞り込む" }),
    el("p", { class: "hint" }, "商品説明のサイズ表から読み取った実寸（真ん中のサイズ）で探します。読み取れなかった商品は検索画面の「判定できない商品」に分けて表示します。"),
    el("ul", { class: "fit-grid" }, ...fits.map(([en, ja, note, href]) => el("li", {}, el("a", { class: "fit-card", href },
      el("span", { class: "fit-en" }, en), el("strong", {}, ja), el("small", {}, note)))))));

  // 素材・生地から探す
  sections.push(el("section", { class: "home-section", id: "materials" },
    sectionHead("Material Guide", "素材・生地から探す", { href: "/search?gender=all", text: "検索画面で組み合わせる" }),
    el("div", { class: "material-board" },
      el("div", {}, el("h3", { class: "material-h" }, "素材"),
        el("ul", { class: "chip-list" }, ...Object.entries(MATERIALS).map(([id, name]) => el("li", {}, el("a", { class: "chip", href: `/search?material=${id}&gender=all` }, name))))),
      el("div", {}, el("h3", { class: "material-h" }, "生地"),
        el("ul", { class: "chip-list" }, ...Object.entries(FABRICS).map(([id, name]) => el("li", {}, el("a", { class: "chip", href: `/search?fabric=${id}&gender=all` }, name))))))));

  const tagEntries = Object.entries(data.tags);
  if (tagEntries.length) {
    sections.push(el("section", { class: "home-section" },
      sectionHead("Style", "スタイルからブランドを探す", { href: "/brands", text: "ブランド一覧" }),
      el("div", { class: "style-grid" }, ...tagEntries.map(([tag, label], i) => {
        const brands = data.brands.filter((b) => b.tags.includes(tag)).slice(0, 8);
        return el("article", { class: "style-card" },
          el("p", { class: "style-no" }, String(i + 1).padStart(2, "0")),
          el("h3", {}, label),
          brands.length ? el("ul", { class: "style-brands" }, ...brands.map((b) => el("li", {}, el("a", { href: `/brands/${encodeURIComponent(b.slug)}` }, b.name)))) : el("p", { class: "hint" }, "掲載中のブランドはまだありません"),
          el("div", { class: "style-actions" },
            el("a", { class: "more-link", href: `/brands?tag=${encodeURIComponent(tag)}` }, "ブランドを見る", icon("arrow")),
            el("a", { class: "more-link", href: `/search?brand_tag=${encodeURIComponent(tag)}` }, "商品を見る", icon("arrow"))));
      }))));
  }

  sections.push(el("section", { class: "home-section sale-band" },
    sectionHead("Sale", "値引き中のアイテム", { href: "/sale", text: "セールをすべて見る" }),
    data.sale_items.length ? grid(data.sale_items.slice(0, 12), { rail: true, basis: true, groups: data.groups }) : emptyState("現在、値引きが確認できる商品はありません", "")));

  const featured = data.brands.filter((b) => b.cover).slice(0, 12);
  if (featured.length) {
    sections.push(el("section", { class: "home-section" },
      sectionHead("Brands", "注目のブランド", { href: "/brands", text: "ブランド一覧" }),
      el("div", { class: "brand-feature-grid" }, ...featured.map((b) => brandTile(b, data.tags)))));
  }

  if (data.shops.length) {
    sections.push(el("section", { class: "home-section" },
      sectionHead("Shops", "ショップから探す", { href: "/shops", text: "ショップ一覧" }),
      el("div", { class: "shop-grid" }, ...data.shops.slice(0, 6).map(shopCard))));
  }

  sections.push(el("section", { class: "home-section about" },
    el("p", { class: "eyebrow" }, "About the data"),
    el("p", {}, "掲載している商品情報は、各ショップの販売ページの情報を取得して表示しています。素材・生地・実寸は商品説明文からの自動抽出で、読み取れなかったものは「不明」と表示します。価格・在庫は取得時点のものです。")));

  root.replaceChildren(el("div", { class: "home" }, ...sections));
}

function brandTile(b, tagNames) {
  return el("a", { class: "brand-tile", href: `/brands/${encodeURIComponent(b.slug)}` },
    el("span", { class: "brand-tile-media" }, productImage(b.cover, "")),
    el("span", { class: "brand-tile-name" }, b.name),
    el("span", { class: "brand-tile-meta" }, [`${b.count.toLocaleString()}点`, ...(b.tags || []).map((t) => tagNames[t] || t).slice(0, 1)].join(" ・ ")));
}

function shopCard(s) {
  return el("article", { class: "shop-card" },
    el("h3", {}, el("a", { href: `/shops/${encodeURIComponent(s.seller_id)}` }, s.name)),
    s.focus ? el("p", { class: "shop-focus" }, s.focus) : el("p", { class: "hint" }, "ショップの特徴は未登録です"),
    el("p", { class: "shop-meta" }, `${s.count.toLocaleString()}点 ・ ${s.brand_count}ブランド${s.sale_count ? ` ・ 値引き${s.sale_count}点` : ""}`),
    s.top_brands.length ? el("p", { class: "shop-brands" }, s.top_brands.join(" / ")) : null);
}

// ---------------------------------------------------------------- ブランド一覧
const BRAND_PAGE = 150;  // ブランド一覧で一度に並べる数（「さらに表示」で増やす）
function initialOf(name) {
  const c = (name || "").normalize("NFKC").toUpperCase().charAt(0);
  if (/[A-Z]/.test(c)) return c;
  if (/[0-9]/.test(c)) return "0-9";
  return "あ";
}

async function renderBrands() {
  setTitle("ブランド一覧");
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "grid" }, ...skeletonCards(6))));
  let brands, tagNames, hidden;
  try {
    const [list, home, hiddenList] = await Promise.all([
      getJSON("/api/brands"), getJSON("/api/options"), hiddenBrands.list().catch(() => []),
    ]);
    brands = list.filter((b) => !hiddenBrands.has(b.name));
    tagNames = home.groups || {};
    hidden = hiddenList;
  } catch (e) { loadingFailed(e, renderBrands); return; }
  // ブランド非表示（お気に入りと同じように一覧から操作する。解除するとすぐ戻る）
  const reloadLists = async () => {
    try {
      [brands, hidden] = await Promise.all([getJSON("/api/brands"), hiddenBrands.list()]);
      brands = brands.filter((b) => !hiddenBrands.has(b.name));
    } catch { /* 前の一覧のまま */ }
    draw();
  };
  const unhide = async (name) => {
    try { await hiddenBrands.unhide(name); } catch (e) { showToast(`${name} を表示に戻せませんでした（${e.message}）`); return; }
    showToast(`${name} を表示に戻しました`);
    await reloadLists();
  };
  const hide = async (name) => {
    let item;
    try { item = await hiddenBrands.hide(name); } catch (e) { showToast(`${name} をブランド非表示にできませんでした（${e.message}）`); return; }
    brands = brands.filter((b) => b.name !== name);
    hidden = [item, ...hidden.filter((h) => h.name !== name)];
    showToast(`${name} をブランド非表示にしました`, { label: "元に戻す", run: () => unhide(name) });
    draw();
  };

  const params = new URLSearchParams(location.search);
  const state = { q: params.get("q") || "", tag: params.get("tag") || "", letter: params.get("letter") || "", sort: params.get("sort") || "count", stock: params.get("all") !== "1", limit: BRAND_PAGE };
  const letters = ["A", ..."BCDEFGHIJKLMNOPQRSTUVWXYZ", "0-9", "あ"];
  const present = new Set(brands.map((b) => initialOf(b.name)));
  const listBox = el("div", { class: "directory" });
  const countLine = el("p", { class: "hint", "aria-live": "polite" });
  const search = el("input", { type: "search", class: "page-search", placeholder: "ブランド名（英語・日本語）で探す", value: state.q, "aria-label": "ブランド名で探す" });
  const tagBar = el("div", { class: "tag-filter", role: "group", "aria-label": "タグで絞り込む" });
  const letterBar = el("div", { class: "letter-bar", role: "group", "aria-label": "頭文字で絞り込む" });
  const sortSel = el("select", { "aria-label": "並び順" }, el("option", { value: "count" }, "商品が多い順"), el("option", { value: "name" }, "名前順"));
  sortSel.value = state.sort;
  const stockChk = el("input", { type: "checkbox" });
  stockChk.checked = state.stock;

  const sync = () => {
    const p = new URLSearchParams();
    if (state.q) p.set("q", state.q);
    if (state.tag) p.set("tag", state.tag);
    if (state.letter) p.set("letter", state.letter);
    if (state.sort !== "count") p.set("sort", state.sort);
    if (!state.stock) p.set("all", "1");
    history.replaceState({}, "", p.toString() ? `/brands?${p}` : "/brands");
  };
  const draw = () => {
    if (state.tag === "_hidden" && !hidden.length) state.tag = "";
    const tagEntries = [["", "すべて"], ["_fav", "お気に入り"], ...Object.entries(tagNames)];
    if (hidden.length) tagEntries.push(["_hidden", `非表示中（${hidden.length}）`]);
    tagBar.replaceChildren(...tagEntries.map(([v, label]) => el("button", {
      type: "button", class: "chip", "aria-pressed": String(state.tag === v), onclick: () => { state.tag = v; redraw(); },
    }, label)));
    letterBar.replaceChildren(...["", ...letters].map((l) => el("button", {
      type: "button", class: "letter", "aria-pressed": String(state.letter === l), disabled: l && !present.has(l) ? true : null,
      onclick: () => { state.letter = l; redraw(); },
    }, l || "ALL")));
    if (state.tag === "_hidden") {
      countLine.textContent = `非表示中 ${hidden.length}ブランド（検索・一覧に出しません）`;
      listBox.replaceChildren(el("ul", { class: "directory-list" }, ...hidden.map((h) => el("li", { class: "directory-item" },
        el("span", { class: "directory-link" }, el("span", { class: "directory-name" }, h.name)),
        el("button", { type: "button", class: "link-btn", onclick: () => unhide(h.name) }, "表示に戻す")))));
      sync();
      return;
    }
    const text = norm(state.q);
    let shown = brands.filter((b) => (!state.stock || b.count)
      && (!state.tag || (state.tag === "_fav" ? fav.hasBrand(b.name) : b.tags.includes(state.tag)))
      && (!state.letter || initialOf(b.name) === state.letter)
      && (!text || [b.name, ...b.aliases].some((n) => norm(n).includes(text))));
    shown = shown.sort(state.sort === "name" ? (a, b) => a.name.localeCompare(b.name, "ja") : (a, b) => b.count - a.count || a.name.localeCompare(b.name, "ja"));
    countLine.textContent = `${shown.length}ブランド`;
    if (!shown.length) { listBox.replaceChildren(emptyState("該当するブランドがありません", "条件を変えてお試しください。")); sync(); return; }
    // 多いときは先頭から少しずつ出す（全ブランドを一度に並べると重い）
    const total = shown.length;
    shown = shown.slice(0, state.limit);
    // 名前順のときは頭文字ごとに見出しを付ける
    const groups = state.sort === "name" ? Object.entries(shown.reduce((acc, b) => { (acc[initialOf(b.name)] ||= []).push(b); return acc; }, {})) : [["", shown]];
    listBox.replaceChildren(...groups.map(([letter, items]) => el("section", { class: "directory-group" },
      letter ? el("h2", { class: "directory-letter" }, letter) : null,
      el("ul", { class: "directory-list" }, ...items.map((b) => {
        const ja = b.aliases.find((a) => /[぀-ヿ一-龯]/.test(a));
        return el("li", { class: "directory-item" },
          el("a", { class: "directory-link", href: `/brands/${encodeURIComponent(b.slug)}` },
            el("span", { class: "directory-thumb" }, productImage(b.cover, "", { large: false })),
            el("span", { class: "directory-name" }, b.name, ja ? el("small", {}, ja) : null),
            el("span", { class: "directory-meta" }, b.count ? `${b.count.toLocaleString()}点` : "掲載なし", b.sale_count ? el("em", {}, ` 値引き${b.sale_count}`) : null)),
          favStar(b.name, () => { if (state.tag === "_fav") draw(); }),
          hideBrandButton(b.name, hide));
      })))));
    if (total > shown.length) {
      listBox.append(el("div", { class: "more" }, el("button", {
        type: "button", class: "btn btn-outline",
        onclick: (e) => { state.limit += BRAND_PAGE * 2; e.currentTarget.disabled = true; draw(); },
      }, `さらに表示（残り${(total - shown.length).toLocaleString()}ブランド）`)));
    }
    sync();
  };
  // 条件を変えたら先頭から出し直す
  const redraw = () => { state.limit = BRAND_PAGE; draw(); };
  search.addEventListener("input", debounce(() => { state.q = search.value.trim(); redraw(); }, 120));
  sortSel.addEventListener("change", () => { state.sort = sortSel.value; redraw(); });
  stockChk.addEventListener("change", () => { state.stock = stockChk.checked; redraw(); });

  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["ホーム", "/"], ["ブランド"]),
    el("header", { class: "page-header" }, el("p", { class: "eyebrow" }, "Brand Directory"), el("h1", { class: "page-title" }, "ブランド一覧"),
      el("p", { class: "page-lead" }, "収録しているブランドの一覧です。タグ・頭文字・名前で絞り込めます。☆でお気に入りに登録、「非表示」で検索・一覧から外せます（このブラウザだけ）。")),
    el("div", { class: "directory-tools" }, search, tagBar, letterBar,
      el("div", { class: "directory-options" }, countLine,
        el("label", { class: "check" }, stockChk, "掲載中の商品があるブランドのみ"), sortSel)),
    listBox));
  draw();
}

// ---------------------------------------------------------------- ブランド詳細
async function renderBrand(slug) {
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "hero-skeleton" })));
  let b, tagNames;
  try {
    [b, tagNames] = await Promise.all([getJSON(`/api/brands/${encodeURIComponent(slug)}`), getJSON("/api/options").then((o) => o.groups || {})]);
  } catch (e) {
    if (e.status === 404) notFound("ブランド", ["ブランド一覧へ", "/brands"]); else loadingFailed(e, () => renderBrand(slug));
    return;
  }
  setTitle(b.name);
  const isHidden = hiddenBrands.has(b.name);
  const hiddenNote = isHidden ? notice(`${b.name} は非表示にしています（このブラウザだけ）。検索・一覧には出ません。`, async () => {
    await hiddenBrands.unhide(b.name);
    showToast(`${b.name} を表示に戻しました`);
    renderBrand(slug);
  }, "表示に戻す") : null;
  const brandQuery = `brand=${encodeURIComponent(b.name)}&gender=all`;
  const items = el("section", { class: "page-section" }, sectionHead("Items", "このブランドの商品", { href: `/search?${brandQuery}`, text: `すべて見る（${b.count.toLocaleString()}点）` }));
  const sale = el("section", { class: "page-section sale-band" }, sectionHead("Sale", "値引き中の商品", b.sale_count ? { href: `/sale?brand=${encodeURIComponent(b.name)}&gender=all`, text: "セールで見る" } : null));
  const about = el("section", { class: "page-section brand-about" }, sectionHead("About", "ブランドについて"),
    b.description ? el("p", { class: "brand-description" }, b.description) : el("p", { class: "hint" }, "このブランドの紹介文はまだ登録されていません。"),
    b.feature ? el("dl", { class: "attrs" }, el("dt", {}, "登録メモ"), el("dd", {}, b.feature)) : null,
    b.aliases.length ? el("dl", { class: "attrs" }, el("dt", {}, "別表記"), el("dd", {}, b.aliases.join(" / "))) : null);

  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["ホーム", "/"], ["ブランド", "/brands"], [b.name]),
    hiddenNote,
    el("header", { class: "brand-hero" },
      el("div", { class: "brand-hero-media" }, productImage(b.cover, "")),
      el("div", { class: "brand-hero-copy" },
        el("p", { class: "eyebrow" }, "Brand"),
        el("div", { class: "brand-hero-title" }, el("h1", { class: "page-title" }, b.name), favStar(b.name)),
        b.tags.length ? el("ul", { class: "chip-list" }, ...b.tags.map((t) => el("li", {}, el("a", { class: "chip", href: `/brands?tag=${encodeURIComponent(t)}` }, tagNames[t] || t)))) : null,
        el("dl", { class: "stats" },
          el("div", {}, el("dt", {}, "掲載商品"), el("dd", {}, `${b.count.toLocaleString()}点`)),
          el("div", {}, el("dt", {}, "値引き中"), el("dd", {}, `${b.sale_count.toLocaleString()}点`)),
          el("div", {}, el("dt", {}, "取扱ショップ"), el("dd", {}, `${b.shop_count}店`))),
        el("div", { class: "hero-actions" },
          el("a", { class: "btn btn-primary", href: `/search?${brandQuery}` }, "商品を検索する", icon("arrow")),
          b.sale_count ? el("a", { class: "btn btn-outline", href: `/sale?brand=${encodeURIComponent(b.name)}&gender=all` }, "セール商品") : null))),
    about, items,
    b.sale_count ? sale : null,
    el("section", { class: "page-section" }, sectionHead("Shops", "取扱ショップ"),
      b.shops.length ? el("ul", { class: "link-list" }, ...b.shops.map((s) => el("li", {},
        el("a", { href: `/shops/${encodeURIComponent(s.seller_id)}` }, s.name),
        el("a", { class: "hint", href: `/search?${brandQuery}&seller_id=${encodeURIComponent(s.seller_id)}` }, `${s.count.toLocaleString()}点を見る`))))
        : el("p", { class: "hint" }, "掲載中の取扱ショップはありません。")),
    el("section", { class: "page-section" }, sectionHead("Similar", "近いブランド"),
      el("p", { class: "hint" }, "同じスタイルのタグ・同じショップでの取扱をもとに選んでいます。"),
      b.similar.length ? el("div", { class: "brand-feature-grid compact" }, ...b.similar.map((x) => brandTile(x, tagNames))) : el("p", { class: "hint" }, "近いブランドは見つかりませんでした。"))));
  if (isHidden) items.append(el("p", { class: "hint" }, "非表示中のブランドの商品は表示しません。"));
  else if (b.count) productSection(items, `${brandQuery}&in_stock=true&condition=new&grouped=true&results=12`, { more: true });
  else items.append(emptyState("掲載中の商品はありません", "収集の対象になると、ここに表示されます。"));
  if (b.sale_count && !isHidden) productSection(sale, `${brandQuery}&in_stock=true&condition=new&grouped=true&sale=price&sort=-discount&results=12`, { rail: true, basis: true });
}

// ---------------------------------------------------------------- ショップ
async function renderShops() {
  setTitle("ショップ一覧");
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "grid" }, ...skeletonCards(6))));
  let shops;
  try { shops = await getJSON("/api/shops"); } catch (e) { loadingFailed(e, renderShops); return; }
  const search = el("input", { type: "search", class: "page-search", placeholder: "ショップ名・ブランド名で探す", "aria-label": "ショップを探す" });
  const box = el("div");
  const draw = () => {
    const text = norm(search.value);
    const match = (s) => !text || [s.name, s.seller_id, ...s.top_brands].some((n) => norm(n).includes(text));
    const reg = shops.filter((s) => s.registered && match(s));
    const others = shops.filter((s) => !s.registered && s.count && match(s));
    box.replaceChildren(
      el("section", { class: "page-section" }, sectionHead("Selected Shops", `登録ショップ（${reg.length}）`),
        reg.length ? el("div", { class: "shop-grid" }, ...reg.map(shopCard)) : emptyState("該当するショップがありません", "")),
      others.length ? el("section", { class: "page-section" }, sectionHead("Other Shops", `そのほかの取扱ショップ（${others.length}）`),
        el("p", { class: "hint" }, "ブランド名での収集で見つかったショップです（登録ショップ以外）。"),
        el("div", { class: "shop-grid compact" }, ...others.map(shopCard))) : null);
  };
  search.addEventListener("input", debounce(draw, 120));
  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["ホーム", "/"], ["ショップ"]),
    el("header", { class: "page-header" }, el("p", { class: "eyebrow" }, "Shop Directory"), el("h1", { class: "page-title" }, "ショップ一覧"),
      el("p", { class: "page-lead" }, "商品を取り扱うセレクトショップの一覧です。特徴は登録されたメモだけを表示しています。")),
    el("div", { class: "directory-tools" }, search), box));
  draw();
}

async function renderShop(id) {
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "hero-skeleton" })));
  let s;
  try { s = await getJSON(`/api/shops/${encodeURIComponent(id)}`); } catch (e) {
    if (e.status === 404) notFound("ショップ", ["ショップ一覧へ", "/shops"]); else loadingFailed(e, () => renderShop(id));
    return;
  }
  setTitle(s.name);
  const q = `seller_id=${encodeURIComponent(s.seller_id)}&gender=all`;
  const items = el("section", { class: "page-section" }, sectionHead("Items", "新着の取扱商品", { href: `/search?${q}`, text: `すべて見る（${s.count.toLocaleString()}点）` }));
  const sale = el("section", { class: "page-section sale-band" }, sectionHead("Sale", "値引き中の商品"));
  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["ホーム", "/"], ["ショップ", "/shops"], [s.name]),
    el("header", { class: "page-header shop-header" },
      el("p", { class: "eyebrow" }, s.registered ? "Selected Shop" : "Shop"),
      el("h1", { class: "page-title" }, s.name),
      s.description ? el("p", { class: "page-lead" }, s.description) : el("p", { class: "hint" }, "ショップの紹介文はまだ登録されていません。"),
      el("dl", { class: "attrs" },
        s.focus ? el("dt", {}, "登録メモ") : null, s.focus ? el("dd", {}, s.focus) : null,
        el("dt", {}, "販売先"), el("dd", {}, shopPlatform(s.seller_id)),
        el("dt", {}, "ショップID"), el("dd", {}, s.seller_id)),
      el("dl", { class: "stats" },
        el("div", {}, el("dt", {}, "掲載商品"), el("dd", {}, `${s.count.toLocaleString()}点`)),
        el("div", {}, el("dt", {}, "ブランド"), el("dd", {}, `${s.brand_count}`)),
        el("div", {}, el("dt", {}, "値引き中"), el("dd", {}, `${s.sale_count.toLocaleString()}点`))),
      el("div", { class: "hero-actions" },
        el("a", { class: "btn btn-primary", href: `/search?${q}` }, "このショップで探す", icon("arrow")),
        s.url && isHttps(s.url) ? el("a", { class: "btn btn-outline", href: s.url, target: "_blank", rel: "noopener noreferrer" }, s.seller_id.startsWith("cm-") ? "ショップのサイト" : `${shopPlatform(s.seller_id)}のショップページ`, icon("external")) : null)),
    el("section", { class: "page-section" }, sectionHead("Brands", "取扱ブランド"),
      s.brands.length ? el("ul", { class: "chip-list brand-chips" }, ...s.brands.map((b) => el("li", {},
        el("a", { class: "chip", href: `/brands/${encodeURIComponent(b.slug)}` }, b.name, el("span", { class: "chip-count" }, String(b.count))))))
        : el("p", { class: "hint" }, "掲載中のブランドはありません。")),
    items, s.sale_count ? sale : null));
  if (s.count) productSection(items, `${q}&in_stock=true&condition=new&grouped=true&results=12`, { more: true });
  else items.append(emptyState("掲載中の商品はありません", ""));
  if (s.sale_count) productSection(sale, `${q}&in_stock=true&condition=new&grouped=true&sale=price&sort=-discount&results=12`, { rail: true, basis: true });
}

// ---------------------------------------------------------------- デバッグ（ショップ別の全商品）
// 取った商品を、掲載・非掲載（理由）・カテゴリ・在庫つきで並べる。/api/debug/*（DB だけ）
const DEBUG_STATUS = { all: "すべて", shown: "画面に出る", published: "掲載", unpublished: "非掲載", unprocessed: "未加工" };
const DEBUG_STOCK = { all: "在庫: すべて", in: "在庫あり", out: "売り切れ", unknown: "在庫不明" };
const num = (n) => n.toLocaleString();

// デバッグのトップ。管理用のページはここに足していく
const DEBUG_PAGES = [
  ["/debug/shops", "ショップ一覧", "取得元ごとのショップと件数（取得・在庫あり・掲載・非掲載の理由）、設定の有無・最終取得。ショップの全商品"],
  ["/debug/no-measurements", "採寸がない商品", "掲載中で実寸が読めていない商品（読み取りの改善候補）。カテゴリ・ショップ別の件数"],
  ["/debug/groups", "名寄せ（同じ商品）", "まとめた商品と出品。まとめの理由（型番・色違い・判断…）ごとに確認"],
  ["/debug/brands", "ブランドと不要ブランド", "ブランドごとの掲載数。不要ブランドの登録・解除（検索に出さず、収集の対象外にする）"],
  ["/debug/brand-candidates", "ブランドの候補", "ブランドが空で載らない商品の商品名から拾ったブランド名。マスタに足す・ブランドではないにする"],
];
const pct = (a, b) => (b ? `${Math.round((a / b) * 100)}%` : "—");

async function renderDebugHome() {
  setTitle("デバッグ");
  const menu = el("ul", { class: "debug-menu" }, ...DEBUG_PAGES.map(([href, title, text]) => el("li", {},
    el("a", { href }, el("b", {}, title), el("span", { class: "debug-mute" }, text)))));
  const box = el("div", {}, el("div", { class: "hero-skeleton" }));
  root.replaceChildren(el("div", { class: "page-wrap" },
    el("header", { class: "page-header" }, el("p", { class: "eyebrow" }, "Debug"), el("h1", { class: "page-title" }, "デバッグ・管理")),
    el("p", { class: "hint" }, "DB の中身を確かめるためのページです（DEBUG_PAGES=true のときだけ表示）。外部のサイト・API は呼びません。"),
    menu, box));
  let d;
  try { d = await getJSON("/api/debug/overview"); } catch (e) { box.replaceChildren(notice(e.message, renderDebugHome)); return; }
  const cov = [["掲載", (c) => num(c.products)], ["在庫あり", (c) => num(c.in_stock)],
    ["実寸", (c) => `${num(c.measured)} / ${num(c.measure_target)}（${pct(c.measured, c.measure_target)}）`],
    ["素材", (c) => `${num(c.materials)}（${pct(c.materials, c.in_stock)}）`],
    ["色", (c) => `${num(c.colors)}（${pct(c.colors, c.in_stock)}）`],
    ["色×サイズの在庫", (c) => `${num(c.variants)}（${pct(c.variants, c.in_stock)}）`],
    ["生産国", (c) => `${num(c.origin)}（${pct(c.origin, c.in_stock)}）`],
    ["カテゴリ other", (c) => num(c.category_other)]];
  const raw = Object.fromEntries(d.raw.map((r) => [r.value, r.count]));
  const covTable = el("table", { class: "debug-table" },
    el("thead", {}, el("tr", {}, el("th", {}, "取得元"), el("th", { class: "num" }, "取得"), ...cov.map(([t]) => el("th", { class: "num" }, t)))),
    el("tbody", {}, ...d.coverage.map((c) => el("tr", {}, el("td", {}, { colorme: "カラーミー", shopify: "Shopify", yahoo: "Yahoo!ショッピング" }[c.source] || c.source), el("td", { class: "num" }, num(raw[c.source] || 0)),
      ...cov.map(([, f]) => el("td", { class: "num" }, f(c)))))));
  const stat = (label, value, href) => (href
    ? el("li", {}, el("a", { href }, el("b", {}, value), el("span", {}, label)))
    : el("li", {}, el("b", {}, value), el("span", {}, label)));
  const runs = d.runs.length ? el("table", { class: "debug-table" },
    el("thead", {}, el("tr", {}, ...["ID", "状態", "店", "リクエスト", "開始", "終了"].map((h) => el("th", {}, h)))),
    el("tbody", {}, ...d.runs.map((r) => el("tr", {}, el("td", {}, String(r.id)),
      el("td", {}, r.status === "completed" ? el("span", { class: "debug-ok" }, "完了") : el("span", { class: "debug-ng" }, r.status)),
      el("td", {}, r.shops.join(", ")), el("td", { class: "num" }, num(r.request_count)),
      el("td", {}, fmtDate(r.started_at)), el("td", {}, r.finished_at ? fmtDate(r.finished_at) : "—"))))) : el("p", { class: "hint" }, "まだありません");
  box.replaceChildren(
    el("h2", { class: "debug-h" }, "データの状態"),
    el("ul", { class: "debug-stats" },
      stat("まとめた商品（出品2つ以上）", num(d.multi_groups), "/debug/groups"),
      stat("未確定の重複候補", num(d.candidates)),
      stat("判断待ち（抽出・カテゴリ）", num(d.review_pending)),
      stat("自動で追加したブランド", num(d.brand_additions))),
    el("p", { class: "hint" }, `最終の加工: ${d.last_processed ? fmtDate(d.last_processed) : "—"} ／ 最終の名寄せ: ${d.last_grouped ? fmtDate(d.last_grouped) : "—"} ／ カラーミーの最終取得: ${d.colorme_last_checked ? fmtDate(d.colorme_last_checked) : "—"}`),
    el("h2", { class: "debug-h" }, "取得元ごとの読み取り（割合は在庫ありの商品のうち）"),
    el("div", { class: "debug-scroll" }, covTable),
    el("h2", { class: "debug-h" }, "名寄せの理由（グループ数）"),
    el("ul", { class: "chip-list" }, ...d.groups.map((g) => el("li", {}, el("a", { class: "chip", href: `/debug/groups?method=${encodeURIComponent(g.value)}${g.value === "single" ? "&min_offers=1" : ""}` }, `${GROUP_METHOD[g.value] || g.value} ${num(g.count)}`)))),
    el("h2", { class: "debug-h" }, "Yahoo! の収集（新しい順）"),
    el("div", { class: "debug-scroll" }, runs));
}

const SOURCE_LABEL = { colorme: "カラーミー", shopify: "Shopify", yahoo: "Yahoo!" };

// 名寄せの理由（product_groups.method）
const GROUP_METHOD = {
  single: "1出品だけ", jan: "JAN", model: "型番", name_model: "商品名の型番", color_variant: "色違い",
  decision: "判断", "model+decision": "型番＋判断", "jan+decision": "JAN＋判断",
};

async function renderDebugGroups() {
  setTitle("デバッグ: 名寄せ");
  const params = new URLSearchParams(location.search);
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "hero-skeleton" })));
  let d;
  try { d = await getJSON(`/api/debug/groups?${params}`); } catch (e) { loadingFailed(e, renderDebugGroups); return; }
  const link = (changes) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) { if (v === null || v === "") p.delete(k); else p.set(k, v); }
    if (!("page" in changes)) p.delete("page");
    const qs = p.toString();
    return `${location.pathname}${qs ? `?${qs}` : ""}`;
  };
  const cur = params.get("method");
  const srcNow = params.get("source");
  const srcBar = el("ul", { class: "chip-list" }, ...[[null, "取得元: すべて"], ["colorme", "カラーミーを含む"], ["shopify", "Shopifyを含む"], ["yahoo", "Yahoo!を含む"]].map(([v, label]) =>
    el("li", {}, el("a", { class: `chip ${srcNow === v ? "is-active" : ""}`, href: link({ source: v, method: null }) }, label))));
  const methods = el("ul", { class: "chip-list" },
    el("li", {}, el("a", { class: `chip ${cur ? "" : "is-active"}`, href: link({ method: null }) }, "すべて")),
    ...d.methods.filter((m) => m.value !== "single").map((m) => el("li", {}, el("a", { class: `chip ${cur === m.value ? "is-active" : ""}`, href: link({ method: m.value }) }, `${GROUP_METHOD[m.value] || m.value} ${num(m.count)}`))));
  const q = el("input", { type: "search", class: "page-search", name: "q", value: params.get("q") || "", placeholder: "商品名・ブランド・型番で絞る" });
  const form = el("form", { class: "debug-form", onsubmit: (e) => { e.preventDefault(); location.href = link({ q: q.value.trim() }); } },
    q, el("button", { class: "btn btn-outline", type: "submit" }, "絞る"));
  const nav = () => el("p", { class: "debug-nav" }, `${num(d.total)}グループ（${d.page}/${d.pages}ページ） `,
    d.page > 1 ? el("a", { href: link({ page: d.page - 1 }) }, "← 前") : null, " ",
    d.page < d.pages ? el("a", { href: link({ page: d.page + 1 }) }, "次 →") : null);
  const groups = d.items.map((g) => el("section", { class: "debug-group" },
    el("header", {},
      g.image_url && isHttps(g.image_url) ? el("img", { class: "debug-thumb", src: g.image_url, loading: "lazy", alt: "" }) : null,
      el("div", {}, el("b", {}, g.name || "（名前なし）"),
        el("p", { class: "debug-mute" }, `${g.brand || "ブランド不明"} ／ ${GROUP_METHOD[g.method] || g.method}${g.model_number ? ` ／ 型番 ${g.model_number}` : ""} ／ ${g.offer_count}出品・${g.shop_count}店 ／ ${g.min_price === g.max_price ? yen(g.min_price) : `${yen(g.min_price)}〜${yen(g.max_price)}`}`))),
    el("table", { class: "debug-table" }, el("tbody", {}, ...g.members.map((m) => el("tr", {},
      el("td", {}, el("a", { href: `/products/${encodeURIComponent(m.source)}/${encodeURIComponent(m.product_id)}` }, m.name || m.product_id)),
      el("td", {}, m.shop_name || ""), el("td", {}, m.colors.slice(0, 4).join("・")),
      el("td", { class: "num" }, typeof m.price === "number" ? yen(m.price) : ""),
      el("td", {}, m.in_stock ? "在庫あり" : el("span", { class: "debug-ng" }, "売り切れ"))))))));
  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["デバッグ", "/debug"], ["名寄せ"]),
    el("header", { class: "page-header" }, el("p", { class: "eyebrow" }, "Debug"), el("h1", { class: "page-title" }, "名寄せ（同じ商品のまとめ）")),
    el("p", { class: "hint" }, "出品が2つ以上のグループ（出品の多い順）。まとめ方がおかしいものは collection review（resolve-groups）で「別」と判断できます。"),
    srcBar, methods, form, nav(), ...groups, nav()));
}

// 採寸（実寸）がない掲載中の商品
const MEASURE_STATUS = { not_found: "説明文から読めなかった", unknown: "判定できない" };
async function renderDebugNoMeasure() {
  setTitle("デバッグ: 採寸がない商品");
  const params = new URLSearchParams(location.search);
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "hero-skeleton" })));
  let d;
  try { d = await getJSON(`/api/debug/no-measurements?${params}`); } catch (e) { loadingFailed(e, renderDebugNoMeasure); return; }
  const link = (changes) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) { if (v === null || v === "") p.delete(k); else p.set(k, v); }
    if (!("page" in changes)) p.delete("page");
    const qs = p.toString();
    return `${location.pathname}${qs ? `?${qs}` : ""}`;
  };
  const chips = (key, items) => el("ul", { class: "chip-list" },
    el("li", {}, el("a", { class: `chip ${params.get(key) ? "" : "is-active"}`, href: link({ [key]: null }) }, "すべて")),
    ...items.map(([v, label]) => el("li", {}, el("a", { class: `chip ${params.get(key) === v ? "is-active" : ""}`, href: link({ [key]: v }) }, label))));
  const stockNow = params.get("stock") || "in";
  const stockBar = el("ul", { class: "chip-list" }, ...[["in", "在庫あり"], ["out", "売り切れ"], ["all", "在庫: すべて"]].map(([k, v]) =>
    el("li", {}, el("a", { class: `chip ${stockNow === k ? "is-active" : ""}`, href: link({ stock: k === "in" ? null : k, category: null, shop: null }) }, v))));
  const srcNow = params.get("source");
  const srcBar = el("ul", { class: "chip-list" },
    el("li", {}, el("a", { class: `chip ${srcNow ? "" : "is-active"}`, href: link({ source: null, shop: null }) }, `取得元: すべて ${num(d.sources.reduce((a, x) => a + x.count, 0))}`)),
    ...d.sources.map((x) => el("li", {}, el("a", { class: `chip ${srcNow === x.value ? "is-active" : ""}`, href: link({ source: x.value, shop: null }) }, `${SOURCE_LABEL[x.value] || x.value} ${num(x.count)}`))));
  const grouped = params.get("group") === "shop";
  const groupToggle = el("label", { class: "debug-check" },
    el("input", { type: "checkbox", checked: grouped, onchange: (e) => { location.href = link({ group: e.target.checked ? "shop" : null }); } }),
    " ショップごとにまとめて表示");
  const q = el("input", { type: "search", class: "page-search", name: "q", value: params.get("q") || "", placeholder: "商品名・ブランドで絞る" });
  const form = el("form", { class: "debug-form", onsubmit: (e) => { e.preventDefault(); location.href = link({ q: q.value.trim() }); } },
    q, el("button", { class: "btn btn-outline", type: "submit" }, "絞る"));
  const nav = () => el("p", { class: "debug-nav" }, `${num(d.total)}件（${d.page}/${d.pages}ページ） `,
    d.page > 1 ? el("a", { href: link({ page: d.page - 1 }) }, "← 前") : null, " ",
    d.page < d.pages ? el("a", { href: link({ page: d.page + 1 }) }, "次 →") : null);
  const two = (a, b) => [a || "", el("br"), el("span", { class: "debug-mute" }, b || "")];
  const row = (it) => el("tr", {},
    el("td", {}, it.image_url && isHttps(it.image_url) ? el("img", { class: "debug-thumb", src: it.image_url, loading: "lazy", alt: "" }) : null),
    el("td", {}, ...two(it.name, `${it.source}:${it.product_id}`)),
    el("td", {}, it.master_brand || ""),
    el("td", {}, ...two(it.shop_name, it.shop_id)),
    el("td", {}, it.category || el("span", { class: "debug-mute" }, "(なし)")),
    el("td", {}, MEASURE_STATUS[it.status] || it.status),
    el("td", { class: "num" }, typeof it.price === "number" ? yen(it.price) : ""),
    el("td", {}, it.in_stock ? "在庫あり" : el("span", { class: "debug-ng" }, "売り切れ")),
    el("td", {}, el("a", { href: `/products/${encodeURIComponent(it.source)}/${encodeURIComponent(it.product_id)}` }, "画面"), " ",
      it.url && isHttps(it.url) ? el("a", { href: it.url, target: "_blank", rel: "noopener noreferrer" }, "店") : null));
  const head = ["", "商品名 / ID", "ブランド", "ショップ", "独自カテゴリ", "採寸", "価格", "在庫", ""];
  const shopTotal = Object.fromEntries(d.shop_groups.map((x) => [x.value, x.count]));
  let bodies;
  if (grouped) {
    // ショップ順に並んだ行を、ショップごとの tbody に分ける（見出し行を押すと折りたたむ）
    bodies = [];
    let cur = null;
    let body = null;
    for (const it of d.items) {
      const key = `${it.source}:${it.shop_id}`;
      if (key !== cur) {
        cur = key;
        const tb = el("tbody", { class: "debug-shopbody" });
        const toggle = el("button", { type: "button", class: "debug-fold", "aria-expanded": "true",
          onclick: () => { const open = tb.classList.toggle("is-folded") === false; toggle.setAttribute("aria-expanded", String(open)); } }, "");
        tb.append(el("tr", { class: "debug-grouprow" }, el("th", { colspan: String(head.length) }, toggle,
          el("a", { href: link({ shop: key, group: null }) }, it.shop_name || it.shop_id || "?"),
          el("span", { class: "debug-mute" }, ` ${SOURCE_LABEL[it.source] || it.source} ／ ${it.shop_id}${shopTotal[key] ? ` ／ 全${num(shopTotal[key])}件` : ""}`))));
        bodies.push(tb);
        body = tb;
      }
      body.append(row(it));
    }
  } else bodies = [el("tbody", {}, ...d.items.map(row))];
  const foldAll = (fold) => { for (const tb of bodies) { tb.classList.toggle("is-folded", fold); tb.querySelector(".debug-fold")?.setAttribute("aria-expanded", String(!fold)); } };
  // ショップ別の集計（絞り込みをすべてかけた後の件数。ページをまたいだ全体）
  const summary = grouped && d.shop_groups.length ? el("details", { class: "debug-details", open: true },
    el("summary", {}, `ショップ別の集計（${num(d.shop_groups.length)}店）`),
    el("div", { class: "debug-scroll debug-summary" }, el("table", { class: "debug-table" },
      el("thead", {}, el("tr", {}, ...["ショップ", "取得元", "件数", "読めなかった", "判定できない", "在庫あり"].map((h, k) => el("th", { class: k >= 2 ? "num" : null }, h)))),
      el("tbody", {}, ...d.shop_groups.map((g) => el("tr", {},
        el("td", {}, el("a", { href: link({ shop: g.value, group: null }) }, g.name || g.shop_id || "?"), el("span", { class: "debug-mute" }, ` ${g.shop_id || ""}`)),
        el("td", {}, SOURCE_LABEL[g.source] || g.source),
        el("td", { class: "num" }, num(g.count)), el("td", { class: "num" }, num(g.not_found)),
        el("td", { class: "num" }, num(g.unknown)), el("td", { class: "num" }, num(g.in_stock)))))))) : null;
  const foldBar = grouped ? el("p", { class: "debug-nav" },
    el("button", { type: "button", class: "btn btn-outline btn-sm", onclick: () => foldAll(true) }, "すべて畳む"), " ",
    el("button", { type: "button", class: "btn btn-outline btn-sm", onclick: () => foldAll(false) }, "すべて開く")) : null;
  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["デバッグ", "/debug"], ["採寸がない商品"]),
    el("header", { class: "page-header" }, el("p", { class: "eyebrow" }, "Debug"), el("h1", { class: "page-title" }, "採寸がない商品")),
    el("p", { class: "hint" }, "掲載中で、実寸を扱う商品（バッグ・靴などは除く）のうち、実寸が1つも読めていないもの。件数の内訳は在庫の条件だけで数えています。"),
    stockBar, srcBar,
    d.statuses.length ? chips("status", d.statuses.map((s) => [s.value, `${MEASURE_STATUS[s.value] || s.value} ${num(s.count)}`])) : null,
    d.categories.length ? chips("category", d.categories.map((c) => [c.value, `${c.value} ${num(c.count)}`])) : null,
    d.shops.length ? el("details", { class: "debug-details" }, el("summary", {}, `ショップ別（上位${d.shops.length}）`),
      chips("shop", d.shops.map((s) => [s.value, `${s.name || s.value} ${num(s.count)}`]))) : null,
    form, groupToggle, summary, nav(), foldBar,
    el("div", { class: "debug-scroll" }, el("table", { class: "debug-table" },
      el("thead", {}, el("tr", {}, ...head.map((h, i) => el("th", { class: i === 6 ? "num" : null }, h)))),
      ...bodies)),
    nav()));
}

// ショップのまとまり（/api/debug/shops の group）
const SHOP_GROUPS = [
  ["colorme", "カラーミー（設定の店: config/colorme_shops.yaml）"],
  ["shopify", "Shopify（設定の店: config/shopify_shops.yaml）"],
  ["yahoo_registered", "Yahoo!ショッピング（店舗マスタ: config/shops.yaml）"],
  ["yahoo_other", "Yahoo!ショッピング（そのほか: キーワード検索などで取れた店）"],
  ["other", "そのほか"],
];

// ---------------------------------------------------------------- デバッグ（ブランドと不要ブランド）
// 2026-12-19 ユーザー要望: 不要ブランドを DB に持ち、画面から登録・解除する（/api/debug/unwanted-brands）
const UNWANTED_REASON = { unneeded: "不要", not_brand: "ブランドではない" };
const UNWANTED_SOURCE = { yaml: "設定", screen: "画面" };

async function sendJSON(method, url, body) {
  return getJSON(url, undefined, {
    method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined,
  });
}

// ブランドの候補（2026-12-19）: 載っていない商品の商品名から拾った名前を、人が確かめてマスタに足す
const CANDIDATE_PATTERN = { bracket: "【名前/読み】", paren: "名前(読み)", kana: "名前 読み", slash: "名前 / …" };

async function renderDebugBrandCandidates() {
  setTitle("デバッグ: ブランドの候補");
  const params = new URLSearchParams(location.search);
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "hero-skeleton" })));
  let data;
  try { data = await getJSON(`/api/debug/brand-candidates?${params}`); } catch (e) { loadingFailed(e, renderDebugBrandCandidates); return; }
  const link = (changes) => {
    const p = new URLSearchParams(location.search);
    for (const [k, v] of Object.entries(changes)) { if (v === null || v === "") p.delete(k); else p.set(k, String(v)); }
    return `/debug/brand-candidates${p.toString() ? `?${p}` : ""}`;
  };
  const done = (tr, text) => { tr.classList.add("debug-done"); tr.lastElementChild.replaceChildren(el("span", { class: "debug-mute" }, text)); };
  const row = (c) => {
    const nameIn = el("input", { type: "text", class: "page-search", value: c.name, maxlength: "100", "aria-label": "マスタに足す名前" });
    const aliasIn = el("input", { type: "text", class: "page-search", value: c.aliases.join("、"), maxlength: "200", placeholder: "別名（、で区切る）", "aria-label": "別名" });
    const addBtn = el("button", { type: "button", class: "btn btn-primary" }, "マスタに足す");
    const notBtn = el("button", { type: "button", class: "btn btn-outline" }, "ブランドではない");
    const tr = el("tr", {},
      el("td", {}, nameIn, aliasIn),
      el("td", { class: "num" }, num(c.items)),
      el("td", {}, c.shops.join("・"), c.shop_count > c.shops.length ? el("span", { class: "debug-mute" }, ` ほか${c.shop_count - c.shops.length}店`) : null),
      el("td", {}, CANDIDATE_PATTERN[c.pattern] || c.pattern),
      el("td", {}, ...c.examples.map((x) => el("div", { class: "debug-mute" }, x))),
      el("td", {}, el("div", { class: "debug-form" }, addBtn, notBtn,
        el("a", { href: `/search?q=${encodeURIComponent(c.name)}&gender=all`, target: "_blank", rel: "noopener" }, "検索"))));
    addBtn.addEventListener("click", async () => {
      const name = nameIn.value.trim();
      const aliases = aliasIn.value.split(/[、,]/).map((x) => x.trim()).filter(Boolean);
      if (!name || !confirm(`「${name}」${aliases.length ? `（別名: ${aliases.join("・")}）` : ""}をブランドマスタに足しますか？\n商品が画面に出るのは次の加工（python -m collection process）のあとです。`)) return;
      addBtn.disabled = notBtn.disabled = true;
      try {
        const r = await sendJSON("POST", "/api/debug/brands", { name, aliases });
        showToast(`${r.name} をマスタに足しました。次の加工で商品が出ます`);
        done(tr, "マスタに足した");
      } catch (e) { addBtn.disabled = notBtn.disabled = false; showToast(e.message); }
    });
    notBtn.addEventListener("click", async () => {
      const name = nameIn.value.trim();
      if (!name || !confirm(`「${name}」をブランドではない名前にしますか？\n候補に出なくなります（商品は今も載っていないので、画面は変わりません）。`)) return;
      addBtn.disabled = notBtn.disabled = true;
      try {
        await sendJSON("POST", "/api/debug/unwanted-brands", { name, reason: "not_brand", note: "ブランドの候補から" });
        showToast(`${name} をブランドではない名前にしました`);
        done(tr, "ブランドではない");
      } catch (e) { addBtn.disabled = notBtn.disabled = false; showToast(e.message); }
    });
    return tr;
  };
  const q = el("input", { type: "search", class: "page-search", value: params.get("q") || "", placeholder: "名前・読みで絞る" });
  const search = el("form", { class: "debug-form", onsubmit: (e) => { e.preventDefault(); location.href = link({ q: q.value.trim(), page: null }); } },
    q, el("button", { type: "submit", class: "btn btn-outline" }, "絞る"));
  const nav = () => el("p", { class: "debug-nav" }, `${num(data.total)}候補・商品 ${num(data.items_total)}点（${data.page}/${data.pages}ページ） `,
    data.page > 1 ? el("a", { href: link({ page: data.page - 1 }) }, "← 前") : null, " ",
    data.page < data.pages ? el("a", { href: link({ page: data.page + 1 }) }, "次 →") : null);
  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["デバッグ", "/debug"], ["ブランドの候補"]),
    el("header", { class: "page-header" }, el("p", { class: "eyebrow" }, "Debug"), el("h1", { class: "page-title" }, "ブランドの候補")),
    el("p", { class: "hint" }, "ブランドの欄が空で、マスタのブランドも商品名にないため載っていない商品の、商品名の先頭からブランド名らしい書き方を拾いました（同じ名前が2点以上のものだけ）。名前と別名を直してから「マスタに足す」と、次の加工で商品が出ます。ブランドでない名前（店のオリジナル名・商品の種類など）は「ブランドではない」にすると候補に出なくなります。"),
    search, nav(),
    el("div", { class: "debug-scroll" }, el("table", { class: "debug-table" },
      el("thead", {}, el("tr", {}, ...["名前・別名", "商品", "店", "書き方", "商品名の例", ""].map((t, i) => el("th", i === 1 ? { class: "num" } : {}, t)))),
      el("tbody", {}, ...data.items.map(row)))),
    nav()));
}

async function renderDebugBrands() {
  setTitle("デバッグ: ブランドと不要ブランド");
  const params = new URLSearchParams(location.search);
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "hero-skeleton" })));
  let brands, unwanted;
  try {
    [brands, unwanted] = await Promise.all([
      getJSON(`/api/debug/brands?${params}`), getJSON("/api/debug/unwanted-brands")]);
  } catch (e) { loadingFailed(e, renderDebugBrands); return; }
  const link = (changes) => {
    const p = new URLSearchParams(location.search);
    for (const [k, v] of Object.entries(changes)) { if (v === null || v === "") p.delete(k); else p.set(k, String(v)); }
    return `/debug/brands${p.toString() ? `?${p}` : ""}`;
  };
  const busy = (btn, on) => { btn.disabled = on; };
  // 不要にする前に、対象の商品を検索で確かめられるようにする（2026-12-19 ユーザー要望）。
  // ブランド名（マスタの名前・別名）と、商品名などのキーワードの両方で開ける（新しいタブ）
  const confirmBox = el("div", { class: "debug-confirm", hidden: true, role: "dialog", "aria-live": "polite" });
  const add = (name, reason, note) => {
    if (!name) return;
    const q = encodeURIComponent(name);
    const ok = el("button", { type: "button", class: "btn btn-primary" }, "不要にする");
    const cancel = el("button", { type: "button", class: "btn btn-outline" }, "やめる");
    cancel.addEventListener("click", () => { confirmBox.hidden = true; confirmBox.replaceChildren(); });
    ok.addEventListener("click", async () => {
      busy(ok, true); busy(cancel, true);
      try {
        const r = await sendJSON("POST", "/api/debug/unwanted-brands", { name, reason, note: note || null });
        showToast(`${r.name} を不要にしました（掲載中の ${num(r.removed)}点を外しました）`);
        renderDebugBrands();
      } catch (e) { busy(ok, false); busy(cancel, false); showToast(e.message); }
    });
    confirmBox.replaceChildren(
      el("p", {}, el("b", {}, `「${name}」を不要ブランドにしますか？`)),
      el("p", { class: "debug-mute" }, `理由: ${UNWANTED_REASON[reason] || reason}${note ? ` ／ メモ: ${note}` : ""}。掲載中の商品をすぐ外し、これからの収集でも保存しません（商品データは消しません）。`),
      el("p", {}, "先に対象の商品を確かめる（新しいタブ）: ",
        el("a", { href: `/search?brand=${q}&gender=all`, target: "_blank", rel: "noopener" }, "このブランドで検索"), " ／ ",
        el("a", { href: `/search?q=${q}&gender=all`, target: "_blank", rel: "noopener" }, "キーワードで検索")),
      el("div", { class: "debug-form" }, ok, cancel));
    confirmBox.hidden = false;
    confirmBox.scrollIntoView({ behavior: "smooth", block: "center" });
    ok.focus({ preventScroll: true });
  };
  const remove = async (name, btn) => {
    if (!confirm(`「${name}」の不要を解除しますか？\n商品が画面に戻るのは次の加工（python -m collection process）のあとです。`)) return;
    busy(btn, true);
    try {
      await sendJSON("DELETE", `/api/debug/unwanted-brands/${encodeURIComponent(name)}`);
      showToast(`${name} を解除しました。次の加工で商品が戻ります`);
      renderDebugBrands();
    } catch (e) { busy(btn, false); showToast(e.message); }
  };

  // 登録フォーム（マスタにない名前もそのまま登録できる）
  const nameIn = el("input", { type: "text", class: "page-search", placeholder: "ブランド名（別名でもよい）", maxlength: "100" });
  const reasonIn = el("select", {}, ...Object.entries(UNWANTED_REASON).map(([v, t]) => el("option", { value: v }, t)));
  const noteIn = el("input", { type: "text", class: "page-search", placeholder: "メモ（任意）", maxlength: "200" });
  const addBtn = el("button", { type: "submit", class: "btn btn-primary" }, "不要にする");
  const form = el("form", { class: "debug-form", onsubmit: (e) => { e.preventDefault(); add(nameIn.value.trim(), reasonIn.value, noteIn.value.trim()); } },
    nameIn, reasonIn, noteIn, addBtn);

  const on = unwanted.filter((u) => u.unwanted);
  const off = unwanted.filter((u) => !u.unwanted);
  const uRow = (u) => {
    const btn = el("button", { type: "button", class: "btn btn-outline" }, u.unwanted ? "解除" : "もう一度不要にする");
    btn.addEventListener("click", () => (u.unwanted ? remove(u.name, btn) : add(u.name, u.reason, u.note)));
    return el("tr", {},
      el("td", {}, u.name, u.aliases.length ? el("span", { class: "debug-mute" }, ` ${u.aliases.join("・")}`) : null),
      el("td", {}, u.reason === "not_brand" ? "非ブランド" : UNWANTED_REASON[u.reason] || u.reason),
      el("td", { class: "num" }, num(u.hidden)),
      el("td", {}, UNWANTED_SOURCE[u.source] || u.source),
      el("td", {}, u.note || ""),
      el("td", {}, fmtDate(u.updated_at)),
      el("td", {}, btn));
  };
  const uTable = (list) => el("div", { class: "debug-scroll" }, el("table", { class: "debug-table" },
    el("thead", {}, el("tr", {}, ...["ブランド", "理由", "非掲載の商品", "登録元", "メモ", "更新", ""].map((t) => el("th", {}, t)))),
    el("tbody", {}, ...list.map(uRow))));

  // ブランド一覧（マスタ。不要ブランドは出ない）
  const q = el("input", { type: "search", class: "page-search", value: params.get("q") || "", placeholder: "ブランド名・別名で絞る" });
  const search = el("form", { class: "debug-form", onsubmit: (e) => { e.preventDefault(); location.href = link({ q: q.value.trim(), page: null }); } },
    q, el("button", { type: "submit", class: "btn btn-outline" }, "絞る"));
  const nav = () => el("p", { class: "debug-nav" }, `${num(brands.total)}ブランド（${brands.page}/${brands.pages}ページ） `,
    brands.page > 1 ? el("a", { href: link({ page: brands.page - 1 }) }, "← 前") : null, " ",
    brands.page < brands.pages ? el("a", { href: link({ page: brands.page + 1 }) }, "次 →") : null);
  const bRow = (b) => {
    const btn = el("button", { type: "button", class: "btn btn-outline" }, "不要にする");
    btn.addEventListener("click", () => add(b.name, "unneeded", null));
    return el("tr", {},
      el("td", {}, el("a", { href: `/brands/${encodeURIComponent(brandSlug(b.name))}` }, b.name),
        b.auto ? el("span", { class: "debug-mute" }, " 自動追加") : null),
      el("td", { class: "num" }, num(b.shown)),
      el("td", { class: "num" }, num(b.published)),
      el("td", { class: "num" }, num(b.shops)),
      el("td", {}, btn));
  };

  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["デバッグ", "/debug"], ["ブランドと不要ブランド"]),
    el("header", { class: "page-header" }, el("p", { class: "eyebrow" }, "Debug"), el("h1", { class: "page-title" }, "ブランドと不要ブランド")),
    el("p", { class: "hint" }, "不要ブランドにすると、掲載中の商品をすぐ外し（商品データは消さない）、これからの収集で保存しません（Yahoo!・Shopify は保存しない、カラーミーは保存済みの商品を取り直さない）。解除した商品が画面に戻るのは次の加工のあとです。"),
    el("h2", { class: "debug-h" }, "不要ブランドに登録"),
    form,
    confirmBox,
    el("h2", { class: "debug-h" }, `不要ブランド ${num(on.length)}件`),
    on.length ? uTable(on) : el("p", { class: "hint" }, "登録はありません。"),
    off.length ? el("details", { class: "debug-section" }, el("summary", { class: "debug-h" }, `解除したもの ${num(off.length)}件`), uTable(off)) : null,
    el("h2", { class: "debug-h" }, "ブランド一覧（画面に出る商品の多い順）"),
    search, nav(),
    el("div", { class: "debug-scroll" }, el("table", { class: "debug-table" },
      el("thead", {}, el("tr", {}, el("th", {}, "ブランド"), el("th", { class: "num" }, "画面に出る"), el("th", { class: "num" }, "掲載"), el("th", { class: "num" }, "店"), el("th", {}, ""))),
      el("tbody", {}, ...brands.items.map(bRow)))),
    nav()));
}

async function renderDebugShops() {
  setTitle("デバッグ: ショップ一覧");
  const params = new URLSearchParams(location.search);
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "hero-skeleton" })));
  let shops;
  try { shops = await getJSON("/api/debug/shops"); } catch (e) { loadingFailed(e, renderDebugShops); return; }
  const cols = [["取得", "raw"], ["在庫あり", "in_stock"], ["掲載", "published"], ["画面に出る", "shown"],
    ["ブランド外", "not_master_brand"], ["雑貨", "non_wear"], ["その他の非掲載", "other_unpublished"], ["未加工", "unprocessed"]];
  const href = (s) => `/debug/shops/${encodeURIComponent(s.source)}/${encodeURIComponent(s.shop_id)}`;
  const q = el("input", { type: "search", class: "page-search", value: params.get("q") || "", placeholder: "ショップID・名前で絞る" });
  const hideEmpty = el("input", { type: "checkbox", checked: params.get("empty") !== "1" });
  const body = el("div", {});
  const draw = () => {
    const word = q.value.trim().toLowerCase();
    const hit = (s) => (!word || `${s.shop_id} ${s.name} ${s.configured_name || ""}`.toLowerCase().includes(word))
      && (!hideEmpty.checked || s.shown > 0 || s.group !== "yahoo_other");
    const sections = SHOP_GROUPS.map(([key, title]) => {
      const list = shops.filter((s) => s.group === key && hit(s));
      if (!list.length) return null;
      const sum = (k) => list.reduce((a, s) => a + (s[k] || 0), 0);
      const row = (s) => el("tr", { class: s.enabled === false ? "is-off" : null },
        el("td", {}, el("a", { href: href(s) }, s.shop_id),
          el("span", { class: "debug-mute" }, ` ${s.configured_name || s.name || ""}`),
          s.enabled === false ? el("span", { class: "debug-ng" }, " 停止中") : null,
          s.raw === 0 ? el("span", { class: "debug-ng" }, " 未取得") : null),
        ...cols.map(([, k]) => el("td", { class: "num" }, num(s[k]))),
        el("td", { class: "num" }, s.checked_pages === null || s.checked_pages === undefined ? "" : num(s.checked_pages)),
        el("td", {}, s.fetched_at ? fmtDate(s.fetched_at) : "—"),
        el("td", {}, s.url && isHttps(s.url) ? el("a", { href: s.url, target: "_blank", rel: "noopener noreferrer" }, "店") : null));
      return el("details", { class: "debug-section", open: true },
        el("summary", { class: "debug-h" }, `${title}  ${list.length}店（画面に出る ${num(sum("shown"))}件）`),
        el("div", { class: "debug-scroll" }, el("table", { class: "debug-table" },
          el("thead", {}, el("tr", {}, el("th", {}, "ショップ"), ...cols.map(([t]) => el("th", { class: "num" }, t)),
            el("th", { class: "num" }, "見たページ"), el("th", {}, "最終取得"), el("th", {}, ""))),
          el("tbody", {}, ...list.map(row)),
          el("tfoot", {}, el("tr", {}, el("th", {}, "合計"), ...cols.map(([, k]) => el("th", { class: "num" }, num(sum(k)))), el("th", {}), el("th", {}), el("th", {}))))));
    });
    body.replaceChildren(...sections.filter(Boolean));
    const u = new URL(location.href);
    if (word) u.searchParams.set("q", q.value.trim()); else u.searchParams.delete("q");
    if (hideEmpty.checked) u.searchParams.delete("empty"); else u.searchParams.set("empty", "1");
    history.replaceState(history.state, "", u);
  };
  q.addEventListener("input", debounce(draw, 150));
  hideEmpty.addEventListener("change", draw);
  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["デバッグ", "/debug"], ["ショップ一覧"]),
    el("header", { class: "page-header" }, el("p", { class: "eyebrow" }, "Debug"), el("h1", { class: "page-title" }, "ショップ一覧")),
    el("p", { class: "hint" }, "「画面に出る」= 掲載かつ在庫あり（売り切れ・在庫不明は検索に出さない）。「ブランド外」= ブランドが読めない・マスタにない。「見たページ」= カラーミーで見た商品ページの数。"),
    el("div", { class: "debug-form" }, q, el("label", { class: "debug-check" }, hideEmpty, " Yahoo! のそのほかは画面に出る商品がある店だけ")),
    body));
  draw();
}

async function renderDebugShop(source, shopId) {
  setTitle(`デバッグ: ${shopId}`);
  const params = new URLSearchParams(location.search);
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "hero-skeleton" })));
  let d;
  try { d = await getJSON(`/api/debug/shops/${encodeURIComponent(source)}/${encodeURIComponent(shopId)}?${params}`); }
  catch (e) { loadingFailed(e, () => renderDebugShop(source, shopId)); return; }
  const link = (changes) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) { if (v === null || v === "" || v === "all") p.delete(k); else p.set(k, v); }
    if (!("page" in changes)) p.delete("page");
    const qs = p.toString();
    return `${location.pathname}${qs ? `?${qs}` : ""}`;
  };
  const chips = (key, items) => el("ul", { class: "chip-list" },
    el("li", {}, el("a", { class: `chip ${params.get(key) ? "" : "is-active"}`, href: link({ [key]: null }) }, "すべて")),
    ...items.map(([v, label]) => el("li", {}, el("a", { class: `chip ${params.get(key) === v ? "is-active" : ""}`, href: link({ [key]: v }) }, label))));
  const cur = params.get("status") || "all";
  const status = el("ul", { class: "chip-list" }, ...Object.entries(DEBUG_STATUS).map(([k, v]) =>
    el("li", {}, el("a", { class: `chip ${cur === k ? "is-active" : ""}`, href: link({ status: k }) }, v))));
  const q = el("input", { type: "search", class: "page-search", name: "q", value: params.get("q") || "", placeholder: "商品名・ブランドで絞る" });
  const stock = el("select", { name: "stock" }, ...Object.entries(DEBUG_STOCK).map(([k, v]) =>
    el("option", { value: k, selected: (params.get("stock") || "all") === k }, v)));
  const form = el("form", { class: "debug-form", onsubmit: (e) => { e.preventDefault(); location.href = link({ q: q.value.trim(), stock: stock.value }); } },
    q, stock, el("button", { class: "btn btn-outline", type: "submit" }, "絞る"));
  const nav = () => el("p", { class: "debug-nav" }, `${num(d.total)}件（${d.page}/${d.pages}ページ） `,
    d.page > 1 ? el("a", { href: link({ page: d.page - 1 }) }, "← 前") : null, " ",
    d.page < d.pages ? el("a", { href: link({ page: d.page + 1 }) }, "次 →") : null);
  const stockText = (v) => (v === true ? "在庫あり" : v === false ? el("span", { class: "debug-ng" }, "売り切れ") : el("span", { class: "debug-mute" }, "不明"));
  const pubText = (it) => (it.publish === null ? el("span", { class: "debug-mute" }, "未加工")
    : it.publish ? el("span", { class: "debug-ok" }, "掲載") : el("span", { class: "debug-ng" }, `非掲載: ${it.publish_reason || "?"}`));
  const two = (a, b) => [a || "", el("br"), el("span", { class: "debug-mute" }, b || "")];
  const rows = d.items.map((it) => el("tr", {},
    el("td", {}, it.image_url && isHttps(it.image_url) ? el("img", { class: "debug-thumb", src: it.image_url, loading: "lazy", alt: "" }) : null),
    el("td", {}, ...two(it.name, it.product_id)),
    el("td", {}, ...two(it.master_brand, it.brand_name)),
    el("td", {}, ...two(it.category, it.matched_by)),
    el("td", {}, it.shop_category || ""),
    el("td", { class: "num" }, typeof it.price === "number" ? yen(it.price) : ""),
    el("td", {}, stockText(it.in_stock)),
    el("td", {}, pubText(it)),
    el("td", {}, it.publish ? el("a", { href: `/products/${encodeURIComponent(source)}/${encodeURIComponent(it.product_id)}` }, "画面") : null, " ",
      it.url && isHttps(it.url) ? el("a", { href: it.url, target: "_blank", rel: "noopener noreferrer" }, "店") : null)));
  const head = ["", "商品名 / ID", "マスタのブランド / 取得元のブランド", "独自カテゴリ / 判定", "店のカテゴリ", "価格", "在庫", "掲載", ""];
  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["デバッグ", "/debug"], ["ショップ一覧", "/debug/shops"], [`${source} / ${shopId}`]),
    el("header", { class: "page-header" }, el("p", { class: "eyebrow" }, "Debug"), el("h1", { class: "page-title" }, shopId)),
    status,
    d.reasons.length ? chips("reason", d.reasons.map((r) => [r.value, `${r.value} ${num(r.count)}`])) : null,
    d.categories.length ? chips("category", d.categories.map((c) => [c.value, `${c.value} ${num(c.count)}`])) : null,
    form, nav(),
    el("div", { class: "debug-scroll" }, el("table", { class: "debug-table" },
      el("thead", {}, el("tr", {}, ...head.map((h, i) => el("th", { class: i === 5 ? "num" : null }, h)))),
      el("tbody", {}, ...rows))),
    nav()));
}

// ---------------------------------------------------------------- 商品詳細
function formatMaterial(m) {
  const name = MATERIALS[m.material] || m.material;
  const pct = m.percent !== null && m.percent !== undefined ? ` ${m.percent}%` : "";
  return `${m.part ? `${m.part}: ` : ""}${name}${pct}`;
}

function measureTable(p, highlight) {
  const rows = p.measurements || [];
  if (!rows.length) return el("p", { class: "hint" }, "サイズ別の実寸は商品ページから読み取れませんでした。");
  const cols = TABLE_COLUMNS.filter(([k]) => rows.some((m) => typeof m[k] === "number"));
  const body = el("tbody");
  for (const m of rows) {
    const hit = highlight.includes(m.size);
    body.append(el("tr", { class: hit ? "is-match" : null },
      el("th", { scope: "row" }, m.size, hit ? el("span", { class: "visually-hidden" }, "（条件に一致）") : null),
      ...cols.map(([k]) => el("td", {}, typeof m[k] === "number" ? String(m[k]) : "—"))));
  }
  const labels = Object.fromEntries(TABLE_COLUMNS);
  const notes = [...new Set(rows.flatMap((m) => m.notes || []))].map((n) => {
    const [key, kind = ""] = n.split(":");
    const label = labels[key] || key;
    if (kind.startsWith("range")) return `${label}は伸縮範囲（${kind.replace("range ", "")}）の下限値`;
    if (kind === "circumference") return `${label}は一周の長さ（平置きの幅ではありません）`;
    if (kind === "from_circumference") return `${label}は一周の長さを2で割った値`;
    if (kind === "back") return `${label}は後ろ丈`;
    if (kind === "maybe_flat") return `${label}は平置きの幅の可能性があります`;
    if (kind.startsWith("dropped")) return `${label}の一部の値は不自然なため除きました`;
    return n;
  });
  return el("div", {},
    el("div", { class: "table-scroll" }, el("table", { class: "measure-table" },
      el("caption", {}, "サイズ別実寸（cm）"),
      el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "サイズ"), ...cols.map(([, l]) => el("th", { scope: "col" }, l)))), body)),
    notes.length ? el("p", { class: "hint" }, `※ ${notes.join(" / ")}`) : null,
    highlight.length ? el("p", { class: "hint" }, "色の付いた行は、検索した実寸の条件に合ったサイズです。") : null);
}

// 色×サイズの在庫表（取得元のサイズ別在庫があるときだけ。在庫あり=● / なし=— / 不明=?）
function stockTable(p) {
  const rows = p.variants || [];
  if (p.variants_status !== "found" || !rows.length) return null;
  const colors = [...new Set(rows.map((v) => v.color || ""))];
  const sizes = [...new Set(rows.map((v) => (v.size ? variantSizeLabel(v) : "")))];
  const cell = new Map(rows.map((v) => [`${v.color || ""}\u0000${v.size ? variantSizeLabel(v) : ""}`, v.in_stock]));
  const mark = (st) => (st === true ? ["●", "在庫あり"] : st === false ? ["—", "在庫なし"] : st === null ? ["?", "不明"] : ["", "取扱なし"]);
  const body = el("tbody", {}, ...colors.map((c) => el("tr", {},
    el("th", { scope: "row" }, c || (colors.length === 1 ? "在庫" : "—")),
    ...sizes.map((z) => {
      const [m, label] = mark(cell.get(`${c}\u0000${z}`));
      return el("td", { class: m === "●" ? "is-stock" : null, title: label }, el("span", { "aria-hidden": "true" }, m), el("span", { class: "visually-hidden" }, label));
    }))));
  const asOf = p.variants_as_of ? `${monthDay(p.variants_as_of)}時点` : "取得時点";
  return el("div", {},
    el("div", { class: "table-scroll" }, el("table", { class: "measure-table stock-table" },
      el("caption", {}, "色×サイズの在庫（●=在庫あり／—=在庫なし）"),
      el("thead", {}, el("tr", {}, el("th", { scope: "col" }, colors.some(Boolean) ? "カラー" : "サイズ"), ...sizes.map((z) => el("th", { scope: "col" }, z || "—")))), body)),
    el("p", { class: "hint" }, `${asOf}の在庫です（ショップの在庫は変わります）。購入前にショップのページでご確認ください。`));
}

// パンツのシルエット。実寸（真ん中のサイズの裾幅）で決めたものと、推定（商品名・わたり幅）を分けて出す
const SILHOUETTE_NAMES = { wide: "ワイド", straight: "ストレート", slim: "スリム", tapered: "テーパード" };
const SILHOUETTE_SOURCES = { measured: "実寸（真ん中のサイズの裾幅）から", name: "推定・商品名から", thigh: "推定・わたり幅から" };
function silhouetteText(s) {
  if (!s) return null;
  return `${SILHOUETTE_NAMES[s.value] || s.value}（${SILHOUETTE_SOURCES[s.source] || (s.estimated ? "推定" : "実寸から")}）`;
}

// 商品ページの「ブランド非表示」。非表示にしたら一覧へ戻れるように案内する
function productHideBrand(name) {
  const btn = hideBrandButton(name, async () => {
    if (hiddenBrands.has(name)) {
      await hiddenBrands.unhide(name);
      showToast(`${name} を表示に戻しました`);
    } else {
      try { await hiddenBrands.hide(name); } catch (e) { showToast(e.message); return; }
      showToast(`${name} を非表示にしました（検索・一覧に出しません）`, { label: "元に戻す", run: () => { hiddenBrands.unhide(name); sync(); } });
    }
    sync();
  }, "hide-brand-btn product-hide-btn");
  const label = btn.querySelector(".hide-label");
  const sync = () => {
    const on = hiddenBrands.has(name);
    label.textContent = on ? "非表示中（戻す）" : "このブランドを非表示";
    btn.setAttribute("aria-pressed", String(on));
    btn.setAttribute("aria-label", on ? `${name} を表示に戻す` : `${name} をブランド非表示にする`);
  };
  sync();
  return btn;
}

async function renderProduct(source, id) {
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "hero-skeleton" })));
  let data;
  try { data = await getJSON(`/api/products/${encodeURIComponent(source)}/${encodeURIComponent(id)}`); } catch (e) {
    if (e.status === 404) notFound("商品", ["検索へ", "/search"]); else loadingFailed(e, () => renderProduct(source, id));
    return;
  }
  const p = data.product;
  const name = brandName(p);
  // 商品名にブランド名が入っていれば、タブの名前に重ねて付けない
  const title = decodeEntities(p.product_name) || "商品";
  setTitle(name && !norm(title).includes(norm(name)) ? `${name} ${title}` : title);
  const highlight = (new URLSearchParams(location.search).get("fit") || "").split(",").filter(Boolean);
  const s = activeSale(p);
  const stock = p.availability?.item_in_stock;
  const favBtn = el("button", { type: "button", class: "btn btn-outline" });
  const syncFav = () => {
    const on = fav.hasItem(productKey(p));
    favBtn.setAttribute("aria-pressed", String(on));
    favBtn.replaceChildren(icon("heart"), on ? "お気に入り済み" : "お気に入りに追加");
  };
  syncFav();
  favBtn.addEventListener("click", () => { fav.toggleItem(productKey(p)); syncFav(); });

  const attrs = el("dl", { class: "attrs" });
  const addAttr = (label, value, missing = "不明") => attrs.append(el("dt", {}, label), el("dd", {}, value || el("span", { class: "muted" }, missing)));
  addAttr("型番", p.model_number);
  addAttr("カテゴリ", p.own_category ? p.own_category.path.join(" › ") : null);
  if ((p.own_category_ids || []).includes("pants") && !(p.own_category_ids || []).some((c) => c === "shorts" || c === "skirt")) {
    addAttr("シルエット", silhouetteText(p.silhouette), "判定できませんでした");
  }
  // 説明文に同じ混率が2回書かれていると同じ行が重なるので、同じ表記は1回だけ出す
  const mats = [...new Set((p.materials || []).map(formatMaterial))].join("、");
  addAttr("素材・混率", mats, "商品ページから読み取れませんでした");
  // 特徴（綿100・TC など素材の組み合わせ）。素材とは別に（2026-12-11 ユーザー決定）
  // 生地の名前（GORE-TEX など）は商品名・説明文に書いてあったものだけ
  const feats = [p.material_label && p.material_label.label, ...(p.fabric_features || []).map((f) => f && f.label)].filter(Boolean);
  if (feats.length) addAttr("特徴", feats.join("、"));
  addAttr("生地", (p.fabric_structure || []).map((x) => FABRICS[x.name] || x.name).join("、"), "商品ページから読み取れませんでした");
  addAttr("カラー", [...new Set(p.colors || [])].join("、"));
  // 生産国は商品名・説明文に記載があったときだけ（ブランドの国などから推測しない）
  addAttr("生産国", p.origin ? p.origin.label : null, "商品ページから読み取れませんでした");
  const sizesInStock = p.variants_status === "found" ? (p.stock_sizes || []) : [];
  addAttr("在庫", stock === true
    ? (sizesInStock.length ? `在庫あり（${sizesInStock.join("・")}）` : "在庫あり（商品全体）")
    : stock === false ? "在庫なし" : "不明");
  addAttr("JAN", p.jan_code);

  const evidences = [
    ...(p.materials || []).map((m) => ["素材", m.evidence]),
    ...(p.fabric_structure || []).map((x) => ["生地", x.evidence]),
    ...(p.origin ? [["生産国", p.origin.evidence]] : []),
    ...(p.measurements || []).filter((m) => m.evidence).map((m) => [`実寸 ${m.size}`, m.evidence]),
  ];
  const fieldName = { api_field: "API項目", name: "商品名", headline: "キャッチコピー", description: "商品説明" };

  // 在庫ありの出品を先に（同じなら安い順）。最安・価格の幅は買える（在庫ありの）出品だけで出す
  const buyable = (o) => o.product.availability?.item_in_stock === true;
  const offers = data.offers.length > 1
    ? [...data.offers].sort((a, b) => Number(buyable(b)) - Number(buyable(a))
      || (a.product.price ?? Infinity) - (b.product.price ?? Infinity))
    : [];
  const offerPrices = offers.filter(buyable).map((o) => o.product.price).filter((v) => typeof v === "number");
  const cheapest = offerPrices.length ? Math.min(...offerPrices) : null;
  const priceRange = offerPrices.length && Math.min(...offerPrices) !== Math.max(...offerPrices)
    ? `${yen(Math.min(...offerPrices))}〜${yen(Math.max(...offerPrices))}` : null;
  const shopLink = p.product_url && isHttps(p.product_url)
    ? el("a", { class: "btn btn-primary btn-wide", href: p.product_url, target: "_blank", rel: "noopener noreferrer" }, ["colorme", "shopify"].includes(p.source) ? "ショップのサイトで見る" : `${platformOf(p.source)}で見る`, icon("external")) : null;
  // 検索一覧から来たときは、その一覧（条件・読み込み件数・スクロール位置）へ「戻る」で戻す
  let came = null;
  try { came = JSON.parse(sessionStorage.getItem("fs:came-from")); } catch { /* なし */ }
  const fromList = came && came.to === location.pathname && /^\/search(\?|$)/.test(came.from);
  const back = el("a", { class: "back-link", href: fromList ? came.from : "/search" }, icon("back"), fromList ? "検索結果に戻る" : "検索へ");
  back.addEventListener("click", (e) => {
    if (fromList && history.length > 1) { e.preventDefault(); history.back(); }
  });

  const related = el("section", { class: "page-section" });
  const stockBox = stockTable(p);
  // 在庫のカラーパレット（同じ商品の在庫ありの出品を合わせた色）。色を押すと出品の表をその色に絞る
  const offerColors = data.offer_colors || {};
  const offerBody = el("tbody", {});
  const pickNote = el("p", { class: "hint palette-note", "aria-live": "polite" });
  const pickColor = (id) => {
    let shown = 0;
    for (const tr of offerBody.rows) {
      const hit = !id || (tr.dataset.colors || "").split(" ").includes(id);
      tr.hidden = !hit;
      if (hit) shown += 1;
    }
    const c = (data.palette || []).find((x) => x.id === id);
    pickNote.textContent = c ? `${c.label}の出品 ${shown}件を表示中（もう一度押すと解除）` : "";
  };
  const palette = paletteNode(data.palette, { onPick: offers.length ? pickColor : null, label: "在庫のある色" });
  root.replaceChildren(el("div", { class: "page-wrap" },
    el("div", { class: "product-nav" }, back,
      breadcrumb(["ホーム", "/"], ...(p.master_brand ? [[p.master_brand, `/brands/${encodeURIComponent(brandSlug(p.master_brand))}`]] : []), ["商品"])),
    el("article", { class: "product" },
      el("div", { class: "product-media" }, productImage(p.image_url, decodeEntities(p.product_name), { eager: true })),
      el("div", { class: "product-info" },
        el("p", { class: "product-brand" }, p.master_brand ? el("a", { href: `/brands/${encodeURIComponent(brandSlug(p.master_brand))}` }, p.master_brand) : (name || "ブランド不明"),
          p.master_brand ? productHideBrand(p.master_brand) : null),
        el("h1", { class: "product-name" }, decodeEntities(p.product_name) || "（商品名なし）"),
        el("p", { class: "product-price" }, priceNodes(p, { basis: true })),
        priceRange ? el("p", { class: "hint" }, `色・出品によって ${priceRange}（下の「取扱ショップと価格」）`) : null,
        s && s.period_end ? el("p", { class: "hint" }, `セール期間: ${new Date(s.period_end).toLocaleDateString("ja-JP")} まで`) : null,
        s && s.kind === "label_only" ? el("p", { class: "hint" }, "商品名に SALE 等の表記がありますが、値引き前の価格は分かりません。") : null,
        el("p", { class: "product-shop" }, `${(p.shop && p.shop.name) || "ショップ不明"}（${platformOf(p.source)}）`),
        palette ? el("div", { class: "product-palette" },
          el("p", { class: "product-palette-label" }, (data.palette || []).some((c) => c.in_stock)
            ? (offers.length ? "在庫のある色（押すと出品を絞り込み）" : "在庫のある色")
            : (offers.length ? "カラー（押すと出品を絞り込み）" : "カラー")),
          palette, pickNote,
          (data.palette || []).some((c) => !c.in_stock)
            ? el("p", { class: "hint" }, "枠線だけの色は、色ごとの在庫が分からない出品の色です。") : null) : null,
        el("div", { class: "product-actions" }, shopLink, favBtn),
        el("div", { class: "caution" },
          p.variants_status === "found"
            ? el("p", {}, `サイズ・色ごとの在庫は ${p.variants_as_of ? fmtDate(p.variants_as_of) : "取得"} 時点のものです（ショップの在庫は変わります）。`)
            : el("p", {}, "サイズ別の在庫は取得できません。表示の在庫は商品全体のもので、すべてのサイズを購入できるとは限りません。"),
          el("p", {}, `価格・在庫は ${fmtDate(data.fetched_at)} 取得時点の情報です。送料は取得していません。`)),
        el("h2", { class: "product-h" }, "商品情報"), attrs,
        stockBox ? el("h2", { class: "product-h" }, "在庫（色×サイズ）") : null,
        stockBox,
        // 服以外（バッグ・靴・帽子・小物）は実寸を扱わない（measurements_status = not_applicable）
        p.measurements_status === "not_applicable" ? null : el("h2", { class: "product-h" }, "サイズ別実寸"),
        p.measurements_status === "not_applicable" ? null : measureTable(p, highlight),
        el("p", { class: "hint" }, p.measurements_status === "not_applicable"
          ? "素材・生地は商品説明文からの自動抽出です。購入前に商品ページでご確認ください。"
          : "素材・生地・実寸は商品説明文からの自動抽出です。購入前に商品ページでご確認ください。"),
        evidences.length ? el("details", { class: "evidence" }, el("summary", {}, `抽出の根拠（${evidences.length}件）`),
          el("ul", {}, ...evidences.map(([what, e]) => el("li", {}, el("b", {}, what), ` ${fieldName[e.source_field] || e.source_field}: …${e.snippet}…`)))) : null)),
    offers.length ? el("section", { class: "page-section" },
      sectionHead("Compare", `取扱ショップと価格（${offers.length}件）`),
      el("div", { class: "table-scroll" }, el("table", { class: "offer-table" },
        el("caption", {}, "同じ商品の出品（在庫ありを先に、安い順）"),
        el("thead", {}, el("tr", {}, ...["ショップ", "販売元", "価格", "在庫", "カラー", "在庫サイズ", "取得", ""].map((h) => el("th", { scope: "col" }, h)))),
        (offerBody.append(...offers.map((o) => {
          const op = o.product;
          const st = op.availability?.item_in_stock;
          return el("tr", { class: productKey(op) === productKey(p) ? "is-current" : null, "data-colors": (offerColors[productKey(op)] || []).join(" ") },
            el("th", { scope: "row" }, el("a", { href: productHref(op) }, (op.shop && op.shop.name) || "ショップ不明"),
              op.condition === "used" ? el("span", { class: "flag" }, "中古") : null,
              buyable(o) && op.price === cheapest ? el("span", { class: "flag flag-best" }, "最安") : null),
            el("td", {}, platformOf(op.source)), el("td", {}, priceNodes(op)),
            el("td", {}, st === true ? "あり" : st === false ? "なし" : "不明"),
            el("td", {}, (op.colors || []).slice(0, 3).join("・") || "—"),
            el("td", {}, op.variants_status === "found" && (op.stock_sizes || []).length ? op.stock_sizes.join("・") : "—"),
            el("td", {}, fmtDate(o.fetched_at)),
            el("td", {}, op.product_url && isHttps(op.product_url) ? el("a", { href: op.product_url, target: "_blank", rel: "noopener noreferrer", "aria-label": `${(op.shop && op.shop.name) || "ショップ"}の商品ページ` }, icon("external")) : null));
        })), offerBody))),
      el("p", { class: "hint" }, "型番・JANコード・商品名（色違い）などから同じ商品と判定したものです。色によって価格が違うことがあります。カラーやサイズ展開がショップで異なる場合があります。価格・在庫は各取得時点のもので、送料は含みません。")) : null,
    p.master_brand ? related : null));
  if (p.master_brand) {
    related.append(sectionHead("More from", `${p.master_brand} のほかの商品`, { href: `/brands/${encodeURIComponent(brandSlug(p.master_brand))}`, text: "ブランドページへ" }));
    if (hiddenBrands.has(p.master_brand)) related.append(el("p", { class: "hint" }, "このブランドは非表示中のため、ほかの商品は表示しません。"));
    else {
      // 表示中の商品（同じ商品のほかの出品も）は出さない
      const exclude = new Set([productKey(p), ...data.offers.map((o) => productKey(o.product))]);
      productSection(related, `brand=${encodeURIComponent(p.master_brand)}&gender=all&in_stock=true&condition=new&grouped=true&results=${6 + Math.min(exclude.size, 6)}`, { rail: true, exclude, limit: 6, empty: "このブランドのほかの商品はまだありません。" });
    }
  }
}

// ---------------------------------------------------------------- セール
async function renderSale() {
  setTitle("セール");
  root.replaceChildren(el("div", { class: "page-wrap" }, el("div", { class: "grid" }, ...skeletonCards(6))));
  const params = new URLSearchParams(location.search);
  const st = {
    kind: params.get("kind") || "price", min: params.get("min") || "", brand: params.get("brand") || "",
    category: params.get("category") || "", sort: params.get("sort") || "-discount", gender: params.get("gender") ?? "men",
  };
  let brands = [], cats = [];
  try { [brands, cats] = await Promise.all([getJSON("/api/brands"), getJSON("/api/categories")]); } catch { /* 選択肢なしでも表示はできる */ }
  const kinds = [["price", "値引きあり"], ["sale", "通常価格から値引き"], ["below_list", "定価より安い"], ["label_only", "SALE表記のみ"]];
  const kindBar = el("div", { class: "segmented", role: "group", "aria-label": "セールの種類" });
  const select = (label, options, value, onChange) => {
    const s = el("select", { "aria-label": label }, ...options.map(([v, t]) => el("option", { value: v }, t)));
    s.value = value;
    s.addEventListener("change", () => onChange(s.value));
    return el("label", { class: "field" }, el("span", {}, label), s);
  };
  const catOptions = [["", "すべて"]];
  for (const g of cats) { catOptions.push([g.id, g.name]); for (const c of g.children) catOptions.push([c.id, `　${c.name}`]); }
  const brandOptions = [["", "すべて"], ...brands.filter((b) => b.sale_count).sort((a, b) => a.name.localeCompare(b.name)).map((b) => [b.name, `${b.name}（${b.sale_count}）`])];
  if (st.brand && !brandOptions.some(([v]) => v === st.brand)) brandOptions.push([st.brand, st.brand]);
  const list = productList({
    basis: true, more: true, empty: "条件に合うセール商品はありません",
    onCount: (n) => { count.textContent = n === null ? "" : `${n.toLocaleString()}件`; },
  });
  const results = list.el;
  const count = el("p", { class: "results-count", "aria-live": "polite" });
  const minField = select("割引率", [["", "指定なし"], ["10", "10%以上"], ["20", "20%以上"], ["30", "30%以上"], ["40", "40%以上"], ["50", "50%以上"]], st.min, (v) => { st.min = v; reload(); });

  // スマホでは選択肢を畳んで、選んでいる条件だけを1行で見せる（商品を先に見せる）
  const narrow = window.matchMedia("(max-width: 599px)").matches;
  const selectsSummary = el("span", { class: "sale-more-summary" });
  const pickedText = () => {
    const parts = [];
    if (st.min && st.kind !== "label_only") parts.push(`${st.min}%以上`);
    if (st.brand) parts.push(st.brand);
    if (st.category) parts.push(cats.flatMap((g) => [g, ...g.children]).find((c) => c.id === st.category)?.name || st.category);
    parts.push({ men: "メンズ", women: "レディース" }[st.gender] || "性別すべて");
    parts.push({ "-discount": "割引率順", "+price": "安い順", "-price": "高い順", new: "新着順" }[st.sort] || "");
    return parts.filter(Boolean).join("・");
  };
  const reload = () => {
    selectsSummary.textContent = pickedText();
    kindBar.replaceChildren(...kinds.map(([v, t]) => el("button", { type: "button", "aria-pressed": String(st.kind === v), onclick: () => { st.kind = v; reload(); } }, t)));
    minField.hidden = st.kind === "label_only";  // SALE表記だけの商品には割引率がない
    const url = new URLSearchParams();
    for (const [k, v] of Object.entries(st)) if (v && !(k === "min" && st.kind === "label_only") && !(k === "kind" && v === "price") && !(k === "sort" && v === "-discount") && !(k === "gender" && v === "men")) url.set(k, v);
    if (st.gender === "") url.set("gender", "all");
    history.replaceState({}, "", url.toString() ? `/sale?${url}` : "/sale");
    const api = new URLSearchParams({ grouped: "true", in_stock: "true", condition: "new", results: "24", sort: st.sort });
    if (st.kind === "price") api.set("sale", "price"); else api.set("sale_kind", st.kind);
    if (st.min && st.kind !== "label_only") api.set("min_discount", st.min);
    if (st.brand) api.set("brand", st.brand);
    if (st.category) api.set("category", st.category);
    if (st.gender && st.gender !== "all") api.set("gender", st.gender);
    count.textContent = "読み込み中…";
    list.load(api.toString());
  };

  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["ホーム", "/"], ["セール"]),
    el("header", { class: "page-header sale-header" }, el("p", { class: "eyebrow" }, "Sale"), el("h1", { class: "page-title" }, "セール"),
      el("p", { class: "page-lead" }, "在庫ありの新品だけを表示しています（中古品は含みません）。"),
      el("details", { class: "sale-legend-box" }, el("summary", {}, "値引きの根拠について"), el("dl", { class: "sale-legend" },
        el("dt", {}, SALE_BASIS.sale), el("dd", {}, "ショップが設定したセール価格が、通常価格より安いもの（期間つきのことが多い）"),
        el("dt", {}, SALE_BASIS.below_list), el("dd", {}, "価格が定価（メーカー希望小売価格）より安いもの"),
        el("dt", {}, SALE_BASIS.label_only), el("dd", {}, "商品名に SALE 等の表記があるが、値引き前の価格が分からないもの")))),
    el("div", { class: "sale-filters" }, kindBar, (() => {
      const selects = el("div", { class: "sale-selects" },
        minField,
        select("ブランド", brandOptions, st.brand, (v) => { st.brand = v; reload(); }),
        select("カテゴリ", catOptions, st.category, (v) => { st.category = v; reload(); }),
        select("性別", [["men", "メンズ"], ["women", "レディース"], ["", "すべて"]], st.gender === "all" ? "" : st.gender, (v) => { st.gender = v; reload(); }),
        select("並び順", [["-discount", "割引率が高い順"], ["+price", "価格が安い順"], ["-price", "価格が高い順"], ["new", "新着順"]], st.sort, (v) => { st.sort = v; reload(); }));
      return narrow
        ? el("details", { class: "sale-more" }, el("summary", {}, el("span", { class: "sale-more-label" }, "条件"), selectsSummary), selects)
        : selects;
    })()),
    count, results));
  if (st.gender === "all") st.gender = "";
  reload();
}

// ---------------------------------------------------------------- お気に入り
async function renderFavorites() {
  setTitle("お気に入り");
  const brandsBox = el("ul", { class: "chip-list" });
  const itemsBox = el("div");
  const expired = el("p", { class: "hint", hidden: true });
  const drawBrands = () => {
    const names = fav.brands();
    brandsBox.replaceChildren(...names.map((n) => el("li", { class: "fav-brand" },
      el("a", { class: "chip", href: `/brands/${encodeURIComponent(brandSlug(n))}` }, n), favStar(n, drawBrands))));
    if (!names.length) brandsBox.append(el("li", { class: "hint" }, "ブランド一覧の ☆ で登録できます"));
  };
  drawBrands();
  // ブランド非表示（このブラウザに保存。解除するとすぐ検索・一覧に戻る）
  const hiddenBox = el("ul", { class: "chip-list" });
  const drawHidden = async () => {
    let list;
    try { list = await hiddenBrands.list(); } catch (e) { hiddenBox.replaceChildren(el("li", { class: "hint" }, e.message)); return; }
    hiddenBox.replaceChildren(...list.map((h) => el("li", { class: "fav-brand" },
      el("span", { class: "chip" }, h.name),
      el("button", {
        type: "button", class: "link-btn", "aria-label": `${h.name} を表示に戻す`,
        onclick: async () => {
          try { await hiddenBrands.unhide(h.name); } catch (e) { showToast(`${h.name} を表示に戻せませんでした（${e.message}）`); return; }
          showToast(`${h.name} を表示に戻しました`);
          drawHidden();
        },
      }, "表示に戻す"))));
    if (!list.length) hiddenBox.append(el("li", { class: "hint" }, "商品カードやブランド一覧の「非表示」で追加できます"));
  };
  drawHidden();
  // 保存した検索条件（この端末のブラウザだけ。検索画面の「条件を保存」で追加）
  const savedBox = el("ul", { class: "saved-list" });
  const drawSaved = () => {
    const list = savedSearches.list();
    savedBox.replaceChildren(...list.map((x) => el("li", { class: "saved-item" },
      el("a", { href: x.params ? `/search?${x.params}` : "/search" }, x.name),
      el("button", {
        type: "button", class: "saved-remove", "aria-label": `「${x.name}」を削除`,
        onclick: () => {
          savedSearches.remove(x.id);
          drawSaved();
          showToast("保存した条件を削除しました", { label: "元に戻す", run: () => { savedSearches.restore(x); drawSaved(); } });
        },
      }, "×"))));
    if (!list.length) savedBox.append(el("li", { class: "hint" }, "検索画面の「条件を保存」で追加できます"));
  };
  drawSaved();
  root.replaceChildren(el("div", { class: "page-wrap" },
    breadcrumb(["ホーム", "/"], ["お気に入り"]),
    el("header", { class: "page-header" }, el("p", { class: "eyebrow" }, "Favorites"), el("h1", { class: "page-title" }, "お気に入り"),
      el("p", { class: "page-lead" }, "お気に入りはこの端末のブラウザにだけ保存されます。")),
    el("section", { class: "page-section" }, sectionHead("Searches", "保存した検索条件"), savedBox),
    el("section", { class: "page-section" }, sectionHead("Brands", "ブランド"), brandsBox),
    el("section", { class: "page-section", id: "hidden" }, sectionHead("Hidden", "ブランド非表示"),
      el("p", { class: "hint" }, "検索結果・ブランド一覧に出さないブランドです（このブラウザだけに保存）。"), hiddenBox),
    el("section", { class: "page-section" }, sectionHead("Items", "商品"), expired, itemsBox)));
  if (location.hash === "#hidden") document.getElementById("hidden")?.scrollIntoView();

  const ids = fav.items();
  if (!ids.length) { itemsBox.append(emptyState("お気に入りの商品はまだありません", "商品カードの ♡ で登録できます。", el("a", { class: "btn btn-outline", href: "/search" }, "商品を探す"))); return; }
  const g = el("div", { class: "grid" }, ...skeletonCards(4));
  itemsBox.append(g);
  try {
    const items = [];
    for (let i = 0; i < ids.length; i += 100) items.push(...await getJSON(`/api/products?ids=${ids.slice(i, i + 100).map(encodeURIComponent).join(",")}`));
    const found = new Set(items.map((x) => productKey(x.product)));
    const missing = ids.filter((x) => !found.has(x));
    g.replaceChildren(...items.map((x) => productCard(x.product)));
    if (!items.length) g.replaceWith(emptyState("表示できる商品がありません", ""));
    if (missing.length) {
      expired.hidden = false;
      expired.replaceChildren(`${missing.length}件は商品データが見つからないため表示できません。`,
        el("button", { type: "button", class: "link-btn", onclick: () => { store.set("fs:fav-items", fav.items().filter((x) => found.has(x))); renderFavorites(); } }, "お気に入りから外す"));
    }
  } catch (e) {
    g.replaceChildren(notice(e.message, renderFavorites));
  }
}

// ---------------------------------------------------------------- ルーティング
function legacyRedirect() {
  // 以前の URL（/?view=brands, /?item=..., /?category=... など）を新しいページへ
  if (location.pathname !== "/" || !location.search) return false;
  const p = new URLSearchParams(location.search);
  const view = p.get("view"), item = p.get("item");
  if (item && /^[A-Za-z0-9_-]+$/.test(item)) { location.replace(`/products/yahoo/${encodeURIComponent(item)}`); return true; }
  if (view === "brands" || view === "favorites") { location.replace(`/${view}`); return true; }
  location.replace(`/search${location.search}`);
  return true;
}

function route() {
  const path = decodeURIComponent(location.pathname).replace(/\/+$/, "") || "/";
  let m;
  if (path === "/") return renderHome();
  if (path === "/brands") return renderBrands();
  if ((m = path.match(/^\/brands\/(.+)$/))) return renderBrand(m[1]);
  if (path === "/shops") return renderShops();
  if ((m = path.match(/^\/shops\/([a-z0-9-]+)$/))) return renderShop(m[1]);
  if ((m = path.match(/^\/products\/([a-z][a-z0-9_]*)\/([A-Za-z0-9_-]+)$/))) return renderProduct(m[1], m[2]);
  // 以前の URL（取得元なし。当時は Yahoo! だけ）
  if ((m = path.match(/^\/products\/([A-Za-z0-9_-]+)$/))) { location.replace(`/products/yahoo/${encodeURIComponent(m[1])}${location.search}`); return null; }
  if (path === "/sale") return renderSale();
  if (path === "/favorites") return renderFavorites();
  // 消して探す（別のモジュール。キャッシュの版は pages.js と同じ）
  if (path === "/narrow") return import(`./narrow.js${new URL(import.meta.url).search}`).then((m) => m.renderNarrow(root, setTitle)).catch((e) => loadingFailed(e, route));
  if (path === "/debug") return renderDebugHome();
  if (path === "/debug/no-measurements") return renderDebugNoMeasure();
  if (path === "/debug/groups") return renderDebugGroups();
  if (path === "/debug/brands") return renderDebugBrands();
  if (path === "/debug/brand-candidates") return renderDebugBrandCandidates();
  if (path === "/debug/shops") return renderDebugShops();
  if ((m = path.match(/^\/debug\/shops\/([a-z][a-z0-9_]*)\/([A-Za-z0-9_.-]+)$/))) return renderDebugShop(m[1], m[2]);
  return notFound("ページ", ["ホームへ", "/"]);
}

initChrome();
if (!legacyRedirect()) route();
window.addEventListener("pageshow", (e) => { if (e.persisted) refreshFavButtons(); });
