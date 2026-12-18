"""小Y 的朗读：后端合成中文语音（piper），装不上就交给浏览器。

为什么不用浏览器自带的 speechSynthesis：Windows 只带慧慧 / 康康这类拼接音，
念长句像在报数字；Edge 的「晓晓」是自然音，但要看用户机器装没装那套语音包
（本机实测 `getVoices()` 里根本没有）。放在后端合成，音色和机器无关。

模型 63MB 随包分发（`backend/tts_voice/`），开箱即用。缺模型、缺
piper 包、合成失败，一律抛 `TTSError` —— 接口返回 503，前端回落到
speechSynthesis，不会变成「按了没反应」。

合成一次 30 字左右的句子约 0.05 秒（实时因子 0.03），所以这里不排队、不流式，
直接整句出 wav。但**首次**要先把 63MB 模型读进内存，实测 1 秒 —— 这一秒
落在用户的第一次提问上就是「点了没反应」。所以启动后由 `warmup()` 提前加载，
把这一秒挪到还没人用的时候。
"""
from __future__ import annotations

import io
import logging
import os
import threading
import wave
from collections import OrderedDict
from pathlib import Path

from config import BASE_DIR

logger = logging.getLogger(__name__)

# 模型目录可用环境变量挪走（打包 / 部署时模型常放在别处）。
# 刻意不叫 backend/piper：`backend` 在 sys.path 上，同名目录会把真正的
# `import piper` 顶掉。
MODEL_DIR = Path(os.getenv("PIPER_MODEL_DIR") or (BASE_DIR / "tts_voice"))
MODEL_NAME = os.getenv("PIPER_MODEL") or "zh_CN-huayan-medium"

# 一句最多多少字。前端按句切好再发，这里是最后那道闸：直接打接口塞一篇长文，
# 合成要几百毫秒还白占缓存。
MAX_CHARS = 300

# 缓存按「文本 + 语速」存 wav 字节。小Y 的回答复读率不低（食堂几点开、
# 去某处的路线），第二次直接命中，不再过一遍模型。
CACHE_MAX = 128

# piper 的 length_scale 是**音素时长倍数**，大于 1 才是变慢（实测 0.92 反而
# 比 1.0 短 10%）。1.25 大约慢一成半，听得出来又不拖沓。
# 单次时长会有 ±5% 的抖动（noise_w 给时长预测器加的随机量），别按单句微调参数。
_RATE_SLOW = 1.25


class TTSError(RuntimeError):
    """合成不可用。`reason` 只用于日志，不回给前端。"""


_voice = None
_load_failed = False
_load_lock = threading.Lock()
# piper 的 voice 对象不是线程安全的，并发合成会串音；一次 0.2 秒，串起来够快
_synth_lock = threading.Lock()
_cache: "OrderedDict[tuple, bytes]" = OrderedDict()
_cache_lock = threading.Lock()


def model_file() -> Path:
    return MODEL_DIR / (MODEL_NAME + ".onnx")


def config_file() -> Path:
    return MODEL_DIR / (MODEL_NAME + ".onnx.json")


def is_ready() -> bool:
    """两个文件都在才算就绪 —— 只拷了 onnx 没有 json 时 piper 会自己猜路径，
    无匹配时抛异常，不如提前判掉。"""
    return model_file().is_file() and config_file().is_file()


def _load():
    global _voice, _load_failed
    if _voice is not None:
        return _voice
    if _load_failed:
        raise TTSError("模型加载过一次失败，本次运行不再重试")
    with _load_lock:
        if _voice is not None:
            return _voice
        if _load_failed:
            raise TTSError("模型加载过一次失败，本次运行不再重试")
        if not is_ready():
            _load_failed = True
            raise TTSError("没有语音模型：%s" % model_file())
        try:
            from piper import PiperVoice
        except ImportError as e:
            _load_failed = True
            raise TTSError("没装 piper-tts：%s" % e) from e
        try:
            _voice = PiperVoice.load(str(model_file()),
                                     config_path=str(config_file()))
        except Exception as e:                        # noqa: BLE001
            _load_failed = True
            logger.warning("本地语音合成加载失败（朗读回落浏览器）：%s", e)
            raise TTSError("模型加载失败：%s" % e) from e
        logger.info("本地语音合成就绪：%s", MODEL_NAME)
    return _voice


def _cache_get(key):
    with _cache_lock:
        data = _cache.get(key)
        if data is not None:
            _cache.move_to_end(key)
        return data


def _cache_put(key, data: bytes) -> None:
    with _cache_lock:
        _cache[key] = data
        _cache.move_to_end(key)
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)


def synth_wav(text: str, slow: bool = False) -> bytes:
    """把一句话合成 wav 字节。不可用时抛 TTSError。

    调用方负责 `await asyncio.to_thread(...)`：这里是纯 CPU 的同步实现，
    直接在事件循环里跑会把整台服务卡住 0.2 秒。
    """
    s = " ".join((text or "").split())
    if not s:
        raise TTSError("空文本")
    if len(s) > MAX_CHARS:
        raise TTSError("文本超过 %d 字" % MAX_CHARS)

    scale = _RATE_SLOW if slow else 1.0
    key = (s, scale)
    hit = _cache_get(key)
    if hit is not None:
        return hit

    voice = _load()
    buf = io.BytesIO()
    with _synth_lock:
        try:
            from piper import SynthesisConfig
            cfg = SynthesisConfig(length_scale=scale)
        except Exception:                             # noqa: BLE001
            cfg = None
        try:
            with wave.open(buf, "wb") as w:
                if cfg is not None:
                    voice.synthesize_wav(s, w, syn_config=cfg)
                else:
                    voice.synthesize_wav(s, w)
        except Exception as e:                        # noqa: BLE001
            logger.warning("语音合成失败：%s", e)
            raise TTSError("合成失败：%s" % e) from e

    data = buf.getvalue()
    if len(data) <= 44:                               # 只有 wav 头
        raise TTSError("合成结果为空")
    _cache_put(key, data)
    return data


def warmup() -> str:
    """启动时把模型读进内存，返回一句给日志看的结果。

    加载 63MB 要 1 秒，第一次朗读请求会白白多等这一秒。挪到启动后
    （后台线程，不 await）就没人在等它了。

    失败只记一笔、不抛：没装 piper 或模型缺失时，朗读本来就该回落到浏览器，
    不能让一个可选功能拖垮启动。
    """
    if not is_ready():
        return "没有语音模型，朗读回落到浏览器"
    try:
        _load()
    except TTSError as e:
        return "语音合成不可用，朗读回落到浏览器：%s" % e
    except Exception as e:                        # noqa: BLE001
        return "语音合成预热失败，朗读回落到浏览器：%s" % e
    return "语音合成就绪：%s" % MODEL_NAME


def clear_cache() -> None:
    """测试用：换模型或改参数后把旧的 wav 清掉。"""
    with _cache_lock:
        _cache.clear()
