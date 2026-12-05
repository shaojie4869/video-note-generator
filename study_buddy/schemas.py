from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class GeneralSettings(BaseModel):
    whisper_model: str | None = None
    whisper_device: Literal["cpu", "cuda", "auto"] | None = None
    whisper_compute_type: str | None = None
    whisper_threads: int | None = Field(default=None, ge=0, le=64)
    chunk_chars: int | None = Field(default=None, ge=4000, le=50000)
    frames_enabled: bool | None = None
    frame_interval: int | None = Field(default=None, ge=5, le=600)
    max_frames: int | None = Field(default=None, ge=1, le=60)
    deep_refine: bool | None = None
    exam_mode: bool | None = None


class ApiSettings(BaseModel):
    base_url: str = ""
    model: str = ""
    vision_model: str = ""
    reasoning_effort: str = "low"
    api_key: str | None = None


class BilibiliInfoRequest(BaseModel):
    url: str


class JobCreate(BaseModel):
    source_type: Literal["local", "bilibili"]
    source_ref: str
    title: str | None = None
    entry_index: int = Field(default=0, ge=0)
    force: bool = False
    # 生成前指定的课程；留空表示交给自动归组
    course_id: str = ""
    # 自动建课时归到哪个老师分组；留空表示第一个分组
    author_id: str = ""


class BatchJobCreate(BaseModel):
    """批量生成：一次提交多个视频，后台按机器能力排队跑。"""

    items: list[JobCreate] = Field(min_length=1, max_length=30)


class CourseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    # 新课程挂在哪个老师分组下；留空表示第一个分组
    author_id: str = ""


class AuthorCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class AuthorRename(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class CourseRename(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    # 传了就把课程挪到另一分组（同一接口兼职「移动」）
    author_id: str | None = None


class MessageResponse(BaseModel):
    message: str


class HighlightCreate(BaseModel):
    """划重点：只存原文片段和位置，渲染时再贴回 DOM。"""

    field: Literal["summary", "visual", "quiz"] = "summary"
    quote: str = Field(min_length=1, max_length=2000)
    start: int = Field(default=0, ge=0)
    # 练习题区专用：标记属于第几道题（题号会随「按错题排序」变化，所以按题目本身的序号定位，
    # start 是这道题内部的字符偏移，而不是整个题库的偏移）
    anchor: str = Field(default="", max_length=32)
    color: Literal["yellow", "green", "blue", "pink"] = "yellow"


class PointNoteUpdate(BaseModel):
    """「我的理解」：按知识点标题存一段自己写的文字。"""

    key: str = Field(min_length=1, max_length=200)
    content: str = Field(default="", max_length=20000)


class JobUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    course_id: str | None = None
