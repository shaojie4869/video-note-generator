from fastapi.testclient import TestClient

import app as application

HEADERS = {"X-Study-Buddy": "1"}


def test_opening_page_does_not_create_jobs_or_call_models():
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "学习视频总结" in page.text
        result = client.get("/api/jobs", headers=HEADERS)
        assert result.status_code == 200
        assert result.json()["jobs"] == []


def test_local_api_requires_guard_header():
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/jobs").status_code == 403
        assert client.get("/api/health", headers=HEADERS).status_code == 200


def test_rejects_rebinding_host():
    with TestClient(application.app) as client:
        assert client.get("/", headers={"X-Study-Buddy": "1"}).status_code == 403


def test_job_creation_requires_explicit_post(tmp_path, monkeypatch):
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    video = tmp_path / "course.mp4"
    video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/jobs", headers=HEADERS).json()["jobs"] == []
        response = client.post(
            "/api/jobs",
            headers=HEADERS,
            json={"source_type": "local", "source_ref": str(video), "title": "测试课程"},
        )
        assert response.status_code == 200
        assert response.json()["job"]["status"] == "queued"
        assert len(client.get("/api/jobs", headers=HEADERS).json()["jobs"]) == 1


def test_batch_creates_each_video_and_skips_duplicates(tmp_path, monkeypatch):
    """批量提交：每个视频一个任务；同一视频重复出现在同一次提交里只留一个。"""
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    videos = [tmp_path / "a.mp4", tmp_path / "b.mp4"]
    for video in videos:
        video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        response = client.post(
            "/api/jobs/batch",
            headers=HEADERS,
            json={
                "items": [
                    {"source_type": "local", "source_ref": str(videos[0]), "title": "1-1 绪论"},
                    {"source_type": "local", "source_ref": str(videos[1]), "title": "1-2 发展"},
                    {"source_type": "local", "source_ref": str(videos[0]), "title": "重复提交"},
                ]
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["created"] == 2
        assert body["reused"] == 1
        assert body["errors"] == []
        listed = client.get("/api/jobs", headers=HEADERS).json()["jobs"]
        ours = [
            job for job in listed
            if job["source_ref"] in {str(videos[0]), str(videos[1])}
        ]
        assert len(ours) == 2
        for job in ours:
            client.delete(f"/api/jobs/{job['id']}", headers=HEADERS)


def test_batch_reports_single_failure_without_dropping_others(tmp_path, monkeypatch):
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    video = tmp_path / "good.mp4"
    video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        body = client.post(
            "/api/jobs/batch",
            headers=HEADERS,
            json={
                "items": [
                    {"source_type": "local", "source_ref": str(video), "title": "正常"},
                    {"source_type": "local", "source_ref": str(tmp_path / "missing.mp4"), "title": "不存在"},
                ]
            },
        ).json()
        assert body["created"] == 1
        assert len(body["errors"]) == 1
        assert body["errors"][0]["index"] == 1
        listed = client.get("/api/jobs", headers=HEADERS).json()["jobs"]
        for job in listed:
            if job["source_ref"] == str(video):
                client.delete(f"/api/jobs/{job['id']}", headers=HEADERS)


def test_system_profile_exposes_concurrency_plan():
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        data = client.get("/api/system", headers=HEADERS).json()
        assert data["hardware"]["cpu_count"] >= 1
        assert data["slots"]["transcribe"] == 1
        assert data["slots"]["summarize"] >= 1
        assert data["max_batch"] == 30
        assert "model" in data["whisper"]


def test_batch_rejects_empty_or_oversized_payload():
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        empty = client.post("/api/jobs/batch", headers=HEADERS, json={"items": []})
        assert empty.status_code == 422
        oversized = client.post(
            "/api/jobs/batch",
            headers=HEADERS,
            json={"items": [{"source_type": "local", "source_ref": "D:/a.mp4"}] * 31},
        )
        assert oversized.status_code == 422


def test_rename_job_validates_and_updates_title(tmp_path, monkeypatch):
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    video = tmp_path / "lesson.mp4"
    video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        created = client.post(
            "/api/jobs",
            headers=HEADERS,
            json={"source_type": "local", "source_ref": str(video), "title": "B站课程"},
        ).json()["job"]
        job_id = created["id"]
        try:
            renamed = client.patch(
                f"/api/jobs/{job_id}", headers=HEADERS, json={"title": "  操作系统 3-4  "}
            )
            assert renamed.status_code == 200
            assert renamed.json()["job"]["title"] == "操作系统 3-4"
            blank = client.patch(
                f"/api/jobs/{job_id}", headers=HEADERS, json={"title": "   "}
            )
            assert blank.status_code == 400
            missing = client.patch(
                "/api/jobs/does-not-exist", headers=HEADERS, json={"title": "x"}
            )
            assert missing.status_code == 404
        finally:
            client.delete(f"/api/jobs/{job_id}", headers=HEADERS)


def test_search_endpoint_matches_note_text(tmp_path, monkeypatch):
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    video = tmp_path / "os.mp4"
    video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        job = client.post(
            "/api/jobs",
            headers=HEADERS,
            json={"source_type": "local", "source_ref": str(video), "title": "1-1 进程"},
        ).json()["job"]
        application.database.update_job(
            job["id"],
            status="completed",
            summary="# 进程\n\n进程是资源分配的基本单位。",
        )
        body = client.get(
            "/api/search", headers=HEADERS, params={"q": "资源分配"}
        ).json()
        hits = [item for item in body["results"] if item["id"] == job["id"]]
        assert hits and "资源分配" in hits[0]["snippet"]
        assert hits[0]["course_id"] == job["course_id"]

        assert client.get("/api/search", headers=HEADERS, params={"q": "  "}).json()["results"] == []
        assert client.get(
            "/api/search", headers=HEADERS, params={"q": "x" * 90}
        ).status_code == 422
        client.delete(f"/api/jobs/{job['id']}", headers=HEADERS)


def test_highlight_endpoints_create_list_and_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    video = tmp_path / "note.mp4"
    video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        job = client.post(
            "/api/jobs",
            headers=HEADERS,
            json={"source_type": "local", "source_ref": str(video), "title": "1-2 线程"},
        ).json()["job"]
        created = client.post(
            f"/api/jobs/{job['id']}/highlights",
            headers=HEADERS,
            json={"field": "summary", "quote": "调度单位", "start": 8, "color": "blue"},
        )
        assert created.status_code == 200
        highlight = created.json()["highlight"]
        assert highlight["color"] == "blue"

        listed = client.get(f"/api/jobs/{job['id']}/highlights", headers=HEADERS).json()
        assert [item["id"] for item in listed["highlights"]] == [highlight["id"]]

        invalid = client.post(
            f"/api/jobs/{job['id']}/highlights",
            headers=HEADERS,
            json={"field": "summary", "quote": "x", "color": "purple"},
        )
        assert invalid.status_code == 422

        # 练习题区：field=quiz 必须带上题号，否则重排后会贴错题
        quiz = client.post(
            f"/api/jobs/{job['id']}/highlights",
            headers=HEADERS,
            json={
                "field": "quiz",
                "quote": "越界异常",
                "start": 4,
                "anchor": "2",
                "color": "green",
            },
        )
        assert quiz.status_code == 200
        assert quiz.json()["highlight"]["anchor"] == "2"

        missing = client.get(
            "/api/jobs/not-a-job/highlights", headers=HEADERS
        )
        assert missing.status_code == 404

        removed = client.delete(
            f"/api/jobs/{job['id']}/highlights/{highlight['id']}", headers=HEADERS
        )
        assert removed.status_code == 200
        remaining = client.get(
            f"/api/jobs/{job['id']}/highlights", headers=HEADERS
        ).json()["highlights"]
        assert [item["id"] for item in remaining] == [quiz.json()["highlight"]["id"]]
        assert remaining[0]["field"] == "quiz"
        client.delete(
            f"/api/jobs/{job['id']}/highlights/{remaining[0]['id']}", headers=HEADERS
        )
        assert client.get(
            f"/api/jobs/{job['id']}/highlights", headers=HEADERS
        ).json()["highlights"] == []
        client.delete(f"/api/jobs/{job['id']}", headers=HEADERS)


def test_provider_failure_returns_friendly_error(monkeypatch):
    """API 出错要变成可读的 400，不能因为没导入 ProviderError 变成 500。"""
    from study_buddy.errors import ProviderError
    from study_buddy.summarizer import OpenAICompatibleProvider

    def boom(*args, **kwargs):
        raise ProviderError("密钥无效或余额不足")

    monkeypatch.setattr(OpenAICompatibleProvider, "list_models", boom)
    monkeypatch.setattr(OpenAICompatibleProvider, "complete", boom)
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        models = client.get("/api/models", headers=HEADERS)
        assert models.status_code == 400
        assert "密钥无效" in models.json()["detail"]

        tested = client.post("/api/config/api/test", headers=HEADERS)
        assert tested.status_code == 400
        assert "密钥无效" in tested.json()["detail"]


def test_rename_job_clears_stale_sequence(tmp_path, monkeypatch):
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    video = tmp_path / "seq.mp4"
    video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        job = client.post(
            "/api/jobs",
            headers=HEADERS,
            json={"source_type": "local", "source_ref": str(video), "title": "1-2 旧标题"},
        ).json()["job"]
        assert job["seq"] == "1-2"
        renamed = client.patch(
            f"/api/jobs/{job['id']}", headers=HEADERS, json={"title": "没有编号的新标题"}
        ).json()["job"]
        assert renamed["seq"] == ""
        # 再改回带编号的标题，章节号要跟着回来
        again = client.patch(
            f"/api/jobs/{job['id']}", headers=HEADERS, json={"title": "3-5 虚拟存储器"}
        ).json()["job"]
        assert again["seq"] == "3-5"
        client.delete(f"/api/jobs/{job['id']}", headers=HEADERS)


def test_wrong_count_rejects_out_of_range_index(tmp_path, monkeypatch):
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    video = tmp_path / "quiz.mp4"
    video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        job = client.post(
            "/api/jobs",
            headers=HEADERS,
            json={"source_type": "local", "source_ref": str(video), "title": "1-2 线程"},
        ).json()["job"]
        # 还没有题目时也不该写计数
        assert client.post(
            f"/api/jobs/{job['id']}/questions/0/wrong", headers=HEADERS
        ).status_code == 400

        application.database.update_job(
            job["id"],
            questions='[{"type": "judge", "question": "q", "answer": "对"}, '
            '{"type": "judge", "question": "q2", "answer": "对"}]',
        )
        assert client.post(
            f"/api/jobs/{job['id']}/questions/1/wrong", headers=HEADERS
        ).status_code == 200
        out_of_range = client.post(
            f"/api/jobs/{job['id']}/questions/99/wrong", headers=HEADERS
        )
        assert out_of_range.status_code == 400
        assert "题号超出范围" in out_of_range.json()["detail"]
        assert application.database.get_question_stats(job["id"]) == {"1": 1}
        client.delete(f"/api/jobs/{job['id']}", headers=HEADERS)


def test_regenerate_questions_reports_provider_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    from study_buddy.errors import ProviderError

    def boom(*args, **kwargs):
        raise ProviderError("模型返回了空内容")

    monkeypatch.setattr(application.summary_service, "generate_questions", boom)
    video = tmp_path / "quiz2.mp4"
    video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        job = client.post(
            "/api/jobs",
            headers=HEADERS,
            json={"source_type": "local", "source_ref": str(video), "title": "1-3 调度"},
        ).json()["job"]
        application.database.update_job(job["id"], status="completed", summary="## 笔记")
        response = client.post(f"/api/jobs/{job['id']}/questions", headers=HEADERS)
        assert response.status_code == 400
        assert "空内容" in response.json()["detail"]
        client.delete(f"/api/jobs/{job['id']}", headers=HEADERS)


def test_point_notes_endpoints_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    video = tmp_path / "point.mp4"
    video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        job = client.post(
            "/api/jobs",
            headers=HEADERS,
            json={"source_type": "local", "source_ref": str(video), "title": "1-2 线程"},
        ).json()["job"]
        url = f"/api/jobs/{job['id']}/point-notes"
        assert client.get(url, headers=HEADERS).json()["notes"] == []

        saved = client.put(
            url,
            headers=HEADERS,
            json={"key": "线程与进程", "content": "线程共享地址空间"},
        )
        assert saved.status_code == 200
        listed = client.get(url, headers=HEADERS).json()["notes"]
        assert [(item["point_key"], item["content"]) for item in listed] == [
            ("线程与进程", "线程共享地址空间")
        ]

        cleared = client.put(url, headers=HEADERS, json={"key": "线程与进程", "content": ""})
        assert cleared.status_code == 200
        assert client.get(url, headers=HEADERS).json()["notes"] == []

        too_long = client.put(
            url, headers=HEADERS, json={"key": "x", "content": "字" * 20001}
        )
        assert too_long.status_code == 422
        assert client.put(
            "/api/jobs/not-a-job/point-notes", headers=HEADERS, json={"key": "x", "content": "y"}
        ).status_code == 404
        client.delete(f"/api/jobs/{job['id']}", headers=HEADERS)


def _create_author(client, name):
    response = client.post("/api/authors", headers=HEADERS, json={"name": name})
    assert response.status_code == 200
    return response.json()["author"]


def test_author_groups_wrap_courses_and_guard_delete():
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        author = _create_author(client, "分组测试-老师")
        listing = client.get("/api/courses", headers=HEADERS).json()
        assert any(item["id"] == author["id"] for item in listing["authors"])

        course = client.post(
            "/api/courses",
            headers=HEADERS,
            json={"name": "分组测试-课程", "author_id": author["id"]},
        ).json()["course"]
        assert course["author_id"] == author["id"]

        # 组里还有课程时不允许删分组
        assert client.delete(f"/api/authors/{author['id']}", headers=HEADERS).status_code == 400

        default_id = client.get("/api/courses", headers=HEADERS).json()["authors"][0]["id"]
        moved = client.patch(
            f"/api/courses/{course['id']}", headers=HEADERS, json={"author_id": default_id}
        )
        assert moved.status_code == 200
        assert moved.json()["course"]["author_id"] == default_id

        assert client.delete(f"/api/authors/{author['id']}", headers=HEADERS).status_code == 200
        client.delete(f"/api/courses/{course['id']}", headers=HEADERS)


def test_author_rename_and_duplicate_creation():
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        author = _create_author(client, "分组测试-重名")
        again = _create_author(client, "分组测试-重名")
        assert author["id"] == again["id"]

        renamed = client.patch(
            f"/api/authors/{author['id']}", headers=HEADERS, json={"name": "分组测试-改名后"}
        )
        assert renamed.status_code == 200
        assert renamed.json()["author"]["name"] == "分组测试-改名后"
        client.delete(f"/api/authors/{author['id']}", headers=HEADERS)


def test_course_rejects_unknown_author():
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        course = client.post(
            "/api/courses", headers=HEADERS, json={"name": "分组测试-野课程"}
        ).json()["course"]
        response = client.patch(
            f"/api/courses/{course['id']}", headers=HEADERS, json={"author_id": "not-exist"}
        )
        assert response.status_code == 400
        client.delete(f"/api/courses/{course['id']}", headers=HEADERS)


def _tiny_png() -> bytes:
    import base64

    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )


def test_point_image_upload_list_and_delete(tmp_path, monkeypatch):
    """「我的理解」的插图：字节直传、按知识点归档、能取回来也能删掉。"""
    monkeypatch.setattr(application.jobs, "_start", lambda *args: None)
    video = tmp_path / "note.mp4"
    video.write_bytes(b"test")
    with TestClient(application.app, base_url="http://127.0.0.1:8765") as client:
        job = client.post(
            "/api/jobs",
            headers=HEADERS,
            json={"source_type": "local", "source_ref": str(video), "title": "笔记"},
        ).json()["job"]
        png = _tiny_png()
        uploaded = client.post(
            f"/api/jobs/{job['id']}/point-images",
            headers={**HEADERS, "Content-Type": "image/png"},
            params={"key": "逻辑地址与物理地址"},
            content=png,
        )
        assert uploaded.status_code == 200
        image = uploaded.json()["image"]
        assert image["mime"] == "image/png"
        assert image["point_key"] == "逻辑地址与物理地址"
        # <img> 发不出自定义头，所以地址必须走不带守卫的 /media
        assert image["url"].startswith("/media/point-images/")
        assert client.get(image["url"]).status_code == 200

        fetched = client.get(
            f"/api/jobs/{job['id']}/point-images/{image['id']}", headers=HEADERS
        )
        assert fetched.status_code == 200
        assert fetched.content == png
        assert fetched.headers["content-type"].startswith("image/png")

        listed = client.get(f"/api/jobs/{job['id']}/point-notes", headers=HEADERS).json()
        assert [item["id"] for item in listed["images"]] == [image["id"]]

        # 不是图片的字节要被挡住，不能靠扩展名混进来
        rejected = client.post(
            f"/api/jobs/{job['id']}/point-images",
            headers={**HEADERS, "Content-Type": "image/png"},
            params={"key": "x"},
            content=b"not an image at all",
        )
        assert rejected.status_code == 415

        # 没带知识点标识就无法归档
        no_key = client.post(
            f"/api/jobs/{job['id']}/point-images",
            headers={**HEADERS, "Content-Type": "image/png"},
            content=png,
        )
        assert no_key.status_code == 400

        removed = client.delete(
            f"/api/jobs/{job['id']}/point-images/{image['id']}", headers=HEADERS
        )
        assert removed.status_code == 200
        assert (
            client.get(
                f"/api/jobs/{job['id']}/point-images/{image['id']}", headers=HEADERS
            ).status_code
            == 404
        )

        # 删任务时目录一起清掉，别在磁盘上留孤儿图
        second = client.post(
            f"/api/jobs/{job['id']}/point-images",
            headers={**HEADERS, "Content-Type": "image/png"},
            params={"key": "x"},
            content=png,
        ).json()["image"]
        folder = application.POINT_IMAGE_DIR / job["id"]
        assert folder.is_dir()
        client.delete(f"/api/jobs/{job['id']}", headers=HEADERS)
        assert not folder.exists()
        assert second["id"]
