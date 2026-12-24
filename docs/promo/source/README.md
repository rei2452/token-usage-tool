# 紹介の動画とサイトの作り直し方

- `../index.html`：紹介サイト。動画も中に入っているので、このファイルだけで開ける
- `../tokenusage-promo.mp4`：紹介動画（24.2秒、1080×1080、音なし）

使用量と金額の数字は、架空の記録を本物の読み取りと集計に通して作った見本。実際の記録は読まない。

## 要るもの
Python 3.11、Node 22 以降、ffmpeg、Google Chrome（既定と違う場所にあるときは、環境変数 `CHROME` で指定する）。

## 手順
リポジトリの一番上のフォルダで実行する。サイトの文章だけを直したときは、4 だけでよい。

1. 見本の画面を動かす。3 が終わるまで閉じない：`python -X utf8 docs/promo/source/sample.py`
2. 別のターミナルで動画を作る：`node docs/promo/source/render.mjs video docs/promo/tokenusage-promo.mp4`
3. サイトに置く動画の表紙を作る：`node docs/promo/source/render.mjs poster docs/promo/source/poster.jpg 7`
4. `site.html` からサイトを組み立てる：`python -X utf8 docs/promo/source/build_site.py`

動画の場面は `scenes.html`、見本の数字は `sample.py` にある。

`site.html` の `<style>` は2つある。1つ目はページの土台、2つ目は触った手ごたえ（載せる、押す、離す）のために足した分。動きを変えるときは2つ目を直す。
