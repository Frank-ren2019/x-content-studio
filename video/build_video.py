#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a 16:9 Chinese explainer video for X Content Studio.

Uses only local tools: Pillow for slides, macOS `say` for narration,
ffmpeg for encoding. No paid image/video model is required.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path("/Volumes/EXTERNAL/2026/X发文")
OUT = ROOT / "video"
TMP = OUT / "tmp"
TMP.mkdir(parents=True, exist_ok=True)

W, H = 1920, 1080
FPS = 30
FONT_PATH = "/System/Library/Fonts/Hiragino Sans GB.ttc"
FONT_INDEX_REG = 0   # Hiragino Sans GB W3
FONT_INDEX_BOLD = 2  # Hiragino Sans GB W6

ACCENT = (54, 207, 201, 255)    # teal
PURPLE = (124, 92, 255, 255)
AMBER = (255, 176, 32, 255)
TEXT = (240, 245, 255, 255)
MUTED = (190, 202, 222, 255)
DIM = (120, 132, 155, 255)

SCENES = [
    {
        "title": "X Content Studio",
        "subtitle": "一个自建的 X 内容工厂",
        "bullets": [
            "自动采集 · 智能选题 · 生成草稿",
            "人工补观点 · 审核 · 定时发布",
            "16:9 介绍版",
        ],
        "narration": "今天介绍一个自建的 X 内容工厂：采集、选题、写帖、审核、发布，一条流水线跑完。",
    },
    {
        "title": "一条内容流水线",
        "subtitle": "从素材到发布，八步闭环",
        "bullets": [
            "25 个中英文内容源自动采集",
            "候选池评分 → AI 生成事实框架",
            "人工补观点 → 审核 → 排期发布",
        ],
        "narration": "它把采集、去重、评分、生成、审核和发布连成闭环。AI 只给事实框架，观点必须你自己写。",
    },
    {
        "title": "内容源",
        "subtitle": "25 个中英文来源 · 5 分钟自动巡检",
        "bullets": [
            "资讯站 / Hacker News / Product Hunt",
            "GitHub Issues / arXiv / Stack Overflow",
            "自动去重 · 时效过滤 · AI 关键词筛选",
        ],
        "narration": "二十五个中英文来源，每五分钟巡检一次。按链接和标题双重去重，旧闻和无关内容自动降权。",
    },
    {
        "title": "GitHub 榜",
        "subtitle": "看真实增长，而不是老项目霸榜",
        "bullets": [
            "日 / 周 / 月 Star 增长与本月新建",
            "近 7 天热门 · 新项目飙升",
            "一键导入候选池，自动抓 README",
        ],
        "narration": "GitHub 榜看真实增长和新项目，不靠老项目霸榜，还能一键写推荐帖。",
    },
    {
        "title": "热点榜 · X 中文区",
        "subtitle": "6 个中文榜聚合 + X 全球 / 美国趋势",
        "bullets": [
            "微博 / 知乎 / B站 / 抖音 / 头条 / 百度",
            "同名话题合并，多榜同题优先",
            "关键词监控 · 通道自检 · 一键转选题",
        ],
        "narration": "六个中文榜合成 X 中文区，多榜同题排前面，关键词命中直接转选题。",
    },
    {
        "title": "X 帖拆解",
        "subtitle": "读正文 + 评论区，产出可照做的方案",
        "bullets": [
            "他在问什么 · 已知事实 · 评论区共识",
            "吵起来的点 · 坑 · 成本 · 怎么做",
            "一键存入草稿，事实与观点自动拆分",
        ],
        "narration": "贴一条 X 链接，读出正文和评论，给出方案，一键存成草稿。",
    },
    {
        "title": "加工选题",
        "subtitle": "候选池 · 话题聚合 · 需求线索",
        "bullets": [
            "六维评分：相关性、价值、新颖性、可信度…",
            "同一事件多来源归并，避免重复发帖",
            "从社区求助里识别真实开发需求",
        ],
        "narration": "候选池六维评分，话题聚合防重复，需求线索找真实开发需求。",
    },
    {
        "title": "内容栏目",
        "subtitle": "三个固定栏目，三套写法",
        "bullets": [
            "GitHub 工具：钩子 → 能力 → 仓库地址",
            "AI 政策：结论先行 → 变化 → 影响 → 纠偏",
            "AI 资源：能拿什么 → 怎么拿 → 时效",
        ],
        "narration": "三个栏目：GitHub 工具、AI 政策、AI 资源，各有专用写法。",
    },
    {
        "title": "传播型 / 讨论型",
        "subtitle": "同一个素材，两种互动目标",
        "bullets": [
            "传播型：最硬数字或反常识结论开场",
            "讨论型：可被反驳的判断 + 二选一提问",
            "目标写进审核备注，草稿可追溯",
        ],
        "narration": "传播型拉转发，讨论型拉回复，同一个素材两种开头和结尾。",
    },
    {
        "title": "写作弹药库",
        "subtitle": "观点素材 · 经验库 · 文风库",
        "bullets": [
            "一句观察扩写成短评，至少一条带反问",
            "经验库只放你自己的实测，不编造",
            "文风库提炼别人的口吻，不照搬事实",
        ],
        "narration": "一句观察变短评，经验库放你的实测，文风库只学语气不抄事实。",
    },
    {
        "title": "草稿审核 · 发布日历",
        "subtitle": "{{TAKE}} 观点占位符是硬门槛",
        "bullets": [
            "没写观点不能通过审核",
            "中文按 2 权重，超过 280 自动提示",
            "定时发布 · 每日上限 · 失败重试",
        ],
        "narration": "观点占位符必须填掉，中文两倍权重算字数，排期后自动发布。",
    },
    {
        "title": "一周选题 · 开始使用",
        "subtitle": "40% 实测 · 25% 工具 · 20% 政策 · 15% 资源",
        "bullets": [
            "一键排 6 条，周日留空复盘",
            "AI 出框架 · 人给观点 · 稳定输出",
            "想要同款？评论区聊聊你的流程",
        ],
        "narration": "固定配比排一周选题，周日复盘。AI 出框架，人给观点，评论区聊聊。",
    },
]

TOTAL = len(SCENES)


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(
        FONT_PATH,
        size,
        index=FONT_INDEX_BOLD if bold else FONT_INDEX_REG,
    )


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    buf = ""
    for ch in text:
        if ord(ch) < 128 and (ch.isalnum() or ch in "._-+/"):
            buf += ch
        else:
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(ch)
    if buf:
        tokens.append(buf)
    return tokens


def wrap_text(draw: ImageDraw.ImageDraw, text: str, fnt, max_width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for token in tokenize(text):
        trial = current + token
        if current and draw.textlength(trial, font=fnt) > max_width:
            lines.append(current.rstrip())
            current = token.lstrip() if token == " " else token
        else:
            current = trial
    if current.strip():
        lines.append(current.rstrip())
    return lines or [""]


def render_slide(scene: dict, index: int) -> Path:
    img = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    d = ImageDraw.Draw(img, "RGBA")

    # Deep navy vertical gradient.
    for y in range(H):
        t = y / H
        r = int(11 + 8 * t)
        g = int(16 + 12 * t)
        b = int(32 + 18 * t)
        d.line([(0, y), (W, y)], fill=(r, g, b, 255))

    # Soft colored glows.
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow, "RGBA")
    gd.ellipse((1220, -320, 2080, 540), fill=(124, 92, 255, 46))
    gd.ellipse((-320, 620, 620, 1560), fill=(54, 207, 201, 34))
    gd.ellipse((700, 820, 1700, 1700), fill=(255, 176, 32, 16))
    img = Image.alpha_composite(img, glow)
    d = ImageDraw.Draw(img, "RGBA")

    # Subtle grid.
    for x in range(0, W, 120):
        d.line([(x, 0), (x, H)], fill=(255, 255, 255, 8), width=1)
    for y in range(0, H, 120):
        d.line([(0, y), (W, y)], fill=(255, 255, 255, 8), width=1)

    # Header.
    d.text((120, 176), "X CONTENT STUDIO", font=font(28, True), fill=ACCENT)
    d.rounded_rectangle((120, 252, 132, 432), radius=6, fill=ACCENT)
    d.text(
        (W - 120, 176),
        f"{index + 1:02d} / {TOTAL:02d}",
        font=font(30),
        fill=MUTED,
        anchor="ra",
    )
    d.text(
        (W - 300, 300),
        f"{index + 1:02d}",
        font=font(260, True),
        fill=(124, 92, 255, 32),
        anchor="ra",
    )

    # Title.
    y = 248
    for line in wrap_text(d, scene["title"], font(82, True), 1420):
        d.text((165, y), line, font=font(82, True), fill=TEXT)
        y += 100

    # Subtitle.
    y += 8
    for line in wrap_text(d, scene["subtitle"], font(40), 1420):
        d.text((165, y), line, font=font(40), fill=ACCENT)
        y += 56

    # Bullets.
    y += 38
    for bullet in scene["bullets"]:
        lines = wrap_text(d, bullet, font(36), 1490)
        d.ellipse((170, y + 15, 182, y + 27), fill=AMBER)
        for line in lines:
            d.text((205, y), line, font=font(36), fill=(205, 214, 230, 255))
            y += 52
        y += 22

    # Footer.
    d.text((120, H - 70), "AI 出框架 · 人给观点", font=font(26), fill=DIM)
    d.text(
        (W - 120, H - 70),
        "X CONTENT STUDIO",
        font=font(24),
        fill=(88, 100, 122, 255),
        anchor="ra",
    )

    path = TMP / f"slide_{index + 1:02d}.png"
    img.convert("RGB").save(path, "PNG", optimize=True)
    return path


def run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"stdout: {proc.stdout.decode('utf-8', 'replace')[:800]}\n"
            f"stderr: {proc.stderr.decode('utf-8', 'replace')[:800]}"
        )


def probe_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=nw=1",
            str(path),
        ]
    )
    return float(out.decode().strip().split("=")[-1])


def main() -> None:
    narration_lines: list[str] = []
    segment_files: list[Path] = []

    for i, scene in enumerate(SCENES):
        slide = render_slide(scene, i)
        if i == 0:
            shutil.copy2(slide, OUT / "cover.png")

        narration_lines.append(f"[{i + 1:02d}] {scene['narration']}")
        text_file = TMP / f"narration_{i + 1:02d}.txt"
        text_file.write_text(scene["narration"], encoding="utf-8")

        aiff = TMP / f"voice_{i + 1:02d}.aiff"
        wav = TMP / f"voice_{i + 1:02d}.wav"
        run(["say", "-v", "Tingting", "-r", "180", "-o", str(aiff), scene["narration"]])
        run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", str(aiff), "-ar", "44100", "-ac", "2", str(wav),
            ]
        )

        voice_dur = probe_duration(wav)
        slide_dur = voice_dur + 0.9
        seg = TMP / f"segment_{i + 1:02d}.mp4"

        audio_filter = (
            "[1:a]adelay=300|300,apad=pad_dur=0.6,"
            "volume=1.55,highpass=f=80[a]"
        )
        progress = (
            f"drawbox=x=0:y=1074:w='iw*t/{slide_dur:.3f}'"
            ":h=6:color=0x36CFC9:t=fill"
        )
        vf = progress
        if i == 0:
            vf = "fade=t=in:st=0:d=0.45," + vf
        if i == TOTAL - 1:
            vf += f",fade=t=out:st={slide_dur - 0.45:.3f}:d=0.45"

        run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-loop", "1", "-framerate", str(FPS),
                "-t", f"{slide_dur:.3f}", "-i", str(slide),
                "-i", str(wav),
                "-filter_complex", audio_filter,
                "-map", "0:v:0", "-map", "[a]",
                "-vf", vf,
                "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                "-pix_fmt", "yuv420p", "-r", str(FPS),
                "-c:a", "aac", "-b:a", "192k",
                "-t", f"{slide_dur:.3f}",
                str(seg),
            ]
        )
        segment_files.append(seg)
        print(f"scene {i + 1:02d}/{TOTAL:02d}: voice={voice_dur:.2f}s slide={slide_dur:.2f}s")

    list_file = TMP / "concat.txt"
    list_file.write_text(
        "".join(f"file '{p}'\n" for p in segment_files),
        encoding="utf-8",
    )
    final = OUT / "X_Content_Studio_介绍视频_16x9.mp4"
    run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(list_file),
            "-c", "copy", "-movflags", "+faststart", str(final),
        ]
    )

    (OUT / "旁白文案.txt").write_text(
        "X Content Studio · 16:9 介绍视频旁白\n\n" + "\n".join(narration_lines),
        encoding="utf-8",
    )
    print(f"DONE: {final}")
    print(f"duration={probe_duration(final):.2f}s")


if __name__ == "__main__":
    main()
