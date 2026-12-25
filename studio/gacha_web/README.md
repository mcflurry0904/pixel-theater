# 真像素工作台

从仓库根目录执行以下命令。使用 Python 3.12，无需前端构建。

```sh
python3 -m pip install -r studio/gacha_web/requirements.txt
python3 -m studio.gacha_web --host 127.0.0.1 --port 8765
```

打开 [本机工作台](http://127.0.0.1:8765/)。默认监听 `0.0.0.0:8765`，可信网络可用该地址。服务没有登录认证，可访问的人可以查看素材和使用已配置的生图额度。请勿直接暴露到公网。使用单个工作进程，任务进度在内存中，批次文件保存在 `studio/runs/`。

## 一次完整操作

1. 「新建订单」可输入一句话智能拆单，或在「订单 JSON」粘贴 [样例](../pack_gen/examples/order.json)。支持增删槽位、调整尺寸、分组、状态、帧数与 Style Pack。「手动导入」可以开空单，无需密钥。「在线生成」按所选通道扣费。「优先复用」只补未命中的槽位，「只查资产库」禁止生图。智能拆单会单独消耗文本模型额度。
2. 「开炉」后按槽显示进度及 QA 通过数。最多同时处理 2 单，含等待共 8 单。Web 单批上限为展开后 1024 槽。每单默认最多生成 40 张、查库 128 次，服务进程可设 `STUDIO_MAX_IMAGES` 与 `STUDIO_MAX_LOOKUPS`。设生图上限为 0 可禁用在线生成和重抽。更大的本地订单可用 [CLI](../pack_gen/README.md) 分批或直接运行。
3. 「历史批次」保留旧编号、语义名和原有站位。单击卡片或图层换卡。图层可拖动、切换显隐、方向键逐像素移动或填写底部锚点坐标。选卡和位置按批次保存在浏览器本地。适应、4×、6×、8× 均为整数缩放。
4. 选择同组多状态角色、VFX 或遮罩可播放、逐帧检查及调节 1–60 FPS。瓦片按原像素重复 3×3，显示水平及垂直接缝检查结果。接缝告警独立于基础 QA。
5. 逐槽上传或拖入 PNG 追加候选。单文件最多 24 MiB、16,777,216 像素。「微修」锁定当前色板，B 画笔、E 橡皮、I 吸管、Ctrl/Cmd+Z 撤销，Ctrl/Cmd+Shift+Z 重做。保存执行原尺寸、透明度、色板和 Mixels 复检，并记录父候选序号和 SHA-256。失败会回滚，原候选始终保留。
6. 「重抽 1 张」可修改当前槽位提示词，确认后使用原通道一次。新订单的角色按组锁定首张合格主图，历史批次沿用当前待机选卡。失败保留原文件和选卡。
7. 每槽选一张 PASS。导出包含所有槽位，预览时隐藏的图层也会保留。标准 ZIP 含 `assets/<id>.pixel.png`、`palette.json` 与 `manifest.json`。菜单另有 `spritesheet.png`、`atlas.json` 和色板的图集 ZIP。`position` 表示画布上的底部锚点，减去图内 `anchor` 后按最接近的偶数处理半像素平局。导出先对图和预览做磁盘复检，再写入 `export/`，相同内容复用同一文件。

## 可选资产库

按 [资产库文档](../asset_lib/README.md) 安装并初始化。未配置时隐藏相关入口，手动导入、微修、抽卡和导出可继续使用。资产库抽屉可以按色板指纹、视角、网格、类型检索，预览并下载 PNG 或拉入匹配的目标槽。入库提交当前选卡的标准 ZIP，失败不影响本地导出，重复入库明确提示已去重。

## HTTP 接口

所有写请求使用同源 JSON。输入错误返回 400/422，资产库未配置返回 503，上游资产库故障返回 502。生产任务异常见轮询结果中的 `error`。

| 请求 | 用法 |
| --- | --- |
| `GET /api/styles`、`GET /api/runs`、`GET /api/runs/{run}` | 预设与预算、批次列表、选卡数据 |
| `POST /api/orders/plan` | 发送 `prompt`、`style_pack`、`candidates` 获取订单 |
| `POST /api/orders`、`GET /api/jobs/{job_id}` | 提交 `order`，可附加 `provider`、`candidates`、`budget`、`import_only`、`reuse_library`、`reuse_only`、`reuse_threshold`。返回任务 ID 后轮询进度 |
| `POST /api/runs/{run}/slots/{slot}/{action}` | `import` 传 Base64 `png`，`edit` 加原候选 `index`，`reuse` 传 `asset_id`，`reroll` 可传 `prompt` |
| `POST /api/runs/{run}/{action}` | `export`、`atlas` 和 `commit` 共用 `selected`（槽位 ID 到候选序号）及可选 `positions` |
| `GET /api/library/status`、`GET /api/library/search` | 查询配置或按 `query`、`palette`、`perspective`、`grid_preset`、可选 `kind` 与 `top_k` 搜索 |
| `GET /api/library/assets/{asset_id}` | 校验 SHA-256 后返回 PNG，附加 `?download=true` 下载 |

```sh
python3 -m unittest -v studio.gacha_web.test_gacha_web
```
