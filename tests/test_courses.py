from pathlib import Path

from fastapi.testclient import TestClient

import app as application
from study_buddy.courses import (
    auto_group,
    lesson_sort_key,
    parse_sequence,
    sequence_sort_key,
    title_part_key,
)
from study_buddy.db import MISC_COURSE_ID, Database

HEADERS = {"X-Study-Buddy": "1"}


def test_parse_sequence_handles_common_formats():
    assert parse_sequence("1-2 操作系统的发展历程") == "1-2"
    assert parse_sequence("p11 3-5 虚拟存储器") == "3-5"
    assert parse_sequence("第10讲 文件系统") == "10-0"
    assert parse_sequence("A股复盘") == ""


def test_sequence_sort_is_numeric_not_lexical():
    ordered = sorted(["1-10", "1-2", "3-4", "2-1"], key=sequence_sort_key)
    assert ordered == ["1-2", "1-10", "2-1", "3-4"]


def test_lesson_sort_key_reads_leading_number():
    assert lesson_sort_key("001 3.1.1_内存的基础知识") == 1
    assert lesson_sort_key("011 3.1.5_段页式管理方式") == 11
    # 数字后面没有空白就不是集号，避免把 3.1.1 的 3 当成集号
    assert lesson_sort_key("3.1.1_内存的基础知识") == 10**6
    # B 站分P 用 p 前缀，取不到集号，排在有编号的之后
    assert lesson_sort_key("p11 3-5 虚拟存储器") == 10**6


def test_notes_in_same_section_order_by_lesson_number():
    """同一节的分集按 001、002… 排，不能因为晚创建就落到 011 后面。"""
    titles = [
        "011 3.1.5_段页式管理方式",
        "001 3.1.1_内存的基础知识",
        "003 3.1.1_覆盖与交换",
        "002 3.1.1_内存管理的概念",
    ]
    ordered = sorted(titles, key=lambda t: (sequence_sort_key(parse_sequence(t)), lesson_sort_key(t)))
    assert [t[:3] for t in ordered] == ["001", "002", "003", "011"]


def test_local_folder_with_several_videos_becomes_course(tmp_path):
    folder = tmp_path / "操作系统精讲课"
    folder.mkdir()
    (folder / "1-2 发展历程.mp4").write_bytes(b"x")
    (folder / "1-3 运行环境.mp4").write_bytes(b"x")
    kind, key, name = auto_group("local", str(folder / "1-2 发展历程.mp4"), "1-2 发展历程", 0)
    assert kind == "course"
    assert name == "操作系统精讲课"
    assert key.startswith("dir:")


def test_single_local_file_goes_to_misc(tmp_path):
    solo = tmp_path / "A股复盘.mp4"
    solo.write_bytes(b"x")
    assert auto_group("local", str(solo), "A股复盘", 0) == ("misc", "", "")


def test_bilibili_part_belongs_to_bv_course():
    kind, key, name = auto_group(
        "bilibili",
        "https://www.bilibili.com/video/BV18TZuBQE5q/?p=10",
        "BOK408计算机组成原理精讲课（25/26版，24年录制） p10 3-4 cache",
        0,
    )
    assert kind == "course"
    assert key == "bv:BV18TZuBQE5q"
    assert name == "BOK408计算机组成原理精讲课（25/26版，24年录制）"


def test_course_notes_sort_by_sequence_and_drop_old_attempts(tmp_path):
    database = Database(tmp_path / "history.db")
    course = database.create_course("操作系统精讲课", "course", "dir:D:/os")
    for title in ("1-10 文件系统", "1-2 发展历程", "1-5 虚拟机"):
        job = database.create_job("local", "D:/os/a.mp4", title, title, 0, course["id"])
        database.update_job(job["id"], status="completed", summary="笔记内容")
    duplicate = database.create_job("local", "D:/os/a.mp4", "1-5 虚拟机", "1-5 虚拟机", 0, course["id"])
    database.update_job(duplicate["id"], status="completed", summary="新一版笔记")

    notes = database.course_notes(course["id"])
    assert [note["seq"] for note in notes] == ["1-2", "1-5", "1-10"]
    assert len(notes) == 3


def test_misc_course_sorts_by_time_desc(tmp_path):
    database = Database(tmp_path / "history.db")
    first = database.create_job("bilibili", "https://b23.tv/x", "A股复盘", "k1", 0, MISC_COURSE_ID)
    database.update_job(first["id"], status="completed", summary="笔记", created_at="2026-01-01T00:00:00")
    second = database.create_job("bilibili", "https://b23.tv/y", "心理学科普", "k2", 0, MISC_COURSE_ID)
    database.update_job(second["id"], status="completed", summary="笔记", created_at="2026-02-01T00:00:00")

    notes = database.course_notes(MISC_COURSE_ID)
    assert [note["title"] for note in notes] == ["心理学科普", "A股复盘"]


def test_api_course_listing_and_moving_note(tmp_path, monkeypatch):
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    video = tmp_path / "lesson.mp4"
    video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        created = client.post(
            "/api/courses", headers=HEADERS, json={"name": "临时课程"}
        ).json()["course"]
        job = client.post(
            "/api/jobs",
            headers=HEADERS,
            json={
                "source_type": "local",
                "source_ref": str(video),
                "title": "1-2 测试",
                "course_id": created["id"],
            },
        ).json()["job"]
        assert job["course_id"] == created["id"]

        courses = client.get("/api/courses", headers=HEADERS).json()["courses"]
        assert any(course["id"] == created["id"] for course in courses)
        assert courses[-1]["id"] == MISC_COURSE_ID

        moved = client.patch(
            f"/api/jobs/{job['id']}", headers=HEADERS, json={"course_id": MISC_COURSE_ID}
        )
        assert moved.status_code == 200
        assert moved.json()["job"]["course_id"] == MISC_COURSE_ID

        client.delete(f"/api/jobs/{job['id']}", headers=HEADERS)


def test_suggest_prefers_existing_course(tmp_path):
    folder = tmp_path / "操作系统精讲课"
    folder.mkdir()
    (folder / "1-2 发展历程.mp4").write_bytes(b"x")
    (folder / "1-3 运行环境.mp4").write_bytes(b"x")
    database = application.database
    course = database.create_course("操作系统精讲课", "course", f"dir:{folder}")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        result = client.get(
            "/api/courses/suggest",
            headers=HEADERS,
            params={
                "source_type": "local",
                "source_ref": str(folder / "1-2 发展历程.mp4"),
                "entry_index": 0,
                "title": "1-2 发展历程",
            },
        ).json()
        assert result["course_id"] == course["id"]


def test_same_name_different_folder_reuses_course(tmp_path):
    """课程目录被移动后 source_key 变了，不能凭空多出一门同名课。"""
    database = Database(tmp_path / "history.db")
    first = database.create_course("操作系统精讲课", "course", "dir:D:/a/操作系统精讲课")
    second = database.create_course("操作系统精讲课", "course", "dir:D:/b/操作系统精讲课")
    assert second["id"] == first["id"]
    # 不同名字仍然各建一门
    other = database.create_course("数据结构精讲课", "course", "dir:D:/c/数据结构精讲课")
    assert other["id"] != first["id"]


def test_merge_duplicate_courses_keeps_the_one_with_notes(tmp_path):
    database = Database(tmp_path / "history.db")
    main = database.create_course("操作系统精讲课", "course", "dir:D:/old")
    empty = database.create_course("临时课程", "course", "dir:D:/new")
    # 用改名绕过 create_course 的名字去重，模拟历史数据里已经存在的同名课程
    database.rename_course(empty["id"], "操作系统精讲课")

    kept_jobs = [
        database.create_job("local", f"D:/old/{index}.mp4", f"1-{index} 课", f"k{index}", 0, main["id"])
        for index in (2, 3)
    ]
    moved_job = database.create_job("local", "D:/new/1.mp4", "1-4 课", "k4", 0, empty["id"])

    assert database.merge_duplicate_courses() == 1
    remaining = [c for c in database.list_courses() if c["kind"] == "course"]
    assert len(remaining) == 1
    assert remaining[0]["id"] == main["id"]
    for job in kept_jobs + [moved_job]:
        assert database.get_job(job["id"])["course_id"] == main["id"]


def test_delete_course_moves_notes_to_misc(tmp_path):
    database = Database(tmp_path / "history.db")
    course = database.create_course("操作系统精讲课", "course", "dir:D:/os")
    job = database.create_job("local", "D:/os/a.mp4", "1-2 发展历程", "k1", 0, course["id"])

    ok, moved = database.delete_course(course["id"])
    assert ok is True and moved == 1
    assert database.get_course(course["id"]) is None
    assert database.get_job(job["id"])["course_id"] == MISC_COURSE_ID
    # 杂项不能删
    assert database.delete_course(MISC_COURSE_ID) == (False, 0)



def test_title_part_key_orders_split_and_copies():
    """同一批导入的笔记 created_at 相同，分集顺序只能靠标题里的标记。"""
    assert title_part_key("1 计算机网络概述(上)") < title_part_key("1 计算机网络概述(下)")
    assert title_part_key("6-4 图的应用(1)") < title_part_key("6-4 图的应用(2)")
    # 副本紧跟正本，但不能跑到下一集前面
    assert title_part_key("6-4 图的应用(1)") < title_part_key("6-4 图的应用(1) - 副本")
    assert title_part_key("6-4 图的应用(1) - 副本") < title_part_key("6-4 图的应用(2)")
    # 没有标记的正本必须排在所有标记之前：(下) 单独存在时不能插到正本前面
    assert title_part_key("3-4 介质访问控制") < title_part_key("3-4 介质访问控制(下)")
    assert title_part_key("3-2 装入和链接") < title_part_key("3-2 装入和链接 - 副本")


def test_full_sort_key_keeps_parts_inside_same_lesson():
    """端到端：集号优先，其次分集标记，不能因为标题字符串就跳过 上/下 规则。"""
    titles = [
        "1 计算机网络概述(下)",
        "1 计算机网络概述(上)",
        "2-1 通信基础",
    ]
    ordered = sorted(
        titles,
        key=lambda t: (sequence_sort_key(parse_sequence(t)), lesson_sort_key(t), title_part_key(t)),
    )
    assert ordered[0].endswith("(上)")
    assert ordered[1].endswith("(下)")
    assert ordered[2].startswith("2-1")


def test_title_part_key_orders_split_and_copies():
    """同一批导入的笔记 created_at 相同，分集顺序只能靠标题里的标记。"""
    assert title_part_key("1 计算机网络概述(上)") < title_part_key("1 计算机网络概述(下)")
    assert title_part_key("6-4 图的应用(1)") < title_part_key("6-4 图的应用(2)")
    # 副本紧跟正本，但不能跑到下一集前面
    assert title_part_key("6-4 图的应用(1)") < title_part_key("6-4 图的应用(1) - 副本")
    assert title_part_key("6-4 图的应用(1) - 副本") < title_part_key("6-4 图的应用(2)")
    # 没有标记的正本必须排在所有标记之前：(下) 单独存在时不能插到正本前面
    assert title_part_key("3-4 介质访问控制") < title_part_key("3-4 介质访问控制(下)")
    assert title_part_key("3-2 装入和链接") < title_part_key("3-2 装入和链接 - 副本")


def test_full_sort_key_keeps_parts_inside_same_lesson():
    """端到端：集号优先，其次分集标记，不能因为标题字符串就跳过 上/下 规则。"""
    titles = [
        "1 计算机网络概述(下)",
        "1 计算机网络概述(上)",
        "2-1 通信基础",
    ]
    ordered = sorted(
        titles,
        key=lambda t: (sequence_sort_key(parse_sequence(t)), lesson_sort_key(t), title_part_key(t)),
    )
    assert ordered[0].endswith("(上)")
    assert ordered[1].endswith("(下)")
    assert ordered[2].startswith("2-1")
