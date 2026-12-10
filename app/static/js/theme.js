// テーマ（チャコール＝既定 / ライト）。描画の前に決めて、ちらつかせない。保存はこのブラウザだけ。
// CSP（script-src 'self'）でインラインのスクリプトは使えないので、head で同期的に読み込む。
(function () {
  try {
    var t = JSON.parse(localStorage.getItem("fs:theme"));
    if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
  } catch (e) { /* 保存できない環境は既定のまま */ }
})();
