"""课程归组规则：把「一次任务」归到「一门课」下。

课件的可靠信号是结构，不是标题语义：
- B 站：同一个 BV 的不同分P 必然属于同一门课；单个 BV 且没有分P 的视频
  多半是独立视频（A股复盘、心理科普之类），放进「杂项」。
- 本地：父目录就是课程名（课程文件夹里通常有多个视频），
  单独一个文件放在下载目录时不具备课程特征，同样进「杂项」。
"""

from __future__ import annotations

import re
from pathlib import Path

VIDEO_SUFFIXES = {".mp4", ".mkv", ".avi", ".mov", ".flv", ".wmv", ".m4v", ".webm", ".ts"}

# 1-5 / p11 3-4 / 3.4 之类；允许中文间隔号
SEQUENCE_RE = re.compile(r"(?:^|[\s_\-])p?(\d{1,3})\s*[-–—．.]\s*(\d{1,3})")
PREFIX_SEQUENCE_RE = re.compile(r"^\s*p?(\d{1,3})(?:\s|$)")
# 只有章号、没有小节号，用连字符接标题：``2-文件专题``、``1-时间复杂度``。
# 必须排除 ``1-2 线性表``（连字符后面是数字，那是真正的小节号）。
CHAPTER_DASH_RE = re.compile(r"^\s*(\d{1,3})\s*[-–—](?!\d)")
# B 站分P 的章导论：``… p01 1 计算机系统概述``、``… p23 6 总线``。
# p 号后面跟一个孤立章号，再接空格或结尾——``p11 3-5`` 因为有连字符不会被它抢。
P_CHAPTER_RE = re.compile(r"\bp(\d{1,3})\s+(\d{1,3})(?=\s|$)")
# 中文讲次：第 10 讲 / 第三章
CHAPTER_RE = re.compile(r"第\s*(\d{1,3})\s*[讲章课节]")
# 目录名带这些词，基本可以认定是课程资料目录
COURSE_DIR_RE = re.compile(r"(课|讲|教程|全集)")
BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
P_SUFFIX_RE = re.compile(r"\s+p\d{1,3}\b.*$", re.IGNORECASE)


def parse_sequence(title: str) -> str:
    """从标题里取章节号，如 ``3-4``；取不到返回空串。

    排序用数字元组比较，不能用字符串比较，否则 ``1-10`` 会排在 ``1-2`` 前面。
    """
    text = title or ""
    match = SEQUENCE_RE.search(text)
    if match:
        return f"{int(match.group(1))}-{int(match.group(2))}"
    match = P_CHAPTER_RE.search(text)
    if match:
        # group(2) 才是章号，group(1) 是分P 序号
        return f"{int(match.group(2))}-0"
    match = PREFIX_SEQUENCE_RE.match(text)
    if match:
        return f"{int(match.group(1))}-0"
    match = CHAPTER_DASH_RE.match(text)
    if match:
        return f"{int(match.group(1))}-0"
    match = CHAPTER_RE.search(text)
    if match:
        return f"{int(match.group(1))}-0"
    return ""


def sequence_sort_key(sequence: str) -> tuple[int, int, str]:
    """章节号排序键：无编号的排最后，同号时按原字符串兜底。"""
    if not sequence:
        return (9999, 9999, "")
    major, _, minor = sequence.partition("-")
    try:
        return (int(major), int(minor or 0), sequence)
    except ValueError:
        return (9998, 9998, sequence)


# 标题开头的集号：``001 3.1.1_内存的基础知识`` 里的 001。
# 必须要求数字后面跟空白，否则 ``3.1.1`` 开头的标题会把 3 当成集号。
LESSON_RE = re.compile(r"^\s*(\d{1,3})[ \t]")


def lesson_sort_key(title: str) -> int:
    """同一章节内的次级排序键：标题开头的集号（001、002…）。

    一节常被切成多个分集，它们的章-节号完全相同。只按章-节排，
    顺序就退化成创建时间——后补生成的 001、002 会被排到 011 后面。
    没有集号的（如 B 站分P「p11 3-4 cache」）排在有集号的之后。

    只返回数字：如果把标题一起放进键里，字符串比较会先分出胜负，
    后面按分集标记（上/下、(1)/(2)）排的规则就再也轮不上了。
    """
    match = LESSON_RE.match(title or "")
    return int(match.group(1)) if match else 10**6


# 分集标记：(上) / (下) / (1) / (2)
PART_RE = re.compile(r"[（(]\s*([上下]|\d{1,2})\s*[)）]")


def title_part_key(title: str) -> tuple[int, int]:
    """同章-节-集号之下的再下一级：正本 → 上集 → 下集 → (1)、(2)。

    这批笔记往往是同一批导入的，``created_at`` 精确到秒完全一样，
    排序会退化成数据库返回的物理行序，看着对只是碰巧。

    权重要让「无标记」排在所有标记之前：只有 ``介质访问控制`` 和
    ``介质访问控制(下)`` 两条时，正本必须在前，不能因为 (下) 有数字就先上。
    """
    text = title or ""
    copy_rank = 1 if "副本" in text else 0
    match = PART_RE.search(text)
    if not match:
        return (0, copy_rank)
    part = match.group(1)
    if part == "上":
        index = 1
    elif part == "下":
        index = 2
    else:
        # 编号分集排在上下集之后，避免 (1) 和 (上) 抢同一个位置
        index = 10 + int(part)
    return (index, copy_rank)


def clean_course_name(title: str) -> str:
    """从分P 标题里还原课程名：去掉 ``p10 3-4 cache`` 这类尾部。"""
    name = P_SUFFIX_RE.sub("", (title or "").strip())
    return name.strip() or (title or "").strip()


def bilibili_bvid(url: str) -> str:
    match = BV_RE.search(url or "")
    return match.group(1) if match else ""


def local_video_count(folder: Path) -> int:
    try:
        return sum(
            1
            for path in folder.iterdir()
            if path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES
        )
    except OSError:
        return 0


def auto_group(
    source_type: str, source_ref: str, title: str, entry_index: int
) -> tuple[str, str, str]:
    """推断归属，返回 ``(kind, source_key, name)``。

    kind 为 ``course`` 或 ``misc``；source_key 用于把后续同类任务归到同一门课。
    """
    if source_type == "local":
        path = Path(source_ref)
        folder = path.parent
        name = folder.name or ""
        # 目录里已经放不下两个视频时（例如文件被移走），退回目录名特征：
        # 「操作系统精讲课」显然是课程，「A股复盘」不是。
        if local_video_count(folder) >= 2 or COURSE_DIR_RE.search(name):
            return ("course", f"dir:{folder}", name or "未命名课程")
        return ("misc", "", "")

    bv = bilibili_bvid(source_ref)
    has_part = "p=" in (source_ref or "") or int(entry_index or 0) > 0
    if bv and has_part:
        return ("course", f"bv:{bv}", clean_course_name(title))
    return ("misc", "", "")
