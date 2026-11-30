#!/usr/bin/env python3
"""下载小Y 用的中文语音模型（piper，63MB）。

跑法：python tools/get_tts_model.py

## 为什么单独一个脚本

模型是运行时资源，不是源码：63MB 打进交付包会让 10MB 的包变成 74MB，而
**没装模型不影响任何功能** —— `/api/tts/speak` 返回 503，前端自动回落浏览器
自带的语音合成。所以它放在 `.gitignore` 与打包排除表里，谁要更好的音色谁跑一次。

## 为什么从镜像下

HuggingFace 在国内经常连不上（本机实测走代理返回 502）。hf-mirror 是它的
公开镜像，路径完全一致，直连即可 —— 注意**不要**挂代理，挂了反而 502。
"""
from __future__ import annotations

import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "backend" / "tts_voice"
NAME = "zh_CN-huayan-medium"
BASE = "https://hf-mirror.com/rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium"

FILES = {
    NAME + ".onnx": 63201294,
    NAME + ".onnx.json": 4822,
}


def size_of(p: Path) -> int:
    try:
        return p.stat().st_size
    except OSError:
        return -1


def fetch(name: str, want: int) -> bool:
    dest = DEST / name
    if size_of(dest) == want:
        print("  已存在且大小一致，跳过：" + name)
        return True
    url = BASE + "/" + name
    print("  下载 " + name + " …")
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        # 不走系统代理：镜像在国内可直连，挂上代理反而 502
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=120) as r, open(tmp, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
    except Exception as e:                        # noqa: BLE001
        print("  失败：%s" % e)
        if tmp.exists():
            tmp.unlink()
        return False
    got = size_of(tmp)
    if got != want:
        print("  大小不对：拿到 %d 字节，应该是 %d" % (got, want))
        tmp.unlink()
        return False
    os.replace(tmp, dest)
    print("  完成 %d 字节" % got)
    return True


def main() -> int:
    print("语音模型目录：" + str(DEST))
    DEST.mkdir(parents=True, exist_ok=True)
    ok = True
    for name, want in FILES.items():
        ok = fetch(name, want) and ok
    if not ok:
        print("\n没下全。可以手动从"
              "\n  " + BASE + "/"
              "\n下载这两个文件放进上面那个目录。")
        return 1
    print("\n装好了。重启后端，小Y 就会用这个音色说话；")
    print("想换音色改 backend/services/tts.py 的 PIPER_MODEL。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
