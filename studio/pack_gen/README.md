# 配套真像素出图 CLI

在仓库根目录用 Python 3.12 运行。先从本地密钥管理工具或云环境注入下表中的变量，密钥无需写入代码或命令行。

```bash
python3 -m pip install -r studio/pack_gen/requirements.txt
python3 -m studio.pack_gen "深夜加班崩溃的复古办公室" --provider volc
```

默认请求一次规划和十张图片，会消耗所选服务的额度。每次运行新建一个目录。命令行先打印目录路径，再逐张报告 QA 结果，成功后打印合成图路径。

## 通道配置

| 功能 | 必要变量 | 模型与约定 |
| --- | --- | --- |
| 提示词拆解（所有通道） | `VOLCENGINE_API_KEY` | 火山方舟 `doubao-seed-2-2-turbo-261215`，可用 `VOLCENGINE_PLANNER_MODEL` 指定兼容 JSON 输出的模型 |
| `--provider volc`（默认） | `VOLCENGINE_API_KEY` | `doubao-seedream-4-0-20260415`，可用 `VOLCENGINE_IMAGE_MODEL` 指定兼容 Seedream 4.x 的模型或推理接入点。需要生图权限 |
| `--provider hf` | `HF_TOKEN_FOR_CODEX` | Hugging Face Inference Providers 经 HF Router 调用 fal-ai 的 `black-forest-labs/FLUX.1-schnell`，令牌需要 Inference Providers 权限 |
| `--provider colab` | `COLAB_WEBHOOK_URL`，配套脚本还需要 `COLAB_WEBHOOK_TOKEN` | SDXL + Pixel Art XL LoRA，支持图生图，见下文 |

- `--candidates N` 指定每个槽位的候选数，范围 1 到 8，默认 2。固定 1 个背景、1 个角色的待机与反应两种状态、2 件道具，共 5 个槽位，单次运行最多请求 40 张图。超限时在规划与生图前退出。
- `--palette endesga32` 为默认值，也可以使用 `pico8`、`gameboy4` 或自定义十六进制颜色数组 JSON 文件。自定义色板会复制到本次运行目录，避免生成中途被改动。
- `--perspective side_view` 为默认值，可选 `top_down`。角色完整站立，小道具四周留白。
- `--grid-preset crisp` 为默认值，背景 240×135、角色 64×64、道具 20×20。使用 `--grid-preset retro` 生成背景 160×90、角色 48×48、道具 12×12。两档均按前景裁边后的实际尺寸合成，超出背景的部分自动裁去。
- `--seed 42` 指定起始种子，按照请求顺序递增。HF 和 Colab 接收种子。Seedream 4.x 不提供可控种子，元数据保留 `requested_seed`，未返回实际种子时 `seed` 为 `null`。在线生成不保证逐像素复现。
- `--timeout 180` 指定 HTTP 读写超时秒数。鉴权失败、超时、不可用或返回非法图片时立即退出，禁止自动重试收费请求或切换通道。

每个槽位都有批次内唯一的英文 `id`、中文 `label` 和类型 `kind`。例如 `prop_soda_can` 对应「汽水罐」，首张候选为 `candidates/prop_soda_can_01.pixel.png`。标识符采用最多 48 字符的小写 snake_case。规划结果中的重复或非法标识符会在请求生图前报错。

角色槽位另用 `state` 区分 `idle` 和 `reaction`。两个状态的提示词包含相同的 `appearance_anchor`。方舟和配套 Colab 通道会在第二个状态的每次请求中携带待机槽位首张通过 QA 的原图。HF 使用文本外貌描述。若待机全部未通过，后续槽位继续按文字生成，最终缺少合格槽位时任务失败。

## 本地验收

`studio/runs/<run_id>/` 的文件可按相对路径查阅。

| 路径 | 内容 |
| --- | --- |
| `pack-spec.json` | 提示词、全局风格、色板、视角、尺寸、外貌锚点、五个槽位 |
| `raw/` | 保存接口返回的 PNG 或 JPEG 原始字节 |
| `candidates/` | 每份原图由 `python3 -m studio.pixel_core` 生成逻辑图、8 倍预览与 QA。白底角色和道具用 `--remove-bg --bg-tolerance 64 --trim` 去除与背景相连的浅灰阴影，背景不去背 |
| `run-meta.json` | 运行状态、模型、提示词、种子、参考图、原图、候选、完整 QA、耗时与最终选用路径 |
| `composite_preview8x.png` | 选用每槽首张通过 QA 的候选，在背景上从左到右按底部锚点摆放道具 1、待机、反应、道具 2，再最近邻放大 8 倍 |

单张 QA 不合格仍会保留原图、报告和其余候选。任一槽位无合格候选时返回非零退出码，不合成残缺预览。运行目录仅供本地审查，包含提示词和图片。

## 在 Colab 启动 Webhook

新建 GPU 运行时，上传本目录的单文件 `colab_worker.py` 到 `/content`。准备 ngrok 账户的认证令牌，并另选一个至少 16 位的随机 ASCII 字符串作为 Webhook 令牌。在 Colab 单元格执行以下内容。

```python
%pip -q install -U diffusers transformers accelerate peft safetensors pyngrok fastapi uvicorn
import os, getpass
os.environ["NGROK_AUTHTOKEN"] = getpass.getpass("ngrok token ")
os.environ["COLAB_WEBHOOK_TOKEN"] = getpass.getpass("Webhook token ")
!python -u /content/colab_worker.py
```

首次启动会下载 SDXL、FP16 VAE 和 `nerijs/pixel-art-xl`。保持单元格运行。将打印的 HTTPS 地址（包含 `/generate`）设为主机的 `COLAB_WEBHOOK_URL`，将相同的 Webhook 令牌设为 `COLAB_WEBHOOK_TOKEN`。ngrok 账户令牌只在 Colab 使用。验收后停止单元格并断开运行时。

外部兼容服务需接受 POST JSON，字段为 `prompt`、`width`、`height`、`seed` 及可选 `reference_b64`（原图字节的 Base64）。有令牌时主程序会发出 Bearer 认证。返回单张 PNG/JPEG 原始字节，响应头 `X-Model-Id` 标识模型，也可在调用方用 `COLAB_MODEL` 指定实际模型名称。仅本机回环地址可用明文 HTTP。

## 离线回归测试

```bash
python3 -m unittest -v studio.pack_gen.test_pack_gen studio.pixel_core.test_pixel_core
```

离线测试仅在临时目录中使用 HTTP 测试响应和现有 Phase 1 夹具。不会发出生图请求，也不会写入 `studio/runs/`。
