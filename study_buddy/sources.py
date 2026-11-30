from __future__ import annotations

import html
import json
import logging
import math
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import imageio_ffmpeg

from .config import CACHE_DIR

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS = {".mp4", ".mkv", ".mov", ".avi", ".flv", ".wmv", ".m4v", ".webm", ".ts"}
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | {".m4a", ".mp3", ".wav", ".opus", ".aac", ".flac"}


class SourceError(Exception):
    pass


@dataclass
class PreparedSource:
    title: str
    media_path: Path | None
    transcript: str = ""
    transcript_origin: str = ""
    # 降级提示（例如字幕拿到了、视频没下到，于是跳过课件画面），由调用方决定怎么告知用户。
    warning: str = ""


def validate_local_video(path_value: str) -> Path:
    path = Path(path_value).expanduser()
    if not path.is_file():
        raise SourceError("本地文件不存在，请重新选择。")
    if path.suffix.lower() not in VIDEO_EXTENSIONS:
        raise SourceError("暂不支持该文件格式，请选择常见视频文件。")
    return path


def validate_bilibili_url(url: str) -> str:
    url = url.strip()
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not (
        host == "b23.tv" or host == "bilibili.com" or host.endswith(".bilibili.com")
    ):
        raise SourceError("请输入有效的 B站视频链接。")
    return url


def format_timestamp(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _clean_subtitle_line(value: str) -> str:
    value = re.sub(r"<[^>]+>", "", value)
    return html.unescape(value).replace("\xa0", " ").strip()


def parse_subtitle(content: bytes, format_name: str) -> str:
    text = content.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return ""
    if format_name == "json" or text.startswith("{"):
        return _parse_json_subtitle(text)
    if format_name == "ttml" or text.startswith("<?xml"):
        return _parse_ttml(text)
    return _parse_srt_vtt(text)


def _parse_json_subtitle(text: str) -> str:
    data = json.loads(text)
    if isinstance(data, dict) and isinstance(data.get("body"), list):
        return "\n".join(
            f"[{format_timestamp(float(item.get('from', 0)))}] {_clean_subtitle_line(str(item.get('content', '')))}"
            for item in data["body"]
            if item.get("content")
        )
    events = data.get("events", []) if isinstance(data, dict) else []
    lines: list[str] = []
    for event in events:
        parts = event.get("segs") or []
        value = _clean_subtitle_line("".join(str(part.get("utf8", "")) for part in parts))
        if value:
            lines.append(f"[{format_timestamp(float(event.get('tStartMs', 0)) / 1000)}] {value}")
    return "\n".join(lines)


def _parse_ttml(text: str) -> str:
    root = ET.fromstring(text)
    lines: list[str] = []
    for node in root.iter():
        if not node.tag.lower().endswith("p"):
            continue
        value = _clean_subtitle_line("".join(node.itertext()))
        begin = node.attrib.get("begin", "0")
        match = re.match(r"(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)", begin)
        seconds = 0.0
        if match:
            seconds = (int(match.group(1) or 0) * 3600) + int(match.group(2)) * 60 + float(match.group(3))
        if value:
            lines.append(f"[{format_timestamp(seconds)}] {value}")
    return "\n".join(lines)


def _parse_srt_vtt(text: str) -> str:
    lines: list[str] = []
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n"))
    for block in blocks:
        rows = block.strip().splitlines()
        if not rows or rows[0].strip() == "WEBVTT":
            continue
        timestamp_row = next((i for i, row in enumerate(rows) if "-->" in row), None)
        if timestamp_row is None:
            continue
        match = re.search(r"(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?", rows[timestamp_row])
        seconds = 0.0
        if match:
            seconds = (int(match.group(1) or 0) * 3600) + int(match.group(2)) * 60 + int(match.group(3))
        value = _clean_subtitle_line(" ".join(rows[timestamp_row + 1 :]))
        if value and (not lines or not lines[-1].endswith(value)):
            lines.append(f"[{format_timestamp(seconds)}] {value}")
    return "\n".join(lines)


def ffmpeg_executable() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


def extract_audio(media_path: Path, output_path: Path) -> Path:
    command = [
        ffmpeg_executable(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(media_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(output_path),
    ]
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs)
    if result.returncode != 0 or not output_path.exists():
        detail = (result.stderr or "无法读取音频").strip().splitlines()[-1]
        raise SourceError(f"音频提取失败：{detail}")
    return output_path


def _probe_duration(media_path: Path) -> float:
    """读取媒体总时长（秒）。imageio-ffmpeg 不带 ffprobe，从 ffmpeg 的 stderr 解析。"""
    command = [ffmpeg_executable(), "-hide_banner", "-i", str(media_path)]
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    result = subprocess.run(
        command, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr or "")
    if not match:
        return 0.0
    return int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))


def extract_keyframes(
    video_path: Path, output_dir: Path, interval_seconds: int, max_frames: int
) -> list[Path]:
    """按固定间隔从视频中截取关键帧，用于视觉模型读取课件画面。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    interval = max(5, int(interval_seconds))
    cap = max(1, int(max_frames))
    duration = _probe_duration(video_path)
    if duration > 0 and cap > 1:
        # 固定间隔配帧数上限，会让长视频只截到前 cap×interval 秒，后半节课没有画面。
        # 按实际时长反算间隔，保证整段视频都被覆盖到。
        interval = max(interval, math.ceil(duration / cap))
    pattern = output_dir / "frame_%03d.jpg"
    command = [
        ffmpeg_executable(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(video_path),
        "-vf",
        f"fps=1/{interval},scale='min(1280,iw)':-2",
        "-frames:v",
        str(cap),
        "-q:v",
        "3",
        str(pattern),
    ]
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs)
    frames = sorted(output_dir.glob("frame_*.jpg"))
    if result.returncode != 0 and not frames:
        detail = (result.stderr or "无法截取画面").strip().splitlines()[-1]
        raise SourceError(f"画面截取失败：{detail}")
    return [frame for frame in frames if frame.stat().st_size > 0][:cap]


def _error_detail(exc: Exception, limit: int = 200) -> str:
    """取异常里最能说明问题的一行，供界面直接展示。

    yt-dlp 的 DownloadError 常是多行（ERROR: xxx 后面跟一堆堆栈与提示），
    整段塞进界面既看不懂也盖住了真正的原因，这里只留关键那一行。
    """
    text = str(exc).strip() or exc.__class__.__name__
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines:
        if line.upper().startswith("ERROR:"):
            stripped = line[6:].strip()
            if stripped:
                return stripped[:limit]
    return (lines[0] if lines else exc.__class__.__name__)[:limit]


def _friendly_ytdlp_hint(exc: Exception) -> str | None:
    """把 yt-dlp 的英文报错翻译成用户能动手解决的话。

    默认的 "Requested format is not available" 会把「链接无效」误导成「画质选不到」，
    用户会一直以为是清晰度的问题。
    """
    message = str(exc)
    lowered = message.lower()
    if "keyerror('bvid')" in lowered or "extractor error" in lowered:
        return (
            "视频解析失败：这个 BV 号取不到内容。多半是链接复制不完整，"
            "或视频已被删除 / 设为私密，请回浏览器地址栏重新复制完整链接。"
        )
    if "62002" in message or "private" in lowered or "不可见" in message:
        return "视频已设为私密或已被删除，无法访问。"
    if "-404" in message or "啥都木有" in message:
        return "视频不存在，请检查 BV 号是否完整。"
    if "requested format is not available" in lowered:
        return "该视频没有可下载的音轨或视频流（可能是付费、会员专享或地区限制）。"
    if "premium" in lowered or "大会员" in message or "需要登录" in message:
        return "该视频需要大会员或登录后才能获取。"
    return None


class BilibiliClient:
    def _options(self) -> dict[str, Any]:
        return {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": False,
            "socket_timeout": 30,
            "retries": 2,
            # B 站音视频是分离的 DASH 流，合并时必须有 ffmpeg；
            # imageio-ffmpeg 的二进制不在 PATH 里，必须显式指定，否则合并会失败。
            "ffmpeg_location": ffmpeg_executable(),
            # B 站会按 UA 判断是否放行，yt-dlp 默认 UA 带 "yt-dlp" 字样容易被拦。
            "http_headers": {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Referer": "https://www.bilibili.com/",
            },
        }

    @staticmethod
    def _select(info: dict[str, Any], entry_index: int) -> dict[str, Any]:
        entries = [entry for entry in info.get("entries", []) if entry]
        if entries:
            if entry_index >= len(entries):
                raise SourceError("选择的分P不存在，请重新读取视频信息。")
            return entries[entry_index]
        if entry_index:
            raise SourceError("该链接没有多个分P，请将分P序号设为 0。")
        return info

    @staticmethod
    def _entry_url(info: dict[str, Any], fallback: str) -> str:
        return info.get("webpage_url") or info.get("original_url") or fallback

    def info(self, url: str) -> dict[str, Any]:
        import yt_dlp

        url = validate_bilibili_url(url)
        try:
            with yt_dlp.YoutubeDL(self._options()) as ydl:
                extracted = ydl.extract_info(url, download=False)
        except Exception as exc:
            hint = _friendly_ytdlp_hint(exc)
            raise SourceError(hint or f"无法读取 B站视频：{exc}") from exc
        entries = [entry for entry in extracted.get("entries", []) if entry]
        if not entries:
            entries = [extracted]
        return {
            "title": extracted.get("title") or entries[0].get("title") or "B站课程",
            "entries": [
                {
                    "index": index,
                    "title": entry.get("title") or f"分P {index + 1}",
                    "duration": entry.get("duration"),
                    "url": self._entry_url(entry, url),
                }
                for index, entry in enumerate(entries[:200])
            ],
        }

    def prepare(self, url: str, entry_index: int, job_id: str, want_video: bool = False) -> PreparedSource:
        import yt_dlp

        url = validate_bilibili_url(url)
        work_dir = CACHE_DIR / job_id
        work_dir.mkdir(parents=True, exist_ok=True)
        options = self._options()
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                extracted = ydl.extract_info(url, download=False)
                is_playlist = bool([entry for entry in extracted.get("entries", []) if entry])
                selected = self._select(extracted, entry_index)
                selected_url = self._entry_url(selected, url)
                if "formats" not in selected and selected_url != url:
                    selected = ydl.extract_info(selected_url, download=False)
                title = selected.get("title") or extracted.get("title") or "B站课程"
                subtitle = self._read_available_subtitle(ydl, selected)
                if subtitle and not want_video:
                    return PreparedSource(title=title, media_path=None, transcript=subtitle, transcript_origin="subtitle")
        except SourceError:
            raise
        except Exception as exc:
            hint = _friendly_ytdlp_hint(exc)
            raise SourceError(hint or f"读取 B站视频失败：{exc}") from exc
        warning = ""
        try:
            media_path = self._download(work_dir, url, selected_url, is_playlist, entry_index, want_video)
        except Exception as exc:
            detail = _error_detail(exc)
            hint = _friendly_ytdlp_hint(exc)
            if subtitle:
                # 字幕已经拿到，下载视频只是为了截课件画面。截帧是补充材料，
                # 不该让几分钟的转写和整份笔记跟着一起失败。
                logger.warning("视频下载失败，跳过课件画面：%s", detail)
                return PreparedSource(
                    title=title,
                    media_path=None,
                    transcript=subtitle,
                    transcript_origin="subtitle",
                    warning="视频下载失败，本次跳过课件画面识别。",
                )
            if want_video:
                # 视频流不可用（清晰度受限、合并失败等）时退回纯音频：
                # 转写只需要声音，画面识别失败本来就不该让整单失败。
                logger.warning("视频下载失败，退回纯音频：%s", detail)
                try:
                    media_path = self._download(
                        work_dir, url, selected_url, is_playlist, entry_index, want_video=False
                    )
                except Exception as audio_exc:
                    audio_detail = _error_detail(audio_exc)
                    audio_hint = _friendly_ytdlp_hint(audio_exc)
                    if audio_hint:
                        raise SourceError(f"{audio_hint}（下载细节：{audio_detail}）") from audio_exc
                    raise SourceError(f"音频下载失败：{audio_detail}") from audio_exc
                warning = "视频流下载失败，已退回纯音频转写，本次跳过课件画面识别。"
            else:
                if hint:
                    raise SourceError(f"{hint}（下载细节：{detail}）") from exc
                raise SourceError(f"音频下载失败：{detail}") from exc
        if subtitle:
            # 有字幕时以字幕为转写内容，同时保留下载的视频用于截取画面。
            return PreparedSource(
                title=title,
                media_path=media_path,
                transcript=subtitle,
                transcript_origin="subtitle",
                warning=warning,
            )
        return PreparedSource(title=title, media_path=media_path, warning=warning)

    @staticmethod
    def _format_attempts(want_video: bool) -> list[str]:
        """下载的格式优先级：先按低带宽拿，失败再换更宽松的格式兜底。"""
        if want_video:
            return [
                # B 站只提供「纯视频流 + 纯音频流」，没有合体的 progressive 格式。
                # 而 yt-dlp 的 worst 语义是「同时含音视频的最差格式」，在这些站上匹配为空，
                # 会报 Requested format is not available。所以这里必须用 worstvideo+worstaudio，
                # 末尾的 worst 只作为其它站点（确有合体格式）的兜底。
                "worstvideo[height<=480]+worstaudio/worstvideo[height<=480]+bestaudio/"
                "worstvideo+worstaudio/worstvideo+bestaudio/worst[height<=480]/worst",
                # 兜底：不限制清晰度，只求拿得到一条能截帧的流。
                "worstvideo*+worstaudio/worst",
            ]
        return [
            # bestaudio 是纯音频流；部分站点只给合体格式，用 best 兜底。
            "bestaudio/best",
            "bestaudio*/best/worst",
        ]

    def _download(
        self,
        work_dir: Path,
        url: str,
        selected_url: str,
        is_playlist: bool,
        entry_index: int,
        want_video: bool,
    ) -> Path:
        """按格式优先级下载，返回真正落盘且非空的媒体文件。"""
        import yt_dlp

        download_url = url if is_playlist else selected_url
        wanted = VIDEO_EXTENSIONS if want_video else MEDIA_EXTENSIONS
        last_error: Exception | None = None
        for format_spec in self._format_attempts(want_video):
            options = self._options()
            options.update(
                {
                    "noplaylist": not is_playlist,
                    "format": format_spec,
                    "outtmpl": str(work_dir / ("video.%(ext)s" if want_video else "audio.%(ext)s")),
                    "overwrites": True,
                }
            )
            if want_video:
                options["merge_output_format"] = "mp4"
            if is_playlist:
                options["playlist_items"] = str(entry_index + 1)
            try:
                with yt_dlp.YoutubeDL(options) as ydl:
                    ydl.download([download_url])
            except Exception as exc:  # 换下一个格式再试，失败原因留给最后一次抛出
                last_error = exc
                logger.info("下载失败（format=%s）：%s", format_spec, _error_detail(exc))
                continue
            media_files = [
                path for path in work_dir.iterdir() if path.suffix.lower() in wanted and path.stat().st_size > 0
            ]
            if media_files:
                return max(media_files, key=lambda p: p.stat().st_mtime)
            last_error = SourceError("下载已完成但没有找到可处理的文件。")
        raise last_error or SourceError("下载失败。")

    def _read_available_subtitle(self, ydl: Any, info: dict[str, Any]) -> str:
        groups = [info.get("subtitles") or {}, info.get("automatic_captions") or {}]
        for group in groups:
            if not group:
                continue
            languages = sorted(
                group,
                key=lambda name: (0 if name.lower().startswith(("zh", "cmn")) else 1, name),
            )
            for language in languages:
                formats = sorted(
                    group[language],
                    key=lambda item: (0 if item.get("ext") in {"json", "srt", "vtt"} else 1, item.get("ext", "")),
                )
                for subtitle_format in formats:
                    subtitle_url = subtitle_format.get("url")
                    if not subtitle_url:
                        continue
                    try:
                        response = ydl.urlopen(subtitle_url)
                        content = response.read()
                        parsed = parse_subtitle(content, subtitle_format.get("ext", ""))
                        if len(parsed.strip()) > 20:
                            return parsed
                    except Exception:
                        continue
        return ""
