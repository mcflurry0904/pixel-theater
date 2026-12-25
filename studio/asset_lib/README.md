# 真像素资产库

从仓库根目录运行。资产库接收[抽卡台](../gacha_web/README.md)导出的标准定稿 ZIP，可用 CLI 或 Python 独立操作。与订单模块共享 `studio.style_pack` 和 `pixel_core`，无需启动工作台或安装生图通道。原来的本地抽卡和 ZIP 导出不需要安装 S3 或 PostgreSQL 驱动。

## 本地联调

使用 Python 3.12、Docker Compose v2 和 BuildKit。在 Linux amd64 或 arm64 容器环境中运行以下命令。

```sh
python3 -m pip install -r studio/asset_lib/requirements.txt
docker compose -f studio/asset_lib/docker-compose.yml up -d --build
docker compose -f studio/asset_lib/docker-compose.yml ps -a

export DATABASE_URL=postgresql://pixel:local-pixel@127.0.0.1:5432/pixel
export S3_ENDPOINT_URL=http://127.0.0.1:9000
export S3_BUCKET=pixel-assets
export S3_ACCESS_KEY_ID=localpixel
export S3_SECRET_ACCESS_KEY=local-pixel-storage
```

等 PostgreSQL 显示 healthy、建桶任务 create-bucket 显示 Exited (0) 后再入库。数据存在 Docker 命名卷中。结束时可用 `docker compose -f studio/asset_lib/docker-compose.yml down` 释放端口并保留数据。

MinIO 社区版已归档。Compose 从官方 GitHub Releases 获取指定版本的 MinIO 和 mc，校验 SHA-256 后构建本地镜像。示例凭证、回环端口及归档版本仅供本地联调。生产请使用托管 PostgreSQL 和预建的私有 S3 桶，将上面五项替换成自己的连接信息。S3 端点可带路径，例如 Supabase 的 `/storage/v1/s3`。按服务商要求提供 `S3_REGION`，默认 `us-east-1`，R2 可用 `auto`。需要 HeadObject、PutObject 权限及识别缺失对象的权限。写入使用 SigV4 和 If-None-Match 条件。

## 向量服务

从环境或密钥管理器注入密钥。选择一种服务，并在初始化数据库前确定模型的输出维度。

| 变量 | 配置 |
| --- | --- |
| `EMBEDDING_PROVIDER` | `volc` 或 `openai`。只配置一方的模型名时可省略 |
| `VOLCENGINE_API_KEY`、`VOLCENGINE_EMBEDDING_MODEL` | 方舟密钥、支持 Embedding 的模型或接入点 ID |
| `VOLCENGINE_EMBEDDING_URL` | 可选完整接口地址，默认 `https://ark.cn-beijing.volces.com/api/v3/embeddings`。模型名以 `doubao-embedding-vision` 开头时自动使用 `/embeddings/multimodal`。多模态接入点 ID 请显式设置对应 URL |
| `OPENAI_API_KEY`、`OPENAI_EMBEDDING_MODEL` | OpenAI 兼容服务的访问令牌和模型名 |
| `OPENAI_BASE_URL` | 可选服务根路径，默认 `https://api.openai.com/v1`，程序追加 `/embeddings` |
| `EMBEDDING_DIMENSIONS` | 默认 1536，允许 1 到 4000。方舟及 OpenAI text-embedding-3 系列会请求此维度，其他兼容端点应配置为模型原生输出维度 |

向量端点使用 HTTPS，本机回环端点也支持 HTTP。鉴权、超时、维度、顺序、全零或非有限数值异常都会报错。语义文本按行拼接中文名、槽位 ID、描述、风格和整包提示词。旧版 ZIP 缺少描述时使用来源提示词。入库时这些文字会发送到所选向量服务，PNG 只上传到所选 S3 桶。

## 命令

```sh
python3 -m studio.asset_lib init-db
python3 -m studio.asset_lib commit /path/to/export.zip
python3 -m studio.asset_lib search "蓝色汽水罐" --palette endesga32 --perspective side_view --grid-preset crisp --kind prop --top-k 5
python3 -m studio.asset_lib read 123 soda.pixel.png
```

- `init-db` 只需 `DATABASE_URL` 和选定的维度。数据库用户需要建表、修改表、建索引及启用 vector 扩展的权限。升级旧库时先运行一次。命令在同一事务中扩展类型约束，从原清单的颜色快照补齐 `palette_id`，保留原清单、摘要、图片和向量。损坏快照会触发回滚。可重复运行。维度不一致会报错，切换维度需要新库或显式迁移并重新向量化。
- `commit` 优先校验清单、色板及每张 PNG 的尺寸、摘要（如已提供）和实际 pixel_core QA。支持任意非空槽位列表及 `background / character / prop / vfx / overlay / icon / ui / tile`。旧包无档位时，160×90 背景归入 retro，240×135 归入 crisp。第二版订单允许自定义各槽位尺寸。ZIP 压缩前后均最多 64 MiB，清单 32 MiB，其他单项 2 MiB，单图每边最多 512 像素。单独的图集 ZIP 供引擎使用，请用标准套图入库。
- 同一份定稿重复提交返回 `created=false`。仅因重新导出而改变的 pack_id 不会产生新记录。复用已有 pack_id 提交不同内容会报错。同一 PNG 的对象路径为 `sha256/<前两位>/<完整摘要>.pixel.png`，不同套图或槽位可共享图片并分别保留语义和来源。
- 每批至多 16 条语义文本。全部向量有效后才上传对象，最后在单个数据库事务内发布整包记录。数据库或上传中途失败时，已上传的不可变对象可能保留，重试时复用。不同套图可能引用同一对象，禁止在失败时直接删除共享文件。
- `--palette` 与 `--palette-id` 等价，可填内置名或定稿清单中的 `custom_1234abcd` 这类指纹。指纹取去重、升序 RGB 字节序列 SHA-256 前 8 位，不依赖文件名、大小写和排列顺序。
- `read` 用检索结果的 `asset_id` 获取 PNG。仅需数据库和 S3 读取权限（含 GetObject），无需向量服务。校验对象路径和 SHA-256，拒绝覆盖现有文件或写入符号链接。
- `search` 只访问向量服务和 PostgreSQL，按色板、视角、逻辑网格、模型及可选的类型过滤。先限定集合，再对集合内的向量精确计算余弦相似度，同图保留最佳命中。返回 JSON 数组，`--top-k` 默认为 5，范围 1 到 100。HNSW 索引为近似检索提供支持，超过 2000 维用 halfvec 表达式建索引。当前精确查询直接使用完整向量。

## Python 和 Web

```python
from studio import asset_lib

if asset_lib.is_configured():
    summary = asset_lib.commit("export.zip")
    hits = asset_lib.search("汽水罐", palette="endesga32", perspective="side_view",
                            grid_preset="crisp", kind="prop", top_k=5)
    if hits:
        metadata, png = asset_lib.read_asset(hits[0]["asset_id"])
```

CLI 和 Web 共用同一套接口。`asset_lib.read_pack(path)` 可离线复检 ZIP。无效输入抛出 `asset_lib.ValidationError`，服务故障抛出父类 `asset_lib.LibraryError`。配置变更后重启抽卡台进程。`GET /api/library/status` 仅检查配置，不会联网。未配置时隐藏入库按钮。API 参数见[抽卡台说明](../gacha_web/README.md)。Web 服务仅适用于受信任网络。

## 离线测试

```sh
python3 -m unittest -v studio.pixel_core.test_pixel_core studio.pack_gen.test_pack_gen studio.gacha_web.test_gacha_web studio.asset_lib.test_asset_lib
```
