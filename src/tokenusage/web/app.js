"use strict";

const REFRESH_MS = 60000;
const TIMEOUT_MS = 60000;
const ROLL_MS = 600;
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
const state = {
  period: "24h", detail: "models", report: null, point: null, pinned: false, request: null, triedAt: 0,
};
/* 端末で「動きを減らす」を選んでいる人には、動かさずに結果だけを出す */
const calm = matchMedia("(prefers-reduced-motion: reduce)");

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

/* 前の数字から新しい数字へ、数えるように動かす。見えていないときは動かさず、正しい数字をすぐ出す */
const rolls = new Map();
function roll(name, node, value, format) {
  const before = rolls.get(name);
  cancelAnimationFrame(before?.frame);
  const from = before?.shown ?? 0;
  const now = { shown: value, frame: 0 };
  rolls.set(name, now);
  if (calm.matches || document.hidden || from === value) {
    node.textContent = format(value);
    return;
  }
  const start = performance.now();
  const step = (time) => {
    const left = 1 - Math.min(1, Math.max(0, (time - start) / ROLL_MS));
    now.shown = left ? value - (value - from) * left ** 4 : value;
    node.textContent = format(now.shown);
    if (left) now.frame = requestAnimationFrame(step);
  };
  step(start);
}

const wholeNumber = (value) => fullNumber.format(Math.round(value));

/* 入れ替わった行を、上から順に出す */
function enter(rows) {
  if (calm.matches) return;
  [...rows].slice(0, 16).forEach((row, i) => row.animate(
    [{ opacity: 0, transform: "translateY(6px)" }, { opacity: 1, transform: "none" }],
    { duration: 220, delay: i * 16, easing: "ease-out", fill: "backwards" },
  ));
}

function renderTools(report) {
  roll("headline", byId("total-tokens"), report.totals.tokens, wholeNumber);
  byId("total-sessions").textContent = `${fullNumber.format(report.totals.sessions)} セッション`;
  byId("tools").replaceChildren(...report.tools.map((tool) => {
    const row = element("li");
    const name = element("span", "name");
    name.append(element("span", `key ${tool.id}`), tool.name);
    row.append(name);
    if (tool.status === "ok") {
      row.dataset.key = tool.id;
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

let plot = null;

function renderChart(report, drawing = false) {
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
  const root = svg("svg", { width, height, "aria-hidden": "true", class: drawing ? "drawing" : "" });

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

  const cursor = svg("line", { class: "cursor", x1: 0, x2: 0, y1: area.top, y2: area.bottom });
  root.append(cursor);
  const marks = tools.map((tool) => {
    const mark = svg("g", { class: "mark" });
    mark.append(svg("circle", { class: tool.id, r: 5 }));
    root.append(svg("polyline", {
      class: tool.id,
      "data-key": tool.id,
      pathLength: 1,
      points: tool.series.map((value, i) => `${x(i)},${y(value)}`).join(" "),
    }), mark);
    return mark;
  });
  chart.replaceChildren(root);
  chart.pointAt = (offset) => Math.max(0, Math.min(count - 1,
    Math.round(((offset - area.left) / (area.right - area.left)) * (count - 1))));
  plot = { width, tools, marks, cursor, x, y, withYear };
  showPoint();
}

/* 図は描き直さず、点と縦の線だけを動かす。描き直すと、なめらかに追いかけられない */
function showPoint() {
  const { report } = state;
  const { tools, marks, cursor, x, y, withYear } = plot;
  const last = report.times.length - 1;
  const point = Math.min(state.point ?? last, last);
  const chart = byId("chart");
  chart.classList.toggle("reading", state.point !== null);
  chart.classList.toggle("pinned", state.pinned);
  cursor.style.transform = `translateX(${x(point)}px)`;
  marks.forEach((mark, i) => {
    mark.style.transform = `translate(${x(point)}px, ${y(tools[i].series[point])}px)`;
  });
  const time = timeLabel(report.times[point].start, report.unit, withYear);
  byId("readout").replaceChildren(
    element("span", "", state.pinned ? `${time}（固定中）` : time),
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
    ["処理トークン", totals.tokens, wholeNumber],
    ["キャッシュされた入力", totals.cached_input_tokens, wholeNumber],
    ["キャッシュされていない入力", totals.uncached_input_tokens, wholeNumber],
    ["出力", totals.output_tokens, wholeNumber],
    ["金額の目安", totals.cost_usd, (value) => money({ ...totals, cost_usd: value })],
    ["キャッシュによる節約", totals.savings_usd, (value) => dollars.format(value)],
  ];
  byId("totals").replaceChildren(...rows.map(([name, value, format]) => {
    const row = element("div");
    const cell = element("dd");
    if (value === null) {
      cancelAnimationFrame(rolls.get(name)?.frame);
      rolls.delete(name);
      cell.textContent = "単価が未登録";
    } else {
      roll(name, cell, value, format);
    }
    row.append(element("dt", "", name), cell);
    return row;
  }));
}

function renderUnrecorded({ unrecorded }) {
  const line = byId("unrecorded");
  line.hidden = !unrecorded;
  if (!unrecorded) return;
  const missing = unrecorded.sessions_without_totals;
  line.textContent = `応答の記録にない分の目安（Claude Code。合計には含めていません）：約${
    shortNumber.format(unrecorded.tokens)}トークン、${money(unrecorded)}。比べられたのは、Claude Code の記録にあるトークンの${
    percent(unrecorded.compared_share)}です。${missing
    ? `${fullNumber.format(unrecorded.sessions)}セッションのうち${fullNumber.format(missing)}は、比べる累計の記録がなく、入っていません。` : ""}`;
}

let shares = {};

function renderKinds(report) {
  const before = shares;
  shares = Object.fromEntries(report.kinds.map((kind) => [kind.id, kind.share]));
  byId("kinds-bar").replaceChildren(...report.kinds.filter((kind) => kind.tokens).map((kind) => {
    const part = element("span", `kind ${kind.id}`);
    part.dataset.key = kind.id;
    part.style.flexGrow = kind.share;
    if (!calm.matches && before[kind.id] !== kind.share) {
      part.animate([{ flexGrow: before[kind.id] ?? 0 }, { flexGrow: kind.share }],
        { duration: ROLL_MS, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)" });
    }
    return part;
  }));
  byId("kinds").replaceChildren(...report.kinds.map((kind) => {
    const row = element("li");
    row.dataset.key = kind.id;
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

function render(changed) {
  const report = state.report;
  if (!report) return;
  byId("content").hidden = false;
  renderTools(report);
  renderChart(report, changed);
  renderTotals(report);
  renderUnrecorded(report);
  renderKinds(report);
  renderDetail(report);
  if (changed) enter(byId("detail-rows").children);
  emphasizeTools();
  emphasizeKinds();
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
  for (const button of byId(id).querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.value === value));
  }
  placeThumb(byId(id));
}

/* 選んでいるボタンの下地を、押した先まで滑らせる */
function placeThumb(group) {
  const button = group.querySelector('[aria-pressed="true"]');
  const thumb = group.querySelector(".thumb");
  if (!thumb || !button.offsetWidth) return;
  thumb.style.width = `${button.offsetWidth}px`;
  thumb.style.transform = `translateX(${button.offsetLeft}px)`;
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

/* 同じ期間の更新では、時刻が進んで並びがずれても、読んでいた時刻を指し続ける */
function keepPoint(before, after) {
  if (state.point === null) return;
  const { start } = before.times[state.point];
  const point = before.period === after.period ? after.times.findIndex((time) => time.start === start) : -1;
  state.point = point < 0 ? null : point;
  state.pinned = state.pinned && point >= 0;
}

async function load() {
  state.request?.abort();
  const request = new AbortController();
  state.request = request;
  byId("content").setAttribute("aria-busy", "true");
  try {
    const data = await fetchReport(request.signal);
    if (request.signal.aborted) return;
    const changed = state.report?.period !== data.period;
    if (state.report) keepPoint(state.report, data);
    state.report = data;
    try {
      render(changed);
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
  byId(id).prepend(element("span", "thumb"));
  new ResizeObserver(() => placeThumb(byId(id))).observe(byId(id));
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
  showPoint();
}

/* 押した所から輪を広げる */
function ripple() {
  if (calm.matches) return;
  plot.marks.forEach((mark, i) => {
    const ring = svg("circle", { class: `ring ${plot.tools[i].id}`, r: 5 });
    mark.prepend(ring);
    ring.animate([{ transform: "scale(1)", opacity: 0.8 }, { transform: "scale(4)", opacity: 0 }],
      { duration: 450, easing: "ease-out" }).finished.finally(() => ring.remove());
  });
}

/* 行に載せると、同じ印の付いた線や帯を目立たせる。押すと固定し、もう一度押すと外す。
   どの値も文字で出ているので、これが使えなくても読める内容は変わらない */
function connectEmphasis(sources, targets) {
  let hovered = null;
  let fixed = null;
  /* 外した直後の行。離れるまで目立たせず、載せたままでも外れたことが分かるようにする */
  let released = null;
  const keyOf = (event) => event.target.closest("[data-key]")?.dataset.key ?? null;
  const show = () => {
    for (const area of targets.map(byId)) {
      const active = area.querySelector(`[data-key="${hovered ?? fixed}"]`);
      area.classList.toggle("focused", Boolean(active));
      for (const item of area.querySelectorAll("[data-key]")) {
        item.classList.toggle("active", item === active);
        item.classList.toggle("fixed", item.dataset.key === fixed);
      }
    }
  };
  for (const area of sources.map(byId)) {
    area.addEventListener("pointerover", (event) => {
      if (event.pointerType !== "mouse") return;
      const key = keyOf(event);
      if (key !== released) released = null;
      hovered = released ? null : key;
      show();
    });
    area.addEventListener("pointerleave", () => {
      hovered = null;
      released = null;
      show();
    });
    area.addEventListener("click", (event) => {
      const key = keyOf(event);
      if (!key) return;
      released = fixed === key ? key : null;
      fixed = released ? null : key;
      if (released) hovered = null;
      show();
    });
  }
  return show;
}

const emphasizeTools = connectEmphasis(["tools"], ["tools", "chart"]);
const emphasizeKinds = connectEmphasis(["kinds", "kinds-bar"], ["kinds", "kinds-bar"]);

connectSwitch("periods", (value) => {
  state.period = value;
  load();
});
connectSwitch("details", (value) => {
  state.detail = value;
  if (!state.report) return;
  renderDetail(state.report);
  enter(byId("detail-rows").children);
});

const chart = byId("chart");
const pointUnder = (event) => chart.pointAt(event.clientX - chart.getBoundingClientRect().left);
const pointerMove = (event) => {
  if (plot && !state.pinned) movePoint(pointUnder(event));
};
chart.addEventListener("pointermove", pointerMove);
chart.addEventListener("pointerdown", pointerMove);
chart.addEventListener("pointerleave", (event) => {
  if (event.pointerType === "mouse" && !state.pinned) movePoint(null);
});
/* マウスは離れると最新の点に戻るので、押した点を固定できるようにする。指では元から残る */
chart.addEventListener("click", (event) => {
  if (!plot) return;
  state.pinned = !state.pinned && event.pointerType === "mouse";
  state.point = pointUnder(event);
  showPoint();
  ripple();
});
/* 固定した後にほかの場所を押していても、Esc で外せるようにする */
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !plot) return;
  if (!state.pinned && document.activeElement !== chart) return;
  state.pinned = false;
  movePoint(null);
});
chart.addEventListener("keydown", (event) => {
  const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
  if (!move || !state.report) return;
  event.preventDefault();
  const last = state.report.times.length - 1;
  movePoint(Math.max(0, Math.min(last, (state.point ?? last) + move)));
});
new ResizeObserver(() => {
  if (!plot || plot.width === chart.clientWidth) return;
  renderChart(state.report);
  emphasizeTools();
}).observe(chart);

/* 表示中だけ更新する。読み込みの途中なら、取り消さずに終わるのを待つ。
   隠れている間に古くなったら、見えたときにすぐ更新する */
const refreshIfStale = () => {
  if (!document.hidden && !state.request && Date.now() - state.triedAt >= REFRESH_MS) load();
};
setInterval(refreshIfStale, 5000);
document.addEventListener("visibilitychange", refreshIfStale);
load();
