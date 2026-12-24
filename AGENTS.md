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

开发期兄弟项目一律用本地路径安装（`-e ../<项目名>`），不要从包索引拉取已发布版本；
依赖的最终版本在接口冻结后写入 `pyproject.toml`。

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
    应用运行时不发 DDL；测试复用同一批定义，不得出现第二份 schema。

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
