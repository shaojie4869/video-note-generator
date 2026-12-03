from __future__ import annotations

import asyncio
import json
import logging
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

from .config import CACHE_DIR, SettingsManager
from .db import Database
from .errors import JobCancelled, ProviderError
from .hardware import HardwareProfile
from .hardware import profile as hardware_profile
from .schemas import JobCreate
from .sources import (
    BilibiliClient,
    PreparedSource,
    SourceError,
    extract_audio,
    extract_keyframes,
    validate_bilibili_url,
    validate_local_video,
)
from .summarizer import OpenAICompatibleProvider, SummaryService
from .transcription import Transcriber, TranscriptionError

# 任务创建时还没有解析出真实标题，B 站任务先用这个占位。
BILIBILI_PLACEHOLDER_TITLE = "B站课程"

logger = logging.getLogger(__name__)


@dataclass
class _Media:
    """一个任务进入「转写」阶段所需的全部素材。

    字幕、下载好的视频、抽出的音轨三者可能只有一部分存在：
    有字幕就不用转写，不需要画面就不用下载视频。
    """

    transcript: str = ""
    video_path: Path | None = None
    audio_path: Path | None = None


class JobManager:
    def __init__(
        self,
        database: Database,
        settings: SettingsManager,
        summary: SummaryService,
        bilibili: BilibiliClient | None = None,
        transcriber: Transcriber | None = None,
        hardware: HardwareProfile | None = None,
    ) -> None:
        self.db = database
        self.settings = settings
        self.summary = summary
        self.bilibili = bilibili or BilibiliClient()
        self.transcriber = transcriber or Transcriber()
        self._tasks: dict[str, asyncio.Task] = {}
        self._cancelled: dict[str, threading.Event] = {}
        # 「查重 + 建任务」必须是原子的：两个请求同时进来会都查到「没有活动任务」，
        # 然后各建一份，重复下载、重复转写、重复烧 API 额度。
        self._create_lock = asyncio.Lock()
        # 批量生成时用三组独立的闸门，而不是「最多跑 N 个任务」：
        # 各阶段瓶颈不同，串在一条流水线上限流才能真正既不空转、也不过载。
        self.hardware = hardware or hardware_profile()
        self._stage_slots: dict[str, asyncio.Semaphore] = {
            "prepare": asyncio.Semaphore(self.hardware.prepare_slots),
            "transcribe": asyncio.Semaphore(self.hardware.transcribe_slots),
            "summarize": asyncio.Semaphore(self.hardware.summarize_slots),
        }

    @staticmethod
    def cache_key(payload: JobCreate) -> str:
        if payload.source_type == "local":
            path = validate_local_video(payload.source_ref)
            stat = path.stat()
            return f"local:{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}"
        url = validate_bilibili_url(payload.source_ref)
        return f"bilibili:{url}:entry:{payload.entry_index}"

    async def create(self, payload: JobCreate) -> tuple[dict[str, Any], bool]:
        cache_key = await asyncio.to_thread(self.cache_key, payload)
        # 查重与建档串行化：批量和重复点击都走这里，只靠「先查再建」挡不住并发。
        async with self._create_lock:
            return await self._create_locked(payload, cache_key)

    async def _create_locked(
        self, payload: JobCreate, cache_key: str
    ) -> tuple[dict[str, Any], bool]:
        # 同一个视频只允许一个任务在跑：误点「开始生成」不该重复下载、重复转写。
        # 前端也会在选中项已有任务时禁用按钮，这里是最后一道闸。
        active = await asyncio.to_thread(self.db.find_active, cache_key)
        if active:
            if payload.force:
                raise ValueError("这个视频正在生成中，请等它完成，或先取消当前任务。")
            return active, True
        if not payload.force:
            existing = await asyncio.to_thread(self.db.find_completed, cache_key)
            if existing:
                return existing, True
        title = payload.title or (
            Path(payload.source_ref).stem if payload.source_type == "local" else "B站课程"
        )
        course_id = (payload.course_id or "").strip()
        if course_id:
            # 前端指定了课程就照办，但课程可能已被删除，退回自动归组。
            if not await asyncio.to_thread(self.db.get_course, course_id):
                course_id = ""
        if not course_id:
            course_id = await asyncio.to_thread(
                self.db.ensure_course_for_job,
                payload.source_type,
                payload.source_ref.strip(),
                title,
                payload.entry_index,
                getattr(payload, "author_id", "") or "",
            )
        job = await asyncio.to_thread(
            self.db.create_job,
            payload.source_type,
            payload.source_ref.strip(),
            title,
            cache_key,
            payload.entry_index,
            course_id,
        )
        if payload.force:
            reusable = await asyncio.to_thread(self.db.find_reusable_transcript, cache_key)
            if reusable:
                # 复用之前失败/取消任务已完成的转写，避免重复转写耗时。
                await asyncio.to_thread(
                    self.db.update_job, job["id"], transcript=reusable["transcript"]
                )
        self._start(job["id"], False)
        return self.db.get_job(job["id"]), False

    def _start(self, job_id: str, summary_only: bool) -> None:
        if job_id in self._tasks and not self._tasks[job_id].done():
            raise ValueError("该任务正在运行。")
        event = self._cancelled.setdefault(job_id, threading.Event())
        event.clear()
        coroutine = (
            self._run_summary_only(job_id, event)
            if summary_only
            else self._run_initial(job_id, event)
        )
        self._tasks[job_id] = asyncio.create_task(coroutine)

    async def confirm(self, job_id: str) -> dict[str, Any]:
        """兼容旧任务：早期版本遇到超长转写会停在「待确认」，现在只负责把它放行。

        新任务不再进入这个状态（见 _prepare_transcript），但库里已有的任务还要能继续。
        """
        job = self.db.get_job(job_id)
        if not job:
            raise KeyError("任务不存在。")
        if job["status"] != "waiting_confirmation" or not job["transcript"]:
            raise ValueError("该任务当前不需要确认。")
        previous = self._tasks.get(job_id)
        if previous and not previous.done():
            await previous
        job = self.db.get_job(job_id)
        if not job or job["status"] != "waiting_confirmation":
            raise ValueError("任务状态已变化，请刷新后重试。")
        self.db.update_job(job_id, status="queued", stage="已确认，等待总结", error="")
        self._start(job_id, True)
        return self.db.get_job(job_id)

    def cancel(self, job_id: str) -> dict[str, Any]:
        job = self.db.get_job(job_id)
        if not job:
            raise KeyError("任务不存在。")
        if job["status"] in {"completed", "failed", "cancelled"}:
            return job
        self._cancelled.setdefault(job_id, threading.Event()).set()
        if job["status"] == "waiting_confirmation":
            self.db.update_job(job_id, status="cancelled", stage="已取消")
        else:
            self.db.update_job(job_id, stage="正在取消")
        return self.db.get_job(job_id)

    def delete(self, job_id: str) -> bool:
        task = self._tasks.get(job_id)
        if task and not task.done():
            raise ValueError("任务运行中，请先取消。")
        return self.db.delete_job(job_id)

    @staticmethod
    def _check_cancelled(event: threading.Event) -> None:
        if event.is_set():
            raise JobCancelled()

    def _refresh_bilibili_title(self, job_id: str, job: dict[str, Any]) -> None:
        """把占位标题换成真实标题。

        重新生成会复制原任务标题，如果原任务停在「B站课程」，就会一代代传下去，
        历史列表攒多了完全没法区分，所以复用转写这条路必须自己解析一次。
        """
        try:
            info = self.bilibili.info(job["source_ref"])
        except (SourceError, OSError) as exc:
            logger.warning("读取视频标题失败：%s", exc)
            return
        entries = info.get("entries") or []
        index = int(job.get("entry_index") or 0)
        title = entries[index]["title"] if index < len(entries) else info.get("title")
        if title and title != job.get("title"):
            self.db.update_job(job_id, title=title)

    async def _run_initial(self, job_id: str, event: threading.Event) -> None:
        try:
            await self._pipeline(job_id, event)
        except JobCancelled:
            self.db.update_job(job_id, status="cancelled", stage="已取消", error="")
        except (SourceError, TranscriptionError, ProviderError, OSError) as exc:
            self.db.update_job(job_id, status="failed", stage="处理失败", error=str(exc))
        except Exception as exc:
            self.db.update_job(job_id, status="failed", stage="处理失败", error=f"未预期错误：{exc}")
        finally:
            self._tasks.pop(job_id, None)

    @asynccontextmanager
    async def _stage(
        self, name: str, job_id: str, event: threading.Event, waiting_stage: str
    ) -> AsyncIterator[None]:
        """占一个阶段名额；排不到队时把状态如实显示成「排队中」。

        不能用 `async with semaphore` 死等：用户取消一个还在排队的任务时，
        必须能立刻从等待里醒过来，否则会白占一个名额直到前面的任务跑完。
        """
        semaphore = self._stage_slots[name]
        waited = False
        while True:
            try:
                await asyncio.wait_for(semaphore.acquire(), timeout=0.5)
                break
            except asyncio.TimeoutError:
                if event.is_set():
                    raise JobCancelled()
                if not waited:
                    waited = True
                    self.db.update_job(job_id, status="queued", stage=waiting_stage)
        try:
            if waited:
                # 具体阶段文案由各阶段自己写，这里只把状态从「等待中」拉回来。
                self.db.update_job(job_id, status="running")
            yield
        finally:
            semaphore.release()

    async def _pipeline(self, job_id: str, event: threading.Event) -> None:
        """批量生成时多个任务并行，靠三组闸门控制各阶段的实际占用。"""
        job = self.db.get_job(job_id)
        if not job:
            return
        frames_enabled = bool(self.settings.get().get("frames_enabled"))
        async with self._stage("prepare", job_id, event, "排队等待读取视频"):
            media = await asyncio.to_thread(self._prepare_media, job_id, event)
        if media.transcript:
            # 有字幕（或复用旧转写）不必再占显卡，跳过转写名额。
            transcript = media.transcript
            self.db.update_job(job_id, status="running", transcript=transcript, progress=65)
        else:
            async with self._stage("transcribe", job_id, event, "排队等待转写（显卡正被前面的任务使用）"):
                transcript = await asyncio.to_thread(self._run_transcription, job_id, media, event)
            self._check_cancelled(event)
            self.db.update_job(job_id, transcript=transcript, progress=65)
        if job.get("visual_notes") and frames_enabled:
            # 重新生成笔记时复用已识别的画面内容：截图和视觉调用都是重复开销。
            self.db.update_job(job_id, stage="复用已识别的课件画面", progress=67)
        else:
            async with self._stage("prepare", job_id, event, "排队等待课件画面识别"):
                await asyncio.to_thread(self._prepare_visual, job_id, event, media.video_path)
        self._check_cancelled(event)
        async with self._stage("summarize", job_id, event, "排队等待生成笔记"):
            await asyncio.to_thread(self._summarize, job_id, event)

    def _prepare_transcript(self, job_id: str, event: threading.Event) -> None:
        """同步版完整流程：单任务、脚本和测试走这条，不经过并发闸门。"""
        job = self.db.get_job(job_id)
        if not job:
            return
        frames_enabled = bool(self.settings.get().get("frames_enabled"))
        media = self._prepare_media(job_id, event)
        transcript = self._run_transcription(job_id, media, event)
        self._check_cancelled(event)
        self.db.update_job(job_id, transcript=transcript, progress=65)
        if job.get("visual_notes") and frames_enabled:
            # 重新生成笔记时复用已识别的画面内容：截图和视觉调用都是重复开销。
            self.db.update_job(job_id, stage="复用已识别的课件画面", progress=67)
        else:
            self._prepare_visual(job_id, event, media.video_path)
        self._check_cancelled(event)
        # 不再按字数暂停等确认：用户点了「开始生成」就是要生成，
        # 多几万字只影响耗时和 token，不该变成一次额外交互。
        self._summarize(job_id, event)

    def _prepare_media(self, job_id: str, event: threading.Event) -> _Media:
        """拿到转写与画面所需的素材：下载、取字幕、抽音轨。"""
        job = self.db.get_job(job_id)
        if not job:
            return _Media()
        config = self.settings.get()
        frames_enabled = bool(config.get("frames_enabled"))
        media = _Media()
        if job["transcript"]:
            # 重新生成：转写已存在（复用自失败任务），直接进入总结流程。
            media.transcript = job["transcript"]
            self.db.update_job(job_id, status="running", stage="复用已完成的转写", progress=65)
            if job["source_type"] == "bilibili" and (job.get("title") or "").strip() in {
                "",
                BILIBILI_PLACEHOLDER_TITLE,
            }:
                self._refresh_bilibili_title(job_id, job)
            if frames_enabled and not job.get("visual_notes"):
                # 上次很可能就是失败在画面识别这一步：转写还在，画面笔记是空的。
                # 这时必须重新拿到视频，否则重试会静默丢掉整段课件画面。
                if job["source_type"] == "local":
                    try:
                        media.video_path = validate_local_video(job["source_ref"])
                    except SourceError:
                        media.video_path = None
                else:
                    self.db.update_job(job_id, stage="重新下载视频用于截帧", progress=65)
                    self._check_cancelled(event)
                    try:
                        prepared = self.bilibili.prepare(
                            job["source_ref"], job["entry_index"], job_id, want_video=True
                        )
                        media.video_path = prepared.media_path
                        if prepared.title and (job.get("title") or "").strip() in {
                            "",
                            BILIBILI_PLACEHOLDER_TITLE,
                        }:
                            self.db.update_job(job_id, title=prepared.title)
                    except (SourceError, OSError) as exc:
                        logger.warning("重新下载视频失败，跳过画面信息：%s", exc)
                        media.video_path = None
            return media

        self.db.update_job(job_id, status="running", stage="正在读取视频", progress=3)
        self._check_cancelled(event)
        if job["source_type"] == "local":
            media_path = validate_local_video(job["source_ref"])
            prepared = PreparedSource(title=job["title"], media_path=media_path)
            media.video_path = media_path if frames_enabled else None
        else:
            prepared = self.bilibili.prepare(
                job["source_ref"], job["entry_index"], job_id, want_video=frames_enabled
            )
            self.db.update_job(job_id, title=prepared.title)
            if prepared.warning:
                logger.warning("%s", prepared.warning)
            if frames_enabled and prepared.media_path and prepared.media_path.suffix.lower() in {
                ".mp4", ".mkv", ".mov", ".avi", ".flv", ".wmv", ".m4v", ".webm", ".ts"
            }:
                media.video_path = prepared.media_path
        self._check_cancelled(event)

        if prepared.transcript:
            media.transcript = prepared.transcript
            self.db.update_job(job_id, stage="已读取视频字幕", progress=65)
            return media

        self.db.update_job(job_id, stage="正在提取音频", progress=10)
        audio_path = CACHE_DIR / job_id / "audio.wav"
        audio_path.parent.mkdir(parents=True, exist_ok=True)
        extract_audio(prepared.media_path, audio_path)
        self._check_cancelled(event)
        media.audio_path = audio_path
        return media

    def _run_transcription(
        self, job_id: str, media: _Media, event: threading.Event
    ) -> str:
        """真正占用显卡的一步。没有音轨（已有字幕）时直接返回。"""
        if media.transcript:
            return media.transcript
        if media.audio_path is None:
            raise TranscriptionError("没有可转写的音频，请检查视频音轨。")
        config = self.settings.get()
        self.db.update_job(job_id, stage="正在本地转写（首次需下载模型）", progress=15)

        def transcribe_progress(value: int) -> None:
            self.db.update_job(job_id, progress=15 + int(value * 0.45))

        return self.transcriber.transcribe(
            media.audio_path,
            config["whisper_model"],
            config["whisper_device"],
            config["whisper_compute_type"],
            transcribe_progress,
            event,
            cpu_threads=int(config.get("whisper_threads") or 0),
        )

    def _prepare_visual(self, job_id: str, event: threading.Event, video_path: Path | None) -> None:
        """截取课件画面并让视觉模型提取其中的知识信息。"""
        if video_path is None:
            return
        config = self.settings.get()
        if not (config.get("api", {}).get("vision_model") or "").strip():
            # 视觉模型是选填项：没配就直接跳过，别白截二十几张图再逐个失败。
            logger.info("未配置视觉模型，跳过课件画面识别")
            return
        frames = extract_keyframes(
            video_path,
            CACHE_DIR / job_id / "frames",
            int(config.get("frame_interval", 60)),
            int(config.get("max_frames", 24)),
        )
        if not frames:
            return
        self._check_cancelled(event)
        self.db.update_job(job_id, stage="正在识别课件画面", progress=66)
        provider = OpenAICompatibleProvider(self.settings, self.db.add_usage, job_id)
        try:
            notes = provider.describe_frames(frames, event)
        except JobCancelled:
            raise
        except ProviderError as exc:
            # 画面信息是补充材料：识别失败也要把转写和笔记正常交付出去，
            # 不能因为几张截图丢掉已经花掉几分钟的转写结果。
            logger.warning("课件画面识别失败，跳过画面信息：%s", exc)
            notes = ""
        self.db.update_job(job_id, visual_notes=notes)

    async def _run_summary_only(self, job_id: str, event: threading.Event) -> None:
        try:
            await asyncio.to_thread(self._summarize, job_id, event)
        except JobCancelled:
            self.db.update_job(job_id, status="cancelled", stage="已取消", error="")
        except ProviderError as exc:
            self.db.update_job(job_id, status="failed", stage="总结失败", error=str(exc))
        except Exception as exc:
            self.db.update_job(job_id, status="failed", stage="总结失败", error=f"未预期错误：{exc}")
        finally:
            self._tasks.pop(job_id, None)

    def _summarize(self, job_id: str, event: threading.Event) -> None:
        job = self.db.get_job(job_id)
        if not job or not job["transcript"]:
            raise ProviderError("没有可总结的转写内容。")
        self._check_cancelled(event)
        self.db.update_job(job_id, status="running", stage="正在生成学习笔记", progress=68, error="")

        def progress(value: int, stage: str) -> None:
            self.db.update_job(job_id, stage=stage, progress=68 + int(value * 0.32))

        result = self.summary.summarize(
            job["title"],
            job["transcript"],
            job.get("visual_notes", ""),
            progress,
            event,
            job_id=job_id,
        )
        self._check_cancelled(event)
        self.db.update_job(
            job_id,
            summary=result.text,
            provider=result.provider,
            stage="正在生成练习题",
            progress=95,
        )

        questions: list[dict] = []
        try:
            questions = self.summary.generate_questions(
                job["title"], result.text, None, event, job_id=job_id
            )
        except JobCancelled:
            raise
        except Exception:
            # 出题失败不该拖垮整条链路：笔记已经在手，用户可在界面上单独重试出题。
            questions = []
        if questions:
            self.db.clear_question_stats(job_id)

        self._check_cancelled(event)
        self.db.update_job(
            job_id,
            status="completed",
            stage="已完成",
            progress=100,
            summary=result.text,
            provider=result.provider,
            error="",
            questions=json.dumps(questions, ensure_ascii=False) if questions else "",
        )
