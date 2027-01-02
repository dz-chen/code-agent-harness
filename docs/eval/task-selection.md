# 评测任务筛选规则与候选仓库清单

> 定位: 定义"怎么挑任务"与"从哪挑", 只覆盖筛选标准与任务数据规格, 不含评测流水线代码 (runner / verifier / 消融).
> 与 `docs/design/design.md` 1.2 的关系: design.md 中"当前明确不做"的是评测流水线**代码**; 本文定义**任务筛选规则与最小数据规格**, 二者不冲突. 评测协议属全局契约, 变更须先改 design.md 再改实现.

---

## 1. 目标与演进原则

攒出一批**可自动验证,可容器化,可复现**的评测任务, 为后续 `evals/runner.py` + `verifier.py` 提供输入. 每个任务采用 SWE-bench 风格的三元组:

- **任务输入**: issue 描述 (自然语言) + 仓库 base commit.
- **期望产物**: 补丁 (或对当前工具集而言, bash 操作序列 + 最终答案).
- **验证方式**: 在验证环境执行确定命令, 检查 `FAIL_TO_PASS` 由失败变通过, `PASS_TO_PASS` 保持通过.

评测分协议层与任务层: **评测协议 (目录结构, manifest 字段, verifier 输出, 指标口径) 先定稳, 任务集随能力分期扩展**. 不"先写完备评测再让项目追" (当前跑不通, 且失败信号无法区分 harness 缺陷与能力不足), 也不"每期重做评测" (数据无法跨期对照). `tests/` 下的契约测试与 fixture 永远是第一道门槛, 与每次代码改动同步; 本文的任务集是面向"解题能力"的第二层, 用于横向对比与回归检测.

当前运行时能力边界: 单 bash + submit, 无容器沙箱 (只在受信任机器本地 workspace 执行), 无 repo-map, 无上下文压缩. 因此首批任务只收录 `requires_capabilities=[]` 的轻量任务, 重型任务随能力解锁. 安全边界: 首批任务数据仅限**可信来源**, 且仅在可信/隔离测试环境执行; 不对不可信仓库内容或任务补丁开放执行. H3 的"离线"是可用性要求, 不等于安全隔离 (与 design.md ADR-002 一致).

## 2. 筛选规则

### 2.1 硬门槛 (必须全部满足)

| # | 规则 | 理由 |
| --- | --- | --- |
| H1 | 任务自带可自动运行的验证命令 (如 `pytest <file>::<test>`), 不依赖人工判断 | 保证 verifier 可自动化 |
| H2 | 有明确的 base commit 与金标准补丁 (gold patch) | 保证可复现与可对照 |
| H3 | 验证运行期无需外网 (依赖已随仓库/镜像就位); 依赖安装期可联网或预置镜像 | 评测运行期离线可控, 边界明确 |
| H4 | 单任务验证耗时 < 2 分钟 | 批量任务 + 多轮迭代不宜过慢 |
| H5 | 金标准补丁: 修改文件数 <= 1, 改动行数 < 50 (增删行合计) | 贴合当前单 bash 能力; 沙箱与上下文就绪后按分期放宽 |
| H6 | 无非确定性/flaky 测试 (时间, 随机, 并发, 网络相关) | 控制变量评测要求结果稳定 |

### 2.2 优先级打分 (同门槛内排序, 满分 10)

| 维度 | 权重 | 说明 |
| --- | --- | --- |
| 复现成本低 | 3 | 依赖少, 无需编译, 测试命令简单 |
| 信号清晰 | 3 | `FAIL_TO_PASS` 精准, 失败原因明确, 不靠宽泛断言 |
| 任务自包含 | 2 | issue 描述足够独立理解, 不需仓库外背景 |
| 与当前能力匹配 | 2 | 单文件, 少量 bash 命令可达, 适合早期 demo |

### 2.3 排除项

- 需要 GUI / 浏览器 / 数据库外部服务的任务.
- 依赖特定 OS, 内核特性或需 root 权限的任务.
- issue 描述模糊, 或在社区有争议/反复 reopen 的任务.
- 同一仓库高度相似的任务 (避免评测分布被单一模式主导); **初始接入每仓库 ≤2 个, 后续分期放宽**.

## 3. 候选仓库清单

来源: `princeton-nlp/SWE-bench` Verified 子集的全部 12 个来源仓库 (实测 500 条). "H5<50 通过"为按第 2 节 H5 门槛 (单文件, 改动 <50 行) 精确核查的结果, 作为适合度主要依据; "前置能力"列决定该仓库任务在哪一分期解锁.

| 仓库 | Verified 实例 | H5<50 通过 | 前置能力 | 适合度 | 备注 |
| --- | --- | --- | --- | --- | --- |
| **requests** | 8 | 8 (100%) | 无 | 高 | 体量小, 单文件问题多, 依赖简单; 已取 1 条 |
| **flask** | 1 | 1 (100%) | 无 | 高 | 仅 1 条; 已取 1 条 |
| **scikit-learn** | 32 | 30 (93%) | 无 | 中 | 科学计算依赖较重, 需预置环境 |
| **matplotlib** | 34 | 30 (88%) | 无 | 中 | 科学计算依赖较重, 需预置环境 |
| **django** | 231 | 198 (85%) | 容器沙箱 | 低 | 最重, 依赖数据库, 沙箱就绪后解锁 |
| **sympy** | 75 | 63 (84%) | 无 | 中 | 数学函数类信号清晰; 已取 2 条 |
| **pytest** | 19 | 16 (84%) | 无 | 中 | 与评测工具同名易混淆; 已取 2 条 |
| **astropy** | 22 | 18 (81%) | 无 | 中 | 科学计算依赖较重, 需预置环境 |
| **sphinx** | 44 | 35 (79%) | 无 | 中 | 注意 `.gitattributes` 编码问题; 已取 2 条 |
| **xarray** | 22 | 17 (77%) | 无 | 中 | 科学计算依赖较重, 需预置环境; 已取 1 条 |
| **seaborn** | 2 | 1 (50%) | 无 | 低 | 样本极少, 统计意义弱 |
| **pylint** | 10 | 4 (40%) | 无 | 低 | 多数补丁超出 H5 行数门槛 |
| **合计** | 500 | 421 | - | - | - |

**取数状态与建议顺序**: 已从 Verified 子集完成抽样, 并经 H3/H4/H6 实测与同 revision 补抽, 最终落盘 9 个任务: `requests` 1 (`psf__requests-1142`), `flask` 1, `pytest` 2, `sphinx` 2, `sympy` 2, `xarray` 1 (`pydata__xarray-7233`), 均为 `requires_capabilities=[]` 且实测通过 (见 `docs/eval/sampling-report.md` 与 `docs/eval/env-verification.md`). `requests` 池 8 条实例中仅 1 条满足全部门槛 (其余依赖外部 `httpbin.org`, TARPIT 超时语义或源标识截断), 因此第 9 条由 H5 通过率较高且纯 Python 依赖的 `xarray` 补位. 后续扩充优先考虑 H5 通过率较高的 `scikit-learn` / `matplotlib` / `astropy` / `xarray` (需先备好科学计算依赖环境); `django` 标 `requires_capabilities=["sandbox"]` 待沙箱就绪; `seaborn` / `pylint` 因样本少或 H5 通过率低暂不优先.

**取数来源**: 本文当前清单基于 `princeton-nlp/SWE-bench` Verified 子集 500 条实例 (数据文件与抽样日期见 `docs/eval/sampling-report.md`); 新增任务按锁定的数据集 revision 和来源实例筛选并记录, 不依赖浮动的默认分支. 原始筛选可按 `repo` 字段过滤后套用第 2 节规则; `load_dataset('princeton-nlp/SWE-bench', split='test')` 仅作加载示例, 不单独构成可复现版本标识.

## 4. 任务数据规格 (最小协议)

每个任务在 `evals/tasks/<task-id>/` 下自包含. 其 `manifest.json` 是与 `tests/fixtures/*/manifest.json` **相互独立的 schema** (前者为 eval 任务规格, 后者为契约测试夹具, 详见 `docs/design/testing.md`): 两者的 `schema_version` 同为 1 但不共享字段, 且各 schema 的 version 独立演进.

首批任务目录结构如下; 后续若 verifier 规范引入脚本载体, 再增补可选文件, 不属于当前最小协议:

```
evals/tasks/
└── <instance-id>/
    ├── task.txt          # issue 描述 (任务输入, 复用 fixture 的 UTF-8 与首行处理约定; 来自 source.json 的 problem_statement)
    ├── manifest.json     # 元数据 + 能力门控标签 (见下, 含 verify_command)
    └── source.json       # 原始数据 13 字段原封不动 (溯源副本, 含 patch/test_patch/version 等; 不喂给 agent)
```

**溯源副本 `source.json`**: 原样保存数据集 instance 的全部 13 字段 (`repo`, `instance_id`, `base_commit`, `patch`, `test_patch`, `problem_statement`, `hints_text`, `created_at`, `version`, `FAIL_TO_PASS`, `PASS_TO_PASS`, `environment_setup_commit`, `difficulty`), 作为不可变溯源与环境信息 (如 `version` / `environment_setup_commit` 供 verifier 复现环境) 及金标准补丁 (`patch`, 供 verifier 对照) 的唯一来源; 与 `manifest.json` 的加工字段分离. `task.txt` 与 `manifest.json` 均由它派生, 不单独落 `gold.patch` 文件以避免重复存储.

**可见性硬约束 (防泄漏)**: `source.json` 含 `patch` / `test_patch` / `hints_text` 等敏感字段, 属评测/verifier 侧专用, **永不进入 agent workspace 与模型上下文**; runner 须以文件白名单向 agent 暴露资源 (仅 `task.txt` 与工作区代码), 而非暴露整个任务目录. 本地执行时任务目录与 agent workspace 必须分离, verifier 从受控评测侧读取 `source.json`; 不得仅依赖"文件不在上下文"来防止 agent 通过 bash 读取.

**验证载体**: 首批**统一只用 `manifest.json` 的 `verify_command`** 作为验证入口, 不另设 `verify.sh` 脚本载体. `verify_command` 是针对指定测试集的命令模板, verifier 分别传入 `fail_to_pass` 与 `pass_to_pass` 测试标识执行基线和修复后检查; 不应把大规模 `pass_to_pass` 列表整体拼成单条命令. 测试标识到命令参数的转义/映射规则由 verifier 规范定义. 命令只能在可信/隔离执行环境运行, 首批任务若无此环境则不得启动 agent 评测.

`manifest.json` **当前定稿的最小字段**, 只收 runner 过滤与执行必需项, 避免脱离实现空转设计:

| 字段 | 含义 |
| --- | --- |
| `schema_version` | 任务规格版本, 当前 1, 与其他 schema 独立演进 |
| `task_id` / `instance_id` | 任务唯一 id 与 SWE-bench 来源 id; 当前首批两者相同, 均等于任务目录名 |
| `repo` / `base_commit` | 来源仓库与基线提交 |
| `requires_capabilities` | 前置能力标签列表, 如 `[]`, `["sandbox"]`; runner 据此过滤当前可跑子集 |
| `verify_command` / `timeout_sec` | 自动验证命令与超时 |
| `fail_to_pass` / `pass_to_pass` | 字符串数组, 元素为测试标识符; 首批原样取自 SWE-bench 源实例, 不得缺失 (判定依据, 属任务数据); 匹配与执行规则待 `docs/eval/verifier-spec.md` 定稿 |

**判定依据与协议归属**: `fail_to_pass` / `pass_to_pass` 在 manifest 中原样保存源实例的字符串数组; verifier 规范负责把测试标识符映射为可执行测试并定义失败处理. 判定须在 agent 修改前后分别执行相关测试: `fail_to_pass` 应从失败变为通过, `pass_to_pass` 应前后均通过; 不能只凭一次执行或总退出码判定. 若基线状态与名单预期不符, 应将任务标为环境/数据无效, 不计作 agent 失败. 具体匹配, 执行与原因码 (并与 `harness` 终止码体系对齐) 属**跨模块契约**, 后续写入 `docs/design/design.md` 或 `docs/eval/verifier-spec.md`; 指标与预算契约 (成功率,步数,token,`evals/budget.py` / `metrics.py` / `baseline.json`) 另见 (待写) `docs/eval/metrics.md`. 本文只固定任务数据和判定原则, 实现细节按契约变更流程补充.

首批每个任务目录已备齐 `task.txt` + `manifest.json` (含 `verify_command` 与测试名单) + `source.json` (含 `patch` 等原始字段, 供 verifier 对照与复现环境). **任务粒度**采用真实 SWE-bench Verified 实例; 最终 9 个任务均已完成 H3/H4/H6 与环境/数据有效性实测并通过, 逐任务结果见 `docs/eval/env-verification.md`.

## 5. 分期扩展与任务库维护

协议不变, 任务集按能力逐关解锁:

| 分期 | 解锁能力 | 新增任务 |
| --- | --- | --- |
| 当前 | 单 bash + submit, 本地 workspace | `requires_capabilities=[]`: requests/flask 等单文件轻量任务 |
| 容器沙箱就绪 | 隔离执行, 多文件改动 | `["sandbox"]`: django, 多文件与需隔离任务, 放宽 H5 与每仓库上限 |
| 上下文/压缩就绪 | 长上下文 | `["sandbox","long_context"]` 长上下文任务 |
| 每加一个可开关组件 | 对照实验 | 为该组件配一组消融对照, 而非一次铺开全部对照组 |

**持久基线子集 vs 扩展集**: `requires_capabilities=[]` 仅表示能力门槛满足, 不自动代表任务已验收. 当前 9 个落盘任务均已通过全部硬门槛实测与数据有效性检查, 已纳入**持久基线子集** (`subset=baseline`, `status=verified`), 之后每个版本都在同一批基线上跑, 使跨期解决率可比. 后续解锁任务归入**扩展集**, 单独报告, 不与基线混算. 这样按能力解锁才不会破坏可对照性.

**维护原则**: 稳定任务只增不改; 若出现 flaky, 环境漂移, base commit 失效等问题, 走**修订或剔除流程并留版本记录** (注明原因与影响的分期), 不把已知坏任务永久留在基线里污染指标. 实测未通过的候选从 `evals/tasks/` 与索引移除, 并在 `docs/eval/env-verification.md` 留淘汰记录.

**统一任务索引 `evals/tasks/index.json`**: 所有任务目录平铺于 `evals/tasks/<instance-id>/`, 路径不随分组变动; 类别与状态由单一索引文件统一登记, 不为每类单建 json. 每个条目含 `task_id`,`subset` (`candidate` / `baseline` / `extension`),`requires_capabilities`,`status` (`pending_verification` / `verified`; 实测未通过的候选直接移除并在验证报告留淘汰记录, 不进入索引),`repo`,`difficulty`,`instance_id`,`dataset_revision`. 新增 sandbox 或其他类别时, 只追加任务目录并在索引中新增条目 (填对应 `requires_capabilities`), 由 runner 按 `subset` 与 `requires_capabilities` 过滤跑哪一批; 基线清单即从索引筛 `subset=baseline` 得到. `evals/baseline.json` 另作基线跑分快照 (回归检测), 与任务分类无关.

## 6. 执行步骤

1. **可行性抽样 (已完成)**: 抽样范围,门槛统计与 H5 放宽对照见 `docs/eval/sampling-report.md`. 本步骤只确认候选池与数据可用性, H3/H4/H6 由步骤 3 实测确认.
2. **候选落盘与补抽 (已完成)**: 按每仓库初始 ≤2 的规则建立初始 9 个候选任务目录, 保存 `task.txt`,`manifest.json` 与原始 `source.json`; 经步骤 3 实测淘汰后按同 revision 补抽并替换, 最终 9 个任务登记在 `evals/tasks/index.json` (`subset=baseline`, `status=verified`); 淘汰记录见 `docs/eval/env-verification.md`; `django` 等后续任务标记所需能力.
3. **验证环境确认 (已完成)**: 数据集 revision 已随任务落盘锁定 (`evals/tasks/index.json` 的 `dataset_revision`); 候选已在本地 Python 3.9 环境与 `--network none` 离线容器实测 H3/H4/H6: 首轮淘汰 4 个, 补抽淘汰 1 个, 第 9 条由 `pydata__xarray-7233` 补位, 最终 9/9 通过 (淘汰名单与原因见 `docs/eval/env-verification.md` 第 4 节), 逐任务结果见 `docs/eval/env-verification.md`. 未满足安全前提或门槛的候选不得执行或纳入正式基线.
4. **形成正式任务清单 (已完成)**: 最终 9 条任务已在 `evals/tasks/index.json` 登记 id, 仓库, 难度, 前置能力, 来源 instance_id 与数据 revision; 验证命令在各自 `manifest.json` 的 `verify_command`; 各硬门槛实测状态见 `docs/eval/env-verification.md`; 9 条全部标为持久基线 (`subset=baseline`, `status=verified`).
