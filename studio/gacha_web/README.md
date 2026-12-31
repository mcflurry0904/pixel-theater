# 像素画室

从仓库根目录执行以下命令。使用 Python 3.12，无需前端构建。

```sh
python3 -m pip install -r studio/gacha_web/requirements.txt
python3 -m studio.gacha_web --host 127.0.0.1 --port 8765
```

打开 [本机工作台](http://127.0.0.1:8765/)。默认仅监听 `127.0.0.1:8765`。服务没有登录认证，请勿直接暴露到公网。使用单个工作进程，任务进度在内存中，批次文件保存在 `studio/runs/`。

无头导出解包目录（供 `director` 直接挂载）可运行：

```sh
python -m studio.gacha_web.export <run_id> --out-dir <dir>
```

## 一次完整操作

1. 点「新建创作」，写一句话，选配色和清晰度，点「预览素材」。预览会使用文字额度。在清单上直接改素材名称、描述和类型，展开单项可以调尺寸、动作和帧数。绘图服务、每种素材的张数、上限和描边等放在「更多设置」。
2. 看好预计张数再点「确认生成」，画好后会自动打开作品。没有密钥时，选「手动导入」，直接点「添加素材」和「开始导入」，跳过在线预览。需要使用已有的 JSON 文件时，可用 [命令行](../pack_gen/README.md) 生成后在「我的作品」里打开。
3. 在「挑选画稿」中点选图片。「合成」模式可以隐藏、拖动画面元素，用方向键逐像素微调，或直接填写摆放位置。选择与位置保存在当前浏览器。适应、4×、6×、8× 均按整数倍显示。
4. 选择同组多状态角色、特效或遮罩时，可用「动画」播放、逐帧检查和调节速度（每秒 1 至 60 帧）。瓦片可用「平铺」查看 3×3 的接缝。
5. 上传或拖入 PNG 可以增加画稿（单张不超过 24 MiB、16,777,216 像素）。「改尺寸」从本地原图重新处理，不消耗绘画额度。「微修」只能使用当前配色，支持 B 画笔、E 橡皮、I 吸管、Ctrl/Cmd+Z 撤销、Ctrl/Cmd+Shift+Z 重做。两种操作都会另存新图，保留原图。
6. 「再画一张」可以直接确认，或用中文补充想改的地方。展开「查看/编辑底层提示词」可以修改完整提示词。每次使用原绘图服务生成一张，保留当前选择。多动作角色会沿用同组首张合格主图，早期作品沿用当前待机图。
7. 「保存当前舞台 PNG」只保存此刻可见的画面，包括阴影和当前动画帧，不包含网格或拖拽标记。「下载素材包」和旁边菜单里的「导出游戏精灵图」则包含所有素材，含预览时隐藏的图层。如果出现提示，先微修或换一张可用的画稿。

## 运行限制与导出格式

最多同时处理 2 个任务，含等待共 8 个。单次展开后最多 1024 项，默认最多生成 40 张、查库 128 次。可设 `STUDIO_MAX_IMAGES` 与 `STUDIO_MAX_LOOKUPS`，生成上限为 0 可禁用在线生成和再画。

标准 ZIP 含 `assets/<id>.pixel.png`、`palette.json` 与 `manifest.json`。游戏精灵图 ZIP 含 `spritesheet.png`、`atlas.json` 和色板。`position` 表示画布上的底部锚点，减去图内 `anchor` 后按最接近的偶数处理半像素平局。两个 ZIP 均会在磁盘复检后写入 `export/`，相同内容复用同一文件。

## 可选资产库

按 [资产库文档](../asset_lib/README.md) 安装并初始化。未配置时隐藏相关入口，手动导入、微修、选图和导出可继续使用。配置后可选择「优先用已有素材」或「只用资产库」。在资产库中搜索、预览、下载 PNG，或点「用这张」添加到作品。「存入资产库」提交当前选好的素材包，重复保存会去重，失败不影响本地导出。

## HTTP 接口

所有写请求使用同源 JSON。输入错误返回 400/422，资产库未配置返回 503，上游资产库故障返回 502。生产任务异常见轮询结果中的 `error`。

| 请求 | 用法 |
| --- | --- |
| `GET /api/styles`、`GET /api/runs`、`GET /api/runs/{run}` | 预设与预算、批次列表、选卡数据 |
| `POST /api/orders/plan` | 发送 `prompt`、`style_pack`、`candidates` 获取订单 |
| `POST /api/orders`、`GET /api/jobs/{job_id}` | 提交 `order`，可附加 `provider`、`candidates`、`budget`、`import_only`、`reuse_library`、`reuse_only`、`reuse_threshold`。返回任务 ID 后轮询进度 |
| `POST /api/runs/{run}/slots/{slot}/{action}` | `import` 传 Base64 `png`，`edit` 加原候选 `index`，`resize` 传 `index`、`width`、`height`，`reuse` 传 `asset_id`，`reroll` 可传 `prompt` |
| `POST /api/runs/{run}/{action}` | `export`、`atlas` 和 `commit` 共用 `selected`（槽位 ID 到候选序号）及可选 `positions` |
| `GET /api/library/status`、`GET /api/library/search` | 查询配置或按 `query`、`palette`、`perspective`、`grid_preset`、可选 `kind` 与 `top_k` 搜索 |
| `GET /api/library/assets/{asset_id}` | 校验 SHA-256 后返回 PNG，附加 `?download=true` 下载 |

```sh
python3 -m unittest -v studio.gacha_web.test_gacha_web
```

可选浏览器检查需要 Python Playwright 和 Chromium。运行 `python3 -m studio.gacha_web.check_workshop` 会在临时目录启动画室，模拟上游模型，验证桌面和手机页面，无需密钥。
