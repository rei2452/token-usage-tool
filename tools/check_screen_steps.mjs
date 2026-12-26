/* 画面の確かめ方。本物のマウス、指、キーの操作を送り、そのつど check_screen_page.mjs の部品で表示を比べる */
import { pageTools } from "./check_screen_page.mjs";

export const HEIGHT = 1700;
/* 1つの画面の確認を2つに分け、別々のページで同時に進める */
export const PARTS = ["数字とグラフ", "行と更新"];

export async function checkView(page, { width, touch = false, calm = false }, part, same) {
  const { send, run, reload, problems } = page;
  const moves = !calm;

  /* 操作 */
  const mouse = (type, x, y) => send("Input.dispatchMouseEvent",
    { type, x, y, ...(type === "mouseMoved" ? {} : { button: "left", clickCount: 1 }) });
  const finger = async (type, ...point) => {
    const touchPoints = point.length ? [{ x: point[0], y: point[1] }] : [];
    await send("Input.dispatchTouchEvent", { type, touchPoints });
    await run("check.frame()");
  };
  const move = async (x, y) => { await mouse("mouseMoved", x, y); await run("check.frame()"); };
  const leave = async () => { if (!touch) await move(5, 5); };
  const press = async (x, y) => {
    if (touch) {
      await finger("touchStart", x, y);
      await finger("touchEnd");
      return;
    }
    await mouse("mouseMoved", x, y);
    await mouse("mousePressed", x, y);
    await mouse("mouseReleased", x, y);
    await run("check.frame()");
  };
  const KEYS = { ArrowLeft: 37, ArrowRight: 39, Escape: 27, Enter: 13 };
  const key = async (name) => {
    const one = { key: name, code: name, windowsVirtualKeyCode: KEYS[name] };
    await send("Input.dispatchKeyEvent", { type: "keyDown", ...one, ...(name === "Enter" ? { text: "\r" } : {}) });
    await send("Input.dispatchKeyEvent", { type: "keyUp", ...one });
    await run("check.frame()");
  };
  const center = (selector) => run(`(() => {
    const box = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect();
    return [box.left + box.width / 2, box.top + box.height / 2];
  })()`);
  const click = async (selector) => press(...await center(selector));
  const hover = async (selector) => move(...await center(selector));

  /* 待つ、読み込む、比べる */
  const rest = () => run("check.rest()");
  const update = async () => { await run("load()"); await rest(); };
  const restore = async () => { await run("check.restoreData()"); await update(); };
  const period = (value) => click(`#periods [data-value="${value}"]`);
  const detail = (value) => click(`#details [data-value="${value}"]`);
  const correct = async (name, options = {}) => same(name, await run(`check.wrong(${JSON.stringify(options)})`), []);
  const points = async (name, i, options = {}) => (
    same(name, await run(`check.wrongPoint(${i}, ${JSON.stringify(options)})`), []));
  const fits = async (name, id) => same(name, await run(`check.thumbFits("${id}")`), true);
  const status = () => run(`document.querySelector("#status").textContent`);
  const pinned = { pinned: true };
  const nothing = {
    印: false, 数字: Array(7).fill(false), 前の値から外れた数字: false, 線: false, 線の後に出る点: false,
    内訳の行: false, 帯: false, 帯の幅: false, 輪: false, はみ出し: false,
  };

  async function checkNumbers() {
    await correct("最初の表示");
    await run(`check.record("periods")`);
    await period("7d");
    await rest();
    same("期間を変えたときの動き", await run("check.stop()"), {
      ...nothing, 印: moves, 数字: Array(7).fill(moves), 線: moves, 線の後に出る点: moves,
      内訳の行: moves, 帯: moves, 帯の幅: moves,
    });
    await correct("7日の表示");
    await fits("7日の印の位置", "periods");

    await run(`check.record("periods")`);
    for (const value of ["30d", "all", "24h", "all", "24h"]) await period(value);
    await rest();
    await correct("続けて押した後の表示");
    await fits("続けて押した後の印の位置", "periods");
    for (const value of ["all", "24h"]) { await period(value); await rest(); }
    same("印が枠からはみ出さない", (await run("check.stop()")).はみ出し, false);
  }

  /* 返事が遅れたとき、待っている間、途中で見えなくなったとき */
  async function checkLoading() {
    await run("check.delayData('30d')");
    await period("30d");
    await period("24h");
    await run("check.arrived()");
    await rest();
    await run("check.restoreData()");
    await correct("先に押した期間の返事が遅れて届いたとき");

    await run("check.holdData()");
    await period("7d");
    await run("check.still()");
    same("読み込みの間は、前の数字を薄く出す", await run(`(({ ariaBusy }, { opacity }) => [ariaBusy, opacity])(
      document.querySelector("#content"), getComputedStyle(document.querySelector("#content")))`), ["true", "0.6"]);
    same("60秒たっても、読み込みの途中なら始め直さない", await run("check.age(61); check.starts()"), false);
    await period("30d");
    same("取り消した読み込みは、失敗と知らせない", await status(), "");
    await run("check.release()");
    await rest();
    await run("check.restoreData()");
    await correct("待たせた後の表示");
    await period("24h");
    await rest();
    if (calm) return;
    await period("7d");
    await run("check.until(() => !state.request, '読み込み')");
    await run("check.hide(); press('periods', '24h'); state.period = '24h'; load()");
    await rest();
    await correct("数え上げの途中で見えなくなったとき");
    await run("check.show()");
    await rest();
  }

  /* グラフの点を選ぶための、位置と番号 */
  async function readChart() {
    const { left, top, right, last, peak, points: xs } = await run("check.spots()");
    const other = peak > 4 ? peak - 3 : peak + 3;
    return { left, right, last, peak, other, y: top + 60, at: (i) => [xs[i], top + 60] };
  }

  async function checkFinger() {
    const { left, right, peak, other, at } = await readChart();
    same("グラフが画面に収まる", left >= 0 && right <= width, true);
    await finger("touchStart", ...at(peak));
    await points("指で触れた瞬間の時刻", peak);
    await finger("touchEnd");
    await points("指で触った時刻", peak);
    await press(...at(other));
    await points("別の時刻に触る", other);
    await finger("touchStart", ...at(other));
    await finger("touchMove", ...at(peak));
    await points("指で横になぞる", peak);
    await finger("touchEnd");
    same("指で縦になぞると、ページが動く", await run(`getComputedStyle(document.querySelector("#chart")).touchAction`),
      "pan-y");
  }

  async function checkMouse() {
    const { left, right, last, peak, other, y, at } = await readChart();
    same("グラフが画面に収まる", left >= 0 && right <= width, true);
    await move(...at(other));
    await move(...at(peak));
    await points("載せた時刻", peak);
    await move(left + 1, y);
    await points("左の端に載せる", 0);
    await move(right - 1, y);
    await points("右の端に載せる", last);
    await move(...at(peak));
    await run(`check.record("periods")`);
    await press(...at(peak));
    await points("押すと固定", peak, pinned);
    same("押した所から輪が広がる", (await run("check.stop()")).輪, moves);
    same("輪が残らない", await run(`document.querySelectorAll(".ring").length`), 0);
    await move(...at(other));
    await points("固定中は動かない", peak, pinned);
    await leave();
    await update();
    await points("更新しても固定のまま", peak, pinned);
    await press(...at(other));
    await points("もう一度押すと外れる", other);
    await leave();
    await points("離れると最新に戻る", last, { reading: false });
    same("点と縦線がなめらかに動く", await run(`check.glides(${peak})`), [moves, moves]);
    await run("movePoint(null)");
  }

  async function checkKeys() {
    const { last, peak, other, at } = await readChart();
    const latest = { reading: false };
    await run("document.activeElement.blur()");
    await move(...at(peak));
    await key("Escape");
    await points("グラフを選んでいないときの Esc では、載せた時刻のまま", peak);
    await leave();
    same("矢印でページは動かない", await run(`!document.querySelector("#chart").dispatchEvent(
      new KeyboardEvent("keydown", { key: "ArrowLeft", cancelable: true }))`), true);
    await run("movePoint(null)");

    await press(...at(other));
    await key("ArrowRight");
    await points("右の矢印", other + 1, pinned);
    await key("ArrowLeft");
    await points("左の矢印", other, pinned);
    await key("Escape");
    await points("Esc で外れて最新に戻る", last, latest);
    await leave();
    await key("ArrowLeft");
    await points("固定しないで左の矢印", last - 1);
    same("キーで操作しているときは枠を出す", await run("getComputedStyle(document.activeElement).outline"),
      "2px solid rgb(242, 242, 242)");
    await key("ArrowRight");
    await points("固定しないで右の矢印", last);
    await key("ArrowRight");
    await points("右の端で止まる", last);
    await key("Escape");
    await points("固定しないで Esc", last, latest);
    await move(...at(0));
    await key("ArrowLeft");
    await points("左の端で止まる", 0);
    await leave();
    for (const place of ["#tools li", "#totals div", '#details [data-value="times"]']) {
      await press(...at(other));
      await click(place);
      await key("Escape");
      await points(`固定して ${place} を押した後の Esc`, last, latest);
    }
    await click("#tools li"); // 上で固定した行を外す
    await detail("models");
    await press(...at(other));
    await period("7d");
    await rest();
    same("期間を変えると固定が外れる", await run("[state.point, state.pinned]"), [null, false]);
    /* 変えた後の期間にも同じ時刻があると、外す処理がないときに固定が残る */
    const week = await readChart();
    await press(...week.at(week.peak));
    const start = await run("state.report.times[state.point].start");
    await period("30d");
    await rest();
    same("7日で固定した時刻は、30日にもある", await run(
      `state.report.times.some((time) => time.start === "${start}")`), true);
    same("同じ時刻がある期間に変えても、固定が外れる", await run("[state.point, state.pinned]"), [null, false]);

    const choices = [["periods", "period", "24h"], ["details", "detail", "times"], ["details", "detail", "models"]];
    for (const [id, name, value] of choices) {
      await run(`document.querySelector('#${id} [data-value="${value}"]').focus()`);
      await key("Enter");
      await rest();
      same(`Enter で ${value} を選ぶ`, await run(`state.${name}`), value);
      await correct(`Enter で ${value} を選んだ後の表示`);
    }
  }

  /* どの期間でも、時間別とモデル別の表、グラフで指した所の値が正しいか */
  async function checkPeriods() {
    const showsPoint = async (name) => {
      const { peak, at } = await readChart();
      await (touch ? press : move)(...at(peak));
      await points(name, peak);
      await leave();
    };
    await detail("times");
    for (const value of ["7d", "30d", "all", "24h"]) {
      await period(value);
      await rest();
      same(`${value} に変えても、内訳は時間別のまま`, await run("state.detail"), "times");
      await correct(`${value} の時間別の表示`);
      await showsPoint(`${value} のグラフで指した時刻`);
      await detail("models");
      await run("check.still()");
      await correct(`${value} のモデル別の表示`);
      await detail("times");
    }
    await run("check.crossYears()");
    for (const value of ["7d", "24h"]) {
      await period(value);
      await rest();
      await correct(`年をまたぐ ${value} の表示`);
      await showsPoint(`年をまたぐ ${value} のグラフで指した時刻`);
    }
    await detail("models");
    await restore();
  }

  /* 載せたときと押したときの手ごたえ。動きを減らす設定では、帯と点のほかは大きさを変えない */
  async function checkFeel() {
    const button = '#periods [data-value="7d"]';
    const row = '#tools li[data-key="codex"]';
    const dot = "#chart .mark > :last-child";
    const lit = "rgb(44, 44, 44)";
    const feels = async (name, selector, want, property = "transform") => {
      const got = await run(`check.feel(${JSON.stringify(selector)}, "${property}")`);
      same(`手ごたえ：${name}`, Object.fromEntries(Object.keys(want).map((one) => [one, got[one]])), want);
    };
    const hold = async (selector, work) => {
      const spot = await center(selector);
      await mouse("mouseMoved", ...spot);
      await mouse("mousePressed", ...spot);
      await work();
      await mouse("mouseMoved", 5, 5);
      await mouse("mouseReleased", 5, 5);
      await run("check.frame()");
    };
    await hover(button);
    await feels("ボタンに載せる", button, { 大きさ: 1, ずれ: calm ? 0 : -1, なめらか: moves });
    await hold(button, () => feels("ボタンを押している間", button, { 大きさ: calm ? 1 : 0.9 }));
    await hover(row);
    await feels("行に載せる", row, { 大きさ: 1, 下地: lit, なめらか: moves });
    await feels("行の下地", row, { なめらか: moves }, "background-color");
    await feels("行の印", `${row} .key`, { 大きさ: calm ? 1 : 1.4, なめらか: moves });
    await feels("同じツールの線", '#chart polyline[data-key="codex"]', { 太さ: "3.5px", なめらか: moves }, "stroke-width");
    await hold(row, () => feels("行を押している間", row, { 大きさ: calm ? 1 : 0.98 }));
    await hover("#totals div");
    await feels("合計の行に載せる", "#totals div", { 下地: lit, なめらか: moves }, "background-color");
    await hover("#detail-rows tr");
    await feels("内訳の行に載せる", "#detail-rows th", { 下地: lit, なめらか: moves }, "background-color");
    await hover('#kinds-bar [data-key="cache_write"]');
    await feels("種類の帯に載せる", '#kinds-bar [data-key="cache_write"]', { なめらか: moves });
    await leave();
    await feels("離れたときの点", dot, { 大きさ: 1, なめらか: moves });
    await hover("#chart");
    await feels("グラフに載せたときの点", dot, { 大きさ: 1.3 });
    await click("#chart");
    await feels("固定したときの点", dot, { 大きさ: 1.6 });
    await click("#chart");
    await leave();
  }

  /* 行と図の連動。行と図のどちらに載せても、同じ印の付いたものが両方で目立つ */
  async function checkRows(name, { rows, chart, look, id, second, places }) {
    const row = `${rows} li[data-key="${id}"]`;
    const secondRow = `${rows} li[data-key="${second}"]`;
    const shows = async (when, lit, fixed = null) => {
      same(`${name}：${when}`, await run(`check.emphasis("${rows}", "${chart}", "${look}")`),
        { 行: lit ? [lit] : [], 枠: fixed ? [fixed] : [], 図: lit ? [lit] : [], 差: Boolean(lit) });
    };
    if (!touch) {
      for (const place of places) {
        await hover(place);
        await shows(`${place} に載せる`, id);
        await leave();
        await shows(`${place} から離れる`, null);
      }
      await click(row);
      await click(row);
      await shows("載せたまま外れる", null);
      await leave();
      await hover(row);
      await shows("外して、離れてから載せ直す", id);
      await click(row);
      await click(row);
      await hover(secondRow);
      await hover(row);
      await shows("外して、ほかの行から戻る", id);
    }
    await click(row);
    await leave();
    await update();
    await shows("固定した行は更新後も残る", id, id);
    if (!touch) {
      await hover(secondRow);
      await shows("固定したまま、ほかの行に載せる", second, id);
      await leave();
      await shows("ほかの行から離れると、固定した行に戻る", id, id);
    }
    await click(secondRow);
    await leave();
    await shows("ほかの行を押すと、固定が移る", second, second);
    await period("7d");
    await rest();
    await leave();
    await shows("固定した行は、期間を変えても残る", second, second);
    await period("24h");
    await rest();
    await click(row);
    await click(row);
    await shows("もう一度押すと、離れる前に外れる", null);
    await leave();
    await shows("もう一度押すと外れる", null);
  }

  /* 画面の幅が変わっても、グラフを描き直し、固定した行の強調を残す */
  async function checkResize() {
    const resize = async (to) => {
      await send("Emulation.setDeviceMetricsOverride",
        { width: to, height: HEIGHT, deviceScaleFactor: 1, mobile: false });
      await rest();
    };
    await click('#tools li[data-key="codex"]');
    await leave();
    await resize(width - 40);
    same("幅が変わったときのグラフの幅と、固定した行", await run(`(async () => [
      plot.width === document.querySelector("#chart").clientWidth,
      (await check.emphasis("#tools", "#chart", "opacity")).図])()`), [true, ["codex"]]);
    await resize(width);
    await click('#tools li[data-key="codex"]');
    await leave();
  }

  async function checkDetails() {
    await run(`check.record("details")`);
    await detail("times");
    await rest();
    const { 印, 内訳の行 } = await run("check.stop()");
    same("内訳を切り替えたときの動き", { 印, 内訳の行 }, { 印: moves, 内訳の行: moves });
    await correct("時間別の表示");
    await fits("内訳の印の位置", "details");
    await detail("models");
    await rest();
    await correct("モデル別の表示");
  }

  /* 60秒ごとの自動の更新と、見えていないとき */
  async function checkRefresh() {
    await run(`check.record("periods")`);
    await update();
    same("数字が変わらない更新では、何も動かない", await run("check.stop()"), nothing);
    const { at } = await readChart();
    await press(...at(5));
    await leave();
    await rest();
    await run(`check.record("periods"); check.changeData(); check.age(61); check.refreshed()`);
    await rest();
    same("自動で更新したときの動き", await run("check.stop()"),
      { ...nothing, 数字: Array(7).fill(moves), 帯: moves, 帯の幅: moves });
    await correct("自動で更新した後の表示");
    await points("時刻が進んでも、選んだ時刻のまま", 4, { pinned: !touch });
    await restore();

    const starts = (change, seconds) => run(`${change}; check.age(${seconds}); check.starts()`);
    same("見えていなければ更新しない", await starts("check.hide()", 61), false);
    same("見えていない間は、ずっと更新しない", await run("check.untouched()"), true);
    same("見えても、60秒たつまでは更新しない", await starts("check.show()", 58), false);
    same("見えている間も、60秒たつまでは更新しない", await run("check.age(50); check.untouched()"), true);
    same("見えたとき、60秒たっていればすぐ更新する", await starts("check.show()", 61), true);
    await rest();
    await run("check.hide(); press('periods', '7d'); state.period = '7d'; load()");
    await run("check.until(() => !state.request, '読み込み')");
    await correct("見えていないときは、すぐ正しい数字", { settled: false });
    await run("check.show()");
    await rest();
  }

  /* 見本の記録では起きない値 */
  async function checkRareValues() {
    const priceless = "{ ...state.report, totals: { ...state.report.totals, cost_usd: null, savings_usd: null } }";
    same("単価がないとき", await run(`renderTotals(${priceless});
      [...document.querySelectorAll("#totals dd")].slice(4).map((item) => item.textContent)`),
    ["単価が未登録", "単価が未登録"]);
    const gap = "tokens: 12345678, cost_usd: null, unpriced_tokens: 12345678, compared_share: 1, sessions: 3, sessions_without_totals: 0";
    same("応答の記録にない分の金額がわからず、全部を比べられたとき", await run(`renderUnrecorded({ unrecorded: { ${gap} } });
      document.querySelector("#unrecorded").textContent`),
    "応答の記録にない分の目安（Claude Code。合計には含めていません）：約1234.6万トークン、単価が未登録。比べられたのは、Claude Code の記録にあるトークンの100.0%です。");
    same("比べられないとき、応答の記録にない分は出さない", await run(`renderUnrecorded({ unrecorded: null });
      document.querySelector("#unrecorded").hidden`), true);
    const states = ["no_records", "unreadable", "unsupported"];
    same("使えないツールの行", await run(`renderTools({ ...state.report, tools: state.report.tools
      .map((tool, i) => ({ ...tool, status: ${JSON.stringify(states)}[i] })) });
      [[...document.querySelectorAll("#tools li")].map((row) => row.lastChild.textContent), check.unseen()]`),
    [["記録なし", "記録を読めません", "未対応"], []]);
    await update();
  }

  /* 更新の失敗。表示中の期間を1つずつ変え、知らせに出る期間の名前も確かめる */
  async function checkFailures() {
    const lost = "サーバーにつながりません。起動.bat を実行してください。";
    const slow = "サーバーの応答がありません。黒い画面を閉じて、起動.bat を実行し直してください。";
    const cases = [
      { how: "つながらない", shown: "7d", name: "7日", pressed: "24h", reason: lost },
      { how: "応答なし", shown: "30d", name: "30日", pressed: "all", reason: slow },
      { how: "集計の失敗", shown: "all", name: "全期間", pressed: "7d", reason: "見本の理由。" },
      { how: "つながらない", shown: "24h", name: "24時間", pressed: "30d", reason: lost },
    ];
    for (const { how, shown, name, pressed, reason } of cases) {
      await period(shown);
      await rest();
      same(`${shown} の画面のエラー`, problems.splice(0), []);
      // 5秒ごとの確認が割り込まないよう、失敗の用意から押すまでを一度に行う
      await run(`check.failData("${how}"); check.age(61);
        document.querySelector('#periods [data-value="${pressed}"]').click()`);
      if (how === "応答なし") {
        same("返事を待つのは60秒まで", await run("check.limit()"), 60000);
        await run("check.expire()");
      }
      await rest();
      same(`${how}とき、すぐには読み直さない`, await run("check.starts()"), false);
      await run("check.restoreData()");
      const message = `更新できませんでした。${reason} 表示中の数字は、前に読んだ${name}のものです。`;
      await correct(`${how}とき、知らせを出し、表示とボタンは前の${name}のまま`, { status: message });
      same(`${how}とき、選んだ期間も戻る`, await run("state.period"), shown);
      await fits(`${how}とき、印も${name}に戻る`, "periods");
      same(`${how}ときの記録は1件だけ`, problems.splice(0).length, 1);
    }
    await update();
    await correct("次に更新できたら、知らせが消える");

    await run("check.failData('欠けた返事')");
    await update();
    same("正しく描けないとき、知らせを出す", [await status(), await run("check.unseen()"), problems.splice(0).length],
      ["画面を正しく表示できませんでした。数字が古いか、欠けています。", [], 1]);
    await restore();
    await run("check.failData('記録なし')");
    await update();
    same("記録がない期間の内訳", await run(`[[...document.querySelectorAll("#detail-rows td")]
      .map((cell) => [cell.textContent, cell.colSpan]), check.unseen()]`), [[["この期間の記録はありません", 4]], []]);
    await restore();
    await correct("元に戻った後の表示");
    return `更新できませんでした。${lost}`;
  }

  async function checkFirstFailure(message) {
    await send("Page.addScriptToEvaluateOnNewDocument", { source: `
      window.sampleFetch = window.fetch;
      window.fetch = () => Promise.reject(new TypeError("見本の失敗"));` });
    await reload();
    await run("window.fetch = window.sampleFetch");
    await prepare();
    await run("check.until(() => !state.request, '最初の読み込み')");
    const hidden = () => run(`document.querySelector("#content").hidden`);
    same("最初の読み込みに失敗したら、知らせだけを出す", [await status(), await run("check.unseen()"), await hidden()],
      [message, [], true]);
    await update();
    await correct("最初の失敗の後に更新できたとき");
    same("最初の失敗の後に、中身を出す", await hidden(), false);
    same("最初の失敗の記録は1件だけ", problems.splice(0).length, 1);
  }

  const prepare = () => run(`(${pageTools})(${JSON.stringify({ width, still: calm })})`);
  const finish = async () => {
    same("画面のエラー", problems.splice(0), []);
    if (calm) same("動きを減らす設定では、何も動かない", await run("check.moved()"), []);
  };

  if (touch) await send("Emulation.setTouchEmulationEnabled", { enabled: true });
  if (!calm) {
    const features = [{ name: "prefers-reduced-motion", value: "no-preference" }];
    await send("Emulation.setEmulatedMedia", { features });
    await reload();
  }
  await prepare();
  await run("check.until(() => state.report, '最初の読み込み')");
  await rest();
  if (part === PARTS[0]) {
    await checkNumbers();
    await checkLoading();
    if (touch) await checkFinger();
    else {
      await checkMouse();
      await checkKeys();
      await checkFeel();
    }
    await checkPeriods();
    await finish();
    return;
  }
  await checkRows("ツール", { rows: "#tools", chart: "#chart", look: "opacity", id: "codex", second: "claude-code",
    places: ['#tools li[data-key="codex"]'] });
  await checkRows("種類", { rows: "#kinds", chart: "#kinds-bar", look: "height", id: "cache_write", second: "input",
    places: ['#kinds li[data-key="cache_write"]', '#kinds-bar [data-key="cache_write"]'] });
  await checkResize();
  await checkDetails();
  await checkRefresh();
  await checkRareValues();
  const message = await checkFailures();
  await finish();
  await checkFirstFailure(message);
}
