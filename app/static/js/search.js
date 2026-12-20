// 検索画面（/search）。保存データの API だけを呼ぶ（Yahoo! API は呼ばない）。
// - 検索条件は1つの状態（S.query）で持ち、URL のクエリと相互に変換する（再読み込み・戻る・共有）。
// - フォーム（スマホのドロワー）で編集中の条件は readForm() で読むまで適用しない（適用済みは S.query）。
// - ブランドの選択はマスタの正式名（ブランド共通ID）をキーにした1つの Set で持つ。
import {
  $, $$, el, debounce, norm, store, fav, getJSON, hiddenBrands, hideBrandButton, showToast, yen, ageText, productCard, refreshFavButtons,
  skeletonCards, favStar, initChrome, productKey, savedSearches, MATERIALS, FABRICS, FEATURES, FEATURE_AXES, hitSizeSet,
  autoLoadMore,
} from "./core.js";

// 検索パラメータ名 → [Measurement の項目, 表示名]（API の <名前>_min / <名前>_max）
const MEASURES = {
  waist: ["waist_cm", "ウエスト"], rise: ["rise_cm", "股上"], inseam: ["inseam_cm", "股下"],
  thigh: ["thigh_width_cm", "わたり幅"], hem: ["hem_width_cm", "裾幅"], length: ["length_cm", "着丈"],
  chest: ["chest_width_cm", "身幅"], shoulder: ["shoulder_cm", "肩幅"], sleeve: ["sleeve_cm", "袖丈"],
};
// カテゴリ（最上位）ごとに使う実寸の項目
const MEASURE_SETS = {
  pants: ["waist", "rise", "inseam", "thigh", "hem"],
  tops: ["length", "chest", "shoulder", "sleeve"],
  outer: ["length", "chest", "shoulder", "sleeve"],
};
const PAGE_SIZE = 30;
const MAX_BRANDS = 100;  // タグにまとめられない個別ブランドの上限（URL の長さ対策）
const RESTORE_KEY = "fs:search-restore";
const DESKTOP = window.matchMedia("(min-width: 1024px)");

const S = {
  brands: [], brandByName: new Map(), tags: [], tagNames: {}, tagBrands: new Map(), shops: [],
  hiddenBrands: [],  // 非表示ブランド（S.brands には入れない。ブランド選択の「非表示中」で解除できる）
  order: new Map(),  // ブランドの元の並び（非表示を解除したときに戻す位置）
  categories: [], categoryById: new Map(),
  colors: [], colorById: new Map(),  // 色の系統（/api/options。config/color_families.yaml）
  origins: [], originById: new Map(),  // 生産国（/api/options。config/origin.yaml ＋ その他）
  stockSizes: {},  // 在庫のあるサイズの候補（/api/options。{最上位カテゴリ: [サイズ]}、"" は全体）
  query: null,  // 適用済みの検索条件
  draftBrands: new Set(),  // 検索条件フォームで編集中のブランド
  seq: 0,
  res: null,
  previewCtrl: null,
};

// ================================================================= 検索条件 ⇔ URL
const SOURCES = ["colorme", "shopify", "yahoo"];  // 取得元（既定はすべて）
const SOURCE_NAMES = { colorme: "カラーミー", shopify: "Shopify", yahoo: "Yahoo!" };
// パンツのシルエット（config/silhouette.yaml で判定したタグ）
const SILHOUETTES = { wide: "ワイド", straight: "ストレート", slim: "スリム", tapered: "テーパード" };

function defaultQuery() {
  return {
    // categories: 最上位カテゴリ1つ、または同じ最上位の詳細カテゴリ（複数可。どれかに当たる商品）
    q: "", gender: "men", categories: [], length: "", brands: new Set(), sources: new Set(SOURCES),
    price_from: "", price_to: "", sale: "", material: "", blends: [], fabric: "", color: "", measures: {},
    color_families: [],  // 色の系統の id（複数可。どれかに当たる商品）
    origins: [],  // 生産国の id（複数可。どれかに当たる商品。other = 選択肢にない国）
    stock_sizes: [],  // 在庫のあるサイズ（正規化したサイズ名。複数可。どれかに在庫がある商品）
    silhouettes: [], silhouette_estimated: true,  // パンツのシルエット（複数可）と推定を含めるか
    seller_id: "", condition: "new", in_stock: true, grouped: true, sort: "new",
  };
}

function cloneQuery(q) { return { ...q, categories: [...q.categories], brands: new Set(q.brands), sources: new Set(q.sources), measures: { ...q.measures }, color_families: [...q.color_families], blends: [...q.blends], silhouettes: [...q.silhouettes], origins: [...q.origins], stock_sizes: [...q.stock_sizes] }; }

// 選んでいるカテゴリの最上位（詳細を複数選んでも最上位は1つ）
const queryTop = (q) => topCategory(q.categories[0]);
const categoryName = (id) => S.categoryById.get(id)?.name || id;

// ブランドの選択を「タグ全体」と「個別ブランド」に分ける（全選択で URL が長くならないように）
function splitBrands(set) {
  const tags = [];
  const covered = new Set();
  for (const [tag, names] of S.tagBrands) {
    if (names.length >= 2 && names.every((n) => set.has(n))) {
      tags.push(tag);
      names.forEach((n) => covered.add(n));
    }
  }
  return { tags, names: [...set].filter((n) => !covered.has(n)).sort() };
}

function queryToParams(q, { forApi = false } = {}) {
  const p = new URLSearchParams();
  if (q.q) p.set("q", q.q);
  const { tags, names } = splitBrands(q.brands);
  tags.forEach((t) => p.append("brand_tag", t));
  names.forEach((n) => p.append("brand", n));
  // 取得元: すべて選んでいるときは付けない（どちらか一方のときだけ source=）
  if (q.sources.size && q.sources.size < SOURCES.length) q.sources.forEach((s) => p.append("source", s));
  q.categories.forEach((c) => p.append("category", c));
  if (q.length) p.set("length", q.length);
  if (q.silhouettes.length) {
    p.set("silhouette", q.silhouettes.join(","));
    if (!q.silhouette_estimated) p.set("silhouette_estimated", "false");
  }
  if (forApi) { if (q.gender) p.set("gender", q.gender); } else if (q.gender !== "men") p.set("gender", q.gender || "all");
  for (const k of ["price_from", "price_to", "sale", "material", "fabric", "color", "seller_id"]) {
    if (q[k]) p.set(k, q[k]);
  }
  if (q.blends.length) p.set("blend", q.blends.join(","));
  for (const [k, v] of Object.entries(q.measures)) if (v !== "" && v !== null) p.set(k, v);
  q.color_families.forEach((c) => p.append("color_family", c));
  if (q.origins.length) p.set("origin", q.origins.join(","));
  if (q.stock_sizes.length) p.set("stock_size", q.stock_sizes.join(","));
  if (forApi) { if (q.condition) p.set("condition", q.condition); } else if (q.condition !== "new") p.set("condition", q.condition || "any");
  if (forApi) p.set("in_stock", "true");  // 売り切れは載せない（常に在庫ありだけ）
  if (!q.grouped) p.set("grouped", "false");
  if (q.sort !== "new") p.set("sort", q.sort);
  return p;
}

function paramsToQuery(p) {
  const q = defaultQuery();
  q.q = (p.get("q") || "").slice(0, 100);
  for (const tag of p.getAll("brand_tag")) (S.tagBrands.get(tag) || []).forEach((n) => q.brands.add(n));
  for (const name of p.getAll("brand")) if (name) q.brands.add(name);
  const src = p.getAll("source").filter((s) => SOURCES.includes(s));
  if (src.length) q.sources = new Set(src);
  // カテゴリ: 最上位を1つ、または同じ最上位の詳細カテゴリを複数（最初のものの最上位にそろえる）
  const cats = [...new Set(p.getAll("category"))].filter((c) => S.categoryById.has(c));
  const top = topCategory(cats[0]);
  q.categories = cats.includes(top) ? [top] : cats.filter((c) => topCategory(c) === top);
  // 丈（フルレングス / ショーツ）はパンツを選んでいるときだけ
  q.length = top === "pants" && ["full", "shorts"].includes(p.get("length")) ? p.get("length") : "";
  // シルエットもパンツを選んでいるときだけ（カンマ区切り・複数指定のどちらも読む）
  q.silhouettes = top === "pants"
    ? [...new Set(p.getAll("silhouette").flatMap((v) => v.split(",")))].filter((v) => v in SILHOUETTES) : [];
  q.silhouette_estimated = p.get("silhouette_estimated") !== "false";
  const g = p.get("gender");
  q.gender = g === "all" ? "" : (g === "women" ? "women" : "men");
  for (const k of ["price_from", "price_to", "sale", "material", "fabric", "color", "seller_id"]) q[k] = p.get(k) || "";
  // 特徴（綿100・TC など。カンマ区切り・複数指定のどちらも読む）。知っている表示名だけ
  q.blends = [...new Set(p.getAll("blend").flatMap((v) => v.split(",")).map((v) => v.trim()))].filter((v) => FEATURES.includes(v));
  // 色の系統: 選択肢を読めていれば知っている id だけ（読めなかったときはそのまま API に任せる）
  q.color_families = [...new Set(p.getAll("color_family"))]
    .filter((c) => /^[a-z]{1,20}$/.test(c) && (!S.colorById.size || S.colorById.has(c)));
  // 生産国（カンマ区切り・複数指定のどちらも読む）。選択肢を読めていれば知っている id だけ
  q.origins = [...new Set(p.getAll("origin").flatMap((v) => v.split(",")))]
    .filter((c) => /^[a-z_]{1,20}$/.test(c) && (!S.originById.size || S.originById.has(c)));
  // 在庫のあるサイズ（カンマ区切り・複数指定のどちらも読む。候補にないサイズも URL どおりに使う）
  q.stock_sizes = [...new Set(p.getAll("stock_size").flatMap((v) => v.split(",")).map((v) => v.trim()))]
    .filter((v) => v && v.length <= 20).slice(0, 30);
  for (const key of measureKeys(top)) {
    for (const suffix of ["_min", "_max"]) {
      const v = p.get(key + suffix);
      if (v && Number.isFinite(Number(v))) q.measures[key + suffix] = v;
    }
  }
  const c = p.get("condition");
  q.condition = c === "any" ? "" : (c === "used" ? "used" : "new");
  q.in_stock = true;
  q.grouped = p.get("grouped") !== "false";
  const sort = p.get("sort");
  if ([...$("#sort-select").options].some((o) => o.value === sort)) q.sort = sort;
  return q;
}

const queryKey = (q) => queryToParams(q).toString();
const hasRefinement = (q) => Boolean(q.material || q.blends.length || q.fabric || q.color || q.color_families.length || q.silhouettes.length || q.origins.length || q.stock_sizes.length || Object.keys(q.measures).length);

// ================================================================= カテゴリ・実寸
function topCategory(id) {
  if (!id) return "";
  for (const g of S.categories) {
    if (g.id === id || g.children.some((c) => c.id === id)) return g.id;
  }
  return "";
}

function measureKeys(category) { return MEASURE_SETS[topCategory(category)] || []; }

// カテゴリの選択肢の件数は、選んでいる性別で数える（検索結果の件数とそろえる）
const categoriesUrl = (gender) => (gender ? `/api/categories?gender=${encodeURIComponent(gender)}` : "/api/categories");
let countsGender = null;
let countsCtrl = null;
async function refreshCategoryCounts(gender) {
  if (gender === countsGender || !S.categories.length) return;
  countsGender = gender;
  countsCtrl?.abort();
  const ctrl = new AbortController();
  countsCtrl = ctrl;
  let tree;
  try { tree = await getJSON(categoriesUrl(gender), ctrl.signal); } catch { countsGender = null; return; }
  if (ctrl !== countsCtrl) return;
  for (const g of tree) for (const n of [g, ...g.children]) { const x = S.categoryById.get(n.id); if (x) x.count = n.count; }
  for (const o of $("#category-group").options) { const g = S.categoryById.get(o.value); if (g) o.textContent = categoryLabel(g); }
  for (const span of $$("#category-detail .check-item")) {
    const c = S.categoryById.get($("input", span).value);
    if (c) $("span", span).textContent = categoryLabel(c);
  }
}

function categoryLabel(n) { return n.count ? `${n.name}（${n.count.toLocaleString()}）` : n.name; }

// 詳細カテゴリ（チェックボックス。複数選べる。何も選ばなければ最上位カテゴリのすべて）
function fillCategoryDetail(groupId, selected = []) {
  const box = $("#category-detail");
  const group = S.categories.find((g) => g.id === groupId);
  const children = group ? group.children : [];
  box.replaceChildren(...children.map((c) => el("label", { class: "check-item" },
    el("input", { type: "checkbox", name: "category_detail", value: c.id, checked: selected.includes(c.id) }),
    el("span", {}, categoryLabel(c)))));
  $("#category-detail-field").hidden = !children.length;
}

function checkedDetails() { return $$("#category-detail input:checked").map((i) => i.value); }

// パンツを選んだときだけ「丈（すべて / フルレングス / ショーツ）」と「シルエット」を出す
function syncLengthField(top, value) {
  const show = top === "pants";
  $("#length-field").hidden = !show;
  $("#silhouette-field").hidden = !show;
  $("#filter-form").elements.pants_length.value = show ? (value || "") : "";
}

function renderMeasureFields(category, values) {
  const box = $("#measure-fields");
  const keys = measureKeys(category);
  $("#measure-hint").hidden = keys.length > 0;
  box.replaceChildren();
  for (const key of keys) {
    const [, label] = MEASURES[key];
    const input = (suffix, text) => el("input", {
      type: "number", name: `${key}${suffix}`, min: "0", max: "300", step: "0.5", inputmode: "decimal",
      "aria-label": `${label}の${text}（cm）`, placeholder: text, value: values[key + suffix] ?? null,
    });
    box.append(el("div", { class: "measure-row" },
      el("span", { class: "measure-label" }, label),
      input("_min", "下限"), el("span", { class: "measure-sep", "aria-hidden": "true" }, "〜"), input("_max", "上限")));
  }
}

// ================================================================= カラー（色の系統のチップ）
function renderColorChips(colors) {
  S.colors = colors;
  S.colorById = new Map(colors.map((c) => [c.id, c]));
  const swatch = (c) => {
    const i = el("i", { class: "swatch", "aria-hidden": "true" });
    i.style.background = c.swatch;  // CSP（style-src 'self'）で style 属性は使えないので CSSOM で入れる
    return i;
  };
  $("#color-chips").replaceChildren(...colors.map((c) => el("label", { class: "check-item color-item" },
    el("input", { type: "checkbox", name: "color_family", value: c.id }),
    el("span", {}, swatch(c), c.label))));
  $("#color-field").hidden = !colors.length;
}

// ================================================================= 生産国（チップ）
function renderOriginChips(origins) {
  S.origins = origins;
  S.originById = new Map(origins.map((o) => [o.id, o]));
  $("#origin-chips").replaceChildren(...origins.map((o) => el("label", { class: "check-item" },
    el("input", { type: "checkbox", name: "origin", value: o.id }),
    el("span", {}, o.label))));
  $("#origin-field").hidden = !origins.length;
}

// ================================================================= 在庫のあるサイズ（チップ）
// 候補は選んでいるカテゴリ（最上位）で在庫の多いサイズ。選択中のサイズは候補になくても残す
function renderStockSizeChips(top, selected = []) {
  const sizes = S.stockSizes[top || ""] || S.stockSizes[""] || [];
  const list = [...sizes, ...selected.filter((v) => !sizes.includes(v))];
  $("#stock-size-chips").replaceChildren(...list.map((v) => el("label", { class: "check-item" },
    el("input", { type: "checkbox", name: "stock_size", value: v, checked: selected.includes(v) }),
    el("span", {}, v))));
  $("#stock-size-field").hidden = !list.length;
}

// ================================================================= フォーム ⇔ 状態
function writeForm(q) {
  const f = $("#filter-form");
  f.elements.gender.value = q.gender;
  const top = queryTop(q);
  $("#category-group").value = top;
  fillCategoryDetail(top, q.categories.filter((c) => c !== top));
  syncLengthField(top, q.length);
  renderMeasureFields(top, q.measures);
  renderStockSizeChips(top, q.stock_sizes);
  for (const k of ["price_from", "price_to", "sale", "material", "fabric", "seller_id", "condition"]) {
    f.elements[k].value = q[k];
  }
  for (const box of $$('input[name="blend"]', f)) box.checked = q.blends.includes(box.value);
  for (const box of $$('input[name="color_family"]', f)) box.checked = q.color_families.includes(box.value);
  for (const box of $$('input[name="origin"]', f)) box.checked = q.origins.includes(box.value);
  for (const box of $$('input[name="silhouette"]', f)) box.checked = q.silhouettes.includes(box.value);
  f.elements.silhouette_estimated.checked = q.silhouette_estimated;
  for (const box of $$('input[name="source"]', f)) box.checked = q.sources.has(box.value);
  f.elements.grouped.checked = q.grouped;
  $("#q").value = q.q;
  $("#sort-select").value = q.sort;
  S.draftBrands = new Set(q.brands);
  renderSelectedBrands($("#selected-brands"), S.draftBrands, () => onFormChange(true));
}

function readForm() {
  const f = $("#filter-form");
  const q = cloneQuery(S.query || defaultQuery());
  q.gender = f.elements.gender.value;
  const group = $("#category-group").value;
  const details = checkedDetails();
  q.categories = details.length ? details : (group ? [group] : []);
  q.length = group === "pants" ? f.elements.pants_length.value : "";
  q.silhouettes = group === "pants" ? $$('input[name="silhouette"]', f).filter((b) => b.checked).map((b) => b.value) : [];
  q.silhouette_estimated = f.elements.silhouette_estimated.checked;
  for (const k of ["price_from", "price_to", "sale", "material", "fabric", "seller_id", "condition"]) q[k] = f.elements[k].value.trim();
  q.blends = $$('input[name="blend"]', f).filter((b) => b.checked).map((b) => b.value);
  // 自由入力のカラー（q.color）はフォームにない。URL で来たものは条件チップから外せる
  q.color_families = $$('input[name="color_family"]', f).filter((b) => b.checked).map((b) => b.value);
  q.origins = $$('input[name="origin"]', f).filter((b) => b.checked).map((b) => b.value);
  q.stock_sizes = $$('input[name="stock_size"]', f).filter((b) => b.checked).map((b) => b.value);
  const src = $$('input[name="source"]', f).filter((b) => b.checked).map((b) => b.value);
  q.sources = new Set(src.length ? src : SOURCES);  // 全部外したときは全部（0件にしない）
  q.grouped = f.elements.grouped.checked;
  q.brands = new Set(S.draftBrands);
  q.measures = {};
  for (const input of $$("#measure-fields input")) {
    if (input.value !== "" && Number.isFinite(Number(input.value))) q.measures[input.name] = input.value;
  }
  return q;
}

// ================================================================= 選択中の条件（チップ）
function activeConditions(q) {
  const out = [];
  const add = (label, remove) => out.push({ label, remove });
  if (q.q) add(`「${q.q}」`, (x) => { x.q = ""; });
  const { tags, names } = splitBrands(q.brands);
  for (const t of tags) add(`${S.tagNames[t] || t}（全ブランド）`, (x) => { S.tagBrands.get(t).forEach((n) => x.brands.delete(n)); });
  for (const n of names) add(n, (x) => { x.brands.delete(n); });
  if (q.sources.size < SOURCES.length) {
    add(`${[...q.sources].map((s) => SOURCE_NAMES[s]).join("・")}のみ`, (x) => { x.sources = new Set(SOURCES); });
  }
  for (const c of q.categories) {
    add(categoryName(c), (x) => {
      x.categories = x.categories.filter((y) => y !== c);
      if (!x.categories.length) { x.length = ""; x.measures = {}; x.silhouettes = []; }
    });
  }
  if (q.length) add(q.length === "full" ? "フルレングス" : "ショーツ", (x) => { x.length = ""; });
  for (const v of q.silhouettes) {
    add(`シルエット: ${SILHOUETTES[v]}`, (x) => { x.silhouettes = x.silhouettes.filter((y) => y !== v); });
  }
  if (q.silhouettes.length && !q.silhouette_estimated) add("シルエットは実寸のみ", (x) => { x.silhouette_estimated = true; });
  if (q.gender !== "men") add(q.gender === "women" ? "レディース" : "性別すべて", (x) => { x.gender = "men"; });
  for (const [key, [, label]] of Object.entries(MEASURES)) {
    const lo = q.measures[`${key}_min`], hi = q.measures[`${key}_max`];
    if (lo || hi) add(`${label} ${lo || ""}〜${hi || ""}cm`, (x) => { delete x.measures[`${key}_min`]; delete x.measures[`${key}_max`]; });
  }
  if (q.material) add(MATERIALS[q.material] || q.material, (x) => { x.material = ""; });
  for (const b of q.blends) add(`特徴: ${b}`, (x) => { x.blends = x.blends.filter((y) => y !== b); });
  if (q.fabric) add(FABRICS[q.fabric] || q.fabric, (x) => { x.fabric = ""; });
  if (q.color) add(`カラー: ${q.color}`, (x) => { x.color = ""; });
  for (const c of q.color_families) {
    add(`カラー: ${S.colorById.get(c)?.label || c}`, (x) => { x.color_families = x.color_families.filter((y) => y !== c); });
  }
  for (const o of q.origins) {
    add(`生産国: ${S.originById.get(o)?.label || o}`, (x) => { x.origins = x.origins.filter((y) => y !== o); });
  }
  for (const z of q.stock_sizes) {
    add(`在庫サイズ: ${z}`, (x) => { x.stock_sizes = x.stock_sizes.filter((y) => y !== z); });
  }
  if (q.price_from || q.price_to) add(`${q.price_from ? yen(Number(q.price_from)) : ""}〜${q.price_to ? yen(Number(q.price_to)) : ""}`, (x) => { x.price_from = ""; x.price_to = ""; });
  if (q.sale) add(q.sale === "price" ? "値引きあり" : "SALE表記を含む", (x) => { x.sale = ""; });
  if (q.seller_id) add(S.shops.find((s) => s.seller_id === q.seller_id)?.name || q.seller_id, (x) => { x.seller_id = ""; });
  if (q.condition !== "new") add(q.condition === "used" ? "中古" : "新品・中古", (x) => { x.condition = "new"; });
  if (!q.grouped) add("同じ商品をまとめない", (x) => { x.grouped = true; });
  return out;
}

function renderActiveChips() {
  const conds = activeConditions(S.query);
  const list = $("#active-chips");
  list.replaceChildren(...conds.map((c) => el("li", {}, el("button", {
    type: "button", class: "chip chip-remove", "aria-label": `${c.label} を解除`,
    onclick: () => { const q = cloneQuery(S.query); c.remove(q); applyQuery(q); },
  }, c.label, el("span", { "aria-hidden": "true" }, "×")))));
  $("#active-filters").hidden = !conds.length;
  renderTabCounts(S.query);
  renderSaved();
  const badge = $("#filter-count");
  badge.hidden = !conds.length;
  badge.textContent = String(conds.length);
}

// ================================================================= 検索条件の保存（この端末のブラウザだけ）
// 並び順も含めて保存する。名前は選んでいる条件から自動で付ける
function savedName(q) {
  const labels = activeConditions(q).map((c) => c.label);
  return labels.length ? labels.join("・") : "新着アイテム";
}

function renderSaveButton() {
  const btn = $("#save-search");
  const saved = savedSearches.find(queryKey(S.query));
  btn.setAttribute("aria-pressed", String(Boolean(saved)));
  btn.textContent = saved ? "保存済み" : "条件を保存";
  btn.title = saved ? "保存を取り消す" : "この検索条件を保存する";
}

function toggleSaved() {
  const params = queryKey(S.query);
  const saved = savedSearches.find(params);
  if (saved) {
    savedSearches.remove(saved.id);
    showToast("保存した条件から外しました", { label: "元に戻す", run: () => { savedSearches.restore(saved); renderSaved(); } });
  } else {
    savedSearches.add(savedName(S.query), params);
    showToast("検索条件を保存しました");
  }
  renderSaved();
}

function renderSaved() {
  const list = savedSearches.list();
  const current = S.query ? queryKey(S.query) : null;
  $("#saved-section").hidden = !list.length;
  $("#saved-list").replaceChildren(...list.map((x) => el("li", { class: "saved-item" },
    el("a", {
      href: x.params ? `/search?${x.params}` : "/search",
      "aria-current": x.params === current ? "true" : null,
      onclick: (e) => {
        e.preventDefault();
        applyQuery(paramsToQuery(new URLSearchParams(x.params)));
        if ($("#filters").matches(":modal")) $("#filters").close();
        window.scrollTo({ top: 0 });
      },
    }, x.name),
    el("button", {
      type: "button", class: "saved-remove", "aria-label": `「${x.name}」を削除`,
      onclick: () => {
        savedSearches.remove(x.id);
        renderSaved();
        showToast("保存した条件を削除しました", { label: "元に戻す", run: () => { savedSearches.restore(x); renderSaved(); } });
      },
    }, "×"))));
  if (S.query) renderSaveButton();
}

function resultsHeading(q) {
  const names = [...q.brands];
  if (names.length === 1) return names[0];
  if (q.q) return `「${q.q}」の検索結果`;
  if (q.categories.length) return q.categories.map(categoryName).join("・");
  return activeConditions(q).length ? "検索結果" : "新着アイテム";
}

// ================================================================= 検索の実行
function freshBucket() { return { items: [], seen: new Set(), groups: {}, sizes: {}, hits: {}, next: 1, total: 0, ctrl: null, loaded: false }; }

function applyQuery(q, { push = true } = {}) {
  S.query = q;
  refreshCategoryCounts(q.gender);
  writeForm(q);
  renderActiveChips();
  if (push) {
    const p = queryToParams(q);
    const url = p.toString() ? `/search?${p}` : "/search";
    if (url !== location.pathname + location.search) history.pushState({}, "", url);
  }
  runSearch("match");
}

async function runSearch(verdict, { append = false, target = 0, onDone = null } = {}) {
  if (!append && verdict === "match") {
    S.seq += 1;
    if (S.res) { S.res.match.ctrl?.abort(); S.res.unknown.ctrl?.abort(); }
    S.res = { match: freshBucket(), unknown: freshBucket(), counts: { match: 0, unknown: 0 }, latest: null };
    resetUnknownSection();
    renderSkeleton($("#results"));
    $("#results-heading").textContent = resultsHeading(S.query);
    document.title = `${resultsHeading(S.query)} | KLEP 服検索`;
    $("#results-count").textContent = "検索中…";
  }
  const seq = S.seq;
  const bucket = S.res[verdict];
  if (append && bucket.ctrl) return;  // 追加読み込みの通信中は重ねない
  bucket.ctrl?.abort();
  const ctrl = new AbortController();
  bucket.ctrl = ctrl;
  const params = queryToParams(S.query, { forApi: true });
  params.set("verdict", verdict);
  params.set("start", String(bucket.next));
  // 一覧に戻ったときは、前に読み込んでいた件数まで続けて読む（最大100件ずつ）
  const want = target ? Math.min(100, Math.max(PAGE_SIZE, target - bucket.items.length)) : PAGE_SIZE;
  params.set("results", String(want));
  hiddenBrands.apply(params);
  const grid = verdict === "match" ? $("#results") : $("#unknown-results");
  const more = verdict === "match" ? $("#more-button") : $("#unknown-more");
  more.disabled = true;
  grid.setAttribute("aria-busy", "true");
  hideNotice();
  try {
    const data = await getJSON(`/api/search?${params}`, ctrl.signal);
    if (seq !== S.seq) return;  // 古い検索の結果は捨てる
    S.res.counts = data.counts;
    S.res.latest = data.latest_fetched_at;
    if (!bucket.loaded) grid.replaceChildren();
    bucket.loaded = true;
    // ページの境目で並びが動いても、同じ商品は1回だけ表示する
    const fresh = data.products.filter((p) => !bucket.seen.has(productKey(p)));
    fresh.forEach((p) => bucket.seen.add(productKey(p)));
    bucket.items.push(...fresh);
    Object.assign(bucket.groups, data.groups || {});
    Object.assign(bucket.sizes, data.matched_sizes || {});
    Object.assign(bucket.hits, data.hit_sizes || {});
    bucket.total = data.total;
    bucket.next += data.returned;
    for (const p of fresh) grid.append(searchCard(p, bucket, verdict));
    more.hidden = bucket.next > bucket.total;
    if (verdict === "match") renderSummary();
    else $("#unknown-toggle").textContent = "閉じる";
    if (target && bucket.items.length < target && bucket.next <= bucket.total && data.returned) {
      bucket.ctrl = null;
      runSearch(verdict, { append: true, target, onDone });
      return;
    }
    onDone?.();
  } catch (e) {
    if (e.name === "AbortError" || seq !== S.seq) return;
    if (!bucket.loaded) grid.replaceChildren();
    if (verdict === "match" && !append) $("#results-count").textContent = "";
    showNotice(e.message, () => runSearch(verdict, { append }));
  } finally {
    if (bucket.ctrl === ctrl) { bucket.ctrl = null; more.disabled = false; grid.setAttribute("aria-busy", "false"); }
  }
}

function renderSummary() {
  const { match, unknown } = S.res.counts;
  const unit = S.query.grouped ? "件" : "件の出品";
  let text = `${match.toLocaleString()}${unit}`;
  if (hasRefinement(S.query) && unknown) text += `（ほかに条件を判定できなかった商品 ${unknown.toLocaleString()}件）`;
  $("#results-count").textContent = text;
  renderFreshness();
  if (!match) renderEmpty();
  const section = $("#unknown-section");
  section.hidden = !(hasRefinement(S.query) && unknown);
  if (!section.hidden && !S.res.unknown.loaded) $("#unknown-toggle").textContent = `${unknown.toLocaleString()}件を表示する`;
}

function renderFreshness() {
  $("#freshness").textContent = S.res.latest ? `価格・在庫は取得時点の情報です（最新の取得: ${ageText(S.res.latest)}）` : "";
}

function renderEmpty() {
  const conds = activeConditions(S.query);
  const box = el("div", { class: "empty-state" },
    el("p", { class: "empty-title" }, "条件に合う商品が見つかりませんでした"),
    el("p", { class: "hint" }, conds.length ? "条件を外すと見つかるかもしれません。" : "保存済みの商品がありません。"));
  if (conds.length) {
    box.append(el("ul", { class: "chip-list" }, ...conds.slice(0, 8).map((c) => el("li", {}, el("button", {
      type: "button", class: "chip chip-remove",
      onclick: () => { const q = cloneQuery(S.query); c.remove(q); applyQuery(q); },
    }, `${c.label} を外す`)))));
    const actions = el("div", { class: "empty-actions" },
      el("button", { type: "button", class: "btn btn-outline", onclick: clearAll }, "条件をすべて解除"));
    if (hasRefinement(S.query) && S.res.counts.unknown) {
      actions.append(el("button", { type: "button", class: "btn btn-outline", onclick: () => toggleUnknown(true) }, "判定できなかった商品を見る"));
    }
    box.append(actions);
  }
  $("#results").replaceChildren(box);
}

function renderSkeleton(grid) { grid.replaceChildren(...skeletonCards(6)); }

function resetUnknownSection() {
  $("#unknown-section").hidden = true;
  $("#unknown-results").hidden = true;
  $("#unknown-results").replaceChildren();
  $("#unknown-more").hidden = true;
  $("#unknown-toggle").setAttribute("aria-expanded", "false");
}

// 判定不可の一覧を開いて読み込む（一覧に戻ったときの復元用。スクロールはしない）
function openUnknown({ target = 0, onDone = null } = {}) {
  if (!S.res.counts.unknown) { onDone?.(); return; }
  const grid = $("#unknown-results");
  $("#unknown-section").hidden = false;
  grid.hidden = false;
  $("#unknown-toggle").setAttribute("aria-expanded", "true");
  renderSkeleton(grid);
  runSearch("unknown", { target: Math.max(target, PAGE_SIZE), onDone });
}

function toggleUnknown(force) {
  const grid = $("#unknown-results");
  const open = force ?? grid.hidden;
  grid.hidden = !open;
  $("#unknown-toggle").setAttribute("aria-expanded", String(open));
  $("#unknown-more").hidden = !open || S.res.unknown.next > S.res.unknown.total;
  if (open && !S.res.unknown.loaded) {
    $("#unknown-section").hidden = false;
    renderSkeleton(grid);
    runSearch("unknown");
  } else {
    $("#unknown-toggle").textContent = open ? "閉じる" : `${S.res.counts.unknown.toLocaleString()}件を表示する`;
  }
  if (open) $("#unknown-section").scrollIntoView({ behavior: "smooth", block: "start" });
}

function showNotice(message, retry) {
  const box = $("#notice");
  box.replaceChildren(el("span", {}, message));
  if (retry) box.append(el("button", { type: "button", class: "btn btn-outline", onclick: retry }, "再試行"));
  box.hidden = false;
}
function hideNotice() { $("#notice").hidden = true; }

function clearAll() {
  const q = defaultQuery();
  q.sort = S.query.sort;
  applyQuery(q);
}

// ================================================================= モーダル共通（背景スクロールの固定）
function openModal(dialog) {
  dialog.showModal();
  document.documentElement.classList.add("scroll-lock");
}
function onModalClosed() {
  if (!$$("dialog").some((d) => d.open && d.matches(":modal"))) document.documentElement.classList.remove("scroll-lock");
}

// ================================================================= 検索条件パネル（PC は常設・スマホはドロワー）
function syncFilterMode() {
  const d = $("#filters");
  const modal = d.open && d.matches(":modal");
  if (DESKTOP.matches) {
    if (modal) { d.close(); }
    if (!d.open) d.show();
    if (S.query) writeForm(S.query);
  } else if (d.open && !modal) {
    d.close();
  }
}

// PC の検索条件は上の帯。項目を押すと下に開く（開くのは1つだけ。外を押す・Esc で閉じる）。
// スマホのドロワーでは見出しのまま（押しても何もしない）
function closeFilterPops(except = null) {
  for (const s of $$(".filter-section[data-open]")) {
    if (s === except) continue;
    delete s.dataset.open;
    $(".filter-tab", s).setAttribute("aria-expanded", "false");
  }
}
function toggleFilterPop(tab) {
  if (!DESKTOP.matches) return;
  const section = tab.closest(".filter-section");
  if (tab.parentElement.id === "fs-brand") { closeFilterPops(); openBrandDialog(); return; }
  const open = !("open" in section.dataset);
  closeFilterPops(section);
  if (!open) { delete section.dataset.open; tab.setAttribute("aria-expanded", "false"); return; }
  delete section.dataset.align;
  section.dataset.open = "";
  tab.setAttribute("aria-expanded", "true");
  // 右端からはみ出すときは右寄せで開く
  if ($(".filter-pop", section).getBoundingClientRect().right > window.innerWidth - 8) section.dataset.align = "right";
}
// 項目ごとの選択中の数（帯の項目名の横に出す）
function renderTabCounts(q) {
  const n = {
    "fs-category": q.categories.length + (q.gender !== "men") + (q.length ? 1 : 0) + q.silhouettes.length,
    "fs-brand": q.brands.size,
    "fs-stock-size": q.stock_sizes.length,
    "fs-fit": new Set(Object.keys(q.measures).map((k) => k.replace(/_(min|max)$/, ""))).size,
    "fs-material": (q.material ? 1 : 0) + (q.fabric ? 1 : 0) + (q.color ? 1 : 0) + q.blends.length + q.color_families.length + q.origins.length,
    "fs-price": (q.price_from || q.price_to ? 1 : 0) + (q.sale ? 1 : 0),
    "fs-shop": (q.seller_id ? 1 : 0) + (q.condition !== "new") + (q.sources.size < SOURCES.length) + (!q.grouped),
  };
  for (const [id, count] of Object.entries(n)) {
    const b = $(`#${id} .filter-tab-n`);
    b.hidden = !count;
    b.textContent = String(count);
    b.closest(".filter-tab").classList.toggle("is-set", Boolean(count));
  }
}

function openFilters() {
  const d = $("#filters");
  if (DESKTOP.matches) { $("#q").focus(); return; }
  writeForm(S.query);  // 適用していない変更は捨てる
  updateApplyLabel(null);
  openModal(d);
  $("#filters-close").focus();
}

const previewCount = debounce(async () => {
  S.previewCtrl?.abort();
  const ctrl = new AbortController();
  S.previewCtrl = ctrl;
  const params = queryToParams(readForm(), { forApi: true });
  params.set("results", "1");
  hiddenBrands.apply(params);
  try {
    const data = await getJSON(`/api/search?${params}`, ctrl.signal);
    updateApplyLabel(data.counts.match);
  } catch { updateApplyLabel(null); }
}, 350);

function updateApplyLabel(n) {
  $("#filters-apply").textContent = n === null ? "この条件で表示" : `${n.toLocaleString()}件を表示`;
}

const applyFromFormSoon = debounce(() => applyQuery(readForm()), 450);
function onFormChange(immediate) {
  if (DESKTOP.matches) {
    if (immediate) applyQuery(readForm()); else applyFromFormSoon();
  } else {
    previewCount();
  }
}

// ================================================================= ブランド選択
function renderSelectedBrands(box, set, onChange) {
  const { tags, names } = splitBrands(set);
  const items = [
    ...tags.map((t) => [`${S.tagNames[t] || t}（全ブランド）`, () => S.tagBrands.get(t).forEach((n) => set.delete(n))]),
    ...names.map((n) => [n, () => set.delete(n)]),
  ];
  box.replaceChildren();
  if (!items.length) { box.append(el("p", { class: "hint" }, "すべてのブランド")); return; }
  box.append(el("ul", { class: "chip-list" }, ...items.map(([label, remove]) => el("li", {}, el("button", {
    type: "button", class: "chip chip-remove", "aria-label": `${label} を外す`,
    onclick: () => { remove(); renderSelectedBrands(box, set, onChange); onChange(); },
  }, label, el("span", { "aria-hidden": "true" }, "×"))))));
}

const brandUI = { draft: new Set(), tag: "", text: "", message: "", initial: "", sort: localStorage.getItem("brandSort") || "default" };

// 並び順（このブラウザに覚える）
const BRAND_SORTS = [
  ["default", "おすすめ順"], ["count_desc", "件数の多い順"], ["count_asc", "件数の少ない順"],
  ["name_asc", "名前 A→Z"], ["name_desc", "名前 Z→A"],
];
const nameCollator = new Intl.Collator("ja", { sensitivity: "base", numeric: true });
function sortBrands(list, sort) {
  const by = {
    count_desc: (a, b) => b.count - a.count || nameCollator.compare(a.name, b.name),
    count_asc: (a, b) => a.count - b.count || nameCollator.compare(a.name, b.name),
    name_asc: (a, b) => nameCollator.compare(a.name, b.name),
    name_desc: (a, b) => nameCollator.compare(b.name, a.name),
  }[sort];
  return by ? [...list].sort(by) : list;
}

// 頭文字: 英字は A〜Z、数字・記号は「#」。日本語の読み（日本語名・別名のカナ）があればア行〜ワ行にも入る
const KANA_ROWS = [["ア", "アイウエオヴ"], ["カ", "カキクケコ"], ["サ", "サシスセソ"], ["タ", "タチツテト"], ["ナ", "ナニヌネノ"],
  ["ハ", "ハヒフヘホ"], ["マ", "マミムメモ"], ["ヤ", "ヤユヨ"], ["ラ", "ラリルレロ"], ["ワ", "ワヲン"]];
function kanaRow(ch) {
  // ひらがな → カタカナ、小書き・濁点を外してから行を探す
  let c = ch.normalize("NFKC");
  if (/[ぁ-ゖ]/.test(c)) c = String.fromCharCode(c.charCodeAt(0) + 0x60);
  c = c.normalize("NFD")[0];
  c = { ァ: "ア", ィ: "イ", ゥ: "ウ", ェ: "エ", ォ: "オ", ッ: "ツ", ャ: "ヤ", ュ: "ユ", ョ: "ヨ", ヮ: "ワ" }[c] || c;
  return KANA_ROWS.find(([, chars]) => chars.includes(c))?.[0] || null;
}
const initialCache = new Map();
function brandInitials(b) {
  let keys = initialCache.get(b.name);
  if (keys) return keys;
  keys = new Set();
  const first = b.name.normalize("NFKC").trim()[0] || "";
  if (/[a-z]/i.test(first)) keys.add(first.toUpperCase());
  else if (!kanaRow(first)) keys.add("#");
  for (const n of [b.name, ...(b.aliases || [])]) {
    const row = kanaRow(n.normalize("NFKC").trim()[0] || "");
    if (row) { keys.add(row); break; }
  }
  initialCache.set(b.name, keys);
  return keys;
}

function renderInitialFilter(box, brands) {
  const counts = new Map();
  for (const b of brands) for (const k of brandInitials(b)) counts.set(k, (counts.get(k) || 0) + 1);
  if (brandUI.initial && !counts.has(brandUI.initial)) brandUI.initial = "";
  const letters = [..."ABCDEFGHIJKLMNOPQRSTUVWXYZ", "#"];
  const btn = (k, label = k) => el("button", {
    type: "button", class: "initial-btn", "aria-pressed": String(brandUI.initial === k),
    disabled: k && !counts.has(k), title: k ? `${label}（${counts.get(k) || 0}）` : "すべて",
    onclick: () => { brandUI.initial = brandUI.initial === k ? "" : k; renderBrandDialog(); },
  }, label);
  box.replaceChildren(
    el("div", { class: "initial-row" }, btn("", "全"), ...letters.map((k) => btn(k))),
    el("div", { class: "initial-row" }, ...KANA_ROWS.map(([k]) => btn(k))));
}

function brandMatches(b, text, tag) {
  if (tag === "_fav" && !fav.hasBrand(b.name)) return false;
  if (tag && tag !== "_fav" && !b.tags.includes(tag)) return false;
  if (!text) return true;
  return [b.name, ...(b.aliases || [])].some((n) => norm(n).includes(text));
}

function renderTagFilter(box, current, onPick) {
  const entries = [["", "すべて"], ["_fav", "☆ お気に入り"], ...S.tags.map((t) => [t, S.tagNames[t] || t])];
  if (S.hiddenBrands.length) entries.push(["_hidden", `非表示中（${S.hiddenBrands.length}）`]);
  box.replaceChildren(...entries.map(([value, label]) => el("button", {
    type: "button", class: "chip", "aria-pressed": String(value === current), onclick: () => onPick(value),
  }, label)));
}


function renderBrandDialog() {
  if (brandUI.tag === "_hidden" && !S.hiddenBrands.length) brandUI.tag = "";
  renderTagFilter($("#brand-tags"), brandUI.tag, (t) => { brandUI.tag = t; renderBrandDialog(); });
  const hiddenMode = brandUI.tag === "_hidden";
  $("#brand-select-shown").hidden = hiddenMode;
  $("#brand-clear-shown").hidden = hiddenMode;
  if (hiddenMode) { renderHiddenBrands(); return; }
  const matched = S.brands.filter((b) => brandMatches(b, brandUI.text, brandUI.tag));
  renderInitialFilter($("#brand-initials"), matched);
  $("#brand-sort").value = brandUI.sort;
  const shown = sortBrands(brandUI.initial ? matched.filter((b) => brandInitials(b).has(brandUI.initial)) : matched, brandUI.sort);
  $("#brand-shown").textContent = brandUI.message || `${shown.length}ブランド`;
  brandUI.message = "";
  const list = $("#brand-options");
  list.replaceChildren(...shown.map((b) => {
    const input = el("input", { type: "checkbox", value: b.name });
    input.checked = brandUI.draft.has(b.name);
    input.addEventListener("change", () => {
      if (input.checked) brandUI.draft.add(b.name); else brandUI.draft.delete(b.name);
      renderBrandDraft();
    });
    const ja = (b.aliases || []).find((a) => /[぀-ヿ一-龯]/.test(a));
    return el("li", { class: "brand-option" },
      el("label", {}, input,
        el("span", { class: "brand-option-name" }, b.name, ja ? el("span", { class: "brand-option-alias" }, ja) : null),
        el("span", { class: "brand-option-count" }, `${b.count.toLocaleString()}件`)),
      favStar(b.name, () => { if (brandUI.tag === "_fav") renderBrandDialog(); }),
      hideBrandButton(b.name, hideBrand, "link-btn brand-hide-btn"));
  }));
  if (!shown.length) list.append(el("li", { class: "hint" }, "該当するブランドがありません"));
  renderBrandDraft();
}

// ================================================================= 非表示ブランド
// 保存先はこのブラウザ（core.js の hiddenBrands）。検索の API に exclude_brand で送って除く
function hiddenStatusText(h) {
  const b = S.brandByName.get(h.name);
  const n = b && b.count ? `${b.count.toLocaleString()}件を検索から外しています` : "検索から外しています";
  return h.hidden_at ? `${n}（${new Date(h.hidden_at).toLocaleDateString("ja-JP")}〜）` : n;
}

function renderHiddenBrands() {
  $("#brand-shown").textContent = brandUI.message || `非表示中 ${S.hiddenBrands.length}ブランド（このブラウザだけ。検索・一覧に出しません）`;
  brandUI.message = "";
  $("#brand-options").replaceChildren(...S.hiddenBrands.map((h) => el("li", { class: "brand-option" },
    el("span", { class: "brand-option-name hidden-brand-name" }, h.name,
      el("span", { class: "brand-option-alias" }, hiddenStatusText(h))),
    el("button", {
      type: "button", class: "link-btn", "aria-label": `${h.name} を表示に戻す`,
      onclick: () => unhideBrand(h.name),
    }, "表示に戻す"))));
  renderBrandDraft();
}

function refreshBrandDialog(message) {
  if (!$("#brand-dialog").open) return;
  brandUI.message = message;
  renderBrandDialog();
}

function removeBrandEverywhere(name) {
  brandUI.draft.delete(name);
  S.draftBrands.delete(name);
  for (const names of S.tagBrands.values()) {
    const i = names.indexOf(name);
    if (i >= 0) names.splice(i, 1);
  }
  if (S.query && S.query.brands.has(name)) {
    const q = cloneQuery(S.query);
    q.brands.delete(name);
    S.query = q;
  }
}

async function hideBrand(name) {
  let item;
  try {
    item = await hiddenBrands.hide(name);
  } catch (e) {
    const msg = `${name} をブランド非表示にできませんでした（${e.message}）`;
    showToast(msg);
    refreshBrandDialog(msg);
    return;
  }
  const b = S.brandByName.get(name);
  S.brands = S.brands.filter((x) => x.name !== name);
  S.hiddenBrands = [item, ...S.hiddenBrands.filter((h) => h.name !== name)];
  if (b) b.hidden = true;
  const wasSelected = !!S.query?.brands.has(name);
  removeBrandEverywhere(name);
  renderSelectedBrands($("#selected-brands"), S.draftBrands, () => onFormChange(true));
  showToast(`${name} をブランド非表示にしました`, { label: "元に戻す", run: () => unhideBrand(name) });
  refreshBrandDialog(`${name} をブランド非表示にしました`);
  // 条件にそのブランドが入っていたら検索し直す（URL のブランドも消す）。
  // そうでなければ、読み込み済みのカードをその場で外す（スクロール位置を動かさない）
  if (wasSelected || !S.res) applyQuery(S.query);
  else dropBrandFromResults(name);
}

// 読み込み済みの一覧から、そのブランドのカードを外す。続きの読み込み位置と件数も合わせる
function dropBrandFromResults(name) {
  for (const verdict of ["match", "unknown"]) {
    const bucket = S.res[verdict];
    const keep = bucket.items.filter((p) => p.master_brand !== name);
    const n = bucket.items.length - keep.length;
    if (!n) continue;
    bucket.items = keep;
    bucket.next = Math.max(1, bucket.next - n);  // サーバー側の並びも n 件前に詰まる
    const grid = verdict === "match" ? $("#results") : $("#unknown-results");
    for (const c of $$(".card[data-brand]", grid)) if (c.dataset.brand === name) c.remove();
  }
  refreshCounts();
}

// 件数だけ読み直す（1件だけ取る）。一覧は動かさない
async function refreshCounts() {
  const seq = S.seq;
  const params = queryToParams(S.query, { forApi: true });
  params.set("results", "1");
  hiddenBrands.apply(params);
  try {
    const data = await getJSON(`/api/search?${params}`);
    if (seq !== S.seq) return;
    S.res.counts = data.counts;
    S.res.match.total = data.counts.match;
    S.res.unknown.total = data.counts.unknown;
    $("#more-button").hidden = S.res.match.next > S.res.match.total;
    renderSummary();
  } catch { /* 件数は次の検索で直る */ }
}

async function unhideBrand(name) {
  try {
    await hiddenBrands.unhide(name);
  } catch (e) {
    const msg = `${name} を表示に戻せませんでした（${e.message}）`;
    showToast(msg);
    refreshBrandDialog(msg);
    return;
  }
  S.hiddenBrands = S.hiddenBrands.filter((h) => h.name !== name);
  const b = S.brandByName.get(name);
  if (b && b.hidden) {
    b.hidden = false;
    if (b.count > 0) S.brands = [...S.brands, b].sort((x, y) => S.order.get(x.name) - S.order.get(y.name));
    b.tags.forEach((t) => { const names = S.tagBrands.get(t); if (names && !names.includes(name)) names.push(name); });
  }
  showToast(`${name} を表示に戻しました`);
  refreshBrandDialog(`${name} を表示に戻しました`);
  applyQuery(S.query);  // すぐ一覧に戻る（商品は消していない）
}

function renderBrandDraft() {
  renderSelectedBrands($("#brand-draft"), brandUI.draft, () => {
    for (const input of $$("#brand-options input")) input.checked = brandUI.draft.has(input.value);
  });
  // 同じブランドが複数のタグにあっても、選択は1つの Set なので表示がそろう
  for (const input of $$("#brand-options input")) input.checked = brandUI.draft.has(input.value);
}

function openBrandDialog() {
  brandUI.draft = new Set(S.draftBrands);
  brandUI.text = "";
  brandUI.initial = "";
  $("#brand-search").value = "";
  renderBrandDialog();
  openModal($("#brand-dialog"));
  $("#brand-search").focus();
}

function applyBrandDialog() {
  if (splitBrands(brandUI.draft).names.length > MAX_BRANDS) {
    $("#brand-shown").textContent = `個別に選べるのは${MAX_BRANDS}ブランドまでです（タグごとの選択は上限なし）`;
    return;
  }
  S.draftBrands = new Set(brandUI.draft);
  $("#brand-dialog").close();
  renderSelectedBrands($("#selected-brands"), S.draftBrands, () => onFormChange(true));
  onFormChange(true);
}


// ================================================================= 商品カード
// 実寸条件に合ったサイズと、その実寸
function fitText(p, sizes) {
  if (!sizes || !sizes.length) return "";
  const keys = Object.keys(MEASURES).filter((k) => S.query.measures[`${k}_min`] || S.query.measures[`${k}_max`]);
  const m = (p.measurements || []).find((x) => x.size === sizes[0]);
  const vals = m ? keys.map((k) => `${MEASURES[k][1]}${m[MEASURES[k][0]]}`).join("・") : "";
  return `一致: ${sizes[0]}${vals ? `（${vals}）` : ""}${sizes.length > 1 ? ` ほか${sizes.length - 1}サイズ` : ""}`;
}

function searchCard(p, bucket, verdict) {
  const sizes = bucket.sizes[productKey(p)];
  return productCard(p, {
    group: bucket.groups[productKey(p)],
    fit: fitText(p, sizes),
    fitSizes: sizes,
    // 強調するサイズ: サーバーが同じバリエーションで判定したサイズ（色×サイズの在庫と突き合わせ
    // られる商品）。突き合わせられない商品は、実寸の条件に合ったサイズだけ
    hitSizes: bucket.hits[productKey(p)]
      ? new Set(bucket.hits[productKey(p)])
      : hitSizeSet(p, { fitSizes: sizes || [] }),
    flags: verdict === "unknown" ? ["判定不可"] : [],
    features: S.query.blends,
    onHideBrand: (name) => hideBrand(name),
    // 素材・生地のタグ（コットン・リップストップなど）を押すと、その条件で絞り込む
    onTag: (t) => {
      const q = cloneQuery(S.query);
      // 生産国は選択肢にない国なら「その他」で絞る
      if (t.kind === "origin") q.origins = [S.originById.has(t.value) ? t.value : "other"];
      else if (t.kind === "blend") q.blends = [t.value];
      else q[t.kind] = t.value;
      applyQuery(q);
      window.scrollTo({ top: 0, behavior: "smooth" });
    },
    onBrand: (name) => {
      const q = cloneQuery(S.query);
      q.q = "";
      q.brands = new Set([name]);
      applyQuery(q);
      window.scrollTo({ top: 0, behavior: "smooth" });
    },
  });
}

// ================================================================= 一覧に戻ったときの復元（読み込み済みの件数・スクロール位置）
function saveRestore() {
  if (!S.res) return;
  const data = {
    url: location.pathname + location.search,
    count: S.res.match.items.length,
    unknown: !$("#unknown-results").hidden ? S.res.unknown.items.length : 0,
    y: window.scrollY,
  };
  try { sessionStorage.setItem(RESTORE_KEY, JSON.stringify(data)); } catch { /* 保存できない環境 */ }
}

function takeRestore() {
  let data = null;
  try { data = JSON.parse(sessionStorage.getItem(RESTORE_KEY)); } catch { /* なし */ }
  const nav = performance.getEntriesByType("navigation")[0];
  if (!data || data.url !== location.pathname + location.search) return null;
  if (nav && nav.type !== "back_forward" && nav.type !== "reload") return null;
  return data;
}

// ================================================================= URL → 画面
function route({ restore = null } = {}) {
  const params = new URLSearchParams(location.search);
  const item = params.get("item");
  if (item && /^[A-Za-z0-9_-]+$/.test(item)) {  // 以前の共有URL（?item=）は商品ページへ
    location.replace(`/products/yahoo/${encodeURIComponent(item)}`);
    return;
  }
  const q = paramsToQuery(params);
  if (S.query && queryKey(q) === queryKey(S.query)) return;
  S.query = q;
  refreshCategoryCounts(q.gender);
  writeForm(q);
  renderActiveChips();
  if (!restore) { runSearch("match"); return; }
  const scroll = () => window.scrollTo(0, restore.y);
  // 判定不可の一覧を開いていたら、その件数も読み直してからスクロールする
  const afterMatch = restore.unknown > 0 ? () => openUnknown({ target: restore.unknown, onDone: scroll }) : scroll;
  runSearch("match", { target: restore.count > PAGE_SIZE ? restore.count : 0, onDone: afterMatch });
}

// ================================================================= 初期化
async function loadOptions() {
  try {
    const data = await getJSON("/api/options");
    const hiddenNames = new Set(hiddenBrands.names());
    S.tagNames = data.groups || {};
    const all = data.brands.map((b) => ({ ...b, hidden: hiddenNames.has(b.name), tags: b.tags && b.tags.length ? b.tags : (b.group ? [b.group] : []) }));
    S.order = new Map(all.map((b, i) => [b.name, i]));
    S.brandByName = new Map(all.map((b) => [b.name, b]));
    // 掲載中の商品がないブランドは選んでも0件なので、選択肢に出さない（URL で来たものは条件に残す）
    S.brands = all.filter((b) => !b.hidden && b.count > 0);
    const tagSet = new Set(Object.keys(S.tagNames));
    S.brands.forEach((b) => b.tags.forEach((t) => tagSet.add(t)));
    S.tags = [...tagSet];
    S.tagBrands = new Map(S.tags.map((t) => [t, S.brands.filter((b) => b.tags.includes(t)).map((b) => b.name)]));
    S.shops = data.shops;
    renderColorChips(data.colors || []);
    renderOriginChips(data.origins || []);
    S.stockSizes = data.stock_sizes || {};
    S.hiddenBrands = await hiddenBrands.list();
    const shopSel = $("#shop-select");
    // 取得元ごとにまとめて並べる（カラーミー・Shopify の店も選べる）
    for (const [platform, label] of [["yahoo", "Yahoo!ショッピング"], ["colorme", "ブランド・セレクトショップ（カラーミー）"], ["shopify", "ブランド・セレクトショップ（Shopify）"]]) {
      const list = data.shops.filter((s) => (s.platform || "yahoo") === platform);
      if (!list.length) continue;
      shopSel.append(el("optgroup", { label }, ...list.map((s) =>
        el("option", { value: s.seller_id }, s.count ? `${s.name}（${s.count.toLocaleString()}）` : s.name))));
    }
  } catch (e) {
    showNotice(`ブランド・ショップの選択肢を読み込めませんでした（${e.message}）`, () => location.reload());
  }
  try {
    const g = new URLSearchParams(location.search).get("gender");
    countsGender = g === "all" ? "" : (g === "women" ? "women" : "men");
    S.categories = await getJSON(categoriesUrl(countsGender));
  } catch { S.categories = []; }
  for (const g of S.categories) {
    S.categoryById.set(g.id, g);
    g.children.forEach((c) => S.categoryById.set(c.id, c));
    $("#category-group").append(el("option", { value: g.id }, categoryLabel(g)));
  }
  $("#category-group").disabled = !S.categories.length;
  for (const [k, v] of Object.entries(MATERIALS)) $("#material-select").append(el("option", { value: k }, v));
  // 特徴（素材の組み合わせ）は生産国と同じチェックボックス（複数はどれか）
  // 軸（素材の組み合わせ・生地の名前・首元 …）ごとに見出しを付ける
  const chip = (v) => el("label", { class: "check-item" },
    el("input", { type: "checkbox", name: "blend", value: v }), el("span", {}, v));
  $("#blend-chips").replaceChildren(...FEATURE_AXES.filter((a) => a.labels.length).flatMap((a) =>
    [el("p", { class: "check-group-title" }, a.name), ...a.labels.map(chip)]));
  $("#blend-field").hidden = !FEATURES.length;
  for (const [k, v] of Object.entries(FABRICS)) $("#fabric-select").append(el("option", { value: k }, v));
}

function setDensity(value) {
  for (const grid of $$(".grid")) grid.dataset.density = value;
  for (const b of $$(".density button")) b.setAttribute("aria-pressed", String(b.dataset.density === value));
  store.set("fs:density", value);
}

// モーダルの中で Tab / Shift+Tab を循環させる（showModal の不活性化に加えた明示的なフォーカストラップ）
function trapFocus(dialog) {
  dialog.addEventListener("keydown", (e) => {
    if (e.key !== "Tab" || !dialog.matches(":modal")) return;
    const items = $$("a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), [tabindex]:not([tabindex='-1'])", dialog)
      .filter((x) => x.offsetParent !== null);
    if (!items.length) return;
    const first = items[0], last = items[items.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  });
}

function bindEvents() {
  $("#keyword-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const q = cloneQuery(S.query || defaultQuery());
    q.q = $("#q").value.trim();
    applyQuery(q);
    $("#q").blur();
  });
  $("#sort-select").addEventListener("change", () => {
    const q = cloneQuery(S.query);
    q.sort = $("#sort-select").value;
    applyQuery(q);
  });

  const form = $("#filter-form");
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    applyQuery(readForm());
    if ($("#filters").matches(":modal")) $("#filters").close();
    $("#results").focus({ preventScroll: true });
    window.scrollTo({ top: 0 });
  });
  form.addEventListener("input", (e) => {
    if (e.target.matches("input[type=number], input[type=text]")) onFormChange(false);
  });
  form.addEventListener("change", (e) => {
    if (e.target.name === "gender") refreshCategoryCounts(e.target.value);
    if (e.target.id === "category-group") {
      fillCategoryDetail(e.target.value);
      syncLengthField(e.target.value, $("#filter-form").elements.pants_length.value);
      renderMeasureFields(e.target.value, readForm().measures);
      renderStockSizeChips(e.target.value, readForm().stock_sizes);
    }
    if (!e.target.matches("input[type=number], input[type=text]")) onFormChange(true);
  });
  // 検索条件をすべて初期値へ（実寸・素材などの詳細条件も含む。キーワードと並び順は残す）
  $("#filters-reset").addEventListener("click", () => {
    const q = defaultQuery();
    q.sort = S.query.sort;
    q.q = S.query.q;
    writeForm(q);
    onFormChange(true);
  });
  for (const tab of $$(".filter-tab")) tab.addEventListener("click", () => toggleFilterPop(tab));
  document.addEventListener("click", (e) => { 
    // 押した部品が描き直されて消えていても判定できるよう、通った経路で見る
    const inside = e.composedPath().some((n) => n instanceof Element && n.matches(".filter-section[data-open]"));
    if (!inside) closeFilterPops();
  });
  document.addEventListener("keydown", (e) => {
    const open = e.key === "Escape" && $(".filter-section[data-open]");
    if (!open) return;
    closeFilterPops();
    $(".filter-tab", open).focus();
  });
  DESKTOP.addEventListener("change", () => closeFilterPops());
  $("#filters-open").addEventListener("click", openFilters);
  $("#filters-close").addEventListener("click", () => $("#filters").close());
  $("#clear-all").addEventListener("click", clearAll);
  $("#save-search").addEventListener("click", toggleSaved);
  // ほかのタブ（お気に入りページなど）で保存・削除したとき
  window.addEventListener("storage", (e) => { if (e.key === "fs:saved-searches") renderSaved(); });
  $("#more-button").addEventListener("click", () => runSearch("match", { append: true }));
  $("#unknown-more").addEventListener("click", () => runSearch("unknown", { append: true }));
  autoLoadMore($("#more-button"));
  autoLoadMore($("#unknown-more"));
  $("#unknown-toggle").addEventListener("click", () => toggleUnknown());

  $("#brand-open").addEventListener("click", openBrandDialog);
  const sortSel = $("#brand-sort");
  sortSel.replaceChildren(...BRAND_SORTS.map(([v, label]) => el("option", { value: v }, label)));
  sortSel.addEventListener("change", () => { brandUI.sort = sortSel.value; localStorage.setItem("brandSort", sortSel.value); renderBrandDialog(); });
  $("#brand-search").addEventListener("input", debounce(() => { brandUI.text = norm($("#brand-search").value); renderBrandDialog(); }, 120));
  $("#brand-select-shown").addEventListener("click", () => {
    S.brands.filter((b) => brandMatches(b, brandUI.text, brandUI.tag)).forEach((b) => brandUI.draft.add(b.name));
    renderBrandDraft();
  });
  $("#brand-clear-shown").addEventListener("click", () => {
    S.brands.filter((b) => brandMatches(b, brandUI.text, brandUI.tag)).forEach((b) => brandUI.draft.delete(b.name));
    renderBrandDraft();
  });
  $("#brand-clear").addEventListener("click", () => { brandUI.draft.clear(); renderBrandDraft(); });
  $("#brand-apply").addEventListener("click", applyBrandDialog);

  for (const d of $$("dialog")) {
    d.addEventListener("close", onModalClosed);
    trapFocus(d);
    for (const btn of $$("[data-close]", d)) btn.addEventListener("click", () => d.close());
  }
  // 背景（ダイアログの外側）をクリックしたら閉じる
  for (const id of ["#brand-dialog", "#filters"]) {
    $(id).addEventListener("click", (e) => {
      const d = e.currentTarget;
      if (e.target === d && d.matches(":modal")) d.close();
    });
  }
  // 下部ナビの「検索」は、検索画面ではドロワーを開く
  $("#nav-search").addEventListener("click", (e) => { e.preventDefault(); openFilters(); });
  for (const b of $$(".density button")) b.addEventListener("click", () => setDensity(b.dataset.density));
  window.addEventListener("popstate", () => route());
  window.addEventListener("pagehide", saveRestore);
  window.addEventListener("pageshow", (e) => { if (e.persisted) refreshFavButtons(); });  // bfcache から戻ったとき
  document.addEventListener("click", (e) => {
    const a = e.target.closest(".card a[href^='/products/']");
    if (!a) return;
    saveRestore();
    // 商品ページの「一覧に戻る」用（Referrer-Policy: no-referrer なので referrer は使えない）
    try { sessionStorage.setItem("fs:came-from", JSON.stringify({ to: new URL(a.href).pathname, from: location.pathname + location.search })); } catch { /* 保存できない環境 */ }
  });
  DESKTOP.addEventListener("change", syncFilterMode);
}

async function init() {
  if ("scrollRestoration" in history) history.scrollRestoration = "manual";
  initChrome();
  bindEvents();
  const saved = store.get("fs:density", "2");
  setDensity(["1", "2", "3"].includes(saved) ? saved : "2");
  await loadOptions();
  route({ restore: takeRestore() });
  syncFilterMode();
}

init();
