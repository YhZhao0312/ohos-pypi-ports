# Python 移植工程手册：从一份配方到可复查的 Wheel

这套工程要回答三个不同的问题：**准备构建什么？实际产出了什么？在哪个环境验证了什么？** 分别查版本配方与计划、产物与审计摘要、测试与回归日志。三个问题不能用同一个“通过”代替。

工程目标是在**鸿蒙 PC** 上完成配方维护、构建、审计、签名、安装和功能验证。入口支持三种模式，各有边界：`host` 安装并测试构建环境包；`cross` 使用 OHOS SDK 和目标 Python 头文件生成 AArch64 目标包，只做静态审计和可选的开发自签；`native` 在鸿蒙 PC 本机构建、签名、安装并测试，仅限鸿蒙 PC 原生环境，目前只支持普通的 `setuptools` 配方，细节见[构建流程、原生签名与验收门禁](build-and-signing.md)。构建环境中的测试、目标包审计和 SDK 自签状态均不能证明真机运行通过，也不构成发布授权。

**阅读路线**：先用第 1～2 节确定输入和调用关系，再跟着第 3～6 节走一遍 aiocsv、APSW 和 compat；第 7～10 节用于准备独立环境、复核结果、排错和扩展。

| 还想查什么 | 对应文档 |
|---|---|
| 工程入口与包范围 | [README](../README.md) |
| 按文件定位职责和入口 | [文件速查](file-reference.md) |
| 鸿蒙 PC 原生执行的前置条件 | [平台转换](platform-transition.md) |
| 参数、操作步骤、开发自签、原生模式与验收门禁、批量运行 | [构建流程、原生签名与验收门禁](build-and-signing.md) |
| NumPy、orjson 尚缺哪些目标输入 | [P1.1 目标输入](p1-target-inputs.md) |

## 1. 架构：谁做决定，谁执行，谁验收

```text
维护者 ── 版本、来源、依赖、补丁和测试 ── 评审 ──────────────► archives/
                                                               │
                  官方规范仓 ◄── tools/validate.py ──只读映射────┤
                                                               ▼
调用者 ──► builders/build.py ──► recipe_dir + resolve_runtime + create_plan
                                              │
                               ┌──────────────┴────────────────┐
                        --plan │                               │ 实际执行
                               ▼                               ▼
                       check_support                     executor.execute
                       stdout: JSON                       先 check_support
                                                    ┌──────────┴─────────┐
                                             port   │                    │ compat
                                                    ▼                    ▼
                                          _prepare → BuildContext    verify_compat
                                          PEP 517 或 custom          上游 wheel
                                                    ▼                    │
                                                 audit                   │
                                      ┌─────────────┴───────────┐        │
                                  host│                    cross│        │host
                                      ▼                         ▼        ▼
                                  安装、功能测试       可选自签、再审计   安装、功能测试
                                      └─────────────────┬────────────────┘
                                                        ▼
                                               local-summary.json
```

- **配方层**给出可审查的数据。`archives/` 不控制进程调度。入口用 `-I` 启动后只把仓库的 `builders/` 加入模块搜索路径，不把版本目录变成构建控制进程的模块目录。
- **解析层**由 [build.py](../builders/build.py)、[runtime.py](../builders/core/runtime.py)、[plan.py](../builders/core/plan.py) 和 [conditions.py](../builders/core/conditions.py) 组成。先选真实运行时，再按它筛选配方。运行时解析器不替某个包挑补丁，条件解析器也不探测编译器。
- **执行层**由 [executor.py](../builders/core/executor.py) 调度。[resources.py](../builders/common/resources.py) 交付输入，[context.py](../builders/core/context.py) 决定进程能看见什么，后端只负责生成一个候选 Wheel，[audit.py](../builders/common/audit.py) 独立检查产物。`_sign()` 是显式跨层调用：从受信任的仓库路径加载 [sign_wheel.py](../tools/sign_wheel.py)，不从源码树找同名模块。
- **验收层**从公开 CLI 观察行为。[run_profiles.py](../tools/run_profiles.py) 读取每个工作目录的构建摘要并独立检查产物；测试与批次状态不替代目标验证。

**重要区别**：`--plan` 是一次只读求值，不生成供下次直接执行的锁文件。实际构建重新选运行时、读配方、算条件、做支持检查。两次命令之间换了解释器、SDK、头文件、依赖或配方，结果就可能不同。复现时应按同一次调用的参数、配方版本和实际产物摘要核对，不能用另一环境的预览解释当前产物。

## 2. 配置与证据的归属

同一事实只在负责它的地方维护，其他地方做引用或交叉检查。以 [aiocsv 版本目录](../archives/a/aiocsv/1.4.1/) 为例：

| 问题 | 首先读哪里 | 不应从哪里推断 |
|---|---|---|
| 这个发行包是什么、如何分类 | [package.json](../archives/a/aiocsv/package.json) 的名称、语言、上游、分类 | 包目录名不能代替元数据；它也不决定后端 |
| 这个版本用什么源、依赖、补丁、命令 | 版本目录内二选一的 [port.json](../archives/a/aiocsv/1.4.1/port.json) 或 [compat.json](../archives/t/typing-extensions/4.16.0/compat.json) | 已安装包或既有 Wheel 文件名 |
| 附加资源放哪里、需要哪些工具 | 可选的 [build/build.json](../archives/a/apsw/3.53.4.0/build/build.json)，对照[本仓 Schema](../builders/schemas/build.schema.json)和 `validate_config()` | 不把额外归档混入主 `source`，不把缓存路径写进配方 |
| 本次用哪个运行时、选择了哪些操作 | 探测结果或与探测相符的注册表项；计划的 `runtime`、`patches`、`patches_skipped`、`env`、`commands` | `python-3.12` 这个键本身不说明补丁版本、架构或 API 等级 |
| 环境里确实装了什么 | 运行 CLI 的解释器、其发行包元数据和沙箱 PATH；独立环境还要查对应 `requirements.lock` 和安装日志 | `requirements` 是要求，不是安装成功证明；`--plan` 不是依赖安装器 |
| 哪个文件真的通过了检查 | 本次 `Work:` 下的 `local-summary.json`、对应相对路径、实文件 SHA-256、测试日志 | 同名文件、最新修改时间、`dist/` 非空或一条 `PASS` |
| 哪些步骤通过、失败或未执行 | 批次 `summary.json` 的 `steps`、子进程退出码和逐步日志 | 配方中的来源声明或交付目录的文件数 |

不要混淆四种摘要：`source.sha256` / 资源摘要标识下载字节；`patches[].sha256` 标识补丁文件；Wheel 内 `RECORD` 标识各成员；`audit.sha256` 和 `signed_audit.sha256` 标识整个 ZIP。`SHA256SUMS` 是交付时按最终文件生成的清单，不是上游信任证明。自签改变 ELF 和 `RECORD`，因此同名原件和副本必须分目录、分摘要。

### 配方入仓检查

先确认来源、版本、目标 ABI、运行依赖和功能测试。入仓后，[tools/validate.py](../tools/validate.py) 在临时目录把 `packages/` 映射到本仓 `archives/`，调用显式指定的可信规范仓 `tools/validate`；如有 `builders/runtimes.json` 则一并传入。它不替你下载或核实规范仓版本。官方校验、本仓 `build.json` 校验、执行器支持范围是三层检查。**允许收录有 `blockers` 的版本，不意味着该版本可构建。**

## 3. 从命令行到计划：以 aiocsv 为例

以 [aiocsv 1.4.1](../archives/a/aiocsv/1.4.1/port.json) 为例，比较传给 `builders/build.py` 的两组参数。下表中的占位符表示工程输入，不是固定路径。

| 意图 | 参数 | 预期计划字段 |
|---|---|---|
| 按包名预览构建环境验证 | `--package aiocsv --version 1.4.1 --mode host --plan` | `kind=port`、`mode=host`、`self_sign=false` |
| 按版本目录预览目标构建 | `archives/a/aiocsv/1.4.1 --mode cross --sdk <SDK> --headers <目标头文件目录> --self-sign --plan` | 同一份 `port`，但 `mode=cross`、`self_sign=true` |

`--sdk` 指向 OHOS SDK 的 `openharmony/native` 目录，`--headers` 指向含 `Python.h` 的目标开发头文件目录。两者职责不同：前者提供工具链与系统接口，后者描述目标解释器。维护者须提供与目标运行时匹配的可信头文件，并记录来源和摘要。

### 3.1 `main()` 与 `recipe_dir()`：先确定身份

1. [入口](../builders/build.py) 接受一个版本目录，或同时提供 `--package`、`--version`，不能混用。后一种用 `canonicalize_name(..., validate=True)` 和 `Version` 规范化，版本目录把 `!` 写作 `_`。两路最终都要求真实目录严格位于 `archives/<首字符>/<名称>/<版本>`，不允许路径经符号链接绕入。
2. 显式写 `--mode` 最清晰。不写时，显式 `--sdk` 与 `--headers` 必须成对，成对即 cross，否则默认 host。仅导出 `OHOS_NATIVE` 不会自动切到 cross。显式 cross 的 SDK 优先取 `--sdk` 再取 `OHOS_NATIVE`；头文件依次取 `--headers`、`OHOS_PYTHON_HEADERS`、仓库 `out/headers/python-dev`。host 拒绝交叉专用参数和 `--self-sign`。
3. `resolve_runtime()` → `create_plan()`。预览调用 `check_support()` 后只向 stdout 打印一个 JSON 对象，不建 `--out`、不取源。非预览把同样结构交给 `execute()`，由它在创建工作目录前先调用 `check_support()`。

### 3.2 `resolve_runtime()`：构建时的 Python 不一定是目标 Python

[运行时模块](../builders/core/runtime.py) 的 `_probe()` 先检查执行模式、构建环境要求和 CPython 3.12 要求，再根据模式决定各字段的来源：

| 字段 | `host` | `cross` |
|---|---|---|
| `version` | 当前解释器版本 | `_header_version()` 读取目标 `patchlevel.h`，校验字符串和分段版本宏是否一致 |
| `arch` | 当前解释器架构 | OHOS 目标架构 `aarch64` |
| `api_level` | 探测时未知 | SDK `oh-uni-package.json` 的正整数 `apiVersion` |
| `abi_tag` | 探测值 `cp312` | 探测值 `cp312`，仍须配合目标架构和扩展后缀审计 |

两份计划都可以含有 `python tests/test_aiocsv.py`。`commands` 表示条件筛选后保留的命令；是否执行取决于 `execute()` 的模式分支，不能把计划列表当作测试记录。

没有默认注册表时，合成本地键，`abi_generation`、`artifact` 等未知字段为 `null`；显式指定不存在的 `--registry` 则报错。有表时 `_registry()` 校验条目，显式 `--runtime` 只检查该键，否则按 `default` 顺序选首个与探测相符的条目。`_mismatch()` 不允许用别名掩盖真实版本或架构不一致。表中的 `artifact` 描述不是这里的自动下载安装指令。`compiler_env()` 在构建阶段重新探测与比对，还要确认 `Python.h`、`pyconfig.h`，所以看到预览 JSON 不能断言工具链已经能编译。

### 3.3 `create_plan()`：把声明变成这一次的选择

[plan.py](../builders/core/plan.py) 的 `_load_recipe()` 检查 `schema_version`、`kind`、包名版本和目录的一致性，拒绝重复 JSON 键、非标准常量及关键路径上的链接。`_check_runtime()` 依次处理矩阵、`requires_runtime`、`blockers`。host 还要求非空、合法的 `provides`；它是后续导入来源检查的依据，不是从包名推导的模块名列表。

- `_patches()` 先按**完整原序列**检查 `patches/0001-*.patch` 起的连续编号、文件与摘要，拒绝未登记文件；即使 `when` 为假也要过完整性检查。选择后不重新编号，未选项记入 `patches_skipped` 并附原因。
- 从 `ecosystem.env` 开始按声明次序叠加命中的 `env_overrides`，后值覆盖同名键。`test.commands` 中字符串原样保留，条件对象取命中的 `run`。`plan.env` 只有配方侧变量，不是编译器的最终进程环境。
- [matches_when()](../builders/core/conditions.py) 自行分词和递归解析，不执行 Python 表达式。`and` 优先于 `or`，所有分支都检查，括号嵌套上限 64。`runtime_version` 用 `Version` 比较；`runtime`、`runtime_name`、`arch` 用双引号字符串做相等或不等判断；`api_level`、`abi_generation` 比整数，未知值连 `!=` 也不匹配。例如 `arch == "aarch64" and api_level >= 26` 只在运行时架构匹配且已知 API 等级不低于 26 时命中。

计划保留原始声明 `port`（即使 `kind=compat` 也用这个键），另列 `kind`、`mode`、`runtime`、`self_sign`、补丁选择、`env`、`build_config`、`commands` 和 `known_failures`。**能解析不等于执行器支持**：当前 `check_support()` 仍拒绝非空 `test.script`、`test.requires`、`test.known_failures`，命令只接受形如 `python tests/<文件>.py` 的受限形式，不执行任意 shell。

### 3.4 `check_support()`：把会失败的请求尽量挡在取源前

[执行器](../builders/core/executor.py) 检查配置、后端、命令、保护变量、工具和依赖。原生配方只支持 Python `sdist`、`ohos_aarch64`、`cp` ABI，不支持非空 Conan `requirements.host`、`retag_from` 或 `cross_file`。`require_tools()` 在沙箱将使用的 PATH 上找可执行文件，不运行配方提供的探测脚本。

[pep517.check_requirements()](../builders/backends/pep517.py) 用 `packaging.Requirement` 解析并按**当前解释器**判断 marker，再用 `importlib.metadata` 查已安装版本；拒绝 URL 和 extras，不自动补依赖。非 custom 先查 `build` 前端和后端发行包，再查 `requirements.build`；只有 host 还查 `requirements.run`。这和前面的目标 `when` 有意区分。aiocsv 声明 `setuptools>=61.0`、`wheel` 及运行依赖 `typing_extensions`；cross 没有核实目标 Python 是否装好了后者。

## 4. aiocsv 的执行路径：从输入字节到安装或自签

去掉 `--plan` 后，入口把版本目录、计划、`--out` 和目标构建所需的 SDK、头文件路径交给 `execute()`。`--out` 是输出根，`Work:` 标识本次构建独占的子目录。下文用 `<work>` 表示这个子目录。`execute()` 用 `mkdtemp` 分配新工作区；同一输出根下的 `cache/` 可共享，源码树、安装目录和产物则随任务隔离。

### 4.1 `_prepare()` 的不可交换顺序

1. `fetch(port['source'], cache)` → `<out>/cache/<sha256>/data`。在构建控制进程校验 HTTPS、摘要和路径；命中仍重新算哈希，零字节文件也可以是合法输入。未命中先下载到临时文件，验证后硬链接入缓存；有并发写入者时复核胜出的文件，不直接替换。缓存损坏时失败，不拿未经验证的内容继续。
2. `unpack()` → `<work>/unpacked/<唯一源码根>/`。按归档内容处理 ZIP 或 tar，校验成员名、类型、目标重复和根目录；选中的普通文件按新文件写入，不让成员链接或覆盖把写入引到树外。
3. 建 `<work>/resources/`，`prepare_inputs()` 按 `build_config.prepare` 逐步操作，然后才按计划应用补丁。aiocsv 没有额外配置和补丁，走同一入口但两轮循环均为空。
4. 每份选中补丁用 `relative()` 定位、`verify()` 再验一次 SHA，执行器在 `<work>` 而不是解包目录调用 `git apply --no-index -p1 --directory=<源码相对路径>`。这样不依赖导入上游 Git 仓库，也不会让源码内的 `.git` 决定工作树。补丁失败先检查版本、资源是否就位、原始序号和剥离层数。

### 4.2 进程边界与环境生成

[BuildContext](../builders/core/context.py) 携带 `recipe/work/source/plan/sdk/headers`。`run(argv, stage=...)` 按阶段建立新的隔离进程，限制网络访问，清空继承环境，提供只读工具与解释器、独立的临时空间和受控的可写目录。默认超时 600 秒，测试可用正整数 `test.timeout_sec` 覆盖。

| 阶段 | 可见输入与写入范围 | 设计目的 |
|---|---|---|
| `build` | 配方、SDK 和头文件按需只读；`<work>` 可写，`XDG_CACHE_HOME` 指向 `<work>/resources` | 后端能修改组装后的源码、生成产物，但不能改仓库配方或共享缓存 |
| `install` | `dist/` 只读，新建的 `installed/` 可写 | 离线安装指定 Wheel，不沿用源码树 |
| `test` | 配方和 `installed/` 只读，另应用受检 `test.env` | 测试能读脚本与数据，不能依靠源码副本替代安装结果 |

环境按基础变量 → 可选构建用 CXX → `compiler_env()` → `checked_env(plan['env'])` 合并。交叉分支由 SDK 选择目标编译器、归档器、链接驱动和系统根目录，`CPPFLAGS` 指向目标头文件。`OHOS_CROSS_COMPILE` 供构建脚本识别交叉模式，`_PYTHON_HOST_PLATFORM` 与 `SETUPTOOLS_EXT_SUFFIX` 控制产物命名。最终机器类型必须从 ELF 头核实，不能只看这些变量。交叉构建另有可选的严格链接模式，只有显式给出 `--target-libpython` 才进入，构建环境里的同名库文件不会被自动采用：`common/target_link.py` 静态核对维护者提供的目标 `libpython3.12.so.1.0`（架构、SONAME、CPython 导出、`Py_Version` 与头文件版本一致），`context.py` 把它只读挂载到固定路径 `/target-python/`，`compiler_env()` 加入 `LDFLAGS`，构建后与自签后由 `check_wheel()` 核对每个 CPython 扩展的 `DT_NEEDED`；按扩展后缀或 `PyInit_` 导出识别扩展，SQLite 扩展等无 `PyInit_` 的 ELF 只统计、不按扩展要求。不给出该选项就是普通试点：不链接 libpython，并拒绝任何链接了未核对 libpython 的成员，摘要 `target_link.status` 为 `experimental`、`equivalent` 为 `false`；严格模式同样不判为等价。

`checked_env()` 禁止配方接管 PATH、HOME、CC/CXX、AR、LDSHARED、CPPFLAGS 等，以及 `LD_`、`PYTHON`、`_PYTHON`、`PIP_`、`OHOS_`、`SETUPTOOLS_` 等前缀。`CFLAGS`、`CXXFLAGS` 可以是显式构建输入。**解释器的 `-I` 只隔离启动路径，不能替代进程隔离。** 取源、摘要校验、解包、补丁应用和审计在控制侧完成；后端与包测试会执行代码，必须留在各自受限的进程中。构建沙箱断网不表示取源阶段也断网。

### 4.3 从后端到独立审计

[build_wheel()](../builders/backends/pep517.py) 读取的是**组装并打补丁之后**的 `pyproject.toml`。`_check_project()` 拒绝 `backend-path` 和入口不匹配；无对应声明时按 setuptools legacy 规则处理，并检查 `build-system.requires`。`config_args()` 把合法配置转换为独立的 `--config-setting=键=值` 参数。随后在 build 沙箱用当前 Python 执行 `-I -m build --wheel --no-isolation --outdir <work>/dist <source>`。这里的 `--no-isolation` 是不让构建前端再建依赖环境，**不改变进程的隔离边界**。只接受 `dist/` 下唯一的普通 Wheel。

`audit(wheel, port, cross)` 不解压执行产物。沿 [audit.py](../builders/common/audit.py) 排查时按以下顺序读：

1. `_filename()` 对齐规范化名称、版本和完整外部标签。`_members()` 拒绝路径别名、重复项、链接、加密项和文件/目录冲突，要求预期 `.dist-info/` 下有 `METADATA`、`WHEEL`、`RECORD`。
2. `_record()` 按 CSV 读取，逐文件唯一、三列齐全，自身 hash 和 size 必须为空；`_metadata()` 核对唯一名称、版本和内部 Tag。
3. `_check_files()` 分块计算 `sha256=` 加无填充 URL-safe Base64 摘要及十进制长度。对 ELF 魔数或 `.so` 候选检查 64 位小端和 `e_machine`，对 Python 扩展名检查精确 ABI 后缀。必须至少找到一个合格原生扩展，纯 Python 降级即使能安装也不合格。
4. 返回 `tag`、`machine`、`elf_count`、`modules` 及整包 `sha256`。`modules` 是识别出的扩展成员路径，不是所有 ELF，也不等于配方里的导入名 `provides`。这项静态审计不证明动态依赖齐全、符号能解析或目标程序能运行。

以 aiocsv 的目标包为例，`audit()` 要求文件名及内部标签均对应 `cp312-cp312-ohos_aarch64`，`_parser` 扩展须符合目标 ABI 后缀，ELF 头中的 `e_machine` 必须为 183（AArch64）。若只改 Wheel 文件名，内部标签、扩展名或机器号仍会暴露不一致。构建环境包则按独立的构建环境审计规则检查，不可混用。

### 4.4 分支 A：host 必须测安装后的包

`_host_tests()` 新建 `installed/`，用 pip `--isolated --no-index --no-deps --no-cache-dir --no-compile --target` 安装明确的 Wheel。再将受限的命令解析为实际脚本，`_RUN_TEST` 用 `-I -B` 启动，把安装根放到 `sys.path` 首位，逐个导入 `provides` 并检查 `__file__` 解析后位于该根下，最后才用 `runpy.run_path` 执行脚本。其余依赖可来自当前 venv，但不能让 venv 中的同名旧包充当被测包。

[aiocsv 测试](../archives/a/aiocsv/1.4.1/tests/test_aiocsv.py) 先确认 `aiocsv._parser` 来自原生扩展，再用每次最多读三个字符的异步流喂给 `AsyncReader`。期望带逗号的 `甲,乙` 仍是一列，双写引号正确还原为 `a"b`。这比只写 `import aiocsv` 多验证了扩展身份和跨分块的 CSV 行为。

### 4.5 分支 B：cross 只产出并检查目标文件

未指定 `--self-sign` 时，保留 `dist/` 原件即收尾；指定后，`_sign()` 独占创建 `dist-signed/`，调用 [sign_wheel()](../tools/sign_wheel.py)，在 `finally` 中关闭 `SdkSigner`。签名工具与执行器的原生审计分工不同：

- `load()` 校验路径、内部与外部标签集合、CSV `RECORD` 和摘要，拒绝重复路径及 `RECORD.jws`、`RECORD.p7s` 残留。`elf_members()` 按内容枚举而非只找扩展名。
- `SdkSigner` 从 SDK `native` 的同级 `toolchains/lib/binary-sign-tool` 找工具，断网运行，只把待处理成员放入私有工作目录。`display-sign` 在未签时也能退出 0，`has_status()` 要求单一、明确的状态行。先确认全部未签，再逐个 `sign -selfSign 1`，逐个确认 `self-sign`。
- 用 `csv.writer` 重写成员摘要与大小，保留其余文件内容和布局；临时 ZIP 回读通过后用硬链接创建目标，冲突或不支持硬链接时失败，不用可覆盖目标的 rename 回退。`execute()` 再对副本调用 `audit()`。
- 独立 `--check` 只复查现有自签包，不写副本，不验证证书链。**签名工具的状态检查不是对运行时加载的证明**。目标包不会进入 `_host_tests()`，摘要里 `host_tests: []` 是预期值。

独立复查时，将 `local-summary.json` 的 `self_signed_wheel` 相对路径解析到该摘要所在工作目录，把得到的文件作为 `sign_wheel.py` 的位置参数，并指定 `--check` 与 `--sdk`。`--check` 和 `--out` 互斥；不要把 `wheel` 字段指向的未签原件交给自签状态检查。

## 5. APSW：为什么输入、补丁和 ELF 必须分别计数

[APSW 3.53.4.0](../archives/a/apsw/3.53.4.0/port.json) 仍调用相同的 `recipe_dir → resolve_runtime → create_plan → check_support → execute`。没有一个名为 `build_apsw()` 的通用执行器分支。差异来自版本目录的资源、补丁和测试。

**从参数读到计划。** 用 `--package apsw --version 3.53.4.0` 或版本目录 `archives/a/apsw/3.53.4.0` 选中同一配方。`host` 与 `cross` 都通过 `create_plan()` 读取 10 份无条件补丁，`env` 中 `CFLAGS` 和 `CXXFLAGS` 均为 `-fPIC -O2`。`provides` 为 `apsw`、`apsw.sqlite_extra`。`requirements.build` 是 `setuptools>=77.0.1` 和 `wheel`；SQLite 等归档是额外输入，不能把它们当成 Python 发行包交给 pip。

**再按 [build/build.json](../archives/a/apsw/3.53.4.0/build/build.json) 重建输入树。** 一个主 sdist 加六个固定资源，`prepare` 依次执行六次 `copy`：

| 资源 | 去向与消费方式 |
|---|---|
| `sqlite-src`、`sqlar`、`zlib`、`sqlite-autoconf` | 原样写到 `<work>/resources/apsw-setup/` 下四个指定文件。`XDG_CACHE_HOME` 指向 `<work>/resources`，让上游构建逻辑在断网环境命中自己的缓存。 |
| `tests-init`、`async-meta` | 写入 `<source>/apsw/tests/__init__.py` 和 `async_meta.json`；前者就是零字节文件，不能因大小为零而跳过。 |

这里有两套键：工程缓存目录用**内容** SHA-256；`apsw-setup/` 的短文件名是上游 **URL** SHA-256 的前 16 位。`copy_new()` 写入新文件而非保留旧修改时间，对上游七天缓存有效期有实际影响。URL、字节或上游缓存算法变化时，要同时检查配方固定摘要、目标短名和上游查找逻辑。只把四个归档放进 `<out>/cache` 并不能让沙箱内的 `setup.py` 找到它们。

**然后看 [补丁序列](../archives/a/apsw/3.53.4.0/patches/)。** `0001`～`0006` 主要处理测试扩展登记、安装后定位、测试运行器差异、连接清理和 FTS 同分；`0007`、`0008` 去掉停用的独立 vec1 获取并补齐目标构建与打包数据；`0009`、`0010` 都只修改 `setup.py`：前者在交叉构建时跳过 `vend.do_build`，不再生成附加扩展和可执行工具，只保留随后编译的 `testextension.so`；后者在交叉构建时跳过原生 `configure` 探测，避免把构建环境的特性带入目标配置。目标额外目录只应包含 `README.md` 和 `testextension.so`。修改任何补丁都必须更新 `port.json` 中对应摘要，不能绕过 `_patches()`。

**最后分别验证功能与覆盖面。** `build_wheel()` 仍使用 setuptools，host 的 [test_apsw.py](../archives/a/apsw/3.53.4.0/tests/test_apsw.py) 验证内置 SQLite 3.53.4、约束失败时事务回滚、FTS、已安装测试扩展 `half(7)` 以及异步元数据。这些断言只覆盖脚本列出的功能，不能代替上游全套测试。目标包中的 `apsw/__init__`、`apsw/_unicode` 是 Python 扩展，`apsw/sqlite_extra_binaries/testextension.so` 则是没有 `PyInit_` 的 SQLite 扩展：它仍按 ELF 参与签名和清点，但不按 Python 扩展要求链接检查。只按 `audit.modules` 枚举会漏掉 SQLite 扩展；通用签名逻辑必须按内容识别 ELF。应比较签名前后的完整 ELF 路径集合、每个成员的摘要和 SDK 复查数量，防止只修改 ZIP 元数据。

## 6. 对照路径：compat 不产生新的 Wheel

选择版本目录 `archives/t/typing-extensions/4.16.0` 并指定 `--mode host`。此处所说的“安装”是验证指定的上游文件，不是从源码重新生成发行包。

[typing-extensions](../archives/t/typing-extensions/4.16.0/compat.json) 沿用相同入口、运行时和计划结构。`check_support()` 要求 host、`ecosystem={name: python, install: wheel}`、一个通用 Wheel，不接受构建配置、已选补丁或自定义环境。`execute()` 在 `_prepare()` **之前**分流到 [verify_compat()](../builders/backends/compat.py)，因此没有源码组装、编译器配置、原生 `audit()` 或自签。

1. `fetch_wheel()` 从 `source.artifacts` 取 `typing_extensions-4.16.0-py3-none-any.whl` 和固定摘要。未命中缓存时，`wheel_url()` 从指定 PyPI 版本元数据按文件名和摘要唯一匹配，检查下载地址；命中时也要对拷入 `<work>/wheel/` 的文件验摘要。检查 `Root-Is-Purelib: true`、`Tag: py3-none-any`，拒绝常见原生库后缀或 ELF 内容。
2. compat 自己构造安装和测试沙箱，不调用 `BuildContext.run()`。把这个上游文件离线安装到 `/installed`，测试解释器额外使用 `-S` 排除 site-packages，检查 `typing_extensions` 的来源。不能因基础环境正好预装了它就误报成功。
3. [功能脚本](../archives/t/typing-extensions/4.16.0/tests/test_typing_extensions.py) 检查发行版本与导入文件一致、`TypedDict` 的必选/可选/只读键、类型提示和运行时协议。成功摘要记录 `host_tests`，不产生本仓新编译的 `dist/`。统计新构建的 Wheel 时，必须排除该类上游输入。

## 7. 构建后端与独立依赖环境

### 7.1 先由配方选路线，再检查源码是否相符

`ecosystem.backend` 指的是前端要调用的后端，不是源码树里碰巧出现的工具。支持范围受 [check_support()](../builders/core/executor.py)、[check_backend() 与 _check_project()](../builders/backends/pep517.py) 共同约束。

| 后端 | 源码入口 / 工具 | 当前允许范围 |
|---|---|---|
| `setuptools` | `setuptools.build_meta` 或 legacy；abess 的 `build_ext` 内部再用 CMake | host、cross |
| `meson-python` | `mesonpy`；`meson`、`ninja` | host；不解除 NumPy 自身的 `blockers` |
| `scikit-build-core` | `scikit_build_core.build`；`cmake` | host |
| `maturin` | `maturin`；`maturin`、`cargo`、`rustc` | host；Rust 构建工具链不等于 OHOS 目标标准库 |
| `custom` | 固定 `ecosystem.script=build/build.py`，不接受 PEP 517 `config_settings` | host，仍须通过公共原生审计和安装测试 |

[build_custom()](../builders/backends/custom.py) 校验路径，将受信任的 [custom_runner.py](../builders/backends/custom_runner.py) 和描述交给 build 沙箱。只有沙箱进程加载配方脚本，先调可选 `prepare(ctx)` 再调必需的 `build(ctx)`。这里的 `prepare` 发生在公共资源组装和补丁**之后**，不是 `build.json.prepare`。`HookContext.resource(name)` 只解析通过 `copy` 唯一写到 `resources/` 的普通文件；`run()` 接收参数列表，`build_wheel()` 可调用标准构建前端。Python 接口约束不是安全边界，实际可访问的文件、网络和进程由外层沙箱限制。不要在构建环境进程 `import` 配方脚本。

### 7.2 两类缓存和两级准备

[prepare_env.py](../tools/prepare_env.py) 的 `prepare()` 负责**一个** profile，目标 venv 必须尚不存在，不能与缓存重叠。它在最终路径创建 venv，不能建好再移动，否则入口脚本的解释器路径会失效。

- `read_lock()` 只接收单行固定版本和 SHA-256；`cached_wheels()` 对照 [abess 锁](../builders/profiles/abess/requirements.lock) 或 [orjson 锁](../builders/profiles/orjson/requirements.lock) 筛选 `<cache>/wheels/<profile>/`。只让匹配的依赖文件进入安装视图，pip 使用 `--require-hashes --only-binary=:all: --no-deps`，安装时 `--no-index`。在线准备可补齐缺失输入；`--offline` 缺项即拒绝，环境准备子进程还隔离网络。此处复用的是**工具依赖**，不是待验收包的历史构建结果。
- [abess/install.py](../builders/profiles/abess/install.py) 只探测预装 C++17 编译器和头文件，不安装编译器。[orjson/install.py](../builders/profiles/orjson/install.py) 从 `<cache>/toolchains/orjson/` 复核固定的构建环境 Rust 工具链组件并恢复到新 venv，不运行上游 `install.sh`。两者随后执行 `pip check`，再由新解释器运行对应的 `host --plan`。`READY` 只证明环境与计划检查结束。
- [run_profiles.py](../tools/run_profiles.py) 的 `inputs()` 则从配方和 `build.json` 枚举主 sdist 与附加资源。`--source-cache` 使用 `<sha256>/data`，与上面的 profile 依赖缓存不可互换。离线模式先由 `available()` 逐一验完，再由 `seed()` 复制到每个新任务的 `cache/` 并复验；`check_cache()` 在构建后核对条目集合和摘要。普通 `build.py` 没有通用 `--offline` 参数，不能把仅传一个缓存目录当成断网保证。

### 7.3 profile 调度与编译器作用域

`run_profiles.py` 的 `--cache` 指向依赖缓存，`--source-cache` 指向固定源码与资源缓存。`--offline` 要求后者存在；`--sdk` 和 `--headers` 服务于目标构建。`--cxx-bin` 是维护者指定的单个可信可执行文件，不是目录或可由配方拼接的命令。

`Run.execute()` 在离线模式下的调用顺序为 `offline-sources → prepare-abess → prepare-orjson → abess-host → abess-cross → orjson-host → abess-sign-check`。每次创建 `profiles-<随机串>/`。`Run.prepare()` 使用启动脚本的 Python 创建两套 venv；`Run.build()` 使用各自的 `venv-<name>/bin/python` 调公共入口；`verify()` 对照唯一工作目录的摘要、源码身份、Wheel 哈希、构建环境中的测试或目标标签；`sign_check()` 用原解释器复查 abess 自签包，检查前后摘要不变。

**CXX 的作用域由两层共同限定。** `Run` 先从继承环境移除 `OHOS_HOST_CXX_BIN`；`--cxx-bin` 只传给 abess 环境预检，构建时只给 `abess-host` 子进程注入该变量。`context.host_cxx()` 要求真实可执行文件及其 `bin/` 同级的 `host-tools/`，以原路径只读挂载，向构建环境 build 沙箱设置 `CXX`。orjson-host、abess-cross、安装与测试都不接收这个专属编译器。直接调用 `build.py` 时，作用域是调用者自己负责的，勿全局导出该变量。核查 `summary.json` 时只有 `abess-host` 步应有 `environment: OHOS_HOST_CXX_BIN`，另见 [CXX 路由测试](../tests/test_run_profiles.py) 和[实际挂载测试](../tests/test_host_cxx.py)。

profiles 不等于全仓回归。缺离线源时后续步骤跳过；一个 profile 准备失败时依赖它的构建跳过，另一个可独立继续；abess 交叉构建未通过就跳过签名复查。任一步未通过，总状态不通过。**本流程没有 orjson-cross**：既不能报成通过，也不能把未定义步骤当作一次跳过。

## 8. 从日志判断状态，而不是从文件名猜结果

一次执行的生命周期是：选配方与运行时 → 支持检查 → 创建工作目录 → 取源或取上游包 → 构建与审计或兼容验证 → 构建环境中的测试或交叉收尾 → 写成功摘要。失败可能留有局部文件。按以下顺序调查：

| 观察 | 先查什么 | 如何判定 |
|---|---|---|
| 没有 `Work:` | 参数、运行时、JSON、`blockers`、依赖和 PATH | 先用同一解释器同一模式 `--plan`。成功应只有一个 JSON 文档；入口常规构建错误为 stderr `build: …`、退出 1，参数用法错误通常为 2。 |
| 有 `Work:`，没有 `dist/` | 缓存摘要、`unpacked/` 根、目标资源、补丁输出、后端 stderr | compat 不要求 `dist/`；port 要区分输入失败和实际编译失败。 |
| 有 Wheel，缺成功摘要 | 审计、安装来源、功能测试、签名工具状态及最终退出码 | `local-summary.json` 是 `execute()` 成功末尾以新文件方式写入的；仅存在文件也须结合退出码和原始日志交叉核对。 |
| `--plan` 能过，构建报缺依赖 | 核对解包并打补丁后的 `build-system.requires`，以及实际运行的 venv | 计划不下载 sdist，不能提前证明项目元数据、生成代码、CMake 探测或链接一定正确。 |
| 交叉包标签正确，仍被拒绝 | 查 `machine`、`modules`、`RECORD`、内部 Tag 和逐个 ELF | 不能靠改名或 retag 修复错误架构；不可把不合格原件直接交给签名工具补救。 |
| 日志里出现 `Traceback`，但工程单测为 `OK` | 查所属用例、末尾 `Ran …`、`FAILED`、`skipped` 和进程退出码 | 有些负例故意启动失败子进程。不要只 grep 错误单词，也不要把 `OK (skipped=…)` 写成全覆盖。 |

**可复查的一条证据链**：先从批次 `summary.json` 选中通过的同名步骤，按该步 `work` 或 `--out` 找唯一工作目录；读 `local-summary.json` 的 `name/version/mode/runtime/source`，再按相对路径定位 `wheel` 或 `self_signed_wheel`。对照 `audit` 或 `signed_audit` 的 `sha256`、`elf_count` 和实际文件；host 要核实 `host_tests` 和日志，cross 自签要核实 `--check`。摘要中的 `unofficial: true` 与 `device_tested: false` 不因复制文件而改变。聚合交付只复制明确选中的文件到新位置，按平台分开生成 `SHA256SUMS`，分别从对应目录运行 `sha256sum --strict --check SHA256SUMS`。不要把构建目录整棵打包或把两个 `dist*` 混在一起。

### 设备验证是独立边界

[device_test.py](../tools/device_test.py) 不在 `execute()` 或 profile 调度的调用链内。只有另行授权的设备验证才会产生对应的 `verdict` 和清理状态；该报告不会回填构建摘要。[设备工具测试](../tests/test_device_test.py) 检查模拟交互，不证明目标包已在鸿蒙设备上安装或运行。

## 9. 回归分层与通过标准

规范校验回答“能否收录”，计划检查回答“当前输入能否进入执行”，构建与功能测试才回答“实际生成并验证了什么”。这几类结论分别保留，不能互相抵消。

| 入口 | 核验内容 | 通过条件与边界 |
|---|---|---|
| [validate.py](../tools/validate.py) | 规范仓校验器返回的 JSON | 严格回归要求 `ok=true`、检查项非空、错误与警告均为零。它不执行后端。 |
| [工程测试](../tests/) | CLI 合同、输入异常、隔离、产物审计、签名和调度逻辑 | 检查退出码、实际测试数、失败与跳过原因。配方内 `tests/` 负责被移植包功能，不能用工程测试替代。 |
| [run_profiles.py](../tools/run_profiles.py) | 各自依赖环境中的独立构建与测试 | 逐步记录结果，允许独立分支继续，但失败或跳过都不能算整体验收通过。 |

### 9.1 复核失败与跳过

先检查 `--plan` 的错误通道。配方声明的 `blockers`、依赖缺失、工具不可见和构建失败要分别处理。不要把异常堆栈或未运行的步骤算作通过。

`run_profiles.py` 的 `Run.step()` 合并记录标准输出与错误，失败时另记录 `error` 和可用的 `log_tail`。从 `summary.json` 回溯原始日志，区分执行失败、结果核对失败和前置条件未满足导致的跳过。

## 10. 维护时从哪一层动手

| 变化 | 正确落点 | 应补充的验证 |
|---|---|---|
| 升级一个版本 | 新版本目录、主源和补丁摘要、测试、`provides`、运行时约束 | 复核目录与元数据一致性、安装来源和功能，两种计划分别检查；[CLI 合同](../tests/test_cli_contract.py)、[计划测试](../tests/test_plan.py) |
| 缺少额外构建文件 | 先考虑 `build.json`。`fetch` 只入缓存，`copy` 原样新建，`extract` 可剥离路径层，`overlay` 仅向源码增补单根归档白名单文件、剥一层；参考 [aiohttp 配置](../archives/a/aiohttp/3.13.1/build/build.json) | 未登记资源、路径越界、重复目标、摘要错误、空文件、只读缓存重放；[资源测试](../tests/test_resources.py) |
| 新工具或后端 | 可执行文件写 `toolchain.requires`；新增后端要同步入口映射、支持检查、项目元数据核验、运行方式和配置校验，不能只改 Schema | 缺工具、源后端不匹配、环境串用、目标模式误放行；[后端测试](../tests/test_p1_backends.py)、[custom 测试](../tests/test_p1_custom.py) |
| 新运行时或目标平台 | 先确定运行时探测、头文件和 ABI，再处理工具链、沙箱、后端、标签及机器号审计；参考[平台转换](platform-transition.md) | 实际探测与注册表冲突、错误架构、非目标库误入、目标机无法加载；[运行时测试](../tests/test_runtime.py)、[审计测试](../tests/test_audit.py) |
| 改动签名、验收或分环境路由 | 维护原件与副本分离、不覆盖、`--check` 只读、批次状态与失败传播 | 重复签、部分签名、SDK 状态不明、跳过被误判、继承编译器泄漏；[签名测试](../tests/test_sign_wheel.py)、[profiles 测试](../tests/test_run_profiles.py) |

判断是否该改公共代码，可以先问：**第二个包能否用同一个规则，并且这个规则能否在错误输入下明确拒绝？** 单包文件布局优先放资源声明，单包源码差异优先用可核验补丁；通用运行时、进程权限、依赖解析和产物约束才进入公共层。鸿蒙 PC 的原生执行需要对应平台的工具链、隔离与验证证据，不能只去掉 `native` 的拒绝分支，也不能把构建环境中的测试结果当成鸿蒙 PC 的原生验证。
