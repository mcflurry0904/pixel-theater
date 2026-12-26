# Pixel Theater 运行态制片 v0.1

在仓库根目录用 Python 3.11+ 执行。每部戏使用独立的 UTF-8 工作目录。只交换文本，程序只调用 protocol v0.1.1 做校验和确定性编译。不会渲染、生成媒体或封箱。

## 文件与责任

| 文件 | 内容与边界 |
| --- | --- |
| state.json | 当前阶段、轮次、最新校验、下一步。续跑锚点，不存密钥。 |
| source.md | 原始片源副本。只给编剧和剧本毒舌官。允许时间、比分和 200ms 延迟等事实描述。 |
| mounts.json | 挂载清单索引，路径相对工作目录，保留原包内媒体路径语义。包含 protocol/examples/builtin_apu/manifest.json。移交时保持相对路径或同步重新定位。 |
| script.md | 编剧完整 Markdown，按 Scene / Beat 分拍，每拍一个通道。严禁库存与工程参数。合法 BBCode 的 [p=180] 是气口。 |
| script-notes.md | 本轮剧本追问与修改方向，裁决后保留有效意见和人类补刀。 |
| casting.json | mapping 为抽象名到真实引用，states 绑定资产和状态，voice_blip 按角色名分配引用或直接合成声纹。fallbacks 为降级说明，missing 为 P0 视觉缺口。字段示例见 prompts/casting.md。 |
| asset-requests.md | 仅缺料时存在。工坊 2.0 表头依次为 id、kind、名称、描述、尺寸、分组、状态、帧数。尺寸 WxH，空分组或状态写 -。表外给剧名、风格、P0。 |
| draft.json | 通过校验的候选卡带，显式挂载 builtin_apu。禁止扫描线。协议错误原样回灌，包含 code、location、message。 |
| timeline.json | protocol.simulator.compile 的完整结果。事件保留 BBCode、rich_text_spans、实际起止和打断，快照保留机关与 bgm_mix。 |
| storyboard-readout.md | 时间轴的逐拍纯文本场记，列出站位、朝向、绑定、声纹、混音、动作落点及对白。 |
| fix-tickets.md | 独立裁判的 30 秒摘要和逐拍 P0/P1，裁决后记录有效票。 |
| rounds/ | 各轮 script_r1.md、casting_r1.json、draft_r1.json、tickets_r1.md 等快照，含内环失败尝试、裁决与锁拍拦截记录。历史卡带回放以工作目录为 base_dir。 |
| handoff-desk.json | 放行后的复核台交接清单，含候选卡带、清单、场记、审片摘要、剩余建议和降级说明。 |

## 混合拷打

1. init 复制片源、校验并挂载清单。write 只带片源开写。grill-script 独立读片源和剧本，生成分级追问。逐条采纳、驳回或补刀，合并后驱动整本修订。每次修订重审，人工轮数不限。明确批准才锁本。
2. cast 按锁本拆单。WAITING_ASSETS 时禁止批准、排戏和自动放行。用 cast --manifest 再挂载补料，同包替换、异包追加。无缺口时 grill-cast 可要求重选、覆写白名单或批准。
3. direct 先校验再编译，默认最多修复 3 次。初排自愈按错误字典修复整盘卡带，可改动场初实体、舞台或前序拍。grill-draft 仅向新裁判提供剧本、候选卡带和场记。每张有效票定位真实 scene_id 和 beat_id。只将点名拍按二元组写回旧稿，场级数据及其他拍保持原样，内环再修也沿用同一限制。返工漏掉点名拍时，用 E_STRUCTURE 提示导演从已发布稿重新落实原票，计入自愈次数。新稿重新编译并重新审片。人可驳回误判或明确拍板，自动模式必须解决 P0。批准后只移交 desk/。
4. 两类审查均返回 summary 和 items 的 JSON 对象，由编排器写 Markdown。剧本项为 priority、question、direction，审片项为 priority、scene_id、beat_id、issue、direction。P0 阻断自动放行，P1 为建议。人工要求返工时即使只有 P1 也重排。

## 命令速查

以下命令在仓库根目录依次执行。示例只用显式 mock，重跑请换新工作目录。

```sh
D=director/tmp/rehearsal
python3 -m director run --work-dir "$D" --provider mock --source director/examples/source.md --manifest protocol/examples/visual/manifest.json
python3 -m director grill-script --work-dir "$D" --accept-ai --human-notes "先眨眼再逞强"
python3 -m director grill-script --work-dir "$D" --approve
python3 -m director run --work-dir "$D"
python3 -m director grill-cast --work-dir "$D" --map 布景=art:bridge --approve
python3 -m director run --work-dir "$D"
python3 -m director grill-draft --work-dir "$D" --accept-ai --human-notes "P1 s1 b3 延长插播"
python3 -m director grill-draft --work-dir "$D" --approve
python3 -m director status --work-dir "$D"
```

- 首次 run 等价于 init 后推进。也可拆成 init、write、grill-script、cast、grill-cast、direct、grill-draft。run 默认只推进到待裁决处，重复调用复用当轮 AI 意见。status 显示 phase、script / cast / draft 轮次、最新 validation 和 next。单工作目录请串行写入。
- 三个 grill 命令在终端不带裁决参数时交互，可用 --interactive 强制逐项输入。非终端无裁决时只展示并暂停。剧本与审片先选 approve、revise 或 pause，选 revise 后逐条裁决和补刀。
- 单独传 --human-notes 或 --human-notes-file 只落实人工意见。--accept-ai 采纳 AI 条目，可同时补刀。--reject 2 可重复，驳回指定编号并采纳剩余条目。没有有效条目和补刀时停止返工。--approve 明确放行当前版本，包括人工决定豁免的意见，不能同时要求返工。移交时单独记录 waived_p0，与 P1 建议分开。
- --human-notes 或 --human-notes-file 接受 UTF-8。剧本和重选用自由文字。审片每行写 `P1 s1 / b3 延长插播`，定位也可写成 `s1/b3` 或 `s1 b3`，也接受与裁判同结构的单条 JSON、数组或带 items 的对象。选角 --map 可重复，限同类且已挂载的引用。重选与直接覆写分开执行。
- --manifest 可重复，路径相对调用位置。缺料时将 asset-requests.md 交工坊，用 `cast --manifest 新清单` 或 `run --manifest 新清单` 续跑。旧包原地补齐也可直接 cast。清单和媒体仍由上游维护，跨版本回放请保留原始包。
- run --auto 自动批准无 P0 的轮次，有 P0 时剧本合并全部意见，审片只修 P0。一次最多推进 32 步，未通过时可在断点继续。WAITING_ASSETS 始终暂停。direct、grill-draft 和 run 的 --max-heal-rounds 指每次初排或返工之后额外的纠错次数，可设为 0。超限返回非零，失败稿不替换可播稿。rounds/attempt_批次_步号.json 保留模型原稿，配套 _validation.json 记录合并后校验，intercepts_批次.json 记录被拦截的越权。
- 在 SCRIPT_REVIEW 阶段可直接编辑 script.md，再运行 `python3 -m director grill-script --work-dir "$D" --sync-manual`。通过标题、分拍通道和盲写检查后登记新快照，重置 reviewed 并清除当前旧意见，历史记录保留。下次 run 重新审查。同步时加 --approve 或同步后直接 --approve 可跳过 AI 审查并锁本。检查失败时保留手改内容，轮次不变。
- 工作区中的已审版本须与 rounds/ 快照一致。请通过裁决命令修订，避免手工改动锁本、选角、场记或卡带。handoff-desk.json 生成前再次校验、编译并比对完整时间轴。

## 模型和边界

新工作区默认 volc。--provider 选择写入 state.json，续跑沿用，显式指定可切换。mock 只用于固定三拍离线夹具，情节固定，补刀可试“眨眼”或“发抖”。真实调用不会回退到夹具。未配置凭证或模型、网络失败或非法响应均报错。只在需要模型调用时加载配置。

| Provider | 密钥 | 基址 | 默认模型 |
| --- | --- | --- | --- |
| volc | VOLCENGINE_API_KEY | VOLCENGINE_BASE_URL | VOLCENGINE_MODEL |
| openai | OPENAI_API_KEY | OPENAI_BASE_URL | OPENAI_MODEL |

环境变量优先于仓库根 .env。DIRECTOR_HTTP_TIMEOUT 设定 HTTP 超时秒数，默认 240，须为有限正数。基址允许带或不带 /chat/completions。模型和推理强度依次查命令行覆盖、角色变量、通用变量。例如 `--model writer=名称 --reasoning-effort critic=high`、`VOLCENGINE_SCRIPT_CRITIC_MODEL`、`OPENAI_CRITIC_REASONING_EFFORT`、`OPENAI_REASONING_EFFORT`。角色为 writer、script_critic、casting、director、critic。命令行模型参数只对本次调用生效。每次仅发系统规范和本角色的文本材料。片源、剧本与补刀均禁止库存引用及舞台参数。剧本与补刀另禁毫秒时间轴。模型回复允许首尾空白及包裹全文的一层 JSON、Markdown 或无语言代码围栏。剧本分拍通道统一为 [Live]、[Spotlight] 或 [Overlay]。

编译与校验由 protocol 公开接口执行。工坊槽位与 atlas 的统一索引、声纹约束复用 protocol 内部读取和 Schema 检查函数，协议升级时需复跑 `python3 -m director eval`。评测完全离线，用字段级断言核对工坊 Markdown 契约。
