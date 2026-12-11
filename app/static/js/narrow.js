// 消して探す（/narrow）。全部の服から、要らないもの（ブランド・アイテム・素材・特徴・ショップ）を
// 消していき、残ったものから探すページ。保存データの API（/api/search・/api/narrow/facets）だけを使う。
// - ブランドの非表示は検索画面と共通（core.js の hiddenBrands。このブラウザだけ）
// - ほかの除外はこのページだけのもの（localStorage の fs:narrow。サーバーには保存しない）
// - 素材などが読み取れていない商品は、消さずに残す（推測で消さない）
import {
  $, el, icon, getJSON, store, productCard, productKey, skeletonCards, notice, emptyState,
  hiddenBrands, showToast, MATERIALS,
} from "./core.js";

const KEY = "fs:narrow";
const KINDS = [
  ["category", "アイテム"],
  ["brand", "ブランド"],
  ["material", "素材"],
  ["blend", "特徴"],
  ["shop", "ショップ"],
];
const KIND_NAME = Object.fromEntries(KINDS);
const PAGE = 24;
const FACET_ROWS = 8;  // 最初に見せる行数（「もっと見る」で全部）

function loadState() {
  const s = store.get(KEY, {});
  const ex = s && typeof s.ex === "object" && s.ex ? s.ex : {};
  const list = (v) => (Array.isArray(v) ? v.filter((x) => typeof x === "string" && x) : []);
  return {
    gender: ["men", "women", "all"].includes(s.gender) ? s.gender : "men",
    q: typeof s.q === "string" ? s.q.slice(0, 100) : "",
    used: s.used === true,
    sort: ["new", "+price", "-price"].includes(s.sort) ? s.sort : "new",
    tab: KIND_NAME[s.tab] ? s.tab : "category",
    ex: {
      category: list(ex.category), material: list(ex.material), blend: list(ex.blend),
      // ショップは表示名も持つ（facet の名前。消したあとは一覧に出てこないため）
      shop: Array.isArray(ex.shop) ? ex.shop.filter((x) => x && typeof x.value === "string") : [],
    },
  };
}

export async function renderNarrow(root, setTitle) {
  setTitle("消して探す");
  const st = loadState();
  const save = () => store.set(KEY, st);
  let catNames = {}, catGroups = new Set();
  try {
    const cats = await getJSON("/api/categories");
    for (const g of cats) {
      catNames[g.id] = g.name; catGroups.add(g.id);
      for (const c of g.children) catNames[c.id] = c.name;
    }
  } catch { /* 名前がなくても ID で出せる */ }

  const labelOf = (kind, value, label) => {
    if (kind === "category") return catGroups.has(value) ? `${catNames[value] || value}（ぜんぶ）` : (catNames[value] || value);
    if (kind === "material") return MATERIALS[value] || value;
    return label || value;
  };
  const exValues = (kind) => (kind === "brand" ? hiddenBrands.names() : kind === "shop" ? st.ex.shop.map((s) => s.value) : st.ex[kind]);
  const exCount = () => KINDS.reduce((n, [k]) => n + exValues(k).length, 0);

  // API の条件（一覧と件数で同じもの）
  function params() {
    const p = new URLSearchParams();
    if (st.gender !== "all") p.set("gender", st.gender);
    if (!st.used) p.set("condition", "new");
    if (st.q) p.set("q", st.q);
    for (const v of st.ex.category) p.append("exclude_category", v);
    for (const v of st.ex.material) p.append("exclude_material", v);
    for (const v of st.ex.blend) p.append("exclude_blend", v);
    for (const s of st.ex.shop) p.append("exclude_shop", s.value);
    hiddenBrands.apply(p);
    return p;
  }

  // ---------------------------------------------------------------- 画面の部品
  const total = el("strong", { class: "narrow-total" }, "—");
  const delta = el("span", { class: "narrow-delta", hidden: true });
  const exBtn = el("button", { type: "button", class: "narrow-ex-btn", "aria-expanded": "false" });
  const exPanel = el("div", { class: "narrow-ex-panel", hidden: true });
  const bar = el("div", { class: "narrow-bar" },
    el("div", { class: "narrow-count", "aria-live": "polite" }, el("span", { class: "narrow-count-label" }, "残り"), total, el("span", {}, "点"), delta),
    exBtn);

  const genderBar = el("div", { class: "segmented narrow-gender", role: "group", "aria-label": "性別" });
  const qInput = el("input", { type: "search", maxlength: "100", placeholder: "しぼる言葉（例: スウェット）", value: st.q, "aria-label": "しぼる言葉" });
  const usedBox = el("input", { type: "checkbox", checked: st.used || null });
  const sortSel = el("select", { "aria-label": "並び順" },
    el("option", { value: "new" }, "新着順"), el("option", { value: "+price" }, "安い順"), el("option", { value: "-price" }, "高い順"));
  sortSel.value = st.sort;

  const tabs = el("div", { class: "narrow-tabs", role: "tablist", "aria-label": "消す候補の種類" });
  const facetBox = el("div", { class: "narrow-facets", role: "tabpanel" });
  const grid = el("div", { class: "grid narrow-grid", "data-density": "2" });
  const moreBtn = el("button", { type: "button", class: "btn btn-outline" }, "さらに表示");
  const moreBox = el("div", { class: "more", hidden: true }, moreBtn);
  const listMsg = el("div");
  const sheet = el("dialog", { class: "sheet narrow-sheet", "aria-labelledby": "narrow-sheet-title" });

  root.replaceChildren(el("div", { class: "page-wrap narrow" },
    el("header", { class: "page-header narrow-header" },
      el("p", { class: "eyebrow" }, "Subtract"),
      el("h1", { class: "page-title" }, "消して探す"),
      el("p", { class: "page-lead" }, "全部の服から、要らないものを消していきます。残ったものの中に、まだ知らないブランドがあるかもしれません。")),
    el("section", { class: "narrow-start", "aria-label": "はじめの条件" },
      genderBar,
      el("form", { class: "narrow-q", role: "search", onsubmit: (e) => { e.preventDefault(); st.q = qInput.value.trim(); save(); refresh(true); } },
        qInput, el("button", { type: "submit", class: "btn btn-outline" }, "しぼる")),
      el("div", { class: "narrow-opts" },
        el("label", { class: "narrow-check" }, usedBox, "中古も出す"),
        el("label", { class: "narrow-sort" }, el("span", { class: "visually-hidden" }, "並び順"), sortSel))),
    el("div", { class: "narrow-sticky" }, bar, exPanel),
    el("section", { class: "narrow-cut", "aria-labelledby": "narrow-cut-title" },
      el("div", { class: "narrow-cut-head" },
        el("h2", { id: "narrow-cut-title", class: "narrow-h2" }, "多いものから消す"),
        el("p", { class: "hint" }, "残っている服の中で多いものです。要らなければ「消す」。")),
      tabs, facetBox),
    el("section", { class: "narrow-results", "aria-labelledby": "narrow-results-title" },
      el("div", { class: "narrow-cut-head" },
        el("h2", { id: "narrow-results-title", class: "narrow-h2" }, "残ったもの"),
        el("p", { class: "hint" }, "カードの「消す」から、その服のブランド・アイテム・素材・ショップを消せます。")),
      grid, listMsg, moreBox)), sheet);

  // ---------------------------------------------------------------- 除外する・戻す
  function remember() { return JSON.stringify({ ex: st.ex, hidden: hiddenBrands.names() }); }
  async function restoreFrom(snap) {
    const s = JSON.parse(snap);
    st.ex = s.ex;
    const now = hiddenBrands.names();
    for (const n of now) if (!s.hidden.includes(n)) await hiddenBrands.unhide(n);
    for (const n of s.hidden) if (!now.includes(n)) await hiddenBrands.hide(n);
    save(); refresh(true);
  }

  async function exclude(kind, value, label) {
    const snap = remember();
    const name = labelOf(kind, value, label);
    try {
      if (kind === "brand") await hiddenBrands.hide(value);
      else if (kind === "shop") { if (!st.ex.shop.some((s) => s.value === value)) st.ex.shop.push({ value, label: label || value }); }
      else if (!st.ex[kind].includes(value)) st.ex[kind].push(value);
    } catch (e) { showToast(`${name} を消せませんでした（${e.message}）`); return; }
    save();
    dropCards(kind, value);
    showToast(`「${kind === "category" ? (catNames[value] || value) : name}」を消しました`, { label: "元に戻す", run: () => restoreFrom(snap) });
    refresh(false);
  }

  async function unexclude(kind, value) {
    if (kind === "brand") await hiddenBrands.unhide(value);
    else if (kind === "shop") st.ex.shop = st.ex.shop.filter((s) => s.value !== value);
    else st.ex[kind] = st.ex[kind].filter((v) => v !== value);
    save(); refresh(true);
  }

  async function clearAll() {
    const snap = remember();
    for (const n of hiddenBrands.names()) await hiddenBrands.unhide(n);
    st.ex = { category: [], material: [], blend: [], shop: [] };
    save(); refresh(true);
    showToast("消したものをぜんぶ戻しました", { label: "元に戻す", run: () => restoreFrom(snap) });
  }

  // ---------------------------------------------------------------- 消したもの（上のバー）
  function renderEx() {
    const n = exCount();
    exBtn.replaceChildren(icon("eyeOff"), el("span", {}, n ? `消したもの ${n}` : "まだ何も消していません"));
    exBtn.disabled = !n;
    if (!n) { exPanel.hidden = true; exBtn.setAttribute("aria-expanded", "false"); }
    const groups = KINDS.map(([kind, title]) => {
      const vals = kind === "shop" ? st.ex.shop.map((s) => [s.value, s.label]) : exValues(kind).map((v) => [v, null]);
      if (!vals.length) return null;
      return el("div", { class: "narrow-ex-group" },
        el("p", { class: "narrow-ex-title" }, title, kind === "brand" ? el("span", { class: "hint" }, "（検索画面の非表示と共通）") : null),
        el("div", { class: "narrow-ex-chips" }, ...vals.map(([v, l]) => el("button", {
          type: "button", class: "chip chip-remove", title: "タップで戻す", "aria-label": `${labelOf(kind, v, l)} を戻す`,
          onclick: () => unexclude(kind, v),
        }, labelOf(kind, v, l), el("span", { "aria-hidden": "true" }, "×")))));
    }).filter(Boolean);
    exPanel.replaceChildren(...groups, n ? el("div", { class: "narrow-ex-foot" },
      el("p", { class: "hint" }, "素材・特徴が読み取れていない服は、消さずに残しています。"),
      el("button", { type: "button", class: "link-btn", onclick: clearAll }, "ぜんぶ戻す")) : null);
  }
  exBtn.addEventListener("click", () => {
    const open = exPanel.hidden;
    exPanel.hidden = !open;
    exBtn.setAttribute("aria-expanded", String(open));
  });

  // ---------------------------------------------------------------- 多いものから消す（件数）
  let facets = null, lastTotal = null, deltaTimer = null, showAll = false, facetCtrl = null;
  function renderTabs() {
    tabs.replaceChildren(...KINDS.map(([kind, title]) => el("button", {
      type: "button", role: "tab", class: "narrow-tab", "aria-selected": String(st.tab === kind),
      onclick: () => { st.tab = kind; showAll = false; save(); renderTabs(); renderFacets(); },
    }, title)));
  }
  function renderFacets() {
    if (!facets) { facetBox.replaceChildren(el("p", { class: "hint" }, "数えています…")); return; }
    const rows = (facets.facets[st.tab] || []);
    if (!rows.length) { facetBox.replaceChildren(el("p", { class: "hint" }, "消せる候補はありません。")); return; }
    const max = rows[0].count || 1;
    const shown = showAll ? rows : rows.slice(0, FACET_ROWS);
    facetBox.replaceChildren(
      el("ul", { class: "narrow-facet-list" }, ...shown.map((f) => {
        const name = labelOf(st.tab, f.value, f.label);
        const share = facets.total ? Math.round((f.count / facets.total) * 100) : 0;
        const fill = el("i");
        fill.style.width = `${Math.max(2, (f.count / max) * 100)}%`;  // CSP で style 属性は使えない
        return el("li", { class: "narrow-facet" },
          el("div", { class: "narrow-facet-main" },
            el("span", { class: "narrow-facet-name" }, name),
            el("span", { class: "narrow-facet-count" }, `${f.count.toLocaleString()}点`, el("small", {}, ` ${share}%`)),
            el("span", { class: "narrow-facet-bar", "aria-hidden": "true" }, fill)),
          el("button", {
            type: "button", class: "narrow-cut-btn", "aria-label": `${name} を消す（${f.count}点）`,
            onclick: () => exclude(st.tab, f.value, f.label),
          }, "消す"));
      })),
      rows.length > FACET_ROWS ? el("button", { type: "button", class: "link-btn narrow-more", onclick: () => { showAll = !showAll; renderFacets(); } },
        showAll ? "少なく表示" : `もっと見る（${rows.length - FACET_ROWS}）`) : null);
  }
  async function loadFacets() {
    facetCtrl?.abort();
    const c = new AbortController();
    facetCtrl = c;
    const p = params();
    p.set("limit", "30");
    try {
      const data = await getJSON(`/api/narrow/facets?${p}`, c.signal);
      if (c !== facetCtrl) return;
      facets = data;
      total.textContent = data.total.toLocaleString();
      if (lastTotal !== null && data.total !== lastTotal) {
        const d = data.total - lastTotal;
        delta.textContent = `${d < 0 ? "−" : "+"}${Math.abs(d).toLocaleString()}`;
        delta.className = `narrow-delta ${d < 0 ? "is-down" : "is-up"}`;
        delta.hidden = false;
        clearTimeout(deltaTimer);
        deltaTimer = setTimeout(() => { delta.hidden = true; }, 2600);
      }
      lastTotal = data.total;
      renderFacets();
    } catch (e) {
      if (e.name === "AbortError" || c !== facetCtrl) return;
      facetBox.replaceChildren(notice(e.message, loadFacets));
    }
  }

  // ---------------------------------------------------------------- 残ったもの（一覧）
  const loaded = new Map();  // 「取得元:ID」→ 商品（消したときにカードをその場で外すため）
  let next = 1, listTotal = 0, listCtrl = null;

  function matches(kind, value, p) {
    if (kind === "brand") return p.master_brand === value;
    if (kind === "category") return (p.own_category_ids || []).includes(value);
    if (kind === "material") return (p.materials || []).some((m) => m.material === value);
    if (kind === "blend") return (p.material_label && p.material_label.label === value) || (p.fabric_features || []).some((f) => f && f.label === value);
    if (kind === "shop") return p.shop && p.shop.shop_id === value;
    return false;
  }
  // 消したものに当たるカードをその場で外す（並びは変わらないので、残りの続きから読み込める）
  function dropCards(kind, value) {
    for (const card of [...grid.children]) {
      const p = loaded.get(card.dataset.key);
      if (p && matches(kind, value, p)) { card.remove(); loaded.delete(card.dataset.key); }
    }
    next = loaded.size + 1;
  }

  function card(p, groups) {
    const k = productKey(p);
    const c = productCard(p, { group: groups[k], onHideBrand: (name) => exclude("brand", name) });
    c.querySelector(".card-body")?.append(el("button", {
      type: "button", class: "narrow-card-cut", "aria-haspopup": "dialog",
      "aria-label": `${p.product_name || "この服"}から消すものを選ぶ`, onclick: () => openCutSheet(p),
    }, el("span", { "aria-hidden": "true" }, "−"), "消す"));
    return c;
  }

  async function loadList(append) {
    if (append && listCtrl) return;
    listCtrl?.abort();
    const c = new AbortController();
    listCtrl = c;
    if (!append) {
      next = 1; loaded.clear();
      grid.replaceChildren(...skeletonCards(6));
      moreBox.hidden = true;
    }
    listMsg.replaceChildren();
    moreBtn.disabled = true; moreBtn.textContent = "読み込み中…";
    const p = params();
    p.set("grouped", "true"); p.set("sort", st.sort); p.set("results", String(PAGE)); p.set("start", String(next));
    try {
      const data = await getJSON(`/api/search?${p}`, c.signal);
      if (c !== listCtrl) return;
      if (!append) grid.replaceChildren();
      for (const x of data.products) {
        const k = productKey(x);
        if (loaded.has(k)) continue;
        loaded.set(k, x);
        grid.append(card(x, data.groups));
      }
      next = loaded.size + 1;
      listTotal = data.total;
      if (!data.total) listMsg.replaceChildren(emptyState("残っている服がありません", "消したものを戻すと、また表示されます。"));
    } catch (e) {
      if (e.name === "AbortError" || c !== listCtrl) return;
      if (!append) grid.replaceChildren();
      listMsg.replaceChildren(notice(e.message, () => loadList(append)));
    } finally {
      if (c === listCtrl) {
        listCtrl = null;
        moreBtn.disabled = false; moreBtn.textContent = "さらに表示";
        moreBox.hidden = !listTotal || next > listTotal;
      }
    }
  }
  moreBtn.addEventListener("click", () => loadList(true));

  // ---------------------------------------------------------------- カードの「消す」
  function openCutSheet(p) {
    const opts = [];
    if (p.master_brand) opts.push(["brand", p.master_brand, null]);
    // アイテムは細かいもの（スウェットなど）を先に、大きいまとまり（トップス）をあとに
    const cats = [...(p.own_category_ids || [])].sort((a, b) => Number(catGroups.has(a)) - Number(catGroups.has(b)));
    for (const c of cats) opts.push(["category", c, null]);
    for (const m of p.materials || []) if (m.material && !opts.some(([k, v]) => k === "material" && v === m.material)) opts.push(["material", m.material, null]);
    if (p.material_label && p.material_label.label) opts.push(["blend", p.material_label.label, null]);
    for (const f of p.fabric_features || []) if (f && f.label) opts.push(["blend", f.label, null]);
    if (p.shop && p.shop.shop_id) opts.push(["shop", p.shop.shop_id, p.shop.name]);
    const close = () => sheet.close();
    sheet.replaceChildren(
      el("div", { class: "sheet-header" },
        el("h2", { id: "narrow-sheet-title" }, "この服から消す"),
        el("button", { type: "button", class: "link-btn", onclick: close }, "閉じる")),
      el("div", { class: "sheet-body" },
        el("p", { class: "hint narrow-sheet-name" }, p.product_name || ""),
        el("ul", { class: "narrow-sheet-list" }, ...opts.map(([kind, value, label]) => {
          const name = labelOf(kind, value, label);
          const text = kind === "material" ? `${name}を含む服` : name;
          return el("li", {}, el("button", {
            type: "button", class: "narrow-sheet-opt", onclick: () => { close(); exclude(kind, value, label); },
          }, el("span", { class: "narrow-sheet-kind" }, KIND_NAME[kind]), el("span", {}, text), el("span", { class: "narrow-sheet-go" }, "消す")));
        })),
        opts.some(([k]) => k === "material") ? el("p", { class: "hint" }, "素材で消すと、その素材が少しでも入っている服を消します（素材が読み取れていない服は残ります）。") : null));
    sheet.showModal();
  }
  sheet.addEventListener("click", (e) => { if (e.target === sheet) sheet.close(); });

  // ---------------------------------------------------------------- はじめの条件
  function renderGender() {
    genderBar.replaceChildren(...[["men", "メンズ"], ["women", "レディース"], ["all", "すべて"]].map(([v, t]) => el("button", {
      type: "button", "aria-pressed": String(st.gender === v), onclick: () => { st.gender = v; save(); renderGender(); refresh(true); },
    }, t)));
  }
  usedBox.addEventListener("change", () => { st.used = usedBox.checked; save(); refresh(true); });
  sortSel.addEventListener("change", () => { st.sort = sortSel.value; save(); loadList(false); });

  // list: true なら一覧を最初から読み込み直す（false はカードをその場で外したあと）
  function refresh(list = true) {
    renderEx();
    loadFacets();
    if (list) loadList(false);
    else if (!grid.children.length || loaded.size < PAGE / 2) loadList(loaded.size > 0);
  }

  renderGender();
  renderTabs();
  renderFacets();
  await hiddenBrands.ready();
  refresh(true);
}
