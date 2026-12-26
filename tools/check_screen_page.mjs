/* ページの中で動く部品。画面に出ているものを、API の値から組み立てた正しい表示と比べ、違うものだけを返す。
   文字にしてページへ送るので、この関数の外にあるものは使えない */
export function pageTools({ width, still: quiet }) {
  const all = (selector) => [...document.querySelectorAll(selector)];
  const one = (selector) => document.querySelector(selector);
  const text = (selector) => one(selector).textContent;
  const style = (item) => getComputedStyle(item);
  const box = (item) => item.getBoundingClientRect();
  const pause = (ms) => new Promise((done) => setTimeout(done, ms));
  const between = (value, from, to) => value > Math.min(from, to) && value < Math.max(from, to);
  const name = (item) => item.outerHTML.slice(0, 80);
  const differences = (pairs) => Object.entries(pairs)
    .filter(([, [got, want]]) => JSON.stringify(got) !== JSON.stringify(want))
    .map(([place, [got, want]]) => ({ 所: place, 画面: got, 正しくは: want }));

  const CLEAR = "rgba(0, 0, 0, 0)";
  const BACKGROUND = "rgb(22, 22, 22)";
  const LINE = "rgb(44, 44, 44)";
  const TEXT = "rgb(242, 242, 242)";
  const SUB = "rgb(163, 163, 163)";
  const COLORS = { "claude-code": "rgb(217, 119, 87)", codex: TEXT, antigravity: "rgb(143, 126, 231)" };

  /* 数字と時刻の、正しい書き方 */
  const full = (number) => number.toLocaleString("ja-JP");
  const short = (number) => number.toLocaleString("ja-JP", { notation: "compact", maximumFractionDigits: 1 });
  const dollar = (number) => number.toLocaleString("en-US", { style: "currency", currency: "USD" });
  const rate = (share) => (share > 0 && share < 0.001 ? "0.1%未満" : `${(share * 100).toFixed(1)}%`);
  const cost = (item) => (item.cost_usd === null ? "単価が未登録"
    : dollar(item.cost_usd) + (item.unpriced_tokens ? "（一部未登録）" : ""));
  const year = (start) => start.slice(0, 4);
  const day = (start) => `${Number(start.slice(5, 7))}/${Number(start.slice(8, 10))}`;
  const hour = (start) => start.slice(11, 16);
  /* 期間が年をまたぐときは、年も付ける */
  const date = (start, { times }) => (
    year(times[0].start) === year(times.at(-1).start) ? day(start) : `${year(start)}/${day(start)}`);
  const time = (start, report) => date(start, report) + (report.unit === "hour" ? ` ${hour(start)}` : "");

  const usage = async () => (await fetch(`/api/usage?period=${state.period}`)).json();
  const readTools = (report) => report.tools.filter((tool) => tool.status === "ok");
  const linePoints = (id) => [...one(`#chart polyline[data-key="${id}"]`).points];

  /* 待つ */
  const until = async (ready, what, ms = 10000) => {
    const end = performance.now() + ms;
    while (!ready()) {
      if (performance.now() > end) throw new Error(`${what}が${ms / 1000}秒たっても終わりません`);
      await pause(20);
    }
  };
  /* 操作が画面に伝わるまで */
  const frame = () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
  const still = async () => {
    await frame();
    await until(() => !document.getAnimations().length, "動き");
  };
  /* 読み込みと、数え上げを含むすべての動きが終わるまで */
  const rest = async () => {
    await until(() => !state.request, "読み込み");
    await pause(ROLL_MS + 100);
    await still();
  };

  /* 動きを減らす設定のときに、動いてしまったもの */
  const moved = new Set();
  const watch = () => {
    for (const { effect } of document.getAnimations()) moved.add(name(effect.target));
    requestAnimationFrame(watch);
  };
  if (quiet) watch();

  /* 横にはみ出した幅。はみ出すと innerWidth も広がることがあるので、決めた幅と比べる。
     scrollWidth は左にはみ出しても増えないので、左は1つずつ端の位置を見る */
  const overflow = () => Math.max(0, document.documentElement.scrollWidth - width,
    ...all("main, main *").map((item) => -Math.round(box(item).left)));

  /* 出ているはずなのに、人の目には見えない文字。settled でなければ、変わる途中の色は見ない */
  const unseenText = (settled) => all("main *").filter((item) => {
    const words = [...item.childNodes].some((node) => node.nodeType === Node.TEXT_NODE && node.data.trim());
    if (!words || item.closest("[hidden]")) return false;
    const { left, top, width: wide, height } = box(item);
    const { visibility, color, fill, fontSize } = style(item);
    const [x, y] = [left + wide / 2, top + height / 2];
    const front = y < innerHeight ? document.elementFromPoint(x, y) : item;
    return !wide || !height || visibility !== "visible" || parseFloat(fontSize) < 12
      || !(front && (front.contains(item) || item.contains(front)))
      || (settled && ![TEXT, SUB].includes(item instanceof SVGElement ? fill : color));
  }).map(name);

  /* 出ているはずなのに、見えない図 */
  const unseenShapes = () => all(`.key, .thumb, #kinds-bar span, #chart svg, #chart .grid, #chart .cursor,
    #chart polyline, #chart circle:not(.ring)`).filter((item) => {
    const { width: wide, height } = box(item);
    const small = item.matches(".key") ? Math.min(wide, height) < 9.9
      : item.matches("#kinds-bar span") ? !wide || height < 15.9 : wide + height < 9.9;
    return !item.closest("[hidden]") && (small || style(item).visibility !== "visible");
  }).map(name);

  /* グラフの枠から出た目盛りの文字と、横の目盛りで重なった文字 */
  const misplaced = () => {
    const outer = box(one("#chart"));
    const labels = all("#chart text").map((item) => ({ label: item.textContent, at: box(item) }));
    const low = Math.max(...labels.map(({ at }) => at.top));
    const row = labels.filter(({ at }) => at.top === low).sort((a, b) => a.at.left - b.at.left);
    return [
      ...labels.filter(({ at }) => at.left < outer.left - 1 || at.right > outer.right + 1
        || at.top < outer.top - 3 || at.bottom > outer.bottom + 1),
      ...row.filter(({ at }, i) => i && at.left < row[i - 1].at.right),
    ].map(({ label }) => label);
  };

  /* どの場面でも同じはずの見た目。行を目立たせている間は、薄くした線と太くした線を除く */
  const wrongLooks = (settled) => {
    const settling = (items) => (settled ? items : []);
    const pressed = (button) => button.getAttribute("aria-pressed") === "true";
    const marked = (item) => (item.matches(".kind") ? TEXT : COLORS[item.classList[1]]);
    return {
      横のはみ出し: [overflow(), 0],
      見えない文字: [unseenText(settled), []],
      見えない図: [unseenShapes(), []],
      隠したはずの所: [all("[hidden]").filter((item) => box(item).height).map(name), []],
      薄い所: [settling(all("body, body *")).filter((item) => style(item).opacity !== "1"
        && !item.matches(".kind, .cursor, .focused polyline")).map(name), []],
      画面の下地: [style(document.body).backgroundColor, BACKGROUND],
      余計な下地: [settling(all("main, main *")).filter((item) => !item.matches(".key, .kind")
        && ![CLEAR, LINE].includes(style(item).backgroundColor)).map(name), []],
      印の色: [all(".key, #kinds-bar span").filter((item) => style(item).backgroundColor !== marked(item)).map(name), []],
      ボタンの文字: [settling(all(".switch button")).filter((button) => (
        (style(button).fontWeight === "600") !== pressed(button)
        || (style(button).color === TEXT) !== (pressed(button) || button.matches(":hover")))).map(name), []],
      折れ線: [settling(all("#chart:not(.focused) polyline")).filter((line) => style(line).fill !== "none"
        || style(line).strokeWidth !== "2px").map(name), []],
      点の大きさ: [all("#chart circle:not(.ring)").filter((circle) => style(circle).r !== "5px").map(name), []],
      補助の文字の色: [settling(all("#content *, #status")).filter((item) => (
        [...item.childNodes].some((node) => node.nodeType === Node.TEXT_NODE && node.data.trim())
        && !item.closest("[hidden], button, svg, #totals div:hover")
        && (style(item).color === SUB) !== (!item.matches("#readout strong")
          && item.closest("h2, #status, #total-sessions, #readout, #totals dt, thead, footer, .sub") !== null)
      )).map(name), []],
      表の線: [all("th, td").filter((cell) => getComputedStyle(cell, "::before").borderTop !== `1px solid ${LINE}`)
        .map(name), []],
      目盛り線の色: [all("#chart .grid").filter((line) => style(line).stroke !== LINE).map(name), []],
      縦線の色: [style(one("#chart .cursor")).stroke, SUB],
    };
  };

  /* 応答の記録にない分の1行。全期間でだけ出る */
  const missingUsage = ({ unrecorded: gap }) => {
    if (state.period !== "all" || !gap) return "";
    const rest = gap.sessions_without_totals;
    return `応答の記録にない分の目安（Claude Code。合計には含めていません）：約${short(gap.tokens)}トークン、${cost(gap)}。比べられたのは、Claude Code の記録にあるトークンの${rate(gap.compared_share)}です。${
      rest ? `${full(gap.sessions)}セッションのうち${full(rest)}は、比べる累計の記録がなく、入っていません。` : ""}`;
  };

  /* 数字と文字 */
  const wrongWords = (report, status) => {
    const { totals, kinds } = report;
    const tools = readTools(report);
    const byModel = state.detail === "models";
    const cells = (selector) => all(selector).map((row) => [
      row.querySelector(".key")?.classList.value ?? "", ...[...row.children].map((cell) => cell.textContent)]);
    const notice = (id) => (one(id).hidden ? "" : text(id));
    const broken = tools.filter((tool) => tool.broken_lines);
    const kindNames = {
      input: "入力", cache_read: "キャッシュの読み取り", cache_write: "キャッシュの書き込み",
      thinking: "思考中", other_output: "その他の出力",
    };
    const details = byModel
      ? report.models.map((item) => [`key ${item.tool}`, item.model, item])
      : [...report.times].reverse().map((item) => ["", time(item.start, report), item]);
    return {
      上の知らせ: [text("#status"), report.files_failed
        ? `読めなかった記録が ${report.files_failed} 件あります。次の更新でもう一度読みます。` : status],
      見出し: [all("h1, h2, thead th").map((item) => item.textContent), ["トークン使用量", "処理トークン",
        "ツール別の推移", "合計", "種類別", "内訳", byModel ? "モデル" : "時間", "コスト", "割合", "トークン"]],
      ボタン: [all(".switch button").map((item) => [item.dataset.value, item.textContent]), [["24h", "24時間"],
        ["7d", "7日"], ["30d", "30日"], ["all", "全期間"], ["models", "モデル"], ["times", "時間"]]],
      選んだボタン: [all('.switch [aria-pressed="true"]').map((item) => item.dataset.value),
        [state.period, state.detail]],
      読み込み中の印: [one("#content").getAttribute("aria-busy"), "false"],
      いちばん上の数字: [[text("#total-tokens"), text("#total-sessions")],
        [full(totals.tokens), `${full(totals.sessions)} セッション`]],
      合計: [cells("#totals div"), [
        ["", "処理トークン", full(totals.tokens)],
        ["", "キャッシュされた入力", full(totals.cached_input_tokens)],
        ["", "キャッシュされていない入力", full(totals.uncached_input_tokens)],
        ["", "出力", full(totals.output_tokens)],
        ["", "金額の目安", cost(totals)],
        ["", "キャッシュによる節約", dollar(totals.savings_usd)],
      ]],
      ツールの行: [cells("#tools li"), report.tools.map((tool) => [`key ${tool.id}`, tool.name,
        ...(tool.status === "ok"
          ? [short(tool.tokens), rate(tool.share), cost(tool), `${full(tool.sessions)} セッション`] : ["未対応"])])],
      応答の記録にない分: [notice("#unrecorded"), missingUsage(report)],
      種類の行: [cells("#kinds li"), kinds.map((kind) => [
        `key kind ${kind.id}`, kindNames[kind.id], full(kind.tokens), rate(kind.share)])],
      内訳の行: [cells("#detail-rows tr"), details.map(([key, label, item]) => [
        key, label, cost(item), rate(item.share), full(item.tokens)])],
      単価の知らせ: [notice("#unpriced"), report.unpriced_models.length
        ? `単価が未登録のため金額に含めていないモデル：${report.unpriced_models.join("、")}` : ""],
      読めない行の知らせ: [notice("#broken").split("。")[0], broken.length
        ? `読めないため合計に含めていない記録の行（全期間）：${broken
          .map((tool) => `${tool.name} ${full(tool.broken_lines)}行`).join("、")}` : ""],
      集計した時刻: [text("#updated"),
        `${day(report.generated_at)} ${hour(report.generated_at)} 時点。単価は ${report.pricing_checked_on} に確認。`],
    };
  };

  /* 折れ線グラフと、種類の帯 */
  const wrongCharts = (report) => {
    const tools = readTools(report);
    const largest = Math.max(...tools.flatMap((tool) => tool.series));
    const bottom = one("#chart .cursor").y2.baseVal.value;
    const heights = tools.map((tool) => linePoints(tool.id).map((point) => bottom - point.y));
    const highest = Math.max(...heights.flat());
    const wrongPoints = tools.flatMap((tool, i) => tool.series.filter((value, k) => (
      !(Math.abs(heights[i][k] - (value / largest) * highest) < 0.1))));
    const grid = all("#chart .grid").map((line) => line.y1.baseVal.value);
    const ceiling = Math.max(0, grid.at(-1)) - 0.1;
    const inside = [...tools.flatMap((tool) => linePoints(tool.id)), ...grid.map((y) => ({ x: 0, y }))]
      .every(({ x, y }) => x >= 0 && x <= one("#chart").clientWidth && y >= ceiling && y <= bottom + 0.1);
    const xs = linePoints(tools[0].id).map((point) => point.x);
    const labels = all("#chart text").map((label) => ({ label: label.textContent, x: label.x.baseVal[0].value }));
    const below = labels.filter(({ x }) => x >= xs[0]);

    const parts = all("#kinds-bar span");
    const widths = parts.map((part) => box(part).width);
    const bar = widths.reduce((sum, wide) => sum + wide, 0);
    const shown = report.kinds.filter((kind) => kind.tokens);
    const shades = Object.fromEntries(report.kinds.map((kind) => [
      kind.id, style(one(`#kinds .key.${kind.id}`)).opacity]));
    return {
      線の色: [all("#chart polyline").map((line) => style(line).stroke), tools.map((tool) => COLORS[tool.id])],
      点の色: [all("#chart .mark").map((mark) => style(mark.lastChild).fill), tools.map((tool) => COLORS[tool.id])],
      線の点の数: [heights.map((line) => line.length), tools.map((tool) => tool.series.length)],
      線の形: [wrongPoints, []],
      線が枠の中にある: [inside, true],
      目盛りの文字の置き場所: [misplaced(), []],
      縦の目盛り: [labels.filter(({ x }) => x < xs[0]).map(({ label }) => label),
        grid.map((y) => short(Math.round(((bottom - y) / highest) * largest)))],
      横の目盛り: [below.map(({ label }) => label), below.map(({ x }) => {
        const start = report.times[xs.findIndex((at) => Math.abs(at - x) < 0.1)]?.start;
        return start && (report.unit === "hour" ? hour(start) : date(start, report));
      })],
      種類の帯: [parts.map((part, i) => [part.classList[1], Math.abs(widths[i] / bar - shown[i]?.share) < 0.005]),
        shown.map((kind) => [kind.id, true])],
      種類の濃さ: [parts.map((part) => style(part).opacity), shown.map((kind) => shades[kind.id])],
      種類の濃さの数: [new Set(Object.values(shades)).size, report.kinds.length],
      薄すぎる種類: [Object.values(shades).filter((shade) => Number(shade) < 0.3), []],
    };
  };

  /* 行と図をつなぐ印（data-key）が、見えている名前や色と違うもの。名前と色が class と合うことは、
     wrongWords と wrongCharts で見ている */
  const wrongKeys = () => all("[data-key]").filter((item) => (
    !(item.querySelector(".key") ?? item).classList.contains(item.dataset.key))).map(name);

  /* 画面の全部を、API の値と比べる。status は出ているはずの知らせ、
     settled は動きが終わっているか（途中なら、色と濃さは比べない） */
  const wrong = async ({ status = "", settled = true } = {}) => {
    const report = await usage();
    return differences({
      ...wrongLooks(settled), ...wrongWords(report, status), ...wrongCharts(report),
      行と図をつなぐ印: [wrongKeys(), []],
      目立たせたままの所: [all(".active, .focused").map(name), []],
    });
  };

  /* グラフの i 番目を指しているときの、文字、縦線、点 */
  const wrongPoint = async (i, { pinned = false, reading = true } = {}) => {
    await still();
    const report = await usage();
    const tools = readTools(report);
    const outer = box(one("#chart"));
    const cursor = one("#chart .cursor");
    const near = (got, want) => Math.abs(got - want) < 1;
    return differences({
      ...wrongLooks(true),
      時刻と値: [text("#readout"), `${time(report.times[i].start, report)}${pinned ? "（固定中）" : ""}${
        tools.map((tool) => `${tool.name} ${full(tool.series[i])}`).join("")}`],
      縦線の位置: [near(box(cursor).left - outer.left, linePoints(tools[0].id)[i].x), true],
      縦線の濃さ: [style(cursor).opacity, reading ? "1" : "0"],
      点の位置: [tools.map((tool, k) => {
        const circle = box(all("#chart .mark")[k].lastChild);
        const point = linePoints(tool.id)[i];
        return near(circle.left + circle.width / 2 - outer.left, point.x)
          && near(circle.top + circle.height / 2 - outer.top, point.y);
      }), tools.map(() => true)],
    });
  };

  /* グラフの各点の横の位置と、値がいちばん大きい所（どの時刻でも同じ値だと、違う時刻の値を出していても
     気づけない。端は、何も指していないときや行き過ぎたときと区別できないので除く） */
  const spots = async () => {
    const [{ series }] = readTools(await usage());
    const { left, top, right } = box(one("#chart"));
    return {
      left, top, right, last: series.length - 1,
      peak: series.indexOf(Math.max(...series.slice(1, -1)), 1),
      points: [...one("#chart polyline").points].map((point) => left + point.x),
    };
  };

  /* 目立っている行と図、枠の付いた行。下地が付き、図の中で本当に目立って見えるかも返す */
  const emphasis = async (rows, chart, look) => {
    await still();
    const active = (item) => item.classList.contains("active");
    const strength = (item) => (look === "opacity" ? Number(style(item).opacity) : box(item).height);
    const lines = all(`${rows} li`);
    const parts = all(`${chart} [data-key]`);
    const first = parts.find(active);
    const keys = (items) => items.map((item) => item.dataset.key);
    return {
      行: keys(lines.filter((item) => style(item).backgroundColor === LINE
        && (active(item) || !item.matches(":hover")))),
      枠: keys(lines.filter((item) => style(item).outlineStyle === "solid")),
      図: keys(parts.filter(active)),
      差: Boolean(first) && parts.every((item) => item === first || strength(item) < strength(first)),
    };
  };

  /* 選んだボタンの下地が、ボタンに重なって見えるか（載せたボタンは1px浮くので、その分は許す） */
  const thumbFits = (id) => {
    const thumb = one(`#${id} .thumb`);
    const button = box(one(`#${id} [aria-pressed="true"]`));
    return style(thumb).backgroundColor === LINE
      && ["left", "top", "width", "height"].every((side) => Math.abs(box(thumb)[side] - button[side]) < 1.5);
  };

  /* 途中の様子を1コマずつ記録する。stop で、最初と最後の間に動いたものを返す */
  let frames = null;
  const record = (id) => {
    const mine = [];
    frames = mine;
    const look = () => {
      if (frames !== mine) return;
      const thumb = box(one(`#${id} .thumb`));
      const outer = box(one(`#${id}`));
      const moving = document.getAnimations();
      mine.push({
        kinds: all("#kinds .key").map((key) => (
          Number(style(one(`#kinds-bar .${key.classList[2]}`) ?? key).flexGrow))),
        values: [thumb.left, ...all("#total-tokens, #totals dd")
          .map((item) => Number(item.textContent.replace(/[^0-9.]/g, "")))],
        drawn: all("#chart polyline").filter((line) => between(parseFloat(style(line).strokeDashoffset), 0, 1))
          .map((line) => line.getAttribute("pathLength") === "1" && style(line).strokeDasharray === "1px"),
        dots: all("#chart .mark").some((mark) => style(mark).opacity === "0"),
        rows: all("#detail-rows tr").slice(0, 16).some((row) => between(Number(style(row).opacity), 0, 1)),
        bar: moving.some(({ effect }) => effect.target.matches("#kinds-bar span")),
        ring: all("#chart .ring").some((ring) => box(ring).width > 20),
        outside: Math.max(outer.left - thumb.left, thumb.right - outer.right),
      });
      requestAnimationFrame(look);
    };
    look();
  };
  const stop = () => {
    const seen = frames;
    frames = null;
    const [first, last] = [seen[0], seen.at(-1)];
    const through = (what) => first[what].map((from, k) => (
      seen.some((now) => between(now[what][k], from, last[what][k]))));
    const some = (what) => seen.some((now) => now[what]);
    const passed = through("values");
    const drawn = seen.flatMap((now) => now.drawn);
    const strays = seen.some(({ values }) => values.some((value, k) => k
      && (value < Math.min(first.values[k], last.values[k]) || value > Math.max(first.values[k], last.values[k]))));
    return {
      印: passed[0], 数字: passed.slice(1), 前の値から外れた数字: strays,
      線: drawn.length > 0 && drawn.every(Boolean), 線の後に出る点: some("dots"), 内訳の行: some("rows"),
      帯: some("bar"), 帯の幅: through("kinds").some(Boolean), 輪: some("ring"),
      はみ出し: seen.some(({ outside }) => outside > 0.5),
    };
  };

  /* 点を移した瞬間に、点と縦線がなめらかに動き始めたか */
  const glides = (i) => {
    movePoint(i);
    const moving = document.getAnimations().map(({ effect }) => effect.target.classList.value);
    return ["mark", "cursor"].map((what) => moving.includes(what));
  };

  /* 載せた、押した手ごたえ。動きが終わったときの大きさ、上へのずれ、太さ、下地と、そこまでなめらかに変わるか */
  const feel = async (selector, property = "transform") => {
    await still();
    const now = style(one(selector));
    const { a, f } = new DOMMatrix(now.transform);
    const place = now.transitionProperty.split(", ").indexOf(property);
    return {
      大きさ: Number(a.toFixed(2)), ずれ: Number(f.toFixed(1)), 太さ: now.strokeWidth, 下地: now.backgroundColor,
      なめらか: place >= 0 && parseFloat(now.transitionDuration.split(", ")[place]) > 0,
    };
  };

  /* API の返事の差し替え */
  const realFetch = window.fetch;
  const realTimeout = AbortSignal.timeout;
  const changeWith = (change) => {
    window.fetch = async (...request) => Response.json(change(await (await realFetch(...request)).json()));
  };
  /* 数字を変え、時刻を1つ進め、単価のない分と、読めない行と記録も混ぜる */
  const changeData = () => changeWith((report) => {
    const [first, second] = report.models;
    second.model = "m".repeat(120);
    for (const item of [report.totals, ...report.tools, ...report.models]) {
      for (const key of Object.keys(item)) if (typeof item[key] === "number" && key !== "share") item[key] *= 2;
    }
    const kinds = report.kinds.map(({ tokens, share }) => ({ tokens, share })).reverse();
    report.kinds.forEach((kind, i) => Object.assign(kind, kinds[i]));
    report.times.shift();
    for (const tool of report.tools) tool.series = tool.series.reverse().slice(1);
    first.cost_usd = null;
    second.unpriced_tokens = report.totals.unpriced_tokens = 1;
    report.unpriced_models = [first.model, second.model];
    report.tools[0].broken_lines = 1234;
    if (report.unrecorded) Object.assign(report.unrecorded, { tokens: 98765432, cost_usd: 1234.5 });
    report.files_failed = 2;
    return report;
  });
  /* 期間の途中で年が替わったことにする */
  const crossYears = () => changeWith((report) => {
    report.times.forEach((item, i) => {
      item.start = (i < report.times.length / 2 ? "2025" : "2026") + item.start.slice(4);
    });
    return report;
  });
  /* 1つの期間の返事だけを、ほかの期間の読み込みが終わるまで遅らせる */
  let late = null;
  const delayData = (slow) => {
    window.fetch = (...request) => {
      if (!request[0].endsWith(`=${slow}`)) return realFetch(...request);
      const response = realFetch(request[0]); // 取り消しの印は渡さず、必ず後から届くようにする
      late = until(() => state.period !== slow && !state.request, "後の読み込み").then(() => response);
      return late;
    };
  };
  const arrived = async () => { await late; };
  /* release まで返事を待たせる。取り消しや時間切れでは、本物と同じように失敗させる */
  let release = null;
  const holdData = () => {
    window.fetch = (path, { signal }) => new Promise((done, fail) => {
      signal.addEventListener("abort", () => fail(signal.reason));
      release = () => done(realFetch(path, { signal }));
    });
  };
  /* 返事を待つ時間の上限を記録し、expire で時間切れにする */
  let limit = null;
  let expire = null;
  const holdUntilLimit = () => {
    holdData();
    AbortSignal.timeout = (ms) => {
      const clock = new AbortController();
      limit = ms;
      expire = () => clock.abort(new DOMException("見本の時間切れ", "TimeoutError"));
      return clock.signal;
    };
  };
  const failData = (how) => {
    if (how === "応答なし") return holdUntilLimit();
    window.fetch = async () => {
      if (how === "欠けた返事") return Response.json({ period: "7d" });
      if (how === "記録なし") return Response.json({ ...state.report, models: [] });
      if (how === "集計の失敗") return Response.json({ error: "見本の理由。" }, { status: 500 });
      throw new TypeError("見本の失敗");
    };
  };
  const restoreData = () => {
    window.fetch = realFetch;
    AbortSignal.timeout = realTimeout;
  };

  /* 前に更新してからの秒数を、その長さにする */
  const age = (seconds) => { state.triedAt = Date.now() - seconds * 1000; };
  const refreshed = async () => {
    const before = state.triedAt;
    await until(() => state.triedAt !== before, "自動の更新", 8000);
  };
  /* 5秒ごとの確認が1回は来る間、更新が始まらないか */
  const untouched = async () => {
    const before = state.triedAt;
    await pause(6000);
    return state.triedAt === before && !state.request;
  };
  /* 画面が見えるようになったときに、新しい読み込みが始まるか */
  const starts = () => {
    const before = state.request;
    document.dispatchEvent(new Event("visibilitychange"));
    return state.request !== before;
  };
  const hide = () => Object.defineProperty(document, "hidden", { value: true, configurable: true });
  const show = () => { delete document.hidden; };

  window.check = {
    until, frame, still, rest, wrong, wrongPoint, spots, emphasis, thumbFits, record, stop, glides, feel,
    unseen: () => unseenText(true), moved: () => [...moved],
    changeData, crossYears, delayData, arrived, holdData, release: () => release(), failData, restoreData,
    limit: () => limit, expire: () => expire(), age, refreshed, untouched, starts, hide, show,
  };
}
