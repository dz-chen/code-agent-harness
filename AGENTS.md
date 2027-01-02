# code-agent-harness

> 给 AI 辅助开发的项目地图与硬约束.这是"地图"不是"手册":只放定位,结构,约束与索引,细节见 `docs/` 下链接的文档.

## 1. 项目定位
一个**可评估,可回放的 Coding Agent Harness**,用 SWE-bench-like 本地仓库任务验证.
- 核心原则:**核心 loop 不用框架,从零写原生 tool use**.框架只作消融对照组;
- 交付重心是 harness 运行时与评测基础设施(EventLog / replay / fork,checkpoint,沙箱,上下文工程,trace,8 组消融,30–50 任务评测集),而非"再造一个更强的 coding agent".
- 语言:Python 3.12 为主;
- 作品化目标:陌生人 30 分钟能一条命令跑起来.

## 2. 目录结构
```
code-agent-harness/
├── AGENTS.md                 # 本文件：单一真源
├── CLAUDE.md                 # @AGENTS.md（Claude Code 兼容入口）
├── .agents/
│   ├── skills/               # 可复用 AI 技能（agentskills.io 格式）
│   └── guides/               # 分领域细则，由本文件按需引用
├── pyproject.toml            # uv + ruff + mypy + pytest
├── .python-version           # 3.12
├── .github/workflows/ci.yml  # CI
├── harness/                  # agent 运行时本身（被测对象侧）
│   ├── __init__.py           # 仅 re-export protocol.py 的公共契约
│   ├── protocol.py           # 核心 Protocol / 公共类型契约 (无实现)
│   ├── loop/                 # L0 主循环（<300 行，无框架）
│   ├── eventlog/             # 事件模型 + EventLog + replay/fork
│   ├── checkpoint/           # 状态快照与续跑
│   ├── tools/                # 工具层
│   ├── sandbox/              # 执行器抽象, L0 不提供隔离
│   ├── context/              # 上下文工程（截断 / 压缩）
│   ├── tracing/              # 全量 trace
│   ├── llm/                  # 模型路由与调用
│   ├── eval/                 # 被测对象侧评测接口（trajectory 导出、评测契约）
│   └── cli/                  # 命令行入口
├── tests/                    # 单元测试
├── evals/                    # 评测方（驱动与判分）
│   ├── tasks/                # 任务集: <instance-id>/ + index.json 统一任务索引
│   ├── ablation/             # 8 组消融结果
│   ├── verifier.py           # 自动验证器
│   ├── runner.py             # 批量执行器
│   ├── budget.py             # 成本与预算熔断
│   ├── metrics.py            # 指标统计
│   └── baseline.json         # 基线跑分快照 (回归检测), 非任务分类清单
└── docs/
    ├── design/               # 设计方案,架构决策
    │   ├── design.md         # 架构与契约唯一真源
    │   └── testing.md        # 测试细则
    └── eval/                 # 评测设计
        ├── task-selection.md # 任务筛选规则与候选仓库清单
        ├── sampling-report.md # 可行性抽样报告
        └── env-verification.md # 任务验证环境实测报告
```

## 3. 硬约束
### 编码硬约束
1. 代码风格硬约束:  
    - 写简洁,短,最小的代码,每个函数代码(不含注释)应该在50行以内,最大不能超过100行.
    - 全面使用类型标注; 内置泛型用 list / dict,不用 List / Dict.
    - 尽量捕获具体异常 `except ValueError`；避免 `except:`.
    - **命名清晰、统一，不缩写猜谜**:函数、变量 => `snake_case`; 类 => `PascalCase`; 常量:`UPPER_SNAKE_CASE`; 私有成员用单下划线 `_var`; 避免无意义名字 `a, b, tmp`.
    - **使用类型注解**;
    - 单个代码文件正常情况不应超过500行,最大不能超过1000行.

2. 注释硬约束:
    - 代码注释保持最少,只在逻辑复杂处说明;
    - 使用中文注释,但中文注释中的标点需使用英文半角标点.
    - 重点在于说明文字聚焦意图而非实现细节,只有在人工理解起来很绕脑时才说明实现细节.
    - 每个类 和 类成员变量 必须有 docstring 简短注释; 每个函数尽量有 docstring 简短注释,超过30行的函数必须有,重要的函数必须有;
    - 文件中代码行数超过300且比较零散时,要有分类分隔注释,保持可读性.

3. [重要]项目实现逻辑上的一些硬约束:  
    - 核心 loop 用原生 tool use 从零实现,**不引入 LangGraph / 框架**;
    - 事件与工具结果走统一契约,禁止各模块自定义 message 格式; 
    - 所有事件可序列化为 JSONL,保证可回放,可 fork,可 checkpoint 续跑;
    - 使用 `pathlib` 而非 `os.path`;
    - 工具选型固定:CLI 用 typer,配置用 dataclass,模板用 jinja.

### 其他输出内容约束
在生成中文内容时, 所有符号都必须使用英文格式(半角), 不得使用中文全角标点.
适用于: 回复中的说明文字, Markdown 文档, 报告, 注释性文字等一切中文书面内容.
例外: 代码块, 命令, 路径, 引用原文中的标点保持原样, 不做替换.

## 4. 常用命令
> 以下在实际配置文件落地后校准,当前为约定占位.

```bash
uv sync                 # 安装依赖
uv run pytest           # 跑单元测试
uv run ruff check .     # lint
uv run mypy harness     # 类型检查
```

## 5. 文档与决策索引
- 架构与方案: `docs/design/`, 其中`docs/design/design.md`是最新的文档, `docs/design/archived/*`是design.md已归档的历史版本
- 评测设计:`docs/eval/`,其中`docs/eval/task-selection.md`定义任务筛选规则与候选仓库清单,`docs/eval/sampling-report.md`与`docs/eval/env-verification.md`分别为步骤 1 / 步骤 3 的实测记录
- 分领域细则:`.agents/guides/`,可复用技能:`.agents/skills/`

