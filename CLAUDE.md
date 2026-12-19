# CLAUDE.md

本项目规则以 `AGENTS.md` 为唯一来源，请先读它。

- 发行名 `rhosocial-cms`，导入包 `rhosocial.cms`，Python 3.12+
- 技术栈：`rhosocial-agentplane`（框架 / 四端 Shell）、`rhosocial-webui`（设计系统）、
  `rhosocial-user`（身份 / RBAC）、`rhosocial-activerecord` + PostgreSQL
- 接口：Web 控制台 + MCP + REST（CLI 后续）
- 本地测试只碰当前改动，单次 ≤ 180 秒；全量交给远程 CI
- 开发计划在 `.claude/plan/`（本地私有，不纳入版本库）
