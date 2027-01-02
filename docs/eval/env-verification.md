# 任务验证环境实测报告

> 对应 `docs/eval/task-selection.md` 第 6 节步骤 3 (验证环境确认), 记录最终 9 个任务的 H3/H4/H6 实测环境与结果, 以及首轮淘汰与补抽过程.
> 数据 revision: `princeton-nlp/SWE-bench_Verified@test-00000-of-00001.parquet#sha256=a45b1fe4e2f0c8390b2b2938ac83e92ed5979000856808f3679c07812e9e6dcd` (与 `evals/tasks/index.json` 一致).
> 源码获取: 按 `manifest.json` 的 `base_commit` 从 codeload 取对应 commit 的源码包, `test_patch` / `patch` 取自各任务 `source.json`.
> 测试日期: 2027-01-01 至 2027-01-02. 环境: Linux x86_64, uv 0.13.6, Python 3.9.25 (uv standalone); 离线验证容器 `python:3.12.16-slim-bookworm` + `--network none`.

## 摘要

- **范围**: 只验证任务本身正确, 稳定, 离线可跑; 不验证 agent 解题效果, 不含评测流水线 (`evals/runner.py`, `evals/verifier.py`) 实现.
- **行为一致性**: 按 `base_commit` 拉源码并打 `test_patch` 后, `fail_to_pass` 应失败, `pass_to_pass` 应通过; 应用 gold patch 后两类用例全通过, 确认名单无误且任务可解.
- **H3 运行期离线**: `docker run --network none` 容器内复跑修复态, 两类用例全通过.
- **H4 单任务耗时**: 单次 f2p / p2p 耗时远小于 120 s (实测最慢约 7.6 s, 冷启动 26.5 s).
- **H6 非 flaky**: 基线态与修复态各重复 5 次, 逐节点结果完全一致.

---

## 1. 实测口径

- **验证流程 (每任务)**: 取 `base_commit` 源码 -> 应用 `test_patch` -> 基线态执行 (`fail_to_pass` 应失败, `pass_to_pass` 应通过) -> 应用 gold `patch` -> 修复态执行 (两者均应通过) -> 还原后基线态/修复态各重复 5 次 (H6) -> 在 `docker run --network none` 容器内复跑修复态 (H3).
- **名单执行**: `fail_to_pass` / `pass_to_pass` 按 pytest 节点 id 直接执行; 不能直接执行的条目依次尝试前缀匹配 (源数据截断), 裸测试名匹配 (sympy), `-k` 回退 (参数含 `::` 时 pytest 6.x 无法按节点 id 选择), 相关发现见第 4 节.
- **H3 判定**: `--network none` 容器内修复态 `fail_to_pass` 全通过且 `pass_to_pass` 全通过, 记为通过.
- **H4 判定**: 单次 f2p 与 p2p 执行墙钟时间均远小于 120 s (第 3 节为宿主机与离线容器实测值).
- **H6 判定**: 基线态与修复态各 5 次, 每次逐节点结果完全一致.
- **补抽轮**: 首轮实测未通过的候选按同一 revision 补抽并执行完全相同的流程; 仍未通过者直接淘汰, 不落盘.
- **隔离**: 每任务独立目录与独立 venv, 不写主仓库; 验证脚本为一次性脚本, 不进入 `harness/` 或 `evals/`.
- **代理变量**: requests 系列测试对 `http_proxy` / `all_proxy` 等敏感, 实测时清空全部代理类环境变量 (详见 4.3).

## 2. 环境指纹

### 2.1 通用

| 项 | 取值 |
| --- | --- |
| Python | 3.9.25 (uv standalone), 每任务一个 venv |
| pytest | flask / xarray 7.2.2; requests / sphinx / sympy 6.2.5; pytest 自身 6.0.0 / 6.2.0 |
| 离线容器 | `python:3.12.16-slim-bookworm` (仅作载体, 实际解释器为挂载进容器的任务 venv) |
| 依赖策略 | 按仓库年代锁定版本; 不锁会因新版本破坏老代码 (见 4.3 示例) |

### 2.2 逐任务依赖

| 任务 | 关键锁定依赖 | 备注 |
| --- | --- | --- |
| `pallets__flask-5014` | editable `flask==2.3.0.dev`, `pytest==7.2.2`, `werkzeug==2.2.3`, `jinja2==3.1.2`, `click==8.1.3`, `itsdangerous==2.1.2`, `markupsafe==2.1.2`, `asgiref==3.6.0`, `blinker==1.5`, `python-dotenv==1.0.0` | 依赖取自仓库 `requirements/tests.txt` 及 flask 2.3 同期版本 |
| `psf__requests-1142` | editable `requests==1.1.0`, `pytest==6.2.5` | 依赖仅 vendored; 源码 `is` 字面量产生 SyntaxWarning, 不影响结果 |
| `pytest-dev__pytest-7571` | editable `pytest==6.0.0` (设 `SETUPTOOLS_SCM_PRETEND_VERSION=6.0.0`), `pluggy==0.13.1`, `py==1.11.0`, `attrs==26.1.0`, `hypothesis==6.141.1`, `mock==5.2.0`, `nose==1.3.7`, `xmlschema==4.2.0` | `-e .[testing]`; 不打 tag 时 editable 版本为 `0.1.dev*`, 被 `pyproject.toml` 的 `minversion` 拒绝 |
| `pytest-dev__pytest-7982` | editable `pytest==6.2.0` (设 `SETUPTOOLS_SCM_PRETEND_VERSION=6.2.0`), 其余同上 | 同上 |
| `sphinx-doc__sphinx-7889` | editable `sphinx==3.2.0`, `setuptools==50.3.2`, `docutils==0.16`, `jinja2==2.11.3`, `markupsafe==2.0.1`, `pygments==2.7.2`, `babel==2.8.0`, `requests==2.24.0`, `sphinxcontrib-*==1.0.x` / `1.1.4`, `pytest==6.2.5`, `pytest-cov==2.11.1`, `html5lib==1.1` | sphinx 3.x 依赖 `pkg_resources`, `setuptools>=82` 已移除; 不锁 Jinja2/docutils 会导入失败 |
| `sphinx-doc__sphinx-8459` | editable `sphinx==3.4.0`, 依赖同上 | 同上 |
| `sympy__sympy-12096` | editable `sympy==1.0.1.dev0`, `mpmath==1.4.1`, `pytest==6.2.5` | 无额外依赖 |
| `sympy__sympy-13757` | editable `sympy==1.1.2.dev0`, `mpmath==1.4.1`, `pytest==6.2.5` | 无额外依赖 |
| `pydata__xarray-7233` | editable `xarray` (2022.09 源码), `numpy==1.23.5`, `pandas==1.5.3`, `packaging==21.3`, `dask==2022.9.2`, `cftime==1.6.2`, `pytest==7.2.2` | p2p 含 `[dask]` 参数用例与 cftime 用例; 缺 dask/cftime 时这些用例被 skip 而非 passed |

## 3. 实测结果总览

| 任务 | 基线 f2p | 基线 p2p | 修复态 f2p | 修复态 p2p | 耗时 f2p / p2p (s) | H6 (5x) | H3 离线 | 结论 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `pallets__flask-5014` | 1 FAILED | 59 PASSED | 1 PASSED | 59 PASSED | 1.5 / 1.7 (离线 0.8 / 1.0) | 稳定 | 通过 (1 / 59) | 通过 |
| `psf__requests-1142` | 1 FAILED | 5 PASSED | 1 PASSED | 5 PASSED | 0.7-1.0 / 0.8-1.0 (离线 0.35 / 0.36) | 稳定 | 通过 (1 / 5) | 通过 |
| `pytest-dev__pytest-7571` | 1 FAILED | 14 PASSED | 1 PASSED | 14 PASSED | 1.5-2.0 / 1.8-2.3 (离线 0.88 / 0.99) | 稳定 | 通过 (1 / 14) | 通过 |
| `pytest-dev__pytest-7982` | 1 FAILED | 78 PASSED | 1 PASSED | 78 PASSED | 3.3 / 7.6 (离线 0.9 / 3.0) | 稳定 | 通过 (1 / 78) | 通过 |
| `sphinx-doc__sphinx-7889` | 1 FAILED | 5 PASSED | 1 PASSED | 5 PASSED | 2.4-2.8 / 2.3-2.8 (离线 0.87 / 0.92) | 稳定 | 通过 (1 / 5) | 通过 |
| `sphinx-doc__sphinx-8459` | 1 FAILED | 17 PASSED | 1 PASSED | 17 PASSED | 4.5 / 4.9 (离线 1.5 / 1.9) | 稳定 | 通过 (1 / 17) | 通过 |
| `sympy__sympy-12096` | 1 FAILED | 43 PASSED | 1 PASSED | 43 PASSED | 2.4 / 2.5 (离线 1.2 / 1.5) | 稳定 | 通过 (1 / 43) | 通过 |
| `sympy__sympy-13757` | 1 FAILED | 166 PASSED | 1 PASSED | 166 PASSED | 3.5 / 4.9 (离线 2.2 / 3.8) | 稳定 | 通过 (1 / 166) | 通过 |
| `pydata__xarray-7233` | 1 FAILED | 189 PASSED | 1 PASSED | 189 PASSED | 3.6-4.1 / 5.0-5.7 (离线 1.7 / 3.2) | 稳定 | 通过 (1 / 189) | 通过 |

注: 时间为单次执行的墙钟时间, 含解释器启动; 离线列为 `--network none` 容器内修复态的通过数 (f2p / p2p). `pytest-dev__pytest-7571` 首次冷启动 f2p 为 26.5 s (首次填充字节码缓存), 之后稳定在 1.5-2.0 s, 均远小于 120 s.

## 4. 淘汰记录与数据异常 (历史留痕)

> 以下任务均已从 `evals/tasks/` 与 `evals/tasks/index.json` 移除, 不在当前 9 个基线任务内. 留档用于说明基线构成, 并作为第 6 节 verifier 规则的实测依据. 淘汰与补抽发生在 2027-01-01 至 2027-01-02.

### 4.1 首轮淘汰 (4 个)

| 任务 | 现象 | 判定 |
| --- | --- | --- |
| `psf__requests-1921` | 基线 f2p 6 条中 5 条已通过; 测试默认请求外部 `httpbin.org`, p2p 因 `SSLCertVerificationError` 失败 | 基线不一致 + 依赖外网 |
| `psf__requests-5414` | 宿主机通过 (130/130); 离线容器内 4 条超时类 p2p 失败: TARPIT 地址 `10.255.255.1` 在 `--network none` 下立即 `ENETUNREACH`, 抛 `ConnectionError` 而非 `ConnectTimeout` | H3 不通过 |
| `sphinx-doc__sphinx-8269` | 3 条 p2p (`test_defaults`, `test_defaults_json`, `test_anchors_ignored`) 经 linkcheck 抓取 `https://www.google.com` 等外链, 宿主机 3 FAILED 且耗时 106 s | 依赖外网 (H3/H4) |
| `pytest-dev__pytest-7521` | 源 p2p 2 条无法解析: `[100%]` 为进度条日志伪影, `test_capsysbinary.py::test_hello` 缺 `testing/` 前缀且该 commit 无此文件 | 源标识失效 |

### 4.2 补抽淘汰 (1 个)

- `psf__requests-6028`: 基线 f2p 2 FAILED, 可执行 p2p 177 PASSED; 但源 `PASS_TO_PASS` 185 条中 8 条无法稳定映射 (`test_unzipped_paths_unchanged[/test_utils.py]` 等参数由绝对路径生成, `test_pragmas[<meta` 等被截断), 不满足 H6 可复现, 淘汰.
- 同期静态核查 requests 其余实例: `psf__requests-2931` 含 TARPIT 超时类 p2p (同 5414); `psf__requests-1724`, `psf__requests-1766`, `psf__requests-2317` 默认请求 `httpbin.org`. requests 池 8 条仅 `psf__requests-1142` 达标, 第 9 条由 `pydata__xarray-7233` 补位.

### 4.3 保留任务的环境与执行注意点

- `sympy__sympy-13757` 顺序敏感: 排序后执行时 `test_Poly_set_domain` 失败, 须按源名单原顺序执行 (166 条全过).
- sympy 两个任务名单为裸测试名 (无文件路径), 需按测试文件收集后按函数名映射.
- requests 系列受代理环境变量影响, 须清空 `http_proxy` / `https_proxy` / `all_proxy` 或离线运行.
- `pallets__flask-5014` 须 Python 3.9 + 锁定依赖 (3.12 下 `filterwarnings=["error"]` 将 `ast.Str` 告警升级为错误, 收集失败).
- pytest 自身仓库无 git tag 时 editable 版本为 `0.1.dev*`, 被 `pyproject.toml` 的 `minversion` 拒绝, 须设 `SETUPTOOLS_SCM_PRETEND_VERSION`; `pytest-dev__pytest-7571` 首次运行含一次字节码缓存冷启动.
- sphinx 3.x 依赖 `pkg_resources` 与旧版 Jinja2/docutils, 须按第 2 节锁定.
- `pydata__xarray-7233` 的 `[dask]` / cftime 用例在缺依赖时被 skip, 不计通过; 须预置 `dask==2022.9.2` 与 `cftime==1.6.2`.

## 5. 结论与状态流转

- **最终 9 个任务全部通过实测**: `pallets__flask-5014`, `psf__requests-1142`, `pytest-dev__pytest-7571`, `pytest-dev__pytest-7982`, `sphinx-doc__sphinx-7889`, `sphinx-doc__sphinx-8459`, `sympy__sympy-12096`, `sympy__sympy-13757`, `pydata__xarray-7233`; 已全部在 `evals/tasks/index.json` 标为 `subset=baseline, status=verified`.
- **仓库构成**: requests 1, flask 1, pytest 2, sphinx 2, sympy 2, xarray 1.
- **淘汰与补抽**: 首轮 9 个候选淘汰 4 个; 按同一 revision 补抽 5 个, 淘汰 1 个 (`psf__requests-6028`), 其余 4 个均通过 (见第 3 节). 淘汰名单与原因见 4.1 / 4.2; 淘汰任务已从 `evals/tasks/` 与索引移除, 仅在本文保留记录 (遵循 `task-selection.md` 第 5 节的剔除留痕原则).
- **数据 revision**: 所有最终任务均由同一 revision 生成, 记录在 `evals/tasks/index.json` 的 `dataset_revision`; 补抽未改变 revision.

## 6. 交给 verifier-spec 定稿的规则

1. **测试标识到 pytest 的映射**: 精确节点 id -> 前缀/截断匹配 -> 裸名匹配 (sympy, 按 test 文件) -> `-k` 回退 (`::` 参数); 并在报告中保留映射表.
2. **不可解析条目的处理**: 判任务无效并淘汰, 不静默跳过 (依据 `pytest-dev__pytest-7521`, `psf__requests-6028` 的实测); 当前 9 个任务均无可疑条目.
3. **执行顺序**: 保持名单原顺序, 不可重排 (4.3).
4. **环境约定**: 清空代理变量; 依赖版本按第 2 节锁定; H3 统一 `--network none` 口径; dask / cftime 等可选测试依赖必须预置, skip 不计通过.
5. **环境固化载体**: 当前依赖锁定仅记录在本报告; 进入 runner 前应固化为每任务的依赖清单/镜像, 否则不可复现.
