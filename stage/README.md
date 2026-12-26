# Stage v0.1

从本目录运行。输入为协议编译的 `timeline.json` 和媒体文件。运行时按挂载的 manifest 所在目录定位图片和音频，使用时间轴内嵌的资产索引。若编译输出与原卡带不在同一目录，导出时加 `--base-dir <原卡带目录>`。运行时无需 Python。

## 原生导出

需要 Rust、Cargo。视频和动图需要系统的 FFmpeg，验收还需要 ffprobe、Python 3.11+ 和带 libx264、AAC、libvorbis、palettegen、paletteuse 的 FFmpeg。

```sh
cargo build --release -p stage-cli
cli=target/release/stage-cli
t=fixtures/timeline.json
$cli inspect "$t"
$cli render-frame "$t" --at-ms 800 --scale 4 --out target/frame.png
$cli render-audio "$t" --out target/show.wav
$cli render-gif "$t" --fps 30 --scale 4 --start-ms 0 --end-ms 1000 --out target/clip.gif
$cli render-mp4 "$t" --fps 60 --width 3840 --height 2160 --encoder auto --out target/show.mp4
```

- `--encoder auto` 先用单帧试编码探测设备，再按实际输出尺寸尝试硬编，失败回退到 libx264 CRF 16。`hw` 在硬编不可用时返回错误，`software` 固定使用 libx264。
- 指定宽高时等比取最大整数倍并居中填黑。指定 `--scale` 时按倍数直接输出，4:2:0 所需的偶数宽高用右侧或下方 1 px 黑边补齐。动图共用全局色板，禁用抖色。源片超过 GIF 的 256 色容量时仍需量化。视频帧数向上取整，音频按精确毫秒取样。
- 默认依次尝试硬件适配器、软件适配器、CPU 参考后端。可用 `WGPU_BACKEND=vulkan` 指定后端。没有显示设备的 Linux 可以使用 Mesa Lavapipe。

## Web 试映

安装与 Cargo.lock 配套的 wasm-bindgen CLI。生成文件写入已忽略的 `web/pkg/`。

```sh
rustup target add wasm32-unknown-unknown
cargo install wasm-bindgen-cli --version 0.2.105 --locked
cargo build --release --target wasm32-unknown-unknown -p stage-wasm
wasm-bindgen --target web --out-dir web/pkg target/wasm32-unknown-unknown/release/stage_wasm.wasm
python3 -m http.server 8080 --bind 127.0.0.1
```

访问 [试映页](http://127.0.0.1:8080/web/)，默认加载夹具。时间轴地址相对页面，媒体路径相对时间轴。宿主调用 `load_timeline(json)` 后按 `asset_paths()` 逐项 `set_asset(path, bytes)`。用 `duration_ms()`、`frame_size()` 查询时长与尺寸。`render_frame_at(ms)` 返回紧排 RGBA8，`render_audio_pcm()` 返回 48 kHz 左右交错的 Float32。页面用音频时钟驱动画面，整片音频驻留内存，适于短片。

## 内核约定

- **stage-core** 通过拍首快照和已排序事件随机访问画面。所有活动窗口为左闭右开。文字按 Unicode 码点和标点权重分配整数时间窗，窗首显字，窗尾结束发音，气口单独保留。最后一窗结束加尾部气口对齐计划终点。抢话直接截掉后续窗口。默认独立下栏高 44 px，叠加布局使用声明的安全区。内嵌字体与授权见 [assets](assets/README.md)。
- **stage-audio** 在加载时准备媒体、独立声部及音量曲线。用 `Mixer::render(start_sample, block)` 拉取任意 PCM 块。仅内置原创四声部曲目 `skip`，其他 ID 报告缺失。文件支持 WAV PCM 与 Ogg Vorbis。`file::soundfont` 为宿主提供 SF2 合成器入口。时间轴没有音色库指令时不会加载或触发。
- **stage-gpu** 将同一组整数绘制指令交给 WGSL 或 CPU。第一遍在逻辑分辨率上合成，第二遍按整数倍读取纹素。视频管道只传逻辑帧，交给 FFmpeg 放大。渲染器按相对路径缓存已解码资源，切换媒体包时应新建实例。
- **stage-cli** 负责文件、适配器信息和编码器子进程。**stage-wasm** 使用相同的 CPU 帧缓冲与混音器，浏览器 API 只在 HTML 中调用。

## 复验

```sh
cargo test --workspace -- --nocapture
cargo clippy --workspace --all-targets -- -D warnings
cargo check -p stage-wasm --target wasm32-unknown-unknown
# 已构建原生 release 和 web/pkg 后，可用 Node 24 对比五帧与全片音频
node web/verify.mjs
```

`STAGE_REQUIRE_GPU=1 cargo test -p stage-gpu` 要求实际执行着色器。完整测试会在临时目录生成并解码 4K/60fps 视频、GIF、PNG 和 WAV。在仓库内还会核对编译结果、目录改动与分支。测试使用已随附的媒体，只有重新生成夹具才需要 Pillow。运行 `python3 -B fixtures/generate.py` 可重画 PNG、同步合成清单并调用协议编译器。
