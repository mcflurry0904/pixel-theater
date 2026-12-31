# 像素剧场 · 使用与配置指南

## 统一 CLI（人类 & Agent 入口）

仓库根目录提供纯标准库统一入口 `pixel-theater.cmd`（Windows）/ `./pixel-theater`（POSIX）/ `python -m pixel_theater`，自动路由 `studio/.venv` 与 `stage/target/release/stage-cli.exe`，支持任意目录调用。

| 命令 | 用途 |
| --- | --- |
| `pixel-theater doctor [--json]` | 检查运行时、GPU/NVENC、密钥存在性（不打印明文）与配置来源 |
| `pixel-theater describe` | 输出机器可读的 CLI Schema、状态机与退出码（供外部 Agent 自发现） |
| `pixel-theater status <show> [--json]` | 纯只读查看剧目阶段、轮次、产物与 `next_actions` |
| `pixel-theater step <show> [flags] [--json]` | 非交互推进剧目状态机（`--source` / `--auto` / `--approve` / `--accept-ai` / `--notes`） |
| `pixel-theater asset <fulfill\|gen\|export\|ui>` | 缺口补料（默认自动导出并挂载回剧目，支持 `--dry-run` 与 `--colab-url`）、生图、无头导出、打开画室 |
| `pixel-theater render <target> [--format mp4\|gif\|frame\|wav]` | 自动识别剧目目录 / `draft.json` / `timeline.json`，按需编译并调用 `stage-cli` |
| `pixel-theater verify <target> [--compile-out PATH]` | 纯只读自动识别卡带或清单并执行 `protocol` 校验 |

**三层配置隔离**：
- **机密层（Secret）**：仅系统环境变量 > 根目录 `.env`（`*_API_KEY`、`*_TOKEN`、`*_SECRET`、`DATABASE_URL`）。
- **稳定配置层（Config）**：`theater.toml`（入库默认） < `theater.local.toml`（gitignored 个人覆盖）。若误将密钥写入 TOML 将直接阻断报错。
- **运行参数层（Runtime Flag）**：单次 CLI 参数优先级最高（如 `--provider`、`--budget`、`--colab-url`、`--json`）。

---

## Studio 快速试用与 `.env` 配置

Studio 可以把本地图片或一句话需求做成像素素材，在浏览器里选图、微修、预览动画并导出 ZIP 或精灵表。

**只想先试用？** 安装 [Python 3.12](https://www.python.org/downloads/windows/) 后，双击 [studio/start-studio.bat](studio/start-studio.bat)。选择「新建创作 → 手动导入」，添加素材后点「确认生成」，再拖入 PNG。这个流程无需 `.env`、密钥或数据库。

## Windows 上配置 `.env`

1. 在文件资源管理器中打开仓库根目录，也就是能同时看到 `studio` 文件夹和这份 README 的位置。勾选「查看 → 显示 → 文件扩展名」。
2. 在这里**复制**一份 [`.env.sample`](.env.sample)，把副本改名为 `.env`。确认文件名没有 `.txt` 后缀。已有 `.env` 时只补齐缺少的配置，保留原来的值。
3. 用记事本打开 `.env`，按下表填写需要的项目，以 UTF-8 保存。真实密钥只写进 `.env`。Git 已忽略这个文件，请勿把密钥写进模板、提交记录或截图。
4. 双击 `studio\start-studio.bat`。首次启动需要联网下载依赖，之后会复用 `studio\.venv`。保留启动窗口，等浏览器自动打开 [本机工作台](http://127.0.0.1:8765)。若浏览器没弹出，可手动点开链接。

```text
pixel-theater/
├── .env.sample             可分享的空白模板
├── .env                    你在本机填写的配置
├── README.md
└── studio/
    └── start-studio.bat    双击启动
```

## 按功能填写

| 想用的功能 | 在 `.env` 里填写什么 |
| --- | --- |
| 预览素材、火山方舟生图 | `VOLCENGINE_API_KEY`。到[方舟控制台](https://console.volcengine.com/ark/)创建 API Key，并确认已开通所需的文本或生图模型 |
| Hugging Face 生图 | `HF_TOKEN_FOR_CODEX`。在 [Access Tokens](https://huggingface.co/settings/tokens) 创建有 Inference Providers 调用权限的令牌 |
| Colab 生图 | `COLAB_WEBHOOK_URL` 填含 `/generate` 的地址，`COLAB_WEBHOOK_TOKEN` 填与 [Colab 脚本](studio/pack_gen/README.md#在-colab-启动-webhook) 一致的令牌 |
| 资产入库与语义检索 | 另配 PostgreSQL、S3 和向量服务，见下方「可选资产库」 |

**用方舟拆单和生图**时，在 `.env` 里找到 `VOLCENGINE_API_KEY=`，把密钥粘贴到等号右侧，无需加 `Bearer`。其他行保持原样即可。

```dotenv
VOLCENGINE_API_KEY=替换为你的方舟密钥
```

「预览素材」始终调用方舟文本模型。用 HF 或 Colab 生图时，也可以手动添加素材，跳过预览素材。多状态角色需要参考图时，请选方舟或 Colab。

画室默认仅监听本机 `127.0.0.1:8765`。无头导出解包目录可直接运行：

```sh
python -m studio.gacha_web.export <run_id> --out-dir <dir>
```

首次在线试用可输入「一枚蓝色药瓶图标」，点「智能拆单」后确认只有 1 个槽位，再选「在线生成」，把候选数和生图上限都设为 1。**拆单、生图和向量检索可能分别计费**。

## 配置没生效时

- 每行写一个 `KEY=VALUE`。以 `#` 开头的行是注释，启用选项时删掉行首的 `#`。注释要独占一行，行尾的 `# 说明` 会被当作值的一部分。同名变量只保留一行。
- 已有系统环境变量优先。修改配置后，在启动窗口按 `Ctrl+C` 停止服务，再双击启动。只刷新浏览器不会重新读取文件。
- 想确认启动器读到了配置，可临时设置 `STUDIO_MAX_IMAGES=1`，重启后打开 [工作台配置](http://127.0.0.1:8765/api/styles)，查看 `max_images` 是否为 `1`。该页面不会显示密钥。验证后可恢复默认值 `40`。
- 报 401 时检查密钥，报 403 时检查对应模型或通道的权限。需要改模型时，取消模板中对应模型行的注释，填写账号可用的模型或接入点 ID。
- 双击脚本和 `python -m studio.launch` 会读取根目录 `.env`。直接运行 `studio.gacha_web`、`studio.pack_gen` 或 `studio.asset_lib` 命令时，需另行提供进程环境变量。

## 可选资产库（休眠模块）

普通选卡、微修和导出可跳过本节。准备好支持 pgvector 的 PostgreSQL 和私有 S3 桶后，在模板的资产库部分填写数据库与存储参数，再选一组向量服务。建库前确认 `EMBEDDING_DIMENSIONS` 与模型输出维度一致。

双击脚本只安装工作台依赖。首次启动成功后，在仓库根目录打开 PowerShell，用同一个虚拟环境安装资产库依赖并读取 `.env` 初始化数据库。

```powershell
.\studio\.venv\Scripts\python.exe -m pip install -r studio\asset_lib\requirements.txt
.\studio\.venv\Scripts\python.exe -c "from pathlib import Path; from studio.launch import load_env; load_env(Path('.env')); from studio.asset_lib import init_db; print(init_db())"
```

重启工作台后，打开[资产库配置状态](http://127.0.0.1:8765/api/library/status)。`configured` 为 `true` 表示配置齐全，实际连接可用性还需通过一次入库和检索确认。

更多用法见[工作台操作](studio/gacha_web/README.md)、[订单和生图通道](studio/pack_gen/README.md)、[像素处理](studio/pixel_core/README.md)及[资产库部署](studio/asset_lib/README.md)。
