# Kandinsky ImageSR 2.0 域（纯 MLX）

Kandinsky ImageSR 2.0（`2x` / `4x` 单步扩散生成式图像超分）的纯 Apple Silicon MLX 运行域。HTTP 进程不导入 MLX；推理直接复用共享 CanvasHub Python 环境中的 `mlx`，在独立一次性子进程中运行，任务结束即退出并释放统一内存。

## 模块边界

| 文件 | 职责 | 依赖 |
|---|---|---|
| `contracts.py` | 常量（`BACKEND="mlx"`）、参数校验（`upscale_factor`/`creativity`/`overlap`）、分块估算 | 标准库 |
| `assets.lock.json` | 固定 GitHub `vanch007/mlx-kandinsky-imagesr-2` 纯 MLX 推理源码与 `kandinskylab/Kandinsky-ImageSR-2.0` 权重清单（revision、大小、校验值） | 数据文件 |
| `environment.py` | Apple Silicon 平台校验、共享 `.venv` MLX 依赖探测、本地 Diffusers/MLX 模型目录校验、`status`/`prepare` CLI | `app_config`、`local_image.downloads`、`contracts` |
| `worker.py` | 仅在子进程内运行的纯 MLX 推理进程（`BF16` Transformer + `FP32` VAE、分块 Hanning 融合、Alpha 通道还原） | `mlx`、`numpy`、`scipy`、`mlx_kandinsky_imagesr`、`Pillow` |
| `runtime.py` | 持有 `.local-inference.lock` 与 `before_load` 卸载钩子的子进程监督器 | `runtime_resources`、`local_image.runtime`、`environment` |
| `service.py` | `Preparation` 生命周期管理与 `EnhancementEngine` 适配器 | `local_image.preparation`、`services.image_enhancement` |

## 准备与恢复

准备由用户在设置中心「模型工具」显式触发，生成期间完全离线（`HF_HUB_OFFLINE=1`）：

```bash
PYTHONPATH="$PWD" .venv/bin/python -m backend.kandinsky_sr.environment prepare
PYTHONPATH="$PWD" .venv/bin/python -m backend.kandinsky_sr.environment status
```

- 直接复用现有本地 `kandinskylab/Kandinsky-ImageSR-2.0` 权重目录（运行时自动将 VAE 卷积核转为 MLX NHWC），也支持通过 `--model-dir <目录>` 只读绑定本地 Diffusers 或 MLX 转换目录。
- 运行时文件位于 `APP_DATA_DIR/components/kandinsky-sr/`（`src/`、`assets/kandinsky-imagesr-2.0/`、`installed.json`），不再创建独立 `venv/`。

## 验收与故障恢复

- 稳定离线回归：`tests/test_kandinsky_sr_domain.py` 与 `tests/test_kandinsky_sr_canvas.cjs`，不依赖权重下载与 Metal GPU。
- M2 Max 实测与 UI 验证结果保留在被忽略目录 `tests/output/`。
