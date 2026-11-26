/* 测试公用：把 common.js 里的「课表周次 / 某天有哪些课」口径跑起来并导出。
 *
 * 为什么单独一个文件：
 *   起，`coursesOnDate` / `courseOnDate` / `parseWeeks` 这套判断
 *   搬到了 frontend/js/common.js（首页今日卡片也要用，而首页不引 planner-core）。
 *   于是任何想验证「今天有没有这门课」的 Node 测试，都得先把 common.js 跑起来，
 *   否则就是 `ReferenceError: coursesOnDate is not defined`。
 *
 * 用法（两个场景都覆盖）：
 *   · vm 沙箱里跑页面脚本 → `Object.assign(sandbox, loadWeekHelpers())`
 *   · 直接 eval 某段源码     → `Object.assign(globalThis, loadWeekHelpers())`
 *
 * common.js 顶层会跑 guardGate() / bindKeyboardActivation() / PWA 注入那段，
 * 所以用 Proxy 万能桩吞掉所有 DOM 副作用，只把纯函数捞出来。
 */
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

const NAMES = [
  "coursesOnDate", "courseOnDate", "parseWeeks", "weekNumberByDate",
  "courseShownInWeek", "semesterStart", "isoOf", "todayIso", "weekdayOf",
  "SEMESTER_START", "SEM_WEEKS_BEFORE", "SEM_WEEKS_AFTER",
];

export function loadWeekHelpers() {
  const stub = () => {
    const f = function () { return stub(); };
    return new Proxy(f, {
      get: (t, k) => (k === "then" || k === Symbol.toPrimitive ? undefined : stub()),
      apply: () => stub(),
      construct: () => stub(),
      has: () => true,
    });
  };
  const ctx = {
    console,
    document: stub(),
    window: stub(),
    localStorage: stub(),
    crypto: stub(),
    navigator: stub(),
    location: { protocol: "file:", pathname: "/index.html", href: "file:///index.html" },
  };
  vm.createContext(ctx);
  const src = fs.readFileSync(path.join(ROOT, "frontend/js/common.js"), "utf8");
  vm.runInContext(src + `\n;globalThis.__week = { ${NAMES.join(", ")} };`, ctx);

  const out = {};
  for (const n of NAMES) out[n] = ctx.__week ? ctx.__week[n] : undefined;
  const missing = NAMES.filter((n) => out[n] === undefined);
  if (missing.length) {
    throw new Error(`common.js 里找不到：${missing.join(", ")}（口径函数被搬走或改名了？）`);
  }
  return out;
}
