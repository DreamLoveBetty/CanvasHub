# 后端模块边界与运行约定

## 定位

保持个人/小团队、自包含、单机低维护的生产工具定位。本轮是代码组织重构：
不更换 HTTP 框架、数据库、部署模型，不引入微服务、消息队列或新的运行依赖。
前端仍消费已有 API；本轮不做 Canvas 拆分、Provider 协议重设计或计算进程池改造。

## 分层

```mermaid
flowchart TD
  UI[Desktop / Telegram Mini App / Skill] --> HTTP[RequestHandler：既有鉴权、路径和方法分发]
  HTTP --> R[routes：领域 HTTP 适配器]
  R --> S[services：任务、资产和生成编排]
  S --> P[现有 Provider / 本地组件 / ComfyUI]
  S --> DB[现有 SQLite / JSONL / 元数据存储]
  P --> A[既有归档 / PPT·PSD 成品 / 提示词 sidecar]
  A --> TG[既有 Telegram sendDocument 原文件投递]
  DB --> Q[状态 / 运行记录 / 事件 / 历史 / 资产查询]
  A --> Q
  Q --> UI
  BOOT[server_lifecycle：初始化、恢复和监听] --> HTTP
```

- 根目录启动入口、watchdog、launchd、Electron 和 Docker 的原有运行方式不变。
- `backend/server.py` 是组合入口：保留原函数名/方法名、默认参数和显式依赖绑定。
- `backend/routes/` 处理参数、响应和原有 HTTP 异常边界。
- `backend/services/` 承担领域策略和业务编排；不反向导入 `backend.server`。
- Provider、数据库和文件存储模块仍拥有各自的实现，没有移入通用上下文对象。

## 模块索引

| 领域 | HTTP 模块 | 主要服务模块 |
| --- | --- | --- |
| 资产、候选集、历史 | `asset_*_routes`、`history_routes`、`asset_maintenance_routes` | `asset_files`、`asset_delete`、`asset_undo`、`asset_health`、`history_*`、`generation_timing`（统一总用时与本地分段耗时公开契约） |
| 图片、视频、归档资源 | `media_routes` | `media_lookup`、`image_import`、`archive_sidecars`、`archive_video` |
| 资产库音频 | `routes/archive_audio_routes.py`（`GET /api/assets/audio`、`GET /api/assets/audio/file`、`GET /api/assets/audio/peaks`、`POST /api/assets/audio/delete`） | `services/archive_audio.py`：生成歌曲在 `<归档目录>/audio/YYYY-MM-DD/`，旁附 `.txt` 提示词、Obsidian `.md`（`type: audio_prompt`）、`.json` 元数据与 `.abc` 乐谱；标准库读取 FLAC/WAV 时长；系统 FFmpeg 计算 64 段响度波形（`peaks`）存入 `.json` 侧车，旧歌曲经 `peaks` 端点按需补算一次；删除连同侧车移入废纸篓并写入共享删除日志，经 `/api/assets/undo-delete` 撤销。图片索引与视频扫描跳过 `audio/` 子树。`server.py` 把 `AudioArchive.publish` 作为端口注入 `AudioService` |
| 视频节点本地上传 | `routes/video_upload_routes.py`（`POST /api/video/upload`） | `services/video_upload.py`：文件头识别 MP4/MOV/WebM（≤ 200 MiB）、写入当天归档目录 `video_upload_<时间>_<sha12>.<扩展名>`（同日同内容复用）、ffprobe 读尺寸/帧率/时长，读不出画面即删除；由 `/video/` 提供，资产库归为「导入素材」，下游视频节点按归档视频接受 |
| 姿态识别多人追踪 | `pose_capture/comotion.py`、`comotion_pose.py`（worker 内） | 可选的 CoMotion：影片人物轨迹（代替 YOLOX + ByteTrack）与 GEM-X 起始姿态（SMPL→SOMA）；固定 `ml-comotion` `04b035a`，模型与 SMPL 逐一校验；需 MPS；`install.py --comotion-only` 补装，`requirements-comotion-py314.txt` 单独校验；状态 `modes.comotion`；失败或没人时退回侦测器 |
| 姿态识别影像证据 | `pose_capture/evidence.py`（worker 内） | 可选的 SAM 3D Body：手臂深度与手指形状；骨干放 MPS、其余 CPU；固定 sam-3d-body `b5c765a` 与 DINOv3 `6876159a`，权重来自 `nvidia/GEM-X` 固定版本；`install.py --evidence-only` 补装，`requirements-evidence-py314.txt` 单独校验；状态 `modes.evidence` |
| 排版、字体、成品读取与操作 | `layout_routes`、`editable_routes` | `layout_publish`；沿用原草稿与成品存储 |
| 鉴权、设置、运行诊断 | `auth_routes`、`system_routes` | `auth_policy`、`system_settings` |
| 模型与账号管理 | `provider_account_routes` | `provider_accounts` |
| 提示词与远程素材 | `prompt_routes`、`remote_source_routes` | `prompt_presets`、`prompt_enrichment`、`prompt_pe`、`prompt_video`（校验浏览器均匀抽取的 12–24 帧，按 8 帧分批理解并缓存文本摘要）；`prompt_skill_client` 的纯规则见下方；沿用原 Pinterest/同步实现 |
| Agent、工作流文件 | `agent_routes` | 沿用原 Agent runtime/store |
| 状态、重试、批次、并发 | `task_routes`（含 `GET /api/tasks/runtime_recent`）、`task_control_routes` | `task_tracking`、`runtime_tasks`（按服务启动周期聚合运行中与最近完成任务，不依赖画布节点）、`task_retry`、`task_batch`、`task_execution` |
| GPT 图片、编辑、PPT/PSD | `gpt_generation_routes` | `gpt_generation`、`editable_generation` |
| Google 生成与编辑 | `google_generation_routes` | `google_generation`、`telegram_notifications` |
| 路由容灾、参数和进度 | 经已有生成入口 | `provider_routing`、`provider_errors`、`generation_policy`、`generation_progress` |
| 放大、H3 提示词编译、ComfyUI | `runtime_generation_routes` | `upscale_generation`、`comfy_workflows`、`comfy_gateway`、`comfy_transport`、`comfy_generation`、`comfy_video`、`comfy_audio`、`comfy_workflow_tags`、`comfy_workflow_switches`、`comfy_object_info` |
| ComfyUI 视频/音频源上传 | `routes/comfy_video_routes.py`（`POST /api/comfy/upload_video`、`POST /api/comfy/upload_audio`） | `services/comfy_video.py`：文件头识别 MP4/MOV/WebM（≤ 200 MiB）；`services/comfy_audio.py`：文件头识别 MP3/WAV/FLAC/OGG/M4A（≤ 50 MiB）。都转存到 ComfyUI 输入目录（`/upload/image`），只回传输入名；`/api/comfy/run` 的 `videos`/`audios` 只接受这种输入名 |
| 扩展宿主 | `local_extensions.py`（`extensions/<id>/plugin.py` 与 `local_extensions/<id>/plugin.py`、`CANVASHUB_DISABLE_LOCAL_EXTENSIONS`） | 按目录发现并装配受跟踪内置扩展（`/ext/*`）与未跟踪本机可选扩展（`/local-ext/*`，环境变量可关闭）：`register_router`（GET/POST/DELETE/PATCH/PUT）、`register_startup_hook`（启动恢复）、`register_task_meta`（运行时任务元数据）、`register_local_image_memory` / `release_other_local_image_memory`（本地显存协作）、只读与任务回调端口、`call_prompt_model`（画布 LLM API）、视频来源存储、资产标签与 `desktop.html` 占位符静态资源注入；核心仓不硬编码任何具体扩展 |
| Ideogram 4.6 MLX（内置扩展） | `extensions/ideogram46/`（`/api/ideogram46/{status,bind-models,unload,upload,magic-prompt,generate,cancel}`） | `ideogram46_ext/` 纯 MLX BF16 生图（官方 12 步、无步间缓存、编辑默认 `diff_snapback` 局部保真）；复用共享 `.venv` 常驻子进程，持 `.local-inference.lock` 与显存独占互斥；Magic Prompt 在申请本地锁前经宿主 `call_prompt_model` 调用画布现有 LLM API；权重默认位于 `components/ideogram46/models/`，归档写入 `.txt` 与 `.ideogram46.json` 侧车并支持无压缩 Telegram `sendDocument` 投递 |
| 视频剪辑（抽帧、场景候选、分离音频、合成） | `routes/video_edit_routes.py`（`/api/video_edit/{status,probe,preview_frame,filmstrip,submit,job,cancel,compose,compose_check,compose_recipe,subtitle_fonts,music_beats,transcribe}`） | `video_edit/` 只调系统 FFmpeg/ffprobe：按帧号精确抽帧（含 VFR）、`scdet` 场景候选、首条音轨复制或转 FLAC、多段按帧裁切拼接加配乐的合成；来源只接受画布已在播放的 `/video/`、ReShot 及已注册扩展视频存储产物 URL，由 `server.py` 注入对应领域的解析器；帧进当日归档（provider `video_frame`），音轨经 `AudioArchive.publish_file` 进音频归档；抽帧等短任务仅存内存，合成任务持久化在 `data/video-edit/jobs.sqlite3`、独立线程渲染，成片带 `.json` 配方；自动字幕（`transcribe`）只渲染片段原声给 ASR 端口，返回可编辑字幕草稿，任务仅存内存；`music_beats` 用 FFmpeg 分频能量检测配乐节拍（纯 Python，按内容摘要缓存）；见 `video_edit/README.md` |
| 语音识别（自动字幕） | `routes/asr_routes.py`（`GET /api/asr/status`、`POST /api/asr/prepare`） | `asr/` Qwen3-ASR 1.7B + ForcedAligner，独立 Python 3.12 venv（`components/asr/`，哈希锁定、`--no-deps`）；模型优先 ModelScope 直连下载并校验 sha256；每次识别是一次性子进程，持共享 `.local-inference.lock`，结束即释放内存；识别本身只经 video_edit 调用端口；见 `asr/README.md` |
| 视频理解（WeMM-Video） | `routes/video_understand_routes.py`（`/api/video_understand/{status,prepare,submit,job,cancel,artifact}`） | `video_understand/` WeMM-Video 35B-A3B MLX 6-bit（支持 CLI `--model-dir` 只读绑定 4/6/8-bit），独立 Python 3.12 venv（`components/video-understand/`，哈希锁定、`--no-deps`、无 PyTorch）；复用 `SourceResolver` 解析画布视频；每次分析是一次性子进程，持共享 `.local-inference.lock` 与 `before_load` 卸载，结束即释放内存；输出 Markdown/文本给画布 `text` 节点；见 `video_understand/README.md` |
| 姿态识别（GEM-X 精简版） | `routes/pose_capture_routes.py` | `pose_capture/` 固定 GEM-X 源码与模型、常驻 CPU worker（照片识别）、场景转换（重力、机位、地面）、视频识别（`video.py`，CoreML 加速在 `accel.py`）、识别体型 GLB（`bodies.py`）、任务队列；HTTP 进程不导入推理依赖；见 `pose_capture/README.md` |
| Kandinsky SR 2.0 图像超分 | `routes/kandinsky_sr_routes.py`（`/api/kandinsky_sr/{status,prepare,run}`） | `kandinsky_sr/` Apple Silicon 纯 MLX 2x/4x 单步扩散图像超分（复用共享 `.venv` + 固定 `vanch007/mlx-kandinsky-imagesr-2` 源码，无 PyTorch 兜底，兼容现有 `kandinskylab/Kandinsky-ImageSR-2.0` 与 MLX 本地权重目录）；每次超分是一次性 MLX 子进程，持共享 `.local-inference.lock` 与 `before_load` 卸载，经 `EnhancementEngine` 归档与 Telegram `sendDocument` 投递；见 `kandinsky_sr/README.md` |
| 姿态参考（SOMA 人偶） | `routes/pose_routes.py` | `pose_scene/` 固定 SOMA 与 Anny 资产、安装时子进程生成中性 / 女性 / 男性人偶 GLB、姿态视频 ffmpeg 编码（`video_export.py`，成品进图片归档）、导出图与场景快照存放；不依赖识别、图像 Provider 或其他本地模型；见 `pose_scene/README.md` |
| 绘栾图像/视频 | `routes/cyimg_routes.py` | `provider_cyimg.py` 对接官方 API 与动态目录；`services/cyimg_generation.py` 校验、任务恢复、轮询、原件归档和 Telegram 投递 |
| EasyColab MiniMax H3 图像/视频 | `routes/easycolab_h3_routes.py`（`/api/easycolab_h3/{catalog,upload,download_model,load_model,unload_model,submit}`） | `provider_easycolab_h3.py` 对接 EasyColab `/minimax_api/*`（含 `download_model`、`load_model`、`unload_model`）与 4 款 H3 模型目录（10Eros-Max / Sulphur-3 / MiniMax-H3 / H3-Image 4K）；`services/easycolab_h3_generation.py` 负责参考图/音频暂存、按模型顺序采集 `model_states`（带 TTL 缓存，规避云端 `SELECTED_MODEL_ID` 竞态）、云端下载/加载活动保活、提交时自动先下载缺失权重再加载显存（`stage="downloading_model"` → `"loading_model"`）、轮询、归档与 Telegram 原文件投递 |
| Google Colab 云端算力直连 | `routes/colab_runtime_routes.py`（`/api/colab/{status,oauth/*,accounts/*,runtime/*}`） | `colab_runtime/`（`sdk.py`、`accounts.py`、`deployer.py`、`keepalive.py`、`manager.py`、`assets.lock.json`、`requirements.txt`）：可选懒加载根 `.venv` 的 `google-colab-cli==0.7.5`（禁用全局状态，支持 `~/.config/colab-cli/` 只读导入）；隔离 OAuth 凭据库 `data/colab_runtime/accounts/`（`0600`）；固定 SHA256 校验缓存 `vanch007/easycolab` `8a08b3bd`；临时文件注入 32 字节随机 Basic Auth 密码拉起云端推理服务（无系统 `nginx` 时 `_canvashub_launcher.py` 内置标准库 `asyncio` 鉴权反向代理 `_python_authenticated_ingress`，跳过 `apt-get` 阻塞；`pip` 优先 `uv`，隧道优先 Gradio 失败回退 `cloudflared` HTTP/2）及实时日志看门狗；WebSocket 长连接保活、无损探测恢复、闲置自动 `unassign` 与多账号竞速抢卡；`server.py` 经 `_get_effective_easycolab_config()` 接管直连通道，同时保留手动地址/`active_session.json` 兼容 |
| Krea 2 本地图像 | `routes/krea2_routes.py` | `krea2/` 固定源码/模型准备、内容寻址 LoRA、Base 模型目录与离线量化转换、串行队列、共享 `.venv` 子进程与归档；见 `krea2/README.md` |
| Qwen 2.1 本地图像 | `routes/qwen21_routes.py` | `qwen21/` 独立固定源码/模型、文生图与有序多参考编辑、按版本/秩选择 Viggle 且步数可调、普通 LoRA、Base 转换/发布；共享 `.venv` 与本地加速器租约；`negative_prompt` 仅标准预设且 CFG > 1 生效；见 `qwen21/README.md` |
| MOSS 本地图像 | `routes/moss_routes.py` | `moss/` 独立 venv、只读权重绑定、Layout/分镜编译、第三方 LoRA 规范化、整图与切图归档；可选 `negative_prompt`（两种预设都经 CFG 分支读取，计入 token 预算，写入 sidecar）；MLX 只在 worker 内 |
| 本地图像公共设施 | `routes/local_image_routes.py` | `local_image/` 无架构依赖的进程监督、FP8 解码、原子权重保存、LoRA 文件库、任务队列、原件归档；不反向依赖 Krea/Qwen |
| 共享 LoRA 资料库 | `routes/lora_library_routes.py` | `lora_library/` 内容寻址资料、人工覆盖、示例图与独立 Civitai 补全；只通过注入端口访问模型目录，不依赖推理环境；见 `lora_library/README.md` |
| HTTP 公共响应、启动 | `http_responses` | `server_lifecycle` |

### 提示词客户端（`prompt_skill_client`）

`backend/prompt_skill_client.py` 拥有 Provider/模型选择、GPT OAuth 与 OpenAI 兼容调用、Codex → ChatGPT 账号池 fallback、generic-19 结果缓存、环境变量调参常量（及直接读取它们的函数）和全部公开入口（对话、润色、改写、素材块拆分、图片/视频分析）。入口调用的纯规则在 `services/` 下，不做网络/文件/设置/环境变量访问，依赖方向单向：

- `prompt_text_rules`：提示关键词与安全约束短语、M0–M14 公式模块推断与守卫、JSON/代码块清理、润色与风格提取结果整理。
- `prompt_adapter_rules`（依赖 text）：任务类型分类、风险评分、替换表、结构化兜底提示与安全改写输出清理；公开 `analyze_prompt_adapter`。
- `prompt_image_analysis_rules`（依赖 text）：图片分析 JSON 的类型标记、风格区域、主体/叠加元素、文字区域、占位槽位和中文主提示/负面提示整理。
- `prompt_block_rules`（依赖 text、image_analysis）：素材块主类型推断、模板与模块表（导入时由提示词库模板填充）、generic-19 锚点/约束/体型/质量/合并规则及图片分析拆块；公开 `generic_19_prompt_block_split_rule`。

原 `prompt_skill_client.<name>` 导入仍有效（入口用到的名称、公开名称和回归测试直接读取的私有名称均从原模块再导出）。测试替换点（`_choose_model`、`_call_prompt_provider`、`chat_chatgpt_pool`、调参常量等）都留在原模块，替换仍然生效。

文本节点扩展共用鉴权后的 `POST /api/prompt/pe`（`text`、`profile`）。三个规则分别加载 `prompt_skills/moss_caption.md`、`prompt_skills/qwen_t2i.md`、`prompt_skills/h3_image_t2i.md`，统一通过 `call_prompt_model` 使用设置中的提示词 LLM、推理强度及已有账号池回退，不使用通用生图润色模板。确认应用后写入普通文本，生成只消费 `prompt`；归档和 Telegram `sendDocument` 不变。

两套规则按各自官方文生图方式编写：[MOSS Caption](https://github.com/OpenMOSS/MOSS-Image/blob/main/skills/moss-image-prompt-enhancer/SKILL.md) 按画面类型和复杂度决定篇幅，复杂场景允许多段；[Qwen-Image 2.1 T2I](https://github.com/QwenLM/Qwen-Image-2.1/blob/main/prompt_rewrite/prompts/system_prompt_t2i.txt) 按构图次序写一段英文，常规详细场景目标约 400–500 词，刻意留白的画面可以更短。两者要求画内文字原样保留，只返回正向描述，不接管画幅或生成参数。

H3 Image 规则参考 [公开文生图任务提示词](https://huggingface.co/MiniMaxAI/MiniMax-H3-Image-PE/blob/main/prompt/t2i/task_prompt.txt) 编写，由项目已有的 LLM 执行，不请求 MiniMax PE、不需要独立密钥。LLM 返回 `expanded_caption` 和 `aspect_ratio`；只有前者写入文本，可用的比例只在预览里提示。

独立 PE 节点已退役。为兼容尚未刷新的客户端，保留旧版 `GET /api/prompt/pe` 的配置键及生成接口的可选 `prompt_pe` 快照契约；历史和归档里的快照继续能读取。MOSS / Qwen 规则变化时再递增 `prompt_pe.RULESET_VERSION`。

## 保留的兼容边界

绘栾使用独立 `/api/cyimg/catalog|upload|submit` 鉴权路由；`server.py` 只装配服务/路由，任务状态继续复用 `/api/status/<id>` 和历史。Key 只在服务端设置中保存。目录按 `shizhuang` 图像及 `i2v`、`seedance`、`Minimax` 视频配置动态枚举渠道与模型，不把列表写死到前端；百分比费率不伪装成固定积分估价。远程任务 ID 持久化后，重启恢复只继续查询，绝不重放不确定的付费 POST。图像与视频原件保存到配置的逐日归档目录并写 `.txt` 提示词 sidecar；可选 Telegram 仍使用 `sendDocument`。这条线路不参与 Codex/账号池 fallback。

1. **有序路由不改写。** 精确路由仍使用原 `ProtectedRouter`；其余前缀、别名、鉴权顺序和静态回退保留在 `RequestHandler.do_*`。不添加尾斜杠归一化、二次解码、统一 405 或新 API。
2. **依赖逐次显式注入。** 原调用点和测试替换点仍有效；服务不通过 `globals()`、反向导入、动态属性代理或大型 Mixin 查找服务器状态。
3. **进程状态留在组合入口。** 登录状态、锁、缓存、批次控制和 semaphore 不复制到领域模块。保存设置后由 `_reload_auth_state()` 更新原进程鉴权变量，保留旧的更新顺序和失败边界。
4. **小型兼容适配器不是待拆业务单体。** Agent 删除的短 HTTP 适配器、放大进度回调、状态响应的旧 progress 默认值，以及 NDJSON 起始响应头保留在入口；复杂业务已独立。保留它们也避免破坏既有源码契约测试。
5. **默认参数和调用协议不变。** 两个依赖模块常量的 Google 默认值仍由旧入口绑定，再明确传给服务；任意 `**extra` 作为独立映射转发，避免与依赖关键字冲突。静态方法与生成器协议保留。
6. **不追求入口低于 500 行。** 入口仍包含导入、常量、显式装配和有序分发；不能用隐藏依赖或整体搬家换取表面行数下降。

## 生成与运行规则

- 保留 Codex → 账号池的现有 fallback 规则、错误详情、取消判定和事件记录；不新增提供商尝试或改变重试次数。
- PSD 可使用 Codex/第三方的原生图片能力，也保留账号池线路与原有托底；PPT 仍按现有规则走账号池。
- 保留任务 ID/Run ID、状态、已产生图片、归档目录、提示词 sidecar 和成品 manifest 的格式与写入顺序。
- Telegram 沿用 `sendDocument`，关闭发送和发送失败仍采用原有状态语义，不将保存成功误当作上游失败重做。
- 生成线程的 slot 获取、释放与异常边界由 `task_execution` 维护，process-owned semaphore 仍由原启动入口初始化。
- 高清放大继续使用已有独立组件；主 `.venv` 不含 Torch 不代表组件不可用。验收必须使用实际服务解释器及真实 worker。
- 启动的 DB 初始化、遗留任务处理、Agent 恢复、目录准备和监听顺序保持原样；新模块不会在 import 时额外启动服务。

### ComfyUI 任务通道

- `runtime_generation_routes` 仍只负责工作流准备、上传和 `POST /prompt`，并为每次提交生成独立 `client_id`；浏览器继续消费本地统一任务接口，不直接连接局域网 ComfyUI。
- `comfy_transport` 只维护 `ws(s)://<comfy>/ws?clientId=...` 事件通道，过滤其他任务事件、忽略二进制预览帧，并把执行/节点进度投影到已有任务状态。
- `comfy_gateway` 的 `/history/{prompt_id}` 仍是最终结果与错误事实来源，`/view` 仍负责结果字节下载；WebSocket 握手后会立即对账以关闭提交竞态，运行中仅保留 15 秒稀疏 history 看门狗，终态仍须对账再归档。
- WebSocket 组件缺失、握手失败或中途断开时，`comfy_generation` 自动回退到原 history 轮询，不更改前端 API、任务 ID、归档、sidecar 或 Telegram 原文件发送语义。
- 视频工作流由 `comfy_video` 按节点类型自动识别：含 SaveVideo / SaveWEBM / VHS_VideoCombine 为视频输出（`output_kind=video`），含 LoadVideo / VHS_LoadVideo 或 `{{VIDEO}}`、`{{VIDEO_n}}` 为接受视频（`accepts_video`、`max_videos`）；目录设置可覆盖。视频任务仍是 `comfy` 类型，以 `params.comfy_output_kind=video` 区分：只收集 `images`/`gifs`/`videos` 中的 MP4/WebM/MOV/M4V，归档、sidecar、`sendDocument` 原文件发送不变，跳过缩略图并以 ffprobe 写回尺寸/帧率/时长；状态与历史接口按视频任务返回 `video_paths`（`/video/<归档名>`）与 `video_metadata`。图片工作流路径不变。
- 工作流作者可在节点标题写标记声明画布输入（`comfy_workflow_tags`，API 格式导出保留 `_meta.title`，ComfyUI 组会丢失故不用组）：`[提示词]`、`[负面]`、`[尺寸]`、`[参考图]`/`[参考图N]`、`[视频]`/`[参考视频N]`、`[参数]`，繁体、英文（prompt/negative/size/image/video/param）与全角 `【】` 同样有效。任一节点带标记即进入严格模式：只写入被标记节点（`{{...}}` token 仍照常替换），未标记的宽高、`prompt` 字段、LoadImage、视频加载器一律不动；参数只列 `[参数]` 节点与 `[负面]` 文本。目录据此返回 `tag_mode`、`default_prompt`（提示词节点原文，前端显示并在未接文本时作为提示词）、`size_editable`（无 `[尺寸]` 节点且无宽高 token 时前端锁定尺寸）与 `tag_warnings`；`accepts_*`、`max_images`/`max_videos` 默认按标记推导，目录设置仍可覆盖。无标记的工作流维持原自动识别。图片/视频标记按序成为 `input_slots`（`image:N`、`video:N`）；带标记的工作流在 `/api/comfy/run` 中 `images`/`videos` 按槽位传入，空字符串表示该槽沿用工作流原值（不再强制至少一张图或一段视频，也不再重复填充最后一张）。`negative_prompt` 仅在目录 `accepts_negative`（有 `[负面]` 标记）时写入 `[负面]` 节点并优先于参数覆盖，同时记录到任务 `params.negative_prompt` 与归档 sidecar。
- `[参考音频N]` 标记 LoadAudio 节点（`audio:N` 槽位，`accepts_audio`/`max_audios`）。带标记的工作流每次运行都重抽 RandomNoise / KSampler 等种子（API 导出会冻结 UI 的「生成后随机」），只有标为 `[参数]` 且值不为 -1 的种子保持固定；实际种子写入任务参数与 sidecar。不认识的方括号标记会进 `tag_warnings`。
- 可切换工作流（`comfy_workflow_switches`，目录 `switchable`）：作者把所有开关打开后导出 API，并标记 `[分支:名称]`（互斥的一采分支，自动模式下接了素材走有素材输入的分支，否则走另一支）、`[开关:名称]`（可关闭的节点，通常是二采输出）、`[选项:组名]`（同组择一，标题其余文字为选项名）与 `[输出]`（正式结果；存在时其他未标记输出被删掉）。开关以 `switch:*` 参数出现在参数列表，`/api/comfy/run` 的 `workflow_parameters` 带回选择。提交前裁剪：被删节点连带删掉消费它的节点，rgthree Any Switch 只去掉失效输入；空素材槽只断开连线（不再沿用工作流原图）；最后删掉所有输出都到达不了的节点，确保未选的分支不会执行。
- 下拉选项（`comfy_object_info.ComfyOptionLookup`）：API 导出只保留下拉框的当前值，参数提取时按节点类向 ComfyUI `/object_info/<class>` 查 COMBO 选项（每类内存缓存 10 分钟、单次超时 ≤ 3 秒，并持久化至 `APP_DATA_DIR/data/comfy/object_info_cache.json`；查询失败时整台主机跳过 60 秒，优先回退到已持久化的已知选项，从未缓存过才退回文本框；主机恢复在线后自动刷新）。有选项的字符串参数变成 `select`，当前值不在选项里时放在第一项。
- 导出错位修正（`comfy_object_info.repair_invalid_choices`）：ComfyUI「导出 (API)」遇到动态/进阶控件时会把值写进错误的输入（如 CreateVideo `chroma_subsampling: "none"`）。`/api/comfy/run` 在准备好工作流、提交 `/prompt` 前，把不在 COMBO 选项里的字符串值换成该输入的默认值，记入任务参数 `comfy_input_repairs` 并打日志。文件类下拉（上传素材、模型列表，按上传标记或文件名样式识别）、数字/布尔值、未替换的 `{{TOKEN}}` 不改；ComfyUI 查询失败时不修正。
- 提交被拒（`comfy_gateway.ComfyPromptRejected`）：ComfyUI `/prompt` 回 400 且带验证报告时，`/api/comfy/run` 以 400 返回逐节点原因（`#节点 标题 · 输入名：详情`，最多 6 条），不再只有「400 Bad Request」。

## 验收与回退

- 自动验收报告与逐批快照在本地忽略目录 `output/backend-modularization-validation/`，不属于发布依赖。
- 验收包含：当前工作区跟踪测试、原专项测试、模块绑定/行为契约、AST 迁移核对、隔离 HTTP 生成/成品链路、真实放大 worker 和空闲重启后的只读比对。
- Provider 网络结果在隔离链路中使用固定样本；PPT/PDF 预览、PSD 图层/ZIP 校验、归档、下载及 sendDocument 字节比较在本地实际执行。没有真实模型付费调用或 Telegram 投递。
- 所有写测试使用临时/报告目录中的任务、库和文件。真实资产不用于删除、撤销、清理、写设置或生成测试。
- 回退使用该批及之前的本地快照/差异，并按原服务空闲重启流程加载；不要重置整个工作区或覆盖用户已有改动。
- 新的回归测试保持在本地 `tests/`，默认不暂存、不提交；不得把配置秘密、运行数据库和测试产物加入版本控制。

本轮没有顺带统一历史异常状态或修复原有功能缺陷。已观察到的旧问题和最终手动测试边界以验收报告为准。

## Change2Pro 图片协议适配（2026-09-13）

- `provider_change2pro.py` 是无状态契约层：只识别 `api.change2pro.com` 的已知根/兼容入口；Google 使用原生 `generationConfig.imageConfig`，4K 生成与参考图编辑使用真正 `streamGenerateContent?alt=sse`。GPT 只校准已知 `/v1/images/*` 到文档 `/images/*`；其他域名、未知自定义路径不改。
- `gemini_image_response.py` 独立负责增量 JSON/SSE 解码与完整图片提取。遍历所有 candidate/part，支持跨块和多行事件；不会将前置文字当成整次出图失败；完整图片到达即结束，不等待连接 EOF。
- 装配方向：`api_client` / `provider_third_party_image` → 协议模块；`api_client` → Gemini 解码器。配置/会话仍属于客户端，任务状态仍属于现有服务；没有新全局状态、HTTP API、框架或进程。模块按普通 Python import 加载，不做启动时联网。
- Google Change2Pro 使用请求级 `x-goog-api-key`，模型保留用户所选 ID；只有明确模型不可用时允许既有别名适配。对连接中断/超时/5xx 不自动重放 POST，不自动回退 chat；其他供应商重试和 Codex→账号池 fallback 不变。该项是上述重构时“保持重试次数”的后续定向修正。
- `google_generation` 将实际尺寸、请求尺寸和协议元数据写入已有任务参数/事件；不符时保留原图与提示词 sidecar 并显示提示，不拉伸/缩放伪造 4K，不再次生成扣费。Telegram 仍发送原文件。
- 离线专项位于本地 ignored `tests/test_change2pro_adaptation_local.py`，报告位于 `output/change2pro-adaptation-20260913/`；无付费探测。

## Google OAuth 独立账号池（2026-09-14）

- `routes/google_pool_routes.py` 只适配受保护的 `/api/google-pool/*` 管理请求，`services/google_pool.py` 接收宿主注入的共享 sidecar URL / 本地认证；不读取或持有 GPT 账号。
- `provider_google_pool.py` 将既有图像任务转换为 Gemini native SSE，返回原图 bytes 和请求/实际模型元数据。`gemini_image_response.py` 增加可选 `on_document` 观察接口，原图片解码语义不变。
- `server.py` 仅装配 client/provider/router；`google_generation` 和 `task_batch` 负责选路和旧归档/投递流程，参数为 `google_provider_route`，默认 `third_party`，显式 `google_pool` 不落入 GPT fallback。
- `sidecars/account_service.py` 组合原 GPT app 与 `sidecars/google_pool`；后者具有独立 DB、OAuth、HTTP 适配和调度。完整配置、API、启动次序和取消语义见 `sidecars/google_pool/README.md`。冻结运行时已补 hidden imports，实际发布仍需重新打包。

## Independent music/audio domain

`audio/` owns the mlx-Yue request contract, serial jobs, local source assets, immutable
artifacts, a separate inference process using the shared main Python 3.14 environment,
a pinned optional dependency profile and native ABC helper. `routes/audio_routes.py` is the
only HTTP adapter; server assembly injects `APP_DATA_DIR` and an `AudioRuntime`. There are
no dependencies on image generation, image task state or account-pool services. See
`audio/README.md` for exact endpoints, installation, persistence and verification limits.

## Independent Krea 2 MLX domain

`krea2/` shares CanvasHub's main Python 3.14 virtual environment but keeps all MLX
imports inside a supervised child process. The upstream Krea source and the mflux
adapter are pinned source trees rather than installed distributions, so their stale
`mlx<0.32` metadata cannot downgrade the existing `mlx==0.32.2` / mlx-Yue profile.
`routes/krea2_routes.py` owns the authenticated transport; `Krea2Service` owns the
bounded serial queue, task DB projection, uploads, LoRA identities, custom Base
model catalog and archive; the conversion service/worker own strict local
checkpoint inspection, quantization and atomic publication;
`Krea2Runtime` owns worker lifecycle and the neutral local accelerator lease.
Both inference and conversion are offline and share that lease with YuE and the
other Mac-local domains. The pinned safety classifier is optional while the node
switch is off; when enabled, failure to load it fails the job instead of silently
bypassing filtering.
Results keep the daily archive, prompt sidecars and uncompressed Telegram delivery.
Exact installation, API and validation boundaries are in `krea2/README.md`.

## Independent video-control domain (ReShot)

`video_control/` owns local control-video contracts, source assets, durable jobs, cancellation,
model-fingerprinted caching and the pinned ReShot subprocess adapter. `routes/video_control_routes.py`
is its only HTTP adapter; server assembly injects `APP_DATA_DIR` and its runtime. No music/image
state is reused. Audio and ReShot explicitly share the neutral `runtime_resources.local_accelerator`
lease; their task databases remain separate. Byte-range file responses now live in
`routes/artifact_response.py`. Installation and validation limits: `video_control/README.md`.

## Independent pose-scene domain (SOMA mannequin)

`pose_scene/` owns the pinned SOMA assets, the numpy GLB writer, the install-time conversion
subprocess (`py-soma-x` legacy mode, never imported by the HTTP process) and exported pose
images with their scene snapshot sidecars. `routes/pose_routes.py` is its only HTTP adapter;
`server.py` injects `APP_DATA_DIR/components/pose-soma` and `APP_DATA_DIR/data/pose`. It replaces
the old Mixamo/Blender `pose_service.py`. Installation and limits: `pose_scene/README.md`.

## Video edit domain

`video_edit/` turns canvas videos into exact frames, scene candidates and a separated audio
track with the system FFmpeg. `sources` accepts only URLs the canvas already plays and resolves
them through resolvers `server.py` injects (`routes/media_routes.resolve_video_file` for
`/video/…`, the ReShot store and any extension video stores for their artifacts), so path checks stay with
the owning domain. Frames are written to today's archive folder; audio goes through
`AudioArchive.publish_file`, the same publish path generated songs use. Frame, scene and audio
jobs are in memory; outputs are idempotent per source content. Compose renders run on their own
worker with durable receipts in `data/video-edit/jobs.sqlite3` (check it before a restart);
the MP4 lands in today's archive folder beside a `.json` recipe that `compose_recipe` reads back.
Its music resolver gets the audio job store lazily (`store=lambda: _AUDIO_SERVICE.store`):
opening that store takes the audio service's lease, which must not happen at import.
Automatic subtitles (`video_edit/transcribe.py`) render the clips' own sound and call the
`asr/` port, which runs Qwen3-ASR one-shot in `components/asr/venv`; see `asr/README.md`.
See `video_edit/README.md`.

## Independent Qwen-Image 2.1 MLX domain

`qwen21/` owns Qwen contracts, immutable source/model preparation, architecture-specific
Base/LoRA validation, Viggle schedules, ordered reference editing, conversion, worker
and task orchestration. It shares the existing interpreter, never installs MFLUX into
it, and never imports Krea private code. Fixed source/weights, API and validation
boundaries are documented in `qwen21/README.md`.

`local_image/` contains neutral JSON-lines supervision, checkpoint inspection and
scaled-FP8 decoding, direct-folder LoRA identities, atomic safetensors publication,
uploads/queue/preparation/archive ports and checksum downloads. Krea compatibility
modules delegate supervision/FP8/scanning/atomic-save to these helpers without changing
its API, recipes or exception types. `routes/local_image_routes.py` binds the same
authenticated transport to explicit per-domain limits.

Server assembly owns `runtime_resources.IdleWorkerCoordinator`: every local engine
calls its explicit memory-release hook only after acquiring the shared accelerator
lease. Qwen/Krea keep warm workers, but the next local domain unloads their **idle**
workers before loading; active YuE/ReShot/extension work finishes rather than being killed.
Conversions inherit the lock FD into their one-off child, including cancellation.

Qwen's independent VAE registry (`qwen21/vae_store.py`) and worker-only component
view (`qwen21/vae_runtime.py`) extend that domain without changing shared Base pins
or other local-image domains. Selection and checkpoint identity are snapshotted
per task; the original MFLUX VAE path remains unchanged. Settings Model Tools uses
the existing Qwen controller/API, and no new dependency or process is introduced.

## Gemini Web 独立账号池（2026-10-23）

- `sidecars/google_web` owns Web Cookie storage, async sessions, explicit import and
  round-robin leases inside the existing account-service process. OAuth/GPT pools,
  their stores and request semantics remain independent.
- `GooglePoolClient` / `GooglePoolProvider` take an explicit Web domain/route while
  retaining their original OAuth defaults. The main server only assembles the
  additional protected management router and injects Web generate/edit callables.
- `google_provider_route: google_web` travels through the existing generate/edit/
  batch APIs. `google_generation` still owns daily archives, prompt sidecars and
  Telegram delivery; explicit Web requests never enter GPT fallback.
- Full module/API/dependency/lifecycle contracts: `sidecars/google_web/README.md`.
