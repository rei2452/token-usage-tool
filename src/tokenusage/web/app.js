"use strict";

const REFRESH_MS = 60000;
const TIMEOUT_MS = 60000;
const KIND_NAMES = {
  input: "入力",
  cache_read: "キャッシュの読み取り",
  cache_write: "キャッシュの書き込み",
  thinking: "思考中",
  other_output: "その他の出力",
};
const PERIOD_NAMES = { "24h": "24時間", "7d": "7日", "30d": "30日", all: "全期間" };
const STATUS_NAMES = { no_records: "記録なし", unreadable: "記録を読めません", unsupported: "未対応" };

const fullNumber = new Intl.NumberFormat("ja-JP");
const shortNumber = new Intl.NumberFormat("ja-JP", { notation: "compact", maximumFractionDigits: 1 });
const dollars = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });

const byId = (id) => document.getElementById(id);
const state = { period: "24h", detail: "models", report: null, point: null, request: null, triedAt: 0 };

/* 記録から来た文字は必ず textContent で入れ、HTML として解釈させない */
function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function svg(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

function percent(share) {
  return share > 0 && share < 0.001 ? "0.1%未満" : `${(share * 100).toFixed(1)}%`;
}

function money(item) {
  if (item.cost_usd === null) return "単価が未登録";
  return dollars.format(item.cost_usd) + (item.unpriced_tokens ? "（一部未登録）" : "");
}

/* 区切りの時刻はサーバーが現地時間で付けた文字のまま使い、ブラウザで変換しない */
function timeLabel(start, unit, withYear = false) {
  const year = withYear ? `${start.slice(0, 4)}/` : "";
  const day = `${year}${Number(start.slice(5, 7))}/${Number(start.slice(8, 10))}`;
  return unit === "hour" ? `${day} ${start.slice(11, 16)}` : day;
}

/* 年をまたぐ期間では、同じ月日が2つ並ばないように年も出す */
function crossesYears(report) {
  return report.times[0].start.slice(0, 4) !== report.times.at(-1).start.slice(0, 4);
}

function axisLabel(start, unit, withYear) {
  return unit === "hour" ? start.slice(11, 16) : timeLabel(start, unit, withYear);
}

function renderTools(report) {
  byId("total-tokens").textContent = fullNumber.format(report.totals.tokens);
  byId("total-sessions").textContent = `${fullNumber.format(report.totals.sessions)} セッション`;
  byId("tools").replaceChildren(...report.tools.map((tool) => {
    const row = element("li");
    const name = element("span", "name");
    name.append(element("span", `key ${tool.id}`), tool.name);
    row.append(name);
    if (tool.status === "ok") {
      row.append(
        element("span", "value", shortNumber.format(tool.tokens)),
        element("span", "value sub", percent(tool.share)),
        element("span", "value", money(tool)),
        element("span", "value sub", `${fullNumber.format(tool.sessions)} セッション`),
      );
    } else {
      row.append(element("span", "sub", STATUS_NAMES[tool.status]));
    }
    return row;
  }));
}

/* 目盛りを 1、2、5 の倍数にそろえる */
function niceStep(max) {
  const rough = Math.max(max, 4) / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  return [1, 2, 5, 10].find((factor) => factor * power >= rough) * power;
}

function renderChart(report) {
  const chart = byId("chart");
  const tools = report.tools.filter((tool) => tool.status === "ok");
  const width = chart.clientWidth;
  const height = chart.clientHeight;
  const area = { left: 56, right: width - 12, top: 10, bottom: height - 24 };
  const max = Math.max(0, ...tools.flatMap((tool) => tool.series));
  const step = niceStep(max);
  const top = Math.max(step, Math.ceil(max / step) * step);
  const count = report.times.length;
  const x = (i) => (count === 1 ? (area.left + area.right) / 2
    : area.left + ((area.right - area.left) * i) / (count - 1));
  const y = (value) => area.bottom - ((area.bottom - area.top) * value) / top;
  const root = svg("svg", { width, height, "aria-hidden": "true" });

  for (let value = 0; value <= top; value += step) {
    root.append(
      svg("line", { class: "grid", x1: area.left, x2: area.right, y1: y(value), y2: y(value) }),
      svg("text", { x: area.left - 8, y: y(value) + 4, "text-anchor": "end" }, shortNumber.format(value)),
    );
  }
  const withYear = crossesYears(report);
  const labelWidth = withYear ? 100 : 64;
  const every = Math.max(1, Math.ceil(count / Math.max(1, Math.floor((area.right - area.left) / labelWidth))));
  for (let i = count - 1; i >= 0; i -= every) {
    const anchor = count > 1 && i === count - 1 ? "end" : "middle";
    root.append(svg("text", { x: x(i), y: height - 6, "text-anchor": anchor },
      axisLabel(report.times[i].start, report.unit, withYear)));
  }

  const point = state.point === null ? count - 1 : Math.min(state.point, count - 1);
  if (state.point !== null) {
    root.append(svg("line", { class: "cursor", x1: x(point), x2: x(point), y1: area.top, y2: area.bottom }));
  }
  for (const tool of tools) {
    root.append(svg("polyline", {
      class: tool.id,
      points: tool.series.map((value, i) => `${x(i)},${y(value)}`).join(" "),
    }));
    root.append(svg("circle", { class: tool.id, cx: x(point), cy: y(tool.series[point]), r: 5 }));
  }
  chart.replaceChildren(root);
  chart.pointAt = (offset) => Math.max(0, Math.min(count - 1,
    Math.round(((offset - area.left) / (area.right - area.left)) * (count - 1))));

  byId("readout").replaceChildren(
    element("span", "", timeLabel(report.times[point].start, report.unit, withYear)),
    ...tools.map((tool) => {
      const item = element("span");
      item.append(element("span", `key ${tool.id}`), `${tool.name} `,
        element("strong", "", fullNumber.format(tool.series[point])));
      return item;
    }),
  );
}

function renderTotals(report) {
  const totals = report.totals;
  const rows = [
    ["処理トークン", fullNumber.format(totals.tokens)],
    ["キャッシュされた入力", fullNumber.format(totals.cached_input_tokens)],
    ["キャッシュされていない入力", fullNumber.format(totals.uncached_input_tokens)],
    ["出力", fullNumber.format(totals.output_tokens)],
    ["金額の目安", money(totals)],
    ["キャッシュによる節約", totals.savings_usd === null ? "単価が未登録" : dollars.format(totals.savings_usd)],
  ];
  byId("totals").replaceChildren(...rows.map(([name, value]) => {
    const row = element("div");
    row.append(element("dt", "", name), element("dd", "", value));
    return row;
  }));
}

function renderKinds(report) {
  byId("kinds-bar").replaceChildren(...report.kinds.filter((kind) => kind.tokens).map((kind) => {
    const part = element("span", `kind ${kind.id}`);
    part.style.flexGrow = kind.share;
    return part;
  }));
  byId("kinds").replaceChildren(...report.kinds.map((kind) => {
    const row = element("li");
    const name = element("span", "name");
    name.append(element("span", `key kind ${kind.id}`), KIND_NAMES[kind.id]);
    row.append(name, element("span", "value", fullNumber.format(kind.tokens)),
      element("span", "value sub", percent(kind.share)));
    return row;
  }));
}

function renderDetail(report) {
  const models = state.detail === "models";
  byId("detail-name").textContent = models ? "モデル" : "時間";
  const withYear = crossesYears(report);
  const items = models ? report.models : [...report.times].reverse();
  const rows = items.map((item) => {
    const row = element("tr");
    const name = element("th", "", models ? undefined : timeLabel(item.start, report.unit, withYear));
    name.scope = "row";
    if (models) name.append(element("span", `key ${item.tool}`), item.model);
    row.append(name, element("td", "money", money(item)), element("td", "", percent(item.share)),
      element("td", "", fullNumber.format(item.tokens)));
    return row;
  });
  if (!rows.length) {
    const cell = element("td", "sub", "この期間の記録はありません");
    cell.colSpan = 4;
    const row = element("tr");
    row.append(cell);
    rows.push(row);
  }
  byId("detail-rows").replaceChildren(...rows);
}

function render() {
  const report = state.report;
  if (!report) return;
  byId("content").hidden = false;
  renderTools(report);
  renderChart(report);
  renderTotals(report);
  renderKinds(report);
  renderDetail(report);
  byId("unpriced").hidden = !report.unpriced_models.length;
  byId("unpriced").textContent = `単価が未登録のため金額に含めていないモデル：${report.unpriced_models.join("、")}`;
  const broken = report.tools.filter((tool) => tool.broken_lines)
    .map((tool) => `${tool.name} ${fullNumber.format(tool.broken_lines)}行`);
  byId("broken").hidden = !broken.length;
  byId("broken").textContent = `読めないため合計に含めていない記録の行（全期間）：${broken.join("、")}。増え続けるときは、記録の形が変わったおそれがあります。`;
  const generated = report.generated_at;
  byId("updated").textContent = `${timeLabel(generated, "hour")} 時点。単価は ${report.pricing_checked_on} に確認。`;
}

function press(id, value) {
  for (const button of byId(id).children) {
    button.setAttribute("aria-pressed", String(button.dataset.value === value));
  }
}

async function fetchReport(signal) {
  let response;
  let data;
  try {
    // 応答のないまま止まると自動更新も止まるので、待つ時間に上限を付ける
    const limited = AbortSignal.any([signal, AbortSignal.timeout(TIMEOUT_MS)]);
    response = await fetch(`/api/usage?period=${state.period}`, { signal: limited });
    data = await response.json();
  } catch (error) {
    if (signal.aborted) throw error;
    if (error.name === "TimeoutError") {
      throw new Error("サーバーの応答がありません。黒い画面を閉じて、起動.bat を実行し直してください。");
    }
    throw new Error("サーバーにつながりません。起動.bat を実行してください。");
  }
  if (!response.ok) throw new Error(data.error);
  return data;
}

/* 選んだ期間を読めなかったら、ボタンを表示中の数字の期間に戻す */
function showFailure(error) {
  let message = `更新できませんでした。${error.message}`;
  if (state.report) {
    state.period = state.report.period;
    press("periods", state.period);
    message += ` 表示中の数字は、前に読んだ${PERIOD_NAMES[state.period]}のものです。`;
  }
  byId("status").textContent = message;
}

async function load() {
  state.request?.abort();
  const request = new AbortController();
  state.request = request;
  byId("content").setAttribute("aria-busy", "true");
  try {
    const data = await fetchReport(request.signal);
    if (request.signal.aborted) return;
    if (state.report?.period !== data.period) state.point = null;
    state.report = data;
    try {
      render();
    } catch (error) {
      console.error(error);
      byId("status").textContent = "画面を正しく表示できませんでした。数字が古いか、欠けています。";
      return;
    }
    byId("status").textContent = data.files_failed
      ? `読めなかった記録が ${data.files_failed} 件あります。次の更新でもう一度読みます。` : "";
  } catch (error) {
    if (request.signal.aborted) return;
    console.error(error);
    showFailure(error);
  } finally {
    if (state.request === request) {
      state.request = null;
      state.triedAt = Date.now();
      byId("content").setAttribute("aria-busy", "false");
    }
  }
}

function connectSwitch(id, onChange) {
  byId(id).addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    press(id, button.dataset.value);
    onChange(button.dataset.value);
  });
}

function movePoint(point) {
  if (!state.report || point === state.point) return;
  state.point = point;
  renderChart(state.report);
}

connectSwitch("periods", (value) => {
  state.period = value;
  load();
});
connectSwitch("details", (value) => {
  state.detail = value;
  if (state.report) renderDetail(state.report);
});

const chart = byId("chart");
const pointerMove = (event) => {
  if (chart.pointAt) movePoint(chart.pointAt(event.clientX - chart.getBoundingClientRect().left));
};
chart.addEventListener("pointermove", pointerMove);
chart.addEventListener("pointerdown", pointerMove);
chart.addEventListener("pointerleave", (event) => {
  if (event.pointerType === "mouse") movePoint(null);
});
chart.addEventListener("keydown", (event) => {
  const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
  if (!move || !state.report) return;
  event.preventDefault();
  const last = state.report.times.length - 1;
  movePoint(Math.max(0, Math.min(last, (state.point ?? last) + move)));
});
new ResizeObserver(() => {
  if (state.report) renderChart(state.report);
}).observe(chart);

/* 表示中だけ更新する。読み込みの途中なら、取り消さずに終わるのを待つ。
   隠れている間に古くなったら、見えたときにすぐ更新する */
const refreshIfStale = () => {
  if (!document.hidden && !state.request && Date.now() - state.triedAt >= REFRESH_MS) load();
};
setInterval(refreshIfStale, 5000);
document.addEventListener("visibilitychange", refreshIfStale);
load();
