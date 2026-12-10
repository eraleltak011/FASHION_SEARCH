"use strict";

// 服検索の画面。保存済みデータの API（/api/search など）だけを呼ぶ。Yahoo! API は呼ばない。
// - DOM は textContent で組み立てる（innerHTML は使わない）。リンクと画像は https のみ。
// - 検索条件は1つの状態（S.query）で持ち、URL のクエリと相互に変換する（再読み込み・戻る・共有）。
// - ブランドの選択はマスタの正式名（ブランド共通ID）をキーにした1つの Set で持つ。

// ================================================================= 定数
const MATERIALS = {
  cotton: "コットン", nylon: "ナイロン", polyester: "ポリエステル", wool: "ウール",
  linen: "リネン", polyurethane: "ポリウレタン", rayon: "レーヨン", acrylic: "アクリル",
  cupro: "キュプラ", silk: "シルク",
};
const FABRICS = {
  ripstop: "リップストップ", twill: "ツイル", oxford: "オックスフォード", satin: "サテン",
  jersey: "ジャージー", french_terry: "裏毛", brushed_back: "裏起毛", weather: "ウェザー",
  denim: "デニム", corduroy: "コーデュロイ", seersucker: "シアサッカー", taffeta: "タフタ",
  grosgrain: "グログラン",
};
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
const TABLE_COLUMNS = [
  ["waist_cm", "ウエスト"], ["rise_cm", "股上"], ["inseam_cm", "股下"], ["thigh_width_cm", "わたり"],
  ["hem_width_cm", "裾幅"], ["length_cm", "丈"], ["chest_width_cm", "身幅"], ["shoulder_cm", "肩幅"],
  ["sleeve_cm", "袖丈"],
];
const PAGE_SIZE = 30;
const MAX_BRANDS = 100;  // タグにまとめられない個別ブランドの上限（URL の長さ対策）
const FAV_LIMIT = 200;
const PLATFORM = "Yahoo!ショッピング";  // 現在の取得元（将来、楽天などが増えたら商品ごとに持つ）
const DESKTOP = window.matchMedia("(min-width: 1024px)");

// ================================================================= 状態
const S = {
  brands: [], brandByName: new Map(), tags: [], tagNames: {}, tagBrands: new Map(), shops: [],
  categories: [], categoryById: new Map(),
  query: null,  // 適用中の検索条件
  draftBrands: new Set(),  // 検索条件フォームで編集中のブランド
  seq: 0,
  res: null,
  previewCtrl: null,
  scroll: {},
  view: "search",
  detailPushed: false,
};

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children) if (c !== null && c !== undefined) node.append(c);
  return node;
}

const isHttps = (url) => { try { return new URL(url).protocol === "https:"; } catch { return false; } };
const yen = (v) => (typeof v === "number" ? `¥${v.toLocaleString()}` : "価格不明");
const fmtDate = (s) => (s ? new Date(s).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "不明");
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

// 検索用の正規化（全角半角・大小・ひらがな/カタカナ・記号の違いを無視）
function norm(s) {
  return (s || "").normalize("NFKC").toLowerCase()
    .replace(/[ぁ-ゖ]/g, (c) => String.fromCharCode(c.charCodeAt(0) + 0x60))
    .replace(/[\s・.\-_/'’&]/g, "");
}

// ================================================================= お気に入り（この端末のみ）
const store = {
  get(key, fallback) {
    try { const v = JSON.parse(localStorage.getItem(key)); return v ?? fallback; } catch { return fallback; }
  },
  set(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* 保存できない環境 */ } },
};
const fav = {
  items: () => store.get("fs:fav-items", []),
  brands: () => store.get("fs:fav-brands", []),
  hasItem: (id) => fav.items().includes(id),
  hasBrand: (name) => fav.brands().includes(name),
  toggleItem(id) {
    const list = fav.items();
    const i = list.indexOf(id);
    if (i >= 0) list.splice(i, 1); else list.unshift(id);
    store.set("fs:fav-items", list.slice(0, FAV_LIMIT));
    updateFavCount();
    return i < 0;
  },
  toggleBrand(name) {
    const list = fav.brands();
    const i = list.indexOf(name);
    if (i >= 0) list.splice(i, 1); else list.push(name);
    store.set("fs:fav-brands", list);
    return i < 0;
  },
};

function updateFavCount() {
  const n = fav.items().length;
  for (const badge of $$("[data-fav-count]")) { badge.hidden = !n; badge.textContent = String(n); }
}

// ================================================================= API
async function getJSON(url, signal) {
  let res;
  try {
    res = await fetch(url, { signal });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new Error("通信できませんでした。接続を確認して再試行してください。");
  }
  let body = null;
  try { body = await res.json(); } catch { /* 本文なし */ }
  if (!res.ok) {
    if (res.status === 503) throw new Error("データベースに接続できません。時間をおいて再試行してください。");
    if (body && typeof body.detail === "string") throw new Error(body.detail);
    if (res.status === 422) throw new Error("検索条件の値が正しくありません（数値の範囲などを確認してください）。");
    throw new Error(`読み込めませんでした（${res.status}）`);
  }
  return body;
}

// ================================================================= 検索条件 ⇔ URL
function defaultQuery() {
  return {
    q: "", gender: "men", category: "", brands: new Set(), brand_unknown: false,
    price_from: "", price_to: "", sale: "", material: "", fabric: "", color: "", measures: {},
    seller_id: "", condition: "new", in_stock: true, grouped: true, sort: "new",
  };
}

function cloneQuery(q) { return { ...q, brands: new Set(q.brands), measures: { ...q.measures } }; }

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
  if (q.brand_unknown) p.set("brand_unknown", "true");
  if (q.category) p.set("category", q.category);
  if (forApi) { if (q.gender) p.set("gender", q.gender); } else if (q.gender !== "men") p.set("gender", q.gender || "all");
  for (const k of ["price_from", "price_to", "sale", "material", "fabric", "color", "seller_id"]) {
    if (q[k]) p.set(k, q[k]);
  }
  for (const [k, v] of Object.entries(q.measures)) if (v !== "" && v !== null) p.set(k, v);
  if (forApi) { if (q.condition) p.set("condition", q.condition); } else if (q.condition !== "new") p.set("condition", q.condition || "any");
  if (forApi) { if (q.in_stock) p.set("in_stock", "true"); } else if (!q.in_stock) p.set("in_stock", "false");
  if (!q.grouped) p.set("grouped", "false");
  if (q.sort !== "new") p.set("sort", q.sort);
  return p;
}

function paramsToQuery(p) {
  const q = defaultQuery();
  q.q = (p.get("q") || "").slice(0, 100);
  for (const tag of p.getAll("brand_tag")) (S.tagBrands.get(tag) || []).forEach((n) => q.brands.add(n));
  for (const name of p.getAll("brand")) if (name) q.brands.add(name);
  q.brand_unknown = p.get("brand_unknown") === "true";
  q.category = S.categoryById.has(p.get("category")) ? p.get("category") : "";
  const g = p.get("gender");
  q.gender = g === "all" ? "" : (g === "women" ? "women" : "men");
  for (const k of ["price_from", "price_to", "sale", "material", "fabric", "color", "seller_id"]) q[k] = p.get(k) || "";
  for (const key of measureKeys(q.category)) {
    for (const suffix of ["_min", "_max"]) {
      const v = p.get(key + suffix);
      if (v && Number.isFinite(Number(v))) q.measures[key + suffix] = v;
    }
  }
  const c = p.get("condition");
  q.condition = c === "any" ? "" : (c === "used" ? "used" : "new");
  q.in_stock = p.get("in_stock") !== "false";
  q.grouped = p.get("grouped") !== "false";
  const sort = p.get("sort");
  if ([...$("#sort-select").options].some((o) => o.value === sort)) q.sort = sort;
  return q;
}

const queryKey = (q) => queryToParams(q).toString();
const hasRefinement = (q) => Boolean(q.material || q.fabric || q.color || Object.keys(q.measures).length);

// ================================================================= カテゴリ・実寸
function topCategory(id) {
  if (!id) return "";
  for (const g of S.categories) {
    if (g.id === id || g.children.some((c) => c.id === id)) return g.id;
  }
  return "";
}

function measureKeys(category) { return MEASURE_SETS[topCategory(category)] || []; }

function categoryLabel(n) { return n.count ? `${n.name}（${n.count.toLocaleString()}）` : n.name; }

function fillCategoryDetail(groupId, selected = "") {
  const sel = $("#category-detail");
  const group = S.categories.find((g) => g.id === groupId);
  sel.replaceChildren(el("option", { value: "" }, "すべて"));
  for (const c of group ? group.children : []) sel.append(el("option", { value: c.id }, categoryLabel(c)));
  sel.disabled = !group || !group.children.length;
  sel.value = selected;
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

// ================================================================= フォーム ⇔ 状態
function writeForm(q) {
  const f = $("#filter-form");
  f.elements.gender.value = q.gender;
  const top = topCategory(q.category);
  $("#category-group").value = top;
  fillCategoryDetail(top, q.category !== top ? q.category : "");
  renderMeasureFields(q.category, q.measures);
  for (const k of ["price_from", "price_to", "sale", "material", "fabric", "color", "seller_id", "condition"]) {
    f.elements[k].value = q[k];
  }
  f.elements.brand_unknown.checked = q.brand_unknown;
  f.elements.in_stock.checked = q.in_stock;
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
  q.category = $("#category-detail").value || $("#category-group").value || "";
  for (const k of ["price_from", "price_to", "sale", "material", "fabric", "seller_id", "condition"]) q[k] = f.elements[k].value.trim();
  q.color = f.elements.color.value.trim();
  q.brand_unknown = f.elements.brand_unknown.checked;
  q.in_stock = f.elements.in_stock.checked;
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
  if (q.brand_unknown) add("ブランド未登録", (x) => { x.brand_unknown = false; });
  if (q.category) add(S.categoryById.get(q.category)?.name || q.category, (x) => { x.category = ""; x.measures = {}; });
  if (q.gender !== "men") add(q.gender === "women" ? "レディース" : "性別すべて", (x) => { x.gender = "men"; });
  for (const [key, [, label]] of Object.entries(MEASURES)) {
    const lo = q.measures[`${key}_min`], hi = q.measures[`${key}_max`];
    if (lo || hi) add(`${label} ${lo || ""}〜${hi || ""}cm`, (x) => { delete x.measures[`${key}_min`]; delete x.measures[`${key}_max`]; });
  }
  if (q.material) add(MATERIALS[q.material] || q.material, (x) => { x.material = ""; });
  if (q.fabric) add(FABRICS[q.fabric] || q.fabric, (x) => { x.fabric = ""; });
  if (q.color) add(`カラー: ${q.color}`, (x) => { x.color = ""; });
  if (q.price_from || q.price_to) add(`${q.price_from ? yen(Number(q.price_from)) : ""}〜${q.price_to ? yen(Number(q.price_to)) : ""}`, (x) => { x.price_from = ""; x.price_to = ""; });
  if (q.sale) add(q.sale === "price" ? "値引きあり" : "SALE表記を含む", (x) => { x.sale = ""; });
  if (q.seller_id) add(S.shops.find((s) => s.seller_id === q.seller_id)?.name || q.seller_id, (x) => { x.seller_id = ""; });
  if (q.condition !== "new") add(q.condition === "used" ? "中古" : "新品・中古", (x) => { x.condition = "new"; });
  if (!q.in_stock) add("在庫なしも表示", (x) => { x.in_stock = true; });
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
  const badge = $("#filter-count");
  badge.hidden = !conds.length;
  badge.textContent = String(conds.length);
}

function resultsHeading(q) {
  const names = [...q.brands];
  if (names.length === 1) return names[0];
  if (q.q) return `「${q.q}」の検索結果`;
  if (q.category) return S.categoryById.get(q.category)?.name || "検索結果";
  return activeConditions(q).length ? "検索結果" : "新着アイテム";
}

// ================================================================= 検索の実行
function freshBucket() { return { items: [], groups: {}, sizes: {}, next: 1, total: 0, ctrl: null, loaded: false }; }

function applyQuery(q, { push = true } = {}) {
  S.query = q;
  writeForm(q);
  renderActiveChips();
  if (push) {
    const p = queryToParams(q);
    const url = p.toString() ? `/?${p}` : "/";
    if (url !== location.pathname + location.search) history.pushState({}, "", url);
  }
  showView("search");
  runSearch("match");
}

async function runSearch(verdict, { append = false } = {}) {
  if (!append && verdict === "match") {
    S.seq += 1;
    if (S.res) { S.res.match.ctrl?.abort(); S.res.unknown.ctrl?.abort(); }
    S.res = { match: freshBucket(), unknown: freshBucket(), counts: { match: 0, unknown: 0 }, latest: null };
    resetUnknownSection();
    renderSkeleton($("#results"));
    $("#results-heading").textContent = resultsHeading(S.query);
    $("#results-count").textContent = "検索中…";
  }
  const seq = S.seq;
  const bucket = S.res[verdict];
  bucket.ctrl?.abort();
  const ctrl = new AbortController();
  bucket.ctrl = ctrl;
  const params = queryToParams(S.query, { forApi: true });
  params.set("verdict", verdict);
  params.set("start", String(bucket.next));
  params.set("results", String(PAGE_SIZE));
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
    bucket.items.push(...data.products);
    Object.assign(bucket.groups, data.groups || {});
    Object.assign(bucket.sizes, data.matched_sizes || {});
    bucket.total = data.total;
    bucket.next += data.returned;
    const ctx = { groups: bucket.groups, sizes: bucket.sizes, query: S.query, verdict };
    for (const p of data.products) grid.append(renderCard(p, ctx));
    more.hidden = bucket.next > bucket.total;
    if (verdict === "match") renderSummary();
    else $("#unknown-toggle").textContent = "閉じる";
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
  const label = $("#freshness");
  if (!S.res.latest) { label.textContent = ""; return; }
  const minutes = Math.max(0, Math.round((Date.now() - new Date(S.res.latest).getTime()) / 60000));
  const age = minutes < 1 ? "1分以内" : minutes < 60 ? `${minutes}分前`
    : minutes < 2880 ? `${Math.round(minutes / 60)}時間前` : `${Math.round(minutes / 1440)}日前`;
  label.textContent = `価格・在庫は取得時点の情報です（最新の取得: ${age}）`;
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

function renderSkeleton(grid) {
  grid.replaceChildren(...Array.from({ length: 6 }, () => el("div", { class: "card skeleton", "aria-hidden": "true" },
    el("div", { class: "sk-media" }), el("div", { class: "sk-line" }), el("div", { class: "sk-line short" }))));
}

function resetUnknownSection() {
  $("#unknown-section").hidden = true;
  $("#unknown-results").hidden = true;
  $("#unknown-results").replaceChildren();
  $("#unknown-more").hidden = true;
  $("#unknown-toggle").setAttribute("aria-expanded", "false");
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

// ================================================================= 商品カード
// Yahoo!ショッピングの画像URLは /i/<サイズ記号>/... で、記号を変えると別サイズになる
// （2026-12-10 実測: g=146px, j=300px, l=600px。仕様書には記載なし）。保存済みのURLから大きい画像を表示する。
function largeImageUrl(url) {
  try {
    const u = new URL(url);
    if (u.hostname !== "item-shopping.c.yimg.jp") return url;
    u.pathname = u.pathname.replace(/^\/i\/[a-z]\//, "/i/l/");
    return u.toString();
  } catch { return url; }
}

function productImage(p, { large = true } = {}) {
  const placeholder = () => el("span", { class: "img-placeholder" }, "NO IMAGE");
  if (!p.image_url || !isHttps(p.image_url)) return placeholder();
  const img = el("img", {
    src: large ? largeImageUrl(p.image_url) : p.image_url, alt: p.product_name || "",
    loading: "lazy", decoding: "async", referrerpolicy: "no-referrer",
  });
  let fallback = large;  // 大きい画像がなければ1回だけ元のURLに戻し、それも失敗したら代わりの表示
  img.addEventListener("error", () => {
    if (fallback) { fallback = false; img.src = p.image_url; } else img.replaceWith(placeholder());
  });
  return img;
}

function detailHref(id) {
  const p = queryToParams(S.query || defaultQuery());
  p.set("item", id);
  return `/?${p}`;
}

function brandButton(p) {
  const name = p.master_brand || (p.brand && p.brand !== "ブランド登録なし" ? p.brand : null);
  if (!name) return el("span", { class: "muted" }, "ブランド不明");
  if (!p.master_brand && !Number.isInteger(p.brand_id)) return el("span", {}, name);
  return el("button", {
    type: "button", class: "brand-link",
    onclick: () => {
      closeDetailSilently();
      const q = cloneQuery(S.query || defaultQuery());
      q.q = "";
      q.brand_unknown = false;
      q.brands = new Set([p.master_brand || name]);
      applyQuery(q);
      window.scrollTo({ top: 0, behavior: "smooth" });
    },
  }, name);
}

function activeSale(p) {
  const s = p.sale;
  if (!s || (s.period_end && new Date(s.period_end).getTime() < Date.now())) return null;
  return s;
}

function priceNodes(p, { prefix = "" } = {}) {
  const box = el("span", { class: "price" });
  if (typeof p.price !== "number") { box.textContent = "価格不明"; return box; }
  box.append(el("span", { class: "price-now" }, `${prefix}${yen(p.price)}`));
  const s = activeSale(p);
  const was = s && (s.kind === "sale" ? s.regular_price : s.kind === "below_list" ? s.list_price : null);
  if (typeof was === "number" && was > p.price) {
    box.classList.add("on-sale");
    box.append(
      el("s", { class: "price-was" }, el("span", { class: "visually-hidden" }, "元の価格 "), yen(was)),
      el("span", { class: "price-off" }, `${s.discount_rate}%OFF`));
  } else if (s && s.kind === "label_only") {
    box.append(el("span", { class: "price-label" }, "SALE表記"));
  }
  return box;
}

function mainTags(p) {
  const tags = [];
  const mats = [...(p.materials || [])].sort((a, b) => (b.percent ?? -1) - (a.percent ?? -1));
  for (const m of mats) {
    const name = MATERIALS[m.material] || m.material;
    if (!tags.includes(name)) tags.push(name);
    if (tags.length >= 2) break;
  }
  const fabric = (p.fabric_structure || [])[0];
  if (fabric) tags.push(FABRICS[fabric.name] || fabric.name);
  return tags;
}

// 実寸条件に合ったサイズと、その実寸
function fitText(p, ctx) {
  const sizes = ctx.sizes[p.source_product_id];
  if (!sizes || !sizes.length) return "";
  const keys = Object.keys(MEASURES).filter((k) => ctx.query.measures[`${k}_min`] || ctx.query.measures[`${k}_max`]);
  const m = (p.measurements || []).find((x) => x.size === sizes[0]);
  const vals = m ? keys.map((k) => `${MEASURES[k][1]}${m[MEASURES[k][0]]}`).join("・") : "";
  return `一致: ${sizes[0]}${vals ? `（${vals}）` : ""}${sizes.length > 1 ? ` ほか${sizes.length - 1}サイズ` : ""}`;
}

function renderCard(p, ctx) {
  const node = $("#card-template").content.firstElementChild.cloneNode(true);
  const id = p.source_product_id;
  const href = detailHref(id);
  const open = (e) => { e.preventDefault(); openDetail(id, { push: true }); };
  const media = $(".card-image", node);
  media.href = href;
  media.setAttribute("aria-label", `${p.product_name || "商品"}の詳細`);
  media.addEventListener("click", open);
  media.append(productImage(p));
  const flags = [];
  if (p.condition === "used") flags.push("中古");
  if (p.availability && p.availability.item_in_stock === false) flags.push("在庫なし");
  if (ctx.verdict === "unknown") flags.push("判定不可");
  if (flags.length) $(".card-media", node).append(el("span", { class: "card-flags" }, ...flags.map((f) => el("span", { class: "flag" }, f))));

  const favBtn = $(".fav-btn", node);
  const syncFav = () => {
    const on = fav.hasItem(id);
    favBtn.setAttribute("aria-pressed", String(on));
    favBtn.setAttribute("aria-label", on ? "お気に入りから外す" : "お気に入りに追加");
  };
  syncFav();
  favBtn.addEventListener("click", () => { fav.toggleItem(id); syncFav(); });

  $(".card-brand", node).append(brandButton(p));
  const a = $(".card-name a", node);
  a.textContent = p.product_name || "（商品名なし）";
  a.href = href;
  a.addEventListener("click", open);

  const g = ctx.groups ? ctx.groups[id] : null;
  $(".card-price", node).append(priceNodes(p, { prefix: g && g.offers > 1 ? "最安 " : "" }));
  const shopName = (p.shop && p.shop.name) || "ショップ不明";
  const shops = g ? (g.shops || g.offers) : 1;
  $(".card-shop", node).textContent = shops > 1 ? `${shopName} ほか${shops - 1}店` : shopName;
  const tags = mainTags(p);
  $(".card-tags", node).append(...tags.map((t) => el("li", {}, t)));
  $(".card-tags", node).hidden = !tags.length;
  const fit = fitText(p, ctx);
  $(".card-fit", node).textContent = fit;
  $(".card-fit", node).hidden = !fit;
  return node;
}

// ================================================================= 商品詳細
function formatMaterial(m) {
  const name = MATERIALS[m.material] || m.material;
  const pct = m.percent !== null && m.percent !== undefined ? ` ${m.percent}%` : "";
  return `${m.part ? `${m.part}: ` : ""}${name}${pct}`;
}

function measureTable(p, highlight) {
  const rows = p.measurements || [];
  if (!rows.length) return el("p", { class: "muted" }, "サイズ別の実寸は商品ページから読み取れませんでした。");
  const cols = TABLE_COLUMNS.filter(([k]) => rows.some((m) => typeof m[k] === "number"));
  const table = el("table", { class: "measure-table" },
    el("caption", {}, "サイズ別実寸（cm）"),
    el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "サイズ"), ...cols.map(([, l]) => el("th", { scope: "col" }, l)))));
  const body = el("tbody");
  for (const m of rows) {
    const hit = highlight.includes(m.size);
    body.append(el("tr", { class: hit ? "is-match" : null },
      el("th", { scope: "row" }, m.size, hit ? el("span", { class: "visually-hidden" }, "（条件に一致）") : null),
      ...cols.map(([k]) => el("td", {}, typeof m[k] === "number" ? String(m[k]) : "—"))));
  }
  table.append(body);
  const labels = Object.fromEntries(TABLE_COLUMNS);
  const notes = new Set(rows.flatMap((m) => m.notes || []));
  const texts = [...notes].map((n) => {
    const [key, kind = ""] = n.split(":");
    const label = labels[key] || key;
    if (kind.startsWith("range")) return `${label}は伸縮範囲（${kind.replace("range ", "")}）の下限値`;
    if (kind === "circumference") return `${label}は一周の長さ（平置きの幅ではありません）`;
    if (kind === "back") return `${label}は後ろ丈`;
    if (kind === "maybe_flat") return `${label}は平置きの幅の可能性があります`;
    if (kind.startsWith("dropped")) return `${label}の一部の値は不自然なため除きました`;
    return n;
  });
  const wrap = el("div", { class: "table-scroll" }, table);
  return texts.length ? el("div", {}, wrap, el("p", { class: "hint" }, `※ ${texts.join(" / ")}`)) : wrap;
}

function renderDetail(data) {
  const p = data.product;
  const body = $("#detail-body");
  const s = activeSale(p);
  const stock = p.availability?.item_in_stock;
  const stockText = stock === true ? "在庫あり（商品全体）" : stock === false ? "在庫なし" : "在庫不明";
  const favBtn = el("button", { type: "button", class: "btn btn-outline", "aria-pressed": String(fav.hasItem(p.source_product_id)) });
  const syncFav = () => {
    const on = fav.hasItem(p.source_product_id);
    favBtn.setAttribute("aria-pressed", String(on));
    favBtn.textContent = on ? "♥ お気に入り済み" : "♡ お気に入りに追加";
  };
  syncFav();
  favBtn.addEventListener("click", () => { fav.toggleItem(p.source_product_id); syncFav(); refreshCardFavs(); });
  const shopLink = p.product_url && isHttps(p.product_url)
    ? el("a", { class: "btn btn-primary", href: p.product_url, target: "_blank", rel: "noopener noreferrer" }, `${PLATFORM}で見る`)
    : null;

  const attrs = el("dl", { class: "attrs" });
  const addAttr = (label, value, note) => {
    attrs.append(el("dt", {}, label), el("dd", {}, value || el("span", { class: "muted" }, note || "不明")));
  };
  addAttr("型番", p.model_number);
  addAttr("カテゴリ", p.own_category ? p.own_category.path.join(" › ") : null);
  addAttr("素材・混率", (p.materials || []).map(formatMaterial).join("、"), "商品ページから読み取れませんでした");
  addAttr("生地", (p.fabric_structure || []).map((x) => FABRICS[x.name] || x.name).join("、"), "商品ページから読み取れませんでした");
  addAttr("カラー", [...new Set([...(p.colors || [])])].join("、"));
  addAttr("在庫", stockText);

  const highlight = (S.res?.match.sizes[p.source_product_id]) || (S.res?.unknown.sizes[p.source_product_id]) || [];
  const evidences = [
    ...(p.materials || []).map((m) => m.evidence),
    ...(p.fabric_structure || []).map((x) => x.evidence),
    ...(p.measurements || []).map((m) => m.evidence).filter(Boolean),
  ];
  const fieldName = { api_field: "API項目", name: "商品名", headline: "キャッチコピー", description: "商品説明" };
  const evidenceBox = evidences.length
    ? el("details", { class: "evidence" }, el("summary", {}, "抽出の根拠（商品ページの文章）"),
      el("ul", {}, ...evidences.map((e) => el("li", {}, `${fieldName[e.source_field] || e.source_field}: …${e.snippet}…`))))
    : null;

  const offers = data.offers.length > 1 ? data.offers : [];
  const offerTable = offers.length ? el("div", { class: "table-scroll" }, el("table", { class: "offer-table" },
    el("caption", {}, `取扱ショップ（${offers.length}件・安い順）`),
    el("thead", {}, el("tr", {}, ...["ショップ", "販売元", "価格", "在庫", "カラー", "取得"].map((h) => el("th", { scope: "col" }, h)))),
    el("tbody", {}, ...offers.map((o) => {
      const op = o.product;
      const name = (op.shop && op.shop.name) || "ショップ不明";
      const link = op.product_url && isHttps(op.product_url)
        ? el("a", { href: op.product_url, target: "_blank", rel: "noopener noreferrer" }, name) : name;
      const st = op.availability?.item_in_stock;
      return el("tr", { class: op.source_product_id === p.source_product_id ? "is-current" : null },
        el("th", { scope: "row" }, link, op.condition === "used" ? el("span", { class: "flag" }, "中古") : null),
        el("td", {}, PLATFORM), el("td", {}, priceNodes(op)),
        el("td", {}, st === true ? "あり" : st === false ? "なし" : "不明"),
        el("td", {}, (op.colors || []).slice(0, 3).join("・") || "—"), el("td", {}, fmtDate(o.fetched_at)));
    })))) : null;

  body.replaceChildren(el("article", { class: "detail" },
    el("div", { class: "detail-media" }, productImage(p)),
    el("div", { class: "detail-info" },
      el("p", { class: "detail-brand" }, brandButton(p)),
      el("h2", { id: "detail-title", class: "detail-name" }, p.product_name || "（商品名なし）"),
      el("p", { class: "detail-price" }, priceNodes(p)),
      s && s.period_end ? el("p", { class: "hint" }, `セール期間: ${new Date(s.period_end).toLocaleDateString("ja-JP")} まで`) : null,
      el("p", { class: "detail-shop" }, `${(p.shop && p.shop.name) || "ショップ不明"}（${PLATFORM}）`),
      el("div", { class: "detail-actions" }, shopLink, favBtn),
      el("div", { class: "caution" },
        el("p", {}, "サイズ別の在庫は取得できません。表示の在庫は商品全体のもので、すべてのサイズを購入できるとは限りません。"),
        el("p", {}, `価格・在庫は ${fmtDate(data.fetched_at)} 取得時点の情報です。送料は取得していません。`)),
      el("h3", {}, "商品情報"), attrs,
      el("h3", {}, "サイズ別実寸"), measureTable(p, highlight),
      el("p", { class: "hint" }, "実寸・素材・生地は商品説明文からの自動抽出です。購入前に商品ページでご確認ください。"),
      evidenceBox,
      offerTable ? el("h3", {}, "同じ商品の取扱ショップ") : null,
      offerTable,
      offerTable ? el("p", { class: "hint" }, "型番・JANコードなどから同じ商品と判定したものです。カラーやサイズ展開がショップで異なる場合があります。") : null)));
}

async function openDetail(id, { push }) {
  const dialog = $("#detail-dialog");
  if (push) {
    history.pushState({ detail: true }, "", detailHref(id));
    S.detailPushed = true;
  }
  $("#detail-body").replaceChildren(el("p", { class: "muted detail-loading" }, "読み込み中…"));
  if (!dialog.open) openModal(dialog);
  try {
    const data = await getJSON(`/api/products/${encodeURIComponent(id)}`);
    if (new URLSearchParams(location.search).get("item") !== id) return;
    renderDetail(data);
  } catch (e) {
    $("#detail-body").replaceChildren(el("div", { class: "notice" }, el("span", {}, e.message),
      el("button", { type: "button", class: "btn btn-outline", onclick: () => openDetail(id, { push: false }) }, "再試行")));
  }
}

function closeDetail() {
  if (S.detailPushed) {
    S.detailPushed = false;
    history.back();  // popstate で閉じる（一覧の状態・スクロール位置はそのまま）
    return;
  }
  closeDetailSilently();
  const p = new URLSearchParams(location.search);
  p.delete("item");
  history.replaceState({}, "", p.toString() ? `/?${p}` : "/");
}

function closeDetailSilently() {
  const dialog = $("#detail-dialog");
  if (dialog.open) dialog.close();
}

function refreshCardFavs() {
  for (const card of $$(".card")) {
    const link = $(".card-name a", card);
    if (!link) continue;
    const id = new URL(link.href).searchParams.get("item");
    const btn = $(".fav-btn", card);
    const on = fav.hasItem(id);
    btn.setAttribute("aria-pressed", String(on));
    btn.setAttribute("aria-label", on ? "お気に入りから外す" : "お気に入りに追加");
  }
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

function openFilters() {
  const d = $("#filters");
  if (DESKTOP.matches) { $("#q").focus(); return; }
  writeForm(S.query);  // 適用していない変更は捨てる
  updateApplyLabel(null);
  showView("search");
  openModal(d);
  $("#filters-close").focus();
}

const previewCount = debounce(async () => {
  S.previewCtrl?.abort();
  const ctrl = new AbortController();
  S.previewCtrl = ctrl;
  const params = queryToParams(readForm(), { forApi: true });
  params.set("results", "1");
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

const brandUI = { draft: new Set(), tag: "", text: "" };

function brandMatches(b, text, tag) {
  if (tag === "_fav" && !fav.hasBrand(b.name)) return false;
  if (tag && tag !== "_fav" && !b.tags.includes(tag)) return false;
  if (!text) return true;
  return [b.name, ...(b.aliases || [])].some((n) => norm(n).includes(text));
}

function renderTagFilter(box, current, onPick) {
  const entries = [["", "すべて"], ["_fav", "☆ お気に入り"], ...S.tags.map((t) => [t, S.tagNames[t] || t])];
  box.replaceChildren(...entries.map(([value, label]) => el("button", {
    type: "button", class: "chip", "aria-pressed": String(value === current), onclick: () => onPick(value),
  }, label)));
}

function favStar(name, onToggle) {
  const btn = el("button", { type: "button", class: "star-btn" });
  const sync = () => {
    const on = fav.hasBrand(name);
    btn.textContent = on ? "★" : "☆";
    btn.setAttribute("aria-pressed", String(on));
    btn.setAttribute("aria-label", on ? `${name} をお気に入りから外す` : `${name} をお気に入りに追加`);
  };
  sync();
  btn.addEventListener("click", (e) => { e.preventDefault(); fav.toggleBrand(name); sync(); onToggle?.(); });
  return btn;
}

function renderBrandDialog() {
  renderTagFilter($("#brand-tags"), brandUI.tag, (t) => { brandUI.tag = t; renderBrandDialog(); });
  const shown = S.brands.filter((b) => brandMatches(b, brandUI.text, brandUI.tag));
  $("#brand-shown").textContent = `${shown.length}ブランド`;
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
      favStar(b.name, () => { if (brandUI.tag === "_fav") renderBrandDialog(); }));
  }));
  if (!shown.length) list.append(el("li", { class: "hint" }, "該当するブランドがありません"));
  renderBrandDraft();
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

// ================================================================= ブランド発見
const directoryUI = { tag: "", text: "" };

function renderBrandsView() {
  renderTagFilter($("#brands-tags"), directoryUI.tag, (t) => { directoryUI.tag = t; renderBrandsView(); });
  const shown = S.brands.filter((b) => brandMatches(b, directoryUI.text, directoryUI.tag))
    .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
  const list = $("#brands-list");
  list.replaceChildren(...shown.map((b) => {
    const ja = (b.aliases || []).find((a) => /[぀-ヿ一-龯]/.test(a));
    return el("article", { class: "brand-card" },
      el("div", { class: "brand-card-head" },
        el("h2", {}, b.name), favStar(b.name, () => { if (directoryUI.tag === "_fav") renderBrandsView(); })),
      ja ? el("p", { class: "hint" }, ja) : null,
      el("ul", { class: "tag-list" }, ...b.tags.map((t) => el("li", {}, S.tagNames[t] || t))),
      el("button", {
        type: "button", class: "btn btn-outline btn-block", disabled: b.count ? null : true,
        onclick: () => { const q = defaultQuery(); q.brands = new Set([b.name]); applyQuery(q); window.scrollTo(0, 0); },
      }, b.count ? `商品を見る（${b.count.toLocaleString()}件）` : "保存済みの商品なし"));
  }));
  if (!shown.length) list.append(el("p", { class: "hint" }, "該当するブランドがありません"));
}

// ================================================================= お気に入り
async function renderFavoritesView() {
  const brands = fav.brands();
  const bl = $("#fav-brands");
  bl.replaceChildren(...brands.map((name) => el("li", { class: "fav-brand" },
    el("button", { type: "button", class: "chip", onclick: () => { const q = defaultQuery(); q.brands = new Set([name]); applyQuery(q); window.scrollTo(0, 0); } }, name),
    favStar(name, renderFavoritesView))));
  if (!brands.length) bl.append(el("li", { class: "hint" }, "ブランド一覧やブランド選択の ☆ で登録できます"));

  const ids = fav.items();
  const grid = $("#fav-items");
  const expired = $("#fav-expired");
  expired.hidden = true;
  if (!ids.length) { grid.replaceChildren(el("p", { class: "hint empty-state" }, "商品カードの ♡ で登録できます")); return; }
  renderSkeleton(grid);
  try {
    const items = [];
    for (let i = 0; i < ids.length; i += 100) {
      items.push(...await getJSON(`/api/products?ids=${ids.slice(i, i + 100).map(encodeURIComponent).join(",")}`));
    }
    const found = new Set(items.map((x) => x.product.source_product_id));
    const missing = ids.filter((id) => !found.has(id));
    const ctx = { groups: {}, sizes: {}, query: S.query || defaultQuery(), verdict: "match" };
    grid.replaceChildren(...items.map((x) => renderCard(x.product, ctx)));
    if (missing.length) {
      expired.hidden = false;
      expired.replaceChildren(`${missing.length}件は保存期間（7日）を過ぎたため表示できません。`,
        el("button", { type: "button", class: "link-btn", onclick: () => { store.set("fs:fav-items", fav.items().filter((x) => found.has(x))); updateFavCount(); renderFavoritesView(); } }, "お気に入りから外す"));
    }
  } catch (e) {
    grid.replaceChildren(el("div", { class: "notice" }, el("span", {}, e.message),
      el("button", { type: "button", class: "btn btn-outline", onclick: renderFavoritesView }, "再試行")));
  }
}

// ================================================================= 画面の切り替え・URL
function showView(view) {
  if (S.view !== view) S.scroll[S.view] = window.scrollY;
  const changed = S.view !== view;
  S.view = view;
  $("#view-search").hidden = view !== "search";
  $("#view-brands").hidden = view !== "brands";
  $("#view-favorites").hidden = view !== "favorites";
  for (const a of $$("[data-nav], [data-view-link]")) {
    const target = a.dataset.nav || a.dataset.viewLink;
    const current = (target === "home" && view === "search") || target === view;
    if (current) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  if (changed) window.scrollTo(0, S.scroll[view] || 0);
}

function route() {
  const params = new URLSearchParams(location.search);
  const view = ["brands", "favorites"].includes(params.get("view")) ? params.get("view") : "search";
  const item = params.get("item");
  params.delete("item");
  if (view === "search") {
    const q = paramsToQuery(params);
    if (!S.query || queryKey(q) !== queryKey(S.query)) {
      S.query = q;
      writeForm(q);
      renderActiveChips();
      runSearch("match");
    }
    showView("search");
  } else {
    showView(view);
    if (view === "brands") renderBrandsView(); else renderFavoritesView();
  }
  if (item && /^[A-Za-z0-9_-]+$/.test(item)) {
    if ($("#detail-dialog").open) return;
    S.detailPushed = false;
    openDetail(item, { push: false });
  } else {
    S.detailPushed = false;
    closeDetailSilently();
  }
}

function go(url) {
  closeDetailSilently();
  if ($("#filters").matches(":modal")) $("#filters").close();
  history.pushState({}, "", url);
  route();
}

// ================================================================= 初期化
async function loadOptions() {
  try {
    const data = await getJSON("/api/options");
    S.tagNames = data.groups || {};
    S.brands = data.brands.map((b) => ({ ...b, tags: b.tags && b.tags.length ? b.tags : (b.group ? [b.group] : []) }));
    S.brandByName = new Map(S.brands.map((b) => [b.name, b]));
    const tagSet = new Set(Object.keys(S.tagNames));
    S.brands.forEach((b) => b.tags.forEach((t) => tagSet.add(t)));
    S.tags = [...tagSet];
    S.tagBrands = new Map(S.tags.map((t) => [t, S.brands.filter((b) => b.tags.includes(t)).map((b) => b.name)]));
    S.shops = data.shops;
    const shopSel = $("#shop-select");
    for (const s of data.shops) shopSel.append(el("option", { value: s.seller_id }, s.name));
  } catch (e) {
    showNotice(`ブランド・ショップの選択肢を読み込めませんでした（${e.message}）`, () => location.reload());
  }
  try {
    S.categories = await getJSON("/api/categories");
  } catch { S.categories = []; }
  for (const g of S.categories) {
    S.categoryById.set(g.id, g);
    g.children.forEach((c) => S.categoryById.set(c.id, c));
    $("#category-group").append(el("option", { value: g.id }, categoryLabel(g)));
  }
  $("#category-group").disabled = !S.categories.length;
  for (const [k, v] of Object.entries(MATERIALS)) $("#material-select").append(el("option", { value: k }, v));
  for (const [k, v] of Object.entries(FABRICS)) $("#fabric-select").append(el("option", { value: k }, v));
}

function setDensity(value) {
  for (const grid of $$(".grid")) grid.dataset.density = value;
  for (const b of $$(".density button")) b.setAttribute("aria-pressed", String(b.dataset.density === value));
  store.set("fs:density", value);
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
    if (e.target.id === "category-group") {
      fillCategoryDetail(e.target.value);
      renderMeasureFields(e.target.value, readForm().measures);
    } else if (e.target.id === "category-detail") {
      renderMeasureFields(readForm().category, readForm().measures);
    }
    if (!e.target.matches("input[type=number], input[type=text]")) onFormChange(true);
  });
  $("#filters-reset").addEventListener("click", () => {
    const q = defaultQuery();
    q.sort = S.query.sort;
    q.q = S.query.q;
    writeForm(q);
    onFormChange(true);
  });
  $("#filters-open").addEventListener("click", openFilters);
  $("#filters-close").addEventListener("click", () => $("#filters").close());
  $("#clear-all").addEventListener("click", clearAll);
  $("#more-button").addEventListener("click", () => runSearch("match", { append: true }));
  $("#unknown-more").addEventListener("click", () => runSearch("unknown", { append: true }));
  $("#unknown-toggle").addEventListener("click", () => toggleUnknown());

  $("#brand-open").addEventListener("click", openBrandDialog);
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
  $("#brands-search").addEventListener("input", debounce(() => { directoryUI.text = norm($("#brands-search").value); renderBrandsView(); }, 120));

  for (const d of $$("dialog")) {
    d.addEventListener("close", onModalClosed);
    for (const btn of $$("[data-close]", d)) btn.addEventListener("click", () => (d.id === "detail-dialog" ? closeDetail() : d.close()));
  }
  // 詳細は ESC でも「戻る」と同じ扱い（履歴をそろえる）
  $("#detail-dialog").addEventListener("cancel", (e) => { e.preventDefault(); closeDetail(); });
  // 背景（ダイアログの外側）をクリックしたら閉じる
  for (const id of ["#brand-dialog", "#detail-dialog", "#filters"]) {
    $(id).addEventListener("click", (e) => {
      const d = e.currentTarget;
      if (e.target !== d || !d.matches(":modal")) return;
      if (d.id === "detail-dialog") closeDetail(); else d.close();
    });
  }

  for (const a of $$("[data-nav], [data-view-link], #logo-link")) {
    a.addEventListener("click", (e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey) return;
      e.preventDefault();
      const target = a.dataset.nav || a.dataset.viewLink || "home";
      if (target === "search") { if (S.view !== "search") go(`/?${queryToParams(S.query)}`); openFilters(); return; }
      if (target === "home") {
        if (S.view === "search" && !activeConditions(S.query).length) { window.scrollTo({ top: 0, behavior: "smooth" }); return; }
        closeDetailSilently();
        applyQuery(defaultQuery());
        window.scrollTo(0, 0);
        return;
      }
      go(`/?view=${target}`);
    });
  }
  for (const b of $$(".density button")) b.addEventListener("click", () => setDensity(b.dataset.density));
  window.addEventListener("popstate", route);
  DESKTOP.addEventListener("change", syncFilterMode);
}

document.addEventListener("DOMContentLoaded", async () => {
  if ("scrollRestoration" in history) history.scrollRestoration = "manual";
  bindEvents();
  setDensity(["1", "2", "3"].includes(store.get("fs:density", "2")) ? store.get("fs:density", "2") : "2");
  updateFavCount();
  await loadOptions();
  route();
  syncFilterMode();
});
