// 消して探す（/narrow）。全部の服から、要らないもの（ブランド・アイテム・素材・特徴・ショップ）を
// 消していき、残ったものから探すページ。譲れない条件は「これだけ」で、それに当たるものだけにできる。
// （コードでは「これだけ」を keep と呼ぶ）
// ボタンの言葉: その種類でまだ何も選んでいない「これだけ」／もう選んでいる「＋足す」／選んだもの「✓ 選択中」
// 保存データの API（/api/search・/api/narrow/facets）だけを使う。
// - ブランドの非表示は検索画面と共通（core.js の hiddenBrands。このブラウザだけ）
// - ほかの「消す」と「これだけ」はこのページだけのもの（localStorage の fs:narrow。サーバーには保存しない）
// - 消すとき: 素材などが読み取れていない商品は消さずに残す（推測で消さない）
// - 残すとき: 素材・特徴が読み取れていない商品は「判定できない」として出さない（件数だけ伝える）
// - 同じ種類で複数「これだけ」と、どれかに当たるもの。種類が違えば、すべてに当たるもの
// - 「これだけ」がある種類のタブは、その種類の「これだけ」を外して数える（ほかの候補も足せるように）
import {
  el, icon, getJSON, store, productCard, productKey, skeletonCards, notice, emptyState,
  hiddenBrands, showToast, MATERIALS, FEATURE_AXES,
} from "./core.js";

const KEY = "fs:narrow";
const KINDS = [
  ["category", "アイテム"],
  ["size", "サイズ"],
  ["color", "色"],
  ["brand", "ブランド"],
  ["material", "素材"],
  ["blend", "特徴"],
  ["shop", "ショップ"],
];
const KIND_NAME = Object.fromEntries(KINDS);
const PAGE = 24;
const FACET_ROWS = 8;  // 最初に見せる行数（「もっと見る」で全部）
const AXIS_ROWS = 4;  // 特徴のタブで、軸ごとに最初に見せる行数
// 特徴の表示名 → 軸（素材の組み合わせ・生地の名前・パンツのディテール・首元 …。/js/labels.js）
const AXIS_OF = Object.fromEntries(FEATURE_AXES.flatMap((a) => a.labels.map((l) => [l, a])));

const emptySet = () => ({ category: [], size: [], color: [], brand: [], material: [], blend: [], shop: [] });
// サイズは「これだけ」だけ（要らないサイズを消すより、着られるサイズを選ぶほうが早い）
const KEEP_ONLY = new Set(["size"]);

function loadState() {
  const s = store.get(KEY, {}) || {};
  const list = (v) => (Array.isArray(v) ? v.filter((x) => typeof x === "string" && x) : []);
  // ショップは表示名も持つ（facet の名前。消したあとは一覧に出てこないため）
  const shops = (v) => (Array.isArray(v) ? v.filter((x) => x && typeof x.value === "string") : []);
  const set = (o, withBrand) => {
    const x = o && typeof o === "object" ? o : {};
    return {
      category: list(x.category), size: list(x.size), color: list(x.color),
      brand: withBrand ? list(x.brand) : [], material: list(x.material),
      blend: list(x.blend), shop: shops(x.shop),
    };
  };
  return {
    gender: ["men", "women", "all"].includes(s.gender) ? s.gender : "men",
    q: typeof s.q === "string" ? s.q.slice(0, 100) : "",
    used: s.used === true,
    sort: ["new", "+price", "-price"].includes(s.sort) ? s.sort : "new",
    tab: KIND_NAME[s.tab] ? s.tab : "category",
    ex: set(s.ex, false),  // 消すブランドは hiddenBrands（検索画面と共通）
    keep: set(s.keep, true),
  };
}

export async function renderNarrow(root, setTitle) {
  setTitle("消して探す");
  const st = loadState();
  const save = () => store.set(KEY, st);
  const catNames = {}, catGroups = [], parentOf = {};
  try {
    for (const g of await getJSON("/api/categories")) {
      catNames[g.id] = g.name; catGroups.push(g.id);
      for (const c of g.children) { catNames[c.id] = c.name; parentOf[c.id] = g.id; }
    }
  } catch { /* 名前がなくても ID で出せる */ }
  const isGroup = (id) => catGroups.includes(id);
  // 色の系統（API の ID ⇔ 保存している名前「黒」など）と、サイズの並び順
  const colorById = {}, colorIdByName = {};
  let sizeOrder = [];
  try {
    const o = await getJSON("/api/options");
    for (const c of o.colors || []) { colorById[c.id] = c; colorIdByName[c.name] = c.id; }
    sizeOrder = (o.stock_sizes && o.stock_sizes[""]) || [];
  } catch { /* なくても ID・名前のまま出せる */ }
  // 色は ID（black など）で持つ。件数・商品の色は名前（黒）で届くので読み替える
  const colorId = (v) => colorIdByName[v] || v;

  const labelOf = (kind, value, label) => {
    if (kind === "category") return isGroup(value) ? `${catNames[value] || value}（ぜんぶ）` : (catNames[value] || value);
    if (kind === "material") return MATERIALS[value] || value;
    if (kind === "color") return (colorById[value] && colorById[value].label) || value;
    if (kind === "size") return `サイズ ${value}`;
    return label || value;
  };
  function swatch(id) {
    const c = colorById[id];
    if (!c) return null;
    const dot = el("span", { class: "narrow-swatch", "aria-hidden": "true" });
    dot.style.background = c.swatch;  // CSP で style 属性は使えない（CSSOM は使える）
    return dot;
  }
  const shortLabel = (kind, value, label) => (kind === "category" ? (catNames[value] || value) : labelOf(kind, value, label));
  const valuesOf = (set, kind) => (kind === "shop" ? set.shop.map((s) => s.value) : set[kind]);
  const exValues = (kind) => (kind === "brand" ? hiddenBrands.names() : valuesOf(st.ex, kind));
  const keepValues = (kind) => valuesOf(st.keep, kind);
  const isKept = (kind, v) => keepValues(kind).includes(v);
  const exCount = () => KINDS.reduce((n, [k]) => n + exValues(k).length, 0);
  const keepCount = () => KINDS.reduce((n, [k]) => n + keepValues(k).length, 0);

  // API の条件（一覧と件数で同じもの）。skipKeep の種類は「これだけ」を付けない（その種類のタブの件数用）
  function params(skipKeep = null) {
    const p = new URLSearchParams();
    const keepOf = (kind) => (kind === skipKeep ? [] : st.keep[kind]);
    if (st.gender !== "all") p.set("gender", st.gender);
    if (!st.used) p.set("condition", "new");
    if (st.q) p.set("q", st.q);
    for (const v of keepOf("category")) p.append("category", v);
    for (const v of keepOf("brand")) p.append("brand", v);
    for (const v of keepOf("material")) p.append("keep_material", v);
    for (const v of keepOf("blend")) p.append("blend", v);
    for (const s of keepOf("shop")) p.append("keep_shop", s.value);
    for (const v of keepOf("size")) p.append("stock_size", v);
    for (const v of keepOf("color")) p.append("color_family", v);
    for (const v of st.ex.color) p.append("exclude_color_family", v);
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
  const wantBox = el("div", { class: "narrow-want-chips", role: "group", "aria-label": "探すもの" });
  const qInput = el("input", { type: "search", maxlength: "100", placeholder: "しぼる言葉（例: スウェット）", value: st.q, "aria-label": "しぼる言葉" });
  const usedBox = el("input", { type: "checkbox", checked: st.used || null });
  const sortSel = el("select", { "aria-label": "並び順" },
    el("option", { value: "new" }, "新着順"), el("option", { value: "+price" }, "安い順"), el("option", { value: "-price" }, "高い順"));
  sortSel.value = st.sort;

  const tabs = el("div", { class: "narrow-tabs", role: "tablist", "aria-label": "候補の種類" });
  const facetBox = el("div", { class: "narrow-facets", role: "tabpanel" });
  const grid = el("div", { class: "grid narrow-grid", "data-density": "2" });
  const moreBtn = el("button", { type: "button", class: "btn btn-outline" }, "さらに表示");
  const moreBox = el("div", { class: "more", hidden: true }, moreBtn);
  const listMsg = el("div");
  const unknownNote = el("p", { class: "hint narrow-unknown", hidden: true });
  const sheet = el("dialog", { class: "sheet narrow-sheet", "aria-labelledby": "narrow-sheet-title" });

  root.replaceChildren(el("div", { class: "page-wrap narrow" },
    el("header", { class: "page-header narrow-header" },
      el("p", { class: "eyebrow" }, "Subtract"),
      el("h1", { class: "page-title" }, "消して探す"),
      el("p", { class: "page-lead" }, "全部の服から、要らないものを消していきます。譲れない条件は「これだけ」で指定。残ったものの中に、まだ知らないブランドがあるかもしれません。")),
    el("section", { class: "narrow-start", "aria-label": "はじめの条件" },
      genderBar,
      el("div", { class: "narrow-want" },
        el("p", { class: "narrow-want-title" }, "探すもの", el("span", { class: "hint" }, "（選ぶとそれだけを出します。いくつでも）")),
        wantBox),
      el("form", { class: "narrow-q", role: "search", onsubmit: (e) => { e.preventDefault(); st.q = qInput.value.trim(); save(); refresh(true); } },
        qInput, el("button", { type: "submit", class: "btn btn-outline" }, "しぼる")),
      el("div", { class: "narrow-opts" },
        el("label", { class: "narrow-check" }, usedBox, "中古も出す"),
        el("label", { class: "narrow-sort" }, el("span", { class: "visually-hidden" }, "並び順"), sortSel))),
    el("div", { class: "narrow-sticky" }, bar, exPanel),
    el("section", { class: "narrow-cut", "aria-labelledby": "narrow-cut-title" },
      el("div", { class: "narrow-cut-head" },
        el("h2", { id: "narrow-cut-title", class: "narrow-h2" }, "多いものから選ぶ"),
        el("p", { class: "hint" }, "残っている服の中で多いものです。要らなければ「消す」、それしか要らなければ「これだけ」。")),
      tabs, facetBox),
    el("section", { class: "narrow-results", "aria-labelledby": "narrow-results-title" },
      el("div", { class: "narrow-cut-head" },
        el("h2", { id: "narrow-results-title", class: "narrow-h2" }, "残ったもの"),
        el("p", { class: "hint" }, "カードの「選ぶ」から、その服のブランド・アイテム・素材・色・サイズなどで「消す」「これだけ」ができます。")),
      unknownNote, grid, listMsg, moreBox)), sheet);

  // ---------------------------------------------------------------- 消す・残す・戻す
  const snapshot = () => JSON.stringify({ ex: st.ex, keep: st.keep, hidden: hiddenBrands.names() });
  async function restoreFrom(snap) {
    const s = JSON.parse(snap);
    st.ex = s.ex; st.keep = s.keep;
    const now = hiddenBrands.names();
    for (const n of now) if (!s.hidden.includes(n)) await hiddenBrands.unhide(n);
    for (const n of s.hidden) if (!now.includes(n)) await hiddenBrands.hide(n);
    save(); refresh(true);
  }
  const pull = (set, kind, value) => {
    if (kind === "shop") set.shop = set.shop.filter((s) => s.value !== value);
    else set[kind] = set[kind].filter((v) => v !== value);
  };
  const push = (set, kind, value, label) => {
    if (kind === "shop") { if (!set.shop.some((s) => s.value === value)) set.shop.push({ value, label: label || value }); }
    else if (!set[kind].includes(value)) set[kind].push(value);
  };

  async function exclude(kind, value, label) {
    const snap = snapshot();
    try {
      if (kind === "brand") await hiddenBrands.hide(value);
      else push(st.ex, kind, value, label);
    } catch (e) { showToast(`${shortLabel(kind, value, label)} を消せませんでした（${e.message}）`); return; }
    const wasKept = isKept(kind, value);
    pull(st.keep, kind, value);  // 残していたものを消すときは、残すのをやめる
    save();
    showToast(`「${shortLabel(kind, value, label)}」を消しました`, { label: "元に戻す", run: () => restoreFrom(snap) });
    if (wasKept) refresh(true);
    else { dropCards(kind, value); refresh(false); }
  }

  // アイテムの親子: 子を選ぶと親の選択は外す（パンツ → デニムに絞る）、親を選ぶと子の選択は外す（広げる）
  const related = (kind, a, b) => kind === "category" && (parentOf[a] === b || parentOf[b] === a);
  // value を選ぶとき、同じ種類で選んだままになるもの（足す＝どれかに当たる、になる相手）
  const keptOthers = (kind, value) => keepValues(kind).filter((v) => v !== value && !related(kind, v, value));

  async function keep(kind, value, label) {
    const snap = snapshot();
    const adding = keptOthers(kind, value).length > 0;  // 同じ種類で選んでいるものに足す（どれかに当たるもの）
    for (const v of keepValues(kind).filter((x) => related(kind, x, value))) pull(st.keep, kind, v);
    push(st.keep, kind, value, label);
    pull(st.ex, kind, value);  // 消していたものを残すときは、消すのをやめる
    if (kind === "brand" && hiddenBrands.has(value)) await hiddenBrands.unhide(value);
    save();
    const msg = adding ? `${keptNames(kind)} のどれかにしました` : `${shortLabel(kind, value, label)} だけにしました`;
    showToast(msg, { label: "元に戻す", run: () => restoreFrom(snap) });
    refresh(true);
  }

  // 同じ種類で選んでいるものの名前（「パンツ・スカート」。多いときは「パンツほか2つ」）
  function keptNames(kind) {
    // サイズは「サイズ M・L」のように頭に1回だけ付ける
    const names = kind === "shop" ? st.keep.shop.map((x) => shortLabel(kind, x.value, x.label))
      : kind === "size" ? st.keep.size : st.keep[kind].map((v) => shortLabel(kind, v, null));
    const text = names.length > 3 ? `${names[0]}ほか${names.length - 1}つ` : names.join("・");
    return kind === "size" ? `サイズ ${text}` : text;
  }

  async function release(kind, value, label) {  // 消す・これだけのどちらでもなくする
    const snap = snapshot();
    const wasKept = isKept(kind, value);
    if (kind === "brand" && hiddenBrands.has(value)) await hiddenBrands.unhide(value);
    pull(st.ex, kind, value);
    pull(st.keep, kind, value);
    save(); refresh(true);
    const name = shortLabel(kind, value, label);
    showToast(wasKept ? `${name} の選択を外しました` : `${name} を戻しました`, { label: "元に戻す", run: () => restoreFrom(snap) });
  }

  async function clearAll() {
    const snap = snapshot();
    for (const n of hiddenBrands.names()) await hiddenBrands.unhide(n);
    st.ex = emptySet(); st.keep = emptySet();
    save(); refresh(true);
    showToast("条件をぜんぶ外しました", { label: "元に戻す", run: () => restoreFrom(snap) });
  }

  // ---------------------------------------------------------------- 条件（上のバー）
  function chipGroup(title, kind, vals, cls, note) {
    return el("div", { class: "narrow-ex-group" },
      el("p", { class: "narrow-ex-title" }, title, note ? el("span", { class: "hint" }, note) : null),
      el("div", { class: "narrow-ex-chips" }, ...vals.map(([v, l]) => el("button", {
        type: "button", class: `chip chip-remove ${cls}`, title: "タップで外す", "aria-label": `${labelOf(kind, v, l)} を外す`,
        onclick: () => release(kind, v, l),
      }, labelOf(kind, v, l), el("span", { "aria-hidden": "true" }, "×")))));
  }
  const pairs = (set, kind) => (kind === "shop" ? set.shop.map((s) => [s.value, s.label]) : (kind === "brand" && set === st.ex ? hiddenBrands.names() : set[kind]).map((v) => [v, null]));
  function renderEx() {
    const k = keepCount(), n = exCount();
    exBtn.replaceChildren(icon("filter"), el("span", {}, k || n ? [k ? `これだけ ${k}` : "", n ? `消した ${n}` : ""].filter(Boolean).join("・") : "まだ条件はありません"));
    exBtn.disabled = !(k || n);
    if (!(k || n)) { exPanel.hidden = true; exBtn.setAttribute("aria-expanded", "false"); }
    const keepGroups = KINDS.map(([kind, title]) => (st.keep[kind].length ? chipGroup(`これだけ: ${title}`, kind, pairs(st.keep, kind), "is-keep") : null)).filter(Boolean);
    const cutGroups = KINDS.map(([kind, title]) => {
      const vals = pairs(st.ex, kind);
      return vals.length ? chipGroup(`消した: ${title}`, kind, vals, "is-cut", kind === "brand" ? "（検索画面の非表示と共通）" : null) : null;
    }).filter(Boolean);
    // replaceChildren は null を「null」という文字で入れるので、null を渡さない
    exPanel.replaceChildren(...keepGroups, ...cutGroups, ...(k || n ? [el("div", { class: "narrow-ex-foot" },
      el("p", { class: "hint" }, "消すとき、素材・特徴が読み取れていない服は残します。"),
      el("button", { type: "button", class: "link-btn", onclick: clearAll }, "ぜんぶ外す"))] : []));
    renderWant();
  }
  exBtn.addEventListener("click", () => {
    const open = exPanel.hidden;
    exPanel.hidden = !open;
    exBtn.setAttribute("aria-expanded", String(open));
  });

  // 探すもの（大きいまとまりのカテゴリ。押すとそれだけを残す・もう一度で外す）
  function renderWant() {
    wantBox.replaceChildren(...catGroups.map((id) => el("button", {
      type: "button", class: "chip", "aria-pressed": String(isKept("category", id)),
      onclick: () => (isKept("category", id) ? release("category", id) : keep("category", id)),
    }, catNames[id] || id)));
  }

  // ---------------------------------------------------------------- 多いものから選ぶ（件数）
  let facets = null, lastTotal = null, deltaTimer = null, showAll = false, facetCtrl = null;
  // 「これだけ」がある種類のタブの件数（その種類の「これだけ」を外して数えたもの）。{ kind, data }
  let tabFacets = null, tabCtrl = null;
  const openGroups = new Set();  // アイテムのタブで子を開いている親
  function renderTabs() {
    tabs.replaceChildren(...KINDS.map(([kind, title]) => el("button", {
      type: "button", role: "tab", class: "narrow-tab", "aria-selected": String(st.tab === kind),
      onclick: () => { st.tab = kind; showAll = false; save(); renderTabs(); renderFacets(); loadTabFacets(); },
    }, title, keepValues(kind).length ? el("span", { class: "narrow-tab-dot", "aria-label": "選択中あり" }) : null)));
  }
  // 「これだけ」のボタン。その種類でまだ何も選んでいない／もう選んでいる（＋足す）／選択中 の3つ。
  // wrap はシートを閉じてから動かすときに使う
  function keepButton(kind, value, label, count, wrap = (fn) => fn) {
    const name = labelOf(kind, value, label);
    const kept = isKept(kind, value);
    const adding = !kept && keptOthers(kind, value).length > 0;
    const n = count ? `（${count.toLocaleString()}点）` : "";
    return el("button", {
      type: "button", class: `narrow-keep-btn ${adding ? "is-add" : ""}`, "aria-pressed": String(kept),
      "aria-label": kept ? `${name} の選択を外す` : adding ? `${name} も足す${n}` : `${name} だけを出す${n}`,
      title: kept ? "タップで外す" : null,
      onclick: wrap(() => (kept ? release(kind, value, label) : keep(kind, value, label))),
    }, kept ? el("span", { "aria-hidden": "true" }, "✓") : null, kept ? "選択中" : adding ? "＋足す" : "これだけ");
  }
  function actionButtons(kind, value, label, count) {
    const name = labelOf(kind, value, label);
    return el("div", { class: "narrow-actions" },
      keepButton(kind, value, label, count),
      KEEP_ONLY.has(kind) ? null : el("button", {
        type: "button", class: "narrow-cut-btn", "aria-label": `${name} を消す${count ? `（${count}点）` : ""}`,
        onclick: () => exclude(kind, value, label),
      }, "消す"));
  }
  // 1行（名前・件数・割合・バー・残す/消す）。base はバーの長さの基準（いちばん多い行か、親の件数）
  function facetRow(kind, f, base, opts = {}) {
    const all = opts.total || 0;  // 割合の分母（そのタブの件数の合計）
    const share = all ? Math.round((f.count / all) * 100) : 0;
    const fill = el("i");
    fill.style.width = `${Math.max(2, (f.count / Math.max(1, base)) * 100)}%`;  // CSP で style 属性は使えない
    const name = opts.name || labelOf(kind, f.value, f.label);
    return el("li", { class: `narrow-facet ${isKept(kind, f.value) ? "is-kept" : ""} ${opts.cls || ""}` },
      opts.toggle || null,
      el("div", { class: "narrow-facet-main" },
        el("span", { class: "narrow-facet-name" }, kind === "color" ? swatch(f.value) : null, name),
        el("span", { class: "narrow-facet-count" }, `${f.count.toLocaleString()}点`, el("small", {}, ` ${share}%`)),
        el("span", { class: "narrow-facet-bar", "aria-hidden": "true" }, fill)),
      actionButtons(kind, f.value, f.label, f.count));
  }

  // アイテムは親（パンツなど）を多い順に、その下に子（デニムなど）を多い順に並べる。
  // 子は親の行の「▸」で開く（残している親と、親が1つだけのときは最初から開く）
  function renderCategoryTree(rows, total) {
    const byId = Object.fromEntries(rows.map((f) => [f.value, f]));
    const parents = rows.filter((f) => isGroup(f.value)).sort((a, b) => b.count - a.count);
    const keptHere = keepValues("category").length > 0;
    const kids = (gid) => rows.filter((f) => parentOf[f.value] === gid).sort((a, b) => b.count - a.count);
    // 親がない子（マスタにない ID など）は最後に並べる
    const orphans = rows.filter((f) => !isGroup(f.value) && !byId[parentOf[f.value]]).sort((a, b) => b.count - a.count);
    const max = Math.max(1, ...parents.map((f) => f.count), ...orphans.map((f) => f.count));
    const items = [];
    for (const g of parents) {
      const children = kids(g.value);
      const open = openGroups.has(g.value) || isKept("category", g.value) || (parents.length === 1 && !keptHere)
        || children.some((c) => isKept("category", c.value));
      const toggle = children.length ? el("button", {
        type: "button", class: "narrow-tree-toggle", "aria-expanded": String(open),
        "aria-label": `${catNames[g.value] || g.value} の中のアイテム（${children.length}）を${open ? "閉じる" : "開く"}`,
        onclick: () => { if (open) { openGroups.delete(g.value); } else openGroups.add(g.value); renderFacets(); },
      }, el("span", { "aria-hidden": "true" }, open ? "▾" : "▸")) : el("span", { class: "narrow-tree-toggle is-empty", "aria-hidden": "true" });
      items.push(facetRow("category", g, max, { name: catNames[g.value] || g.value, cls: "is-parent", toggle, total }));
      if (open) for (const c of children) items.push(facetRow("category", c, g.count, { cls: "is-child", total }));
    }
    for (const o of orphans) items.push(facetRow("category", o, max, { total }));
    facetBox.replaceChildren(el("ul", { class: "narrow-facet-list narrow-tree" }, ...items));
  }

  function renderFacets() {
    // 「これだけ」がある種類は、その種類の「これだけ」を外して数えた件数を使う（まだ届いていなければ待つ）
    const own = keepValues(st.tab).length > 0;
    const src = own ? (tabFacets && tabFacets.kind === st.tab ? tabFacets.data : null) : facets;
    if (!src) { facetBox.replaceChildren(el("p", { class: "hint" }, "数えています…")); return; }
    const total = src.total;
    let rows = (src.facets[st.tab] || []).map((f) => (st.tab === "color" ? { ...f, value: colorId(f.value) } : f));
    if (st.tab === "size") {
      // サイズは小さい順（XS → XL、数字）。並びにないサイズは後ろへ
      const at = (v) => { const i = sizeOrder.indexOf(v); return i < 0 ? 999 : i; };
      rows = [...rows].sort((a, b) => at(a.value) - at(b.value) || b.count - a.count);
    }
    if (!rows.length) { facetBox.replaceChildren(el("p", { class: "hint" }, "候補はありません。")); return; }
    const note = own ? el("p", { class: "hint narrow-facet-note" }, `選択中の${KIND_NAME[st.tab]}を外したときの数です。「＋足す」で、どれかに当たる服を出します。`) : null;
    if (st.tab === "category") {
      renderCategoryTree(rows, total);
      if (note) facetBox.prepend(note);
      return;
    }
    if (st.tab === "blend") {
      renderFeatureAxes(rows, total);
      if (note) facetBox.prepend(note);
      return;
    }
    const max = Math.max(1, ...rows.map((f) => f.count));
    const shown = showAll ? rows : rows.slice(0, FACET_ROWS);
    const more = rows.length > FACET_ROWS ? el("button", { type: "button", class: "link-btn narrow-more", onclick: () => { showAll = !showAll; renderFacets(); } },
      showAll ? "少なく表示" : `もっと見る（${rows.length - FACET_ROWS}）`) : null;
    // replaceChildren は null を「null」という文字で入れるので、null を渡さない
    facetBox.replaceChildren(...[note, el("ul", { class: "narrow-facet-list" }, ...shown.map((f) => facetRow(st.tab, f, max, { total }))), more].filter(Boolean));
  }

  // 特徴は軸（素材の組み合わせ・パンツのディテール・首元 …）ごとに見出しを付けて並べる。
  // アイテムを「これだけ」にしていれば、そのアイテムの軸を先に。各軸は多い順に AXIS_ROWS 行まで
  // （「もっと見る」で全部）。特徴はアイテムで絞って付けているので、パンツだけにすれば首元の軸は出ない
  function renderFeatureAxes(rows, total) {
    const keptCats = new Set(keepValues("category").flatMap((c) => [c, parentOf[c]]).filter(Boolean));
    const forKept = (a) => keptCats.size > 0 && (a.categories || []).some((c) => keptCats.has(c));
    const groups = new Map();
    for (const f of rows) {
      const a = AXIS_OF[f.value] || { id: "other", name: "そのほか", categories: null };
      if (!groups.has(a.id)) groups.set(a.id, { axis: a, rows: [] });
      groups.get(a.id).rows.push(f);
    }
    const order = FEATURE_AXES.map((a) => a.id);
    const at = (id) => { const i = order.indexOf(id); return i < 0 ? 999 : i; };
    const list = [...groups.values()].sort((x, y) =>
      Number(forKept(y.axis)) - Number(forKept(x.axis)) || at(x.axis.id) - at(y.axis.id));
    const max = Math.max(1, ...rows.map((f) => f.count));
    let hidden = 0;
    const sections = list.map(({ axis, rows: rs }) => {
      rs.sort((a, b) => b.count - a.count);
      // 選択中の特徴は、行数の上限より後ろでも出す
      const shown = showAll ? rs : rs.filter((f, i) => i < AXIS_ROWS || isKept("blend", f.value));
      hidden += rs.length - shown.length;
      return el("section", { class: "narrow-axis" },
        el("h3", { class: "narrow-axis-title" }, axis.name, el("small", {}, ` ${rs.length}`)),
        el("ul", { class: "narrow-facet-list" }, ...shown.map((f) => facetRow("blend", f, max, { total }))));
    });
    const more = hidden || showAll ? el("button", { type: "button", class: "link-btn narrow-more", onclick: () => { showAll = !showAll; renderFacets(); } },
      showAll ? "少なく表示" : `もっと見る（${hidden}）`) : null;
    facetBox.replaceChildren(...[...sections, more].filter(Boolean));
  }

  // 「これだけ」がある種類のタブの件数を、その種類の「これだけ」を外して数え直す
  async function loadTabFacets() {
    tabCtrl?.abort();
    tabCtrl = null;
    const kind = st.tab;
    if (!keepValues(kind).length) { tabFacets = null; return; }
    const c = new AbortController();
    tabCtrl = c;
    const p = params(kind);
    p.set("limit", "60");
    try {
      const data = await getJSON(`/api/narrow/facets?${p}`, c.signal);
      if (c !== tabCtrl) return;
      tabFacets = { kind, data };
      renderFacets();
    } catch (e) {
      if (e.name === "AbortError" || c !== tabCtrl) return;
      if (st.tab === kind) facetBox.replaceChildren(notice(e.message, loadTabFacets));
    }
  }
  async function loadFacets() {
    facetCtrl?.abort();
    const c = new AbortController();
    facetCtrl = c;
    const p = params();
    p.set("limit", "60");  // アイテムは親と子をあわせて 60 近くある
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
      // カードをその場で外したあとも「さらに表示」が正しく出るように、件数を一覧にも反映する
      if (!listCtrl) { listTotal = data.total; moreBox.hidden = !listTotal || next > listTotal; }
      renderTabs();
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
    if (kind === "color") {
      // 色を消す: 色がすべて消した色の服だけ（サーバーと同じ）
      const fams = (p.color_families || []).map(colorId);
      return fams.length > 0 && fams.every((f) => st.ex.color.includes(f));
    }
    return false;
  }
  // 消したものに当たるカードをその場で外す（並びは変わらないので、残りの続きから読み込める）
  function dropCards(kind, value) {
    // 読み込み中の続きは、古い位置から取っているので止める（refresh で残りの続きから取り直す）
    if (listCtrl) { listCtrl.abort(); listCtrl = null; }
    for (const card of [...grid.children]) {
      const p = loaded.get(card.dataset.key);
      if (p && matches(kind, value, p)) { card.remove(); loaded.delete(card.dataset.key); }
    }
    next = loaded.size + 1;
  }

  let hitSizes = {};  // 残したサイズ・色で買えるサイズ（カードで強調）
  function card(p, groups) {
    const k = productKey(p);
    const hits = hitSizes[k];
    const c = productCard(p, { group: groups[k], hitSizes: hits ? new Set(hits) : undefined, features: keepValues("blend"), onHideBrand: (name) => exclude("brand", name) });
    c.querySelector(".card-body")?.append(el("button", {
      type: "button", class: "narrow-card-cut", "aria-haspopup": "dialog",
      "aria-label": `${p.product_name || "この服"}から、消す・これだけを選ぶ`, onclick: () => openCutSheet(p),
    }, el("span", { "aria-hidden": "true" }, "±"), "選ぶ"));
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
      hitSizes = { ...(append ? hitSizes : {}), ...(data.hit_sizes || {}) };
      for (const x of data.products) {
        const k = productKey(x);
        if (loaded.has(k)) continue;
        loaded.set(k, x);
        grid.append(card(x, data.groups));
      }
      next = loaded.size + 1;
      listTotal = data.total;
      // 残す条件（素材・特徴・サイズ・色）で、読み取れていないため判定できない服の数
      const unknown = data.counts ? data.counts.unknown : 0;
      unknownNote.hidden = !unknown;
      unknownNote.textContent = unknown ? `ほかに、素材・特徴・サイズ別の在庫・色が読み取れず判定できない服が ${unknown.toLocaleString()}点あります（出していません）。` : "";
      if (!data.total) listMsg.replaceChildren(emptyState("残っている服がありません", "条件を外すと、また表示されます。"));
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

  // ---------------------------------------------------------------- カードの「選ぶ」
  function openCutSheet(p) {
    const opts = [];
    if (p.master_brand) opts.push(["brand", p.master_brand, null]);
    // アイテムは細かいもの（スウェットなど）を先に、大きいまとまり（トップス）をあとに
    const cats = [...(p.own_category_ids || [])].sort((a, b) => Number(isGroup(a)) - Number(isGroup(b)));
    for (const c of cats) opts.push(["category", c, null]);
    for (const m of p.materials || []) if (m.material && !opts.some(([k, v]) => k === "material" && v === m.material)) opts.push(["material", m.material, null]);
    if (p.material_label && p.material_label.label) opts.push(["blend", p.material_label.label, null]);
    for (const f of p.fabric_features || []) if (f && f.label) opts.push(["blend", f.label, null]);
    if (p.shop && p.shop.shop_id) opts.push(["shop", p.shop.shop_id, p.shop.name]);
    const colors = (p.stock_color_families && p.stock_color_families.length ? p.stock_color_families : p.color_families) || [];
    // 色は系統の一覧にあるものだけ（ない名前を送ると API が 400 を返す）
    for (const c of colors) if (colorIdByName[c] && !opts.some(([k, v]) => k === "color" && v === colorId(c))) opts.push(["color", colorId(c), null]);
    for (const z of new Set(p.stock_sizes || [])) if (z) opts.push(["size", z, null]);
    const close = () => sheet.close();
    const act = (fn) => () => { close(); fn(); };
    sheet.replaceChildren(
      el("div", { class: "sheet-header" },
        el("h2", { id: "narrow-sheet-title" }, "この服から選ぶ"),
        el("button", { type: "button", class: "link-btn", onclick: close }, "閉じる")),
      el("div", { class: "sheet-body" },
        el("p", { class: "hint narrow-sheet-name" }, p.product_name || ""),
        el("ul", { class: "narrow-sheet-list" }, ...opts.map(([kind, value, label]) => {
          const name = labelOf(kind, value, label);
          return el("li", { class: `narrow-sheet-opt ${isKept(kind, value) ? "is-kept" : ""}` },
            el("span", { class: "narrow-sheet-kind" }, KIND_NAME[kind]),
            el("span", { class: "narrow-sheet-text" }, kind === "color" ? swatch(value) : null,
              kind === "material" ? `${name}を含む服` : kind === "size" ? `${value}（在庫あり）` : name),
            keepButton(kind, value, label, 0, act),
            KEEP_ONLY.has(kind) ? el("span") : el("button", { type: "button", class: "narrow-cut-btn", onclick: act(() => exclude(kind, value, label)) }, "消す"));
        })),
        opts.some(([k]) => k === "material")
          ? el("p", { class: "hint" }, "素材で消すと、その素材が少しでも入っている服を消します（読み取れていない服は残ります）。「これだけ」にすると、その素材が入っている服だけを出します（読み取れていない服は出しません）。")
          : null,
        opts.some(([k]) => k === "color" || k === "size")
          ? el("p", { class: "hint" }, "色を消すと、その色しかない服を消します（ほかの色があれば残ります）。サイズ・色を「これだけ」にすると、その色・サイズの在庫がある服だけを出します。")
          : null));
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
    loadTabFacets();
    if (list) loadList(false);
    else if (!grid.children.length || loaded.size < PAGE / 2) loadList(loaded.size > 0);
  }

  renderGender();
  renderTabs();
  renderFacets();
  await hiddenBrands.ready();
  refresh(true);
}
