"use strict";

// DOM は textContent で組み立てる（innerHTML は使わない）。リンクと画像は https のみ許可。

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
const MEASURES = [
  ["waist_cm", "ウエスト"], ["rise_cm", "股上"], ["inseam_cm", "股下"],
  ["thigh_width_cm", "わたり"], ["hem_width_cm", "裾幅"], ["length_cm", "丈"],
  ["chest_width_cm", "身幅"], ["shoulder_cm", "肩幅"], ["sleeve_cm", "袖丈"],
];
const PAGE_SIZE = 30;

const $ = (sel) => document.querySelector(sel);
let CATEGORY_TREE = [];

const state = {
  params: null, products: [], groups: {}, total: 0, nextStart: 1, loading: false, fetchedAt: null,
};

function el(tag, attrs = {}, text) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else node.setAttribute(k, v);
  }
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function isHttps(url) {
  try { return new URL(url).protocol === "https:"; } catch { return false; }
}

function setStatus(msg, isError = false) {
  const s = $("#status");
  s.textContent = msg;
  s.classList.toggle("error", isError);
}

// ------------------------------------------------------------------ 初期化
async function loadOptions() {
  const brandList = $("#brand-list");
  try {
    const res = await fetch("/api/options");
    if (!res.ok) throw new Error(String(res.status));
    const data = await res.json();
    brandList.replaceChildren();
    const rank = { top: 0, pick: 1, normal: 2 };
    for (const [gid, gname] of Object.entries(data.groups)) {
      const brands = data.brands
        .filter((b) => (b.tags || [b.group]).includes(gid))
        .sort((a, b) => (rank[a.priority] - rank[b.priority]) || a.name.localeCompare(b.name));
      if (!brands.length) continue;
      const group = el("div", { class: "chip-group" });
      const groupLabel = el("label", { class: "chip-group-title check" });
      const groupInput = el("input", { type: "checkbox" });
      groupInput.checked = gid === "everyday_domestic";
      groupLabel.append(groupInput, document.createTextNode(` ${gname}をすべて選択`));
      group.append(groupLabel);
      const chips = el("div", { class: "chips" });
      for (const b of brands) {
        const label = el("label", { class: b.priority === "normal" ? "chip" : "chip featured" });
        const input = el("input", { type: "checkbox", name: "brand", value: b.brand_ids.join(",") });
        input.checked = groupInput.checked;
        label.append(input, el("span", {}, b.count ? `${b.name} (${b.count})` : b.name));
        chips.append(label);
      }
      groupInput.addEventListener("change", () => {
        for (const input of chips.querySelectorAll("input")) input.checked = groupInput.checked;
      });
      chips.addEventListener("change", () => {
        const inputs = [...chips.querySelectorAll("input")];
        groupInput.checked = inputs.every((input) => input.checked);
        groupInput.indeterminate = !groupInput.checked && inputs.some((input) => input.checked);
      });
      group.append(chips);
      brandList.append(group);
    }
    const shopSelect = $("#shop-select");
    for (const s of data.shops) shopSelect.append(el("option", { value: s.seller_id }, s.name));
  } catch {
    brandList.replaceChildren(el("span", { class: "muted" }, "選択肢を読み込めませんでした"));
  }
  try {
    const res = await fetch("/api/categories");
    if (res.ok) CATEGORY_TREE = await res.json();
  } catch { /* カテゴリなしでも検索はできる */ }
  const groupSel = $("#category-group");
  for (const g of CATEGORY_TREE) groupSel.append(el("option", { value: g.id }, categoryLabel(g)));
  if (!CATEGORY_TREE.length) groupSel.disabled = true;

  const mSel = $("#f-material");
  for (const [k, v] of Object.entries(MATERIALS)) mSel.append(el("option", { value: k }, v));
  const fSel = $("#f-fabric");
  for (const [k, v] of Object.entries(FABRICS)) fSel.append(el("option", { value: k }, v));
}

// ------------------------------------------------------------------ カテゴリ選択（独自カテゴリマスタ）
function categoryLabel(n) {
  return n.count ? `${n.name}（保存済み ${n.count}）` : n.name;
}

function fillDetail() {
  const sel = $("#category-detail");
  const group = CATEGORY_TREE.find((g) => g.id === $("#category-group").value);
  sel.replaceChildren(el("option", { value: "" }, "すべて"));
  for (const c of group ? group.children : []) {
    sel.append(el("option", { value: c.id }, categoryLabel(c)));
  }
  sel.disabled = !group || group.children.length === 0;
}

function selectedCategory() {
  return $("#category-detail").value || $("#category-group").value || "";
}

// ------------------------------------------------------------------ 検索
function buildParams(form) {
  const fd = new FormData(form);
  const p = new URLSearchParams();
  const q = (fd.get("q") || "").trim();
  if (q) p.set("q", q);
  const brands = fd.getAll("brand").filter(Boolean);
  if (brands.length) p.set("brand_ids", [...new Set(brands.flatMap((value) => value.split(",")))].join(","));
  const cat = selectedCategory();
  if (cat) p.set("category", cat);
  const gender = $("#gender").value;
  if (gender) p.set("gender", gender);
  for (const key of ["seller_id", "condition", "sort", "price_from", "price_to"]) {
    const v = (fd.get(key) || "").trim();
    if (v) p.set(key, v);
  }
  if (fd.get("in_stock")) p.set("in_stock", "true");
  if (!fd.get("grouped")) p.set("grouped", "false");
  p.set("results", String(PAGE_SIZE));
  return p;
}

async function fetchPage(params, start) {
  const p = new URLSearchParams(params);
  p.set("start", String(start));
  const res = await fetch(`/api/search?${p.toString()}`);
  let body = null;
  try { body = await res.json(); } catch { /* 本文なし */ }
  if (!res.ok) {
    let msg = `エラー（${res.status}）`;
    if (body && typeof body.detail === "string") msg = body.detail;
    else if (body && Array.isArray(body.detail)) msg = "入力内容を確認してください";
    throw new Error(msg);
  }
  return body;
}

async function runSearch(append) {
  if (state.loading) return;
  const params = append ? state.params : buildParams($("#search-form"));
  state.loading = true;
  $("#search-button").disabled = true;
  $("#more-button").disabled = true;
  setStatus(append ? "続きを読み込み中…" : "検索中…");
  try {
    const start = append ? state.nextStart : 1;
    const data = await fetchPage(params, start);
    if (!append) {
      state.params = params;
      state.products = [];
      state.groups = {};
    }
    state.products.push(...data.products);
    Object.assign(state.groups, data.groups || {});
    state.total = data.total;
    state.nextStart = start + data.returned;
    state.fetchedAt = data.latest_fetched_at;
    setStatus("");
    render();
  } catch (e) {
    setStatus(e.message, true);
  } finally {
    state.loading = false;
    $("#search-button").disabled = false;
    $("#more-button").disabled = false;
  }
}

// ------------------------------------------------------------------ 取得後の絞り込み
function readFilters() {
  const num = (id) => {
    const v = parseFloat($(id).value);
    return Number.isFinite(v) ? v : null;
  };
  return {
    material: $("#f-material").value,
    fabric: $("#f-fabric").value,
    color: $("#f-color").value.trim().toLowerCase(),
    hem: num("#f-hem"),
    thigh: num("#f-thigh"),
    includeUnknown: $("#f-include-unknown").checked,
  };
}

// 戻り値: "match"（条件を満たすと確認できた）/ "unknown"（情報がなく判定不能）/ "no"
function evaluate(p, f) {
  const results = [];
  if (f.material) {
    if (p.materials_status !== "found") results.push("unknown");
    else results.push(p.materials.some((m) => m.material === f.material) ? "match" : "no");
  }
  if (f.fabric) {
    if (p.fabric_structure_status !== "found") results.push("unknown");
    else results.push(p.fabric_structure.some((x) => x.name === f.fabric) ? "match" : "no");
  }
  if (f.color) {
    const hay = [...p.colors, p.product_name || ""].join(" ").toLowerCase();
    if (hay.includes(f.color)) results.push("match");
    else results.push(p.colors.length ? "no" : "unknown");
  }
  for (const [key, limit] of [["hem_width_cm", f.hem], ["thigh_width_cm", f.thigh]]) {
    if (limit === null) continue;
    const vals = p.measurements.map((m) => m[key]).filter((v) => typeof v === "number");
    if (!vals.length) results.push("unknown");
    else results.push(vals.some((v) => v <= limit) ? "match" : "no");
  }
  if (results.includes("no")) return "no";
  if (results.includes("unknown")) return "unknown";
  return "match";
}

// ------------------------------------------------------------------ 描画
function render() {
  const f = readFilters();
  const showImages = $("#show-images").checked;
  const container = $("#results");
  container.replaceChildren();
  let shown = 0;
  let unknownShown = 0;
  for (const p of state.products) {
    const verdict = evaluate(p, f);
    if (verdict === "no") continue;
    if (verdict === "unknown" && !f.includeUnknown) continue;
    if (verdict === "unknown") unknownShown += 1;
    container.append(renderCard(p, verdict, showImages));
    shown += 1;
  }
  const summary = $("#summary");
  summary.replaceChildren(
    "該当 ", el("strong", {}, state.total.toLocaleString()), " 件 ／ 読み込み ",
    el("strong", {}, state.products.length), " 件 ／ 表示 ", el("strong", {}, shown), " 件",
  );
  if (unknownShown) summary.append(`（うち絞り込み条件を判定できなかった商品 ${unknownShown} 件）`);
  if (!shown) container.append(el("p", { class: "empty-state" }, state.products.length ? "表示中の商品に一致するものはありません。絞り込み条件を変更するか、続きを読み込んでください。" : "該当する商品はありませんでした。検索条件を変えてお試しください。"));
  renderFreshness();
  $("#results-section").hidden = false;
  const more = $("#more-button");
  more.hidden = !(state.nextStart <= state.total);
}

function renderFreshness() {
  const label = $("#freshness");
  if (!state.fetchedAt) { label.textContent = ""; return; }
  const minutes = Math.max(0, Math.round((Date.now() - new Date(state.fetchedAt).getTime()) / 60000));
  const age = minutes < 1 ? "1分以内" : minutes < 60 ? `${minutes}分前`
    : minutes < 2880 ? `${Math.round(minutes / 60)}時間前` : `${Math.round(minutes / 1440)}日前`;
  label.textContent = `保存データを表示中（最新の取得: ${age}）`;
}

// Yahoo!ショッピングの画像URLは /i/<サイズ記号>/<店舗>_<商品> の形で、記号を変えると別サイズになる
// （2026-12-10 実測: c=76px, g=146px, j=300px, l=600px, n=650px。仕様書には記載なし）。
// API を呼ばずに、保存済みの小さい画像URLから 600px の画像を表示する。
function largeImageUrl(url) {
  try {
    const u = new URL(url);
    if (u.hostname !== "item-shopping.c.yimg.jp") return url;
    u.pathname = u.pathname.replace(/^\/i\/[a-z]\//, "/i/l/");
    return u.toString();
  } catch {
    return url;
  }
}

function renderCard(p, verdict, showImages) {
  const node = $("#card-template").content.firstElementChild.cloneNode(true);
  node.querySelector(".product-details").open = !window.matchMedia("(max-width: 600px)").matches;

  if (showImages && p.image_url && isHttps(p.image_url)) {
    const thumb = node.querySelector(".thumb");
    thumb.hidden = false;
    const img = el("img", { src: largeImageUrl(p.image_url), alt: "", loading: "lazy", referrerpolicy: "no-referrer" });
    // 大きい画像が無い場合は、保存されている元のURLに戻す
    img.addEventListener("error", () => { if (img.src !== p.image_url) img.src = p.image_url; }, { once: true });
    thumb.append(img);
  }

  const brand = node.querySelector(".brand");
  if (p.brand && Number.isInteger(p.brand_id)) {
    const button = el("button", { type: "button", class: "brand-link" }, p.brand);
    button.addEventListener("click", () => {
      for (const input of $("#brand-list").querySelectorAll("input")) {
        input.checked = false;
        input.indeterminate = false;
      }
      const matching = [...$("#brand-list").querySelectorAll('input[name="brand"]')]
        .filter((input) => input.value.split(",").includes(String(p.brand_id)));
      if (matching.length) {
        for (const input of matching) {
          input.checked = true;
          input.dispatchEvent(new Event("change", { bubbles: true }));
        }
      } else {
        $("#selected-card-brand").value = String(p.brand_id);
      }
      $("#search-form").elements.q.value = "";
      $("#search-form").requestSubmit();
      $("#results-section").scrollIntoView({ behavior: "smooth" });
    });
    brand.append(button);
  } else {
    brand.textContent = p.brand || "ブランド不明";
  }
  const badges = node.querySelector(".badges");
  if (p.condition === "used") badges.append(el("span", { class: "badge warn" }, "中古"));
  if (p.availability && p.availability.item_in_stock === false) {
    badges.append(el("span", { class: "badge warn" }, "在庫なし"));
  }
  if (verdict === "unknown") badges.append(el("span", { class: "badge warn" }, "条件判定不可"));

  const a = node.querySelector(".name a");
  a.textContent = p.product_name || "（商品名なし）";
  if (p.product_url && isHttps(p.product_url)) a.href = p.product_url;
  else a.removeAttribute("target");

  node.querySelector(".price").textContent =
    typeof p.price === "number" ? `¥${p.price.toLocaleString()}` : "価格不明";
  node.querySelector(".shop").textContent = (p.shop && p.shop.name) || "";
  renderOffers(node.querySelector(".offers"), p);

  const dl = node.querySelector(".attrs");
  const addAttr = (label, value) => {
    dl.append(el("dt", {}, label));
    const dd = el("dd");
    if (value) dd.textContent = value;
    else dd.append(el("span", { class: "unknown" }, "不明"));
    dl.append(dd);
  };
  addAttr("カテゴリ", p.own_category ? p.own_category.path.join(" › ") : null);
  addAttr("性別", { men: "メンズ", women: "レディース", unisex: "ユニセックス" }[p.gender] || null);
  addAttr("取得元カテゴリ", p.category);
  addAttr("型番", p.model_number);
  addAttr("素材", p.materials.map(formatMaterial).join("、"));
  addAttr("生地", p.fabric_structure.map((x) => FABRICS[x.name] || x.name).join("、"));
  addAttr("カラー", p.colors.join("、"));
  addAttr("サイズ別在庫", null);

  renderMeasurements(node.querySelector(".measure"), p);

  const ev = node.querySelector(".evidence ul");
  const evidences = [
    ...p.materials.map((m) => m.evidence),
    ...p.fabric_structure.map((x) => x.evidence),
    ...p.measurements.map((m) => m.evidence).filter(Boolean),
  ];
  if (evidences.length) {
    for (const e of evidences) ev.append(el("li", {}, `[${e.source_field}] …${e.snippet}…`));
  } else {
    node.querySelector(".evidence").hidden = true;
  }
  return node;
}

// 同じ商品のほかの出品（scripts/group_products.py でまとめたもの）。開いたときに DB から読む
function renderOffers(box, p) {
  const g = (state.groups || {})[p.source_product_id];
  if (!g || g.offers < 2) return;
  box.hidden = false;
  const yen = (v) => (typeof v === "number" ? `¥${v.toLocaleString()}` : "価格不明");
  const range = g.min_price === g.max_price ? yen(g.min_price) : `${yen(g.min_price)}〜${yen(g.max_price)}`;
  box.querySelector("summary").textContent = `同じ商品 ${g.offers} 件（${range}）`;
  box.addEventListener("toggle", async () => {
    const ul = box.querySelector("ul");
    if (!box.open || ul.childElementCount) return;
    ul.append(el("li", { class: "muted" }, "読み込み中…"));
    try {
      const res = await fetch(`/api/groups/${encodeURIComponent(g.group_id)}`);
      if (!res.ok) throw new Error(`エラー（${res.status}）`);
      const offers = await res.json();
      ul.replaceChildren();
      for (const o of offers) {
        const li = el("li");
        const a = el("a", { target: "_blank", rel: "noopener noreferrer" }, (o.shop && o.shop.name) || "店舗不明");
        if (o.product_url && isHttps(o.product_url)) a.href = o.product_url;
        li.append(a, ` ${yen(o.price)}`);
        if (o.condition === "used") li.append(el("span", { class: "badge warn" }, "中古"));
        if (o.availability && o.availability.item_in_stock === false) li.append(" 在庫なし");
        ul.append(li);
      }
    } catch (e) {
      ul.replaceChildren(el("li", { class: "unknown" }, e.message));
    }
  });
}

function formatMaterial(m) {
  const name = MATERIALS[m.material] || m.material;
  const pct = m.percent !== null && m.percent !== undefined ? `${m.percent}%` : "";
  const part = m.part ? `（${m.part}）` : "";
  return `${name}${pct}${part}`;
}

function renderMeasurements(box, p) {
  if (!p.measurements.length) {
    box.append(el("p", { class: "unknown small" }, "サイズ別実寸: 不明"));
    return;
  }
  const cols = MEASURES.filter(([k]) => p.measurements.some((m) => typeof m[k] === "number"));
  const table = el("table");
  table.append(el("caption", {}, "サイズ別実寸（cm, 説明文から抽出）"));
  const head = el("tr");
  head.append(el("th", {}, "サイズ"));
  for (const [, label] of cols) head.append(el("th", {}, label));
  table.append(head);
  const notes = new Set();
  for (const m of p.measurements) {
    const tr = el("tr");
    tr.append(el("td", {}, m.size));
    for (const [k] of cols) tr.append(el("td", {}, typeof m[k] === "number" ? m[k] : "—"));
    table.append(tr);
    for (const n of m.notes || []) notes.add(n);
  }
  box.append(table);
  const labels = Object.fromEntries(MEASURES);
  const texts = [...notes].map((n) => {
    const [key, kind] = n.split(":");
    const label = labels[key] || key;
    if (kind.startsWith("range")) return `${label}は伸縮範囲（${kind.replace("range ", "")}）の下限値`;
    if (kind === "circumference") return `${label}は一周の長さ（平置き幅ではない）`;
    return n;
  });
  if (texts.length) box.append(el("p", { class: "mnote" }, `※ ${texts.join(" / ")}`));
}

// ------------------------------------------------------------------ イベント
document.addEventListener("DOMContentLoaded", () => {
  const drawer = $("#search-options");
  const backdrop = $("#drawer-backdrop");
  const openDrawer = () => {
    drawer.hidden = false;
    backdrop.hidden = false;
    $("#filter-open").setAttribute("aria-expanded", "true");
    $("#filter-close").focus();
  };
  const closeDrawer = () => {
    drawer.hidden = true;
    backdrop.hidden = true;
    $("#filter-open").setAttribute("aria-expanded", "false");
    $("#filter-open").focus();
  };
  $("#filter-open").addEventListener("click", openDrawer);
  $("#filter-close").addEventListener("click", closeDrawer);
  $("#filter-apply").addEventListener("click", () => {
    closeDrawer();
    $("#search-form").requestSubmit();
  });
  backdrop.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !drawer.hidden) closeDrawer();
  });
  $("#search-tab").addEventListener("click", (event) => {
    event.preventDefault();
    openDrawer();
  });
  $("#results-tab").addEventListener("click", (event) => {
    if ($("#results-section").hidden) {
      event.preventDefault();
      setStatus("検索結果を読み込み中です");
    }
  });
  $("#brand-list").addEventListener("change", () => { $("#selected-card-brand").value = ""; });
  loadOptions().then(() => runSearch(false));  // 開いたら保存済みの新着を表示（APIは呼ばない）
  $("#search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    runSearch(false);
  });
  $("#more-button").addEventListener("click", () => runSearch(true));
  $("#category-group").addEventListener("change", fillDetail);
  for (const id of ["#f-material", "#f-fabric", "#f-include-unknown", "#show-images"]) {
    $(id).addEventListener("change", () => state.params && render());
  }
  for (const id of ["#f-color", "#f-hem", "#f-thigh"]) {
    $(id).addEventListener("input", () => state.params && render());
  }
});
