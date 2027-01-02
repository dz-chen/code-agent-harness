# 评测任务可行性抽样报告

> 对应 `docs/eval/task-selection.md` 第 6 节步骤 1 (可行性抽样), 结论用于决定首批任务来源与门槛是否调整.
> 数据来源: `princeton-nlp/SWE-bench` Verified 子集 (500 条, `data/test-00000-of-00001.parquet`), 抽样日期 2026-12-31; 补抽与环境实测日期 2027-01-01 至 2027-01-02 (全过程见 `docs/eval/env-verification.md`).

---

## 1. 抽样范围与口径

- **全量**: Verified 共 500 条, 覆盖 12 个仓库; 目标 6 仓库命中 378 条.
- **非沙箱 5 仓库** (`requests` / `flask` / `pytest` / `sympy` / `sphinx`): 147 条, 是首批候选来源池; 其中 123 条通过 H5, 再按每仓库上限选出 9 个落盘候选.
- **`django`**: 231 条, 在当前筛选方案中标 `requires_capabilities=["sandbox"]`, 不纳入首批候选.
- **核查口径**: H1/H2/H5 由元数据 (`FAIL_TO_PASS`, `base_commit`, `patch`) 判定; H3 (运行期离线), H4 (<2min), H6 (非 flaky) 需在目标环境实测. `difficulty` 仅是人工修复耗时标签, 不是测试执行耗时的有效代理, 因而不能用于判定 H4; 本报告不跑完整测试套件, H3/H4/H6 在抽样阶段不判定, 实测结果见 `docs/eval/env-verification.md` 第 3 节.
- **抽样范围与候选清单的关系**: 本次抽样聚焦首批来源的 6 个仓库 (用于回答首批任务来源与门槛决策); `task-selection.md` §3 的候选仓库清单已扩至 Verified 全 12 仓, 新增 6 仓 (matplotlib / scikit-learn / astropy / xarray / pylint / seaborn) 的实例数与 H5 通过率见该表.
- **实测淘汰与补抽**: 首轮实测淘汰 4 个, 补抽淘汰 1 个 (`psf__requests-6028`), 最终 9 个任务构成为 requests 1, flask 1, pytest 2, sphinx 2, sympy 2, xarray 1; 第 9 条由 xarray 补位 (`requests` 池 8 条仅 1 条达标, 纯 Python 依赖, 无需编译); 淘汰名单与逐条原因见 `docs/eval/env-verification.md` 第 4 节.

## 2. 逐门槛结果

| 门槛 | 可判性 | 抽样阶段结果 |
| --- | --- | --- |
| H1 自动验证命令 | 元数据可判 | 500/500 均有非空 `FAIL_TO_PASS` 测试名单, 可派生候选验证命令 |
| H2 base commit + gold patch | 元数据可判 | 500/500 均有 `base_commit` 与 `patch` |
| H3 运行期离线 | 需实测 | 抽样阶段不判定; 实测见 `docs/eval/env-verification.md` 第 3 节 |
| H4 <2 分钟 | 需实测 | 抽样阶段不判定; 实测见 `docs/eval/env-verification.md` 第 3 节 |
| H5 单文件 <50 行 | 元数据可判 | 非沙箱 5 仓库 123/147 通过 (83.7%); 详见第 3 节放宽对照 |
| H6 非 flaky | 需实测 | 抽样阶段不判定; 实测见 `docs/eval/env-verification.md` 第 3 节 |

注: 本表只记录抽样阶段的元数据判定; 最终 9 个任务的 H1/H2/H3/H4/H6 实测口径与逐任务结果见 `docs/eval/env-verification.md`.

## 3. H5 放宽对照 (单文件 <=1, 改动行数 < N)

| N (行, 增删合计且单文件) | 非沙箱 5 仓库通过 | 目标 6 仓库通过 | 备注 (非沙箱 5 仓增量) |
| --- | --- | --- | --- |
| 50 | 123 | 321 | 当前 H5 |
| 100 | 127 | 326 | +4 |
| 200 | 128 | 327 | +1 |
| 不限 | 129 | 328 | +1 |

**关键结论**: 放宽 H5 对全量元数据候选池几乎无增益 (50 -> 不限仅非沙箱 5 仓 123 -> 129, +6); 按每仓库最多 2 个的首批配额, 实际选取数仍为 9. **H5 不是当前候选池瓶颈, 无需放宽**.

## 4. 候选池容量与最终落盘

非沙箱 5 仓库共有 123 条通过 H5 的候选; 按"每仓库初始 <=2"限额, 初始选出 9 条 (requests 2 + flask 1 + pytest 2 + sympy 2 + sphinx 2); 经实测淘汰与补抽后最终落盘 9 条, 其中第 9 条由 xarray 补位:

| 仓库 | H5 通过 / 仓库总数 | 初始选取 (每仓库上限 2) | 最终落盘 (实测后) |
| --- | ---: | ---: | ---: |
| requests | 8 / 8 | 2 | 1 |
| flask | 1 / 1 | 1 | 1 |
| pytest | 16 / 19 | 2 | 2 |
| sympy | 63 / 75 | 2 | 2 |
| sphinx | 35 / 44 | 2 | 2 |
| xarray (扩容仓) | 17 / 22 | 0 | 1 |
| **合计** | **140 / 169** | **9** | **9** |

**关键结论**: H5 与仓库配额下初始可选出 9 个真实 Verified 候选; 实测中 requests 池仅 1 条满足全部门槛, 最终由 xarray 1 条补位, 仍保持 9 个任务. H3/H4/H6 已全部实测通过, 9 个任务均具备纳入持久基线的实测依据; 端到端 agent 评测仍待 `evals/runner.py` + `evals/verifier.py` 实现.

最终落盘 9 个任务的完整字段见 `evals/tasks/index.json`; 逐任务实测结果与淘汰名单 (首轮 4 个, 补抽 1 个) 见 `docs/eval/env-verification.md` 第 3 / 4 节.

## 5. 发现与建议

1. **候选来源可用**: 经过首轮实测淘汰与同 revision 补抽, 最终 9 个任务全部通过 H3/H4/H6; 9 个任务均为真实 Verified 实例.
2. **H5 无需放宽**: 50 行到不限仅增加 6 条 (123 到 129), 保持 `<50 行` 有数据支持.
3. **仓库配额已对齐**: `flask` 全集仅 1 条; 初始配额为 requests 2, flask 1, pytest 2, sympy 2, sphinx 2; 实测后 requests 仅 1 条可用, 第 9 条由 xarray 补位, 最终构成为 requests 1, flask 1, pytest 2, sphinx 2, sympy 2, xarray 1; task-selection.md 已同步.
4. **环境验证已完成**: 最终 9 个任务 H3 (严格离线), H4 (<2 分钟), H6 (5 次重复) 全部通过, 结果见 `docs/eval/env-verification.md`; 仍需 runner/verifier 实现与可信执行环境才能开展端到端 agent 评测.
5. **任务数据已落盘**: 9 个目录包含 `task.txt`, `manifest.json`, `source.json`; 端到端判定仍待 verifier 规范及 runner 实现.

## 6. 落地状态

**落地状态**: 元数据抽样, 候选筛选, 补抽与环境实测均已完成. 最终 9 个任务已建为任务目录, `task_id` = `instance_id` = 目录名, `requires_capabilities=[]`, 全部通过 H3/H4/H6 并登记为 `subset=baseline`, `status=verified`. `verify_command` 按 `FAIL_TO_PASS` 派生 (sympy 两条按 `test_patch` 补测试文件路径); `source.json` 原样保存 13 个源字段, 金标准补丁取自 `source.json["patch"]`, 不另存 `gold.patch`; 数据集 revision 已锁定并记录在 `evals/tasks/index.json`. 淘汰与补抽记录见 `docs/eval/env-verification.md` 第 4 节; 端到端跑批待 `evals/runner.py` + `verifier.py` 实现.

## 7. 备注说明

1. **数据来源与原始形态**: 从 `princeton-nlp/SWE-bench` Verified 子集 (500 条) 的 parquet 下载 (`huggingface.co` 直连 502, 改走 `hf-mirror.com`), 原文件为 500 行 x 13 列的纯字符串表, 每行一个任务, 含 `repo` / `instance_id` / `base_commit` / `patch` / `test_patch` / `problem_statement` / `FAIL_TO_PASS` / `PASS_TO_PASS` / `version` / `environment_setup_commit` / `difficulty` 等; `patch` 与测试名单都是原始文本, 改动行数, 文件数等须自行解析.
2. **抽样处理步骤**: ① 用 `uv run --with pyarrow` 读 parquet; ② 统计 12 仓库分布, 锁定目标 6 仓 378 条 (非沙箱 5 仓 147 条); ③ 解析 `patch` 数改动文件数与增删行数; ④ 按 H1/H2/H5 元数据精确核查, H3/H4/H6 标待实测; ⑤ 做 H5 放宽对照 (50/100/200/不限); ⑥ 按每仓库 <=2 + H5<50 选出 9 个候选; ⑦ 生成 `task.txt` + `manifest.json` + `source.json`.
3. **为何单列 `task.txt` 与 `manifest.json`**: `task.txt` 存 `problem_statement` 作 agent 的任务输入, `manifest.json` 存 runner 过滤与执行所需的加工元数据; 二者与含敏感字段的原始数据分离, 便于白名单控制与契约演进.
4. **为何用 `source.json` 保留原样**: 原封不动保存 13 字段, 作为唯一不可变溯源, 避免最小协议漏提 `version` / `environment_setup_commit` 等环境字段需反复回查原数据集, 同时作为 `patch` (金标准补丁) 与 `test_patch` 的唯一来源; 永不喂给 agent.
5. **`FAIL_TO_PASS` / `PASS_TO_PASS` 含义**: 前者是修复前失败, 修复后应通过的测试 (证明确实修好 bug), 后者是修复前后都须保持通过的测试 (防回归); 两者共同构成判定任务是否解决的依据.
6. **`verify_command` 如何提取**: 由 `FAIL_TO_PASS` 的测试节点派生为 `pytest <节点...>` 并做 shell 转义; sympy 两条为裸函数名, 另解析 `test_patch` 补上所属测试文件路径.
