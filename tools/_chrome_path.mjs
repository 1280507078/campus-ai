/* 浏览器可执行文件的统一解析。

 为什么需要：这 5 个端到端脚本原先把 CHROME 默认值写成
   `/root/.cache/ms-playwright/chromium-1208/chrome-linux64/chrome` ——
   那是 Linux 沙箱的路径。换到 Windows 上（开发机 / 评委机器）直接报
   「Executable doesn't exist」，看着像测试全挂了，只是路径不对。

 顺序：
   ① CHROME_PATH（显式指定优先）
   ② Windows：%LOCALAPPDATA% 下 playwright 下载的 chromium-*（版本号会变，逐个找）
   ③ Windows：系统装的 Chrome / Edge
   ④ 其他平台 / 都没找到：返回 undefined，让 playwright 自己找
      （本机 `npx playwright install` 过也能跑）。
*/
import fs from "fs";

function exists(p) {
  try {
    return !!p && fs.existsSync(p);
  } catch {
    return false;
  }
}

export function chromePath() {
  if (process.env.CHROME_PATH) return process.env.CHROME_PATH;
  if (process.platform !== "win32") return undefined;

  const cands = [];
  const local = process.env.LOCALAPPDATA;
  if (local) {
    try {
      for (const d of fs.readdirSync(`${local}\\ms-playwright`)) {
        if (d.startsWith("chromium-")) {
          cands.push(`${local}\\ms-playwright\\${d}\\chrome-win64\\chrome.exe`);
        }
      }
    } catch {
      /* 没装过 playwright 浏览器：继续找系统浏览器 */
    }
  }
  cands.push(
    "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
  );
  return cands.find(exists);
}
