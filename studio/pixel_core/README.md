# 真像素标准化与质检 CLI

在仓库根目录运行。复现实测环境使用 Python 3.12 和 `requirements.txt` 中的版本。

```sh
python3 -m pip install -r studio/pixel_core/requirements.txt
python3 -m studio.pixel_core studio/pixel_core/examples/fox.png --max-side 40 --palette endesga32 --remove-bg --trim -o out
```

每次处理一张 PNG 或 JPEG，默认在原文件旁写出下列三个文件。可用 `-o` 指定输出目录，同名产物会覆盖。写入任一 PNG 前先移除旧报告，避免中途失败时沿用上次的质检结果。

| 文件 | 内容 |
| --- | --- |
| `<name>.pixel.png` | 逻辑分辨率的 RGBA 图 |
| `<name>.preview8x.png` | 最近邻放大 8 倍，每个逻辑像素对应一个 8×8 同色块 |
| `<name>.qa.json` | 回读两张 PNG 后的质检结果和锚点 |

## 参数与约定

- 用 `--width 32 --height 32` 强制指定网格，宽高比不同时会拉伸。只传一边或用 `--max-side 48` 时保留比例，另一边四舍五入且至少为 1。默认最长边 32。
- 按 EXIF 方向读取原图。`--remove-bg` 适用于边缘以纯色或近纯色为主的图片。按边界上 Alpha 至少为 128 的像素估计底色，移除与外边界四连通的近色区域，保留封闭的同色细节。每通道容差由 `--bg-tolerance` 指定，默认 32，范围 0 到 255。边界上至少一半像素的 Alpha 低于 128 时跳过去背。
- 去背时沿八个方向各采样最多 4 个原图像素，根据底色与邻近前景色估算边缘覆盖率，逐层清除光晕并还原混色。低对比度边缘或贴着背景的浅色描边可能难以区分。去背和混色处理完成后，Alpha 小于 128 的像素归零，其余设为 255。透明像素的 RGB 也清零。
- `--resample nearest` 默认最近邻。降采样时，`mode` 在整个网格块上统计众数，`center` 先从每侧去掉约四分之一再统计。先投票决定透明度，再统计不透明像素映射到色板后的颜色。平票优先保留块中心样本，不混合颜色。
- `--despeckle` 只处理被相同颜色八邻域包围的孤立不透明点，保留细线、孔洞和纯粒子图。眼睛等单点细节也可能消失，默认关闭。`--outline auto` 以色板最暗色沿外部透明区添加四邻域 1px 描边，也可传 `--outline '#181425'` 选最近色。轮廓限制在逻辑画布内，贴边素材需预留 1px 透明空间。
- 采样及可选精修后，`--trim` 会紧裁透明边缘，因此最终尺寸可能小于指定网格。`anchor` 使用最终图片左上角为原点的像素边界坐标，向右、向下为正。取可见包围盒底边中点，横坐标允许半像素，纵坐标可等于图高。
- `--palette` 可选 `pico8`（默认）、`endesga32`、`gameboy4` 或 UTF-8 JSON 文件路径。文件示例为 `["#181425", "ff0044", "#FFFFFF"]`。按 RGB 欧氏距离最近色映射，平局取靠前颜色，固定关闭抖动。
- 质检通过返回 0，质检失败返回 1，命令行参数解析错误返回 2。全透明图保留网格，锚点为 `null`，质检失败。

## 平铺、精灵表与 Python API

`--tile` 额外写出 `<name>.tile3x3.png`，报告中 `tile.seamless` 表示左右、上下两组对边逐像素相等，忽略全透明区 RGB。横纵不匹配像素数分别在 `horizontal_mismatches`、`vertical_mismatches` 中。接缝检测独立于基础像素质检 `passed`，纹理过渡是否自然仍需看预览。

```sh
python3 -m studio.pixel_core studio/pixel_core/examples/robot.png --max-side 32 --resample mode --outline auto -o out
python3 -m studio.pixel_core.sheets studio/pixel_core/examples/robot.pixel.png out/robot.pixel.png -o out/sheet --palette pico8 --fps 8 --gif
```

精灵表工具先读取各单帧 PNG，验证色板、透明度、Mixels 和可见内容，再按输入顺序水平拼接。不同大小的帧按底部居中放入同一规格的透明格，不缩放。保存后回读 `spritesheet.png` 并逐帧裁切复检。`atlas.json` 的 `frames` 按顺序记录原图矩形 `x/y/w/h`、格子原点 `cell_x/cell_y`、相对原图的底部锚点 `anchor`。可选的 `preview.gif` 使用最近邻 8× 放大，保留透明索引，最多支持 255 种不透明颜色，帧率 1 至 60，时长以 GIF 的 10ms 为单位取整。

```python
from studio.pixel_core.core import load_palette, normalize, tile_check, verify_files
from studio.pixel_core.sheets import build_sheet

palette = load_palette("pico8")  # RGB 元组列表
qa = verify_files("out/robot.pixel.png", "out/robot.preview8x.png", palette)
atlas = build_sheet(["studio/pixel_core/examples/robot.pixel.png", "out/robot.pixel.png"],
                    "out/sheet", palette, names=["idle", "outlined"], gif=True)
```

## 去背性能对比

在同一台云端机器上测试完整 `clear_background`，白底深色圆形带 4px 光晕和封闭白色高光，容差 32。表中为中位耗时，不计构图、复制或磁盘 I/O。基准脚本对新旧输出逐像素比对，两种尺寸完全一致。实际速度与图像连通区域有关。

| 图像 | 次数 | Pillow floodfill | 四连通扫描线 | 提速 |
| --- | ---: | ---: | ---: | ---: |
| 1024×1024 | 5 | 1427.073 ms | 99.437 ms | 14.35× |
| 2048×2048 | 3 | 9656.878 ms | 343.970 ms | 28.07× |

```sh
python3 -m studio.pixel_core.benchmark --side 1024 --repeat 5
python3 -m studio.pixel_core.benchmark --side 2048 --repeat 3
```

## 质检与复现

`logical_size` 记录最终宽高。`unique_colors` 只统计完全不透明的 RGB，记录实际颜色数和是否全部命中色板。通过要求有可见内容、无色板外颜色、无半透明像素、无 Mixels 告警。

`preview_exact_8x` 逐像素核实尺寸及每个块的 RGBA。一旦不匹配就触发 `mixels_warning`。逻辑图还会检查连续相同行或列的重复次数，以及局部 1×、2×、3× 纯色方格。不同倍率的连续方格或同色衬底上的三种独立方块都会触发告警。逻辑图检测为启发式检查，可能误判刻意绘制的方格纹理或漏掉不规则残影。

```sh
python3 -m studio.pixel_core.fixtures && python3 -m unittest -v studio.pixel_core.test_pixel_core
```

夹具脚本用固定参数生成原图，依次启动真实 CLI，另存人工对比图。对比图左侧为原图，右侧为实际 8 倍预览，棋盘格只用于展示透明区域。

| 样本 | 输入特征 | 使用参数 |
| --- | --- | --- |
| [机器人](examples/robot.compare.png) | 圆角、抗锯齿、半透明光晕 | `--width 32 --height 32 --palette pico8` |
| [狐狸](examples/fox.compare.png) | 纯色底、渐变剪影 | `--max-side 40 --palette endesga32 --remove-bg --trim` |
| [灯塔](examples/lighthouse.compare.png) | 不规则长宽、噪声、JPEG 压缩 | `--max-side 48 --palette gameboy4` |
