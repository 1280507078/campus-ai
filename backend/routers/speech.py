"""小Y 的朗读接口：一句一句合成 wav 回去。

为什么不在这里做流式：一句 30 字合成 0.2 秒，等齐了再发用户察觉不到；
流式要维护分片 wav 头，前端拼播放反而更脆。长回答由前端按句切开多次请求。
"""
import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Response

from models.orm import User
from models.schemas import SpeakIn
from routers.auth import get_current_user
from services import tts
from services.rate_limit import allow as _rate_allow

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(get_current_user)])


@router.post("/speak")
async def speak(data: SpeakIn, user: User = Depends(get_current_user)):
    text = (data.text or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="没有要念的内容。")

    # 40 次/分钟：一条回答通常切 2~4 句，够一个人连问十几轮。
    #   防的是「循环朗读」把 CPU 占满 —— 合成走的是后端这台机器。
    if not _rate_allow(f"tts:{user.id}", limit=40, window_sec=60):
        raise HTTPException(status_code=429, detail="念得有点密，稍等一下。")

    try:
        # 合成是纯 CPU 的同步调用（0.2 秒），扔到线程里跑，别卡住事件循环
        wav = await asyncio.to_thread(tts.synth_wav, text, bool(data.slow))
    except tts.TTSError as e:
        # 缺模型 / 缺 piper / 合成失败：都归到「这台机器没有本地语音」，
        #   前端收到非 200 就回落到 speechSynthesis，用户听到的还是人声。
        logger.info("朗读不可用（回落浏览器）：%s", e)
        raise HTTPException(
            status_code=503,
            detail="这台机器暂时没有本地语音，先用浏览器自带的念。",
        ) from e

    return Response(
        content=wav,
        media_type="audio/wav",
        headers={
            # 同一句话重复朗读是常态，允许浏览器自己缓存；
            #   private 是因为要带 token 才能拿，别让中间网关存。
            "Cache-Control": "private, max-age=86400",
            # 客户端按字节数算时长用不上，但出问题时能一眼看出是不是空音频
            "Content-Length": str(len(wav)),
        },
    )
