# python-cms 项目规则

RhoSocial 内容管理系统（CMS）：以区块为核心的文档编辑、版本管理、建议审阅、媒体与受众
发布。提供 **Web 控制台 / MCP / REST** 三种接口（CLI 保留为后续第四端）。身份与登录来自
Keycloak（经 `rhosocial-agentplane` 安全核在本地验证），**不建本地用户表**。

## 技术栈

- Python 3.12+
- `rhosocial-agentplane` — Service-MVC-App 框架与四端 Shell（MCP / REST / Web / CLI）
- `rhosocial-webui`（`rhosocial.webui`）— 共享设计系统（tokens / 组件 / Jinja 宏）
- `rhosocial-user`（`rhosocial.user`）— 身份与 RBAC 库；`user_app` 是身份应用形态
- `rhosocial-activerecord` + `rhosocial-activerecord-postgres` — ORM 与 PostgreSQL 后端
  （经 agentplane 接入）
- Keycloak — 唯一 OAuth 2.1 / OIDC 发行者（部署依赖，不是 Python 依赖）
- MCP SDK v2（`MCPServer`）、FastAPI、Pydantic v2（经 agentplane 的 extras）

开发期兄弟项目一律以 **git+https 直接引用**写入 `pyproject.toml`（核心库与 PostgreSQL
后端在 `feature/backend-suggestions`、两者同步移动；`rhosocial-agentplane` 与
`rhosocial-webui` 在 `main`；私有 `rhosocial-user` 由 CI 用 git url-rewrite 取用），
不要写本地路径，也不要从包索引拉取已发布版本：CI、镜像与开发机必须解析同一分支。

## 架构

```
浏览器 / MCP 客户端 / REST 客户端
        ↓
adapters  web (Jinja) | rest (FastAPI) | mcp (MCPServer)   ← 哑翻译层
        ↓
controllers  Actions + Features（按领域分组，ActionSpec 是唯一声明来源）
        ↓
services（建议引擎 / diff / 媒体存储 / 发布）      models（模式层 M，ActiveRecord）
        ↓
PostgreSQL（cms schema） + 媒体对象存储
```

- `V` 是协议无关的返回信封；适配层只做协议 ↔ V、凭证提取与错误码映射。
- 组合根（Container）持有连接池、Keycloak/JWKS、媒体存储与建议引擎的装配。
- 分层只允许向下调用；models 不知道协议，adapters 不知道持久化。

## 硬规则

1. **身份永远是令牌的属性，不是参数。** 任何 Action / MCP tool / REST 字段都不得出现
   `user_id` / `tenant_id`；身份由安全核从 Bearer 令牌解析后放进 `ActionContext`。
2. **版本不可变。** `document_versions` 只 INSERT，不 UPDATE、不 DELETE。任何内容变更
   （包括回滚）都是新版本；`documents.head_version_id` 指向当前头。
3. **接受建议 = 新版本。** 建议的接受/拒绝只是状态变更；接受必须在同一事务内基于
   `base_version_id` 生成新版本、推进 head，并校验 `documents.revision`。建议一旦决断
   不再改写。
4. **过期建议不得静默应用。** `base_version_id` 不等于当前 head 的建议标记为 `stale`，
   必须拒绝或显式 rebase。
5. **区块内容是敌意输入。** markdown / LaTeX / Mermaid / code / 表格等按白名单渲染，
   禁止未净化 HTML 与内联脚本；CSP、媒体 MIME 嗅探是默认配置。
6. **媒体按 id 引用，永不按路径。** 区块里存 `media_id`，适配层解析为 URL；被引用的
   媒体只软删除；存储键由服务生成，不信任上传的文件名。
7. **不跨域 JOIN。** 不建指向 `user_app` / `agentplane-console` 表的外键，也不读它们的
   表。`created_by` 存令牌 `sub`（不透明字符串），显示名经目录快照投影或对方接口获得。
8. **受众不是权限。** 受众（audience）决定内容"给谁看"，RBAC scope 决定用户"能做
   什么"；两者不得互相替代，也不得把受众校验写成授权。
9. **留在 `cms` schema。** CMS 自有表在 `cms` schema 内用本名；与其他应用共库时靠
   `schema.table` 隔离，禁止无前缀表名落在公共 schema。
10. **适配层是哑翻译层。** 不写流程、不 import 持久化模块；流程只写在 Controller /
    Service / Action 里，且只写一份。
11. **多端共用同一 Action。** 同一 `ActionSpec` 生成 REST 路由、MCP tool 与 Web 入口；
    禁止为某个协议复制业务断言。
12. **同步/异步成对且互不引入。** `X` / `AsyncX` 公开方法同名；首发异步轨
    （FastAPI + MCP），CLI 后续接入同步轨，不得用 `asyncio.run` 等桥接。
13. **类型化 I/O。** 入参、出参落在 Pydantic 模型 / V 信封上，字段校验只写在模型里，
    Action 不写校验。
14. **本地测试只碰当前改动，单次 ≤ 180 秒。** 全量测试交给远程 CI。
15. **建表走命名查询，运行时不自建表。** schema 的唯一来源是 `schema/queries/` 的命名查询
    （普通函数接收 PostgreSQL 方言、返回该后端的类型化 DDL 语句），顺序见 `schema/plan.py`；
    执行方是部署步骤 / CI：
    `python -m rhosocial.activerecord.backend.impl.postgres named-expression <module.path> [--dry-run|--describe|--list|--param …]`。
    整库重建（先按倒序 drop、再按正序 create，单事务）用 `scripts/rebuild_schema.py`
    （默认只打印计划，`--confirm` 才执行；重建即丢弃内容，不做迁移与回灌）。
    应用运行时不发 DDL；测试复用同一批定义，不得出现第二份 schema。

## 依赖与身份方向

```
rhosocial.user（身份库；可选依赖）──► python-agentplane（框架）──► 本项目
```

- **兄弟项目以 git+https 直接引用**（见"技术栈"），不提交锁文件、不在
  `[tool.uv.sources]` 写兄弟项目路径（worktree 下会失效）。
- **不 import 别人的应用，也不在请求路径回源**：本项目不 import
  `rhosocial.agentplane_console`；令牌与会话全部本地判定（JWKS 本地验签 /
  `local_tokens` 摘要查本库），不向 console 或发行者发请求。
- **身份两套互斥**（`local` / `agentplane`）：选择只发生在组合根
  （`container.py`）；控制器与页面不得出现 `if mode == ...`，也不得猜证据来源。
  授权留在本项目（scope 表 + 归属判定）；角色与组只经目录投影表达，不经请求路径 RPC。
- **`rhosocial.user` 当前是硬依赖**：`adapters/identity/local.py` 在模块层 import
  会话 / 令牌 / 登录面的类，所以它写在 `dependencies` 里，而不是 agentplane 的
  `local-identity` 可选 extra。这是已知的收敛点：身份 Provider 收割进框架后，把
  调用改成框架注入的实现（至少改为动态 import），再删掉本项目的直接声明。
  在此之前不要假设 `agentplane` 模式的环境里没有它。

## 权限申告（强制）

本项目定义了 scope，因此必须同时提供两份申告，且同源：

1. **机器可读**：Web 面发布 `GET /.well-known/agent-app.json`（框架的
   `AppManifest`），`permissions` 由 `ActionSpec.scopes` 词表生成，标签取自已声明的
   catalogue 文案。
2. **人类可读**：管理页 `/admin/permissions`（`adapters/web/permissions.py` +
   `templates/permissions.html`）：本应用是谁与目的、公开基址；每条 scope 的作用、
   建议持有人（匿名 / 用户 / 操作员 / Agent）、风险、生效的 REST 路由 / MCP 工具 /
   Web 页面；本部署依赖的关联系统（身份发行者、登录入口，来自身份块，空则不显示）。
3. **同源**：`PermissionsCatalogue.DECLARATIONS` 是唯一的申告表，生效位置由同一批
   `ActionSpec` 推导，不得手写第二份。`tests/test_permissions_declaration.py` 断言
   "每条 scope 有申告、每条申告都有落点、无孤儿"，按静态渲染验证六种联合国工作语言
   与阿拉伯语 `dir="rtl"`；本仓库另附的 `de` / `ja` / `pt` / `ko` 目录同样要在页面上
   成立（i18n 守护要求每个已交付目录完整）。
4. **边界与访问规则**：页面不显示机密、不查库、不枚举部署中的其它应用（应用注册表归部署，
   应用不得替部署宣布别家存在）。**生效访问规则**：任何已登录用户会话均可查看（匿名 → 303
   登录重定向）；本应用未定义管理员/操作员专属 scope，因此不为该页面新增
   `*.permissions:read` 或任何"管理员"权限。页面以一行文字明示该规则。
5. **部署一致**：身份提供商（Keycloak realm）的 client scope 目录由各应用 manifest
   生成，不在 realm 或部署脚本里手写第二份。

## 任务交接（HITL）

组织规范里的 **User Task** 是"Agent 请求一件事，人用自己的会话在应用自己的源上
执行"，它不授予权限；**授权链接 / 一次性能力链接只用于跨人代办，本家族不实现**。

- 本项目**没有"只能由人执行"的动作**：MCP / REST 能做的写与 Web 控制台走同一批
  service，需要人做的事（上传文件、填表单）本来就在人的同一次编辑里完成，不需要
  Agent 先签一条任务。因此**不建任务表、不建任务页、不建 `task_*` 工具**。
  出现 `delegated` 一类工具 / 路由 / 表 / 配置即为偏离。
- 若将来确有需要人输入机密或确认的动作用，按组织规范实现为 User Task：一个动作 +
  只读目标 + Agent 事由（界面标注"由助手提供，未经核实"）+ 期限 + 主体，完成是读行
  （`completed(executed|observed)` / `declined` / `expired`），并走与 CRUD 页相同的
  Action 与 scope 表；不得复活委托链接。

## 领域决策（草案，待 M1 冻结）

- 区块以有序 JSONB 快照存于版本行（先），后续按需增加规范化投影表用于检索。
- 文档按语言变体分行（每个 locale 一个 document），用 `translation_group` 关联。
- `version` 是编辑版本号，`revision` 是乐观锁计数；两者语义见立项书。
- 发布是"把某个不可变版本绑定到受众与渠道"，不复制内容。
- 不存储 HTML：HTML 只是渲染产物。

## 规则目录

- `.claude/rules/` — 细化规则（待建）
- `.claude/commands/` — 快捷命令
- `.claude/skills/` — 技能文档
- `.claude/plan/` — 开发计划（本地私有，不纳入版本库；`plan/` 与 `plans/` 都被忽略）
