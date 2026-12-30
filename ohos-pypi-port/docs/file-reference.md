# 工程逐文件地图

## 1. 工程入口与职责分界

本页按调用关系索引配方、构建器、工具、测试和文档。`native` 模式可用，仅限鸿蒙 PC 原生环境，目前只支持普通的 `setuptools` 配方，细节见[构建流程、原生签名与验收门禁](build-and-signing.md)。`cross` 用于生成和静态审核 OHOS AArch64 wheel，可选开发自签，不执行目标代码。

| 工程问题 | 阅读入口 | 接口与限制 |
| --- | --- | --- |
| 如何选择配方？ | [README.md](../README.md) → [builders/build.py](../builders/build.py) 的 `recipe_dir()`、`main()` | 传版本目录或包名与版本。计划预览只输出 JSON，不下载或执行构建。 |
| 谁校验配方？ | [tools/validate.py](../tools/validate.py) → 外部规范仓的 `tools/validate` | 检查元数据和版本配方；本仓扩展资源配置由构建器另行检查。 |
| 哪些条件会阻止构建？ | [core/plan.py](../builders/core/plan.py) → [core/executor.py](../builders/core/executor.py) | 依次检查 `blockers`、运行时门槛、后端、工具与依赖。更改标签不能补齐目标平台依赖。 |
| 构建与签名如何衔接？ | [构建与签名说明](build-and-signing.md) → `local-summary.json` | 原件和开发自签副本分别审核。摘要不能证明鸿蒙设备上的功能、正式签名或发布状态。 |

[.gitignore](../.gitignore) 定义输出目录、虚拟环境与字节码的忽略规则。仓库没有配置 CI 工作流。生成物不计入源码清单。

## 2. builders：从版本目录到构建摘要

### 入口、运行时与执行器

| 文件与关键符号 | 调用者、输入 → 输出 | 现有边界 |
| --- | --- | --- |
| [builders/build.py](../builders/build.py) `recipe_dir`、`main` | 解析配方位置，规范化包名和版本；调用 `resolve_runtime`、`create_plan`，再预检或交给 `execute`。 | 两种选包方式互斥。交叉构建需要 SDK 和目标头文件；开发自签选项不切换构建模式。只有显式给出 `--target-libpython` 才进入严格链接模式，构建环境里的同名库文件不会被自动使用。 |
| [core/runtime.py](../builders/core/runtime.py) `_probe`、`resolve_runtime`、`compiler_env` | 主控根据解释器、SDK `apiVersion`、目标头文件和可选登记数据生成运行时字典；构建上下文据此配置编译器。 | 当前面向 CPython 3.12。默认登记文件 `builders/runtimes.json` 未入仓，缺省时探测运行时；显式登记无效则报错。 |
| [core/conditions.py](../builders/core/conditions.py) `matches_when` | `plan` 传入 `when` 和运行时 → 布尔值，用于补丁、环境和测试筛选。 | 仅限已定义字段、比较、括号、`and`、`or`；按版本语义比较，未知 API 或 ABI 代数连 `!=` 也不匹配。所有分支都检查语法。 |
| [core/plan.py](../builders/core/plan.py) `_load_recipe`、`_patches`、`create_plan` | 将版本目录、运行时、模式和签名选择转为计划，记录资源配置、补丁筛选、环境覆盖和测试命令。 | `port.json` 与 `compat.json` 必须二选一；校验目录身份、阻断项和运行时限制。跳过的补丁也检查编号与摘要。 |
| [core/executor.py](../builders/core/executor.py) `check_support`、`_prepare`、`execute` | 预览与执行共用准入检查。按配方分派到 compat、PEP 517 或 custom；源码构建先组装资源、应用补丁，再构建和审核。`_sign` 生成副本后再审核。 | 不接受非空 Conan 原生依赖列表、`cross_file` 或重标记。成功后才写 `local-summary.json`。 |
| [core/context.py](../builders/core/context.py) `BuildContext.run`、`require_tools`、`checked_env` | 执行器和后端传入阶段、参数和路径，按构建、安装、测试分配读写权限并运行子进程。 | 检查工具名与受保护变量，隔离网络和继承环境；下载、打补丁和审核不由该接口执行。 |

### 输入、后端和审核

| 文件与关键符号 | 调用者、输入 → 输出 | 现有边界 |
| --- | --- | --- |
| [common/resources.py](../builders/common/resources.py) `validate_config`、`fetch`、`unpack`、`prepare_inputs` | 执行器传固定 HTTPS 地址、SHA-256、资源步骤 → `cache/<摘要>/data`、单根源码树和 `resources/`。支持 `fetch`、`copy`、`extract`、`overlay`。 | 命中也复核摘要；拒绝路径越界、链接和覆盖。overlay 仅向源码补入白名单文件，不是任意覆盖。 |
| [schemas/build.schema.json](../builders/schemas/build.schema.json) `schema_version`、`resources`、`prepare`、`toolchain`、`options` | 配方作者和资源测试据此检查 `build/build.json` 的结构；运行期由 `resources.validate_config` 等代码检查。 | 本仓 v1 扩展，不是上层规范的 port Schema。`build_isolation` 只可缺省或为 false；工具名列表不会安装工具。 |
| [backends/pep517.py](../builders/backends/pep517.py) `check_backend`、`check_requirements`、`_check_project`、`build_wheel` | 执行器传入源码和上下文；核对 `pyproject.toml` 中的后端与依赖，把 `config_settings` 传给构建前端，返回唯一 wheel。 | 禁用 `backend-path`。仅 setuptools 支持交叉构建；meson-python、scikit-build-core、maturin 已有分派接口，但未开放交叉执行。 |
| [backends/custom.py](../builders/backends/custom.py) `_script`、`_resource_files`、`build_custom` | 执行器选择 custom 时校验脚本、构造资源映射和 JSON 参数、启动 runner，检查唯一普通 wheel。 | 只接受显式的 `build/build.py`，不接受非空 `config_settings` 或交叉构建。当前配方未选择此分支。 |
| [backends/custom_runner.py](../builders/backends/custom_runner.py) `HookContext`、`main` | 仅由 `build_custom` 在沙箱中加载配方脚本，依次调用可选 `prepare(ctx)` 和必需的 `build(ctx)`；提供 `run`、`resource`、`build_wheel`。 | `resource(name)` 只返回唯一 `copy` 至资源目录的普通文件；钩子失败终止，不能跳过外层审核。 |
| [backends/compat.py](../builders/backends/compat.py) `wheel_url`、`fetch_wheel`、`verify_compat` | 接收 compat 计划，按文件名和摘要从缓存或 PyPI 取得上游 wheel，检查元数据及成员，再隔离安装并运行测试。 | 仅支持单个 `py3-none-any` 纯 Python 包，拒绝原生成员；不交叉构建、不重打包、不签名。 |
| [common/audit.py](../builders/common/audit.py) `audit`、`_record`、`_check_files` | 执行器传原始或自签 wheel、配方、cross 标记 → `tag`、`machine`、`elf_count`、`modules`、整包 `sha256`。 | 只读核对文件名、元数据、标签、ZIP 路径、RECORD 摘要和大小；检查全部 ELF，包括无后缀工具。要求正确 CPython 扩展；不验证动态库能否加载或签名信任。 |
| [common/target_link.py](../builders/common/target_link.py) `validate_library`、`target_link`、`check_link`、`library_file`、`check_wheel` | `create_plan` 调用 `target_link()`：显式给出 `--target-libpython` 时用 `validate_library()` 静态核对目标 `libpython3.12.so.1.0`（架构、SONAME、目标 libc 依赖、CPython 导出、`Py_Version` 与头文件版本一致），计划中记录库摘要和链接参数；`context.py` 挂载前用 `library_file()` 复核摘要；`executor` 在构建后、自签后用 `check_wheel()` 核对每个 ELF 成员。 | 不给出该选项即为普通试点（`experimental`），不链接 libpython，并拒绝任何链接了未核对 libpython 的成员。`check_wheel()` 只要求 CPython 扩展（按扩展后缀或 `PyInit_` 导出识别）记录 `DT_NEEDED libpython3.12.so.1.0`；`testextension.so` 这类 SQLite 扩展不算 Python 扩展。只读取文件，不加载目标代码，不修改已有 ELF；两种模式都不判为历史等价。 |

### 依赖清单与专用配置

| 文件 | 输入、使用方与产出 | 限制 |
| --- | --- | --- |
| [requirements-pilot.txt](../builders/requirements-pilot.txt) | 列出构建前端、后端和功能测试所需的基础 Python 依赖，供准备构建环境时使用。 | 固定版本但不锁定文件哈希，不包含 SDK 或全部后端工具。 |
| [abess/requirements.lock](../builders/profiles/abess/requirements.lock) | `prepare_env.read_lock` 读取 abess 构建工具及科学计算依赖的版本和 wheel 摘要。 | 依赖锁只约束环境准备，不提供鸿蒙目标运行库，也不能代替 NumPy 配方。 |
| [abess/install.py](../builders/profiles/abess/install.py) `PROBE`、`main` | 由 `prepare_env` 调用，检查编译器能否解析 C++17 代码及标准头，返回诊断和状态码。 | 不安装工具链，不测试链接或目标加载。 |
| [orjson/requirements.lock](../builders/profiles/orjson/requirements.lock) | `prepare_env` 按锁定版本和哈希选择构建前端、maturin 及配套 Python 依赖。 | 不含 Rust 工具链或目标标准库。 |
| [orjson/install.py](../builders/profiles/orjson/install.py) `DIGESTS`、`fetch`、`extract`、`install` | 由 `prepare_env` 调用，核对工具归档摘要，选择性提取 rustc、Cargo 和 Rust 标准库。 | 不运行归档内安装脚本，不提供 OHOS 目标工具链。 |

## 3. tools：谁调用，结果交给谁

| 文件与入口 | 输入 → 输出及用途 | 状态与限制 |
| --- | --- | --- |
| [validate.py](../tools/validate.py) `main` | 维护者指定外部规范仓；工具把 `archives/` 映射为 `packages/`，调用规范校验器并返回结果。 | 支持严格检查和 JSON 输出，不下载或认证规范版本，不构建。 |
| [prepare_env.py](../tools/prepare_env.py) `read_lock`、`cached_wheels`、`prepare` | 接收配置名和依赖缓存，校验锁定的 wheel，准备独立环境，调用对应 `install.py` 并检查计划。 | 仅支持 abess、orjson；离线模式不补下载。`READY` 只表示准备和预检完成。 |
| [run_profiles.py](../tools/run_profiles.py) `inputs`、`seed`、`verify`、`Run.execute` | 根据两包配方、源码缓存、依赖缓存及 SDK 输入，调用环境准备和构建入口，核对产物摘要，写分步日志与 `summary.json`。 | 仅为 abess 编排交叉构建、开发自签和复查。失败与依赖步骤跳过分别记录。 |
| [sign_wheel.py](../tools/sign_wheel.py) `load`、`SdkSigner`、`sign_wheel`、`check_wheel` | `executor` 或独立 CLI 输入 OHOS ARM64 wheel 和 SDK → 逐个 ELF 开发自签并重写 RECORD，或只读 `--check`。批量工具使用后者。 | `--out` 与 `--check` 互斥；不覆盖同名输出，不用正式证书，不验证信任链。 |
| [device_test.py](../tools/device_test.py) `Device`、`load_recipe`、`check_wheel`、`run` | 经单独授权后接收目标、配方、wheel 和可选离线依赖，通过 hdc 隔离安装、查导入来源、执行测试并清理，可生成 JSON 报告。 | 构建器和批量工具不会自动调用；清理失败也判失败。该工具不构建、不签名、不发布。 |

## 4. tests：工程测试的定位索引

以下测试由本仓 `unittest` 独立发现。各文件以测试夹具或受控输入检查接口行为，部分集成用例依赖外部工具，条件不满足时可跳过。配方内的安装后功能脚本另列于下一节。

| 文件 | 测试类 | 验证对象与限制 |
| --- | --- | --- |
| [test_cli_contract.py](../tests/test_cli_contract.py) | `CliContractTests` | 比较目录与包名两种选包方式，检查计划 JSON、缺参、诊断输出及只读约束。 |
| [test_runtime.py](../tests/test_runtime.py) | `RuntimeTests` | 用模拟平台、运行时登记表和 SDK 头文件检验版本匹配、编译环境及 `native` 探测；不执行原生构建。 |
| [test_plan.py](../tests/test_plan.py) | `ConditionsTest / PlanTest` | 传条件表达式、真实配方和变体，检查优先级、隐藏分支、运行时门槛、补丁顺序和哈希、路径与 `provides`；不得创建输出或执行脚本。 |
| [test_resources.py](../tests/test_resources.py) | `ValidationTests / ResourceTests` | 用资源配置和 tar/ZIP 样例验证下载、缓存复核、解包、白名单、拒绝覆盖与链接。 |
| [test_audit.py](../tests/test_audit.py) | `AuditTests` | 构造 wheel 检查摘要字段，验证对错误元数据、标签、扩展后缀、ELF、RECORD 和危险 ZIP 成员的拒绝；不验签。 |
| [test_compat.py](../tests/test_compat.py) | `CompatTests` | 模拟发行记录和通用 wheel，检查文件固定、摘要校验、拒绝原生成员、隔离导入及条件命令。 |
| [test_p1_backends.py](../tests/test_p1_backends.py) | `BackendTests` | 检查 PEP 517 分派、项目与后端不匹配、缺失工具、交叉模式限制及 custom 的审核与测试流程。 |
| [test_p1_custom.py](../tests/test_p1_custom.py) | `HookContextTests / CustomBuildTests` | 用示例钩子检查资源映射、路径越界、多产物拒绝、异常传播及小型 C 扩展构建流程。 |
| [test_host_cxx.py](../tests/test_host_cxx.py) | `HostCxxTests` | 验证 C++ 编译器路径检查、阶段隔离和错误处理；安装、测试与交叉构建不得继承额外编译器。 |
| [test_prepare_env.py](../tests/test_prepare_env.py) | `PrepareEnvTests` | 检查依赖锁、缓存摘要、离线缺件、目录冲突、环境准备和计划失败的处理。 |
| [test_profile_orjson.py](../tests/test_profile_orjson.py) | `ProfileTests` | 用归档样例检查 Rust 组件提取、离线缺件、摘要错误、越界和链接拒绝；保护基础解释器。 |
| [test_run_profiles.py](../tests/test_run_profiles.py) | `RunProfilesTests` | 模拟批处理，核对源码预置、离线输入、步骤失败隔离、跳过规则和参数传递范围。 |
| [test_sign_wheel.py](../tests/test_sign_wheel.py) | `SignWheelTests / RealSdkTests` | 用 `FakeSigner`、损坏样例和并发写入检查 ELF、签名状态、RECORD 与不覆盖约束；`RealSdkTests` 另需 SDK 和样包。 |
| [test_device_test.py](../tests/test_device_test.py) | `DeviceTestTests` | 使用模拟 hdc 检查目标选择、退出标记、离线依赖、导入位置、报告及清理；不连接设备。 |
| [test_validate.py](../tests/test_validate.py) | `ValidateTests` | 用模拟规范入口检查目录映射、参数转发、缺失输入及退出后的清理。 |
| [test_target_link.py](../tests/test_target_link.py) | `ValidateLibraryTests / TargetLinkTests / CheckWheelTests / WiringTests / RealToolchainTests` | 用手工构造的最小 ELF 和 wheel 检查库核对（架构、类型、SONAME、版本、导出）、路径要求、链接模式判定、签名前后检查以及计划、编译环境、沙箱和执行器的接线。`RealToolchainTests` 需要 SDK 和沙箱工具，用 SDK 编译的替身库验证链接参数确实生效，不代表目标运行库。 |

## 5. archives：九包、九份版本配方、九个功能脚本

**包元数据**供维护者和规范校验器读取，描述上游、许可与分类，不选择构建后端。**版本配方**由 `create_plan` 读取：`port.json` 固定源码、依赖、补丁和测试，`compat.json` 指定现成 wheel。**功能脚本**由 `test.commands` 引用；安装后先检查 `provides` 的导入来源，再执行脚本。交叉构建不运行目标功能脚本。

下文列出脚本的检查项，不代表鸿蒙 PC 上的运行结果。

### acefile 0.6.14

- [acefile/package.json](../archives/a/acefile/package.json)：ACE 归档读取，`system-cloud`，许可字段 `BSD-2-Clause`。
- [0.6.14/port.json](../archives/a/acefile/0.6.14/port.json)：setuptools 将 `acefile` 与 `acebitstream` 打包。上游可回退纯 Python，本仓要求原生扩展。
- [tests/test_acefile.py](../archives/a/acefile/0.6.14/tests/test_acefile.py)：脚本主块检查扩展、`Description-Content-Type`、CRC32/16 和伪归档拒绝，不是完整解压套件。

### aiocsv 1.4.1

- [aiocsv/package.json](../archives/a/aiocsv/package.json)：异步 CSV，`data-science`，许可字段 `MIT`。
- [1.4.1/port.json](../archives/a/aiocsv/1.4.1/port.json)：setuptools 从 sdist 生成 `aiocsv._parser`，运行依赖 `typing_extensions`；无补丁和额外资源。
- [tests/test_aiocsv.py](../archives/a/aiocsv/1.4.1/tests/test_aiocsv.py)：`Stream.read` 每次至多读三个字符；异步 `main` 用 `AsyncReader` 验证跨块中文、逗号和引号转义及扩展来源。

### aiohttp 3.13.1

- [aiohttp/package.json](../archives/a/aiohttp/package.json)：异步 HTTP 客户端与服务端，`web-network`，许可字段 `Apache-2.0 AND MIT`。
- [3.13.1/port.json](../archives/a/aiohttp/3.13.1/port.json)：setuptools 使用 sdist 的 C 源和 llhttp，声明运行依赖以及 HTTP 解析器、写入器、WebSocket 掩码和读取器四个原生模块。
- [tests/test_aiohttp.py](../archives/a/aiohttp/3.13.1/tests/test_aiohttp.py)：`AiohttpTest` 检查模块及绑定，分段输入请求头和请求体、解析 chunked 响应；不打开套接字。

### apsw 3.53.4.0

- [apsw/package.json](../archives/a/apsw/package.json)：SQLite 驱动，`database`，许可字段 `any-OSI`。
- [3.53.4.0/port.json](../archives/a/apsw/3.53.4.0/port.json)：setuptools 结合下节六份资源和十份补丁生成含内置 SQLite 的 wheel。交叉目标包的原生组件为两个 Python 扩展和 `testextension.so`，不再包含 SQLAR 等附加工具；host 构建仍会生成上游的附加扩展和可执行工具。
- [tests/test_apsw.py](../archives/a/apsw/3.53.4.0/tests/test_apsw.py)：`APSWTests` 用内存库验证内置 SQLite 3.53.4、约束回滚、FTS5、`testextension` 和异步元数据；不是上游全量测试。
- **限制**：不获取已停用的独立 vec1 源；交叉构建不生成 vend 的附加扩展和可执行工具，`apsw/sqlite_extra_binaries/` 下只有 `README.md` 和 `testextension.so`。

### abess 0.4.11

- [abess/package.json](../archives/a/abess/package.json)：稀疏模型选择，`ai-ml`，许可字段 `GPL-3`。
- [0.4.11/port.json](../archives/a/abess/0.4.11/port.json)：setuptools 的 `build_ext` 调用 CMake，使用 pybind11 及随包 Eigen、Spectra 构建 `abess.pybind_cabess`；不是 scikit-build-core。
- [tests/test_abess.py](../archives/a/abess/0.4.11/tests/test_abess.py)：`main` 用正交特征拟合 `LinearRegression`，检查原生模块、选中列、系数、截距和样本外预测。
- **限制**：交叉构建扩展不会同时提供 NumPy、pandas、SciPy 和 scikit-learn 等目标运行依赖。

### arc4 0.5.0

- [arc4/package.json](../archives/a/arc4/package.json)：旧接口兼容库，`security`，许可字段 `MIT`。
- [0.5.0/port.json](../archives/a/arc4/0.5.0/port.json)：setuptools 直接编译 `arc4.c`；无附加资源、补丁或运行依赖。
- [tests/test_arc4.py](../archives/a/arc4/0.5.0/tests/test_arc4.py)：`main` 确认 C 扩展，用 README 公开示例分别新建实例做往返；只测基本接口。

### numpy 2.3.3

- [numpy/package.json](../archives/n/numpy/package.json)：数值计算，`data-science`，许可字段 `BSD-3-Clause`。
- [2.3.3/port.json](../archives/n/numpy/2.3.3/port.json)：`meson-python`、Cython、`openblas/0.3.34`；`blockers` 列明目标 BLAS、工具链和生成配置的缺口。
- [tests/test_numpy.py](../archives/n/numpy/2.3.3/tests/test_numpy.py)：`main` 检查版本、`_multiarray_umath`、`_umath_linalg`、数组广播、方程求解和矩阵乘法。
- **限制**：配方声明的 `blockers` 会阻止计划生成。数值测试本身不能确认链接的是指定 BLAS 实现。

### orjson 3.13.0

- [orjson/package.json](../archives/o/orjson/package.json)：JSON 序列化，`dev-test`，许可字段 `MPL-2.0 AND (Apache-2.0 OR MIT)`。
- [3.13.0/port.json](../archives/o/orjson/3.13.0/port.json)：通过 maturin 使用锁定的 Rust 依赖、随包源码和 yyjson 构建 `orjson.orjson`，要求依赖解析不改写锁文件。
- [tests/test_orjson.py](../archives/o/orjson/3.13.0/tests/test_orjson.py)：`Entry`、`main` 检查原生绑定、UTC 时间和中文数据序列化、memoryview 解析及非法 JSON、UTF-8 拒绝。
- **限制**：maturin 分支尚未开放交叉构建。目标 Rust 标准库和 PyO3 配置不能用重标记代替。

### typing-extensions 4.16.0

- [typing-extensions/package.json](../archives/t/typing-extensions/package.json)：类型提示兼容接口，`dev-test`，许可字段 `PSF-2.0`。
- [4.16.0/compat.json](../archives/t/typing-extensions/4.16.0/compat.json)：`source.artifacts` 固定上游通用 wheel 名和 SHA-256；`provides` 指向 `typing_extensions`，分发名和导入名不同。
- [tests/test_typing_extensions.py](../archives/t/typing-extensions/4.16.0/tests/test_typing_extensions.py)：`Entry`、`Reader`、`main` 检查安装位置、版本、TypedDict 键集、ReadOnly 提示和运行时协议。
- **限制**：只验证上游原件，不生成或自签 OHOS wheel。

## 6. 额外资源与补丁：实际改变了哪些输入

`create_plan` 先核对补丁编号和 SHA-256；`executor._prepare` 在解包后的源码树上先组装资源，再复核并应用选中补丁。表中的修改对象是上游源码文件，不是本仓独立模块。

| 包与资源文件 | 输入 → 组装结果 | 保留限制 |
| --- | --- | --- |
| [aiohttp/build/build.json](../archives/a/aiohttp/3.13.1/build/build.json) | `upstream` 为 v3.13.1 标签归档；`prepare_inputs` 去掉一层目录，用 `overlay` 增补列明的 29 份配置、模板和文档。 | 不替换 `vendor/llhttp`，不执行补入的工作流，也不是给本仓启用 CI。 |
| [apsw/build/build.json](../archives/a/apsw/3.53.4.0/build/build.json) | 六步 `copy`：SQLite 源码、SQLAR、zlib、sqlite-autoconf 四份归档供 `setup.py` 取用；`tests-init`、`async-meta` 补入 `apsw/tests/`。 | 上游按 URL 摘要前缀查找资源并检查缓存时效，资源名称和文件时间会影响取用。 |

### abess 和 acefile 各一份补丁

- [abess/0001-ohos-cmake.patch](../archives/a/abess/0.4.11/patches/0001-ohos-cmake.patch)：修改 `CMakeLists.txt`，交叉分支选用 SDK 的 ARM64 工具链，静态链接 C++ 运行库和 OpenMP，使用目标 Python 头文件与扩展后缀。Python 符号由加载扩展的解释器解析。
- [acefile/0001-declare-plain-text-description.patch](../archives/a/acefile/0.6.14/patches/0001-declare-plain-text-description.patch)：给 `setup.py` 的长描述声明 `text/plain`，避免按 reStructuredText 解析；安装测试查元数据，不改变解压逻辑。

### APSW 3.53.4.0：按应用顺序定位十份补丁

| 补丁 | 上游作用点 | 目的、依赖关系和限制 |
| --- | --- | --- |
| [0001-register-test-extension.patch](../archives/a/apsw/3.53.4.0/patches/0001-register-test-extension.patch) | `apsw/sqlite_extra.json` | 登记 `testextension` 供安装后按名查找；只登记，不编译。实际库由 0008 提供。 |
| [0002-installed-wheel-tests.patch](../archives/a/apsw/3.53.4.0/patches/0002-installed-wheel-tests.patch) | `apsw/tests/__main__.py` | 在子进程验证异常钩子，传递安装路径，用 `apsw.sqlite_extra.path` 找已安装扩展，不依赖源码树内另行编译的库。 |
| [0003-aio-test-verbosity.patch](../archives/a/apsw/3.53.4.0/patches/0003-aio-test-verbosity.patch) | `apsw/tests/aiotest.py` | 异步测试运行器没有 `showAll` 时默认关闭详细日志，不改变断言。 |
| [0004-extra-test-verbosity.patch](../archives/a/apsw/3.53.4.0/patches/0004-extra-test-verbosity.patch) | `apsw/tests/extratest.py` | 为附加扩展测试单独处理缺失的 `showAll`，只调整详细输出。 |
| [0005-fork-checker-cleanup.patch](../archives/a/apsw/3.53.4.0/patches/0005-fork-checker-cleanup.patch) | `apsw/tests/fork_checker.py` | 安装 fork 检查器前关闭共享测试进程遗留连接，给 SQLite 重新初始化的机会，不改应用连接管理。 |
| [0006-fts-score-ties.patch](../archives/a/apsw/3.53.4.0/patches/0006-fts-score-ties.patch) | `apsw/tests/ftstests.py` | 容忍 AArch64 浮点舍入造成的 FTS 同分换序；保留得分序列比较，行号排序后比较，不是取消结果检查。 |
| [0007-remove-vec1-checksums.patch](../archives/a/apsw/3.53.4.0/patches/0007-remove-vec1-checksums.patch) | `checksums` | 移除已停用的独立 vec1 下载校验条目；与 0008 的取源清单配套，不代表提供 vec1。 |
| [0008-ohos-build-and-package-data.patch](../archives/a/apsw/3.53.4.0/patches/0008-ohos-build-and-package-data.patch) | `setup.py` | 跳过独立 vec1 下载，解析工具路径；在 `vend.do_build` 清理后编译并放入 `testextension.so`，把测试 JSON 纳入包数据，配合 0001 和额外资源。 |
| [0009-cross-compiler-probe.patch](../archives/a/apsw/3.53.4.0/patches/0009-cross-compiler-probe.patch) | `setup.py` | 交叉构建（`OHOS_CROSS_COMPILE=1`）时不再调用 `vend.do_build` 构建附加扩展和可执行工具，并要求 `sqlite_extra_binaries/` 只含 `README.md`；随后由 0008 的逻辑编译 `testextension.so`。host 构建仍调用 vend。 |
| [0010-ohos-sqlar-and-configure.patch](../archives/a/apsw/3.53.4.0/patches/0010-ohos-sqlar-and-configure.patch) | `setup.py` | 交叉构建跳过原生 `configure` 探测，避免把构建环境的特性带入目标配置；非交叉时 `configure` 的 `CC`、`CFLAGS`、`LDFLAGS` 优先取自环境变量。该补丁不修改 `tools/vend.py`，也不涉及 `getpass` 或 `sqlite3_sqlar`。 |

0002–0006 修改上游测试。配方的 `test_apsw.py` 只执行其中列出的功能检查，不负责运行上游完整测试套件。

## 7. docs：按要解决的问题选文档

这些文档供维护者和评审者查阅，不是构建器自动加载的配置。

| 文档入口 | 依据、用途和结论范围 |
| --- | --- |
| [engineering-guide.md](engineering-guide.md) | 从架构和配置归属入手，跟踪 aiocsv、APSW、compat 的执行路径；用于定位维护层次和读日志，不替代代码预检。 |
| [build-and-signing.md](build-and-signing.md) | 说明配方预检、资源组装、构建、审核、开发自签与只读复查的输入输出和错误处理，包括只有显式 `--target-libpython` 才进入的严格链接模式，以及 `native` 模式、原生签名和双构建验收门禁。 |
| [p1-target-inputs.md](p1-target-inputs.md) | 列出 NumPy 的 BLAS 和 Meson、orjson 的 Rust 和 PyO3 目标输入及检查条件；不自动供应依赖。 |
| [platform-transition.md](platform-transition.md) | 给出鸿蒙 PC 原生环境的目标输入、验收标准和当前状态；原生模式的用法见 [build-and-signing.md](build-and-signing.md)。 |
| [file-reference.md](file-reference.md) | 本页按实际文件、调用者和输入输出找实现。新增模块、版本目录或补丁时，同时更新对应索引与限制。 |

## 8. out/：生成物与源码的边界

`out/` 是被忽略的生成目录，不属于源码。构建器在其中管理输入缓存、组装后的源码、安装结果和 wheel；批量工具另写日志和步骤摘要。构建配置以配方、资源声明和依赖锁为准，不从旧输出反推。

`local-summary.json` 分别记录原件和可选开发自签副本的审核信息；`summary.json` 描述批量任务的步骤与状态。两者都不能替代目标平台的安装和功能验证。
