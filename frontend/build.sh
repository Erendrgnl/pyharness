#!/usr/bin/env bash
# static/vendor altındaki yerel kütüphane paketlerini yeniden üretir (yalnızca geliştirme makinesinde, internet gerekir).
# Çalışma zamanında Node ya da internet gerekmez; üretilen dosyalar projeyle birlikte taşınır.
set -euo pipefail
cd "$(dirname "$0")"
VENDOR=../harness/static/vendor
mkdir -p "$VENDOR" .build && cd .build
[ -f package.json ] || npm init -y >/dev/null
npm i --silent three marked dompurify highlight.js mermaid jszip docx-preview pptx-preview xlsx@0.18.5 esbuild
cp ../render.entry.js ../three.entry.js .
npx esbuild render.entry.js --bundle --minify --format=esm --outfile="../$VENDOR/render.js"
npx esbuild three.entry.js --bundle --minify --format=esm --outfile="../$VENDOR/three.js"
npx esbuild node_modules/mermaid/dist/mermaid.esm.min.mjs --bundle --minify --format=iife --global-name=__mermaid --outfile="../$VENDOR/mermaid.min.js"
cp node_modules/docx-preview/dist/docx-preview.min.js node_modules/jszip/dist/jszip.min.js \
   node_modules/pptx-preview/dist/pptx-preview.umd.js node_modules/xlsx/dist/xlsx.full.min.js "../$VENDOR/"
cp node_modules/highlight.js/styles/github.min.css "../$VENDOR/hljs-light.css"
cp node_modules/highlight.js/styles/github-dark.min.css "../$VENDOR/hljs-dark.css"
