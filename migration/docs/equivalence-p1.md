# P1 包的新旧等价性分析

> 路径约定：命令一律从 `migration/` 根目录执行。迁移工程自带的工具写作 `tools/<名称>.py`；正式仓的工具和入口写作 `"$REPO/…"`，`REPO` 是正式仓根目录。引用源码位置时，`archives/`、`builders/` 和 `tools/sign_wheel.py` 相对[正式配方仓](../../ohos-pypi-port/README.md)，转换、比较、历史回归和基线夹具相对[迁移工程](../README.md)。历史证据的 `out/` 相对工作区根目录。

本文比较四个 P1 包（abess 0.4.11、arc4 0.5.0、orjson 3.13.0、numpy 2.3.3）的旧 GitCode 构建方式与当前公共执行器的差异，并以 typing-extensions 4.16.0 作为不构建的对照组。规程和判定规则见[新旧构建等价性总审](build-equivalence.md)。

依据来自旧仓和 PR diff、`archives/` 下的配方以及 `builders/` 中的执行器。四个包都没有在鸿蒙 PC 上完成过构建或对照，以下结论都是“未验证”，不是“通过”。

**占位符说明**：文中的 `<OHOS_TARGET>` 代表鸿蒙目标三元组（旧脚本和执行器使用的写法不同，这里统一用同一个占位），`<OHOS_EXT_SUFFIX>` 代表扩展名后缀，`<旧运行时路径>` 代表旧清单记录的个人运行时路径。它们只是语义占位，真实取值见 `builders/core/runtime.py` 和对应的旧 PR；本文不伪造，也不改写正式 ABI。

## 一、旧预期产物与新侧状态

“旧预期”是旧清单 `expected_artifact` 冻结的 wheel 及其摘要。

| 包 | 旧预期 wheel | 旧预期摘要（来源） | 新侧目标产物 | 状态 |
|---|---|---|---|---|
| abess 0.4.11 | `abess-0.4.11-cp312-cp312-ohos_aarch64.whl` | `78e080684a386f9d…`（旧仓清单第 381 行） | 尚未在鸿蒙 PC 上生成，摘要未比 | 未验证 |
| arc4 0.5.0 | `arc4-0.5.0-cp312-cp312-ohos_aarch64.whl` | `ccc5e1f741d358ff…`（[旧 PR #1 diff](https://gitcode.com/ohos-pc-tpc-python/arc4/pull/1.diff) 中清单第 309 行） | 尚未在鸿蒙 PC 上生成，摘要未比 | 未验证 |
| orjson 3.13.0 | `orjson-3.13.0-cp312-cp312-ohos_aarch64.whl` | `4f0b91e5782f0035…`（[旧 PR #6 diff](https://gitcode.com/ohos-pc-tpc-python/orjson/pull/6.diff) 中清单的 `expected_artifact`） | 尚未产出目标产物 | 无可比对象 |
| numpy 2.3.3 | `numpy-2.3.3-cp312-cp312-ohos_aarch64.whl` | `fab3bdf91c9d6df4…`（[旧 PR #1 diff](https://gitcode.com/ohos-pc-tpc-python/numpy/pull/1.diff) 中清单第 306 行） | 未构建 | 阻塞 |
| typing-extensions 4.16.0 | 不适用（compat，不构建） | 上游 wheel 摘要 `481caa481374e813…`，与旧 aiocsv 清单锁定的依赖摘要相同 | 不构建 | 对照组 |

四个包的旧 wheel 文件都没有取得，旧件的签名阶段无法用文件确认。旧脚本都是就地签名，旧预期摘要对应的应是签名后的阶段。

## 二、abess 0.4.11：OpenMP 由动态改为静态链接

**旧侧**（旧仓 `ohos-pc-tpc-python/abess`，提交 `f97fc086…`，2026-12-01）：

- `build/manifest.yaml`：后端 setuptools；`cc: clang`、`cxx: clang++`（第 43–44 行）；`CFLAGS`、`CXXFLAGS` 为 `-fPIC -O2`（第 231–232 行）；`LDFLAGS` 为 `-L<旧运行时路径>`（第 234 行，旧运行时的库目录，属于设备上的个人路径）；`patches_applied: []`（第 45 行）。
- 旧脚本内嵌的参考记录显示，扩展 `pybind_cabess` 依赖三个库：`libpython3.12.so.1.0`、`libomp-e7e4fe00.so`、`libc.so`，并带有指向 `$ORIGIN/abess.libs` 的 RPATH（`build/build.sh` 第 2215–2222 行）。OpenMP 运行库作为单独成员 `abess.libs/libomp-e7e4fe00.so` 随包分发（第 2438 行）。
- CMake 取自设备路径 `/data/service/hnp/cmake.org/cmake_4.1.2/bin/cmake`（第 7225–7229 行）。
- 构建依赖全部锁定到精确版本，例如 setuptools 84.2.1、build 1.6.1、pybind11 2.13.6、cmake 3.31.1、numpy 2.5.4。
- 需要注意：本地留存的 `build/build.sh` 实算摘要以 `971b2ddf` 开头，与清单记录的 `build_sh_sha256`（以 `c4a8d9b6` 开头）不一致。上述行号只对应留存的那份脚本。

**新侧**（`archives/a/abess/0.4.11/port.json`）：

- 后端 setuptools，一个补丁 `patches/0001-ohos-cmake.patch`。构建依赖是范围约束：`pybind11>=2.8.0,<3`、`cmake>=3.12,<4`、`numpy>=1.20` 等。
- 补丁把 C++ 标准库设为 `c++_static`（补丁第 10 行），加入 `-fopenmp`（第 63 行），并直接链接 SDK 的 `libomp.a`（第 65 行）。
- 配方的 `notes` 说明：交叉分支使用 SDK 的静态 OpenMP，Python 符号由加载扩展的解释器解析，不再显式链接 libpython。
- 执行器为交叉构建设置编译器变量：`CC=<SDK>/llvm/bin/clang --target=<OHOS_TARGET> --sysroot=<SDK>/sysroot`，以及 `LDSHARED`、`AR`、`CPPFLAGS` 和扩展名后缀（`builders/core/runtime.py` 第 161 行起）。

**差异**：

- OpenMP 从随包的动态库变为静态链接进扩展，`abess.libs/` 目录不再需要。
- `libpython3.12.so.1.0` 从显式依赖变为不在依赖列表中；C++ 运行库改为静态。
- 构建依赖从锁定版本变为范围约束，构建工具的实际版本不保证与旧环境相同。
- CMake 和编译器的来源不同。

这些差异会改变产物的结构和大小，需要取得旧件做成员和 ELF 比对，并在鸿蒙 PC 上验证功能，不能仅凭解释放行。

**测试**：新侧声明了 `python tests/test_abess.py`，在鸿蒙 PC 上尚未运行。

## 三、arc4 0.5.0：不再补入额外文件

**旧侧**（[旧 PR #1 diff](https://gitcode.com/ohos-pc-tpc-python/arc4/pull/1.diff)）：

- diff 含四个文件：`NOTICE.md`（blob `443b0999…`）、`README.md`（blob `c025a756…` 改为 `33e5e9c7…`）、`build/build.sh`（新增，blob `230b27c024b4f61ac5ad04ffc6afa36cbc23cf22`）、`build/manifest.yaml`（新增，blob `2f60a87c9cb8f02910fe7396033d4183663a05ac`）。
- 清单：`build_date` 为 2026-12-15（第 5 行）；后端 setuptools（第 43 行）；`cc: clang`、`cxx: clang++`（第 54–55 行）；`patches_applied: []`（第 56 行）；`CFLAGS`、`CXXFLAGS` 为 `-fPIC -O2`（第 162–163 行）；`LDFLAGS` 为设备路径（第 165 行）；编译器为 clang 15.0.4（第 214 行）；`native_libraries` 为空（第 310 行）。
- 脚本：构建依赖锁定为 `pyproject-hooks==1.3.3 build==1.6.1 setuptools==84.2.1 packaging==26.4 wheel==0.48.0 meson==1.12.1`（第 69 行）；参考记录中的扩展成员是 `arc4<OHOS_EXT_SUFFIX>`（第 2731 行）；用 patchelf 修正依赖和 RPATH（第 1726、1733 行）；就地自签（第 2489、2495 行）。
- 配方 `notes` 说明：旧清单的源码摘要与 PyPI 一致，没有应用补丁；旧清单向源码树补入了文档、测试和 CI 文件。

**新侧**（`archives/a/arc4/0.5.0/`）：只有 `port.json` 和 `tests/`，没有 `build/build.json`，不做任何文件补入；后端 setuptools；构建依赖 `setuptools>=40.8.0`、`wheel`；功能测试取自 README 的用法示例。

**差异**：旧侧补入了一批非源码文件，新侧没有；两边 wheel 的扩展成员名相同。构建依赖由锁定版本变为范围约束。这些文件是否进入了旧 wheel，需要取得旧件后用成员比较确认。

## 四、orjson 3.13.0 与 numpy 2.3.3

### orjson 3.13.0：尚未产出目标产物

**旧侧**（[旧 PR #6 diff](https://gitcode.com/ohos-pc-tpc-python/orjson/pull/6.diff)）：

- 后端 maturin，没有应用补丁；`build_date` 为 2026-11-03。
- 清单记录的工具：rustc 和 cargo 1.95.0（位于旧运行时的安装目录 `<旧运行时路径>`）、clang 15.0.4、maturin 1.14.1。
- 旧脚本把 maturin 1.14.1 的 OHOS 版本作为二进制随仓库携带，目标三元组是 `<OHOS_TARGET>`，用 patchelf 修正原生库的依赖和 RPATH，再用 `binary-sign-tool` 就地自签。

**新侧**（`archives/o/orjson/3.13.0/port.json`）：后端 maturin；构建依赖 `maturin>=1,<2`；环境变量 `CARGO_NET_OFFLINE=true`；构建参数 `--frozen`。Rust 工具链由 `builders/profiles/orjson/install.py` 放入依赖缓存。

**差异**：maturin 和 Rust 的来源不同（旧侧为随仓库携带的 OHOS 版本，新侧为构建环境中的版本）。新侧还没有目标产物，所以没有可比对象。

### numpy 2.3.3：被阻塞，未构建

**旧侧**（[旧 PR #1 diff](https://gitcode.com/ohos-pc-tpc-python/numpy/pull/1.diff)）：

- diff 含五个文件，其中 `build/build.sh`（blob `9476d7cad940693d6659f47e0eff53275987dbe3`）、`build/manifest.yaml`（blob `af272fb9a57ec8be5ec025864c8a8bb715a13e8a`）和 `sources/numpy-build-provenance.json`（blob `17f8298554b8f33ca9a1530323182bae81d32f36`）为新增。
- 清单：后端 meson-python（第 20 行）；`patches_applied: []`（第 34 行）；冻结说明为“不测试；Python 主包不安装环境或 wheel”（第 49 行）；依赖含 meson 和 cython（第 62、64 行）；原生库引用 `libscipy_openblas64_.so`（第 112 行）；工具链含 flang 20.1.0、cmake 4.1.2、clang 15.0.4。
- 脚本：`CONAN_REFS` 为 `openblas/0.3.34#84bc6f3e3867a526b450df9520f0026f`（第 64 行）；参考记录列出的扩展成员包括 `numpy/_core/_multiarray_umath<OHOS_EXT_SUFFIX>` 等（第 2848–3520 行）；用 patchelf 修正依赖和 RPATH（第 1189、1200 行）；就地自签（第 1894、1900 行）。

**新侧**（`archives/n/numpy/2.3.3/port.json`）：`blockers` 列出两个阻塞项，执行器遇到阻塞项会直接拒绝（`builders/core/executor.py` 第 64 行）：

1. 旧清单固定的 Conan OpenBLAS 原生依赖尚未接入，需要核实 OHOS 目标库、BLAS 别名和运行时链接。
2. 旧脚本为原生构建配置 `native.ini` 中的 Cython，并依据 `sources/numpy-build-provenance.json` 还原生成配置；这些步骤还没有转成可验证的 Meson 交叉配置。

此外，配方声明了 `requirements.host: openblas/0.3.34`，而执行器不支持 Conan 原生依赖；后端 meson-python 目前也只接受 host 模式（`builders/backends/pep517.py` 第 38–42 行）。旧侧的 Conan 引用与配方里记录的一致。进入构建前要先确认的事项见 [P1.1 目标输入](../../ohos-pypi-port/docs/p1-target-inputs.md)。

## 五、对照组：typing-extensions 4.16.0

它是 compat 配方，直接安装上游的纯 Python wheel（`typing_extensions-4.16.0-py3-none-any.whl`，摘要 `481caa481374e813…`），不构建、不签名。这个摘要与旧 aiocsv 清单里锁定的 typing-extensions 依赖摘要相同，说明输入与旧环境一致。它用于确认“只验证上游 wheel”的流程不需要编译器参与，不属于构建等价性的比较对象。

## 六、命令与签名的对照

| 包 | 旧脚本 | 新执行器 |
|---|---|---|
| abess | setuptools 加 CMake，CMake 取自设备路径（`build/build.sh` 第 7225–7229 行）；编译器为设备上的 `clang`、`clang++` | `python -I -m build --wheel --no-isolation`（`builders/backends/pep517.py` 第 82 行），交叉编译变量见 `builders/core/runtime.py` 第 161 行起 |
| arc4 | setuptools，依赖锁定为 setuptools 84.2.1、build 1.6.1 等（第 69 行） | 同上；无补丁、无额外资源 |
| orjson | maturin 1.14.1（随仓库携带的 OHOS 版本），目标 `<OHOS_TARGET>` | `python -I -m build --wheel --no-isolation`，由 maturin 后端执行，参数 `--frozen`，环境变量 `CARGO_NET_OFFLINE=true` |
| numpy | meson-python 加 Cython；Conan 引用 `openblas/0.3.34`（第 64 行） | 未执行；meson-python 后端目前只接受 host 模式 |

**签名**：旧脚本在设备上用 `binary-sign-tool` 就地签名，先尝试 `sign -selfSign 1`，失败再用 `sign -mode localSign -selfSign 1`（abess 旧脚本第 1894、1900 行）。新侧由 `tools/sign_wheel.py` 调用 SDK 的同名工具（第 71 行），只对副本签名并保存到 `dist-signed/`，原件不动，然后重建 `RECORD`。两边都是开发自签，但工具来源、运行位置和产物组织方式都不同。

## 七、结论与放行条件

按总审规程衡量：

- 第 1 步（原始摘要）：四个包的旧预期摘要都已查明，但新侧都没有在鸿蒙 PC 上生成的目标产物，摘要比较未做。
- 第 2、3 步（成员和 ELF）：四包都因缺旧件本体未做。
- 第 4 步（功能测试）：四包都未在鸿蒙 PC 上执行。
- 第 5 步（签名）：四包都没有经鸿蒙 PC 流程产出的目标件。

因此四个包都处于“未验证”状态，都不能发布。核心包 APSW 的交付集合已经修复，修复前后的对照记录在 [equivalence-core.md](equivalence-core.md)，不影响本文四个包的结论。放行条件是：在鸿蒙 PC 上原生构建出目标产物，取得旧件，按总审规程完成五步比对且没有未解释的差异，并通过功能测试。在此之前：

- abess 的 OpenMP 静态链接是最明确的结构性差异，必须取得旧件做成员和 ELF 比对。
- arc4 需要取得旧件，确认补入文件是否影响成员清单。
- orjson 需要先产出目标产物。
- numpy 需要先解决两个阻塞项。
