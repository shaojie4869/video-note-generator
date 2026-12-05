from study_buddy.db import Database


def test_completed_history_is_reused(tmp_path):
    database = Database(tmp_path / "history.db")
    job = database.create_job("bilibili", "https://b23.tv/a", "课程", "cache-key", 0)
    assert database.find_completed("cache-key") is None
    database.update_job(job["id"], status="completed", summary="# 笔记", transcript="转写", provider="api", visual_notes="画面要点")
    reused = database.find_completed("cache-key")
    assert reused["id"] == job["id"]
    assert reused["summary"] == "# 笔记"
    database.mark_interrupted()
    assert database.get_job(job["id"])["status"] == "completed"
    assert database.delete_job(job["id"]) is True
    assert database.get_job(job["id"]) is None


def test_usage_log_records_and_aggregates(tmp_path):
    database = Database(tmp_path / "history.db")
    database.add_usage("job1", "summary", "glm-5.3-flash", 100, 50, 150)
    database.add_usage("job1", "vision", "glm-5.3-flash", 900, 100, 1000)
    database.add_usage("job2", "summary", "glm-4-flash", 10, 5, 15)

    single = database.job_usage("job1")
    assert single["total_tokens"] == 1150
    assert {item["purpose"]: item["tokens"] for item in single["by_purpose"]} == {
        "summary": 150,
        "vision": 1000,
    }

    summary = database.usage_summary()
    assert summary["month"]["tokens"] == 1165
    assert summary["month"]["calls"] == 3
    assert summary["month"]["prompt_tokens"] == 1010
    assert summary["today"]["tokens"] == 1165
    assert database.job_usage("missing")["total_tokens"] == 0


def test_search_notes_matches_summary_visual_and_title(tmp_path):
    database = Database(tmp_path / "history.db")
    course = database.create_course("操作系统", "course", "os-key")["id"]
    first = database.create_job("local", "/videos/1.mp4", "1-1 进程", "ck-1", 0, course)
    database.update_job(
        first["id"],
        status="completed",
        summary="# 进程\n\n进程是资源分配的基本单位，进程和程序不同。",
    )
    second = database.create_job("local", "/videos/2.mp4", "1-2 线程", "ck-2", 0, course)
    database.update_job(
        second["id"],
        status="completed",
        summary="# 线程\n\n线程是调度单位。",
        visual_notes="课件：进程与线程对比表",
    )
    third = database.create_job("local", "/videos/3.mp4", "1-3 调度", "ck-3", 0, course)
    database.update_job(third["id"], status="completed", summary="# 调度\n\n进程调度算法。")

    results = database.search_notes("进程")
    by_id = {item["id"]: item for item in results}
    assert set(by_id) == {first["id"], second["id"], third["id"]}
    assert by_id[first["id"]]["field"] == "summary"
    assert by_id[second["id"]]["field"] == "visual"
    assert by_id[first["id"]]["course_name"] == "操作系统"
    assert "进程" in by_id[first["id"]]["snippet"]
    assert by_id[first["id"]]["occurrences"] >= 2

    title_only = database.search_notes("线程")
    assert [item["id"] for item in title_only][0] == second["id"]
    assert database.search_notes("") == []
    assert database.search_notes("不存在的知识点") == []


def test_search_notes_keeps_one_note_per_source(tmp_path):
    database = Database(tmp_path / "history.db")
    old = database.create_job("local", "/videos/1.mp4", "1-1 进程", "same-key", 0)
    database.update_job(old["id"], status="completed", summary="旧内容 进程")
    new = database.create_job("local", "/videos/1.mp4", "1-1 进程", "same-key", 0)
    database.update_job(new["id"], status="completed", summary="新内容 进程")

    results = database.search_notes("进程")
    assert [item["id"] for item in results] == [new["id"]]


def test_highlights_are_stored_listed_and_removed_with_job(tmp_path):
    database = Database(tmp_path / "history.db")
    job = database.create_job("local", "/videos/1.mp4", "课程", "ck", 0)
    saved = database.add_highlight(job["id"], "summary", "资源分配", 12, "green")
    assert saved["quote"] == "资源分配"
    assert saved["color"] == "green"
    assert [item["id"] for item in database.list_highlights(job["id"])] == [saved["id"]]

    assert database.delete_highlight(job["id"], saved["id"]) is True
    assert database.list_highlights(job["id"]) == []

    kept = database.add_highlight(job["id"], "visual", "对比表", 0, "blue")
    database.delete_job(job["id"])
    assert database.list_highlights(job["id"]) == []
    assert database.delete_highlight(job["id"], kept["id"]) is False


def test_quiz_highlight_keeps_question_anchor(tmp_path):
    """练习题区的标记要带题号：题目会按错题重排，只靠偏移会贴到别的题上。"""
    database = Database(tmp_path / "history.db")
    job = database.create_job("local", "/videos/1.mp4", "课程", "ck", 0)

    first = database.add_highlight(job["id"], "quiz", "进程与线程的区别", 6, "yellow", "3")
    second = database.add_highlight(job["id"], "quiz", "越界异常", 0, "pink", "0")
    assert first["anchor"] == "3"
    assert first["start"] == 6
    assert second["anchor"] == "0"

    listed = database.list_highlights(job["id"])
    assert {item["id"] for item in listed} == {first["id"], second["id"]}
    assert all(item["field"] == "quiz" for item in listed)
    # 按题号排，题内再按起始位置排
    assert [item["anchor"] for item in listed] == ["0", "3"]

    # 笔记区的标记没有题号，anchor 为空，不能被当成第 0 题
    note = database.add_highlight(job["id"], "summary", "逻辑地址", 0, "blue")
    assert note["anchor"] == ""


def test_usage_today_uses_local_midnight(tmp_path):
    """「今日」按本机时区的零点切，不能按 UTC 切（否则早上 8 点前算到昨天）。"""
    from datetime import datetime, timedelta, timezone

    database = Database(tmp_path / "history.db")
    local_start = datetime.now().astimezone().replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    inside = local_start + timedelta(minutes=30)
    before = local_start - timedelta(minutes=30)

    def insert(moment):
        with database._connect() as connection:
            connection.execute(
                "INSERT INTO usage_log (job_id, purpose, model, total_tokens, created_at) "
                "VALUES ('', 'test', 'm', 100, ?)",
                (moment.astimezone(timezone.utc).isoformat(),),
            )

    insert(inside)
    insert(before)
    summary = database.usage_summary()
    assert summary["today"]["calls"] == 1
    assert summary["today"]["tokens"] == 100


def test_point_notes_are_saved_listed_and_cleared(tmp_path):
    database = Database(tmp_path / "history.db")
    job = database.create_job("local", "/videos/1.mp4", "1-1 进程", "ck", 0)
    database.save_point_note(job["id"], "进程与线程的区别", "进程是资源分配单位")
    database.save_point_note(job["id"], "调度算法", "先来先服务会让短作业等太久")

    notes = {item["point_key"]: item["content"] for item in database.list_point_notes(job["id"])}
    assert notes == {
        "进程与线程的区别": "进程是资源分配单位",
        "调度算法": "先来先服务会让短作业等太久",
    }

    # 同一个键再写就是覆盖，不是追加
    database.save_point_note(job["id"], "进程与线程的区别", "线程是调度单位")
    notes = {item["point_key"]: item["content"] for item in database.list_point_notes(job["id"])}
    assert notes["进程与线程的区别"] == "线程是调度单位"

    # 清空内容等于删除，不留下空记录
    database.save_point_note(job["id"], "调度算法", "   ")
    assert [item["point_key"] for item in database.list_point_notes(job["id"])] == ["进程与线程的区别"]

    # 删任务时一起清掉
    database.delete_job(job["id"])
    assert database.list_point_notes(job["id"]) == []


def test_point_note_requires_key(tmp_path):
    import pytest

    database = Database(tmp_path / "history.db")
    job = database.create_job("local", "/videos/1.mp4", "课程", "ck", 0)
    with pytest.raises(ValueError):
        database.save_point_note(job["id"], "   ", "内容")


def test_default_author_wraps_existing_courses(tmp_path):
    """升级后老课程必须自动落进一个分组，否则界面上会凭空少掉这些课。"""
    database = Database(tmp_path / "history.db")
    authors = database.list_authors()
    assert len(authors) == 1
    assert authors[0]["name"] == "未分组"

    first = database.create_course("操作系统精讲课", "course", "dir:D:/os")
    second = database.create_course("数据结构", "course", "dir:D:/ds")
    assert first["author_id"] == authors[0]["id"]
    assert second["author_id"] == authors[0]["id"]
    assert database.list_authors()[0]["course_count"] == 2


def test_same_course_name_under_two_authors_stays_separate(tmp_path):
    """不同老师都有「操作系统精讲课」是正常的，不能被同名判重并成一门。"""
    database = Database(tmp_path / "history.db")
    default = database.list_authors()[0]["id"]
    wangdao = database.create_author("王道")["id"]

    a = database.create_course("操作系统精讲课", "course", "dir:D:/a", default)
    b = database.create_course("操作系统精讲课", "course", "dir:D:/b", wangdao)
    assert a["id"] != b["id"]
    assert database.list_authors()[1]["course_count"] == 1


def test_delete_author_refuses_while_it_has_courses(tmp_path):
    database = Database(tmp_path / "history.db")
    author = database.create_author("王道")["id"]
    database.create_course("计组", "course", "dir:D:/cg", author)

    ok, courses = database.delete_author(author)
    assert ok is False
    assert courses == 1
    assert database.get_author(author) is not None

    course = next(item for item in database.list_courses() if item["author_id"] == author)
    assert database.move_course_to_author(course["id"], database.default_author_id())
    assert database.delete_author(author) == (True, 0)


def test_move_course_to_unknown_author_is_rejected(tmp_path):
    database = Database(tmp_path / "history.db")
    course = database.create_course("数据结构", "course", "dir:D:/ds")
    assert database.move_course_to_author(course["id"], "not-exist") is False
    assert database.get_course(course["id"])["author_id"] == course["author_id"]


def test_create_author_dedupes_by_name_and_renames(tmp_path):
    database = Database(tmp_path / "history.db")
    first = database.create_author("王道")
    again = database.create_author("  王道 ")
    assert first["id"] == again["id"]
    assert database.rename_author(first["id"], "王道考研") is True
    assert database.get_author(first["id"])["name"] == "王道考研"
    assert database.rename_author(first["id"], "   ") is False


def test_ensure_course_for_job_honours_author(tmp_path):
    database = Database(tmp_path / "history.db")
    wangdao = database.create_author("王道")["id"]
    course_id = database.ensure_course_for_job(
        "local", "D:/资料/操作系统精讲课/1-1 进程.mp4", "1-1 进程", 0, wangdao
    )
    assert database.get_course(course_id)["author_id"] == wangdao
    assert database.get_course(course_id)["name"] == "操作系统精讲课"


def test_course_notes_sorted_by_lesson_number_within_section(tmp_path):
    """同一节的分集必须按 001、002… 排。

    回归用例：001、002 是后补生成的，created_at 晚于 011，
    旧排序只按（章-节, created_at），它们就被排到了 011 后面。
    """
    database = Database(tmp_path / "history.db")
    course = database.create_course("操作系统", "course", "dir:D:/os")
    cid = course["id"]

    for title in (
        "011 3.1.5_段页式管理方式",
        "003 3.1.1_覆盖与交换",
        "001 3.1.1_内存的基础知识",
        "002 3.1.1_内存管理的概念",
    ):
        job = database.create_job("local", f"D:/os/{title}.mp4", title, f"k-{title}", 0, cid)
        database.update_job(job["id"], status="completed", summary="正文")

    titles = [note["title"] for note in database.course_notes(cid)]
    assert [t[:3] for t in titles] == ["001", "002", "003", "011"]


def test_course_notes_sorted_by_lesson_number_within_section(tmp_path):
    """同一节的分集必须按 001、002… 排。

    回归用例：001、002 是后补生成的，created_at 晚于 011，
    旧排序只按（章-节, created_at），它们就被排到了 011 后面。
    """
    database = Database(tmp_path / "history.db")
    course = database.create_course("操作系统", "course", "dir:D:/os")
    cid = course["id"]

    for title in (
        "011 3.1.5_段页式管理方式",
        "003 3.1.1_覆盖与交换",
        "001 3.1.1_内存的基础知识",
        "002 3.1.1_内存管理的概念",
    ):
        job = database.create_job("local", f"D:/os/{title}.mp4", title, f"k-{title}", 0, cid)
        database.update_job(job["id"], status="completed", summary="正文")

    titles = [note["title"] for note in database.course_notes(cid)]
    assert [t[:3] for t in titles] == ["001", "002", "003", "011"]


def test_notes_generated_out_of_order_still_sort_by_chapter(tmp_path):
    """用户东一节西一节地生成（015 → 004 → 009），完成的笔记仍要按章节归位。

    排序在读取时按标题重算，不依赖生成先后，所以新笔记永远插到正确位置。
    """
    database = Database(tmp_path / "history.db")
    course = database.create_course("操作系统", "course", "dir:D:/os")
    cid = course["id"]

    for title in (
        "001 3.1.1_内存的基础知识",
        "010 3.1.4_基本分段存储管理方式",
        "015 3.2.4_页面置换算法",
        "004 3.1.2_1_连续分配管理方式",
        "009 3.1.3_4_两级页表",
        "002 3.1.1_5+6_内存管理的概念",
    ):
        job = database.create_job("local", f"D:/os/{title}.mp4", title, f"k-{title}", 0, cid)
        database.update_job(job["id"], status="completed", summary="正文")

    assert [n["title"][:3] for n in database.course_notes(cid)] == [
        "001", "002", "004", "009", "010", "015",
    ]


def test_new_titles_get_sequence_at_creation(tmp_path):
    """新建任务时就把章节号算好，B 站分P 与「数字-中文」两种写法都要认。"""
    database = Database(tmp_path / "history.db")
    cases = {
        "BOK408 p01 1 计算机系统概述": "1-0",
        "BOK408 p23 6 总线": "6-0",
        "BOK408 p11 3-5 虚拟存储器": "3-5",
        "2-文件专题": "2-0",
        "001 3.1.1_内存的基础知识": "3-1",
    }
    for title, expected in cases.items():
        job = database.create_job("local", f"D:/x/{title}.mp4", title, f"k-{title}", 0, "")
        assert database.get_job(job["id"])["seq"] == expected, title


def test_bilibili_parts_without_chapter_number_follow_entry_index(tmp_path):
    """分P 标题里没有章节号时，按分P 序号排，而不是谁先生成谁在前。"""
    database = Database(tmp_path / "history.db")
    course = database.create_course("某课程", "course", "dir:D:/bili")
    cid = course["id"]

    # 倒着建：先建第 3 集，再第 1、2 集
    for index, title in ((2, "本章小结"), (0, "课程介绍"), (1, "主要内容")):
        job = database.create_job("bilibili", "https://b23.tv/BV1xx", title, f"bv:{index}", index, cid)
        database.update_job(job["id"], status="completed", summary="正文")

    assert [n["title"] for n in database.course_notes(cid)] == [
        "课程介绍", "主要内容", "本章小结",
    ]


def test_bilibili_parts_without_chapter_number_follow_entry_index(tmp_path):
    """分P 标题里没有章节号时，按分P 序号排，而不是谁先生成谁在前。"""
    database = Database(tmp_path / "history.db")
    course = database.create_course("某课程", "course", "dir:D:/bili")
    cid = course["id"]

    # 倒着建：先建第 3 集，再第 1、2 集
    for index, title in ((2, "本章小结"), (0, "课程介绍"), (1, "主要内容")):
        job = database.create_job("bilibili", "https://b23.tv/BV1xx", title, f"bv:{index}", index, cid)
        database.update_job(job["id"], status="completed", summary="正文")

    assert [n["title"] for n in database.course_notes(cid)] == [
        "课程介绍", "主要内容", "本章小结",
    ]


def test_resort_course_notes_fixes_stale_sequence(tmp_path):
    """标题改了、或解析规则升级后，一键重排要把旧的章节号纠正过来。"""
    database = Database(tmp_path / "history.db")
    course = database.create_course("操作系统", "course", "dir:D:/os")
    cid = course["id"]

    job = database.create_job("local", "D:/os/a.mp4", "本章小结", "k1", 0, cid)
    database.update_job(job["id"], status="completed", summary="正文")
    assert database.get_job(job["id"])["seq"] == ""

    # 模拟旧规则留下来的错误章节号
    database.update_job(job["id"], seq="9-9")
    result = database.resort_course_notes(cid)
    assert result["updated"] == 1
    assert database.get_job(job["id"])["seq"] == ""

    # 再按规范改名，重排后应落到 018 所在位置
    database.update_job(job["id"], title="018 3.2.8_本章小结", seq="")
    result = database.resort_course_notes(cid)
    assert database.get_job(job["id"])["seq"] == "3-2"


def test_resort_course_notes_is_idempotent(tmp_path):
    database = Database(tmp_path / "history.db")
    course = database.create_course("操作系统", "course", "dir:D:/os")
    cid = course["id"]
    job = database.create_job("local", "D:/os/a.mp4", "001 3.1.1_内存", "k1", 0, cid)
    database.update_job(job["id"], status="completed", summary="正文")

    assert database.resort_course_notes(cid)["updated"] == 0
    assert database.resort_course_notes(cid)["updated"] == 0
    assert database.get_job(job["id"])["seq"] == "3-1"
