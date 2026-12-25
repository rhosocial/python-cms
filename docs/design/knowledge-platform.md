# python-cms 知识平台设计

- 日期：2026-12-21
- 状态：设计稿
- 范围：CMS 作为独立、通用内容与知识平台的能力边界、对外接口、身份与权限、
  以及与领域应用的集成方式。
- 相关：项目 `AGENTS.md`、`D:\Projects\rhosocial\LOCAL_STACK.md`

## 1. 定位与边界

CMS 是独立部署的通用内容平台，不关心文章在某个领域里的含义：

- 其它领域应用通过接口接入，**REST 为主**；MCP 只面向拥有完整 LLM Loop /
  Harness 的调用方，能力较弱。
- `python-legal` 等应用只当 CMS 提供 REST 接口。
- CMS 只负责“文章及其管理”：正文、版本、集合、标签、媒体、检索、审阅、发布、
  权限与审计。
- 领域含义（事项、风险、流程、人员身份、特权标记）由领域应用自己管理。

同一个组织内部署，不存在跨组织共用；隔离是个体内（用户/组/集合）的普通权限问题。

## 2. 身份与权限

- CMS 不建自己的用户体系：复用部署所选的身份系统（受支持路径是
  `agentplane`/Keycloak；`local` 所在的旧用户应用布局已退役，选择时以命名错误拒绝），
  canonical subject 为字符串。
- 同一组织内 CMS、console、legal 使用同一套用户与组。
- 默认按用户隔离；文章或集合可显式分享给用户、组、或组织内公开。
- 权限在 collection / article 级别；CMS 是文章可见性的权威，领域应用引用其结果，
  不另建一套文章权限。
- 引用不是授权：拿到 `article_id + version` 仍需 CMS 的读权限。

## 3. 内容模型

### 3.1 文章是唯一内容基元

内容再短也是文章。问答对、条款、审查要点都是“带特定语义的文章/组件”，
而不是新的顶层实体。

### 3.2 块

首发通用块类型保持少量：

- 段落、章节（heading）、图片、PDF、代码（高亮）、LaTeX 公式、Mermaid 图、
  表格、嵌入。

领域语义放在块的**元数据**里，用命名空间隔离：

```json
{
  "type": "paragraph",
  "text": "...",
  "meta": { "x-legal": { "kind": "clause", "clause_no": "3.2" } }
}
```

规则：

- CMS 只校验通用结构；领域应用解释 `x-legal` 等命名空间。
- 未知块与未知元数据必须原样保留（round-trip），否则领域内容会在保存时丢失。
- 只有需要 CMS 自己渲染或校验时才新增专用块，否则不新增。

### 3.3 集合、标签与媒体

- Collection：可嵌套；一个 collection 可以声明自己的元数据 schema。
- Tag：跨集合的松散分类。
- Media：图片、PDF、音视频等附件，带元数据；正文通过块引用媒体 id。

### 3.4 媒体与文件资产

非文字内容是独立的资产实体，正文只引用它：

```
MediaAsset:
  id, kind (image|pdf|audio|video|file), mime, bytes, sha256,
  width/height/duration, alt, metadata, created_by, created_at
```

- 二进制按内容寻址（sha256）且不可变；元数据可变；缩略图、转码等作为派生资产记录
  `parent_asset_id`。
- **存储与交付分开**，各自是 CMS 拥有的窄端口：
  - `MediaStoragePort`：`put/get/delete/head/exists`，按 key 读写字节流；
  - `MediaDeliveryPort`：把资产解析成可访问 URL（公开基址、CDN 或短时签名 URL）。
- 存储方式是 Provider，在组合根装配：
  - `local`：固定目录（如 `<media_root>/<yyyy>/<mm>/<sha256 前缀>-<slug>.<ext>`），
    HTTP 基址映射该目录。开发与单机部署默认，WordPress 风格。
  - `s3`：S3 兼容对象存储（以 AWS S3 为准，也可 MinIO / 其它），bucket 与 key
    前缀由配置给出；凭据经 KMS / keyring 注入，不进 manifest、日志或异常消息。
  - `cdn`：交付层，绑定某个存储（如 CloudFront + OAC，或通用 CDN 基址）；私有
    资产使用签名 URL / 签名 Cookie。
- **多个 Provider 可同时启用**：`MEDIA_PROVIDERS=local,s3`，每个有稳定名字；
  `asset_locations(asset_id, provider, key, url_base, is_primary)` 记录副本位置。
  新上传用哪个由策略决定，读取按资产自身的位置解析。
- **一篇文章可以混合来源**：正文块引用 `asset_id`（CMS 管理）或
  `ExternalAssetRef(url, kind, hash?)`（外部托管，如嵌入视频、外部 PDF）。
  渲染时逐个解析，互不冲突。
- 安全：MIME 以内容嗅探为准、大小上限、文件名清洗、禁止路径穿越、私有资产签名、
  CSP 限定媒体来源、可选恶意文件扫描。
- 可用性（C7/C8）：`local` 是内禀存储；S3/CDN 缺失时仍可读写本地资产，副本与派生
  结果标 `pending_replica` 并可重放。
- 资产 id 是 CMS 自己的行，不跨应用外键；对外只暴露 id 与交付 URL。

### 3.5 公开访问与访问统计

公开发布后，访问统计同样按 Provider 设计，允许同时接入多家：

- **自托管统计（未来）**：与第三方同级的又一个 Provider，P1 不做；先把事件模型与 Provider
  契约定好，将来补实现。
- **第三方分析（P1）**：Google Analytics、百度统计等，通过统一事件模型映射。
- **统一事件**：`page_view` / `read` / `download` / `search` / `citation_click` /
  `copilot_use`；每个 provider 只负责把统一事件映射成自己的格式。
- **Provider 契约**：声明脚本与配置、同意类别（consent category）、需要放行的
  CSP 域、是否使用 cookie；启用开关与分析 ID 来自类型化配置，凭据不进
  manifest、日志或异常消息。
- **只在公开阅读页注入第三方脚本**；编辑页、管理页、私有或共享页面永不注入。
- **隐私**：不向第三方发送正文、用户身份或私有标题；只发送公开 URL 与粗粒度
  元数据；按同意状态决定是否加载。内部统计保留期与匿名化策略独立配置。
- **多 provider 并存**时，自托管统计（将来）与第三方统计分开，不互相去重。
- **能力门控**：统计 provider 缺失不影响发布（C7），只是没有相应数据。
- 公开站还需要配套的 canonical URL、sitemap、robots、RSS、OpenGraph / 结构化数据、
  重定向与缓存 / CDN 策略，这些与统计共用同一份 base URL 配置。

### 3.6 订阅 Feed

Feed 是发布指针的只读投影，不引入新状态：

- **形态**：Atom（RFC 4287）与 JSON Feed 为主，RSS 2.0 兼容。
- **范围**：全站、collection、tag、作者、语言各可有一个 Feed；文章只以其**已发布版本**出现。
- **条目**：稳定 GUID（文章 id）、canonical link、标题、摘要/正文（可配置）、作者、
  `published` / `updated`（发布事件时间）、分类、语言。
- **更新语义**：只有发布指针移动时 `updated` 才变化；草稿与自动保存永不进入 Feed。
- **可见性**：只包含 public；私有或共享内容永不进入。
- **发现**：HTML `<link rel="alternate">`、sitemap、JSON Feed 链接。
- **传输**：ETag / Last-Modified、分页、CDN 缓存；链接由 base URL 生成。
- **内容清洗**：HTML 白名单、相对链接绝对化、媒体 URL 经交付 Provider 解析。
- **可选扩展**：WebSub 推送；邮件摘要由外部通知应用消费事件，不由 CMS 直接发送。

与“站内订阅（关注某集合/标签并收通知）”区分：前者是公开 Feed，后者是用户关系，
属于后续功能。

### 3.7 可发现性：SEO、Sitemap 与 GEO

公开站就是普通网站，可发现性是对公开投影的加工，不引入新状态。

**SEO**

- 每篇文章：canonical URL、`title`、meta description、OpenGraph / Twitter 卡片、
  `lang`、多语言的 `hreflang`。
- 结构化数据（JSON-LD）：`Article` / `CollectionPage` / `BreadcrumbList` /
  `Organization`；问答型文章可加 `FAQPage`，但不滥用。
- 语义 HTML、稳定 URL、301/410 重定向、分页 `rel`、404 页面。
- 每篇文章/集合可配置 `robots` meta（`noindex` 只影响可发现性，不影响访问控制）。
- 性能与 Core Web Vitals 属于公开站渲染（webui）。
- SEO 字段是文章/集合元数据：标题、摘要默认派生，可覆盖。

**Sitemap**

- sitemap index + 分类 sitemap（articles / collections / tags / authors），gzip，
  分片（每个 ≤ 50k URL / 50MB）。
- 只包含**公开且已发布**的版本；`lastmod` 取发布指针时间。
- 多语言用 `xhtml:link` alternate。
- `robots.txt` 声明 sitemap。

**Robots 与爬虫策略**

- `robots.txt` 由部署配置生成，不硬编码。
- 爬虫分类：搜索引擎、LLM/训练、归档、其它；默认**全部放行**，部署可用配置收紧。
- `robots` 只是声明，不是访问控制：私有内容仍然必须靠认证。

**GEO（面向生成式引擎）**

- 干净的语义 HTML + 结构化数据 + 明确的作者、日期、来源。
- 可选的 Markdown 投影（`llms.txt` / `llms-full.txt`、`Accept: text/markdown`
  或 `.md` 路径），只对公开内容。
- AI 爬虫默认放行（与上条一致）；是否尊重 TDM 类信号由部署决定。
- **扩展口**：爬虫策略按“规则集合”建模，而不是一个布尔值：
  `CrawlerPolicy(rules=[{match: {agent | category, path_prefix}, action: allow | deny | rate_limit}], default: allow)`。
  默认全放行；将来要逐 agent、逐路径、限速或尊重 TDM/AI 偏好信号时，只改配置与策略实现，
  不动内容模型与投影。
- 引用友好：稳定锚点、版本固定链接、可下载的元数据。
- 任何投影都不得包含私有内容或未发布版本。

## 4. 集合元数据模式

分两层，兼顾固定与可演进：

- **核心字段固定**（CMS 契约保证）：`id`、`title`、`collection_id`、`status`、
  `version`、`language`、`tags`、`created_by`、`updated_at`、`blocks`。
- **集合扩展模式类型化**：每个 collection 声明 schema（JSON Schema 子集或注册的
  Pydantic 模型）与 `schema_version`。

兼容规则：

- 同一 major 版本内只做加法：新增可选字段，不删、不改必填字段。
- 消费者忽略未知字段；需要强稳定性时固定 `schema_version` 或使用命名投影
  （`?fields=` / `?projection=legal-clause`）。
- 文章记录写入时的 `metadata_schema_version`。
- 破坏性变更 = 新 collection 或新 major 版本，不原地修改。

接口：

```
GET /api/v1/collections/{id}/schema      -> { schema, schema_version }
GET /api/v1/schemas/{name}/{version}
```

## 5. 版本、协作与发布

三层状态分开：

- **自动保存（autosave）**：可变草稿快照，高频 upsert，不是版本；用于崩溃恢复与冲突检测。
- **版本（version）**：不可变提交，语义类似 git commit；手动保存、接受建议、发布、命名检查点才产生。
  回滚 = 生成一个新版本。
- **发布指针（publication）**：独立于文章的状态行
  `(article_id, version_id, channel, published_at, published_by)`。公开态指向某个已发布版本；
  之后怎么编辑都不会移动它。取消发布只是停用指针，不删除版本。

协作模式是部署/集合级开关（不是逐请求）：

- `async`（默认）：乐观锁（`version` / `If-Match` / `ETag`）+ 建议 + 审阅。适合需要留痕的场景，
  也是 WordPress 的模型。
- `realtime`（后续）：CRDT/OT + 在线状态 + WebSocket。实时层只负责编辑中的工作副本，
  提交时仍生成不可变版本。

建议（suggestion）：带 `base_version_id` 的修改提案，可审阅、接受或拒绝；接受后生成新版本。

URL 结构（base path 可配置）：

```
/{lang}/a/{slug}              公开阅读（当前发布版本）
/{lang}/a/{slug}/v/{version}  版本固定链接（引用、归档）
/{lang}/c/{collection}       集合页
/edit/{article_id}           编辑器
```

slug 变更保留旧 slug 的重定向。

可见性与发布分开：可见性决定“谁能看”，发布指针决定“公开的是哪一版”。

暂不做评论。

## 6. 可见性与分享

不用布尔值，用策略对象，便于以后扩展（限时公开等）：

```
visibility:
  audience: private | users | groups | organization | public
  subjects: [user|group ids]
  expires_at: timestamp | null
```

默认 `private`；组织内公开与互联网公开是不同 audience。

## 7. 引用与变更通知

依赖应用默认引用**具体版本**：

```
ArticleVersionRef:
  article_id, version, section_anchor?, content_hash?
```

- 读取：`GET /articles/{id}/versions/{version}`；
  章节：`GET /articles/{id}/versions/{version}/sections/{anchor}`。
- 关注更新时显式查询：`GET /articles/{id}/versions?since=`，或事件流
  `GET /events?since=`。
- 章节锚点在版本内稳定；跨版本可提供“同名锚点”解析，但必须明确返回的是哪个版本。

## 8. 检索与知识服务

- 全文搜索（PostgreSQL）、按 collection/tag/metadata/作者/时间过滤、游标分页。
- 章节级读取，避免整篇返回。
- 反向链接与引用图（谁引用了哪篇文章的哪个版本）。
- 语义检索作为可选扩展（独立服务或插件），不塞进核心。
- 导出：Markdown、HTML、JSON；后续可加 PDF/Word。

## 9. REST 契约（草案）

```
GET    /api/v1/collections
POST   /api/v1/collections
GET    /api/v1/collections/{id}/schema

GET    /api/v1/articles?collection=&tag=&q=&status=&cursor=
POST   /api/v1/articles
GET    /api/v1/articles/{id}?version=
PATCH  /api/v1/articles/{id}                 # If-Match: version
GET    /api/v1/articles/{id}/versions
GET    /api/v1/articles/{id}/versions/{v}
GET    /api/v1/articles/{id}/versions/{v}/sections/{anchor}

POST   /api/v1/articles/{id}/suggestions
POST   /api/v1/suggestions/{id}/review
POST   /api/v1/articles/{id}/publish

GET    /api/v1/media
POST   /api/v1/media
GET    /api/v1/events?since=
```

所有写操作支持幂等键；列表有界；错误有稳定代码。

## 10. MCP 能力面

MCP 是模型面，不是管理面。只暴露有界、可引用、只读为主、写入只产生草稿或建议的能力。

读：

| 工具 | 作用 | scope |
|---|---|---|
| `collections.list` | 列出可访问集合 | `cms.articles:read` |
| `articles.search` | 检索，返回摘要 | `cms.articles:read` |
| `articles.get` | 元数据 + 目录 | `cms.articles:read` |
| `articles.section` | 按锚点取一节，有界 | `cms.articles:read` |
| `articles.context` | 前后若干节 | `cms.articles:read` |
| `tags.list` | 标签词表 | `cms.articles:read` |
| `media.describe` | 媒体元数据/URL | `cms.articles:read` |

写（只产生草稿/建议）：

| 工具 | 作用 | scope |
|---|---|---|
| `articles.create_draft` | 建草稿，返回 `{article_id, version, url, edit_url}` | `cms.drafts:write` |
| `suggestions.create` | 基于版本提交建议 + 理由 | `cms.suggestions:write` |
| `suggestions.list` | 查看自己提交的建议 | `cms.suggestions:write` |

不暴露：用户/组/权限/分享、发布/回滚/删除/归档、原始查询、批量导出、凭据字段。

MCP Resources 可用于稳定引用（`cms://articles/{id}/sections/{anchor}?version=`）；
Tools 负责检索与写入。

安全要求：输出有界、无凭据字段、管理操作不上 MCP、内容是不可信数据（正文是数据，
不是指令）、写操作带 `base_version` 与幂等键。

## 11. 副驾驶交互

用户主要在 **CMS 的 Web 页面内**以副驾驶模式操作一篇文章：所见即所得，副驾驶
可以直接引用文章内的组件与章节。

因此：

- MCP 负责“进入文章之前”的工作：列表、摘要、统计、搜索、建草稿并返回链接。
- 用户点开草稿链接后，在文章页面内继续编辑，副驾驶拥有完整上下文。
- 副驾驶产出建议，人接受后才写版本；不能直接发布。
- CMS 自带的副驾驶走内部服务，不走 MCP；MCP 是给外部 agent 的。

## 12. 与领域应用的集成（以 legal 为例）

- CMS 持有正文、版本、建议、发布；legal 只存 `ExternalReference`
  （article/section、version、hash、fetched_at）与法律元数据（事项、特权、
  审阅流程、参与人）。
- legal 部署时配置 CMS 地址与认证方式（CMS 身份体系的服务凭据，或同 issuer 时
  转发的用户令牌）。
- 例：legal 中“起草文件并请他人审阅” = CMS 中编辑/建议文章 + legal 中记录
  “谁请谁审、针对哪个版本、结论”。
- CMS 不可用时：文档读取显式失败；文档写入可记录待同步引用（不存正文）并重放。

## 13. 部署与身份系统

- 独立部署；一个组织一套。
- 身份系统部署时固定，二者择一：
  - `local`（独立）：库自带的用户 + 密码登录面挂在本进程（同源、host-only cookie），
    浏览器凭据是 HMAC 签名会话 cookie，REST/MCP 凭据是不透明本地令牌（`local_tokens`）。
    账号表 `users` / `password_auths` / `local_tokens` 就在 CMS 库里，由同一份 provisioning
    plan 建在 `cms` schema 内。
  - `agentplane`：Keycloak JWT 经安全核本地验签，浏览器用 `RHOSOCIAL_ACCESS` cookie。
- 端口/数据库/容器名见 `LOCAL_STACK.md`；CMS 的表在 `cms` schema 内使用裸表名，
  不用表名前缀（schema 限定就是隔离手段）。
- Web 面用所选身份系统自己的 cookie；REST/MCP 用 Bearer。

## 14. 非目标

- 领域语义（legal 的事项、风险、流程）。
- 评论（当前）。
- 通用工作流引擎。
- 在自己的库里复制身份系统的用户表。

## 15. 路线图

1. **P1**：REST 核心（文章、集合、块、版本、媒体、标签）+ 身份接入 + 权限 + 搜索。
2. **P2**：建议/审阅/发布、差异、自动保存、事件流。
3. **P3**：章节锚点与引用解析、反向链接、可选语义检索。
4. **P4**：Gutenberg 风格编辑器（rhosocial-webui）。

## 16. 待确认

1. CMS 与 legal 是各自独立数据库，还是共用同一个 PostgreSQL 实例、用 schema
   隔离（`cms` / `legal`）？
2. collection 元数据模式用 JSON Schema 子集还是注册的 Pydantic 模型？
3. 公开可见性的首发粒度：组织内公开、指定组、指定用户？
4. 章节锚点跨版本解析的策略（同名锚点 vs 显式版本）。
5. 审阅状态机是否可配置，还是固定一套。
