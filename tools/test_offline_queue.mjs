// @ts-check
/* 离线写队列的静态守卫：断网时待办改动不丢，联网后按序重放。
   真正的 IDB 重放要在浏览器里跑；这里守住「接线」和三条边界，
   防止以后被顺手删掉（删了不会报错，只会在断网时悄悄丢数据）。 */
import fs from "node:fs";

const COMMON = fs.readFileSync("frontend/js/common.js", "utf8");
let pass = 0;
let fail = 0;

/** @param {string} name @param {boolean} cond @param {string} [detail] */
function check(name, cond, detail = "") {
  if (cond) { pass++; console.log(`  [PASS] ${name}${detail ? "  " + detail : ""}`); }
  else { fail++; console.log(`  [FAIL] ${name}${detail ? "  " + detail : ""}`); }
}

console.log("== 离线写队列 ==");
check("★ 入队 / 读取 / 删除 / 计数 / 重放 都在",
  /async function oqEnqueue\(/.test(COMMON)
  && /async function oqAll\(/.test(COMMON)
  && /async function oqDrop\(/.test(COMMON)
  && /async function oqCount\(/.test(COMMON)
  && /async function oqFlush\(/.test(COMMON));

check("★ 只接待办的写操作（登录/反馈/失物不排队）",
  /\/\^\\\/todo\(\\\/\|\$\)\//.test(COMMON) && /method !== "GET"/.test(COMMON));

check("★ 入队后返回 queued，调用方不会当成普通成功",
  /queued: true, offline: true/.test(COMMON));

check("★ 4xx 丢弃（请求本身有问题，重放无意义）",
  /res\.status >= 400 && res\.status < 500/.test(COMMON));

check("★ 5xx / 网络错误保留并停止（保持顺序）",
  /if \(!res\.ok\) break;/.test(COMMON) && /break;\s+\/\/ 还断着/.test(COMMON));

check("★ 入队去重（同一笔写操作不重复排队，重放时不会多出一条）",
  /store\.getAll\(\)/.test(COMMON) && /var dup =/.test(COMMON)
  && /r\.path === item\.path && r\.method === item\.method/.test(COMMON));

check("★ 队列空时不解析 API 地址（30 秒空转不碰网络配置）",
  /if \(!rows\.length\) return/.test(COMMON));

check("★ 联网自动补传", /addEventListener\("online"/.test(COMMON));
check("★ 每 30 秒兜底重试", /30000/.test(COMMON) && /oqFlush\(\)/.test(COMMON));

check("★ IndexedDB 不可用时优雅失败（隐私模式照常报错）",
  /typeof indexedDB === "undefined"/.test(COMMON));

check("★ 重放用同一套 token 头（网关会改 Authorization）",
  /headers\["X-Campus-Token"\] = token/.test(COMMON));

console.log("\n== 离线读缓存 ==");
check("★ 读写两个 store 都在（升级不丢旧队列）",
  /const OR_STORE = "reads"/.test(COMMON)
  && /indexedDB\.open\(OQ_DB, 2\)/.test(COMMON)
  && /objectStoreNames\.contains\(OR_STORE\)/.test(COMMON));
check("★ 读缓存只存白名单（不把整个后台搬进 IndexedDB）",
  /const OR_PREFIX = \[/.test(COMMON)
  && /function orCacheable\(/.test(COMMON)
  && /"\/timetable"/.test(COMMON) && /"\/todo"/.test(COMMON));
check("★ GET 成功顺手存一份", /orPut\(path, JSON\.stringify\(data\)\)/.test(COMMON));
check("★ 两次都失败才用缓存顶上（有网永远读实时）",
  /method === "GET" && orCacheable\(path\) && typeof orGet === "function"/.test(COMMON)
  && /await orGet\(path\)/.test(COMMON));
check("★ 缓存有保质期与条数上限",
  /OR_TTL_MS = 12 \* 60 \* 60 \* 1000/.test(COMMON) && /OR_MAX = 60/.test(COMMON));
check("★ 用缓存时明确告诉用户（不假装是实时数据）",
  /当前离线，显示 \$\{hit\.time\} 缓存的数据/.test(COMMON));

// 行为测试：把白名单函数抽出来跑几个真实路径
const _m = COMMON.match(/const OR_PREFIX = \[[\s\S]*?\];/);
const _f = COMMON.match(/function orCacheable\(path\) \{[\s\S]*?\n\}/);
let cacheable = () => false;
try {
  cacheable = new Function(`${_m[0]}\n${_f[0]}\nreturn orCacheable;`)();
} catch (e) {
  console.log("  [FAIL] 抽取 orCacheable 失败 " + e.message);
}
check("★ /timetable?week=13 命中", cacheable("/timetable?week=13"));
check("★ /todo 命中", cacheable("/todo"));
check("★ /auth/login 不命中", !cacheable("/auth/login"));
check("★ /admin/slow 不命中（慢请求列表不需要离线）", !cacheable("/admin/slow"));

console.log("\n== 按账号隔离（换人登录不能重放上一个人的操作）==");
/* 队列和读缓存都存过一个 uid：没有它的时候，A 断网时排的待办改动会在
   B 登录后拿 B 的 token 发出去 —— 轻则多出几条别人的待办，重则删掉 B 的同 id 行。 */
check("★ 入队时带上 uid", /uid: currentUid\(\)/.test(COMMON) && /function currentUid\(/.test(COMMON));
check("★ 重放前比对 uid，不一致就丢弃",
  /Number\(r\.uid \|\| 0\) !== uid/.test(COMMON) && /await oqDrop\(r\.id\); continue;/.test(COMMON));
check("★ 读缓存只认当前账号写的那份",
  /Number\(row\.uid \|\| 0\) !== currentUid\(\)/.test(COMMON));
check("★ 登出 / 注销时清 IndexedDB 里这个账号的两份数据",
  /oqPurgeUser\(uid \|\| 0\)/.test(COMMON) && /function oqPurgeUser\(/.test(COMMON)
  && /\[OQ_STORE, "id"\], \[OR_STORE, "path"\]/.test(COMMON));
check("★ 待办延迟删除也带 uid（否则会删到下一个人的同 id 行）",
  /JSON\.stringify\(\{ uid: currentUid\(\), ids: cur \}\)/.test(COMMON)
  && /rec\.uid !== currentUid\(\)/.test(COMMON));
check("★ 旧格式（纯 id 数组）不再被任何账号认领",
  /Array\.isArray\(obj\)\) return \{ uid: 0, ids: obj \}/.test(COMMON));
check("★ 清账号缓存时连待办补发清单一起清",
  /"todo_del_pending",\s+\/\/ 待办/.test(COMMON));

console.log("\n" + "=".repeat(56));
console.log(`  结论: ${pass} 通过 / ${fail} 失败`);
console.log("=".repeat(56));
process.exit(fail ? 1 : 0);
