# NumPy 与 orjson 的目标构建输入与验收

工程的主工作平台是**鸿蒙 PC**。本页说明 NumPy 2.3.3 和 orjson 3.13.0 在目标构建前必须备齐的输入，以及验收方法。**两者都还没有通过本工程的目标构建，也都没有鸿蒙 PC 原生构建或目标功能测试的结果。** 详见[鸿蒙 PC 原生接入工程要求](platform-transition.md)和[工程指南](engineering-guide.md)。

**占位符说明**：文中的 `<OHOS_TARGET>` 代表鸿蒙目标三元组，`<OHOS_EXT_SUFFIX>` 代表扩展名后缀。它们只是语义占位，真实取值见 `builders/core/runtime.py`；本文不伪造，也不改写正式 ABI。

## 模式与结论边界

| 模式 | 含义 | 结论边界 |
|---|---|---|
| `host` | 在构建环境内安装并运行测试 | 只说明包能在构建环境里工作，不产出目标件。 |
| `cross` | 用 SDK 交叉编译，产出 OHOS AArch64 目标件 | 需要目标 SDK 和目标 CPython 头文件；版本以 SDK 和头文件为准。交叉产物和开发自签都不证明原生通过。 |
| `native` | 在鸿蒙 PC 本机准备依赖、编译、安装和测试 | 仅限鸿蒙 PC 原生环境，细节见[构建流程、原生签名与验收门禁](build-and-signing.md)。目前原生路径只接入 `setuptools` 后端，orjson 的 maturin 和 NumPy 的 meson-python 构建尚未接入，接入时系统版本、API、解释器和工具仍须实测。 |

目标预检需要检查 NumPy 的 `blockers` 和 Conan `requirements.host`，以及 orjson 的 maturin 支持范围。预检阻断不等于编译失败。[PEP 517 后端](../builders/backends/pep517.py)目前只允许 setuptools 交叉构建，执行器也拒绝 `ecosystem.cross_file`。下面提到的 Meson、Cargo 参数是待验证的工具配置，不是现有 `build.py` 选项。

在仓库根目录可复查这两个预检。`BUILD_PY` 是 CPython 3.12 构建解释器，`OHOS_NATIVE` 指向 SDK 的 `openharmony/native` 目录，`OHOS_PYTHON_HEADERS` 指向含 `patchlevel.h`、`Python.h` 和 `pyconfig.h` 的目标头文件目录。逐条运行并查看错误原因，不能仅凭退出码确认阻断项。

```bash
"$BUILD_PY" -I -B builders/build.py --package numpy --version 2.3.3 --mode cross --plan \
    --sdk "$OHOS_NATIVE" --headers "$OHOS_PYTHON_HEADERS"
"$BUILD_PY" -I -B builders/build.py --package orjson --version 3.13.0 --mode cross --plan \
    --sdk "$OHOS_NATIVE" --headers "$OHOS_PYTHON_HEADERS"
```

## 主源码

独立源码缓存的布局是 `$SOURCE_CACHE/<sha256>/data`，只存原始 sdist。单包构建器读取 `<out>/cache/<sha256>/data`，须按该层级预置，不能直接把缓存根当作 `--out`。[两包批处理工具](../tools/run_profiles.py)接受 `--offline --source-cache "$SOURCE_CACHE"`，只为 abess 和 orjson 准备所需源码，另需 `--cache` 指定依赖缓存。原始源码可按摘要复用；不要把为其他平台构建的 wheel、虚拟环境或工具二进制当成鸿蒙依赖。

| 配方 | SHA-256 | 字节 |
| --- | --- | ---: |
| [abess 0.4.11](../archives/a/abess/0.4.11/port.json) | `bcd237cfaa51dc1593484b2b2c15bf621524291a59c628d8ea6bbd11a09f74a6` | 1514941 |
| [orjson 3.13.0](../archives/o/orjson/3.13.0/port.json) | `d1de5eb04485110c5da4c657e49168995d55e076b1ce60f1a042e254f4186c4f` | 2732604 |
| [arc4 0.5.0](../archives/a/arc4/0.5.0/port.json) | `259d4e505766639b7245d7199f3b4e72134d7adf20196820ffd3015954d85955` | 6576 |

## NumPy 2.3.3：先确认 BLAS ABI，再接入 Meson

- **源码要求**：[配方](../archives/n/numpy/2.3.3/port.json) 使用固定 sdist，无源码补丁。`pyproject.toml` 要求 `meson-python>=0.15.0`、`Cython>=3.0.6`，指定随包 Meson **1.8.3**。
- **必须补齐**：取得 `openblas/0.3.34#84bc6f3e3867a526b450df9520f0026f` 对应的 OHOS 二进制包，固定包 ID、修订与摘要，备齐头文件、链接库及目标搜索路径。不能凭库文件别名认定等价，须核对整数宽度、符号后缀、SONAME 和导出符号。按目标链接结果提供对应运行库，或证明不需要。
- **鸿蒙 PC 原生**：先取得可在该机运行的 CPython、Cython、Ninja、Meson 及 C/C++ 编译器，通过 `native.ini`指定本机 Cython，核对实际调用版本。用本机 Python 开发文件和同 ABI 的 OpenBLAS 做编译、链接、运行探针；确认 Conan 包和生成配置后再处理阻断项。不要为满足现有交叉构建的假设伪造原生构建参数。
- **交叉构建**：在构建机上运行的 Cython、Ninja 要与 Meson cross file 描述的目标 Clang/Clang++ 参数、sysroot、Python 和 BLAS 分开配置；目标探针不能在构建机上直接运行。
- **验收**：保留实际构建配置，不把其他环境的绝对路径回填到 `numpy/__config__.py`。设置 `-Dallow-noblas=false`，核查 Meson 日志与链接记录确实命中预期的 BLAS/LAPACK，核查 `numpy.libs` 或目标运行时能解析动态依赖。随后在目标环境执行 [test_numpy.py](../archives/n/numpy/2.3.3/tests/test_numpy.py)，验证原生模块、广播、求解及矩阵乘法；仅数值正确不能证明使用了指定的 BLAS。

## orjson 3.13.0：先补 Rust 目标标准库和 PyO3 配置

- **源码要求**：[配方](../archives/o/orjson/3.13.0/port.json)对应 sdist 要求 Rust ≥1.95、`maturin>=1,<2`。已核对 `Cargo.lock` 与 `include/cargo` 的 22 个外部依赖及 1130 份文件校验值，包括 `pyo3-ffi`/`pyo3-build-config` 0.29.3、`cc` 1.6.0；`build.rs` 编译随包的 yyjson 0.12.0。可离线复用源码与锁文件。
- **鸿蒙 PC 原生**：须有能在 OHOS AArch64 本机运行的 rustc/Cargo、maturin、Clang 和匹配的 Rust 标准库。核对 `rustc -vV` 的 host、`rustc --print target-libdir` 的内容、CPython 的 `sysconfig` 和实际 PyO3 配置；本机编译并加载最小扩展后，再验证整包。为其他平台构建的工具链不能在目标机上运行，只安装目标标准库也不会得到原生编译器。
- **交叉构建必须补齐**：按 [Rust 1.95.0 发布清单](https://static.rust-lang.org/dist/channel-rust-1.95.0.toml) 取得 OHOS 目标的标准库包 `rust-std`（目标名即 `<OHOS_TARGET>` 的真实值），其 SHA-256 为 `b0db83f71e055acd6b54376262ed13e2dd50d4862b9364a5469885800ee1076a`，尚未下载。为 Cargo 链接器和 `cc` 指定 OHOS SDK Clang、`--target=<OHOS_TARGET>`、sysroot 与 LLVM ar；向 maturin/PyO3 提供可追溯的目标 CPython 3.12 sysconfig 或等价配置，若需显式链接则提供匹配的目标 libpython。现有头文件不能替代上述输入，SDK 内附带的 Python 也不能当作目标库。
- **验收**：交叉构建时先确认 `rustc --print target-libdir --target <OHOS_TARGET>` 对应的目录里确有 `libstd`，再以断网方式用 `--frozen --target <OHOS_TARGET>` 构建；原生构建时使用已核实的本机目标和冻结依赖。两者都留存 Rust 与 yyjson 的目标编译和链接记录。不能把为其他平台构建的 wheel 改名交付。随后在目标环境执行 [test_orjson.py](../archives/o/orjson/3.13.0/tests/test_orjson.py)，验证原生入口、序列化往返与无效输入处理。

## 共同验收边界

交叉构建通过，不等于鸿蒙 PC 原生构建成功，两者分别验收。两个交叉构建计划都要在输入和后端就绪后重新预检，再从源码实际构建。两者的原生构建尚未接入：原生路径目前只支持 `setuptools` 配方，maturin 和 meson-python 还须接入执行器、隔离和测试，并记录本机运行时及实测加载结果。

对当前的 CPython 3.12 / OHOS AArch64 目标，要求 wheel 内外标签都是 `cp312-cp312-ohos_aarch64`，扩展后缀为 `<OHOS_EXT_SUFFIX>`，`RECORD` 和全部 ELF 通过审计。另用 `llvm-readelf -h -d -V` 检查 ELF64 小端 AArch64、`NEEDED`、搜索路径和符号版本，排除对构建机上库的依赖和构建机的绝对路径。架构相同不能证明 OHOS ABI；构建环境内的测试、改标签和开发自签都不能替代目标运行验证。
