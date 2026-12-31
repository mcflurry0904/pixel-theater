# Pixel Theater 工程宪章（AGENTS.md）

本文件面向开发态编码 Agent，定义仓库边界、契约流转与不可逾越的架构铁律。修改任意模块代码前，必须先核对本文件及对应深度规范。

---

## 1. 项目定位

**Pixel Theater（像素剧场）** 是一套与具体业务领域彻底解耦的通用像素戏剧生产与放映系统。
外部题材（软件架构复盘、会议记录、科普故事、原创短剧）均作为外挂片源进入流水线，最终打包为自包含卡带输入放映引擎播放。

---

## 2. 目录结构与契约边界

```text
pixel-theater/
├── AGENTS.md           # 开发态总宪章（本文件）
├── docs/               # 架构边界与设计文档
├── protocol/           # 1. 卡带协议：全局唯一事实源（Schema + 静态校验器）
├── studio/             # 2. 演员工坊：美术/音效生产流水线，产出 manifest.json 与资产包
├── director/           # 3. 导演流水线：运行态编剧、导演、审片模块与 Prompt 规范
├── pixel_theater/      # 统一 Agent-Native CLI（纯标准库，三层配置隔离）
├── theater.toml        # 稳定非机密默认配置（个人覆盖用 theater.local.toml）
├── desk/               # 4. 审片复核台：可视化逐拍预演、人工轻改、封箱定稿
├── stage/              # 5. 纯粹放映引擎：吃进合法卡带直接渲染输出（4K 实机/录屏）
└── cartridges/         # 6. 外挂剧目卡带目录（每部剧独立子目录，删除任意剧目不影响核心运行）
```

### 模块输入/输出契约（单向流转）

| 模块 | 唯一输入 | 唯一输出 |
| :--- | :--- | :--- |
| `protocol/` | 舞台通用演出抽象 | `cartridge.schema.json`、`manifest.schema.json`、静态校验器 |
| `studio/` | 风格规范 / 资产缺口单（`asset-requests.md`） | 资产文件 + `manifest.json` |
| `director/` | 事实素材包 + `manifest.json` + 协议 | `script.md` → `draft.json` → `fix-tickets.md` |
| `desk/` | `draft.json` + 审片摘要 + 资产包 | 定稿卡带（`locked-cartridge.json`） |
| `stage/` | 任意合规卡带 + 资产包 | 4K 实机渲染画面 / 导出视频 |

---

## 3. 核心名词一句话边界

* **片源（Source）**：客观事实与原始灵感，不含戏剧改写与镜头设计。
* **剧本（Script / `script.md`）**：纯戏剧意图文档，供人类审阅并作为导演上游输入，不含任何渲染参数与资产 ID。
* **资产包（Asset Pack）**：对齐切片的视觉/听觉零件库与 `manifest.json` 索引，不含剧情逻辑。
* **卡带（Cartridge）**：可执行的帧级演出总谱，绑定具体资产 ID、坐标、时间轴与声画指令。
* **协议（Protocol）**：全局静态数据结构定义与校验规则，与具体剧目无关。

---

## 4. 架构铁律（严禁违反）

1. **核心零业务耦合**：`protocol/`、`desk/`、`stage/` 三个目录严禁出现任何具体项目名或业务领域词汇。
2. **剧本零工程参数**：`script.md` 严禁出现像素坐标、画布尺寸、资产 ID、镜头焦段、毫秒时间轴、遮罩透明度或代码逻辑。
3. **编剧与库存隔离**：编剧模块严禁读取 `studio/manifest.json`，创作仅围绕戏剧意图展开。
4. **导演严禁虚构资产**：导演绑定的所有资产 ID 必须真实存在于 `manifest.json`；缺料时输出 `asset-requests.md` 或按规则降级替代。
5. **审片上下文独立且只读**：审片裁判独立读取 `draft.json` 与 `script.md`，只输出结构化修改单 `fix-tickets.md`，严禁直接修改剧本或卡带。
6. **引擎纯粹执行**：`stage/` 严格按卡带指令渲染，严禁内置业务逻辑、自动纠错或自动补戏。
7. **开发态与运行态分离**：前后端、架构、测试等研发角色属于开发态协作分工；编剧、导演、审片、工坊属于运行态系统模块，两者严格分离。

---

## 5. 深度规范索引

修改对应模块前，按需阅读以下文档：

* **完整产物与模块边界矩阵**：`docs/boundaries.md`
* **运行态编剧模块规范**：`director/prompts/writer.md`
* **运行态导演模块规范**：`director/prompts/director.md`
* **运行态审片裁判规范**：`director/prompts/critic.md`
* **卡带与资产清单 Schema**：`protocol/`（已冻结 v0.1.1，纯标准库零三方依赖）
* **当前模块状态**：`protocol/` v0.1.1 已冻结；`director/` 已实现五角色（`writer`、`script_critic`、`casting`、`director`、`critic`）与 `director/SPEC.md`；`studio/asset_lib/`（DB/S3）降级为完全可选的休眠模块；`desk/` 暂缓；`stage/` 为 Rust/WGPU+WASM 零扫描线纯净放映引擎；`pixel_theater/` 为纯标准库统一 CLI（`doctor`/`status`/`step`/`asset`/`render`/`verify`/`describe`）。
