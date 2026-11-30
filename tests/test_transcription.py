import pytest

from study_buddy.transcription import MAX_CPU_THREADS, resolve_cpu_threads


@pytest.mark.parametrize(
    "cores, expected",
    [(2, 2), (4, 4), (8, 8), (14, 12), (18, 12), (32, 12)],
)
def test_auto_threads_cap_at_12(monkeypatch, cores, expected):
    """自动档必须封顶：混合架构机器开满逻辑核反而更慢（实测 18 线程慢于 12 线程）。"""
    monkeypatch.setattr("os.cpu_count", lambda: cores)
    assert resolve_cpu_threads(0) == expected
    assert resolve_cpu_threads(None) == expected


def test_explicit_threads_win(monkeypatch):
    monkeypatch.setattr("os.cpu_count", lambda: 18)
    assert resolve_cpu_threads(8) == 8
    assert resolve_cpu_threads(1) == 1


def test_threads_are_clamped(monkeypatch):
    monkeypatch.setattr("os.cpu_count", lambda: 18)
    assert resolve_cpu_threads(999) == 64
    assert resolve_cpu_threads(-5) == MAX_CPU_THREADS


def test_cpu_count_unknown_falls_back(monkeypatch):
    monkeypatch.setattr("os.cpu_count", lambda: None)
    assert resolve_cpu_threads(0) == 4
