/* 品牌图标生成器：favicon.ico / favicon.png / img/icon-192.png / img/icon-512.png
 *
 * 为什么需要它：这四份都是**二进制产物**，颜色抄在像素里。改品牌色时没人会想到
 * 它们，于是出现过「顶栏已经是青→靛，浏览器标签页还是上一版的紫」——
 * 从页面上完全看不出来，只有盯着标签页才发现。
 *
 * 颜色的唯一来源是 js/icons.js 的 logoMark()：本脚本把它加载进来，按各尺寸
 * 直接渲染，不在这边另抄一份渐变。改色之后重跑一次即可：
 *
 *   node tools/make_icons.mjs
 *
 * 两头都不引入依赖：
 *   · 渲染用 playwright（打包链的截图脚本也用它）；
 *   · PNG 编码在浏览器里做（CompressionStream 的 deflate 就是 IDAT 要的 zlib），
 *     并压成 256 色索引图 —— 真彩色存一张 512 图标要 268KB，索引图只要三分之一。
 */
import fs from "node:fs";
import path from "node:path";
import { chromium } from "file:///C:/Users/z1280/node_modules/playwright/index.mjs";

const ROOT = path.resolve(import.meta.dirname, "..", "frontend");

/* ICO 里放这些尺寸：16/24/32 是标签页与任务栏，48/64 是桌面快捷方式，
   128/256 是资源管理器的大图标视图。 */
const ICO_SIZES = [16, 24, 32, 48, 64, 128, 256];

const browser = await chromium.launch();
const page = await browser.newPage();
await page.goto("about:blank");
// 直接用应用里的那份造型：加载 icons.js，调用 logoMark(size)
await page.addScriptTag({ path: path.join(ROOT, "js", "icons.js") });

/* 在页面里把一个边长的 logo 渲染成 256 色 PNG（base64）。
   四步都在浏览器完成：解码 svg → 取像素 → 减色 → 编 PNG。 */
async function renderPng8(size) {
  return page.evaluate(async (px) => {
    /* ---- 1. svg → 像素 ---- */
    // 内联进 HTML 的 svg 不需要 xmlns，但当成图片单独解码时**必须有**，否则解码失败
    const svg = window.logoMark(px).replace(
      "<svg ", '<svg xmlns="http://www.w3.org/2000/svg" '
    );
    const img = new Image();
    img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
    await img.decode();
    const cv = document.createElement("canvas");
    cv.width = px;
    cv.height = px;
    const g = cv.getContext("2d");
    g.drawImage(img, 0, 0, px, px);
    const { data } = g.getImageData(0, 0, px, px);

    /* ---- 2. 减色：中位切分（median cut）----
       图标内容是一条渐变 + 白色 Y + 半透明白高光，颜色本来就在一条线上，
       256 色足够，肉眼看不出差别。4 个通道一起切，圆角处的半透明边也保住了。 */
    const px4 = [];
    for (let i = 0; i < data.length; i += 4) {
      px4.push([data[i], data[i + 1], data[i + 2], data[i + 3]]);
    }
    const ranges = (box) => {
      let best = { span: -1, ch: 0 };
      for (let ch = 0; ch < 4; ch++) {
        let lo = 255, hi = 0;
        for (const p of box) { if (p[ch] < lo) lo = p[ch]; if (p[ch] > hi) hi = p[ch]; }
        const span = hi - lo;
        if (span > best.span) best = { span, ch };
      }
      return best;
    };
    let boxes = [px4];
    while (boxes.length < 256) {
      let pick = -1, score = 0;
      for (let i = 0; i < boxes.length; i++) {
        if (boxes[i].length < 2) continue;
        const { span } = ranges(boxes[i]);
        // 跨度大的盒子先切；同样的跨度下，像素多的盒子更值得再分一次
        const s = span * Math.log2(boxes[i].length + 1);
        if (s > score) { score = s; pick = i; }
      }
      if (pick < 0) break;
      const box = boxes[pick];
      const { ch } = ranges(box);
      box.sort((a, b) => a[ch] - b[ch]);
      const mid = box.length >> 1;
      boxes.splice(pick, 1, box.slice(0, mid), box.slice(mid));
    }
    const palette = boxes.filter((b) => b.length).map((b) => {
      const s = [0, 0, 0, 0];
      for (const p of b) for (let ch = 0; ch < 4; ch++) s[ch] += p[ch];
      return s.map((v) => Math.round(v / b.length));
    });

    /* ---- 3. 映射：每个像素找最近的颜色 ----
       带上 alpha 的距离：透明像素只和透明的聚在一起，不会被吸到白色上去。 */
    const idx = new Uint8Array(px * px);
    const cache = new Map();
    for (let i = 0, j = 0; i < data.length; i += 4, j++) {
      const r = data[i], gg = data[i + 1], b = data[i + 2], a = data[i + 3];
      const key = (r << 24 | gg << 16 | b << 8 | a) >>> 0;
      let hit = cache.get(key);
      if (hit === undefined) {
        let best = 0, bestD = Infinity;
        for (let k = 0; k < palette.length; k++) {
          const p = palette[k];
          const dr = r - p[0], dg = gg - p[1], db = b - p[2], da = a - p[3];
          const d = dr * dr + dg * dg + db * db + da * da * 2;
          if (d < bestD) { bestD = d; best = k; }
        }
        hit = best;
        cache.set(key, hit);
      }
      idx[j] = hit;
    }

    /* ---- 4. 编码 PNG（colorType 3 = 索引色）---- */
    const crcTable = (() => {
      const t = new Uint32Array(256);
      for (let n = 0; n < 256; n++) {
        let c = n;
        for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
        t[n] = c >>> 0;
      }
      return t;
    })();
    const crc32 = (buf) => {
      let c = 0xffffffff;
      for (let i = 0; i < buf.length; i++) c = crcTable[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
      return (c ^ 0xffffffff) >>> 0;
    };
    const u32 = (v) => new Uint8Array([v >>> 24 & 255, v >>> 16 & 255, v >>> 8 & 255, v & 255]);

    const chunk = (type, body) => {
      // 结构：长度(4) 类型(4) 数据 CRC(4)；CRC 算的是「类型 + 数据」，不含长度
      const head = new Uint8Array(8);
      head.set(u32(body.length), 0);
      head.set([...type].map((c) => c.charCodeAt(0)), 4);
      const tail = new Uint8Array(4);
      tail.set(u32(crc32(new Uint8Array([...head.slice(4), ...body]))), 0);
      return new Uint8Array([...head, ...body, ...tail]);
    };

    const ihdr = new Uint8Array([...u32(px), ...u32(px), 8, 3, 0, 0, 0]);
    const plte = new Uint8Array(palette.flatMap((p) => p.slice(0, 3)));
    const trns = new Uint8Array(palette.map((p) => p[3]));

    // 每行前面一个 filter 字节（0 = 不过滤：索引图用过滤反而更大）
    const raw = new Uint8Array(px * (px + 1));
    for (let y = 0; y < px; y++) {
      raw[y * (px + 1)] = 0;
      raw.set(idx.subarray(y * px, (y + 1) * px), y * (px + 1) + 1);
    }
    const zlib = new Uint8Array(
      await new Response(
        new Blob([raw]).stream().pipeThrough(new CompressionStream("deflate"))
      ).arrayBuffer()
    );

    const png = new Uint8Array([
      0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a,
      ...chunk("IHDR", ihdr),
      ...chunk("PLTE", plte),
      ...chunk("tRNS", trns),
      ...chunk("IDAT", zlib),
      ...chunk("IEND", new Uint8Array(0)),
    ]);

    let bin = "";
    for (let i = 0; i < png.length; i++) bin += String.fromCharCode(png[i]);
    return btoa(bin);
  }, size);
}

/* ICO 容器：Vista 之后允许每个条目直接放整段 PNG，
   不用再写 BMP 的调色板与掩码位。条目按边长升序。 */
function buildIco(images) {
  const head = Buffer.alloc(6);
  head.writeUInt16LE(0, 0);          // reserved
  head.writeUInt16LE(1, 2);          // type = icon
  head.writeUInt16LE(images.length, 4);

  let offset = 6 + 16 * images.length;
  const entries = [];
  for (const { size, data } of images) {
    const e = Buffer.alloc(16);
    e.writeUInt8(size >= 256 ? 0 : size, 0);   // 0 表示 256
    e.writeUInt8(size >= 256 ? 0 : size, 1);
    e.writeUInt8(0, 2);                        // 调色板数
    e.writeUInt8(0, 3);                        // reserved
    e.writeUInt16LE(1, 4);                     // planes
    e.writeUInt16LE(32, 6);                    // bpp
    e.writeUInt32LE(data.length, 8);
    e.writeUInt32LE(offset, 12);
    entries.push(e);
    offset += data.length;
  }
  return Buffer.concat([head, ...entries, ...images.map((i) => i.data)]);
}

const png = async (size) => Buffer.from(await renderPng8(size), "base64");

const out = [];
const fav = await png(64);
fs.writeFileSync(path.join(ROOT, "favicon.png"), fav);
out.push(`favicon.png 64x64 ${(fav.length / 1024).toFixed(1)}KB`);

const icoImages = [];
for (const size of ICO_SIZES) icoImages.push({ size, data: await png(size) });
const ico = buildIco(icoImages);
fs.writeFileSync(path.join(ROOT, "favicon.ico"), ico);
out.push(`favicon.ico ${ICO_SIZES.join("/")} ${(ico.length / 1024).toFixed(1)}KB`);

for (const size of [192, 512]) {
  const buf = await png(size);
  fs.writeFileSync(path.join(ROOT, "img", `icon-${size}.png`), buf);
  out.push(`img/icon-${size}.png ${size}x${size} ${(buf.length / 1024).toFixed(1)}KB`);
}

await browser.close();
console.log(out.join("\n"));
