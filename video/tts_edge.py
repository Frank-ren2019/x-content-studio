#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate natural Chinese narration with Edge neural TTS."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import edge_tts

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_video_v2 import SCENES, TMP  # noqa: E402

VOICE = "zh-CN-XiaoxiaoNeural"
RATE = "-8%"
PITCH = "+0Hz"


async def generate_one(index: int, text: str, out: Path) -> None:
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    communicate = edge_tts.Communicate(
        text, VOICE, rate=RATE, pitch=PITCH, proxy=proxy
    )
    await communicate.save(str(out))


async def main() -> None:
    for i, scene in enumerate(SCENES):
        out = TMP / f"voice_edge_{i + 1:02d}.mp3"
        if out.exists() and out.stat().st_size > 5000:
            print(f"scene {i + 1:02d}: exists")
            continue
        print(f"scene {i + 1:02d}: generating...", flush=True)
        await generate_one(i, scene["narration"], out)
        print(f"scene {i + 1:02d}: {out.stat().st_size} bytes")


if __name__ == "__main__":
    asyncio.run(main())
