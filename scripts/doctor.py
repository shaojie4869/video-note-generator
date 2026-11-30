"""环境自检：换一台电脑部署后跑一次，把「哪一步没配好」直接指出来。

用法（在项目根目录，用项目自己的解释器）：

    .venv\\Scripts\\python.exe scripts\\doctor.py

只读检查，不下载模型、不调用 API、不修改任何配置。
"""

from __future__ import annotations

import importlib
import os
import platform
import struct
import sys
import tempfile
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

OK = "OK  "
WARN = "注意"
FAIL = "失败"

# 缺了就一定用不了 / 少了会少功能的包（模块名, 用途, 发行包名）
PACKAGES = [
    ("fastapi", "Web 服务", "fastapi"),
    ("uvicorn", "Web 服务", "uvicorn"),
    ("httpx", "调用模型接口", "httpx"),
    ("yt_dlp", "下载 B 站视频", "yt-dlp"),
    ("faster_whisper", "本地语音转写", "faster-whisper"),
    ("ctranslate2", "转写推理引擎", "ctranslate2"),
    ("av", "音频解码", "av"),
    ("imageio_ffmpeg", "内置 ffmpeg", "imageio-ffmpeg"),
    ("keyring", "保存 API Key", "keyring"),
    ("webview", "独立应用窗口", "pywebview"),
    ("PIL", "图标与图片", "pillow"),
]


def line(status: str, title: str, detail: str = "") -> None:
    print(f"[{status}] {title}" + (f"：{detail}" if detail else ""))


def check_python() -> bool:
    version = sys.version_info
    arch = "64 位" if struct.calcsize("P") == 8 else "32 位"
    line(OK, "Python", f"{platform.python_version()}（{arch}）{sys.executable}")
    if version < (3, 10):
        line(FAIL, "Python 版本过低", "需要 3.10 及以上，建议 3.12")
        return False
    if version >= (3, 14):
        line(WARN, "Python 版本偏新", "部分依赖还没有 3.14 的预编译包，建议改用 3.12")
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    line(OK if in_venv else WARN, "虚拟环境", "在 .venv 中" if in_venv else "不在 .venv 中，可能装到了全局 Python")
    return True


def package_version(module_name: str, dist_name: str) -> str:
    """有些包（yt-dlp、pywebview）不在模块上挂 __version__，从安装元数据取。"""
    module = sys.modules.get(module_name)
    version = getattr(module, "__version__", "") if module else ""
    if version:
        return str(version)
    try:
        import importlib.metadata as metadata

        return metadata.version(dist_name)
    except Exception:
        return "（版本未知）"


def check_packages() -> list[str]:
    missing: list[str] = []
    for name, purpose, dist in PACKAGES:
        try:
            importlib.import_module(name)
            version = package_version(name, dist)
            line(OK, f"{name:<15}", f"{version}（{purpose}）")
        except Exception as exc:  # 缺包、或装了但 64/32 位不匹配都会落到这里
            missing.append(name)
            line(FAIL, f"{name:<15}", f"导入失败（{purpose}）：{exc}")
    return missing


def check_ffmpeg() -> None:
    try:
        import imageio_ffmpeg

        path = Path(imageio_ffmpeg.get_ffmpeg_exe())
        line(OK if path.exists() else FAIL, "ffmpeg", str(path))
    except Exception as exc:
        line(FAIL, "ffmpeg", f"不可用：{exc}")


def check_webview2() -> None:
    if os.name != "nt":
        line(WARN, "WebView2", "非 Windows，跳过")
        return
    try:
        import winreg

        key = r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
            version = winreg.QueryValueEx(handle, "pv")[0]
        line(OK, "WebView2 运行时", version)
    except OSError:
        line(
            WARN,
            "WebView2 运行时",
            "未检测到独立窗口所需的运行时（Win10 精简版常见）。"
            "不装也能用：启动后会自动退回浏览器打开 http://127.0.0.1:8765",
        )


def check_hardware() -> None:
    try:
        from study_buddy.hardware import profile

        hardware = profile()
        line(OK, "本机算力", hardware.description)
        line(
            OK,
            "并发策略",
            f"下载/截帧 {hardware.prepare_slots} · 转写 {hardware.transcribe_slots} · 出笔记 {hardware.summarize_slots}",
        )
    except Exception as exc:
        line(WARN, "本机算力", f"探测失败：{exc}")


def check_cuda() -> None:
    try:
        from study_buddy.transcription import cuda_available

        if cuda_available():
            line(OK, "CUDA 转写", "可用，设置里设备选「自动」就会走显卡")
        else:
            line(WARN, "CUDA 转写", "不可用，将用 CPU 转写（能跑，只是慢）。需要装 requirements 里注释掉的 nvidia-* 两个包，并确认是 N 卡")
    except Exception as exc:
        line(WARN, "CUDA 转写", f"检测失败：{exc}")


def check_model_source() -> None:
    endpoint = os.environ.get("HF_ENDPOINT") or "https://hf-mirror.com"
    try:
        request = urllib.request.Request(endpoint, method="HEAD")
        with urllib.request.urlopen(request, timeout=6):
            pass
        line(OK, "模型下载源", endpoint)
    except Exception as exc:
        line(WARN, "模型下载源", f"{endpoint} 连不上（{exc}）。首次转写要下模型，可能卡在这里")

    cache = Path.home() / ".cache" / "huggingface" / "hub"
    models = []
    if cache.is_dir():
        models = [item.name for item in cache.iterdir() if item.name.startswith("models--")][:3]
    line(OK if models else WARN, "已下载的转写模型", "、".join(models) if models else f"还没有，首次转写会下载到 {cache}")


def check_config() -> None:
    try:
        from study_buddy.config import DATA_DIR, SettingsManager

        config = SettingsManager().public()
        api = config.get("api", {})
        ready = bool(api.get("base_url") and api.get("model") and api.get("api_configured"))
        line(
            OK if ready else WARN,
            "模型 API",
            f"{api.get('base_url') or '未填地址'} · {api.get('model') or '未填模型'} · "
            + ("已保存 Key" if api.get("api_configured") else "未保存 Key，生成笔记会失败"),
        )
        line(OK, "转写设置", f"{config.get('whisper_model')} / {config.get('whisper_device')} / {config.get('whisper_compute_type')}")

        from study_buddy.transcription import resolve_cpu_threads

        configured = int(config.get("whisper_threads") or 0)
        line(
            OK,
            "转写线程",
            f"{resolve_cpu_threads(configured)} 线程"
            + ("（自动，上限 12）" if configured <= 0 else "（手动指定）"),
        )
        vision = api.get("vision_model") or ""
        line(
            OK if vision else WARN,
            "视觉模型",
            vision or "没填，课件画面会被跳过（不影响笔记正文）",
        )
        probe = DATA_DIR / ".doctor_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        line(OK, "数据目录可写", str(DATA_DIR))
    except Exception as exc:
        line(FAIL, "配置与数据目录", f"{exc}")


def main() -> int:
    print("=" * 62)
    print("学习视频总结 · 环境自检（只读，不会下载模型或调用 API）")
    print("=" * 62)
    if not check_python():
        print("\n先解决 Python 版本，再跑一次。")
        return 1
    print()
    missing = check_packages()
    print()
    check_ffmpeg()
    check_webview2()
    check_hardware()
    check_cuda()
    check_model_source()
    check_config()

    print("\n" + "=" * 62)
    if missing:
        print("结论：依赖没装全 ——", "、".join(missing))
        print("处理：在项目根目录执行  .venv\\Scripts\\python.exe -m pip install -r requirements.txt")
        return 1
    print("结论：依赖齐全。若仍无法使用，重点看上面标「注意」的几项，")
    print("      以及设置页里的 API Key 是否已保存（生成笔记必须联网调模型）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
