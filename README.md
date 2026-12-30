# Knowledge

[企业隔离与文档权限部署说明](docs/企业隔离与文档权限.md)

登录、角色权限和首次启用步骤见[登录与角色权限](docs/登录与角色权限.md)。启用后其他组调用受保护接口时需携带用户令牌。

知识库构建与双路检索子系统，提供文档解析、父子分块、专业词保护和知识检索接口。

默认使用 PostgreSQL 单库。启用 MySQL 业务库和 PostgreSQL 检索库前，请先阅读[双库运行手册](docs/双库运行手册.md)，按已有数据或空库选择启动步骤。双库开始写入后，旧单库不会自动同步。

首次接手或更换模型时，先完成 [模型切换与环境配置](#model-handoff)，再启动服务。

**当前功能**

- 知识库选择栏的“编辑知识库”可修改当前库的名称和描述。改名不改变知识库 ID、文档、分块和索引。
- Excel 上传及文件更新支持 .xlsx。一个工作簿作为一篇文档，可见工作表名作为章节标题。空表和隐藏工作表跳过，单行区域按文本保留。公式读取文件中缓存的计算结果，导入前请重新计算并保存。暂不支持 .xls、加密工作簿及图表内容提取。
- PDF、DOCX、PPTX、XLSX、Markdown、HTML 文件由 Docling 解析，PDF 图片文字由 RapidOCR 识别。TXT 和 JSON 使用文本加载器。
- 使用 Docling HybridChunker 生成父块，同标题下的小块在 token 预算允许时合并。原生结构随解析结果保存，旧记录通过 blocks 适配为 DoclingDocument。
- 原生父块默认预算为 1024 tokens（parent_max_tokens），项目层再检查 1500 字符上限。子块最多 400 字符，普通文本 overlap 最多 60 字符。
- 子块实际输入包含标题路径，并检查 256 token 的保守上限。中文内容可能切成少于 400 字符的子块。
- 型号、错误码和版本格式规则，加上可维护词表，共同保护切分点和 overlap 起点。BM25 文档和查询采用相同规则。
- 调用阿里云百炼 `text-embedding-v4`（1024 维）生成子块向量，PostgreSQL 保存知识库、文档、父块与子块，PGVector 保存子块向量，BM25 使用统一分词和按知识库隔离的内存倒排索引。
- 分别返回向量和 BM25 子块结果，每条携带 parent_id、标题路径和页码，供第二组融合、重排及父块上下文回查。

<a id="model-handoff"></a>

**交付接手与环境配置**

以下 Docker 命令都在包含 docker-compose.yml 的项目根目录执行。接收者准备好 Docker Desktop，并将下面两类模型服务分别配置。

| 服务 | 当前用途 | 配置入口 |
|---|---|---|
| 文本嵌入服务 | 把子块和查询转为向量 | DASHSCOPE_API_KEY、EMBEDDING_* |
| 上下文增强 LLM | 为子块补充背景说明 | DEEPSEEK_API_KEY、CONTEXTUAL_* |

项目不包含 Ollama 服务或本地 LLM 权重。本地部署时，需要接收者在自己的电脑上启动模型服务并准备相应模型，也可以接入远程 API。PostgreSQL、前端和后端由 Docker Compose 启动，Docling/OCR 所需的解析模型按现有流程下载并缓存。

1. 交付代码与不含真实密钥的 .env.example，由接收者填写自己的密钥。已有知识库数据保存在 Docker 数据卷中，复制代码不会自动迁移数据库和原文件，交付已有数据需要另外备份、恢复 PostgreSQL 和 knowledge-data 数据卷。
2. 没有 .env 时，从模板创建。下面的命令不会覆盖已有 .env。

~~~powershell
if (-not (Test-Path -LiteralPath .env)) {
    Copy-Item -LiteralPath .env.example -Destination .env
}
~~~

3. 编辑项目根目录的 .env，先填写 DASHSCOPE_API_KEY。当前嵌入客户端缺少这个密钥会阻止后端启动，即使增强 LLM 使用本地模型也需要配置它。

~~~dotenv
DASHSCOPE_API_KEY=替换为接收者自己的百炼密钥
EMBEDDING_MODEL=text-embedding-v4
EMBEDDING_DIMENSION=1024
EMBEDDING_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
~~~

只切换背景生成 LLM 时，保持现有 EMBEDDING_* 配置不变。更换向量模型需要另行验证接口与维度，并重算相关向量，不能把两个模型的切换混为一步。

4. 按下面的本地或远程示例配置增强 LLM，然后首次启动。

~~~powershell
docker compose up -d --build
~~~

数据库连接在 Compose 中默认指向 postgres 容器，宿主机映射端口为 5433。若调整数据库密码，DATABASE_URL 与数据库实际密码必须一致。已有数据卷中的数据库用户密码不会因为修改 .env 而自动改变。

**配置本地增强 LLM**

下面适用于本项目通过 Docker Desktop 运行、本地模型服务提供 OpenAI 兼容 Chat Completions 接口的情况。占位值必须替换成接收者服务里的真实模型名和地址。

~~~dotenv
CONTEXTUAL_ENABLED=true
CONTEXTUAL_BASE_URL=http://host.docker.internal:11434/v1
CONTEXTUAL_MODEL=替换为本机实际可用的模型名
DEEPSEEK_API_KEY=local-placeholder
CONTEXTUAL_REASONING_EFFORT=
CONTEXTUAL_CACHE_ENABLED=true
CONTEXTUAL_PROMPT_VERSION=v1
~~~

- host.docker.internal 指向 Docker Desktop 的宿主机。容器里的 localhost 指向后端容器自身。
- 无鉴权的本地服务也要填写非空 DEEPSEEK_API_KEY，占位值即可。当前代码在密钥为空时会跳过模型调用并降级。
- 服务若开启鉴权，填写它实际要求的访问密钥。变量名沿用 DEEPSEEK_API_KEY，切换其他服务时也使用该变量。
- 本地服务的监听地址和端口要能被容器访问。只启动项目容器，不会自动启动接收者的本地模型服务。

**配置远程增强 LLM**

以项目已有的 DeepSeek 接口为例，接收者填写自己的密钥和该服务实际可用的模型名称。也可使用参数、请求和响应都兼容的其他服务。

~~~dotenv
CONTEXTUAL_ENABLED=true
CONTEXTUAL_BASE_URL=https://api.deepseek.com
CONTEXTUAL_MODEL=替换为该服务实际可用的模型名
DEEPSEEK_API_KEY=替换为接收者自己的模型服务密钥
CONTEXTUAL_REASONING_EFFORT=
CONTEXTUAL_CACHE_ENABLED=true
CONTEXTUAL_PROMPT_VERSION=v1
~~~

CONTEXTUAL_BASE_URL 填 API 基础地址，不要重复填写 /chat/completions，程序会自动拼接。例如上述本地地址会请求 /v1/chat/completions。远程地址中是否需要 /v1，以服务实际路由为准。

**切换前核对接口兼容性**

实现位于 [contextualizer.py](backend/ingestion/contextualizer.py)。当前发送 model、messages、temperature=0、max_tokens=128 和 thinking={"type":"disabled"}。CONTEXTUAL_REASONING_EFFORT 非空时，还会发送 reasoning_effort。响应须包含 choices[0].message.content，当前只接收 finish_reason=stop 的完整输出。

CONTEXTUAL_REASONING_EFFORT 留空会省略该参数，但 thinking 参数仍会发送。不同服务对扩展参数的支持不同，不能保证所有标称 OpenAI 兼容的接口都可直接使用。如果因不支持 thinking、reasoning_effort 等字段而返回 400，需要修改 _request() 做适配，再重新构建后端。原生协议不同的接口也需要适配。

仓库原有 Qwen3/Ollama 示例使用 reasoning_effort=none。是否接受 none、如何关闭思考，应按接收者实际服务确认，不要将它作为所有模型的通用配置。思考模型需要验证是否能在当前 128 token 输出预算内生成完整背景。项目现有完整检索文本仍受 256 token 的保守校验约束，这不是对新模型上下文长度的声明。

**已有环境切换后的生效步骤**

修改 .env 后重新创建前后端容器，保留数据卷。

~~~powershell
docker compose up -d --no-deps --force-recreate backend frontend
~~~

仅修改环境变量通常不需要 --build。docker compose restart 不会把新环境变量重新注入已有容器。若修改了模型调用代码，使用下面的命令构建并启动。

~~~powershell
docker compose up -d --build backend frontend
~~~

没有重新创建容器时，只改 .env 不会切换正在运行的模型。

**Swagger 交接验证**

1. 打开 [Swagger](http://localhost:8010/docs)，执行 GET /knowledge/contextualization，核对 enabled、model、reasoning_effort 和 api_key_configured。api_key_configured=true 只表示配置了非空值，不代表接口连通或凭据有效。
2. 执行 GET /knowledge/embedding，核对向量模型和 1024 维配置。该接口同样只展示配置，首次小文档入库才能验证实际调用。
3. 使用 POST /knowledge/bases 创建一个独立测试库，记录它的 ID。在 POST /knowledge/add 中明确填写 knowledge_base_id，添加标题和少量正文。模型处理的文本会发往所配置的服务。
4. 从响应 document_ids 获取文档 ID，通过 GET /knowledge/documents/{document_id}/chunks 并指定 chunk_type=child，查看 context_text、retrieval_text、context_status 和 context_metadata。completed 表示新生成，cached 表示复用本地结果，skipped 表示模型返回 NONE、认为无需增强，failed 表示降级，disabled 表示主动关闭。导入成功不代表每个子块都增强成功。
5. 在 POST /search 中指定测试库 ID 验证检索。前端的当前库选择不会改变 Swagger 参数，其他库测试都要显式填写 knowledge_base_id。

可通过以下命令查看服务状态和后台错误。

~~~powershell
docker compose ps
docker compose logs --tail 100 backend
~~~

**已有文档与缓存**

切换增强 LLM 不会自动重新生成已有文档的背景。新导入的文档使用新配置，已有文档继续使用原来的检索文本和向量。

要用新 LLM 处理已有文档，在 Swagger 调用 POST /knowledge/documents/{document_id}/reindex，并设置 contextual=true。它复用已保存的解析结果，重新分块、生成背景、向量化并刷新 BM25，不需要重新上传原文件。该操作会替换文档当前片段，chunk_id 可能变化，内容版本号不会因此递增。先在测试文档验证，再按需处理正式文档。

本地增强结果缓存的标识包含服务地址、模型名、思考参数、提示词内容与版本以及原文信息，更换这些信息后会使用不同的缓存标识。如果地址和模型名保持相同，但服务背后的模型或行为变了，可提高 CONTEXTUAL_PROMPT_VERSION，例如 v1 改为 v2，再执行 reindex。

CONTEXTUAL_CACHE_ENABLED 控制 PostgreSQL 中的背景结果复用。模型服务端的 Prompt Caching 取决于供应商实现，不会因为本地结果缓存开启就自动生效。当前只汇总响应中的 prompt_cache_hit_tokens 等字段，其他服务未返回相同字段时，统计为 0，不能据此判断服务端完全没有缓存。

**常见问题**

| 现象 | 优先检查 |
|---|---|
| 后端启动提示缺少 DASHSCOPE_API_KEY | 向量化密钥尚未配置，独立于增强 LLM 的密钥 |
| fallback_reason=missing_api_key | DEEPSEEK_API_KEY 为空，或修改 .env 后未重新创建容器 |
| http_400 | 模型请求格式、thinking 或 reasoning_effort 等参数不被服务接受 |
| http_401 / http_403 | 密钥或模型访问权限 |
| http_404 | API 基础地址、拼接后的路径、模型名称 |
| timeout / network_error | 本地服务是否已启动，地址和端口是否能从容器访问，必要时调整 CONTEXTUAL_TIMEOUT |
| incomplete_output | 输出被截断，检查思考模式和当前固定的 max_tokens=128 |
| over_token_budget 或其他 validation 原因 | 输出长度、格式及现有检索文本校验，查看 failure_detail |
| 改完模型却看见旧背景 | 旧文档尚未 reindex，或复用了同配置的缓存 |

增强服务暂时不可用时，可以设置 CONTEXTUAL_ENABLED=false 并重新创建容器，让后续导入使用标题路径加原文。向量化服务仍需正常可用。这个开关不会删除已有文档中的背景，已有文档若要改成基础索引，应显式 reindex 并设置 contextual=false。

**直接运行 Python 后端时的环境**

当前代码通过 os.getenv 读取环境变量，没有自动加载 .env 的逻辑。Docker Compose 会注入配置，直接运行 Python 时则需要先在启动它的同一终端设置变量。以下是 PowerShell 的关键变量示例，其余参数按需同样设置。

~~~powershell
$env:DASHSCOPE_API_KEY="替换为接收者自己的百炼密钥"
$env:DATABASE_URL="postgresql://knowledge:knowledge_dev@127.0.0.1:5433/knowledge"
$env:CONTEXTUAL_ENABLED="true"
$env:CONTEXTUAL_BASE_URL="http://127.0.0.1:11434/v1"
$env:CONTEXTUAL_MODEL="替换为本机实际可用的模型名"
$env:DEEPSEEK_API_KEY="local-placeholder"
$env:CONTEXTUAL_REASONING_EFFORT=""
~~~

DATABASE_URL 要与实际数据库匹配，示例使用本项目 Compose 的本机映射和开发默认账号。依赖安装及 Uvicorn 启动命令见下方“本地开发”。

**启动与地址**

在包含 docker-compose.yml 的本项目目录打开终端，Docker Desktop 就绪后运行。

```powershell
docker compose up -d --build
```

- [知识库页面](http://localhost:5175)
- [Swagger 接口调试](http://localhost:8010/docs)
- [健康检查](http://localhost:8010/health)

数据库保存在 PostgreSQL 数据卷，原始文件和解析模型缓存保存在 knowledge-data 数据卷。首次 PDF 解析需要初始化模型，较大扫描件导入耗时更长。

**先在 Swagger 预览分块**

找到 `POST /knowledge/chunking/preview`，点击 Try it out，输入下面的完整 JSON。字符串中的换行使用 `\n`。

```json
{
  "title": "设备手册",
  "content": "# 售后服务\n## 保修政策\n本设备支持XG-4090-PRO，建议安装v2.3.1版本驱动。出现E-502错误时，应先检查供电和散热，再按说明恢复服务。设备保修期限为三年，维修时需要提供购买记录和产品编号。\n## 退款政策\n支持七天无理由退款，符合条件时可以申请原路退款。",
  "parent_size": 120,
  "parent_max_tokens": 1024,
  "child_size": 40,
  "child_overlap": 12
}
```

查看 `parents` 和 `children`。`parent_index` 对应父块的 `chunk_index`，这是预览临时编号，实际入库关联使用 UUID `parent_id`。

- `heading_path` 展示所属章节。
- `protected_terms` 展示当前片段中命中的保护词。
- `protected_matches` 展示保护词在当前片段中的位置，采用左闭右开区间。
- `bm25_tokens` 展示该片段带标题背景后的索引词项，英文统一小写。
- `embedding_token_count` 仅展示增强前的标题与正文 token 数（含特殊 token），默认上限 208。
- `start_offset` 和 `end_offset` 是子块在父块正文中的位置。表格重复表头时，位置描述原始数据段，子块正文另带重复表头，由 `table_header_repeated` 标记。

较小参数用于观察边界，正式导入使用父块 1024 token 预算与 1500 字符安全上限、子块 400 字符和最多 60 字符 overlap。也可以提供 `blocks`，结构沿用文档详情的 `parsed_content.blocks`。预览只计算，数据库片段数量保持原值。

**查看已上传 PDF 的预览和实际分块**

1. 在 `GET /knowledge/bases/{knowledge_base_id}/documents` 查询文档 ID。默认知识库 ID 为 `00000000-0000-4000-8000-000000000001`。
2. 调用 `GET /knowledge/documents/{document_id}/chunking-preview`，复用保存的解析结果预览新策略。
3. 对需要更新的文档调用 `POST /knowledge/documents/{document_id}/reindex`。新结果准备好后事务替换旧片段并刷新 BM25。旧 chunk_id 可能变化，重排或评测引用需要使用新 ID。
4. 调用 `GET /knowledge/documents/{document_id}/chunks`，`chunk_type=parent` 查看父块，`chunk_type=child` 查看子块。
5. 从子块复制 `parent_id`，调用 `GET /knowledge/chunks/{chunk_id}` 查看对应父块。文档分块列表还支持使用 `parent_id` 筛选该父块下的所有子块。

旧文档保留原片段，等待明确执行重新切片。缺少完整正文和解析结果的历史迁移记录，需要重新上传原文档。

`GET /knowledge/stats` 返回 `parent_chunks`、`child_chunks`。兼容字段 `total_chunks` 表示可检索子块数量。

**专业词表**

编辑 `backend/ingestion/protected_terms.json`，使用 JSON 字符串数组登记固定名称和中文业务术语。修改后重新构建后端，查询分词会加载新词表。已有片段的边界及向量需通过单篇 reindex 更新。

规则识别 XG-4090-PRO、RTX-4090、E-502 等型号与错误码，以及 v2.3.1 等版本格式。词表和规则有明确覆盖范围，未知中文术语主要依靠自然边界保持完整。

父块可以跨页。正文页码按来源块定位，缺少行级页码的跨页表格保守保留相关页码集合。表格优先沿行切分并重复表头，超长单行会进一步细分。

标题或单个保护词本身超过 token/长度上限时，接口返回说明原因的 422，可缩短标题或调整词表和预览长度参数。

**本地开发**

后端建议 Python 3.12，并准备好 PostgreSQL 与 PGVector。在 backend 目录安装三组依赖后启动。

```powershell
python -m pip install -r requirements.txt -r requirements-parsing.txt -r requirements-chunking.txt
python -m uvicorn api.main:app --port 8010
```

数据库连接通过 DATABASE_URL 配置，Docker Compose 默认映射本机 5433 端口。前端在 frontend 目录运行 `npm install` 和 `npm run dev`。

**代码位置**

| 文件 | 职责 |
|---|---|
| backend/ingestion/document_loader.py | Docling、OCR 和文本解析 |
| backend/ingestion/native_chunker.py | Docling HybridChunker、原生文档及旧 blocks 适配 |
| backend/ingestion/chunker.py | 原生父块结果校验、递归子块和安全边界 |
| backend/ingestion/terminology.py | 专业词识别和统一 BM25 分词 |
| backend/ingestion/protected_terms.json | 可维护词表 |
| backend/knowledge/embedding.py | 百炼文本嵌入模型调用 |
| backend/knowledge/knowledge_base.py | 向量化、索引更新、预览和重新切片 |
| backend/knowledge/database.py | 父子块事务入库及查询 |
| backend/knowledge/schema.sql | 数据结构和兼容迁移 |
| backend/api/main.py | Swagger 接口 |

**验证**

在 backend 目录运行 `python -m unittest discover -s tests -v`。端到端测试需显式提供 `KNOWLEDGE_TEST_ADMIN_DSN`，会新建随机命名的独立测试数据库，完成后删除该测试库。默认运行跳过数据库集成测试。

**Docling 原生分块标识**

预览返回 parent_strategy 为 Docling HybridChunker，chunking_version 为 docling-hybrid-v1。docling_input_source 为 native_parser 时，使用文件解析后保存的完整 DoclingDocument。为 blocks_adapter 时，使用简化 blocks 适配出的原生文档，标题层级及来源精度取决于原 blocks。

新文件上传保存 parsed_content.docling_document，包含原生元素、表格和来源结构。旧文件需要原始解析结构时，可以使用新文件名重新上传，重新经过解析器并创建独立文档。普通 reindex 复用现有解析结果，并将适配后的原生结构保存到 parsed_content。

HybridChunker 的 merge_peers=True 只会在标题等条件允许时合并相邻块。短小节仍可能产生相同正文的一父一子。父块输出经过项目层字符/token 上限和专业词边界校验，子块继续使用现有递归切分及保护逻辑。

原生父块预算由预览参数 parent_max_tokens 调整。parent_size 继续表示项目层字符安全上限。子块的 256 token 检查包括标题背景和特殊 token。

## 文本嵌入模型

在项目根目录的 .env 配置 `DASHSCOPE_API_KEY`（阿里云百炼 API Key），参照 .env.example。默认调用 `text-embedding-v4` 的 OpenAI 兼容接口，输出 1024 维向量。可通过 `EMBEDDING_MODEL`、`EMBEDDING_DIMENSION`、`EMBEDDING_BASE_URL` 调整，单次请求最多 10 条输入。
服务启动时会把旧模型或维度不一致的子块重新向量化，保留原切片与上下文；也可以调用 `POST /knowledge/reindex-embeddings` 手动重算。`GET /knowledge/embedding` 可查看当前模型与维度。旧的 all-MiniLM-L6-v2 向量不再参与向量召回。

## 上下文增强 LLM

本地模型和远程 API 的配置、接口兼容性、切换后生效及排错步骤，统一见 [模型切换与环境配置](#model-handoff)。增强 LLM 与向量模型分别配置。

启用时对新文档子块尝试生成背景，失败使用标题路径加原文兜底，模型返回 NONE 时标记 skipped。内置示例初始化和分块预览不请求增强模型。完整文档超过 48000 个 UTF-8 字节时，增强依据退化为文档标题、父块和当前片段。

默认同一文档首个请求完成后再并发，最多同时处理 3 个请求，超时 30 秒，临时错误最多重试两次。PostgreSQL context_cache 复用生成过的背景，模型服务端缓存以实际供应商能力和响应为准。

子块默认为背景及拼接预留 48 token，标题与正文预算为 208 token，最终文本受 256 token 的保守校验约束。失败原因在 context_metadata.failure_category 和 failure_detail 中查看，完整状态说明见 [Swagger 验证](docs/API.md#deepseek)。

## 文档内容更新

使用 PUT /knowledge/documents/{document_id}/content 更新正文，或 PUT /knowledge/documents/{document_id}/file 上传新版文件。
指定原文档 ID，并建议传 expected_version。相同内容跳过，成功替换后 version 递增，原文档 ID 不变。
普通新增接口不会自动覆盖同名文档。GET 文档详情可查看 content_hash 和 version。
更新失败保留旧版本。操作示例见 [Swagger 更新试验](docs/API.md#swagger-更新试验)。

## 前端批量导入

“导入知识”提供并列的手动文本和文件上传入口。文件上传不使用文本表单的标题、正文。
文件选择器支持多选，可追加、移除后开始导入。浏览器逐个调用已有上传接口，每个文件单独展示结果。
失败文件可重试，成功或重复跳过的文件不会因“重试失败文件”再次提交。
前端预检文件格式、空文件和每文件 10 MiB 上限，后端继续验证。入库后片段总数自动更新。
队列保存在当前页面内存，刷新或关闭页面会丢失尚未处理的队列。已成功入库的数据不会丢失。
批量导入仍属于新增操作，更新已有文档请使用文档更新接口。

## 前端更新文档

进入“分块详情”，在文档下拉框选择已有文档，点击“选择新版文件”，再点击“更新文档”。
页面自动提交选中文档 ID 和选择文件时的版本号，成功后刷新版本及父子分块，相同内容显示未变化。
失败保留文件选择供重试。版本冲突时需要点击“刷新文档”，重新选择新版文件后再提交。
更新过程中禁用文档切换与相关刷新，避免更新目标混淆。文件限制与新增上传一致。

## 删除文档

“分块详情”中选择文档，点击“删除当前文档”，确认弹窗中的文档名称后删除。
对应父子分块、向量和增强缓存会一起清除，BM25 切换为删除后的索引。
接口为 DELETE /knowledge/documents/{document_id}，前端携带 expected_version 防止误删已更新版本。
源文件在数据库提交后按引用关系和 uploads 目录边界尝试清理，失败会显示警告。
删除为永久操作，没有回收站。

## 当前知识库

页面“当前知识库”选择器支持切换，旁边可新建或编辑知识库。创建成功自动切换，编辑后保留当前选择。
上传、批量上传、手动文本添加、检索和片段数量都显式传递当前 knowledge_base_id。
文档列表使用当前库的列表接口，文档更新和删除按该列表中选中文档的 ID 执行。
切换时清空上一库的搜索结果、文档选择、父块缓存和详情。
导入、检索及文档写入期间暂时禁用知识库切换，避免目标变化。
每个知识库在当前页面内分别保留导入草稿和文件队列，刷新页面会清除草稿和队列。
浏览器记住最近选择的知识库 ID，重新打开时会核对服务端列表，失效则回退默认库。

## 删除知识库

选择“当前知识库”，点击“删除知识库”，确认弹窗中的名称、文档数和片段数后执行。
永久删除库内全部文档、父子分块、向量和增强缓存，移除该库 BM25 索引，不影响其他库。
原文件及留存版本文件在数据库提交后按 uploads 目录边界和引用关系清理，失败时提示清理警告。
删除后自动切换到剩余知识库，没有剩余库时显示空状态，仍可新建。
默认知识库也可删除。独立初始化标记确保删除后重启不会自动重建默认库。
每个库的导入草稿和文件队列在当前页面分别保留，删除某库时只清掉该库的草稿与队列。

## 自适应 HNSW 向量查询

后端初始化时执行 knowledge/hnsw.sql，使用 PostgreSQL 15 和 pgvector 0.8.0 以上版本。首次建图会占用时间、磁盘并阻塞表写入，已有大库请安排维护窗口。首次建图后会采集统计，批量导入后可执行 ANALYZE chunks 和 ANALYZE documents。

- 仅对 text-embedding-v4 的 1024 维子块建 L2 部分表达式索引。旧模型向量仅与对应模型和维度的查询做精确比较。父块及未完成文档不参与检索。
- 先判断符合条件的记录是否超过 max(HNSW_EXACT_THRESHOLD, top_k)，默认阈值 1000。超过阈值才提交允许 HNSW 的查询。日志 requested_path 表示应用选路，实际扫描由 PostgreSQL 决定。用 EXPLAIN (ANALYZE, BUFFERS) 检查执行计划。
- 事务内启用 strict_order 迭代扫描。初始 ef_search 从 40 按需翻倍至覆盖 K，最高 320。按知识库和初始档位统计，每 20 次中至少 4 次回退则升一档，不自动降档。统计仅保存在当前进程，最多 512 组，重启清空。
- 返回不足 K 条时，在同一只读快照下复用查询向量，精确结果整体替换近似结果。返回条数充足并不保证近邻集合完全一致。保留原来的分数、独立 BM25 结果和 API 字段。
- HNSW_ENABLED=false 后重启后端可切回精确查询，不删除现有索引。HNSW_ITERATIVE_SCAN 仅接受 strict_order，其他值走精确路径。HNSW_M 和 HNSW_EF_CONSTRUCTION 仅对新建索引生效。索引构建失败或 pgvector 版本不足时记录日志并沿用精确检索。

### 离线验证

在 backend 目录使用项目 Python 环境，设置 KNOWLEDGE_TEST_ADMIN_DSN 指向有建库权限的隔离 PostgreSQL 测试实例。下面两条命令分别运行索引测试和合成数据基准。脚本只创建和清理随机命名的临时数据库，不需要模型密钥。

    python -m unittest discover -s tests -p test_hnsw_search.py -v
    python -m tests.benchmark_vector_search

基准使用 100 个随机中心生成 10,000 条 1024 维向量，另一个知识库含 100 条干扰数据。预热 4 轮，交替执行 50 对 Top 5 查询。计时包含选路和必要回退，不包含建立连接、外部模型、BM25 和 HTTP。请用实际数据分布重新校准阈值，尤其要检查目标知识库占比很小时的结果。


## BM25 文档级增量索引

服务启动时自动建表 `bm25_versions`，从已完成文档的子块重建内存索引。新增、上传、重建、修改和删除只处理受影响文档。文档和索引版本同事务提交，提交后在共享锁内更新倒排表。缓存更新失败或版本不符时，下次查询先从数据库恢复。直接用 SQL 改动分块不会自动推进版本，需重启服务。建议单进程运行，跨进程并发读写不能保证两路检索在同一版本。

`backend/knowledge/bm25.py` 按查询词取命中子块的并集。用文档频率直方图维护 BM25Okapi 负 IDF 修正，保留重复查询词、零分和负分命中。当任一查询词命中至少 256 个子块且覆盖至少 1/16 的已分配槽位时，使用 NumPy 批量评分并按第 K 名分数分区，同分按原顺序处理。其他查询仍走逐条评分，候选超过 64 且超过 4 倍 top_k 时用堆选取前 K 项。rank-bm25 用于测试和基准对照。高频词可能命中全库，内存和首次建索引开销会增加。

在 backend 目录执行 `python -m unittest discover -s tests -p test_bm25_index.py` 检查评分兼容性，执行 `python -m knowledge.benchmark_bm25` 复现实验。基准包括空格分词合成文本与项目分词器处理的中文模拟制度。统计内存检索时间，不含分词、数据库、外部模型和 HTTP。
