# CMS P1 验收报告（app-shell 切片）

- 日期：2026-12-21
- 工作区：`D:\Projects\rhosocial\python-cms\.worktree\app-shell`（分支 `feature/app-shell`）
- 依据：`docs/acceptance/p1-acceptance.md`、`docs/design/knowledge-platform.md`、
  `docs/design/app-shell.md`、`AGENTS.md`
- 状态：已执行可运行部分；R3、R16、M7、X5 已修复并复验；R5、R10、R11、M2、M3、M4
  已补齐动作并复验；未提交任何改动

## 摘要

| 结果 | 数量 |
|---|---|
| pass | 38 |
| fail | 0 |
| blocked | 20 |
| **合计** | **58**（I1–I8、R1–R18、M1–M10、W1–W17、X1–X5） |

失败项：**无**。R3、R16、M7、X5 原先的四项失败已在同一工作区修复并复验（见各行的证据），
R5、R10、R11、M2、M3、M4 由本轮新增的 REST/MCP 动作补齐。其余阻塞项集中在 Web 面
（编辑器、页面、会话身份、多语言）以及依赖 Web 面的跨面检查，不是测试无法运行。

## 环境与方法

- Python 3.14.9（worktree 的 `.venv3.14`，uv 管理）。
- 存储：ActiveRecord 栈 + SQLite（`tests/sqlite_support.py`），不使用 PostgreSQL。
- 身份：`local` 身份系统在真实 SQLite 身份表（`users` / `user_infos` / `user_sessions` /
  `user_access_tokens`）上运行 user app 自己的 `authenticate_*` 助手；REST/MCP 使用注入的
  假解析器（`Principal(subject, scopes)`），不使用真实 Keycloak。
- REST：FastAPI 应用进程内驱动，`httpx.ASGITransport`。
- MCP：`mcp` SDK 2.4.0 的 Streamable HTTP 传输，进程内 `httpx2.ASGITransport`，无网络。
- 媒体：`local` 真实文件系统 + 内存 S3 客户端（`tests/test_media.py` 的 fake），无真实 S3。
- Web/浏览器：本机不启动浏览器；Web 面在本切片没有路由。
- 每条命令都在 180 秒内完成；用例集合见各行的“证据”。

## 1. 身份与访问（I1–I8）

| 编号 | 结果 | 证据 | 说明 |
|---|---|---|---|
| I1 | pass | 无凭据 `POST /api/v1/collections` → **401** | REST 管理端点拒绝匿名 |
| I2 | blocked | Web 面无任何路由：`CMS_ENABLE_WEB` 默认 0，`CmsApplications.web` 为 `None` | 无法观察“303 到身份应用登录”；需要 Web 会话与登录流 |
| I3 | pass | 篡改 Bearer → **401**；REST 只读 Bearer，篡改 `RHOSOCIAL_SESSION` cookie 不参与（**401**）。在真实 SQLite 身份库上：篡改 session → `None`，且**不回退**到同时携带的有效 token | 非“半身份” |
| I4 | pass | SQLite 身份库：用户 `status=disabled` 且 session/token 均有效 → `authenticate_session_async` / `authenticate_access_token_async` 都返回 `None` | 由 user app 助手判定，不是 CMS 重实现 |
| I5 | pass | revoked 与 expired 的 session/token → `None` | 同上 |
| I6 | pass | 仅带 `cms.documents:read` 的 principal `POST /api/v1/collections` → **403** | scope 由 Access feature 强制 |
| I7 | pass | 请求头 `X-User-Id` / `X-Subject`：创建文档 **201**，`created_by="alice"`；query `user_id`/`subject`：**422**（类型化输入拒绝）；body `user_id`：**422**（extra 禁止） | 身份从不来自参数 |
| I8 | pass | `Settings.from_env` 同时给 `CMS_IDENTITY_DB_*` 与 `CMS_IDENTITY_OAUTH_ISSUER` → `ConfigurationError: ... exactly one identity system` | 启动即失败 |

## 2. REST（R1–R18）

| 编号 | 结果 | 证据 | 说明 |
|---|---|---|---|
| R1 | pass | `POST /api/v1/collections`（含 metadata schema、`schema_version=1`）→ **201**，响应 `"schema_version": 1` 且 `metadata_schema` 原样返回 | |
| R2 | pass | 按 collection 创建文章（`metadata={"clause":"1.1"}`）→ **201**，`"metadata_schema_version": 1`，`head.version_no=1` | |
| R3 | pass | 类型不符 → **422**，`error.code="metadata_invalid"`，消息含 `$.clause`；`required:["clause"]` 的 collection 收到 `metadata: {}` → **422** `metadata_invalid`（消息含 `clause`）；完全省略 metadata 同样 **422** | 回归：`tests/test_app_shell.py::TestRestSurface::test_empty_metadata_is_validated_against_the_collection_schema`。`DocumentCreateInput.metadata` 默认 `None`（缺省与空映射显式区分），collection 适用时无条件校验 |
| R4 | pass | 两次 `PUT /documents/{id}/draft` → **200**，draft revision `0` → `1`；`GET /documents/{id}` 仍 `head.version_no=1`；`document_versions` 行数 = 1 | 自动保存只动草稿 |
| R5 | pass | 先 autosave，再 `POST /api/v1/documents/{id}/versions` → **201**，head `version_no=2`、`document.revision=2`，草稿已被消费（再次保存 → **404** `draft_not_found`）；草稿 base 落后于 head → **409** `stale_version`；`expected_revision` 过期 → **409** `revision_conflict`；`POST /documents/{id}/suggestions` → **201**，建议 `open`、head 与 revision 不变 | 自动保存仍不产生版本（R4）。接受建议（accept）仍未绑定；本行以显式保存路径通过。回归：`tests/test_app_shell.py::TestExplicitSave`（3 项） |
| R6 | pass | 过期 `expected_revision=7` 的 autosave → **409**，`error.code="autosave_conflict"` | 注意：本切片没有 HTTP `If-Match`（agentplane 无该实现）；乐观锁是请求体字段 `expected_revision` |
| R7 | pass | `POST /documents/{id}/publications {"version_id": head}` → **201**；仓库 `get_active(id,"web").version_id == head` | 指针指向所选版本 |
| R8 | pass | 发布后再 autosave：活动指针仍指向原版本；`PublicArticle.project` 返回该发布版本 | 指针不动。head 前移只由显式保存触发（R5），发布指针不随 head 移动 |
| R9 | pass | `DELETE /documents/{id}/publications/web` → **200** `"active": false`；活动指针为 `None`；文档与 head 版本仍可读 | 版本保留 |
| R10 | pass | `GET /api/v1/documents/{id}/versions/1` → **200**（`version_no=1`）；`.../versions/{head_id}` → **200**（同一个 head）；`.../versions/99` 与 `.../versions/not-a-version` → **404** `version_not_found` | 按编号与 id 都可寻址。回归：`TestVersionPermalink` |
| R11 | pass | private / users / groups / organization / public 与已过期的 public 各一篇：owner alice 全部可读；bob（组 `editors`）读到 4 篇（users、groups、organization、public），carol 读到 2 篇（organization、public）；过期 public 对非 owner 不可见；`?user_id=` / `?subject=` → **422** | 主体与组来自已验证 principal 的 claims，不接受任何身份参数。回归：`TestSubjectAwareReads` |
| R12 | pass | 站点包直接投影：`FeedProjection`（public+private）只含 public；Atom 含公开标题、不含私有标题；`SitemapSection.from_articles` 只含 public 的 loc | Markdown 投影在本切片不存在（`site` 包无该类型） |
| R13 | pass | 同 R12：私有文章被 Feed/Sitemap 丢弃；`PublicArticle.project` 对非 public 可见性返回 `None` | |
| R14 | pass | `pytest tests/test_media.py -q -k "mixes_providers or unavailable_s3 or replicates"` → **3 passed**：一篇文章的引用集合同含 local / s3 / external，URL 分别为 local base、CDN、外部 URL | 媒体包层面；本切片没有 HTTP 上传路由 |
| R15 | pass | 同上：S3 不可用时 local 写入与读取成功，副本 `pending_providers == ("s3",)`，后续上传不再等 S3 | |
| R16 | pass | 超限 → `MediaTooLargeError`；路径穿越 → `MediaRejectedError` 且未写出根目录之外；**伪造 MIME 被拒绝**：PNG 字节以 `content_type="application/pdf"` 写入 → `MediaRejectedError`（local 与 s3 均拒绝，未落盘）；匹配的 PNG/JPEG/GIF/WebP/PDF 标签被接受；未声明时按签名给出类型，未知字节回落 `application/octet-stream` | 回归：`tests/test_media.py` 的 `test_local_accepts_a_matching_content_signature`（5 例）、`test_local_rejects_a_mismatched_declared_type`、`test_local_sniffs_the_type_when_none_is_declared`、`test_s3_rejects_a_mismatched_declared_type`。`MediaSignature` 在写入前做无依赖的签名校验 |
| R17 | pass | 域层：`CollectionSchema` v1（`clause` 必填）→ `next_version` 增加可选 `note` 得 v2；旧元数据仍通过校验；未知字段 `x-legacy` 原样保留 | 本切片没有更新 collection schema 的 REST 路由 |
| R18 | pass | 域层：`next_version` 把 `clause` 改为 integer、或删除属性 → `MetadataSchemaError` | 同上 |

## 3. MCP（M1–M10）

| 编号 | 结果 | 证据 | 说明 |
|---|---|---|---|
| M1 | pass | 真实 MCP 传输：3 篇文档后 `cms_documents_list {"limit":2}` → 2 条，`truncated=true` | 本切片的工具名是 `cms_documents_list`，不是设计里的 `articles.search` |
| M2 | pass | `cms_documents_section {"anchor":"h1","max_chars":300}` → 单节文本长度恰为 **300**、`truncated=true`，且不含下一个同级标题；短节 `truncated=false`；未知锚点 → 工具错误含 `block_not_found` | 输出有界（`max_chars` ≤ 8000）。回归：`TestMcpContentTools::test_section_reads_one_bounded_slice` |
| M3 | pass | `cms_documents_create_draft` → `{article_id, version:1, url, edit_url}`；`url=https://cms.example.com/en/a/mcp-notes`、`edit_url=https://cms.example.com/edit/{article_id}`（均由 `CMS_PUBLIC_URL` 生成）；该 `article_id` 可由 REST 读回 | 链接由配置的 base URL 生成；Web 页面本切片未装配（见 W 组），故不打开链接本身。回归：`test_create_draft_returns_links_from_the_configured_base` |
| M4 | pass | `cms_suggestions_create`（`base_version_id`=head）→ 建议 `status="open"`、`applied_version_id=null`；文档 `revision` 仍为 1、head 不变、`/versions/2` → **404** | 只生成建议，不发布。回归：`test_suggestions_create_never_publishes` |
| M5 | pass | 所有已注册工具的参数 schema 与 `{token, credential, password, ...}` 交集为空 | |
| M6 | pass | 同上，与 `{user_id, tenant_id, subject, sub}` 交集为空 | |
| M7 | pass | 线上调用 `cms_documents_publish` → MCP 工具结果 `is_error=true`，`structuredContent.error = {code:"unsupported", action:"document.publish", surface:"mcp"}`，文本含 `unsupported` 与动作 id；内部 `dispatch_on("mcp","document.publish")` 仍抛 `UnsupportedSurfaceError(code="unsupported")`；该工具名不出现在 `tools/list`，但保留在传输的 tool→scope 表（`cms.publications:write`），不会被 403 挡在拒绝之前 | 回归：`tests/test_app_shell.py::TestMcpSurface::test_a_rest_only_action_answers_unsupported_over_mcp`、`test_the_refused_tool_keeps_its_scope_for_the_transport`。未注册的 REST-only 工具名由 MCP 适配层返回结构化拒绝，不是 SDK 的 unknown-tool 失败 |
| M8 | pass | 只读 token 对 `cms_documents_create` 的 `tools/call` → **403**，响应体含 `cms.documents:write` | |
| M9 | pass | REST 创建文档后，MCP `cms_documents_get` 返回同一 `document.id` 与同一 `head.id` | |
| M10 | pass | `cms_documents_list` 的 `limit` schema `maximum=100`；`limit=1` → 1 条 | 有界。注意：`cms_documents_get` 仍返回整篇文章，章节级读取见 M2 |

## 4. Web（W1–W17）

Web 面在本切片只有声明，没有路由/模板/会话身份/编辑器，因此全部 blocked。原因按组：

| 编号 | 结果 | 证据 / 原因 |
|---|---|---|
| W1–W10、W13–W14 | blocked | 没有 Web 路由、Jinja 页面、编辑器、版本时间线、建议审阅或副驾驶面板（`CmsApplications.web` 未装配） |
| W11 | blocked | 没有 Web 界面，六种语言与 `dir="rtl"` 无从渲染 |
| W12 | blocked | base path 只在 REST 路由上验证过（`/cms/api/v1/...` 200，裸路径 404）；Web 链接/资产/cookie 不存在 |
| W15 | blocked | 没有公开阅读页的 HTTP 路由；站点投影只是纯函数（Feed/Sitemap 已在 R12 验证） |
| W16 | blocked | `rhosocial.cms.site.analytics` 只提供描述符；没有页面注入点 |
| W17 | blocked | 没有公开阅读页，无论是否启用 JavaScript |

## 5. 跨面一致性（X1–X5）

| 编号 | 结果 | 证据 | 说明 |
|---|---|---|---|
| X1 | pass | REST 创建的文章，MCP `cms_documents_get` 立即可见，文档 id 与 head id 一致 | |
| X2 | blocked | Web 发布页不存在（Web 面未装配）。REST 指针不变量见 R8，公开投影见 R12 | 无法比较“Web 发布版本 = REST 指针 = Feed 条目”三者 |
| X3 | blocked | 没有 Web 编辑器可打开 `edit_url`。MCP `cms_documents_create_draft` 现已返回 `edit_url`（M3），但 Web 面无路由，无法验证“打开同一版本” | |
| X4 | pass | 只读 token：REST `POST /collections` → **403**；MCP `tools/call cms_collections_create` → **403**，含 `cms.collections:write` | 任一面都不能绕过拒绝 |
| X5 | pass | REST 侧 401 / 403 / 404（`document_not_found`）/ 409（`autosave_conflict`）/ 422 均成立；MCP 侧 403、404（工具错误文本含 `document_not_found`）成立；MCP `cms_documents_autosave` 现在接受 `blocks: []`（tool inputSchema 中 `blocks.type="array"`，与 REST 同一 JSON 结构），陈旧 `expected_revision=9` → 工具结果 `is_error=true`，文本含 `autosave_conflict` | 回归：`tests/test_app_shell.py::TestMcpSurface::test_autosave_accepts_blocks_and_reports_the_conflict_over_mcp`。根因是 `$ref` 未被 MCP 参数模型生成器解析；`CmsInput.protocol_schema` 现内联本地 `$ref` |

## 6. 原先失败项与修复复验

以下四项在前一轮记录为 fail，本轮在同一工作区修复并复验，均已通过：

1. **R3**：空 metadata 绕过 collection schema。现在 `metadata: {}`（以及完全省略 metadata）
   对要求 `clause` 的 collection 都返回 422 `metadata_invalid`；`DocumentCreateInput.metadata`
   以 `None` 表示缺省、以 `{}` 表示显式空映射，服务在 collection 适用时无条件校验。
2. **R16**：媒体 MIME 不被嗅探。`MediaSignature` 在 local / s3 写入前校验字节签名
   （PNG、JPEG、GIF、WebP、PDF），声明与内容矛盾时抛 `MediaRejectedError`；未知字节
   回落 `application/octet-stream`。
3. **M7**：MCP 线上调用 REST-only 动作。`cms_documents_publish` 现在返回结构化工具错误
   `{code:"unsupported", action:"document.publish", surface:"mcp"}`，并且该名字保留在
   传输的 scope 表中，不会被 403 提前拦截；`tools/list` 仍不广告它。
4. **X5**：MCP `cms_documents_autosave` 的 `blocks` 参数。`CmsInput.protocol_schema`
   内联本地 `$ref`，参数模型把 `blocks` 生成为数组；`blocks: []` 可到达动作，陈旧
   `expected_revision` 在 MCP 上也表现为 `autosave_conflict`。

## 7. 未覆盖 / 已知限制

- 未使用 PostgreSQL、真实 Keycloak、真实 S3、真实浏览器；这些都是部署验收的外部依赖。
- 媒体、站点、schema 演进等行在包/域层验证，因为本切片的 REST/MCP/Web 面没有对应路由。
- 身份 SQLite 运行结束后解释器曾因 aiosqlite 工作线程滞留而未立即退出；测试结果已完整输出
  （`4 passed in 1.52s`），不影响断言。
- 前一轮为 R3、R16、M7、X5 修改了应用代码与测试（未提交）。定向测试共 154 项通过：
  `test_media.py`、`test_app_shell.py`、`test_document_get.py`、`test_content_rows.py`、
  `test_drafts.py`、`test_publications.py`、`test_collections.py`。
- 本轮为 R5、R10、R11、M2、M3、M4 新增动作与测试（未提交）：新增 REST 动作
  `document.save`、`document.version`、`suggestion.create`，新增 MCP 工具
  `cms_documents_section`、`cms_documents_create_draft`、`cms_suggestions_create`。
  定向测试共 282 项通过（`test_app_shell.py`、`test_document_get.py`、`test_drafts.py`、
  `test_versions.py`、`test_suggestions.py`、`test_editing.py`、`test_documents.py`、
  `test_publications.py`、`test_collections.py`、`test_identity.py`、`test_visibility.py`、
  `test_blocks.py`、`test_content_rows.py`、`test_app_settings.py`）。
