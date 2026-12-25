# 真像素素材订单工厂交接

本次只改 `main` 工作区的 `studio/`。历史文件在读取时适配，保留原槽名、尺寸、站位和选卡。`studio/runs/` 下的验收批次是本地运行产物。下面的命令从仓库根目录执行，使用 Python 3.12。

## 先用起来

首次运行安装 `python3 -m pip install -r studio/gacha_web/requirements.txt`。工作台只在本机使用时，执行以下命令并打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。

```sh
python3 -m studio.gacha_web --host 127.0.0.1 --port 8765
```

点「新建订单 → 订单 JSON」，粘贴 [三槽订单](pack_gen/examples/order.json)，可直接修改尺寸、分组、角色状态与风格。选「手动导入 → 开炉」无需密钥。逐槽拖入 PNG，换卡、播放动作、微修后选择全部合格候选。点击「导出定稿套图」下载标准 ZIP，用旁边的菜单下载图集。工作台无登录认证，仅在可信网络使用 `--host 0.0.0.0`。

也可以直接运行这份离线缺口单，然后从「历史批次」打开成品。

```sh
python3 -m studio.pack_gen --requests studio/pack_gen/examples/asset-requests.md \
  --import-only --budget 0 \
  --import icon_robot=studio/pixel_core/examples/robot.png \
  --import icon_fox=studio/pixel_core/examples/fox.png
```

## 模块与串联方式

| 模块 | 独立入口 | 在工厂中的职责 |
| --- | --- | --- |
| [pixel_core](pixel_core/README.md) | `python3 -m studio.pixel_core input.png --width 32 --height 32 --resample mode --despeckle --outline auto --remove-bg` | Pillow、NumPy 即可运行。`normalize` 处理原图，`verify_files` 回读两张 PNG，`sheets.build_sheet` 导出水平精灵表、帧索引及可选 GIF |
| [pack_gen](pack_gen/README.md) | `python3 -m studio.pack_gen "一枚沙漏图标" --plan-only --candidates 1` | `plan_order`、`markdown_order`、`compile_order`、`produce` 可分别调用。编辑返回的订单后，执行 `python3 -m studio.pack_gen --order 文件路径 --provider volc --budget 1` |
| [gacha_web](gacha_web/README.md) | `python3 -m studio.gacha_web` 或 `studio.gacha_web.app.create_app` | 扫描本地批次，轮询任务、叠景、动画、平铺、选卡、追加候选、微修、导出。未配置资产库时隐藏相关入口 |
| [asset_lib](asset_lib/README.md) | `python3 -m studio.asset_lib init-db` 和 `python3 -m studio.asset_lib commit 定稿.zip` | 独立接收标准 ZIP。`search` 按画风检索，`read_asset` 从 S3 读取并校验 SHA-256，无需 Web 或 Planner |

每个模块按需安装其目录下的 `requirements.txt`。只用结构化订单、Markdown 和导入时无需在线模型。智能拆单和 volc 生图需要 `VOLCENGINE_API_KEY`。资产库需要 `DATABASE_URL`、S3 配置及真实向量服务，建库和迁移都使用 `init-db`。具体变量和 Docker Compose 见各模块文档。

`order.json` 记录可编辑需求，`pack-spec.json` 固化 Style Pack 和展开后的槽位，`run-meta.json` 记录参考图、来源、耗时及 QA。`raw/` 保存原始字节，`candidates/` 保存逻辑图、8× 预览和质检报告，`export/` 保存定稿及图集。标准 ZIP 可直接解压使用或入库，图集 ZIP 供游戏引擎使用。

- [Style Pack](style_pack.py) 统一色板、视角、网格和工艺偏好。支持 crisp、retro、自定义 JSON，以及 background、character、prop、vfx、overlay、icon、ui、tile 八类槽。自定义色板以去重排序后的 RGB 字节计算 `custom_<sha256 前 8 位>`。
- 先处理指定的本地 PNG 或 `zip!成员.png`。`--reuse-library` 对其余槽位查库，高相似度命中即跳过该槽生图。`--reuse-only --budget 0` 可完全禁止生图。导入、生成、库中拉取及微修共用磁盘复检。后两种保留原逻辑尺寸与像素。
- 同一角色的第一状态首张合格图锁定为主参考。派生时验证 SHA-256，自动复用的变体限定同套图。新订单多状态派生用 volc 或 colab。HF 当前通道只支持文生图。历史批次保留原待机选卡派生逻辑。
- 工作台支持任意槽位组合，按订单选择单图、可拖动叠景、1–60 FPS 动画或 3×3 平铺。微修只使用订单色板，支持笔、橡皮、吸管、撤销与重做。存为新候选并记录父图哈希。图集按底部居中排帧，回读后逐帧校验原始像素和索引。

## 验收结果

**离线 123/123 通过**，其中 pixel_core 28、pack_gen 36、gacha_web 34、asset_lib 25。另在四个隔离目录只保留必要模块，逐个启动 CLI。移除资产库和密钥后，工作台仍可打开并创建导入订单。

```sh
python3 -m unittest -v studio.pixel_core.test_pixel_core studio.pack_gen.test_pack_gen studio.gacha_web.test_gacha_web studio.asset_lib.test_asset_lib
```

| 完整去背中位数 | 原 Pillow floodfill | 扫描线四连通 | 提速 |
| --- | ---: | ---: | ---: |
| 1024×1024，5 次 | 1427.073 ms | 99.437 ms | 14.35× |
| 2048×2048，3 次 | 9656.878 ms | 343.970 ms | 28.07× |

两组均逐像素比较 RGBA 一致。基准包含外圈混色与内部白色高光，计时范围为 `clear_background`。可运行 `python3 -m studio.pixel_core.benchmark --side 1024 --repeat 5` 和 `--side 2048 --repeat 3`。采样新增中心区域众数和整格众数，保留最近邻默认值。去杂点和 1px 色板描边可独立启用。

| 实机样本及本地批次 | 已验证结果 |
| --- | --- |
| 药瓶图标 `20261225T162734Z_44d94499` | 真实方舟文本拆单后按 JSON 直产，仅用 1 次 volc 生图。32×32 原图、Chromium 微修、查库拉回 3/3 合格。首入库上传 1 张，重复入库上传 0 张，标准包和图集各 1 份 |
| 两个状态与道具 `20261225T164128Z_314e7832` | 用浏览器从 JSON 创建订单，上传历史 PNG，3/3 通过。角色 15×43、20×43，道具 7×8。9 FPS 观察到两个帧号循环，ZIP 和 Atlas 均可解包并入库 |
| 药瓶纹样瓦片 `20261225T164943Z_eda09f48` | 1/1 通过。96×96 逻辑预览九块逐像素相同，水平和垂直边缘差异均为 0。两种导出及入库通过 |
| 缺口单 `20261225T163949Z_9ad32a76` | Markdown 转两槽订单，导入 2/2 合格。独立生成 `sheet/spritesheet.png`、`atlas.json` 与 256×256 两帧 GIF |
| 同订单复用 `20261225T163858Z_55073c10`、`20261225T164120Z_e6aea5b9` | CLI 和 Web 任务均以默认阈值命中资产 16，相似度 1.0，SHA-256 与 QA 通过，生图 0 张 |

- 实际联调使用 PostgreSQL 17、pgvector、MinIO 和本地 OpenAI 兼容的 384 维多语言 MiniLM ONNX 推理服务。迁移前的 15 条记录保留，重复初始化后还能检索旧资产。三份旧五槽批次在副本上完成标准包、图集、入库及重复提交。旧版重抽用模拟 HTTP 回归，未重复付费。
- 同名图标分别采用 `custom_d9a755cc`、`custom_49dd6ab9`，各仅命中对应自定义色板，跨 retro/crisp 无命中。两者均可读回和零生图复用。另在无密钥的真实 Chromium 会话验证单图、两帧 VFX 和瓦片、微修与两种下载。
- 只对 volc 实际付费生图，HF、Colab 的请求契约和失败路径做离线验证。测试数据库与向量端点是临时联调配置，日常工作台按实际环境变量启用资产库。

## 自审修复的阻断问题

1. **错误扣费**。防止未命中、非法参数或帧数膨胀引发失控请求。展开前限制 Web 和 Planner 的总帧数，先核算查库与生图预算，拒绝未知执行开关。禁用静默通道切换、假图片和假向量。
2. **像素失真与假合格**。实机发现小精灵放大到整格后产生 Mixels，已改为保持裁边素材原生密度并按原例复测。微修拒绝半透明、越色板、尺寸漂移或空图。导出核对落盘图、预览、哈希及报告，精灵表逐帧回读。
3. **参考图和历史数据**。分组锁定主图，拒绝被改写的参考图。旧批次缺字段时在内存补齐。新迁移依据原色板快照回填指纹，阻止自定义色板串库。
4. **文件与请求边界**。拒绝越界路径、符号链接、重复 ZIP 成员、跨源 API 读写和超大上传。Colab 先验证令牌再解析请求，参考图等比对齐。过滤第三方错误正文与反射密钥，参数错误和服务故障分别返回 400/422、502。
5. **不可变性与去重**。追加操作分批次串行，临时目录复检后无覆盖发布，失败回滚。标准包与图集用内容决定文件名，重复提交不堆积 ZIP。

**使用边界**。单边逻辑尺寸为 1–512，在线生图比例为 1:4 至 4:1，Web 单批最多 1024 个展开槽位。每槽 1–8 张，CLI 默认 2 张。默认总生图上限 40、查库上限 128，可在 CLI 显式调整。Web 任务进度驻内存，批次与导出落盘。Mixels 为启发式检测，瓦片按对应边缘像素严格相等检查，接缝提示与基础 QA 分开显示。最终美术一致性仍建议在工作台目检。
