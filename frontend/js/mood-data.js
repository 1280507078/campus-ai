// @ts-check
/* 心情日历的 12 种心情：一处定义，日历格子和选择面板都从这里取。
 *
 * ## 为什么是一份常量，而不是接口拉
 * 表情图是静态资源（img/mood 下的 webp），标签也几乎不会变；多一次请求只会让
 * 日历先闪一片空白。真正会变的只有「用户哪天选了什么」，那部分走
 * /api/emotion/moods。
 *
 * ## key 与后端白名单必须一致
 * 后端 models/schemas.py 的 MOOD_KEYS 是同一份清单。改这里就要改那里 ——
 * 不一致的后果是「点下去 422」，而且只在真正点的时候才发现。
 *
 * ## 颜色约定（表情图的底色，不是 CSS）
 * 开心 奶油黄 · 兴奋 珊瑚粉/蜜桃橙 · 感动 玫瑰粉 · 平静 薄荷绿 ·
 * 一般 雾灰蓝 · 无聊 浅橄榄 · 疲惫 灰蓝紫 · 害羞 淡粉橘 ·
 * 迷茫 薰衣草紫 · 难过 冷灰蓝 · 焦虑 冷青绿 · 烦躁 浅砖红。
 * 色调跟着情绪走：暖色=正向，冷色=低落，灰系=平淡/疲惫。
 * 底色调整时 12 张要一起重画（同一批出图才像一套），
 * 出完用 gtest/build_mood_icons.py 统一裁成同一直径的圆。
 */

/** @type {{key:string,label:string,img:string}[]} */
const MOODS = [
  { key: "happy", label: "开心", img: "img/mood/happy.webp" },
  { key: "excited", label: "兴奋", img: "img/mood/excited.webp" },
  { key: "grateful", label: "感动", img: "img/mood/grateful.webp" },
  { key: "calm", label: "平静", img: "img/mood/calm.webp" },
  { key: "meh", label: "一般", img: "img/mood/meh.webp" },
  { key: "bored", label: "无聊", img: "img/mood/bored.webp" },
  { key: "tired", label: "疲惫", img: "img/mood/tired.webp" },
  { key: "shy", label: "害羞", img: "img/mood/shy.webp" },
  { key: "confused", label: "迷茫", img: "img/mood/confused.webp" },
  { key: "sad", label: "难过", img: "img/mood/sad.webp" },
  { key: "anxious", label: "焦虑", img: "img/mood/anxious.webp" },
  { key: "angry", label: "烦躁", img: "img/mood/angry.webp" },
];

/** key -> 元数据（key 不认识时返回 null，调用方要能接受） */
function moodMeta(key) {
  for (const m of MOODS) if (m.key === key) return m;
  return null;
}

/** 本地日期 "YYYY-MM-DD"。不能用 toISOString：东八区晚上 8 点后会算成第二天。 */
function moodIso(d) {
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}
