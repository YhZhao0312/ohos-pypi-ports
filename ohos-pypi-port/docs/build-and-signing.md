# 构建流程、原生签名与验收门禁

本文是构建器的用法手册。工程的目标是在**鸿蒙 PC 本机**完成工具准备、构建、审核、签名、安装与测试。入口接受三种模式：`host`（在构建环境内构建并测试）、`cross`（交叉构建出鸿蒙目标件，不安装、不运行）和 `native`（在鸿蒙 PC 本机构建、签名、安装并测试）。`native` 模式、原生签名和[双构建验收门禁](#双构建验收门禁)的代码已经实现，其中 aiocsv、acefile、aiohttp、apsw、arc4 五个配方已在鸿蒙 PC 真机上通过双构建验收门禁。其他配方和其他后端的原生构建尚未在真机上执行，标为“待真机验证”。门禁通过是本地的非正式记录，不是等价性结论或发布依据。`host` 和 `cross` 都不等于鸿蒙 PC 原生执行，原生接入的前提见[鸿蒙 PC 原生接入工程要求](platform-transition.md)。

**占位符说明**：`<OHOS_TARGET>` 代表鸿蒙目标三元组，`<OHOS_EXT_SUFFIX>` 代表目标扩展名后缀。它们只是语义占位，真实取值见 [core/runtime.py](../builders/core/runtime.py)；本文不伪造，也不改写正式 ABI。

## 入口与计划

[builders/build.py](../builders/build.py) 接受一个 `archives/<首字符>/<规范包名>/<版本>` 目录，或成对的 `--package` 和 `--version`，不能混用。`$BUILD_PY` 是 CPython 3.12 构建解释器。

```bash
"$BUILD_PY" -I builders/build.py archives/a/aiocsv/1.4.1 --plan
"$BUILD_PY" -I builders/build.py --package aiocsv --version 1.4.1 --mode host --plan

# native：只在鸿蒙 PC 上可用。预检会探测本机工具链，仍不下载、不构建
"$BUILD_PY" -I builders/build.py archives/a/aiocsv/1.4.1 --mode native --plan
```

| 模式 | 输入约定 |
| --- | --- |
| 不给 `--mode` | 同时给出 `--sdk` 和 `--headers` 才推断为 `cross`；两者都不给则是 `host`。只给一个会报错，环境变量不能替代缺少的参数。 |
| `--mode host` | 在构建环境内验证，支持 `port.json` 和 `compat.json`。不接受 `--sdk`、`--headers`、`--self-sign`。 |
| `--mode cross` | 交叉构建鸿蒙目标件，仅支持 `port.json`。SDK 取 `--sdk` 或 `OHOS_NATIVE`；头文件按 `--headers`、`OHOS_PYTHON_HEADERS`、`out/headers/python-dev` 的顺序选择。可加 `--self-sign`；取得目标运行库后可加 `--target-libpython` 进入[严格链接模式](#严格链接模式可选)。 |
| `--mode native` | 在鸿蒙 PC 本机构建、审核、安装并测试，仅支持普通的 `setuptools` 配方（`port.json`）。不接受 `--sdk`、`--headers`、`--target-libpython`：头文件、ABI 和运行库来自正在运行的解释器，工具链和签名工具按[原生环境变量](#原生环境变量)或本机路径解析。可加 `--self-sign`。除 aiocsv、acefile、aiohttp、apsw、arc4 外的配方待真机验证。 |

调用链：[core/runtime.py](../builders/core/runtime.py) 解析运行时并比对 Python 版本、架构和可探测的 API Level；[core/plan.py](../builders/core/plan.py) 要求版本目录内恰有一份 `port.json` 或 `compat.json`，校验名称、版本、`blockers`、`provides` 和补丁序列；[core/conditions.py](../builders/core/conditions.py) 按运行时求值 `when`，决定补丁、环境覆盖和测试命令；[core/executor.py](../builders/core/executor.py) 的 `check_support()` 检查执行范围。`--plan` 到这里即打印 JSON 并退出，**不创建工作目录，不下载，不运行后端，不签名，不测试**；正常执行由 `execute()` 创建缓存和工作目录后按配方类型分流。`--plan` 会读取当前解释器的包元数据并查找所需工具，因此结果随环境而异；它不验证实际编译、链接、签名或测试，也不代替 [tools/validate.py](../tools/validate.py) 调用的官方校验器。`native` 计划在 `check_support()` 中还会执行 [core/native.py](../builders/core/native.py) 的 `preflight()`：核对解释器的头文件和 ABI，定位运行库与工具链，并记录工具的版本输出和文件摘要。因此原生模式的 `--plan` 会运行工具的版本探测命令。

## 后端与工具检查

`port.json` 按 `ecosystem.backend` 分派。下表是执行器接受的范围，不表示每个后端都已有实包验收。三种模式都检查 `requirements.build`；`host` 和 `native` 另查 `requirements.run`，`native` 还要求 `build`、`setuptools`、`pip` 已安装。依赖须已安装且满足版本约束，不支持 URL 或 extras。

| 后端 | 允许模式 | 解包后核对的 PEP 517 入口 | 额外查找的工具 |
| --- | --- | --- | --- |
| `setuptools` | host、cross、native | `setuptools.build_meta` 或 `setuptools.build_meta:__legacy__` | 无固定附加项 |
| `meson-python` | host | `mesonpy` | `meson`、`ninja` |
| `scikit-build-core` | host | `scikit_build_core.build` | `cmake` |
| `maturin` | host | `maturin` | `maturin`、`cargo`、`rustc` |
| `custom` | host | 不做入口检查，使用配方钩子 | 由配方声明 |

`build/build.json` 的 `toolchain.requires` 可以列出额外的构建工具，如 `["cmake", "ninja"]`。名称不能重复，须匹配 `[A-Za-z0-9][A-Za-z0-9_.+-]*`，不能写路径、版本表达式或命令行。执行器按名查找工具，不运行探测命令，也不安装工具；缺失时在工作目录创建前失败。`native` 模式要求该列表为空：它只使用解析到的编译工具链，不查找也不安装额外工具。

### 自定义构建（custom）

`custom` 必须声明 `ecosystem.script` 为 `build/build.py`，不接受非空 `config_settings`。[custom.py](../builders/backends/custom.py) 在隔离环境中加载该脚本，先调用可选的 `prepare(ctx)`，再调用必需的 `build(ctx)`。钩子可用 `ctx.source_dir`、`ctx.build_dir`、`ctx.dist_dir`、`ctx.run(argv)` 和 `ctx.build_wheel()`；`ctx.resource(name)` 只接受由单个 `copy` 步骤写到 `resources/` 下的普通文件。构建必须在 `dist/` 产出一个普通 wheel，之后仍执行统一的审核、安装和测试。示例见[钩子测试](../tests/test_p1_custom.py)。

## 执行流程与限制

```bash
# host：构建扩展、审核、隔离安装并测试
"$BUILD_PY" -I builders/build.py archives/a/aiocsv/1.4.1 --mode host --out "$OUT"

# 直接验证上游通用 wheel，不构建
"$BUILD_PY" -I builders/build.py --package typing-extensions --version 4.16.0 --mode host

# cross：审核、开发自签、再次审核；省略 --self-sign 则只保留原件
"$BUILD_PY" -I builders/build.py archives/a/aiocsv/1.4.1 --mode cross \
    --sdk "$OHOS_NATIVE" --headers "$OHOS_PYTHON_HEADERS" --out "$OUT" --self-sign

# native（仅鸿蒙 PC）：构建、规范化、安装并测试；省略 --self-sign 则不签名
"$BUILD_PY" -I builders/build.py archives/a/aiocsv/1.4.1 --mode native --out "$OUT" --self-sign
```

交叉构建需要可信的目标 CPython 开发头文件。`$OHOS_PYTHON_HEADERS` 指向含 `patchlevel.h`、`Python.h` 和 `pyconfig.h` 的目录。准备时核实来源、版本与摘要；构建器不负责获取目标解释器。`native` 不接受 `--sdk` 和 `--headers`，头文件和运行库直接取自正在运行的解释器。

### port：从源码到 wheel

1. **执行前检查。** `port` 只接受 Python `sdist`、`cp` ABI 和声明 `platform_tag: ohos_aarch64` 的配方；拒绝 `blockers`、重打标签、`cross_file` 和非空的 Conan `requirements.host`。
2. **组装输入。** [common/resources.py](../builders/common/resources.py) 获取并校验源码，解包到 `unpacked/`，再按 `build/build.json` 的 `prepare` 顺序处理资源：`fetch` 只下载并校验，`copy` 把资源写成新文件，`extract` 解包归档，`overlay` 只向源码增补 `include` 列出的文件。拒绝危险路径、重复目标和覆盖已有文件。
3. **应用补丁。** 重新校验选中补丁的 SHA-256，按原顺序执行 `git apply --no-index -p1`；被 `when` 跳过的补丁不重排编号。
4. **构建。** [pep517.py](../builders/backends/pep517.py) 对照组装后的 `pyproject.toml` 检查后端，拒绝 `backend-path`，然后运行 `python -I -m build --wheel --no-isolation`，并把 `ecosystem.config_settings` 转为 `--config-setting`。`dist/` 必须恰有一个普通 wheel。
5. **审核。** [common/audit.py](../builders/common/audit.py) 只读检查 ZIP 路径、成员类型、包名、版本、`METADATA`、`WHEEL`、`RECORD`，以及全部 ELF 的位数、字节序和架构；至少要有一个后缀正确的 CPython 扩展。
6. **按模式收尾。** `host` 把原件安装到 `installed/` 并逐条测试。`cross` 不安装或运行目标 wheel；指定 `--self-sign` 时生成同名自签副本，再对副本执行相同的审核。审核通过不能证明动态依赖在目标机上可用。`native` 先把后端输出规范化为 `dist/` 中的 wheel，指定 `--self-sign` 时再生成 `dist-signed/` 中的自签副本，然后把最终 wheel 安装到 `installed/` 并在本机逐条测试，见下文。

| 模式 | wheel 标签 | CPython 扩展后缀 |
| --- | --- | --- |
| `host` | 构建环境自身的平台标签 | 构建环境自身的后缀 |
| `cross` | `cp312-cp312-ohos_aarch64` | `<OHOS_EXT_SUFFIX>` |
| `native` | `cp312-cp312-ohos_aarch64`，由构建器固定 | `<OHOS_EXT_SUFFIX>` |

### 严格链接模式（可选）

普通 `cross` 构建不显式链接目标 libpython，不能仅凭扩展文件名判断运行时依赖。**只有显式给出 `--target-libpython` 才进入严格链接模式**；不给出时，即使构建环境里存在同名的库文件，也仍是普通试点。维护者取得目标运行库后，用该选项指向真实的 `libpython3.12.so.1.0` 文件：

```bash
"$BUILD_PY" -I builders/build.py archives/a/aiocsv/1.4.1 --mode cross --sdk "$OHOS_NATIVE" \
    --headers "$OHOS_PYTHON_HEADERS" --out "$OUT" --self-sign \
    --target-libpython "$TARGET_LIBPYTHON/libpython3.12.so.1.0"
```

- **使用前静态核对。** [target_link.py](../builders/common/target_link.py) 只读取该文件，不加载、不执行，也不调用 `ldd`：它必须是 ELF64 小端 AArch64 共享对象，`DT_SONAME` 为 `libpython3.12.so.1.0`，依赖目标 `libc.so`，导出 CPython 3.12 运行时符号（含 `Py_Initialize` 等，`Py*` 函数不少于 500 个），并且导出的 `Py_Version` 与目标头文件的版本完全相同。架构、类型、SONAME 或版本不符都在 `--plan` 阶段失败并指出具体差异。路径必须是绝对的真实文件路径，不能是符号链接、目录或其他文件名。
- **链接参数。** 核对通过后，库以只读方式挂载到隔离环境内的固定路径 `/target-python/libpython3.12.so`，链接命令加入 `LDFLAGS="-L/target-python -Wl,--push-state -Wl,--no-as-needed -lpython3.12 -Wl,--pop-state -Wl,--no-undefined"`：`--push-state` 与 `--pop-state` 之间的 `--no-as-needed` 只作用于 `libpython3.12`，保证它被记录为显式依赖；`--no-undefined` 使未解析的符号在链接期报错。distutils 把它附加到 C 和 C++ 扩展的链接命令，CMake 型配方也读取该变量。真实路径不进入构建环境；此模式下配方不能设置 `LDFLAGS`。每次挂载前重新核对文件摘要，文件在核对后被改动即失败。
- **签名前后检查。** 构建后和自签后各检查一次 wheel 的全部 ELF 成员：严格模式要求每个 CPython 扩展记录 `DT_NEEDED libpython3.12.so.1.0`，且没有指向沙箱链接目录的搜索路径；普通模式拒绝任何链接了未经核对 libpython 的成员。签名会改写每个 ELF，所以签名后的副本重新检查。检查失败则构建失败，不写摘要。
- **摘要。** `local-summary.json` 的 `target_link` 记录模式（`experimental` 或 `strict`）、链接参数、库的 SONAME、版本和 SHA-256，以及 `before_sign`、`after_sign` 两份统计。两种模式的 `equivalent` 都是 `false`：严格模式只对齐链接形式，成员、代码和功能仍须按等价性规程比对；`device_tested` 仍为 `false`。

严格模式核对目标库身份和扩展的显式依赖，仍须在目标运行时核实实际加载行为。[tests/test_target_link.py](../tests/test_target_link.py) 用 SDK 编译的替身库验证挂载、链接参数和检查逻辑，替身库不代表目标运行库。

### native：鸿蒙 PC 本机构建、签名与测试

本节描述的代码路径已经实现。aiocsv、acefile、aiohttp、apsw、arc4 五个配方已在鸿蒙 PC 真机上通过[双构建验收门禁](#双构建验收门禁)：两次独立构建的签名前后 wheel 逐字节一致，并在本机完成安装和功能测试。其他配方和其他后端的原生构建待真机验证。实现见 [core/native.py](../builders/core/native.py) 和 [common/reproducible.py](../builders/common/reproducible.py)。

#### 适用范围与限制

- **只在鸿蒙 PC 本机运行。** 要求系统为 OHOS/HarmonyOS、AArch64 小端，解释器为 CPython 3.12，且解释器自身的 `EXT_SUFFIX` 是 `.cpython-312-aarch64-linux-ohos.so`。其他环境在 `--plan` 阶段即拒绝。
- **只接受普通的 `setuptools` 配方。** 后端必须是 `setuptools`，不能带 `ecosystem.script`、`cross_file` 或 `config_settings`；`platform_tag` 为 `ohos_aarch64`，`provides` 是非空的合法模块名列表，并至少有一条适用的 `python tests/<文件>.py` 测试命令。`compat.json`、`custom` 和其他后端在原生模式下不支持。
- **配方不能改写工具链。** `CC`、`CXX`、`AR`、`LDSHARED`、`LDFLAGS`、`LIBS`、`CPATH`、`C_INCLUDE_PATH`、`CPLUS_INCLUDE_PATH`、`LIBRARY_PATH`、`SOURCE_DATE_EPOCH`、`MACOSX_DEPLOYMENT_TARGET`、`ARCHFLAGS`、`SHLIB_SUFFIX` 等变量由执行器拥有，出现在 `ecosystem.env` 或 `env_overrides` 中即报错；配方只能追加 `CFLAGS`、`CXXFLAGS`、`CPPFLAGS`，见下文。`build/build.json` 的 `toolchain.requires` 必须为空。
- **依赖必须已安装。** `requirements.build`、`requirements.run` 以及 `build`、`setuptools`、`pip` 须在本机解释器环境中可用。执行器不安装依赖，`pip` 不访问索引，但原生环境无法断网。

#### 工具链与编译参数

编译器和链接器由构建器用解析到的 SDK 工具显式拼出，**不使用设备 `sysconfig` 中的 `CC`、`LDSHARED`、`CFLAGS`**。这三项只原样记入摘要的 `native.toolchain.sysconfig`，供比对，从不执行。

| 变量 | 取值 |
| --- | --- |
| `CC`、`CXX` | `<clang>`、`<clang++>`，加 `--target=aarch64-linux-ohos`；解析到 sysroot 时再加 `--sysroot=<sysroot>` |
| `AR` | `<llvm-ar>` |
| `LDSHARED`、`LDCXXSHARED` | 对应的编译命令加 `-shared -fuse-ld=<ld.lld> -Wl,--build-id=none <libpython3.12.so.1.0 的真实路径>` |
| `CFLAGS`、`CXXFLAGS` | 固定为 `-fPIC -O2 -g0 -Werror=date-time -frandom-seed=ohos-native`，再加三条路径映射：`-ffile-prefix-map=<工作目录>=.`、`-ffile-prefix-map=<源码根目录>/=`、`-ffile-prefix-map=<解释器头文件目录>=/__migbot__/python/include` |
| `CPPFLAGS` | `-I<解释器头文件目录>` |

配方可以在这些参数之后追加自己的 `CFLAGS`、`CXXFLAGS`、`CPPFLAGS`，构建器的参数始终排在前面。

固定参数的目的都是让两次构建可以逐字节比较，并让代码布局与历史构建一致：

- `-g0` 不生成调试信息，因为调试信息会嵌入构建目录。
- `-Werror=date-time` 拒绝 `__DATE__` 和 `__TIME__`。SDK 的 clang 15.0.4 不识别 `-Werror=timestamp`，所以不使用它；`__TIMESTAMP__` 带有源文件的修改时间，改为在解包时把文件时间固定下来，见下文“可复现规则”。
- `-frandom-seed=ohos-native` 固定 clang 生成部分内部符号名所用的种子。不指定时 clang 以主源文件名作种子，用绝对路径传源文件的配方在两个工作目录下会得到不同的符号名。
- 三条路径映射改写 `__FILE__`：工作目录映射为 `.`；源码根目录映射为空串，`__FILE__` 因而成为相对包目录的路径，与历史构建一致；解释器头文件目录映射为历史构建使用的 `/__migbot__/python/include`。
- `--build-id=none` 不写 build-id。

头文件目录的映射不只是路径美化。CPython 头文件的断言信息里嵌入了 `__FILE__`，映射后 `.rodata`、代码布局和指令序列都与历史构建一致（真机实验 exp9）。不映射时这些字符串更长，`.rodata` 变大，`.text` 整体后移，指令可能落到 4 KB 页边界并触发链接器插入 Cortex-A53 843419 勘误修补桩，指令序列就与历史构建不同。副作用是头文件断言信息里显示的路径是历史路径，不是本机的真实路径。

扩展按真实路径链接解释器自带的 `libpython3.12.so.1.0`。wheel 的平台标签由构建器固定为 `cp312-cp312-ohos_aarch64`，不从设备默认值读取。构建过程不写字节码缓存：白名单固定 `PYTHONDONTWRITEBYTECODE=1`，因为前端的 `-B` 只作用于 `python -m build` 自身，覆盖不到它拉起的 setuptools 子进程。

实际使用的参数写入摘要的 `native.toolchain.flags`。记录中的工作目录、源码根目录和解释器头文件目录分别记作占位符 `<work>`、`<source>`、`<headers>`，因此工作目录不同的两次构建得到相同的记录；头文件目录的真实路径见 `native.interpreter.headers`。

#### 原生环境变量

以下变量由调用环境提供，均不必填。缺失或无效时，构建器一次列出全部问题并停止，**不会换用别的工具**。

| 变量 | 含义 | 未设置时 |
| --- | --- | --- |
| `OHOS_NATIVE_LLVM` | SDK 的 llvm 根目录（`<SDK>/openharmony/native/llvm`）；`clang`、`clang++`、`llvm-ar`、`ld.lld` 都取自其 `bin/` | 按名称在 `PATH` 上查找这四个工具。设置了但目录无效时直接报错，不再回退到 `PATH` |
| `OHOS_NATIVE_SYSROOT` | sysroot 目录，须含 `usr/include/stdio.h` | 指定了 llvm 根目录且其同级有 `sysroot/` 时取它；否则不传 `--sysroot`，使用 clang 自身的默认值 |
| `OHOS_NATIVE_LIBPYTHON` | `libpython3.12.so.1.0` 文件的绝对路径，文件名必须一致 | 在解释器安装目录、`sys.base_prefix`、`sys.prefix`、`LD_LIBRARY_PATH` 各项和 `sysconfig` 的 `LIBDIR` 下查找；找到的候选摘要必须一致 |
| `OHOS_SIGN_TOOL` | 设备上 `binary-sign-tool` 可执行文件的路径，可用 `~` | 依次在 `PATH` 和设备常见 SDK 安装布局下查找；找不到时在触碰构建输出之前报错 |

`OHOS_NATIVE` 只在 `cross` 模式下作为 `--sdk` 的替代被读取，原生模式不读取它。

#### 产物目录

| 位置 | 内容 |
| --- | --- |
| `<work>/dist-raw/` | 后端（`python -m build` 与 setuptools）的原始输出 wheel，构建器原样移入保存，不覆盖已有文件 |
| `<work>/dist/` | 规范化后的未签名 wheel，文件名为 `<名>-<版本>-cp312-cp312-ohos_aarch64.whl` |
| `<work>/dist-signed/` | 仅 `--self-sign` 时存在：对 `dist/` 中每个 ELF 成员重新自签后的同名 wheel，以及 `sign-record.json` |
| `<work>/installed/` | 安装测试的结果；签名时安装的是 `dist-signed/` 的副本，否则是 `dist/` 的原件 |

`dist-raw/` 和 `dist/` 中的 ELF 都保留设备链接器写出的内容，包括 `.codesign` 段。`sign-record.json` 记录签名工具的路径和 SHA-256，以及每个 ELF 成员签名前后的 SHA-256。

#### 可复现规则

规范化（`finalize_native()`）先校验 wheel 的成员路径、唯一的 `.dist-info`、`METADATA` 与 `WHEEL` 的身份和标签、`RECORD` 与成员一致，再要求每个 ELF 是 AArch64 ELF64 小端并带 OHOS 识别节，且至少有一个后缀正确的 CPython 3.12 扩展。接着检查 `METADATA`：如果它带描述正文却没有 `Description-Content-Type`，就依据源码根目录的 `PKG-INFO` 或 README 的后缀补上这一行，位置与旧构建脚本插入的位置相同；依据缺失或有歧义时不补。修补结果记入摘要的 `metadata_fix`。然后按固定规则重写归档：

- **ZIP 时间戳**：全部成员固定为 `SOURCE_DATE_EPOCH`，默认 `315532800`（1980-01-01 UTC）。
- **成员顺序**：`.dist-info` 之外的成员按名称排序在前，`.dist-info` 成员在后，`RECORD` 最后。
- **权限与压缩**：只有 `0o755`（可执行）或 `0o644` 两种权限，成员一律不压缩，没有归档注释和额外字段。
- **`RECORD`**：按最终成员重建，记录每个成员的 SHA-256 和大小。
- **文件时间**：解包后所有文件和目录的访问时间和修改时间固定为 1980-01-01（`SOURCE_DATE_EPOCH` 的默认值），`__TIMESTAMP__` 不随构建时刻变化。
- **构建环境**：每一步的 `umask`（`022`）、`PYTHONHASHSEED`（`0`）、`TZ`（`UTC`）、`LANG` 和 `LC_ALL`（`C.UTF-8`）、`SOURCE_DATE_EPOCH` 都固定，`PYTHONDONTWRITEBYTECODE=1` 禁止写字节码缓存，见[隔离、环境变量与测试](#隔离环境变量与测试)。

设备链接器会给它链接的每个 `.so` 写入 `.codesign` 段，不论是否设置 `LLD_AUTOSIGN`，这是正常现象。构建器保留该段，不解释也不改写。`.codesign` 段的存在不能说明成员是否已签名，**签名状态只由 `binary-sign-tool display-sign` 的输出决定**：`code signature is not found` 或 `code signature is self-sign`。

`--self-sign` 时，签名前每个 ELF 的状态必须是上述两种之一；签名后必须报告 `self-sign`，且字节确实改变。自签副本只允许 ELF 成员和 `RECORD` 与 `dist/` 不同，并按同样的规则重写归档，再重新读取核对。没有 `--self-sign` 时 `signing_status` 记为 `unsigned`。

单次原生构建成功不代表可复现。跨独立构建的可复现性由[验收门禁](#双构建验收门禁)判定。

#### local-summary.json 的原生字段

原生构建成功时写入的摘要，除通用的 `unofficial`、`kind`、`mode`（`native`）、`name`、`version`、`runtime`、`source`、`patches`、`patches_skipped` 外，还有：

| 字段 | 内容 |
| --- | --- |
| `native` | 预检记录。`interpreter` 是解释器可执行文件、头文件目录、`EXT_SUFFIX`、`SOABI` 和平台；`libpython` 是核对后的运行库（SONAME、版本、SHA-256、真实路径和全部候选路径）；`toolchain` 是工具来源（`OHOS_NATIVE_LLVM` 或 `PATH`）、各工具路径、sysroot、版本探测输出、工具文件摘要、拼出的编译链接命令 `commands`、`git`（操作者 PATH 上 git 的绝对路径和版本，找不到时为 `null`）、实际使用的编译参数 `flags`（工作目录、源码根目录和解释器头文件目录分别记作 `<work>`、`<source>`、`<headers>`）、固定环境 `fixed`（含 `umask`）和设备 `sysconfig` 原值 |
| `wheel`、`audit` | `dist/` 中规范化未签名 wheel 的相对路径和静态审核结果（含 SHA-256） |
| `metadata_fix` | 规范化时对 `METADATA` 的修补。无需修补时为 `null`；否则记录成员名、插入的 `Description-Content-Type` 行和依据（`PKG-INFO` 或某个 README），未能插入时记录原因 |
| `self_signed_wheel`、`signed_audit` | `--self-sign` 时 `dist-signed/` 副本的相对路径和审核结果；否则 `self_signed_wheel` 为 `null`，没有 `signed_audit` |
| `target_link` | `status` 为 `native`，`equivalent` 为 `false`。`before_sign` 记录 ELF 成员数、扩展数、各扩展依赖的 libpython 名称和数量、RPATH；自签时另有 `after_sign`，且必须与 `before_sign` 相同。RPATH 指向本次工作目录会使构建失败 |
| `native_tests`、`tested_wheel`、`tested_sha256` | 本机实际执行的测试命令，被安装测试的 wheel（自签时为副本）及其 SHA-256 |
| `test_status`、`device_tested`、`signing_status`、`status` | 本机安装和测试全部通过后才写入 `passed`、`true`、`self-signed` 或 `unsigned`、`passed` |

`host_tests` 在原生模式下为空列表。`device_tested: true` 只表示 wheel 在执行构建的这台鸿蒙 PC 上完成安装和功能测试。摘要仍是 `unofficial: true` 的本地记录，不是等价性结论或发布凭据。

### compat：验证上游 wheel

[compat.py](../builders/backends/compat.py) 不走源码准备、PEP 517、扩展审核或签名。仅支持 `host` 和单个固定文件名、摘要的 `py3-none-any` wheel，不接受构建配置、补丁或环境覆盖。下载后校验摘要、纯 Python 标签和 `Root-Is-Purelib`，拒绝动态库和 ELF 成员，再隔离安装并测试。通用标签本身不能证明该 wheel 在鸿蒙 PC 上可运行。

### 隔离、环境变量与测试

- **隔离范围。** `host` 和 `cross` 下，下载、解包、应用补丁和只读审核在隔离环境外进行；构建、安装和测试在断网、不继承外部环境变量的隔离环境中进行，输入只读，只有工作目录可写。`--no-isolation` 指复用当前解释器环境里的构建依赖，不关闭隔离。`native` 的隔离方式见下文“原生环境”。
- **构建环境。** 隔离环境内的 `PATH` 只含解释器的 `bin` 和系统工具目录，`PIP_NO_INDEX=1`，`HOME` 指向工作目录。`cross` 另设 `CC`、`LDSHARED`、`AR`（SDK 的 clang 与 `llvm-ar`，带 `--target=<OHOS_TARGET>` 和 SDK sysroot）、`CPPFLAGS`、`OHOS_CROSS_COMPILE=1`、`_PYTHON_HOST_PLATFORM` 和 `SETUPTOOLS_EXT_SUFFIX=<OHOS_EXT_SUFFIX>`；严格链接模式另设 `LDFLAGS`。
- **原生环境。** `native` 没有 bwrap：[core/native.py](../builders/core/native.py) 的 `run_native()` 让每一步都从白名单环境启动，不继承调用 shell 的任何变量，`LLD_AUTOSIGN`、`DIST_EXTRA_CONFIG`、`CCACHE*` 都到不了构建。`PATH` 固定为解析到的 SDK `llvm/bin` 加系统目录，`LD_LIBRARY_PATH` 只含核对过的运行库目录，`HOME`、`TMPDIR` 在工作目录内；`umask`、`PYTHONHASHSEED`、`TZ`、`LANG`、`LC_ALL`、`SOURCE_DATE_EPOCH` 固定，`PYTHONDONTWRITEBYTECODE=1` 让每一步及其子进程都不写字节码缓存。带补丁的配方需要 git 在操作者传入的 PATH 上；构建器只把 git 所在目录追加到子进程 PATH 的末尾，找不到 git 时只有带补丁的配方会在预检时报错。前端以 `python -P -s -B -m build` 运行而不是 `-I`，因为 `-I` 隐含 `-E`，会丢掉固定的 `PYTHONHASHSEED`；前端的 `-B` 只作用于它自身，setuptools 子进程靠白名单里的变量。原生环境不能断网。
- **配方覆盖。** `ecosystem.env` 和命中的 `env_overrides` 只传给构建，`test.env` 只传给 `host` 测试。不能覆盖 `PATH`、`HOME`、`CC`、`CXX`、`AR`、`LDSHARED`、`CPPFLAGS` 等受保护变量，严格链接模式下也不能设置 `LDFLAGS`，且不能使用 `LD_`、`PYTHON`、`PIP_`、`OHOS_`、`SETUPTOOLS_` 等保留前缀。
- **测试。** 两条路径都用 `pip --no-index --no-deps` 安装到独立目录，先逐个导入 `provides` 并核对模块文件来自本次安装，再执行 `python tests/<文件>.py` 形式的命令。每条测试默认超时 600 秒，可用 `test.timeout_sec` 调整。不支持非空的 `test.script`、`test.requires` 或 `test.known_failures`。

## 缓存、产物和日志

`--out` 默认是仓库下的 `out/work`。执行时打印 `Work: <out>/<包名>-<随机串>`，每次使用新目录，只有输入缓存共用。命中缓存仍会重新校验 SHA-256，摘要不符会失败，不会静默接受或覆盖。

| 位置 | 内容 |
| --- | --- |
| `<out>/cache/<sha256>/data` | 固定摘要的输入，不是已构建 wheel 的复用目录。 |
| `<work>/unpacked/`、`resources/` | `port` 组装的源码和附加资源。 |
| `<work>/dist-raw/`、`dist/`、`dist-signed/` | `dist/` 是未签名原件；交叉构建自签时有 `dist-signed/` 同名副本。原生构建另有 `dist-raw/` 保存后端原始输出，此时 `dist/` 是规范化后的 wheel，`dist-signed/` 还包含 `sign-record.json`。 |
| `<work>/wheel/`、`installed/` | `wheel/` 是 compat 的上游输入副本；`installed/` 是 `host` 和 `native` 的安装结果。 |
| `<work>/local-summary.json` | 成功时写入的非官方摘要：模式、运行时、来源、测试命令，`port` 的补丁、wheel 相对路径、审核和可选的签名副本信息；交叉构建另有 `target_link`，说明 libpython 链接模式及其不等价标记；原生构建的 `native`、`native_tests` 等字段见 [native 模式](#native鸿蒙-pc-本机构建签名与测试)。 |

单次命令把进度和子进程输出写到终端，不另存完整日志。`host` 成功的末行以 `PASS` 开头，`cross` 的末行以 `Cross-built only` 开头并注明链接模式和未在设备上安装测试，`native` 成功的末行以 `PASS: native wheel audited, installed and functionally tested on OHOS` 开头。`host` 和 `cross` 摘要中的 `unofficial: true`、`device_tested: false` 表明它不是 CI 构建记录、设备验证或发布凭据。`native` 摘要在本机完成安装和测试后写 `device_tested: true`，但仍是 `unofficial: true`。

### 失败时从哪里查

- **没有 `Work:`**：先看标准错误和退出码，参数、运行时、配方、目标库或支持范围的检查可能在创建工作目录前失败。用相同参数加 `--plan` 排查。
- **有 `Work:` 但未完成**：检查最后的 `Patch:`、审核输出、`Target link:`、`Test:` 或签名报错，确认依赖已安装、缓存摘要正确、目标头文件齐全。失败时可能保留中间文件，不能只凭存在 `dist/` 或某个 wheel 判断成功。`target link check failed` 会逐个列出不满足链接模式要求的 ELF 成员。
- **工具返回非零**：入口捕获的错误以 `build:` 开头，签名工具的常见错误以 `sign_wheel:` 开头。构建、安装和单次补丁应用默认限时 600 秒，签名工具每次 SDK 调用限时 120 秒。
- **原生构建**：`native mode requires HarmonyOS/OHOS` 表示不在鸿蒙 PC 上；`native toolchain incomplete; nothing is substituted` 之后逐项列出缺失的头文件、运行库或工具。这两类错误都发生在创建工作目录之前。`binary-sign-tool not found` 表示 `OHOS_SIGN_TOOL`、`PATH` 和常见安装布局都找不到签名工具，它出现在构建之后、后端输出被移动之前。

## 开发自签

[tools/sign_wheel.py](../tools/sign_wheel.py) 只处理 `ohos_aarch64` wheel。`--sdk` 必填，`--out` 与 `--check` 必选其一。`$WHEEL` 设为 `dist/` 下未签名原件的路径；若已有 `dist-signed/` 副本，只对副本运行 `--check`，不要再签一次。

```bash
# 新建同名副本，拒绝覆盖已有文件
"$BUILD_PY" -I tools/sign_wheel.py "$WHEEL" --sdk "$OHOS_NATIVE" --out "$SIGNED_DIR"

# 只读复查副本，不生成 wheel
"$BUILD_PY" -I tools/sign_wheel.py "$SIGNED_DIR/$(basename "$WHEEL")" --sdk "$OHOS_NATIVE" --check
```

写副本时，工具先核对文件名与 `WHEEL` 标签、ZIP 成员路径、唯一的 `.dist-info` 和 `RECORD`，拒绝重复条目、绝对路径、`..`、符号链接、已有 `RECORD.jws` 或 `RECORD.p7s` 的包，以及清单、摘要或大小不符的包。然后按内容识别全部 ELF（不只找 `.so`），要求至少一个且全部为 64 位小端 AArch64；对每个 ELF 调用 `display-sign`，必须得到明确的 `code signature is not found`，否则拒绝。随后逐个执行 `binary-sign-tool sign -selfSign 1`，确认 `code signature is self-sign`，重写 ELF 和 `RECORD` 中对应的摘要与大小，保留成员顺序、时间戳、权限和压缩方式，以原文件名写入输出目录，不覆盖原件或已有同名文件。

`--check` 只做输入检查和状态查询，所有 ELF 都必须明确报告 `code signature is self-sign`；它与构建器对副本做的静态 `audit()` 是不同的检查。SDK 工具位于 `--sdk` 同级的 `../toolchains/lib/binary-sign-tool`。签名工具在断网的隔离环境中运行，wheel 成员不按包内路径解压，不执行其内容。自签不使用正式证书；`--check` 不验证证书链、正式签名或目标机是否接受该签名。

**原生签名。** 上述命令行只使用需要 bwrap 的 `SdkSigner`，供 `cross` 使用。`native` 模式的自签由 [common/reproducible.py](../builders/common/reproducible.py) 调用同一模块的 `DeviceSigner` 完成：工具取自 `OHOS_SIGN_TOOL` 或本机查找，直接在设备上运行，不经沙箱，只继承 `PATH`、`HOME`、`TZ`。设备链接器已给每个 `.so` 写入签名，所以签名前允许 `self-sign` 或 `not found` 两种状态；签名后必须报告 `self-sign` 且字节改变。结果写入 `dist-signed/` 和 `sign-record.json`，见 [native 模式](#native鸿蒙-pc-本机构建签名与测试)。五个配方通过门禁时都经过这条签名路径。

## 双构建验收门禁

[tools/accept.py](../tools/accept.py) 是原生配方的可复现性门禁，已在鸿蒙 PC 真机上运行：aiocsv、acefile、aiohttp、apsw、arc4 五个配方通过，其他配方待真机验证。它本身不构建：每一轮在新目录中调用 `builders/build.py --mode native --self-sign`，使用各自私有的固定输入副本独立构建，再把第一轮之后的每一轮与第一轮比较。比较对象是签名前（`dist/`）和签名后（`dist-signed/`）wheel 的整包 SHA-256。

```bash
python -I tools/accept.py <配方目录> --out <全新目录> [--rounds N] [--source-cache <缓存目录>]
```

- **运行环境。** 必须用 `python -I` 运行，且只能在鸿蒙 PC（AArch64 小端、CPython 3.12）上执行。环境不符时直接失败并写出报告。
- **配方与输入。** `<配方目录>` 是 `archives/<首字符>/<规范包名>/<版本>`，相对路径相对仓库根目录。配方须为无 `blockers`、源码是按 SHA-256 固定的 `sdist` 的 `ohos_aarch64` Python `port.json`。`port.json`、补丁、`build/build.json` 中的资源摘要和 `tests/` 下的文件共同构成输入清单；`patches/` 中未登记的文件会被拒绝。每轮构建结束后重新读取清单，输入在构建期间发生变化即失败。
- **目录参数。** `--out` 必须是不存在的新目录，且父目录已存在。`--source-cache` 须为已存在的真实目录，包含 `<sha256>/data` 形式的固定输入，且不能与 `--out` 相互包含。给出时，每轮只把清单中的归档复制到自己的 `cache/` 并复核摘要；缺失或不符会在任何构建开始前阻止门禁。
- **轮数。** `--rounds N` 指定独立构建的轮数，N 为不小于 2 的整数，默认 2。
- **每轮检查。** 构建命令须以 0 退出，并恰好报告一个位于本轮目录内的 `Work:`。`local-summary.json` 的 `mode` 须为 `native`，包名和版本与配方一致，`device_tested` 为 `true` 且 `test_status` 为 `passed`，`native_tests` 与配方中的测试命令完全一致，`signing_status` 为 `self-signed`。`wheel` 须位于 `dist/`，`self_signed_wheel` 须位于 `dist-signed/`，两者的 SHA-256 与对应审核记录一致且互不相同，`tested_wheel` 必须就是自签副本。
- **轮间比较。** 每一轮签名前后的 wheel 整包 SHA-256 都必须与第一轮相同，`runtime`、`native`、`patches` 三项记录也必须一致。任何不一致、输入变化、测试失败或非原生环境都使门禁失败。成员、权限、ELF 节、`RECORD` 和 ZIP 元数据的差异只用于解释原因，并依据 `dist-raw/` 的证据归因到编译链接、规范化或签名中的一层，不替代整包摘要比较。
- **环境。** 每轮只向构建传递 `HOME`、`PATH`、`TMPDIR`、`OHOS_NATIVE_LLVM`、`OHOS_NATIVE_SYSROOT`、`OHOS_NATIVE_LIBPYTHON`、`OHOS_SIGN_TOOL`，并固定 `SOURCE_DATE_EPOCH`、`PYTHONHASHSEED`、`LANG`、`LC_ALL`、`TZ`，另设 `PYTHONDONTWRITEBYTECODE=1`。除上述原生输入变量外，编译器、编译参数和其他路径设置不会从调用环境传入。

输出在 `<out>/round-<n>/`（各自的 `cache/`、`build.stdout.log`、`build.stderr.log` 和 `Work:` 工作目录）和 `<out>/accept.json`。报告的 `status` 为 `passed` 或 `failed`，并记录请求与完成的轮数、每轮的摘要、比较结果、环境和失败原因。终端末行为 `PASSED: <报告路径>` 或 `FAILED: <报告路径>`，退出码分别为 0 和 1。若在创建 `--out` 之前就被阻止（例如 `--out` 无效或不在鸿蒙 PC 上），报告写到请求的目录；该目录无法创建时写到 `<out>.blocked/`。

**通过的 `accept.json` 只是本地的非正式记录**（`official: false`）。它不是发布记录，不发布任何内容，不证明制品等价于历史 wheel，也不代替证书验证和目标平台验收。

## 环境准备与两包验收

[tools/prepare_env.py](../tools/prepare_env.py) 为 [abess](../builders/profiles/abess/) 或 [orjson](../builders/profiles/orjson/) 新建独立环境：按 `requirements.lock` 校验依赖，运行对应的 `install.py`、`pip check` 和 `host --plan`。输出 `READY` 只表示环境预检完成。`--dest` 必须不存在，且不能与 `--cache` 相互包含；两者都应位于仓库的 `out/` 下或仓库之外。

[tools/run_profiles.py](../tools/run_profiles.py) 可以独立运行：它在 `--out` 下新建唯一目录，为 abess、orjson 准备环境并做 `host` 构建与测试，另外只对 **abess** 做交叉构建、开发自签和 `--check`，不交叉构建 orjson。

```bash
"$BUILD_PY" -I tools/prepare_env.py --profile abess --dest "$ENV_ROOT/env-abess" --cache "$ENV_CACHE"

# 允许补齐缺失输入
"$BUILD_PY" -I tools/run_profiles.py --out "$PROFILES_OUT" --cache "$ENV_CACHE" \
    --sdk "$OHOS_NATIVE" --headers "$OHOS_PYTHON_HEADERS"

# 离线运行：$SOURCE_CACHE 必须已包含两包的固定源码及所需资源
"$BUILD_PY" -I tools/run_profiles.py --out "$PROFILES_OUT" --cache "$ENV_CACHE" \
    --sdk "$OHOS_NATIVE" --headers "$OHOS_PYTHON_HEADERS" --offline --source-cache "$SOURCE_CACHE"
```

`--cache` 是环境缓存（`wheels/<profile>/` 放锁定的 wheel，`toolchains/orjson/` 放 Rust 组件归档）；`--source-cache` 是配方输入缓存，指向直接包含 `<sha256>/data` 的目录。离线模式必须指定 `--source-cache`，缺失或摘要错误会阻止任何构建启动；`--out` 必须在两个缓存之外。按终端的 `Profiles:` 找到 `summary.json` 和各步骤的 `<步骤>.log`：环境准备失败会跳过依赖它的构建，另一环境仍可独立执行；所有步骤都通过才返回 0，成功不表示已在目标机安装。

### abess 在 host 模式下的编译器

abess 的 `host` 构建需要 C++17 编译器。`--cxx-bin` 指向预装、可信的 `c++` 可执行文件的绝对路径，不是工具前缀或 `bin/` 目录；工具不会下载或安装它。若编译器位于 `<前缀>/bin/c++`，则必须同时存在与之同级的 `<前缀>/host-tools/`。请使用真实路径，不要用符号链接。预检只针对 abess，编译器路径只在 abess 的 `host` 构建时通过 `OHOS_HOST_CXX_BIN` 传入：构建器在该编译阶段只读挂载这个文件和 `host-tools/`，并把 `CXX` 指向它；orjson 不需要它，`cross`、安装和测试阶段也不使用。单独构建时只在这一条命令上设置变量：

```bash
OHOS_HOST_CXX_BIN="$CXX_BIN" "$BUILD_PY" -I builders/build.py --package abess --version 0.4.11 --mode host --out "$OUT"
```

## 规范校验与工程测试

从本仓根目录执行，`SPEC` 指向可信的 `ohos-ports-spec` v0.1.1 根目录。规范校验只检查声明；工程测试与每份配方安装后的功能测试分开执行。

```bash
"$BUILD_PY" -I tools/validate.py --spec "$SPEC" --strict --json
"$BUILD_PY" -I -B -m unittest discover -s tests
```

可选 `PORTS_TEST_CACHE` 指向按摘要组织的源码缓存，`PORTS_TEST_WHEEL` 指向供签名测试使用的未签目标 Wheel。真实 SDK 用例使用 `OHOS_NATIVE`，预装 C++ 集成检查使用 `OHOS_HOST_CXX_BIN`。模拟设备测试默认用当前解释器，可用 `PORTS_TEST_PYTHON` 指定带 pip 的 CPython 3.12。缺少可选输入而跳过的用例不能视为已验证。

## 待办

`tools/accept.py` 与 `tests/test_accept.py` 的进行中事项，供后续会话接手；每次真机运行后更新。

- **已完成（待真机复核）**：`--rounds N`（整数且不小于 2，缺省 2），`round-1` 为基准，其余各轮与基准逐项比较签名前/签名后 wheel 的 SHA-256 及 `runtime`、`native`、`patches` 记录；报告 schema `accept/v2`，顶层 `summary` 为可直接摘录的简表，`comparison.rounds.<轮次>` 给出每轮相对基准的结论与差异层级。
- **已完成（待真机复核）**：`inspect_wheel()` 用归档中真实的 `<包名>-<版本>.dist-info/RECORD` 路径，`RECORD` 校验改为对成员原始字节计算摘要与长度（此前对十六进制摘要字符串二次哈希，导致真机 aiocsv、acefile 构建成功后门禁抛 `TypeError`）；无 `RECORD` 时明确报 `GateError`，不再有裸 `next()`。`sha256()` 只接受字节，传入 `str` 立即报错。
- **已完成（待真机复核）**：顶层入口对任何未预期异常都写入失败报告并以非零退出：`write_report()` 序列化失败时退化为最小失败报告；`main()` 在输出目录无法创建时写入系统临时目录下的 `accept-blocked-*`。
- **已完成（待真机复核）**：测试夹具不再整体替换 `sys.flags`、`os.environ`（整体替换会破坏标准库导入，表现为 `TypeError: '>=' not supported between instances of 'Mock' and 'int'`）；改为直接断言 `python -I` 前提并用 `mock.patch.dict` 覆盖环境变量。`environment_evidence()` 拆出 `tool_versions()`，只调用 `importlib.metadata.version()`。
- 原生模式的工具链输入变量是 `OHOS_NATIVE_LLVM`（SDK 的 `openharmony/native/llvm` 目录，缺省从 `PATH` 找）、`OHOS_NATIVE_SYSROOT`（可选，缺省取 llvm 目录旁的 `sysroot`）、`OHOS_NATIVE_LIBPYTHON`（可选，缺省取当前解释器目录下的 `libpython3.12.so.1.0`）；`OHOS_NATIVE` 只属于 `cross` 模式。
- **待真机核对**：真实 `local-summary.json` 的 `native_tests`、`tested_wheel`、`tested_sha256`、`signing_status` 字段与门禁断言一致；`finalize_native(wheel, port, sign=True)` 签名适配完成后自签副本才会产生；执行器内部若重建环境，是否仍透传本工具注入的 `PYTHONHASHSEED`、`LC_ALL`、`TZ`。
- **待真机复核**：`tests/test_accept.py` 当前 48 个用例，全部使用合成 wheel 与 mock 子进程，需在真机以 `python -I -m unittest discover -s tests -p test_accept.py` 重跑。
