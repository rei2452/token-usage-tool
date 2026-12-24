// Chrome を動かして、場面（scenes.html）を1コマずつ撮り、動画にする。
// 先に sample.py を動かしておく。Node 22 以降と ffmpeg を使い、ほかの部品は要らない。
//
//   node render.mjs video 書き先.mp4                動画を作る
//   node render.mjs poster 書き先.jpg 秒             その秒のコマを、サイトに置く動画の表紙にする
//   node render.mjs sheet 書き先.png 秒,秒,…        その秒のコマを縮めて並べる（作る前の確認用）
//   node render.mjs shot 書き先.png URL 幅 高さ     ページを1枚撮る

import { spawn } from "node:child_process";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = process.env.CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe";
const SCENES = "http://127.0.0.1:47846/scenes.html";
const SIZE = 1080;
const FPS = 30;
const PAGES = 4; // 同時に動かす Chrome の数

export async function openPage(url, width, height) {
  const profile = await mkdtemp(join(tmpdir(), "promo-"));
  const chrome = spawn(CHROME, [
    "--headless=new", "--disable-gpu", "--no-first-run", "--hide-scrollbars",
    `--user-data-dir=${profile}`, "--remote-debugging-port=0", "about:blank",
  ], { stdio: ["ignore", "ignore", "pipe"] });
  const ended = new Promise((resolve) => chrome.once("exit", resolve));
  process.once("exit", () => chrome.kill()); // 途中で失敗しても、Chrome を残さない
  const port = await new Promise((resolve, reject) => {
    let text = "";
    chrome.stderr.on("data", (part) => {
      text += part;
      const found = text.match(/DevTools listening on ws:\/\/[^:]+:(\d+)/);
      if (found) resolve(found[1]);
    });
    chrome.once("exit", () => reject(new Error("Chrome が起動できませんでした")));
  });
  const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const socket = new WebSocket(targets.find((one) => one.type === "page").webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });

  const waiting = new Map();
  const problems = [];
  let count = 0;
  let loaded;
  socket.onmessage = ({ data }) => {
    const message = JSON.parse(data);
    if (message.id) {
      const { resolve, reject } = waiting.get(message.id);
      waiting.delete(message.id);
      if (message.error) reject(new Error(message.error.message));
      else resolve(message.result);
    } else if (message.method === "Page.loadEventFired") loaded();
    else if (message.method === "Runtime.exceptionThrown") problems.push(message.params.exceptionDetails.exception?.description);
    else if (message.method === "Log.entryAdded") problems.push(`${message.params.entry.level} ${message.params.entry.text}`);
  };
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    waiting.set(++count, { resolve, reject });
    socket.send(JSON.stringify({ id: count, method, params }));
  });
  const run = async (expression) => {
    const { result, exceptionDetails } = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? exceptionDetails.text);
    return result.value;
  };
  const picture = async (format, quality) => Buffer.from(
    (await send("Page.captureScreenshot", { format, quality })).data, "base64");
  const close = async () => {
    send("Browser.close").catch(() => {}); // 返事が届く前に終わることがあるので、返事は待たない
    await ended;
    await rm(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
  };

  await send("Page.enable");
  await send("Runtime.enable");
  await send("Log.enable");
  await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 700 });
  const ready = new Promise((resolve) => { loaded = resolve; });
  // 画面の動きの途中を写さないように、動きを減らす設定で開く
  await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
  await send("Page.navigate", { url });
  await ready;
  await run("document.fonts.ready.then(() => new Promise((done) => setTimeout(done, 400)))");
  return { send, run, picture, close, problems };
}

function encode(options, target) {
  const ffmpeg = spawn("ffmpeg", ["-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", String(FPS), "-i", "-",
    ...options, "-map_metadata", "-1", target], { stdio: ["pipe", "inherit", "inherit"] });
  const ended = new Promise((resolve, reject) => ffmpeg.once("exit", (code) => (
    code ? reject(new Error(`ffmpeg が ${code} で終わりました`)) : resolve())));
  return { ffmpeg, ended };
}

async function capture(times) {
  const pictures = new Array(times.length);
  const part = Math.ceil(times.length / PAGES);
  await Promise.all(Array.from({ length: PAGES }, async (_, page) => {
    const from = page * part;
    const to = Math.min(times.length, from + part);
    if (from >= to) return;
    const { run, picture, close, problems } = await openPage(SCENES, SIZE, SIZE);
    try {
      let last;
      for (let i = from; i < to; i += 1) {
        const look = await run(`seek(${times[i]})`); // 見た目が前のコマと同じなら撮り直さない
        pictures[i] = look === last ? pictures[i - 1] : await picture("png");
        last = look;
      }
    } finally {
      await close();
    }
    if (problems.length) throw new Error(problems.join("\n"));
  }));
  return pictures;
}

async function write(pictures, options, target) {
  const { ffmpeg, ended } = encode(options, target);
  for (const one of pictures) {
    if (!ffmpeg.stdin.write(one)) await new Promise((resolve) => ffmpeg.stdin.once("drain", resolve));
  }
  ffmpeg.stdin.end();
  await ended;
}

const [command, target, ...rest] = process.argv.slice(2);
if (command === "video") {
  const { run, close } = await openPage(SCENES, SIZE, SIZE);
  const length = await run("LENGTH");
  await close();
  const times = Array.from({ length: Math.round(length * FPS) }, (_, i) => i / FPS);
  await write(await capture(times), ["-c:v", "libx264", "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p",
    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
    "-vf", "scale=out_color_matrix=bt709", "-movflags", "+faststart"], target);
  console.log(`${length} 秒、${times.length} コマ`);
} else if (command === "sheet") {
  const times = rest[0].split(",").map(Number);
  const columns = Math.min(4, times.length);
  await write(await capture(times), ["-vf", `scale=480:-1,tile=${columns}x${Math.ceil(times.length / columns)}:padding=8:color=gray`,
    "-frames:v", "1"], target);
} else if (command === "poster") {
  await write(await capture([Number(rest[0])]), ["-vf", "scale=720:-1", "-q:v", "4", "-frames:v", "1"], target);
} else if (command === "shot") {
  const [url, width, height] = rest;
  const { picture, close, problems } = await openPage(url, Number(width), Number(height));
  await writeFile(target, await picture("png"));
  await close();
  if (problems.length) console.log(problems.join("\n"));
}
