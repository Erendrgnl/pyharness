# Üçüncü taraf bileşenler

`harness/static/vendor/` altındaki ön uç dosyaları aşağıdaki açık kaynak paketlerden `frontend/build.sh` ile üretilmiş ya da olduğu gibi kopyalanmıştır.
Lisanslar paket meta verisinden alınmıştır; dağıtımda her paketin kendi lisans metni geçerlidir.

| Paket | Kullanım | Lisans |
|---|---|---|
| [three](https://github.com/mrdoob/three.js) | Projeler 3B sahnesi (`three.js`) | MIT |
| [marked](https://github.com/markedjs/marked) | Markdown çizimi (`render.js`) | MIT |
| [DOMPurify](https://github.com/cure53/DOMPurify) | HTML temizleme (`render.js`) | MPL-2.0 OR Apache-2.0 |
| [highlight.js](https://github.com/highlightjs/highlight.js) | Kod renklendirme (`render.js`, `hljs-*.css`) | BSD-3-Clause |
| [mermaid](https://github.com/mermaid-js/mermaid) | Diyagramlar (`mermaid.min.js`) | MIT |
| [JSZip](https://github.com/Stuk/jszip) | Zip okuma (`jszip.min.js`) | MIT OR GPL-3.0-or-later (MIT seçilmiştir) |
| [docx-preview](https://github.com/VolodymyrBaydalka/docxjs) | docx görüntüleyici | Apache-2.0 |
| [pptx-preview](https://www.npmjs.com/package/pptx-preview) | pptx görüntüleyici (`pptx-preview.umd.js`) | ISC |
| [SheetJS (xlsx 0.18.5)](https://sheetjs.com) | xlsx/csv görüntüleyici | Apache-2.0 |

Yalnızca derleme sırasında: [esbuild](https://github.com/evanw/esbuild) (MIT).

Python bağımlılıkları (`requirements.txt`): Starlette (BSD-3-Clause), Uvicorn (BSD-3-Clause), websockets (BSD-3-Clause), HTTPX (BSD-3-Clause), Pydantic (MIT),
PyYAML (MIT), croniter (MIT).
