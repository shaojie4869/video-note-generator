# 学习视频总结

把一节网课变成一个能直接复习的笔记本：本地转写 → 提取课件画面 → 生成结构化笔记 → 出练习题并记录错题。

单机运行，不需要服务器；视频、转写、笔记全部留在本机。

## 它能做什么

- **输入**：B 站视频链接（支持分 P 多选）或本地视频文件（可一次选多个）
- **批量**：一次勾选多集分 P 或多个本地文件，各自生成一份笔记；后台按本机的 CPU / 内存 / 显卡自动分配并发（转写串行占显卡，下载截帧与模型调用分别限流），排队的任务显示「排队中」
- **转写**：本地 Whisper 模型，可选 CPU 或 NVIDIA GPU 加速，中文字幕式时间戳
- **画面**：按均匀间隔截取课件/板书，交给视觉模型读出其中文字，补进笔记
- **笔记**：按固定结构输出 Markdown —— 本节要解决什么问题、知识地图、知识点详解（四要素）、对比辨析（表格）、易错点、记忆锚点、考点提示、复习自测、时间戳索引
- **划重点**：在笔记里选中文字，会浮出配色条，可标成黄 / 绿 / 蓝 / 粉四种底色；标记按「原文片段 + 位置」存在本机，重新打开笔记仍在，选中已标记的文字还能换色或清除
- **搜索**：左栏搜索框输入知识点，跨全部课程检索笔记正文、课件画面与标题，结果带命中片段与次数，点一条直接跳到对应笔记并定位到原文
- **表格**：对比辨析等 Markdown 表格按真表格渲染（表头、边框、列对齐），窄窗口下表头自动换行、放不下时表格自身横向滚动，不会撑破页面
- **题目**：依据笔记生成练习题（单选/判断/简答/填空），题量按笔记篇幅自动规划（约 2 千字 6 题、8 千字 12 题、1.4 万字 18 题、2 万字以上最多 24 题），默认只显示题干，可展开答案；每题可记录答错次数，按累计次数标出「注意 / 易错 / 重点复习」，并按掌握度排序。出题会按 408 考纲章节加权、优先覆盖笔记里的「考点提示」，并禁止拿老师举例中的数字/配置当考点
- **归档**：笔记自动按课程归组——B 站按分 P / BV、本地按所在目录；识别不出的视频放进「杂项」。左栏按课程浏览，右侧是整门课的笔记索引（按章节号排序），可重命名课程与笔记、把笔记移到别的课程
- **记录**：生成记录按时间列出每次任务的耗时、token 消耗与结果，课程索引里只显示标题
- **导出**：笔记 Markdown、转写文本

## 环境要求

| 项目 | 要求 |
|---|---|
| 系统 | Windows 10 / 11（依赖 Edge WebView2，系统自带） |
| Python | 3.10 – 3.13 |
| 网络 | 首次需下载 Whisper 模型权重（约 480 MB – 1.6 GB） |
| 显卡 | 可选。有 NVIDIA 显卡会明显更快；没有也能跑，走 CPU |
| API | 需要自备一个 OpenAI 兼容接口的 Key（如智谱） |

> 转写、截图、抽取音频都在本机完成，不消耗 API 额度；只有「生成笔记」和「出题目」会调用云端模型。

## 安装

```bash
git clone https://github.com/shaojie4869/video-note-generator.git
cd video-note-generator

python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

启动（推荐，会打开独立应用窗口）：

```bash
.venv\Scripts\pythonw.exe launcher.pyw
```

也可以直接跑服务，然后用浏览器打开 <http://127.0.0.1:8765>：

```bash
.venv\Scripts\python.exe app.py
```

想让桌面/任务栏图标一致（而不是 Python 图标），跑一次：

```bash
.venv\Scripts\python.exe scripts\make_shortcut.py
```

> 这一步会创建桌面和开始菜单快捷方式，并把应用标识（AppUserModelID）与 `assets/icon.ico` 绑定。
> 启动器每次启动也会自动补写这份注册表，所以换目录后重跑一次即可。

## 换一台电脑 / 发给同学

**仓库里只有源码，不包含任何人的本机状态。** `.venv/` 和 `data/` 都在 `.gitignore` 里：`data/` 存的是历史库、转写缓存和配置，`config.json` 里的默认值是 `whisper_device = cpu`、`compute_type = int8`，显卡是启动时现场探测（`study_buddy/hardware.py`），所以**不会继承原作者的高配设置**。

对方拿到代码后按三步走：

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# 环境自检：把「哪一步没配好」直接指出来（只读，不下载模型、不调 API）
.venv\Scripts\python.exe scripts\doctor.py
```

自检会逐项报告：Python 版本与位数、虚拟环境、依赖包、ffmpeg、WebView2 运行时、CPU/内存/显卡、CUDA 是否真的可用、模型下载源与已下载的模型、API 是否已配置、数据目录是否可写。**出问题就把这段输出发回来最快**。

常见症状对照：

| 现象 | 原因与处理 |
|---|---|
| 双击图标没反应、闪退 | 依赖没装全或 Python 版本不对（要 3.10–3.13，推荐 3.12；3.14 部分包还没有预编译轮子）。用命令行跑 `.venv\Scripts\python.exe launcher.pyw` 能看到真实报错 |
| 没有窗口，但浏览器打开了页面 | 缺 WebView2 运行时（Win10 精简版常见）。装一下 Edge WebView2 Runtime 即可，不装也能用浏览器访问 |
| 转写报「本地转写组件未安装」 | `faster-whisper` 没装成功，重跑 `pip install -r requirements.txt` |
| 长时间停在「正在本地转写（首次需下载模型）」 | 在下载模型：`turbo` 约 1.5 GB。默认已指向国内镜像 `hf-mirror.com`，网络差时挂代理再试 |
| 转写正常，笔记一直失败 | 设置页没填 API Key / 余额不足 / 触发限流。限流（429）现在会自动退避重试 |
| 有显卡但转写还是慢 | 没装 `requirements.txt` 里注释掉的 `nvidia-cublas-cu12`、`nvidia-cudnn-cu12`，或不是 N 卡。不影响功能 |
| B 站视频下载失败 | 需要能正常访问 bilibili；链接带分 P 时确认选中了具体那一集 |

> 不要把自己的整个项目文件夹压缩发给别人：那会把 `history.db`（里面是你的笔记和错题）、`data/cache`（可能几十 GB）一起带过去，而且对方还得手动删。直接给仓库地址，或打包时排除 `data/`、`.venv/`。

## 配置

首次启动后点右上角「设置」：

1. **API**：填 Base URL、文本模型、视觉模型、API Key
   智谱示例：`https://open.bigmodel.cn/api/paas/v4`，模型 `glm-5.3-flash`（这个模型同时支持读图和写笔记）
   Key 存进系统凭据管理器（Windows Credential Manager），不写进配置文件
2. **转写**：模型建议 `turbo`（速度与 large 级质量兼顾）；设备选「自动」——有可用 GPU 就走 GPU，否则自动退回 CPU
   **转写线程**填 `0` 即自动（上限 12）。纯 CPU 机器别手动开满逻辑核：混合架构（P 核 + E 核、带超线程）
   上开满会互相抢核，实测 12 线程比 18 线程快 16%，所以自动档也封顶在 12。
3. **画面**：帧间隔与最大帧数。间隔会按视频实际时长自动放宽，保证整节课都有画面

## 数据在哪

所有产物都在 `data/`，删掉即等于清空：

```
data/
├─ history.db          # 历史任务、笔记、题目、错题统计
├─ config.json         # 界面配置（不含 Key）
└─ cache/<任务ID>/     # 音频、截图
```

`data/` 已在 `.gitignore` 中排除，不会被提交。

## 已知限制

- **只支持 B 站和本地文件**。YouTube、抖音、快手没有适配（抖音/快手需要逆向签名，维护成本高，没做）
- **批量任务按阶段排队，不是全部并行**。转写固定一次一集（多点同时跑只会互相抢显卡），下载/截帧和模型调用各有并发上限，具体数字可在「设置 → 运行能力」里看到
- **长视频会慢**。转写是本地算力，40 分钟课程在 RTX 4060 上约 1.7 分钟，纯 CPU 约 10 分钟
- **笔记质量依赖模型**。转写里的同音错字靠提示词纠正，模型不够强时仍会残留
- **不做字幕直拉**。B 站有些视频自带 CC 字幕，本项目一律走本地转写（这是可以改进的点）

## 目录结构

```
app.py                  FastAPI 本地服务与静态页
launcher.pyw            桌面启动器（起服务 + pywebview 窗口 + 任务栏图标）
scripts/
├─ doctor.py            环境自检（换机部署后先跑这个）
├─ make_shortcut.py     创建/修复桌面与开始菜单快捷方式（含任务栏图标标识）
└─ make_round_icon.py   从原图生成圆角图标
study_buddy/
├─ config.py            配置与密钥（keyring）
├─ db.py                SQLite：任务、用量账本、错题统计
├─ jobs.py              任务流水线：下载 → 转写 → 截图 → 笔记 → 出题（按阶段限流）
├─ hardware.py          本机 CPU/内存/显卡探测 → 批量并发策略
├─ app_identity.py      AppUserModelID 与任务栏图标注册
├─ sources.py           B 站解析、音频提取、截帧
├─ transcription.py     faster-whisper 封装（CUDA 探测与回退）
└─ summarizer.py        LLM 调用、提示词、Markdown 解析、题目生成
static/                 前端（原生 HTML/CSS/JS，无框架）
tests/                  pytest
```

## 开发

```bash
.venv\Scripts\python.exe -m pytest tests -q
```

> 改完 Python 代码必须**完全退出应用**再重新打开，只在窗口里刷新不会重新加载后端。
> 只改 `static/` 下的文件时，刷新页面即可。
