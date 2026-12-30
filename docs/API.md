# 知识库接口约定（三级模型）

[企业隔离与文档授权扩展接口](企业隔离与文档权限.md)

根地址 http://localhost:8010，Swagger 为 /docs。

启用 JWT 后业务接口需要 Authorization: Bearer <access_token>，登录和角色规则见[登录与角色权限](登录与角色权限.md)。

## 数据结构

knowledge_bases → documents → chunks。每一级使用 UUID。chunks.parent_id 可关联同一文档内父块，新导入子块通过 parent_id 关联父块，历史单层片段的 parent_id 可能为 null。legacy_chunk_id 记录迁移前旧片段 ID。向量字段兼容 384 与 1024 维，当前使用百炼 text-embedding-v4 的 1024 维向量。

默认知识库 ID 为 `00000000-0000-4000-8000-000000000001`，保持现有前端调用兼容。

## 创建与查看知识库、文档、分块

| 方法及路径 | 用途 |
|---|---|
| GET /knowledge/bases | 列出知识库、文档数与分块数 |
| POST /knowledge/bases | 创建知识库，JSON body: {"name": "产品知识库", "description": ""} |
| PUT /knowledge/bases/{knowledge_base_id}?expected_updated_at=... | 修改名称及描述，返回更新后的知识库基本信息 |
| GET /knowledge/bases/{knowledge_base_id}/documents | 查看知识库下所有文档 |
| GET /knowledge/documents/{document_id} | 查看文档状态与结构化解析结果 |
| GET /knowledge/documents/{document_id}/chunks | 查看文档下所有片段 |
| GET /knowledge/chunks/{chunk_id} | 根据片段 UUID 获取文本及来源，可用于父块回填 |
| GET /knowledge/stats?knowledge_base_id=... | 获取指定知识库分块数，省略 ID 时使用默认库 |
| GET /health | 服务状态 |

## PUT /knowledge/bases/{knowledge_base_id}

从 GET /knowledge/bases 获取目标库的 updated_at，原值经 URL 编码后传给查询参数 expected_updated_at。请求体示例为 {"name":"产品资料","description":"规格和售后政策"}。名称去除首尾空白后为 1 至 100 个字符，描述传空字符串或省略时清空。

成功返回 id、name、description、created_at、updated_at。库不存在返回 404，重名或编辑期间数据变化返回 409，参数不合法返回 422。发生版本冲突时先重新读取知识库信息。修改不触发分块和索引重建。

## POST /knowledge/add

可选 query 参数 `knowledge_base_id`。JSON body：

```json
{
  "documents": [
    {"title": "产品说明", "content": "RTX-4090支持相关驱动程序。"}
  ]
}
```

返回 message、added_chunks（实际新增子块数）、total_chunks（所属知识库可检索子块数）、knowledge_base_id。同一知识库重复提交相同标题、文件名、文件类型及正文的新文档时不重复入库。历史迁移片段与新文档采用不同 ID 生成依据。

## POST /knowledge/upload

Excel 文件支持 .xlsx 上传及指定文档的文件更新。工作簿按一篇文档入库，工作表名进入标题块，多行数据区保留为表格，单行区域按文本处理。跳过空白及隐藏工作表，不将工作表编号当成页码。公式使用已保存的计算结果。损坏或无可读数据的工作簿返回 422。

可选 query 参数 knowledge_base_id，multipart/form-data 字段 file。支持 PDF（含扫描件）、DOCX、PPTX、XLSX、Markdown、HTML 网页文件、UTF-8 TXT、JSON 文档数组，最大 10 MiB。返回入库统计、filename、document_ids、status。相同知识库内重复上传同名同字节文件返回已有文档 ID。失败时查询文档列表可查看 failed 与 error_message，重新上传可重试。

文档详情接口返回 content（完整 Markdown/文本）、parsed_content（title、file_type、content、blocks）、file_path。结构化块包含 type、content、level、page_numbers；无可靠页码使用空数组。PDF 与 PPTX 分块有可确认页码时保存 page_number。旧文档的 parsed_content 可能为 null。

## POST /search

query 参数 query、top_k（默认 5，范围 1～100）、knowledge_base_id（可省略）。

```http
POST /search?query=401&top_k=3
```

返回示例（ID、分数为演示值）：

```json
{
  "query": "401",
  "knowledge_base_id": "00000000-0000-4000-8000-000000000001",
  "vector_results": [
    {
      "chunk_id": "00000000-0000-4000-8000-000000000002",
      "document_id": "00000000-0000-4000-8000-000000000003",
      "knowledge_base_id": "00000000-0000-4000-8000-000000000001",
      "parent_id": null,
      "chunk_type": "child",
      "title": "技术故障排查",
      "content": "登录失败 401 错误表示认证失败。",
      "chunk_index": 0,
      "page_number": null,
      "legacy_chunk_id": null,
      "rank": 1,
      "score": 0.6
    }
  ],
  "bm25_results": []
}
```

两路结果结构一致，各自最多 top_k 条，统一 chunk_id、rank 从 1 开始。向量 score 为 1 - L2 平方距离，BM25 score 为 BM25 原始评分。第二组可按 rank 做 RRF 融合并重排，再通过 parent_id 回查父块。第三组可用 chunk_id 标注。没有匹配词时 BM25 返回空数组，空知识库两路均返回空数组。不存在的知识库、文档、片段返回 404。

## 父子分块与专业词保护

新导入和单篇重新切片采用父块最多 1500 字符、子块最多 400 字符、普通文本 overlap 最多 60 字符。子块包含标题背景后的真实输入沿用 256 token 的保守上限。

| 方法及路径 | 用途 |
|---|---|
| POST /knowledge/chunking/preview | 提交 title、content 或 blocks，以及 parent_size、child_size、child_overlap，预览父子块和专业词保护 |
| GET /knowledge/documents/{document_id}/chunking-preview | 从已保存解析结果计算默认策略预览 |
| POST /knowledge/documents/{document_id}/reindex | 单篇重建并事务替换旧片段，chunk_id 可能改变 |
| GET /knowledge/documents/{document_id}/chunks?chunk_type=parent | 查看已入库父块 |
| GET /knowledge/documents/{document_id}/chunks?chunk_type=child | 查看已入库子块 |
| GET /knowledge/documents/{document_id}/chunks?parent_id=... | 查看指定父块下的子块 |
| GET /knowledge/embedding | 查看当前文本嵌入模型、维度和密钥是否已配置 |
| POST /knowledge/reindex-embeddings | 为旧模型或维度不一致的子块重算向量，保留原切片与上下文 |

预览返回 parents、children、parent_count、child_count、config。每个片段带 heading_path、page_numbers、protected_terms、protected_matches、bm25_tokens，子块另有 embedding_token_count。预览 parent_index 是临时关联编号，数据库关联使用 parent_id UUID。

存储和检索结果补充 heading_path、page_numbers、protected_terms。单块查询和分块列表补充 start_offset、end_offset、table_header_repeated。普通子块偏移对应父块正文，表格偏移对应原始数据段，正文中另附重复表头。无可靠页码时 page_numbers 为空，多页来源时兼容字段 page_number 为空。

知识库统计返回 parent_chunks、child_chunks，total_chunks 与 child_chunks 一致。文档列表返回 parent_chunks 和 total_chunks，以及 chunking_version。新策略为 docling-hybrid-v1，旧记录可以为空。

专业词由格式规则及 backend/ingestion/protected_terms.json 维护。文档与查询分词规则一致，英文统一小写。预览示例与操作步骤见项目 README。

旧文档保留原分块，按文档明确执行 reindex 后更新。重建失败时旧片段保留，缺少完整原文和解析结果的迁移文档需要重新上传原文件。

## Docling 原生父块

父块由 Docling HybridChunker 生成，merge_peers=True。预览新增 parent_max_tokens 参数，默认 1024，范围 32～8192。原 parent_size 继续表示项目层字符安全上限，默认 1500。子块策略继续采用递归切分及专业词保护。

预览结果新增 parent_strategy（Docling HybridChunker）和 docling_input_source（native_parser 或 blocks_adapter）。config 同时返回 parent_max_tokens 和 merge_peers。标题层级按 Docling 原生结构处理，同标题块在预算允许时合并。

parsed_content 新增 docling_document、docling_page_map、docling_input_source。新解析文件保存完整 DoclingDocument。旧解析记录使用 blocks 适配，明确保留来源页码，普通重建不重新执行 OCR。reindex 成功时将原生结构及 docling-hybrid-v1 版本与新片段在同一事务中提交。

## DeepSeek

1. GET /knowledge/contextualization 查看 enabled、api_key_configured 和模型名，仅检查配置。
2. POST /knowledge/add 或 /knowledge/upload 导入新文档。看 document_ids 和 contextualization。重复上传文件返回 skipped=duplicate，重复文本不会重复处理。
3. GET /knowledge/documents/{document_id}/chunks 选 chunk_type=child。content 为原文，context_text 为生成背景，retrieval_text 为两路检索输入。
4. POST /knowledge/documents/{document_id}/reindex 设置 contextual=false 可强制使用基础索引，true 恢复默认增强。此操作替换该文档当前索引，可能改变旧片段 ID。使用独立测试文档比较。
5. POST /search 查询同一知识库，检查两路结果中的 retrieval_mode、context_text、parent_id。分块预览不生成背景。

context_status 为 completed（新生成）、cached（本地复用）、skipped（模型判断无需补充背景）、disabled（主动关闭）、failed（自动降级）或 legacy（历史数据）。
failed 时查看 context_metadata.failure_category：provider（服务失败，failure_detail=retries_exhausted 时表示重试耗尽，provider_error 记录最后一次错误）、validation（输出未通过校验）、config（配置问题）、internal（内部处理错误）；fallback_reason 保留具体原因。skipped 的 context_metadata.skip_reason=model_none。
无密钥时用新文档观察兜底，已有有效缓存会先复用。generated、reused、skipped、failed、disabled 合计为子块总数。导入或重切返回的 contextualization 汇总增加 skipped、failed_provider、failed_validation、failed_config、failed_other。
prompt_cache_hit_tokens 与 prompt_cache_miss_tokens 为服务商返回的计数汇总，缺失计作 0，reused 表示本地复用条数。

CONTEXTUAL_BASE_URL 和 CONTEXTUAL_MODEL 也可以指向本地 Ollama 的 OpenAI 兼容接口。使用 qwen3 等思考模型时设置 CONTEXTUAL_REASONING_EFFORT=none，避免思考内容占满 max_tokens=128 的输出预算。

## 指定文档更新

文档详情和文档列表新增 content_hash（原文件字节或提交的 UTF-8 正文的 SHA-256）和 version。
新入库默认 version=1。历史文档保持原 ID，启动时从仍存在的原文件或已保存正文补充 hash。
历史原文件已经丢失且没有可还原字节时 hash 可为空，首次更新仍可正常进行。

PUT /knowledge/documents/{document_id}/content 接收 JSON，例如

    {"title":"退款政策测试","content":"当前退款处理时限为三个工作日。"}

PUT /knowledge/documents/{document_id}/file 接收 multipart file，格式与上传接口相同，最大 10 MiB。
这两个接口可传 query 参数 expected_version（整数，建议使用 GET 文档详情里的 version）。
版本过期返回 409，文档不存在返回 404，文件解析失败返回 422，文件格式不支持返回 400。
更新文件只允许解析出一篇文档，JSON 数组只允许一个对象。
普通 POST /knowledge/upload 和 /knowledge/add 继续表示新增，不会按同名自动覆盖。

updated=false、reason=unchanged 表示相同内容跳过，不调用增强或向量模型、不递增版本。
文件内容相同但改名也会跳过，文件名不会随这次无内容更新而修改。
正文相同但标题改变仍重建标题相关索引并递增版本，此时 hash 可以保持相同。
更新成功返回 document_id（保持不变）、previous_version、version、content_hash、片段数量和增强统计。

### Swagger 更新试验

1. POST /knowledge/bases 创建一个独立测试知识库，记录知识库 ID。
2. POST /knowledge/add 使用该知识库，添加一篇“退款政策测试”，正文为“旧政策标记 OLD2026，退款七天到账。”。
3. 从响应 document_ids 取文档 ID。GET /knowledge/documents/{document_id} 确认 version=1 并记下 hash。
4. PUT /knowledge/documents/{document_id}/content，expected_version=1，提交相同标题和正文。应 updated=false，version 仍为 1。
5. 同一接口提交“新政策标记 NEW2026，退款三天到账。”。应 updated=true，version=2，hash 改变，document_id 不变。
6. GET 文档详情和 GET /knowledge/documents/{document_id}/chunks?chunk_type=child，确认只保留当前片段。
7. POST /search 指定测试知识库，分别查 OLD2026 和 NEW2026。检查 BM25 是否移除旧标记并出现新标记。向量检索可能返回语义相近的新版片段，检查原文，不要仅以是否返回条目判断。
8. expected_version=1 再提交更新，应 409。读取 version=2 后再提交。
9. 文件更新可先用 POST /knowledge/upload 上传 TXT，再用 PUT /knowledge/documents/{document_id}/file 上传新版 TXT。相同字节跳过，不同字节递增版本。
10. 用更新文件接口上传编码错误的 TXT 或非法 JSON，确认 422 后旧 version、hash、正文和片段仍保持原值。

新版本在解析、增强、向量及 BM25 增量准备完成后才提交。数据库内片段替换、文档内容、hash、文档版本和知识库 BM25 版本在同一事务提交。
检索共享锁保护当前单进程服务的 BM25 切换。更新准备阶段旧版本继续可检索。
DeepSeek 增强失败沿用标准文本兜底，向量化或写入失败才会阻止整次内容更新。
新文件使用独立路径写入，失败时清理该次文件。成功后旧文件暂时保留，但没有历史版本查询和回滚接口。
reindex 只重建已有内容的索引，不递增内容版本、不改变 content_hash。chunk_id 可能变化。
目前仍按整个文档重建，未实现子块差异更新。版本检查覆盖其他进程的写入冲突，但内存 BM25 多进程同步暂不在此实现范围。

## 删除文档

DELETE /knowledge/documents/{document_id} 永久删除指定文档，query 参数 expected_version 可用于版本检查。
前端“分块详情”选择文档后点击“删除当前文档”，弹窗确认后提交当前文档 ID 和版本。
取消或 Escape 不提交请求。删除成功后刷新文档列表、片段数量和分块详情，并清空旧检索结果。
删除最后一篇文档后显示空列表，保留知识库本身。普通更新入口保持可用。

成功响应包含 deleted=true、deleted_parent_chunks、deleted_child_chunks、deleted_cache_entries 和 file_cleanup。
不存在或已删除返回 404，版本过期或文档正在处理返回 409。
父子分块、PGVector 向量和 PostgreSQL context_cache 由外键级联在同一事务删除。
提交成功后按文档 ID 移除 BM25 倒排记录。提交失败仍可检索旧数据。若提交后缓存更新失败，下一次检索先根据已提交的数据恢复索引。
该索引切换沿用当前单进程服务模式，多进程独立内存索引同步不属于本次实现。

数据库提交后尝试删除 uploads 目录内未被其他文档引用的当前源文件和该文档专属的留存版本文件。
多个 JSON 文档共用的原文件会保留到最后一个引用删除。不会删除 uploads 之外的文件。
文件系统清理与数据库事务不能原子提交，文件清理失败会在 file_cleanup.failed 中报告，
但数据库记录和索引已经成功删除。file_cleanup.shared 表示保留共享文件，
outside_uploads 表示因目录边界保留的文件。

Swagger 建议在独立测试知识库新增一篇文档，记录 ID 和版本。
执行 DELETE 并填 expected_version，随后 GET 文档和分块应返回 404，
查看知识库片段数减少，搜索返回的条目不再包含该 document_id。
再次删除相同 ID 应返回 404。验证其他文档仍可检索。
该操作无法撤销，当前没有回收站。

## 前端多知识库

GET /knowledge/bases 加载可选知识库，POST /knowledge/bases 创建，重名返回 409。
前端为 /knowledge/stats、/knowledge/add、/knowledge/upload 和 /search 显式传入 query 参数 knowledge_base_id。
文档列表调用 GET /knowledge/bases/{knowledge_base_id}/documents。
文档详情、片段、更新及删除继续使用 document_id，来源为当前知识库的文档列表。
前端选中状态不会改变 Swagger 的后端默认参数，Swagger 测试其他库时仍需填写对应 knowledge_base_id。
此功能为知识库数据范围选择，未新增用户权限或租户鉴权机制。

## 删除知识库

DELETE /knowledge/bases/{knowledge_base_id} 永久级联删除该库下 documents、chunks 和 context_cache。
向量随 chunks 删除，该库内存 BM25 缓存直接移除，其他知识库不变。
query 参数 expected_updated_at 可填 GET /knowledge/bases 返回的 updated_at。
前端打开确认弹窗前重新读取库列表，展示最新名称与数量并携带该时间戳。
若期间库内容发生变化则返回 409，需要刷新后重新确认。不存在返回 404，正在处理的文档也会阻止删除并返回 409。
成功返回 deleted=true、deleted_documents、deleted_parent_chunks、deleted_child_chunks、deleted_cache_entries 和 file_cleanup。
file_cleanup 记录源文件和库目录清理情况，共享文件保留，失败返回警告但数据库删除已提交。
仅清理 uploads 目录内的未引用文件，不访问外部目录。没有回收站或恢复接口。

默认库允许删除。service_initializations 保存一次性默认库初始化标记，旧实例升级仅补充标记，不重复导入示例。
删除默认库后，Swagger 里默认 knowledge_base_id 将指向不存在的库，请填写实际库 ID。
删空所有知识库后重启仍为空，可以 POST /knowledge/bases 重新创建。
GET /health 的 total_chunks 现为所有知识库的子块总数，与选中库无关。删除默认库或删空后仍可正常健康检查。

## 工作台只读扩展

双库 JWT 企业模式下，沿用 Bearer 登录令牌。以下路径为 8010 后端路径，5175 同源转发时加 /api。原有业务接口及返回格式不变。

| GET 路径 | 可用角色 | 返回内容 |
| --- | --- | --- |
| /access/bases/{knowledge_base_id}/visibility | 本企业已登录用户 | 当前账号可见文档 ID 到 visibility、manage 的映射，不披露其他成员名单 |
| /access/bases/{knowledge_base_id}/indexes | 企业管理员 | 当前库已发布版本、业务和检索子块数、维度和模型匹配向量数、HNSW 就绪状态、BM25 进程缓存、未完成任务 |
| /access/activity | 企业管理员 | 本企业最近 200 条操作和授权记录，时间、账号、对象、结果 |
| /access/progress/{job} | 可上传用户 | 仅限同一企业、同一用户的活动任务。stage 为 0 至 4，依次为上传、解析、分块、向量化、入库。任务不存在或已结束时返回 null |

上传可选携带 X-Upload-ID 请求头，每份文件使用独立 UUID。阶段查询只适用于当前单进程部署，最终结果以原上传响应为准。操作日志从部署后开始记录，保留原有授权事件。业务事件在响应阶段单独写入，日志写入故障不会回滚业务，不能用于保证完整性的合规审计。索引同步标记是批次和数量核查，逐条检查仍用双库对账命令。
