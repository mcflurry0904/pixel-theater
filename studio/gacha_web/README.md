# 像素剧场 · 套图抽卡台

在仓库根目录用 Python 3.12 运行。首次安装依赖后无需前端构建。

```sh
python3 -m pip install -r studio/gacha_web/requirements.txt
python3 -m studio.gacha_web --host 0.0.0.0 --port 8765
```

在服务所在电脑的浏览器打开 [抽卡台](http://127.0.0.1:8765/)。默认监听所有网卡，适用于可信网络。服务没有登录认证，能访问服务的用户可以查看批次、下载成品、消耗生图额度。仅供本机使用时可指定 `--host 127.0.0.1`。

## 选卡与预览

- 首次进入打开最近完成的批次。「历史批次」会重新扫描 `studio/runs/`。批次必须有可读的 `pack-spec.json` 和 `run-meta.json`。
- 图层和卡池显示中文名称。将鼠标悬停在图层名称或卡池标题上即可查看槽位 ID。旧批次缺少名称时沿用「背景」「角色 · 待机」「角色 · 反应」「道具 01」「道具 02」，原文件和已有选卡不变。
- 「适应」按批次背景的逻辑尺寸与可见区域选择整数倍率，随窗口调整。也可指定 4×、6× 或 8× 放大，拖动画布空白处平移视野。
- 直接点候选卡，或用图层旁的双向箭头切换同槽位候选。每张卡显示质检结果、最终逻辑尺寸、颜色数和 Mixels 状态。缺图或缺少可用报告的卡无法选择。
- 点击图层后可拖动精灵、按方向键逐像素移动，或在坐标框直接输入底部中心锚点。背景固定。眼睛按钮仅控制预览可见性。
- 选卡和坐标按批次保存在浏览器本地。它们不会改写原始合成图或批次的默认选卡。

## 重抽与导出

「重抽 1 张」打开提示词编辑器，确认后调用该批次的原生图通道一次，复用 [pack_gen](../pack_gen/README.md) 的环境变量和 [pixel_core](../pixel_core/README.md) 的质检逻辑。无需重新调用规划模型。支持参考图的通道会用当前选中的待机原图派生反应状态。通过处理的新候选（含 FAIL）只追加到当前槽位，保留当前选卡。操作失败会保留已有文件与元数据。

「导出定稿套图」将所有五张选中图按原始逻辑分辨率打包，包含预览时隐藏的图层。浏览器下载的同一份 ZIP 会保存在批次的 `export/`。解压即可使用 `assets/` 中的 PNG、`palette.json` 和 `manifest.json`。清单按 `draw_order` 记录叠加顺序，`position` 是画布坐标，`anchor` 是图内锚点。前景左上角由两者之差四舍六入五成双取整得到，单位为逻辑像素。来源信息中的参考图路径只用于溯源。

导出文件名与清单中的键使用同一个槽位 ID。例如 `manifest.json` 中的 `slots.prop_soda_can` 对应 `assets/prop_soda_can.pixel.png`，同时保留 `label`、`kind`、`description` 及角色的 `state`。有网格档位的批次会在清单中记录 `grid_preset`。

## 可选资产库

配置[资产库](../asset_lib/README.md)后，候选卡池标题旁会显示「入库到资产库」。点击后，服务会先将当前选卡和站位打包到批次的 `export/` 目录，再提交这份 ZIP。入库失败时本地导出文件仍可用。普通「导出定稿套图」始终只在本地打包。

`GET /api/library/status` 仅返回是否配置。检索接口 `GET /api/library/search` 需要 `query`、`palette`、`perspective`、`grid_preset`，可按 `kind` 筛选，`top_k` 默认 5，范围 1 到 100。入库接口 `POST /api/runs/{run_id}/commit` 与导出接口共用 `selected` 和 `positions` 请求体。服务没有登录认证，启用资产库后请仅向可信客户端开放。

## 离线验证

```sh
python3 -m unittest -v studio.pixel_core.test_pixel_core studio.pack_gen.test_pack_gen studio.gacha_web.test_gacha_web
```

测试通过 httpx 模拟上游请求，只对临时批次执行真实的像素化、质检和导出。
