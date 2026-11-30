import json

import pytest

from study_buddy.sources import SourceError, parse_subtitle, validate_bilibili_url


def test_parse_bilibili_json_subtitle():
    content = json.dumps(
        {"body": [{"from": 1.2, "content": "第一章"}, {"from": 65, "content": "第二节"}]},
        ensure_ascii=False,
    ).encode()
    assert parse_subtitle(content, "json") == "[00:00:01] 第一章\n[00:01:05] 第二节"


def test_parse_srt_removes_tags_and_numbers():
    content = b"1\n00:00:01,000 --> 00:00:02,000\n<b>Hello</b>\n\n2\n00:00:03,000 --> 00:00:04,000\nWorld\n"
    assert parse_subtitle(content, "srt") == "[00:00:01] Hello\n[00:00:03] World"


def test_json3_subtitle():
    data = {"events": [{"tStartMs": 2500, "segs": [{"utf8": "中文"}, {"utf8": "课程"}]}]}
    assert parse_subtitle(json.dumps(data).encode(), "json3") == "[00:00:02] 中文课程"


@pytest.mark.parametrize("url", ["https://www.bilibili.com/video/BV1xx", "https://b23.tv/abc"])
def test_valid_bilibili_urls(url):
    assert validate_bilibili_url(url) == url


@pytest.mark.parametrize("url", ["https://example.com/video", "not-a-url", "file:///C:/a.mp4"])
def test_reject_non_bilibili_urls(url):
    with pytest.raises(SourceError):
        validate_bilibili_url(url)


class _FakeYDL:
    """替身：只提供 prepare 解析阶段用到的那几个方法，避免测试真的联网。"""

    def __init__(self, options=None):
        self.options = options or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def extract_info(self, url, download=False):
        return {"title": "测试课程", "formats": [], "webpage_url": url}

    def urlopen(self, url):  # pragma: no cover - 走不到字幕分支
        raise AssertionError("测试不应真的请求字幕")


def _patch_prepare(monkeypatch, tmp_path, subtitle=""):
    import study_buddy.sources as sources

    monkeypatch.setattr(sources, "CACHE_DIR", tmp_path)
    monkeypatch.setitem(__import__("sys").modules, "yt_dlp", type("M", (), {"YoutubeDL": _FakeYDL}))
    monkeypatch.setattr(
        sources.BilibiliClient, "_read_available_subtitle", lambda self, ydl, info: subtitle
    )


def test_error_detail_keeps_key_line_only():
    from study_buddy.sources import _error_detail

    exc = Exception("ERROR: [bilibili] BV1xx: Unable to download webpage\n  堆栈第一行\n  堆栈第二行")
    assert _error_detail(exc) == "[bilibili] BV1xx: Unable to download webpage"


def test_download_failure_message_does_not_blame_subtitles(monkeypatch, tmp_path):
    from study_buddy.sources import BilibiliClient, SourceError

    _patch_prepare(monkeypatch, tmp_path, subtitle="")

    def boom(self, *args, **kwargs):
        raise Exception("ERROR: unable to download video data: HTTP Error 403")

    monkeypatch.setattr(BilibiliClient, "_download", boom)
    with pytest.raises(SourceError) as excinfo:
        BilibiliClient().prepare("https://www.bilibili.com/video/BV1xx", 0, "job1")
    message = str(excinfo.value)
    assert "音频下载失败" in message
    assert "403" in message
    assert "字幕" not in message


def test_video_download_failure_still_delivers_subtitle(monkeypatch, tmp_path):
    from study_buddy.sources import BilibiliClient

    _patch_prepare(monkeypatch, tmp_path, subtitle="[00:00:01] 第一章")

    def boom(self, *args, **kwargs):
        raise Exception("ERROR: unable to download video data: HTTP Error 403")

    monkeypatch.setattr(BilibiliClient, "_download", boom)
    prepared = BilibiliClient().prepare("https://www.bilibili.com/video/BV1xx", 0, "job1", want_video=True)
    assert prepared.transcript == "[00:00:01] 第一章"
    assert prepared.media_path is None
    assert "跳过课件画面" in prepared.warning


def test_extract_keyframes_from_generated_video(tmp_path):
    import subprocess

    from study_buddy.sources import extract_keyframes, ffmpeg_executable

    video = tmp_path / "sample.mp4"
    subprocess.run(
        [
            ffmpeg_executable(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=6:size=320x240:rate=10",
            str(video),
        ],
        check=True,
        capture_output=True,
    )
    frames = extract_keyframes(video, tmp_path / "frames", interval_seconds=2, max_frames=3)
    assert 1 <= len(frames) <= 3
    assert all(frame.suffix == ".jpg" and frame.stat().st_size > 0 for frame in frames)
