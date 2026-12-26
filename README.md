# python-cms

RhoSocial 内容管理系统（CMS）：以区块（block）为核心的文档编辑、版本管理、建议审阅、
媒体与受众发布，提供 **Web 控制台 / MCP / REST** 三种接口。

> **状态：立项 / 骨架。** 仓库当前只有项目文档与最小包骨架，没有业务代码。
> 立项书见 `.claude/plan/2026-12-20/cms-project-initiation.md`（按组织约定，`plan/`
> 目录本地私有，不纳入版本库）。

## 基本信息

- 发行名：`rhosocial-cms`
- 导入包：`rhosocial.cms`（`rhosocial` 是 PEP 420 命名空间）
- Python：3.12+
- 技术栈：`rhosocial-agentplane`（Service-MVC-App 框架与四端 Shell）、
  `rhosocial-webui`（设计系统）、`rhosocial-user`（身份 / RBAC）、
  `rhosocial-activerecord` + PostgreSQL（持久化）
- 授权：Apache-2.0（见 `LICENSE`）

## 开发约定

规则见 `AGENTS.md`，工具配置见 `pyproject.toml`。兄弟项目以 git+https 写在
`pyproject.toml` 里（核心库 / PostgreSQL 后端在 `feature/backend-suggestions`），
一次安装即可，不要另接本地路径：

```powershell
# 在项目目录下
pip install -e ".[dev]"
```

## 目录结构

```
python-cms/
├── .claude/            # 规则、命令、技能、开发计划（plan/ 不入库）
├── src/rhosocial/cms/  # 导入包（当前仅 __init__.py 与 py.typed）
├── tests/              # 测试（当前仅一个 smoke test）
├── AGENTS.md           # 项目规则（权威）
├── CLAUDE.md           # 指向 AGENTS.md
├── pyproject.toml
└── README.md
```
