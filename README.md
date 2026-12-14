# AegisOps 2.1

AegisOps 2.1 是一个面向企业知识研究与智能运维的 Agent 平台。本仓库交付的是可在 Windows Docker Desktop 上启动和演示的本地版本，统一工作台由 FastAPI 同源提供。

强化版的本机验收实例是 `aegisops-final-acceptance`，端口为 **8004**。下文的新装示例使用 **8000**，可通过 `--port` 选择空闲端口。

## 功能

| 模块 | 当前能力 |
| --- | --- |
| Dashboard | 登录后的首页展示 Research、Ops、知识库入口，以及最近研究任务和诊断记录。 |
| Research Agent | 检索已同步的 Wiki 知识，按需补充 Stack Overflow 已采纳答案，生成带原文引用的报告。任务、证据检查点和收藏按账号隔离。 |
| Ops Agent | 连接检查、内存诊断、服务信息、多轮运维对话，以及知识库与实时工具联合诊断。界面分开展示实时结果、文档片段和模型结论。 |
| 知识库 | 创建、查看、更新和删除知识库，上传并处理不超过 5 MB 的 TXT，使用普通 RAG 或多轮问答。 |
| 研究任务 | 查看最近 20 项任务，打开已完成报告或恢复中断任务。任务保留 7 天，收藏证据可独立保留。 |
| Eval | 展示真实服务的 Recall@1、Recall@5、答案正确性、工具选择、执行成功率和多轮完成率。支持查看离线失败用例和比较同一数据集的历史快照。 |

工作台使用 AegisOps 账号登录，支持改密、切换账号和退出确认。知识库与旧版 Ops API 沿用各自的后端认证与所有权校验。

普通账号登录后可进入 Ops 和自己的知识库。Research、研究任务、收藏和 Eval 由后端校验管理员权限。固定 Redis 按钮直接调用 `POST /api/agent/diagnostics/redis/{tool}`，不经过模型选择。自由对话仍使用模型选工具。三个 Redis 只读工具也可由 `backend/ops_mcp_server.py` 通过本地 stdio 发现与执行。

## 本地启动

### 恢复本机已有的 8004 实例

打开 Docker Desktop，等引擎就绪后，在 PowerShell 启动已有的数据服务和工具容器。

```powershell
docker start aegisops-final-acceptance-mysql-1 aegisops-final-acceptance-redis-1 aegisops-final-acceptance-redis-tools-1 aegisops-final-acceptance-wiki-tools-1
docker ps --filter "name=aegisops-final-acceptance" --format "{{.Names}} {{.Status}}"
```

等 MySQL、Redis 和两个工具容器均显示 `healthy`，再启动后端。

```powershell
docker start aegisops-final-acceptance-backend-1
curl.exe --noproxy "*" http://127.0.0.1:8004/healthz
```

健康检查返回 `"status":"healthy"` 后，打开 [8004 工作台](http://127.0.0.1:8004/research/) 或 [Swagger](http://127.0.0.1:8004/docs)。这些命令使用已有容器和数据卷。若 Docker 提示容器不存在，按下面的全新安装流程部署。

### 1. 配置依赖

- 使用 **Python 3.13**、Docker Desktop 和 Docker Compose，从仓库根目录执行命令。
- 在本机按 `backend/.env.example` 配置 `backend/.env`。已有配置文件时，按变量名补充所需值。
- JWT 签名密钥从 `JWT_SECRET_KEY` 读取。单进程本地演示可留空，此时每次启动生成临时密钥，重启后需要重新登录。需要跨重启保留会话或运行多个后端进程时，在各进程中配置同一个随机签名密钥。
- 全量启动脚本需要 `DOCKER_MYSQL_ROOT_PASSWORD`、`DOCKER_MYSQL_PASSWORD`、`WIKI_API_TOKEN`、`LLM_API_KEY` 和 `LLM_MODEL`。`LLM_BASE_URL` 默认指向 DeepSeek。Compose 中现有 MySQL 连接配置直接拼接 URL，可使用十六进制字符串作为新建开发库的密码。
- 若还没有 Wiki.js，可配置独立的 `WIKI_POSTGRES_PASSWORD`，再启动 `backend/compose.wiki.yaml`。访问 [Wiki.js](http://127.0.0.1:3000/) 完成初始化，发布标题为 `Redis Health Check`、正文含 `Redis responds to PING with PONG.` 的样例页。为后端配置能读取该页及其源码的只读 Key。仅在已有 Wiki 可以提供样例页时，直接进入下一步。

```powershell
docker compose --env-file backend/.env -f backend/compose.wiki.yaml config --quiet
docker compose --env-file backend/.env -f backend/compose.wiki.yaml up -d
```

### 2. 启动 2.1、同步 Wiki 并初始化管理员

从仓库根目录执行以下命令。已有可用的项目虚拟环境时，可复用它。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install python-dotenv
.\.venv\Scripts\python.exe -B backend/dev_setup.py --project aegisops-dev --port 8000 --admin aegisops-admin
```

脚本校验 Compose 配置，启动 FastAPI、MySQL、Redis 和两个工具容器，等待服务健康后同步 Wiki。首次向量化会下载 BGE 模型并写入模型缓存卷，同时发布 Wiki 检索快照。启动脚本另下载约 493 MB 的精排权重及分词器并校验权重，失败可在网络恢复后重试。传入 `--admin` 时，脚本在终端提示输入管理员密码。同名管理员已存在时，仅验证现有密码。新密码要求 10–30 个字符，至少包含字母、数字、特殊符号中的两类。

默认用 `http://host.docker.internal:3000` 访问容器外的 Wiki，使用 `http://127.0.0.1:3000` 生成浏览器引用链接。可通过 `--wiki-url` 与 `--public-wiki-url` 分别修改。启动成功后访问 [工作台](http://127.0.0.1:8000/research/) 或 [Swagger](http://127.0.0.1:8000/docs)。

### 3. 查看状态、重置密码与评测

以下命令对应上面的 Compose 项目 `aegisops-dev`。如果启动时指定了其他项目名，替换 `-p` 后的参数。

```powershell
docker compose --env-file backend/.env -p aegisops-dev -f backend/compose.yaml ps
docker compose --env-file backend/.env -p aegisops-dev -f backend/compose.yaml logs --tail 50 backend mysql redis
docker compose --env-file backend/.env -p aegisops-dev -f backend/compose.yaml exec backend python -B reset_password.py aegisops-admin
docker compose --env-file backend/.env -p aegisops-dev -f backend/compose.yaml exec -T backend python -B evaluate_research.py --with-ops --version 2.1
docker compose --env-file backend/.env -p aegisops-dev -f backend/compose.yaml exec -T backend python -B evaluate_research.py --regression --version 2.1
```

在对应工作台的运行环境中执行评测和同步。宿主机与各 Compose 项目有各自的索引和评测历史。工作台保留最近 20 个评测快照，并按数据集选择可比基线。

## 架构与数据流

- **Research**：WikiProvider 用 GraphQL 搜索，再通过 `/d/` 下载源码并提取更新时间。BGE 向量写入独立的 Wiki Chroma 索引。LangGraph 编排候选查询、MCP `search_wiki` 调用、证据不足时重规划和预算退出。公开检索和 DeepSeek 报告在图外执行。只有用户填写的公开关键词会发送给 Stack Exchange。
- **Ops**：LangChain 绑定三个 Redis 只读工具。模型请求调用后，服务校验工具名和参数，执行并将结果交回模型。联合诊断先取用户知识库片段，再结合实时工具数据。响应包含工具结果、调用次数及实际测得的耗时。
- **状态与权限**：MySQL 通过 SQLAlchemy 存储用户、知识库与文档记录。Redis 保存登录会话、聊天、诊断、研究任务和收藏。平台聊天使用隔离的会话键，RAG 另按知识库隔离。旧客户端可继续使用原来的会话格式。
- **引用**：报告将模型返回的引文与召回原文逐条核验，再从证据中附上来源 URL。实际召回的公开答案保留作者与许可。引文匹配衡量出处对应关系，事实覆盖度需另行评估。
- **工具隔离**：Redis 和 Wiki 工具分别运行在非 root 容器，使用只读根文件系统、CPU、内存和进程数限制。FastAPI 通过 Unix socket 调用并限制等待时间和结果大小。Redis 工具在独立内部网络中连接 Redis，ACL 只授权诊断身份执行 `PING`、`INFO` 和客户端标记。业务 Redis 凭据在 Compose 首次启动时生成并保存在独立卷。Wiki 工具禁用网络，只读挂载 Wiki 检索快照。
- **执行队列**：Research 新任务与 Ops 自由对话使用 Redis 队列。每个实例共享一个并发执行配额，每账号最多 5 个待处理任务。支持按账号幂等、截止时间、有限退避重试、取消和租约过期后的恢复。Ops 对话在结果提交时一次性追加用户和助手消息。取消后的队列任务不会写入对话结果，但已经发出的模型请求可能在供应商侧继续处理。
- **OpenTelemetry**：Research 的 Plan、Retrieve、MCP、重规划、证据判断、Report 与 Ops 的模型、工具调用跟随各自 Trace ID。配置 `OTEL_EXPORTER_OTLP_ENDPOINT` 可接入 OTLP gRPC 收集器。Span 记载耗时、错误类别和模型返回的用量，不收录问题全文、模型回复或密钥。成本按显式配置的费率估算。

### API 入口

完整参数和响应以运行实例的 `/docs` 和 `/openapi.json` 为准。2.1 保留 1.0 的 17 个业务操作及原有方法、路径。

| 模块 | 主要接口 |
| --- | --- |
| 认证 | `POST /api/auth/register`、`POST /api/auth/login`、`GET /api/auth/me`、`POST /api/auth/logout`、`POST /api/auth/change-password` |
| 知识库 | `/api/knowledge-bases` 及 `/{knowledge_base_id}` 下的 CRUD、`/documents` 列表与上传、文档处理及删除 |
| 混合检索 | 知识库路径下的 `POST /search`、`GET /index`、`POST /index/rebuild`、`POST /index/repair`，以及管理员 `GET /api/research/evaluations/retrieval` |
| RAG | `POST /api/knowledge-bases/{knowledge_base_id}/qa`、`POST /api/knowledge-bases/{knowledge_base_id}/chat` |
| Ops | `POST /api/agent/run`、`POST /api/agent/chat`、`POST /api/agent/knowledge-bases/{knowledge_base_id}/run`、`GET /api/agent/diagnostics` |
| 隔离会话 | `GET / DELETE /api/agent/chat/sessions/{session_id}`，以及知识库路径下的 `/chat/sessions/{session_id}` |
| Research | `POST /api/research/wiki`、`GET / POST /api/research/tasks`、任务详情与执行、`/api/research/saved-evidence` |
| Eval | `GET /api/research/evaluations/latest` 和 `GET /api/research/evaluations/history`，由管理员读取最近及历史评测快照 |
| 通用 Agent 执行 | `GET /api/executions` 发现当前账号可用类型，`POST /api/executions` 使用 `kind` 选择 Research、Ops 对话或固定诊断，`POST /api/executions/research/{task_id}/resume` 从原检查点恢复 |

同步执行返回 `execution_id`、`kind`、`state`、`trace_id`、`duration_ms` 和业务结果。后台入口是 `POST /api/executions/jobs`，查询用 `GET /api/executions/jobs/{job_id}`，取消用 `POST /api/executions/jobs/{job_id}/cancel`。可在提交时发送 `Idempotency-Key`，重复提交相同输入返回同一个任务。相同键配不同输入返回 409。后台 Research 的执行 ID 也用于查询和恢复其研究检查点。

## 2.1 混合检索

在知识库上传 TXT 并点击「处理」。在「知识库问答」选择混合、关键词或语义，输入问题并点击「仅检索」，可以在不调用生成模型的情况下检查命中片段、每路排名、分数、耗时、候选数和索引版本。点击「提问」进行 RAG，联合诊断也可以选择策略。Research 通过 Wiki MCP 默认使用混合检索。

给知识库的 `/search`、`/qa`、`/chat` 或联合诊断请求传入 `"mode": "hybrid"`、`"bm25"` 或 `"vector"`，省略时默认混合。示例请求体为 `{"question":"Redis PING","mode":"hybrid","top_k":5}`。多轮聊天另需会话 ID。

- **召回与排序**。Jieba 搜索分词结合运维词典，保留错误码、路径片段、下划线标识符。BM25 使用 k1=1.2、b=0.75。知识库向量由 BGE-small-zh-v1.5 编码，Chroma 按知识库过滤并用余弦距离检索。每路最多取 40 条，按片段 ID 去重，采用加权 RRF，对命中通道累加 `weight / (3 + rank)`。向量权重为 1，关键词权重为有效词最高覆盖率平方的两倍，最大为 1。当关键词第一名有有效词命中且存在第二名时，第一名权重至少为两者相对分差。并列时先看向量名次，再按 ID 排序。未进入向量候选的片段距离为空。RRF 分数不代表正确概率。
- **相关性判断**。在固定的 25 篇语料上，用 `backend/tests/retrieval_calibration.json` 的 16 条正例和 16 条负例测量每个查询的最高余弦相似度。负例最大约 0.436，正例最小约 0.451，取中点约 0.444。校准查询与 ops-1 评测查询不重叠。语义通道最高分低于阈值时，混合模式仅保留有效词覆盖率至少 60% 的关键词命中。超过阈值后，保留相似度至少 0.324 或覆盖率至少 35% 的候选。仅用 BM25 时要求至少命中一个有效词。更换模型或语料后应重新校准。
- **拒答**。知识库问答和多轮聊天在无合格候选时直接返回 `abstained=true` 和空来源，不调用生成模型。命中后由同一次模型调用给出充分性判断、回答和连续引文。证据不足或引文未出现在本轮片段时清空来源并拒答，拒答不写入问答缓存。来源中的 `supporting_quote` 可核对原文。引文校验只证明文字存在，不能证明每个推断都正确。Research 证据不足时不使用这些片段生成报告。联合诊断仍可依据实时工具数据作答。
- **异常处理**。混合模式一路计算失败且另一路有结果时，返回剩余结果和 `retrieval.failed`，不缓存降级答案。单路模式报错不会暗中切换策略。普通问答缓存按库、索引版本、策略、top_k 和问题摘要隔离。OpenTelemetry 记录双路检索和排名融合。
- **索引管理**。知识库按库加锁。旧库首次访问从已有 Chroma 文本补建倒排索引。管理页通过 `GET /index` 比对 MySQL 已提交片段、Chroma 原文和倒排索引，检查 ID、正文及片段元数据，不验证向量数值质量。普通 `POST /index/rebuild` 只重建倒排索引。发现 SQL 差异或并发更新时返回 409。
- **Wiki**。同步时合并发布倒排索引及归一化向量，沙箱只读加载并进行矩阵余弦检索。旧版列表快照可直接读取。快照上限 32 MiB，超限时保留上一版。离线本地命令 `wiki_sync.py search "PING" --mode bm25` 使用 Wiki Chroma 内容。仅需重新发布快照时可执行 `wiki_sync.py rebuild`。
- **适用边界**。面向单机本地部署。倒排索引在内存中查询，文档变更时增量更新词项并重新写入该库 JSON。MySQL、Chroma 与文件系统之间没有分布式事务。当前未验证大规模并发和多机容灾。

### Wiki 页面失效与快照恢复

本地搜索与 Wiki 沙箱均将 Chroma 元数据放入每条命中的 `metadata`，保留顶层 `source_url`。Research 的 `evidence[].metadata` 含 `page_id`、`title`、`source_url`、`locale`、`updated_at`、`chunk_index`、`source_key` 和 `content_hash`。已有旧快照需运行一次 `wiki_sync.py rebuild` 才能补齐元数据。

在对应后端环境执行以下命令。`--wiki-url` 须与首次同步使用的站点地址一致，容器中通常为 `http://host.docker.internal:3000`。核查和同步需要可读取 Wiki 页面发布列表的凭据，可用 `--token-stdin` 从标准输入传入。

| 命令 | 行为 |
| --- | --- |
| `python -B wiki_sync.py reconcile --wiki-url <站点>` | 预览该站点已确认删除或取消发布的页面 ID |
| `python -B wiki_sync.py reconcile --wiki-url <站点> --apply` | 清理这些页面的所有本地片段并原子发布新快照 |
| `python -B wiki_sync.py remove <页面ID> --wiki-url <站点>` | 在上游状态无法确认时，显式清理指定站点、指定 ID 的本地索引，不修改 Wiki.js |

单页同步会检查同名旧记录，删除已确认失效的 ID，并清理已取得的空白正文。页面在上游变更后，需要再次同步或执行核查清理，未设置轮询。标题搜索无结果、下载 404、权限错误或超时不能单独证明删除。当前识别 Wiki.js 的明确缺页错误和取消发布标志。清理前写入待处理日志；若中断，沙箱返回 503，下一次打开本地 Wiki 索引时重试，成功后才恢复查询。历史报告、收藏及已保存的任务检查点不追溯修改。

### 知识库跨存储失败恢复

| 中断位置 | 可能状态与恢复 |
| --- | --- |
| 切分、编码或 SQL flush 失败 | 本轮 SQL 变更回滚，保留先前已提交片段 |
| Chroma 部分写入、文档删除后 SQL 提交失败，或提交结果未知 | 持久化待修复标记使旧缓存版本失效。下一次访问从新 SQL 会话读取已提交片段，重新编码并移除该库孤立向量 |
| SQL 已提交，BM25 发布失败 | 接口可能报错但数据已提交。下次访问按已提交内容恢复，修复失败时保留标记，避免返回不一致结果 |
| 历史漂移、手动更改或丢失向量 | 库所有者确认 MySQL 片段为准后调用 `POST /api/knowledge-bases/{id}/index/repair`。它在库锁内重建两路索引，期间该库请求可能等待。操作不会恢复已丢失的 SQL 文本或源文件 |

修复范围限于检索索引。进程异常退出可能留下 processing 状态，文档删除在 SQL 提交后中断也可能留下未清理的上传文件。修复接口不修改这些状态或删除原文件。

### 本地 Cross-Encoder 精排

默认 `hybrid` 在相关性过滤和自适应 RRF 之后，取前 12 个候选，与查询配对送入 [多语言 mMiniLM Cross-Encoder](https://huggingface.co/cross-encoder/mmarco-mMiniLMv2-L12-H384-v1)。最终按 `1 / (3 + RRF名次) + 0.65 / (3 + 模型名次)` 降序排列，再截取 top_k。相同模型分数共享排名，综合分相同保留原次序。向量、关键词单路及少于两条候选时跳过精排。模型输出为排序分数，不能作为正确概率。

权重版本固定在 `app/services/reranker.py`。旧实例更新镜像后，在已有后端容器中执行以下命令，模型缓存卷由后端和只读 Wiki 沙箱共享。

```powershell
docker exec -e HF_HUB_DISABLE_XET=1 aegisops-final-acceptance-backend-1 python -B -m app.services.reranker
```

业务请求仅使用本地权重，分批推理时每批最多 4 对、每对最长 256 token，长文本可能被截断。每进程限制一个精排任务，等待并发名额超过 2 秒或推理异常时回退至原融合顺序，标记 `failed=["rerank"]` 并跳过答案缓存。2 秒仅限制排队，不限制推理时间。知识库的「仅检索」和回答来源中可核对融合名次、模型名次、最终名次、原始分与耗时。OpenTelemetry 记录独立的 Cross-encoder rerank 阶段。

### 检索基准与复现

本机 8004 实例使用以下命令。其他实例替换容器名。需要本地已有 BGE 模型缓存。

```powershell
docker exec -e HF_HUB_OFFLINE=1 -e OMP_NUM_THREADS=2 aegisops-final-acceptance-backend-1 python -B evaluate_retrieval.py
```

默认依次评测项目业务场景和固定通用集。可传入 `--suite ops` 或 `--suite business` 运行单套。每套分别实测向量、BM25、未精排 RRF、RRF 加精排，精排加载失败或发生降级时停止评测。管理员在「Eval → 混合检索基准」切换数据集，查看三路指标、分组召回、前五未召全的样例及同数据集上次运行的差值。数据集为 `backend/tests/retrieval_cases.json`。最近 20 次逐题排名和耗时在持久卷 `/app/chroma_db/retrieval_evals.json` 中，按数据集 SHA-256 区分。该离线基准使用与 Wiki 沙箱相同的精确向量匹配，共用线上分词和融合函数。预热后轮换运行顺序，延迟包含查询编码，不含网络、Chroma 访问和生成模型。

2026-12-11 本机实测，ops-1 含 25 篇短文、100 条单来源问题、5 条双来源问题和 5 条无关问题。以下为优化前基线。按 105 条正例取宏平均，延迟覆盖全部 110 条。Precision@5 的分母固定为 5。

| 策略 | Recall@1 | Recall@5 | Recall@10 | Precision@5 | MRR@10 | NDCG@10 | P50 / P95 毫秒 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| BGE | 70.48% | 90.00% | 96.19% | 18.86% | 0.8114 | 0.8456 | 6.52 / 9.09 |
| BM25 | 72.86% | 82.86% | 83.81% | 17.52% | 0.7860 | 0.7988 | 0.19 / 0.26 |
| 混合 | 71.43% | 90.48% | 95.24% | 19.05% | 0.7960 | 0.8331 | 6.52 / 9.97 |

### 2026-12-11 精排对照实测

两套查询分别使用相同输入比较自适应 RRF 和本地二阶段精排。业务集 `backend/tests/retrieval_ops.json` 依据项目 README、服务代码和 API 整理了 20 篇短文，含 65 条正例和 8 条负例，查询为人工构造，未使用生产用户日志。通用集保留原 110 条查询。两套数据曾用于选择融合权重，以下结果适合作为开发回归基线，尚需独立留出集检验泛化。

| 数据集 | 策略 | Recall@1 | Recall@5 | Recall@10 | MRR@10 | NDCG@10 | P95 毫秒 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| ops-1 | RRF | 75.24% | 91.43% | 95.24% | 0.8369 | 0.8638 | 8.98 |
| ops-1 | RRF + 精排 | 77.14% | 92.38% | 96.19% | 0.8452 | 0.8740 | 164.32 |
| aegis-ops-1 | RRF | 68.46% | 93.08% | 98.46% | 0.8157 | 0.8527 | 7.84 |
| aegis-ops-1 | RRF + 精排 | 71.54% | 95.38% | 98.46% | 0.8445 | 0.8783 | 180.93 |

两套分别有 104 和 66 条查询实际执行精排。通用语义改写 Recall@5 从 76% 提高到 80%，业务语义改写从 85% 提高到 90%。中英混合组分别保持 92% 和 95%。「怎样避免大模型编造一段来源链接」的引用核验资料由第 7 位升到第 2 位。通用集的「Redis TTL 为负值」仍排第 7 位。两个数据集正例无候选均为 0，负例无候选分别为 5/5 和 7/8。业务集的「Redis 的市场份额是多少」仍返回候选，精排只调整候选顺序，答案仍需证据充分性判断。

### 历史对比 · 引入精排前的混合策略

两次快照使用相同模型和相同 ops-1 数据集（摘要前八位 `5b5bf18c`）。旧版为 RRF-60，新版为 `adaptive-rrf-2`。校准集和评测集共享语料，使用不同查询。以下为开发回归结果。

| 指标 | 原混合策略 | 优化后混合策略 |
| --- | ---: | ---: |
| Recall@1 | 71.43% | 75.24% |
| Recall@5 | 90.48% | 91.43% |
| Recall@10 | 95.24% | 95.24% |
| Precision@5 | 19.05% | 19.24% |
| MRR@10 | 0.7960 | 0.8369 |
| NDCG@10 | 0.8331 | 0.8638 |
| 语义改写 Recall@5 | 17/25 | 19/25 |
| 中英混合 Recall@5 | 24/25 | 23/25 |
| 多来源 Recall@5 | 100% | 100% |
| 无关查询无候选 | 0/5 | 5/5 |
| 正例无候选 | 0/105 | 0/105 |
| P50 / P95 毫秒 | 6.52 / 9.97 | 6.10 / 9.43 |

「登录成功却不允许访问管理员页面」的权限文档从前五之外升到第 1 位。「Redis TTL 为负值」的目标片段从第 5 位掉出前五。当前纯向量、纯 BM25、混合的 Recall@5 分别为 89.05%、79.05%、91.43%，语义改写组分别为 76%、28%、76%。

离线拒答统计只检查候选是否为空，正例拒答计零分。另以只含 Redis PING/PONG 的知识库做真实 HTTP 验收，作者出生年份、PING 设计者和最新版本三个同主题但缺证据的问题都返回拒答。小样本不足以推算生产误拒率。延迟仅为单机观测，不能据此判定性能显著提升。

## 验收与演示

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend/requirements-dev.txt
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider
```

自动化回归见 `pytest.ini`，覆盖旧路由、隔离会话、任务恢复、权限、引用核验和 Recall 计算。真实 HTTP 冒烟会在独立验收项目中创建测试账号、知识库和 TXT。

```powershell
.\.venv\Scripts\python.exe -B backend/tests/smoke_compose.py --base-url http://127.0.0.1:8004 --index
.\.venv\Scripts\python.exe -B backend/tests/smoke_hardening.py --base-url http://127.0.0.1:8004 --backend aegisops-final-acceptance-backend-1 --restart-stores
```

真实 Research 评测 **3/3 通过**。两个有人工标注的用例得到宏平均 **Recall@1 75%、Recall@5 100%**。其中联合检索用例标了两个来源，首条命中 1 个，前五条命中 2 个。证据不足用例单独计入拒答验收。结果只代表当前样例集。

评测追加 `--with-ops` 可检验三个模型选工具用例和一个多轮用例。同时记录实际 Token 用量。仅在设置 `EVAL_INPUT_USD_PER_MTOK` 和 `EVAL_OUTPUT_USD_PER_MTOK` 且用量完整时，按该费率计算美元估算成本。

离线回归覆盖 MCP 失败、重规划、证据不足、预算退出和非法工具输入。该评测不调用付费模型或外部服务。

**演示顺序**：先在 Dashboard 介绍两个 Agent 的分工；再在 Research 提问「Redis 收到 PING 会返回什么」，展开查询和引用；在 Ops 执行 Redis 连接或内存检查，并展开真实工具结果；最后打开 Eval 讲清楚标注、命中和计算口径。桌面与窄屏布局分别在 1440 px 和 390 px 样例环境验收。

## 目录与交付边界

```text
backend/
├── app/api/                 FastAPI 路由
├── app/services/            Research、MCP 客户端、Ops、同步、会话与评测持久化
├── app/core/                Redis 与认证基础组件
├── app/models/              MySQL 数据模型
├── app/schemas/             API 请求和响应模型
├── app/static/research/     统一工作台
├── tests/                   回归与真实服务冒烟脚本
├── compose.yaml             后端、MySQL、Redis 和两个隔离工具容器
├── compose.wiki.yaml         独立 Wiki.js 与 PostgreSQL
├── dev_setup.py             本地启动、Wiki 同步及管理员初始化入口
├── wiki_sync.py             单页同步与召回
├── wiki_mcp_server.py        MCP stdio 服务
├── tool_sandbox_worker.py   Unix socket 工具服务
└── evaluate_research.py     真实服务评测和离线回归评测
```

`backend/.env`、上传文件、向量索引和评测快照是本地配置或运行数据。Wiki.js 的全新初始化须单独完成。当前交付面向本机演示，对外上线需另行配置生产密钥、HTTPS、备份和监控。
