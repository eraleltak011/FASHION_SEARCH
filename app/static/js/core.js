// 共通の部品（全ページで使う）。保存データの API（/api/*）だけを呼ぶ。Yahoo! API は呼ばない。
// DOM は textContent で組み立てる（innerHTML は使わない）。リンクと画像は https のみ。

// 素材・生地の表示名はサーバーの一覧（app/extraction.py）から受け取る（/js/labels.js。app/main.py）
import { MATERIALS, FABRICS, BLENDS, FABRIC_FEATURES, FEATURE_AXES } from "/js/labels.js";
export { MATERIALS, FABRICS, BLENDS, FABRIC_FEATURES, FEATURE_AXES };
// 特徴の表示名 → 軸の名前（「首元」「パンツのディテール」など。タグの説明に使う）
const AXIS_NAME = Object.fromEntries(FEATURE_AXES.flatMap((a) => a.labels.map((l) => [l, a.name])));
// 特徴の選択肢（素材の組み合わせ → 生地の名前の順。どちらも検索条件は blend=）
export const FEATURES = [...BLENDS, ...FABRIC_FEATURES];
export const TABLE_COLUMNS = [
  ["waist_cm", "ウエスト"], ["rise_cm", "股上"], ["inseam_cm", "股下"], ["thigh_width_cm", "わたり"],
  ["hem_width_cm", "裾幅"], ["length_cm", "丈"], ["chest_width_cm", "身幅"], ["shoulder_cm", "肩幅"],
  ["sleeve_cm", "袖丈"],
];
export const PLATFORM = "Yahoo!ショッピング";  // 既定の取得元（取得元が分からないとき）
// 取得元ごとの販売先の名前。カラーミー・Shopify は各ショップの自社通販（Yahoo!ショッピングではない）
const PLATFORMS = { yahoo: "Yahoo!ショッピング", colorme: "ショップの公式通販", shopify: "ショップの公式通販" };
export const platformOf = (source) => PLATFORMS[source] || PLATFORM;
// ショップID からの取得元（カラーミーのショップは cm-、Shopify は sp- で始まる）
const SHOP_PREFIX = { "cm-": "colorme", "sp-": "shopify" };
export const shopPlatform = (sellerId) => platformOf(SHOP_PREFIX[String(sellerId || "").slice(0, 3)] || "yahoo");
const FAV_LIMIT = 200;

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children) if (c !== null && c !== undefined && c !== false) node.append(c);
  return node;
}

// ---------------------------------------------------------------- アイコン（線のSVGで統一）
const ICONS = {
  search: ["M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13z", "m15.5 15.5 5 5"],
  home: ["M3 11.5 12 4l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"],
  brands: ["M4 5h7v7H4zM13 5h7v7h-7zM4 14h7v6H4zM13 14h7v6h-7z"],
  shop: ["M4 9.5 5.5 4h13L20 9.5", "M4 9.5h16v.5a3 3 0 0 1-5.3 1.9A3 3 0 0 1 12 13a3 3 0 0 1-2.7-1.1A3 3 0 0 1 4 10z", "M5.5 13v7h13v-7", "M10 20v-4h4v4"],
  sale: ["M3.5 12.5 11.5 4.5H19.5V12.5L11.5 20.5z", "M15.5 8.5h.01"],
  heart: ["M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z"],
  arrow: ["M5 12h14", "m13 6 6 6-6 6"],
  back: ["M19 12H5", "m11 6-6 6 6 6"],
  external: ["M14 4h6v6", "M20 4 10 14", "M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"],
  star: ["m12 3.5 2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"],
  filter: ["M4 6h16", "M7 12h10", "M10 18h4"],
  eyeOff: ["M3 3l18 18", "M10.6 6.1A9.8 9.8 0 0 1 12 6c5 0 8.5 4.2 9.5 6-.4.8-1.3 2-2.5 3.2", "M6.6 7.6C4.6 8.9 3.2 10.8 2.5 12c1 1.8 4.5 6 9.5 6 1.6 0 3-.4 4.3-1.1", "M9.9 9.9a3 3 0 0 0 4.2 4.2"],
  moon: ["M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"],
  sun: ["M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8z", "M12 2.5v2M12 19.5v2M4.6 4.6 6 6M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4 6 18M18 6l1.4-1.4"],
};
export function icon(name, cls = "icon") {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("class", cls);
  for (const d of ICONS[name] || []) {
    const path = document.createElementNS(ns, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

// ---------------------------------------------------------------- 書式
export const isHttps = (url) => { try { return new URL(url).protocol === "https:"; } catch { return false; } };
export const yen = (v) => (typeof v === "number" ? `¥${v.toLocaleString()}` : "価格不明");
export const fmtDate = (s) => (s ? new Date(s).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "不明");
export const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

export function ageText(iso) {
  if (!iso) return "";
  const minutes = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  return minutes < 1 ? "1分以内" : minutes < 60 ? `${minutes}分前`
    : minutes < 2880 ? `${Math.round(minutes / 60)}時間前` : `${Math.round(minutes / 1440)}日前`;
}

// ショップの商品名に残っている HTML の文字参照（&amp; &#39; など）を文字に戻す
const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };
export function decodeEntities(s) {
  if (!s || !s.includes("&")) return s || "";
  return s.replace(/&(#x[0-9a-f]{1,6}|#[0-9]{1,7}|[a-z]{2,6});/gi, (m, e) => {
    if (e[0] !== "#") return ENTITIES[e.toLowerCase()] ?? m;
    const n = e[1] === "x" || e[1] === "X" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10);
    return n > 0 && n <= 0x10ffff ? String.fromCodePoint(n) : m;
  });
}

// 一覧のカードでは、商品名の先頭の販促の文言（「SALE」「[TIME SALE]」「ポイント10倍」「30%OFF」など）を
// 省いて商品そのものの名前を先に見せる（全文は title と商品ページで出す）
const PROMO = /sale|セール|off|ｏｆｆ|ポイント|\d+倍|送料|クーポン|タイム|time|[%％]|新価格|値下|特価/i;
const LEAD_PATTERNS = [
  /^[(（\[【《≪〔]\s*([^)）\]】》≫〕]{0,30})\s*[)）\]】》≫〕]\s*/,  // 括弧（中身が販促のときだけ）
  /^(?:sale|セール|ファミリーセール)(?=[\s!！/／・]|$)[\s!！/／・]*/i,
  /^\d{1,2}\s*[%％]\s*off[!！]?(?:\s*(?:sale|セール)[!！]?)?\s*/i,
  /^ポイント\d+倍\s*/,
  /^[☆★◆◇■□●]+\s*/,
];
export function displayName(name) {
  const full = decodeEntities(name).trim();
  let s = full;
  for (let guard = 0; guard < 6; guard += 1) {
    const before = s;
    for (const re of LEAD_PATTERNS) {
      const m = s.match(re);
      if (!m) continue;
      if (re === LEAD_PATTERNS[0] && !PROMO.test(m[1])) continue;
      s = s.slice(m[0].length).trimStart();
    }
    if (s === before) break;
  }
  return s.length >= 4 ? s : full;
}

// ---------------------------------------------------------------- カードの短い商品名
// ショップの付けた題は「【STORMY（ストーミー）】STORMY ORIGINAL …」のようにブランド名と読みで始まる。
// カードはブランドを別の行に出すので、題からブランド名・別名（/api/brand-aliases）を省いて
// 「何の服か」を先に見せる。全文はリンクの title と商品ページに残す。
const ALIAS_KEY = "fs:brand-aliases";
const ALIAS_TTL = 24 * 3600 * 1000;
let ALIASES = {};
try {
  const saved = JSON.parse(localStorage.getItem(ALIAS_KEY) || "null");
  if (saved && saved.map) ALIASES = saved.map;
} catch { /* 保存できない環境では毎回読み込む */ }

const escRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const NAME_RE = new Map();
// ブランド名の正規表現（空白・中点・ピリオドの有無は問わない。英数字の途中には当てない）
function brandNameRe(brand) {
  if (NAME_RE.has(brand)) return NAME_RE.get(brand);
  const names = [...new Set([brand, ...(ALIASES[brand] || [])]
    .map((n) => n.normalize("NFKC").replace(/[\s・.]/g, "")).filter((n) => n.length >= 2))]
    .sort((a, b) => b.length - a.length);
  const alt = names.map((n) => [...n].map(escRe).join("[\\s・.]*")).join("|");
  // 名前のすぐあとの「(カタカナ)」は読みなので一緒に省く
  const re = alt ? new RegExp(`(?<![A-Za-z0-9])(?:${alt})(?![A-Za-z0-9])[.]?(?:\\s*\\([ァ-ヶー・\\s]+\\))?`, "giu") : null;
  NAME_RE.set(brand, re);
  return re;
}
const BRACKET_RE = /[【\[(「『<]([^【\[(「『<】\])」』>]*)[】\])」』>]/g;
const SEP_ONLY = /^[\s/・:|,、×x&+-]*$/i;

export function tidyName(name, brand) {
  const full = displayName(name);
  const re = brand ? brandNameRe(brand) : null;
  if (!re) return full;
  let s = full.normalize("NFKC");
  for (let guard = 0; guard < 4; guard += 1) {
    const before = s;
    // ブランド名だけが入ったかっこ（【STORMY(ストーミー)】など）を外す
    s = s.replace(BRACKET_RE, (m, inner) => (inner.trim() && SEP_ONLY.test(inner.replace(re, "")) ? " " : m));
    if (s === before) break;
  }
  s = s.replace(re, " ").replace(/[【\[(「『<]\s*[】\])」』>]/g, " ")
    .replace(/\s+/g, " ").replace(/^[\s/・:|,、×&+-]+/, "").trim();
  return s.length >= 4 ? s : full;
}

// 別名は1日に1回だけ読み込む。初めての表示では、届いたあとに出ているカードの題を直す
export async function loadBrandAliases() {
  try {
    const saved = JSON.parse(localStorage.getItem(ALIAS_KEY) || "null");
    if (saved && Date.now() - saved.t < ALIAS_TTL) return;
  } catch { /* 読み込み直す */ }
  try {
    ALIASES = await getJSON("/api/brand-aliases");
    NAME_RE.clear();
    try { localStorage.setItem(ALIAS_KEY, JSON.stringify({ t: Date.now(), map: ALIASES })); } catch { /* 容量不足は無視 */ }
    for (const a of $$(".card-name a[data-raw]")) a.textContent = tidyName(a.dataset.raw, a.dataset.brand) || "（商品名なし）";
  } catch { /* 別名なしでも、ブランド名そのものは省ける */ }
}

// 検索用の正規化（全角半角・大小・ひらがな/カタカナ・記号の違いを無視）
export function norm(s) {
  return (s || "").normalize("NFKC").toLowerCase()
    .replace(/[ぁ-ゖ]/g, (c) => String.fromCharCode(c.charCodeAt(0) + 0x60))
    .replace(/[\s・.\-_/'’&]/g, "");
}

// ブランドページの ID。app/catalog.py の brand_slug と同じ規則
export function brandSlug(name) {
  return (name || "").normalize("NFKC").toLowerCase()
    .replace(/[^a-z0-9぀-ヿ一-鿿]+/g, "-").replace(/^-+|-+$/g, "");
}

// ---------------------------------------------------------------- 保存（この端末のブラウザだけ）
export const store = {
  get(key, fallback) {
    try { const v = JSON.parse(localStorage.getItem(key)); return v ?? fallback; } catch { return fallback; }
  },
  set(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* 保存できない環境 */ } },
};

// 商品のID は「取得元:ID」（例: yahoo:abc_123）。取得元が増えても ID が重ならないように
export const productKey = (p) => `${p.source}:${p.source_product_id}`;
const KEY_RE = /^[a-z][a-z0-9_]{0,31}:[A-Za-z0-9_-]{1,200}$/;

// 以前（取得元が Yahoo! だけのとき）は ID だけを保存していたので、取得元を付けて読み替える
function migrateFavItems() {
  const list = store.get("fs:fav-items", []);
  if (!Array.isArray(list)) { store.set("fs:fav-items", []); return; }
  const fixed = [...new Set(list.map((x) => (typeof x === "string" && !x.includes(":") ? `yahoo:${x}` : x)).filter((x) => KEY_RE.test(x)))];
  if (fixed.length !== list.length || fixed.some((x, i) => x !== list[i])) store.set("fs:fav-items", fixed);
}
migrateFavItems();

export const fav = {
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

// 保存した検索条件（この端末のブラウザだけ）: [{id, name, params, saved_at}]
// params は /search の URL のクエリ（例: category=cargo&material=cotton）
const SAVED_LIMIT = 50;
export const savedSearches = {
  list() {
    const list = store.get("fs:saved-searches", []);
    return Array.isArray(list) ? list.filter((x) => x && typeof x.params === "string" && typeof x.name === "string") : [];
  },
  find: (params) => savedSearches.list().find((x) => x.params === params) || null,
  add(name, params) {
    const list = savedSearches.list().filter((x) => x.params !== params);
    const item = { id: `s${Date.now().toString(36)}`, name: name.slice(0, 80), params, saved_at: new Date().toISOString() };
    store.set("fs:saved-searches", [item, ...list].slice(0, SAVED_LIMIT));
    return item;
  },
  restore(item) {
    const list = savedSearches.list().filter((x) => x.id !== item.id && x.params !== item.params);
    store.set("fs:saved-searches", [item, ...list].slice(0, SAVED_LIMIT));
  },
  remove(id) { store.set("fs:saved-searches", savedSearches.list().filter((x) => x.id !== id)); },
};

export function updateFavCount() {
  const n = fav.items().length;
  for (const badge of $$("[data-fav-count]")) { badge.hidden = !n; badge.textContent = String(n); }
}

// ---------------------------------------------------------------- API
export async function getJSON(url, signal, init = {}) {
  let res;
  try {
    res = await fetch(url, { ...init, signal });
  } catch (e) {
    if (e.name === "AbortError") throw e;
    throw new Error("通信できませんでした。接続を確認して再試行してください。");
  }
  let body = null;
  try { body = await res.json(); } catch { /* 本文なし */ }
  if (!res.ok) {
    const err = new Error(`読み込めませんでした（${res.status}）`);
    err.status = res.status;
    if (res.status === 503) err.message = "データベースに接続できません。時間をおいて再試行してください。";
    else if (body && typeof body.detail === "string") err.message = body.detail;
    else if (res.status === 422) err.message = "条件の値が正しくありません（数値の範囲などを確認してください）。";
    throw err;
  }
  return body;
}

// 書き込み（POST・DELETE など）。応答の扱いは getJSON と同じ（本文なしは null）
export function sendJSON(method, url, body) {
  const init = { method };
  if (body !== undefined) {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(body);
  }
  return getJSON(url, undefined, init);
}

// ---------------------------------------------------------------- 非表示ブランド
// 2026-12-11 ユーザー判断: 保存先はこのブラウザ（localStorage）。ほかの人・端末には影響しない。
// 検索・HOME の API には exclude_brand で名前を送る（サーバーは保存しない。商品も消さない）。
// （以前のサーバー側の非表示は取り込み済みのため、2026-12-11 に表のデータを削除した）
const HIDDEN_KEY = "fs:hidden-brands";
export const HIDDEN_LIMIT = 300;  // URL の長さ（サーバーの受け付けは500まで・ヘッダー16KB）に余裕を残す
const readHidden = () => {
  const v = store.get(HIDDEN_KEY, []);
  return Array.isArray(v) ? v.filter((h) => h && typeof h.name === "string" && h.name) : [];
};
export const hiddenBrands = {
  names: () => readHidden().map((h) => h.name),
  has: (name) => readHidden().some((h) => h.name === name),
  async list() { return readHidden(); },
  async hide(name) {
    const rest = readHidden().filter((h) => h.name !== name);
    if (rest.length >= HIDDEN_LIMIT) throw new Error(`非表示にできるのは${HIDDEN_LIMIT}ブランドまでです`);
    const item = { name, hidden_at: new Date().toISOString() };
    store.set(HIDDEN_KEY, [item, ...rest]);
    return item;
  },
  async unhide(name) { store.set(HIDDEN_KEY, readHidden().filter((h) => h.name !== name)); },
  /** API の URLSearchParams に exclude_brand を付ける */
  apply(params) {
    params.delete("exclude_brand");
    for (const n of hiddenBrands.names()) params.append("exclude_brand", n);
    return params;
  },
};

export function hideBrandButton(name, onClick, cls = "hide-brand-btn") {
  return el("button", {
    type: "button", class: cls, "aria-label": `${name} をブランド非表示にする`, title: `${name} を非表示（このブラウザだけ）`,
    onclick: (e) => { e.preventDefault(); e.stopPropagation(); onClick(name); },
  }, icon("eyeOff"), el("span", { class: "hide-label" }, "非表示"));
}

// 検索画面以外の商品カードの「非表示」。そのページのカードをすぐ隠し、元に戻すで戻す
async function hideBrandOnPage(name) {
  try { await hiddenBrands.hide(name); } catch (e) { showToast(`${name} を非表示にできませんでした（${e.message}）`); return; }
  const cards = $$(".card[data-brand]").filter((c) => c.dataset.brand === name);
  cards.forEach((c) => { c.hidden = true; });
  showToast(`${name} を非表示にしました（${cards.length}件）`, {
    label: "元に戻す",
    run: async () => { await hiddenBrands.unhide(name); cards.forEach((c) => { c.hidden = false; }); },
  });
}

// 画面下のお知らせ（「元に戻す」などの操作を1つ付けられる）
let toastTimer = 0;
export function showToast(message, action = null) {
  let box = $("#toast");
  if (!box) {
    box = el("div", { class: "toast", id: "toast", role: "status", "aria-live": "polite" });
    document.body.append(box);
  }
  box.replaceChildren(el("span", {}, message));
  if (action) {
    box.append(el("button", {
      type: "button", class: "link-btn", onclick: () => { box.hidden = true; action.run(); },
    }, action.label));
  }
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, 8000);
}

// ---------------------------------------------------------------- 商品の表示部品
// Yahoo!ショッピングの画像URLは /i/<サイズ記号>/... で、記号を変えると別サイズになる
// （2026-12-10 実測: g=146px, j=300px, l=600px。仕様書には記載なし）。保存済みのURLから大きい画像を表示する。
export function largeImageUrl(url) {
  try {
    const u = new URL(url);
    if (u.hostname !== "item-shopping.c.yimg.jp") return url;
    u.pathname = u.pathname.replace(/^\/i\/[a-z]\//, "/i/l/");
    return u.toString();
  } catch { return url; }
}

// alts: 読めなかったときに順に試す別の画像（カテゴリの代表画像など）
export function productImage(url, alt = "", { large = true, eager = false, alts = [] } = {}) {
  const placeholder = () => el("span", { class: "img-placeholder" }, "NO IMAGE");
  // 試す順: 大きい画像 → 元のURL → 別の画像（同じURLは1回だけ）
  const tries = [...new Set([url, ...alts].filter((u) => u && isHttps(u))
    .flatMap((u) => (large ? [largeImageUrl(u), u] : [u])))];
  if (!tries.length) return placeholder();
  const img = el("img", {
    src: tries[0], alt, loading: eager ? "eager" : "lazy",
    decoding: "async", referrerpolicy: "no-referrer",
  });
  let i = 0;
  img.addEventListener("error", () => {
    i += 1;
    if (i < tries.length) img.src = tries[i]; else img.replaceWith(placeholder());
  });
  return img;
}

export function activeSale(p) {
  const s = p.sale;
  if (!s || (s.period_end && new Date(s.period_end).getTime() < Date.now())) return null;
  return s;
}

// 値引きの根拠: sale=通常価格からの値引き / below_list=定価（メーカー希望小売価格）との差 / label_only=表記だけ
export const SALE_BASIS = { sale: "通常価格から", below_list: "定価から", label_only: "SALE表記のみ" };

export function priceNodes(p, { prefix = "", basis = false } = {}) {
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
    if (basis) box.append(el("span", { class: "price-basis" }, SALE_BASIS[s.kind]));
  } else if (s && s.kind === "label_only") {
    box.append(el("span", { class: "price-label", title: "商品名に SALE 等の表記がありますが、値引き額は分かりません" }, "SALE表記"));
  }
  return box;
}

// カードのタグ: [{label, kind: "material" | "fabric" | "blend" | "origin", value}]（value は検索条件の値）
// 素材・生地（中身）のあとに、特徴（綿100・TC などの組み合わせ）と生産国を線だけのタグで並べる
// prefer: 検索条件で選んだ特徴（先に出す。生地の名前の3つめ以降でも出す）
export function mainTags(p, prefer = []) {
  const tags = [];
  const mats = [...(p.materials || [])].sort((a, b) => (b.percent ?? -1) - (a.percent ?? -1));
  for (const m of mats) {
    if (!m.material || tags.some((t) => t.value === m.material)) continue;
    tags.push({ label: MATERIALS[m.material] || m.material, kind: "material", value: m.material });
    if (tags.length >= 2) break;
  }
  const fabric = (p.fabric_structure || [])[0];
  if (fabric && fabric.name) tags.push({ label: FABRICS[fabric.name] || fabric.name, kind: "fabric", value: fabric.name });
  // 特徴（「綿100」「TC」など。config/material_labels.yaml）。素材名とは別のタグ（2026-12-11 ユーザー決定）
  const ml = p.material_label;
  if (ml && ml.label) {
    tags.push({ label: ml.label, kind: "blend", value: ml.label,
      title: `特徴: ${(ml.materials || []).map((m) => MATERIALS[m] || m).join("・")}` });
  }
  // 生地の名前（GORE-TEX など）・つくり（ダブルニー・ラグラン など。config/detail_features.yaml）も
  // 同じ特徴のタグ。多すぎないよう2つまで（検索の条件にした特徴を先に）
  const feats = [...(p.fabric_features || [])].filter((f) => f && f.label);
  feats.sort((a, b) => Number(prefer.includes(b.label)) - Number(prefer.includes(a.label)));
  for (const f of feats.slice(0, 2)) {
    tags.push({ label: f.label, kind: "blend", value: f.label, title: `特徴: ${AXIS_NAME[f.label] || "生地の名前"}` });
  }
  // 生産国（読み取れたときだけ。「日本製」のように短く）
  if (p.origin && p.origin.country) tags.push({ label: `${p.origin.label}製`, kind: "origin", value: p.origin.country });
  return tags;
}

export function productHref(p, fitSizes) {
  const base = `/products/${encodeURIComponent(p.source)}/${encodeURIComponent(p.source_product_id)}`;
  return fitSizes && fitSizes.length ? `${base}?fit=${encodeURIComponent(fitSizes.join(","))}` : base;
}

export function brandName(p) {
  return p.master_brand || (p.brand && p.brand !== "ブランド登録なし" ? p.brand : null);
}

/**
 * 商品カード。
 * opts.hitSizes: 検索条件に合ったサイズ（hitSizeSet。在庫のサイズで強調する）
 * opts.features: 検索条件で選んだ特徴（綿100・GORE-TEX など。タグ・スマホのバッジで先に出す）
 * opts.group: {offers, total_offers, shops, palette}（同じ商品のまとめ。palette は在庫のある色）/ opts.fit: 一致した実寸の文 / opts.fitSizes
 * opts.onBrand: ブランドを押したときの処理（なければブランドページへのリンク）/ opts.flags: 追加の印
 * opts.onTag: 素材・生地のタグを押したときの処理（{label, kind, value} を受け取る。なければただの文字）
 */
// ---------------------------------------------------------------- 色×サイズの在庫
// サイズの表示名（「40サイズ(L)」は size=40, size_alias=L →「40(L)」）
export const variantSizeLabel = (v) => (v.size_alias ? `${v.size}(${v.size_alias})` : v.size);
// 在庫の取得日（「12/8」）
export const monthDay = (s) => { const d = new Date(s); return Number.isNaN(d.getTime()) ? "" : `${d.getMonth() + 1}/${d.getDate()}`; };

// 実寸の条件に合ったサイズ（正規化したサイズ名の集合）。fitSizes: 実寸の条件に合った実寸の行の
// サイズ（表記のまま。実寸の size_key で在庫のサイズに合わせる）
export function hitSizeSet(p, { fitSizes = [] } = {}) {
  const hit = new Set();
  for (const m of p.measurements || []) if (fitSizes.includes(m.size)) hit.add(m.size_key || m.size);
  return hit;
}

// カードの「在庫 S・M・L」。Yahoo! の在庫（商品詳細）は取り直さないので、1日以上前なら取得日を添える。
// 在庫のあるサイズは取得元のサイズ別在庫があるときだけ（商品全体の在庫からは推測しない）。
// hit: 検索条件に合ったサイズ（hitSizeSet）。合ったサイズは強調し、8つを超えて省くときも残す
// 在庫のあるサイズ（並び順どおり、同じ表記はまとめる）。hit: 検索条件に合ったサイズ
function stockSizeList(p, hit = new Set()) {
  if (p.variants_status !== "found") return [];
  const order = p.stock_sizes || [];
  const rank = (v) => { const i = order.indexOf(v.size); return i < 0 ? order.length : i; };
  const live = (p.variants || []).filter((v) => v.in_stock === true && v.size).sort((a, b) => rank(a) - rank(b));
  const sizes = [];
  for (const v of live) {
    const label = variantSizeLabel(v);
    const isHit = hit.has(v.size) || (v.size_alias && hit.has(v.size_alias));
    const prev = sizes.find((x) => x.label === label);
    if (prev) prev.hit ||= isHit; else sizes.push({ label, hit: isHit });
  }
  return sizes;
}

function cardStock(p, hit = new Set()) {
  const sizes = stockSizeList(p, hit);
  if (!sizes.length) return null;
  let shown = sizes;
  if (sizes.length > 8) {
    const keep = new Set([...sizes.slice(0, 8), ...sizes.filter((x) => x.hit)]);
    shown = [...sizes.filter((x) => keep.has(x)), { label: "…", hit: false }];
  }
  const at = p.variants_as_of ? new Date(p.variants_as_of) : null;
  const old = at && p.source === "yahoo" && Date.now() - at.getTime() > 24 * 3600 * 1000;
  // サイズは1つずつ枠に入れて並べる（検索条件に合ったサイズは塗って強調）
  return el("p", { class: "card-stock", title: "在庫のあるサイズ（ショップの在庫は変わります）" },
    el("span", { class: "visually-hidden" }, "在庫のあるサイズ "),
    ...shown.map((x) => el("span", { class: "size-chip" + (x.hit ? " stock-hit" : ""), title: x.hit ? "検索条件に合ったサイズ" : null }, x.label)),
    old ? el("span", { class: "card-stock-asof" }, `${monthDay(p.variants_as_of)}時点`) : null);
}

// カードの実寸（1行）。サイズ表を読み取れた商品だけ。真ん中のサイズの、値がある項目を3つまで。
// 読み取れなかった項目は出さない（推測しない）
const CARD_MEASURES = ["chest_width_cm", "length_cm", "shoulder_cm", "waist_cm", "thigh_width_cm", "hem_width_cm", "inseam_cm", "rise_cm", "sleeve_cm"];
const MEASURE_LABEL = Object.fromEntries(TABLE_COLUMNS);
function cardMeasure(p) {
  const rows = (p.measurements || []).filter((m) => CARD_MEASURES.some((k) => typeof m[k] === "number"));
  if (!rows.length) return null;
  const m = rows[Math.floor((rows.length - 1) / 2)];
  const dims = CARD_MEASURES.filter((k) => typeof m[k] === "number").slice(0, 3);
  const num = (v) => String(Math.round(v * 10) / 10);
  return el("p", { class: "card-measure", title: `商品説明のサイズ表から読み取った実寸（cm）。${rows.length}サイズ分あります` },
    el("span", { class: "measure-size" }, m.size || "実寸"),
    ...dims.map((k) => el("span", {}, MEASURE_LABEL[k], el("b", {}, num(m[k])))));
}

// ---------------------------------------------------------------- 在庫のカラーパレット
// colors: [{id, label, swatch, in_stock}]（同じ商品の在庫ありの出品を合わせた色。app/palette.py）。
// in_stock=false は「色はあるが色ごとの在庫は分からない」（枠線だけで出す）。
// opts.onPick(id) があれば色をボタンにする（もう一度押すと解除＝ null）
export function paletteNode(colors, opts = {}) {
  if (!colors || !colors.length) return null;
  const note = (c) => `${c.label}（${c.in_stock ? "在庫あり" : "在庫は不明"}）`;
  const list = el("ul", { class: `palette${opts.compact ? " palette-compact" : ""}`, "aria-label": opts.label || "在庫のある色" });
  let selected = null;
  for (const c of colors) {
    const attrs = { class: `pal-swatch${c.in_stock ? "" : " pal-unknown"}`, title: note(c) };
    let node;
    if (opts.onPick) {
      node = el("button", { ...attrs, type: "button", "aria-label": note(c), "aria-pressed": "false", "data-id": c.id });
      node.addEventListener("click", () => {
        selected = selected === c.id ? null : c.id;
        for (const b of list.querySelectorAll("button[data-id]")) b.setAttribute("aria-pressed", String(b.dataset.id === selected));
        opts.onPick(selected);
      });
    } else node = el("span", { ...attrs, role: "img", "aria-label": note(c) });
    node.style.setProperty("--swatch", c.swatch);  // CSP（style-src 'self'）で style 属性は使えない
    list.append(el("li", {}, node));
  }
  return list;
}

// スマホの2列・3列で画像に重ねるバッジ（下: 素材と在庫のあるサイズ）。本文の素材タグ・在庫サイズの
// 代わりに出す（CSS で切り替え。タブレット以上と1列では出さない）
function cardBadges(tags, sizes) {
  const mat = tags.find((t) => t.kind === "material");
  const items = [];
  if (mat) items.push(el("span", { class: "badge badge-mat" }, mat.label));
  if (sizes.length) {
    const max = 4;
    const hits = sizes.filter((x) => x.hit);
    // 検索条件に合ったサイズがあれば、それを優先して見せる
    const shown = hits.length ? hits.slice(0, max) : sizes.slice(0, max);
    const rest = sizes.length - shown.length;
    items.push(el("span", { class: "badge badge-size" + (hits.length ? " badge-hit" : "") },
      shown.map((x) => x.label).join("・"), rest > 0 ? ` +${rest}` : null));
  }
  return items.length ? el("div", { class: "card-badges", "aria-hidden": "true" }, ...items) : null;
}

export function productCard(p, opts = {}) {
  const id = productKey(p);
  const href = productHref(p, opts.fitSizes);
  const card = el("article", { class: "card", "data-key": id, "data-brand": p.master_brand || null });
  const media = el("div", { class: "card-media" },
    el("a", { class: "card-image", href, "aria-label": `${decodeEntities(p.product_name) || "商品"}の詳細` }, productImage(p.image_url, decodeEntities(p.product_name))));
  const flags = [...(opts.flags || [])];
  if (p.condition === "used") flags.push("中古");
  if (p.availability && p.availability.item_in_stock === false) flags.push("在庫なし");
  // スマホの2列・3列では、特徴（綿100・GORE-TEX など）を1つ左上の印と並べて出す（CSS で切り替え）。
  // 検索条件で選んだ特徴を優先（なければ 綿100・TC → 生地の名前の順）
  const tags = mainTags(p, opts.features || []);
  const prefer = opts.features || [];
  const feat = tags.find((t) => t.kind === "blend" && prefer.includes(t.value)) || tags.find((t) => t.kind === "blend");
  const featBadge = feat ? el("span", { class: "flag flag-feat", "aria-hidden": "true" }, feat.label) : null;
  if (flags.length || featBadge) {
    media.append(el("span", { class: "card-flags" }, ...flags.map((f) => el("span", { class: "flag" }, f)), featBadge));
  }
  const favBtn = el("button", { type: "button", class: "fav-btn" }, icon("heart"));
  const syncFav = () => {
    const on = fav.hasItem(id);
    favBtn.setAttribute("aria-pressed", String(on));
    favBtn.setAttribute("aria-label", on ? "お気に入りから外す" : "お気に入りに追加");
  };
  syncFav();
  favBtn.addEventListener("click", () => { fav.toggleItem(id); syncFav(); });
  media.append(favBtn);
  const badges = cardBadges(tags, stockSizeList(p, opts.hitSizes));
  if (badges) media.append(badges);

  const name = brandName(p);
  let brandNode;
  if (!name) brandNode = el("span", { class: "muted" }, "ブランド不明");
  else if (opts.onBrand && (p.master_brand || Number.isInteger(p.brand_id))) {
    brandNode = el("button", { type: "button", class: "brand-link", onclick: () => opts.onBrand(p.master_brand || name) }, name);
  } else if (p.master_brand) {
    brandNode = el("a", { class: "brand-link", href: `/brands/${encodeURIComponent(brandSlug(p.master_brand))}` }, name);
  } else brandNode = el("span", {}, name);

  const g = opts.group;
  const shopName = (p.shop && p.shop.name) || "ショップ不明";
  let shopText = shopName;
  if (g && g.offers > 1) shopText = `${shopName} ほか${g.offers - 1}出品`;
  if (g && g.total_offers && g.total_offers > g.offers) shopText += `（全${g.total_offers}出品）`;
  card.append(media, el("div", { class: "card-body" },
    el("p", { class: "card-brand" }, brandNode, p.master_brand && opts.hideBrand !== false
      ? hideBrandButton(p.master_brand, opts.onHideBrand || hideBrandOnPage, "card-hide-btn")
      : null),
    el("h3", { class: "card-name" }, el("a", { href, title: decodeEntities(p.product_name) || null,
      "data-raw": p.product_name || null, "data-brand": p.master_brand || null }, tidyName(p.product_name, p.master_brand) || "（商品名なし）")),
    el("p", { class: "card-price" }, priceNodes(p, { prefix: g && g.offers > 1 ? "最安 " : "", basis: opts.basis })),
    cardStock(p, opts.hitSizes),
    opts.fit ? el("p", { class: "card-fit" }, opts.fit) : cardMeasure(p),
    tags.length ? el("ul", { class: "card-tags" }, ...tags.map((t) => el("li", { class: `tag-${t.kind}`, title: t.title || null }, opts.onTag
      ? el("button", { type: "button", class: "tag-link", title: `${t.label}で絞り込む`, onclick: () => opts.onTag(t) }, t.label)
      : t.label))) : null,
    el("div", { class: "card-foot" },
      el("p", { class: "card-shop" }, shopText),
      paletteNode(g && g.palette, { compact: true, label: "在庫のある色（同じ商品の出品を合わせた色）" }))));
  return card;
}

export function refreshFavButtons(root = document) {
  for (const card of $$(".card[data-key]", root)) {
    const btn = $(".fav-btn", card);
    if (!btn) continue;
    const on = fav.hasItem(card.dataset.key);
    btn.setAttribute("aria-pressed", String(on));
    btn.setAttribute("aria-label", on ? "お気に入りから外す" : "お気に入りに追加");
  }
}

// 「さらに表示」ボタンが画面の近くまで来たら、押さなくても続きを読み込む（ボタンも押せるまま残す）。
// 通信中（disabled）・隠れているときは押さない。失敗したら次にスクロールで近づいたときにもう一度
export function autoLoadMore(button) {
  if (!("IntersectionObserver" in window)) return;
  const io = new IntersectionObserver((entries) => {
    for (const e of entries) {
      if (e.isIntersecting && !button.hidden && !button.disabled && button.isConnected
        && !button.closest("[hidden]")) button.click();
    }
  }, { rootMargin: "0px 0px 600px 0px" });
  io.observe(button);
}

export function skeletonCards(n = 6) {
  return Array.from({ length: n }, () => el("div", { class: "card skeleton", "aria-hidden": "true" },
    el("div", { class: "sk-media" }), el("div", { class: "sk-line" }), el("div", { class: "sk-line short" })));
}

export function notice(message, retry, label = "再試行") {
  return el("div", { class: "notice", role: "alert" }, el("span", {}, message),
    retry ? el("button", { type: "button", class: "btn btn-outline", onclick: retry }, label) : null);
}

export function emptyState(title, text, ...actions) {
  return el("div", { class: "empty-state" }, el("p", { class: "empty-title" }, title),
    text ? el("p", { class: "hint" }, text) : null,
    actions.length ? el("div", { class: "empty-actions" }, ...actions) : null);
}

export function favStar(name, onToggle) {
  const btn = el("button", { type: "button", class: "star-btn" }, icon("star"));
  const sync = () => {
    const on = fav.hasBrand(name);
    btn.setAttribute("aria-pressed", String(on));
    btn.setAttribute("aria-label", on ? `${name} をお気に入りから外す` : `${name} をお気に入りに追加`);
  };
  sync();
  btn.addEventListener("click", (e) => { e.preventDefault(); fav.toggleBrand(name); sync(); onToggle?.(); });
  return btn;
}

// ---------------------------------------------------------------- 共通のヘッダー・ナビ
export function initChrome() {
  const path = location.pathname;
  for (const a of $$("[data-nav]")) {
    const target = a.getAttribute("data-nav");
    const current = target === "/" ? path === "/" : path === target || path.startsWith(`${target}/`);
    if (current) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  updateFavCount();
  window.addEventListener("storage", updateFavCount);
  // スマホのヘッダーは検索欄が狭いので、途中で切れない短い案内にする
  const q = $("#q");
  if (q && window.matchMedia("(max-width: 599px)").matches) q.placeholder = "ブランド・アイテム";
  initThemeToggle();
  initDebugNav();
  loadBrandAliases();
}

// メニューの「デバッグ」: DEBUG_PAGES=true のときだけ出す（/api/site。ページごとに1回）
async function initDebugNav() {
  const links = $$("[data-debug-nav]");
  if (!links.length) return;
  try {
    const site = await getJSON("/api/site");
    for (const a of links) a.hidden = !site.debug_pages;
  } catch { /* 出さないまま */ }
}

// 表示テーマ（既定はチャコール）。js/theme.js が読み込み時に html[data-theme] を付けている
function initThemeToggle() {
  const btn = $("[data-theme-toggle]");
  if (!btn) return;
  const meta = $('meta[name="theme-color"]');
  const sync = () => {
    const light = document.documentElement.dataset.theme === "light";
    btn.setAttribute("aria-label", light ? "チャコール（暗い表示）にする" : "ライト（明るい表示）にする");
    btn.title = btn.getAttribute("aria-label");
    if (meta) meta.setAttribute("content", light ? "#f4f1ea" : "#202224");
  };
  btn.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = next;
    store.set("fs:theme", next);
    sync();
  });
  sync();
}

/**
 * 商品一覧（/api/search）の読み込み。検索以外のページで共通に使う。
 * - 条件を変えたら前の通信を AbortController で止め、世代番号で古い結果を捨てる
 * - 「さらに表示」は通信中は押せない。同じ商品が重なって届いても1つだけ表示する
 * - 追加読み込みに失敗しても表示済みの商品は残し、その下に再試行を出す
 */
// exclude: 出さない商品（「取得元:ID」の集合。商品ページの「ほかの商品」で表示中の商品を除く）/ limit: 並べる上限
export function productList({ rail = false, basis = false, more = false, empty = "該当する商品はまだありません。", onCount = null, exclude = null, limit = 0 } = {}) {
  const grid = el("div", { class: `grid ${rail ? "rail" : ""}`, "aria-busy": "false" });
  const emptyBox = el("div", { hidden: true });
  const errorBox = el("div");
  const moreBtn = more ? el("button", { type: "button", class: "btn btn-outline" }, "さらに表示") : null;
  const moreBox = more ? el("div", { class: "more", hidden: true }, moreBtn) : null;
  const root = el("div", { class: "product-list" }, grid, emptyBox, errorBox, moreBox);
  let params = "", next = 1, total = 0, ctrl = null, gen = 0;
  const seen = new Set();

  async function load(append) {
    if (append && ctrl) return;  // 通信中は重ねて取らない
    ctrl?.abort();
    const my = ++gen;
    const c = new AbortController();
    ctrl = c;
    if (!append) {
      next = 1; total = 0; seen.clear();
      grid.replaceChildren(...skeletonCards(rail ? 4 : 8));
      grid.hidden = false; emptyBox.hidden = true;
      if (moreBox) moreBox.hidden = true;
    }
    errorBox.replaceChildren();
    grid.setAttribute("aria-busy", "true");
    if (moreBtn) { moreBtn.disabled = true; moreBtn.textContent = "読み込み中…"; }
    const p = new URLSearchParams(params);
    if (p.get("gender") === "all") p.delete("gender");  // 「すべて」は画面の URL 用。API では指定しない
    p.set("start", String(next));
    try {
      hiddenBrands.apply(p);
      const data = await getJSON(`/api/search?${p}`, c.signal);
      if (my !== gen) return;
      if (!append) grid.replaceChildren();
      for (const x of data.products) {
        const k = productKey(x);
        if (seen.has(k) || exclude?.has(k)) continue;
        if (limit && seen.size >= limit) break;
        seen.add(k);
        grid.append(productCard(x, { group: data.groups[k], basis }));
      }
      next += data.returned;
      total = data.total;
      onCount?.(data.total, data);
      if (!data.total || (!append && !seen.size)) {
        grid.hidden = true;
        emptyBox.hidden = false;
        emptyBox.replaceChildren(emptyState(empty, ""));
      }
    } catch (e) {
      if (e.name === "AbortError" || my !== gen) return;
      const retry = () => load(append);
      if (append) errorBox.replaceChildren(notice(e.message, retry));  // 表示済みの商品は残す
      else { grid.replaceChildren(); errorBox.replaceChildren(notice(e.message, retry)); onCount?.(null); }
    } finally {
      if (my === gen) {
        ctrl = null;
        grid.setAttribute("aria-busy", "false");
        if (moreBtn) {
          moreBtn.disabled = false;
          moreBtn.textContent = "さらに表示";
          moreBox.hidden = !total || next > total;
        }
      }
    }
  }
  moreBtn?.addEventListener("click", () => load(true));
  if (moreBtn) autoLoadMore(moreBtn);
  return {
    el: root,
    /** 条件（API のクエリ文字列）を変えて最初から読み込む */
    load(query) { params = query; return load(false); },
  };
}
