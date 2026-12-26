# 卡带协议 v0.1

导演输出 UTF-8 JSON。复核台和放映端共用同一次编译结果。结构以
[卡带 Schema](schemas/cartridge.schema.json) 和 [清单 Schema](schemas/manifest.schema.json)
为准（Draft 2020-12），再由校验器检查跨文件引用、整数表示、时序与物理约束。
仅需 Python 3.11+ 标准库。在仓库根目录执行

```sh
python3 -m protocol validate-manifest protocol/examples/visual/manifest.json --json
python3 -m protocol validate protocol/examples/office_comedy.json --json
python3 -m protocol compile protocol/examples/office_comedy.json --out protocol/timeline.json
python3 -m protocol eval --json
```

省略 `--out` 时标准输出为时间轴 JSON。校验与评测可省略 `--json` 查看摘要。
示例为卡带和清单夹具，不附带图像或音频二进制文件。
有错误或评测失败时退出非零。仅有告警仍可编译。下表中 `?` 为可选，数组按书写顺序。
ID 非空，不含空白和冒号。引用统一为 `<pack_id>:<asset_id>`。文本至少有一个非空白字符。

## 包与引用

| 对象 | 字段与约束 |
| --- | --- |
| 卡带 | `version` 固定为字符串 `0.1`，`asset_packs`、`scenes` 均为非空数组，另有 `stage`、`display?` |
| 挂载项 | `pack_id` 唯一且与清单一致，`manifest` 相对卡带文件定位。包内媒体路径相对清单。静态检查到清单为止，不解码媒体 |
| 原生清单 | `version` 为 `0.1`，`pack_id`，非空 `assets` 以本地 ID 作键。含视觉的包须声明 `grid_preset`、`logical_canvas`、`perspective`、`palette_id`。前三项逐包与舞台相等，色板可用内置名或 `custom_<hash>` |
| 视觉项 | `kind` 取 background、character、prop、vfx、overlay、icon、ui、tile。必填 `logical_size` 为每帧正整数宽高。可选 `anchor` 为 top_left、bottom_center 或整数对。背景默认左上，其余默认底部中心。支持单图 `path` 或 `states` 状态名映射 |
| 状态 | `path?` 覆写资产路径，每个状态至少给出 path 或 frames，无公共路径时每个状态自带路径。横向单行精灵表 `frames?` 给出从 0 起的帧索引数组，缺省取首帧。`frame_ms?` 是正整数，缺省 100 |
| 音频项 | `kind` 为 bgm 或 sfx，`path`，正整数 `duration_ms`，布尔 `loop`。纯音频包不要求画风 |

工坊映射清单可直接挂载。保留 `pack_id`、`perspective`、`palette_id`，把 `canvas_size` 与各槽
`logical_size` 的 `width`、`height` 转为整数对。`grid_preset` 缺失时按背景尺寸集合推断，
仅有 240×135 时取 crisp，其他取 retro。`slots` 键就是资产 ID。按 `kind`、`group` 归集状态。
有 `frame` 或 `frame_count` 但未声明 `state` 的槽位使用 `default_state = "default"`。
同状态的 `frame` 从 1 起、共 `frame_count` 帧。`states` 中各状态的 `paths` 和 `slots` 按帧号升序排列，
逐帧使用该槽的尺寸与锚点。原槽仍可独立引用。
工坊测得的 `anchor.x` 与背景预览 `position.x` 可能是半整数，归一时对锚点就近取偶，背景
使用左上锚点，预览摆位不参与演出。若提供 background 则须为空或指向背景槽，draw_order 须逐一覆盖所有槽，frame 不得大于 frame_count。工坊只读元数据包括

- 包的 `run_id`、`prompt`、`style`、`palette`、`palette_colors`、`palette_path`、`position_space`、可空 `background`、`draw_order`、`order_version`、`style_pack`、`art_direction`、`scene_context`。
- 槽的 `label`、`description`、`appearance`、`summary`、`require_cutout`、`keep_main_component`、`segment`、`sha256`、`source`、`qa` 和预览坐标 `x`、`y`。

## 舞台、分场与分拍

坐标原点在左上，右下为正。尺寸、位移、振幅、时间和坐标严格采用 JSON 整数字面量，
包括整值浮点数和布尔值在内的其他表示均拒绝。画布为半开区间 [0,w) × [0,h)。
实体按原始逻辑像素 1∶1 登场，禁止 `scale`。画面插值先按有理数线性计算再吸附至最近整数，正中取偶。

| 对象 | 字段与默认值 |
| --- | --- |
| stage | `grid_preset` 如 crisp、retro 或自定义名，正整数对 `logical_canvas`，`perspective` 如 side_view，`pixel_snap` 必须为 true，`dialogue_box?` |
| display | `crt_scanlines?`、`contact_shadow?` 均默认 true |
| dialogue_box | `layout?` 缺省 bottom_dock 独立下栏，bottom_overlay_safe 必填正整数 `safe_height`，脚底须低于数值 h − safe_height。`border_preset?`、`font_preset?` 指定像素边框与字体 |
| Scene | `id` 全片唯一，`background` 背景引用，`entities` 初始实体数组，非空 `beats`。`transition_in?`、`transition_out?` 各自独立计时 |
| 转场 | `type` 为 cut、stepped_fade、iris_wipe、pixel_curtain、intertitle，`duration_ms?` 非负，`text?` 为字幕。intertitle 两者必填 |
| 实体 | `id` 场内存活时唯一，视觉引用 `asset`，锚点 `position` 为 [x,y]，`state?`，`facing?` 为 left 或默认 right，`filter?`，视觉头像 `portrait?`，`voice_blip?` 含蹦字音效 `asset`、非负 `interval_ms?` |
| Beat | `id` 场内唯一，`channel` 为 live、spotlight、overlay，`world?`、`camera?`、`overlay?`、`events` 数组。overlay 通道须显式激活且轨道非空 |
| world | `paused?` 默认 false，`dim_mode?` 为默认 none、stepped、dither，`dim_level?` 为 0 至 3，缺省 0 |
| camera | `zoom?` 为 1、2、3，默认 1，`target?` 为拍初存活实体 ID 或坐标对，默认无聚焦，`pan_ms?` 默认 0，`clamp_to_bounds?` 默认 true 锁边 |
| overlay | `active?` 默认 false，`layout?` 为默认 center_card、split_top、diagram，`tracks?` 默认空数组 |
| 轨道项 | 非负 `at_ms`、正整数 `duration_ms`、`position?`，`text` 和视觉 `asset` 至少一个。可随资产给出动画 `state` |

每场从默认机关开始。合并本拍覆写前，live 复原 world、camera、overlay，spotlight 继承 world 和 camera，
仅复原 overlay。两者均先关闭遮罩、将布局恢复为 center_card 并清空轨道，旧轨道不计入本拍时长。
overlay 通道继承三组机关，仍须显式开启并提供本拍轨道。暂停、顿帧和压暗只影响画面，不阻塞明确编排的事件。
未指定状态时，工坊槽先用原状态，原生单图先用公共路径，仅有状态图则取 idle 或按名称排序的首项。
状态、滤镜、存活、朝向、绑定和坐标延续至下一拍。换场隔离全部实体，保留主音轨和声明延续的循环音效。

## 事件速查

每项有拍内唯一的 `id`、`type`，以及二选一的非负 `at_ms` 或 `after` 加可选有符号
`offset_ms`（默认 0）。每拍自 0 开始。先按依赖计算计划起止，after 从上游**计划结束**计，
可前向引用。再按开始时间排序，同刻依赖在前，独立事件依声明顺序。
`interrupts` 仅能指向本拍已开始且仍在说话的上游 say，截短实际结束时间，既定触发时间不重排。
同拍所有 say 共用一个底部对话框。完成 say 和 cut_in 的打断后，按实际执行顺序检查对白。
后句可在前句结束的同一毫秒开始。若早于前句实际结束时间，报错定位到后句事件。

| type | 载荷与效果 |
| --- | --- |
| move | `entity`、整数对 `to`、非负 `duration_ms`。`facing_mode?` 为默认 auto、keep、backward，分别顺行、保持、逆行，同 X 不变 |
| set_state / set_filter | `entity` 和 `state` 或 `filter`。滤镜为默认 none、grayscale、flash_white、silhouette |
| face | `entity`、`facing` 为 left、right 或 `target:<entity_id>`，按此刻双方 X 决定，同 X 不变 |
| spawn / despawn | 前者 `entity` 是完整实体对象，后者是存活 ID。销毁宿主时直接子件就地解绑 |
| attach / detach | `entity` 为子件，绑定另需 `host`，`offset?` 为朝右时的偏移对，默认 [0,0]。朝左镜像水平偏移，逐级同步朝向，解绑保留瞬时位置 |
| jitter / emote | `entity`、正 `duration_ms`。前者需 `amplitude` 取 1 或 2。后者需 `symbol` 取 !、?、sweat、vein、cloud、ellipsis 或至多两字，跟随宿主 |
| hitstop / camera_shake | 正 `duration_ms`。震屏另需正整数 `amplitude`，`clamp_to_bounds?` 固定 true |
| say | `entity`、`speaker_name?`、`text`、正整数 `cps`、`portrait_state?`、`box_style` 取 normal、highlight、shout，`interrupts?`。时长为字符数 × 1000 / cps 向上取整 |
| bgm_play / bgm_stop | 前者 `asset` 顶替单主轨，后者 `hard_cut?` 为 true 时戛然而止，缺省 false |
| sfx | `asset`，`loop?` 覆写音效清单，`persist_across_scenes?` 缺省 false |
| cut_in | `entity`、`portrait_asset?`、`crop_scale?`、`shout_text`、整数角度 `slash_angle`、`palette_accent`、正 `duration_ms`、非负 `hitstop_ms`、`interrupts?`。无专用图时须以 2 或 3 倍裁切上半身 |

未指明时长的指令瞬时触发。角色静止间距至少 8 逻辑像素（欧氏距离），只检查未挂载的角色。
在入场和各动作边界检查，允许途中擦肩。同一时刻的落点统一检查。
绑定期间由宿主控制移动和朝向，子件须先解绑才能自行移动或转向。同一实体的两段移动不可重叠。左右边缘距锚点不足 4 像素时提示审片。

## 编译交接与诊断

`validator.validate`、`validator.validate_manifest` 接受路径或字典。卡带字典可传 `base_dir` 定位挂载。
返回 `ok`、`errors`、`warnings`。每条含 `code`、`severity`（error 或 warning）、`message`、
`location`（从根开始的字段路径）。`simulator.compile` 输入同卡带校验，失败抛出携带报告的
`ValidationError`。成功直接返回 `compiled_timeline` 字典，含版本、挂载、按完整引用索引的 `assets`、显示、舞台和 `scenes`。
每场保留背景和转场。每拍含 `id`、`channel`、`duration_ms`、`initial`、`events`、`final`。
事件含解析后的 `start_ms`、`end_ms`。快照给出按 ID 索引的存活 `entities`、三组机关、
`bgm` 及其 `bgm_offset_ms` 与按引用索引的 `looping_sfx`（含 `offset_ms` 和延续标志），可直接从拍首恢复。
实体 `attached_to` 指向宿主或为空，绑定时保留原始 `offset`。位移保留实际起点 `from`，位移和转向均给出 `resolved_facing`。

| 阻断码 | 触发条件 |
| --- | --- |
| E_REQUIRED | 缺必填字段 |
| E_ENUM | 枚举值或常量错误 |
| E_STRUCTURE | 类型、格式、数量、额外字段或 JSON 非法 |
| E_PIXEL_COORDINATE | 坐标、偏移或振幅非整数 |
| E_PIXEL_SIZE | 尺寸非正整数 |
| E_PIXEL_FRACTIONAL_ZOOM | 缩放非整数或不在 1 至 3 |
| E_PIXEL_ENTITY_SCALE | 单实体声明 scale |
| E_DURATION | 时长负数、非整数或未达到相应下限 |
| E_MANIFEST_MISSING | 挂载文件不存在或不可读 |
| E_MANIFEST_INVALID | 清单结构或内容无效 |
| E_PACK_ID | 挂载 ID 重复或与清单不符 |
| E_ASSET_UNKNOWN | 包或资产不存在 |
| E_STATE_UNKNOWN | 资产缺少所指状态或未绑定所需头像 |
| E_BACKGROUND_KIND | 背景类型不符 |
| E_BGM_KIND | 主轨类型不符 |
| E_SFX_KIND | 音效或蹦字音色类型不符 |
| E_VISUAL_KIND | 实体、头像或插播引用了音频 |
| E_GRID_MISMATCH | 网格档位不符 |
| E_CANVAS_MISMATCH | 逻辑画布不符 |
| E_PERSPECTIVE_MISMATCH | 视角不符 |
| E_SCENE_DUPLICATE | 场 ID 重复 |
| E_BEAT_DUPLICATE | 拍 ID 重复 |
| E_ENTITY_UNKNOWN | 未声明或尚未登场 |
| E_ENTITY_DEAD | 驱动已退场实体 |
| E_ENTITY_DUPLICATE | 初始实体重复 |
| E_SPAWN_DUPLICATE | 重复生成存活实体 |
| E_ATTACH_HOST_UNKNOWN | 宿主不存在 |
| E_ATTACH_HOST_DEAD | 宿主已退场 |
| E_MOTION_CONFLICT | 绑定子件被独立驱动或同一实体有重叠位移 |
| E_ATTACH_CYCLE | 绑定成环或自挂 |
| E_FACE_TARGET_UNKNOWN | 转向目标不存在 |
| E_FACE_TARGET_DEAD | 转向目标已退场 |
| E_EVENT_DUPLICATE | 本拍事件 ID 重复 |
| E_TIMING | 绝对和相对时间写法冲突或缺失 |
| E_AFTER_UNKNOWN | after 目标不在本拍 |
| E_AFTER_CYCLE | after 依赖成环 |
| E_START_NEGATIVE | 起点为负 |
| E_INTERRUPT_UNKNOWN | 打断目标不在本拍 |
| E_INTERRUPT_TYPE | 打断目标不是 say |
| E_INTERRUPT_ORDER | 打断自己、未来或已结束的对白 |
| E_DIALOGUE_OVERLAP | 后句开始时，底部对话框中的前句仍未结束 |
| E_OVERLAY_INACTIVE | 插播通道未显式开启 |
| E_OVERLAY_EMPTY | 插播通道缺轨道或轨道为空 |
| E_CUT_IN_CROP | 缺少所需裁切倍率或倍率非法 |
| E_CUT_IN_ENTITY | 切入角色缺失或不存活 |
| E_POSITION_BOUNDS | 初始、生成或绑定站位越界 |
| E_MOVE_BOUNDS | 移动落点越界 |
| E_DIALOGUE_SAFE | 脚底进入底部安全区或保留区超高 |
| E_COLLISION | 静止角色间距不足 |

| 提示码 | 触发条件 |
| --- | --- |
| W_DIALOGUE_TOO_LONG | 单句超过 25 个字符 |
| W_CUT_IN_OVERUSE | 全片切入超过两次 |
| W_SPOTLIGHT_WEAK | 特写压暗等级 0，镜头 1 倍且无聚焦 |
| W_CHARACTER_EDGE | 角色静止位置过于靠边 |
