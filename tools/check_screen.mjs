// 画面の動きを、マウス・指・キーの操作を Chrome に送って確かめる。
// 架空の数字の見本（docs/promo/source/sample.py）を自分で動かし、終わったら止める。実際の記録は読まない。
//
//   node tools/check_screen.mjs
//
// Python 3.11、Node 22 以降、Google Chrome を使う（Chrome が既定と違う場所なら、環境変数 CHROME で指定する）。

import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { openPage } from "../docs/promo/source/render.mjs";
import { HEIGHT, PARTS, checkView } from "./check_screen_steps.mjs";

const ROOT = join(import.meta.dirname, "..");
const VIEW_LIMIT_MS = 90000; // 1つの画面にかける時間の上限（ふつうは約1分）
const VIEWS = [
  { name: "マウス、幅1280", width: 1280 },
  { name: "マウス、幅375", width: 375 },
  { name: "指、幅375", width: 375, touch: true },
  { name: "動きを減らす設定、幅1280", width: 1280, calm: true },
];

function within(work, ms, what) {
  let timer;
  const limit = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`${what}が${ms / 1000}秒たっても終わりません`)), ms);
  });
  return Promise.race([work, limit]).finally(() => clearTimeout(timer));
}

async function startSample() {
  const folder = mkdtempSync(join(tmpdir(), "check-screen-")); // 見本の記録の置き場。どこで止めても、これごと消す
  const script = join(ROOT, "docs/promo/source/sample.py");
  const python = spawn("python", ["-X", "utf8", script, "--strict", "--port", "0"],
    { stdio: ["ignore", "pipe", "inherit"], env: { ...process.env, TMPDIR: folder, TEMP: folder } });
  process.once("exit", () => {
    python.kill();
    rmSync(folder, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  });
  const url = await within(new Promise((resolve, reject) => {
    python.stdout.once("data", (line) => resolve(String(line).trim())); // 空いている番号は見本の側で選ぶ
    python.once("error", () => reject(new Error(
      "Python を起動できません。python コマンドで Python 3.11 が動くようにしてください")));
    python.once("exit", () => reject(new Error("見本の画面を起動できませんでした")));
  }), 30000, "見本の画面の起動");
  return { url, stop: () => python.kill() };
}

async function check(url, view, part) {
  const failures = [];
  let passed = 0;
  const same = (name, got, want) => {
    if (JSON.stringify(got) === JSON.stringify(want)) passed += 1;
    else failures.push(`${name}：${JSON.stringify(got)}（正しくは ${JSON.stringify(want)}）`);
  };
  let page;
  try {
    page = await openPage(url, view.width, HEIGHT);
    await within(checkView(page, view, part, same), VIEW_LIMIT_MS, "この画面の確認");
  } catch (error) {
    failures.push(`途中で止まりました：${error.message}`);
    if (page?.problems.length) failures.push(`画面のエラー：${page.problems.join("、")}`);
  } finally {
    await page?.close();
  }
  return { passed, failures };
}

const sample = await startSample();
try {
  const results = await Promise.all(VIEWS.map(async (view) => {
    const parts = await Promise.all(PARTS.map((part) => check(sample.url, view, part)));
    return { passed: parts[0].passed + parts[1].passed, failures: parts.flatMap(({ failures }) => failures) };
  }));
  results.forEach(({ passed, failures }, i) => {
    console.log(`${VIEWS[i].name}：合格 ${passed}、不合格 ${failures.length}`);
    for (const failure of failures) console.log(`  ${failure}`);
  });
  process.exitCode = results.some(({ failures }) => failures.length) ? 1 : 0;
} finally {
  sample.stop();
}
