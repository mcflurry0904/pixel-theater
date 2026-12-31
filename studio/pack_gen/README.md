# 真像素订单 CLI 和 Python API

在仓库根目录用 Python 3.12 运行。`python3 -m pip install -r studio/pack_gen/requirements.txt` 安装本地生产依赖。结构单、Markdown、导入与像素处理无需 Planner、Web 或数据库。

## 选择下单方式

```sh
# 仅请求文本模型，命令输出可编辑的 order.json 路径
python3 -m studio.pack_gen "港口机器人的两种表情和一枚钥匙" --plan-only --candidates 1

# 将 --order 换成刚编辑的文件，也可直接执行随附的三槽样例
python3 -m studio.pack_gen --order studio/pack_gen/examples/order.json --provider volc --budget 3

# 一句话直出，预算不足会在第一次生图前停止
python3 -m studio.pack_gen "一枚沙漏图标" --provider volc --candidates 1 --budget 1

# 纯本地，不调用文本模型或生图通道
python3 -m studio.pack_gen --requests studio/pack_gen/examples/asset-requests.md \
  --import-only --budget 0 \
  --import icon_robot=studio/pixel_core/examples/robot.png \
  --import icon_fox=studio/pixel_core/examples/fox.png
```

- `--requests` 与 `--asset-requests` 等价，支持 [Markdown 示例](examples/asset-requests.md) 的中英文表头。支持 `id / kind / label / description / logical_size / group / state / frames`，尺寸写 `32×32` 或 `32x32`。至少提供类型和 ID 或名称。可配合 `--plan-only` 只转换格式。
- `--import SLOT=图片.png` 可重复指定，或使用 `--import 'icon_robot=collection.zip!icons/robot.png'`。只读取指定的普通 PNG 成员。导入占用对应槽位，其他槽位照常生产。`--import-only` 允许留下空槽，在工作台继续上传。文件路径只从 CLI 或 Python 调用方接收。
- `--reuse-library` 先用[资产库](../asset_lib/README.md)按同一份语义文本检索，硬过滤色板指纹、视角、网格、种类、尺寸与所需状态。每个命中槽位最多取 `--candidates` 条，相似度达到 `--reuse-threshold`（默认 0.88）即跳过该槽生图。`--reuse-only --budget 0` 在未命中时停止。配置缺失或上游异常均明确报错，检索会调用向量服务，`--max-lookups` 默认允许每单最多 128 次。自动复用角色变体时，要求其与主参考来自同一套图。
- `--candidates` 范围 1–8，默认 2，可覆盖订单。`--budget` 默认 40，按展开后仍需生成的总张数检查。生图支持比例 1:4 到 4:1，超宽 UI 可拆分或直接导入。`--seed` 默认 42，HF 和 Colab 接收种子。Seedream 4.x 没有可控种子，未返回时记录 `seed: null`。`--timeout` 默认 180 秒，鉴权、超时、模型故障均停止，禁止自动切换通道。

## 订单与 Style Pack

参照 [order.json](examples/order.json)。每个槽使用唯一的 `id`（小写英文开头的 snake_case，最多 48 字符）、`kind`、`label`、`description`。按需指定 `logical_size: [宽, 高]`（单边 1–512）、布尔值 `remove_bg` 与 `trim`。背景和瓦片不裁边，其他类型默认去背，只有角色与道具默认裁边。已裁边的小精灵导入时保留原生密度。`frames: 4` 会按顺序展开为 `_001` 至 `_004` 四个独立槽位，单组最多 1024 帧，长序列可分组。

同一角色的各状态使用相同 `group`，用 `state` 区分动作。将基准状态排在该组第一位，填写 `appearance`。该组首张 QA 合格原图的路径与 SHA-256 锁定在 `master_references`，后续派生和重抽均校验并携带这张图。多状态派生使用 volc 或 colab。HF 当前仅支持文生图，可单独生产不需参考图的槽位。旧版五槽批次保留按当前待机选卡派生的行为。

| kind | crisp（默认） | retro |
| --- | --- | --- |
| background / overlay | 240×135 | 160×90 |
| character | 40×40 | 28×28 |
| prop | 16×16 | 12×12 |
| vfx | 48×48 | 32×32 |
| icon / tile | 32×32 | 16×16 |
| ui | 96×32 | 64×24 |

`style_pack` 可写预设名 `"crisp"`、`"retro"` 或嵌入一个配置对象。也可用 `--style-pack` 指定预设名或独立配置文件。CLI 单项参数 `--palette`、`--grid-preset`、`--perspective` 优先于配置。显式槽位尺寸优先于档位默认值。

```json
{
  "palette": ["#1d2b53", "#ff7755", "#fff1e8"],
  "perspective": "top_down",
  "grid_preset": "retro",
  "resample": "mode",
  "despeckle": true,
  "bg_tolerance": 64,
  "outline": "auto"
}
```

支持 `pico8`、`endesga32`（默认）、`gameboy4` 或 1–256 色 RGB 数组。`--palette` 还可读取本地颜色数组 JSON。自定义 `palette_id` 取排序去重后 RGB 字节的 SHA-256 前 8 位，加 `custom_` 前缀。视角可选 `side_view`、`top_down`，采样可选 `nearest`、`center`、`mode`。描边可设 `null`、`auto` 或十六进制颜色。

## Python 与运行目录

```python
import json
from pathlib import Path
from studio.pack_gen import compile_order, produce

order = json.loads(Path("studio/pack_gen/examples/order.json").read_text())
spec = compile_order(order)
directory = produce(order, import_only=True, budget=0)
```

`plan_order(httpx_client, concept, style_pack, candidates)` 和 `markdown_order(text)` 返回可编辑订单。`produce` 可接收 `imports=[("robot_idle", "robot.png")]`、`reuse_only=True` 或 `progress(run_id, slot, done, total, passed)` 回调。每次生产创建 `studio/runs/<run_id>/`。

| 路径 | 用途 |
| --- | --- |
| `order.json` / `pack-spec.json` | 可编辑输入与展开后的风格、尺寸、槽位和提示词快照 |
| `raw/` | 原始 PNG 或 JPEG 字节 |
| `candidates/` | 逻辑图、8 倍最近邻预览、磁盘回读的 QA 报告 |
| `run-meta.json` | 运行状态、来源、哈希、模型、参考图、选卡和耗时 |
| `composite_preview8x.png` | 每槽首张合格候选的叠景或无背景陈列图，超大订单可在工作台逐槽查看 |

生图失败或缺少合格候选时保留已有产物并报错。导入模式可以部分完成，状态为 `draft`。工作台后续编辑只追加候选，CLI 原合成图保持不变。

## 通道配置

| 功能 | 必要变量 | 模型与约定 |
| --- | --- | --- |
| 提示词拆解（仅文本下单） | `VOLCENGINE_API_KEY` | 火山方舟 `doubao-seed-2-2-turbo-261215`，可用 `VOLCENGINE_PLANNER_MODEL` 指定兼容 JSON 输出的模型 |
| `--provider volc`（默认） | `VOLCENGINE_API_KEY` | `doubao-seedream-4-0-20260415`，可用 `VOLCENGINE_IMAGE_MODEL` 指定兼容 Seedream 4.x 的模型或推理接入点。需要生图权限 |
| `--provider hf` | `HF_TOKEN_FOR_CODEX` | Hugging Face Inference Providers 经 HF Router 调用 fal-ai 的 `black-forest-labs/FLUX.1-schnell`，令牌需要 Inference Providers 权限 |
| `--provider colab` | `COLAB_WEBHOOK_URL`、`COLAB_WEBHOOK_TOKEN`（必填） | SDXL + Pixel Art XL LoRA，支持图生图、精简英文提示词（chroma key 前置 25 tokens 内）、`negative_prompt` 与 `bg_color` 幕布填充，见下文 |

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
