# 四个核心包的新旧构建等价性审查

> 路径约定：命令一律从 `migration/` 根目录执行。迁移工程自带的工具写作 `tools/<名称>.py`；正式仓的工具和入口写作 `"$REPO/…"`，`REPO` 是正式仓根目录。引用源码位置时，`archives/`、`builders/` 和 `tools/sign_wheel.py` 相对[正式配方仓](../../ohos-pypi-port/README.md)，转换、比较、历史回归和基线夹具相对[迁移工程](../README.md)。历史证据的 `out/` 相对工作区根目录。

[返回新旧构建等价性总审](build-equivalence.md)

**四包均未达到“鸿蒙 PC 原生构建结果不变”的放行条件。** 目标交付 Wheel 使用的 sdist 与旧清单一致，但整包 SHA-256 均不等于旧 `expected_artifact`。新执行器有两种交叉构建状态，结论必须分开看：

- **普通交叉构建**（不给出 `--target-libpython`）不链接目标 libpython。9 个共有 ELF 都只依赖 `libc.so`，`.text` 都与旧记录不同。
- **严格链接重建**（显式给出 `--target-libpython`，目标运行库通过静态核对）后，9 个共有 ELF 的 `DT_NEEDED` 与各自旧 PR 模板逐项相同，均为 `libpython3.12.so.1.0` 和 `libc.so`，没有搜索路径。3 个 ELF 的 `.text` 与旧记录相同，6 个仍不同。

两种状态下整包摘要、ELF 成员全文和签名都不相同，也都没有在目标机上安装或运行。本文不声称字节一致或真机通过。逐项对照保存在 `out/equivalence/final-review/summary.json`。

**APSW 的交付集合已经修复。** 修复前的产物有 94 个成员、59 个 ELF；修复后的产物恢复为旧模板的 38 个成员、3 个 ELF，路径集合与旧模板完全相同，不再包含 SQLAR 工具。严格链接重建后，`apsw/__init__` 和 `apsw/sqlite_extra_binaries/testextension.so` 的 `.text` 与旧记录相同，`apsw/_unicode` 的 `.text` 不同。本文把修复前的状态记为历史，不再作为当前配方的结果。

下表的“普通构建”和“严格重建”都是工程交叉构建的开发自签副本，摘要为整包 SHA-256 前 8 位。“严格重建”一列只比较 `DT_NEEDED` 和 `.text`，不代表成员全文相同。

| 包 / 旧 PR | 已核对一致 | 普通构建：与旧记录的差异 | 严格重建：与旧记录的对照 | 未验证 |
| --- | --- | --- | --- | --- |
| [aiocsv 1.4.1 #1](https://gitcode.com/ohos-pc-tpc-python/aiocsv/pull/1.diff) | 无补丁；14 个成员路径、1 个 ELF 路径相同 | 旧 `4b2d1270…` → `9cd7273c…`；ELF 仅依赖 `libc.so`，解析器代码节不同 | `0f290612…`；`DT_NEEDED` 相同；解析器代码节不同 | 目标异步解析 |
| [acefile 0.6.14 #1](https://gitcode.com/ohos-pc-tpc-python/acefile/pull/1.diff) | 1 个同内容补丁；8 个成员、1 个 ELF 路径相同 | 旧 `97e073fb…` → `f0b31af8…`；ELF 仅依赖 `libc.so`，位流扩展代码节不同 | `ca59bc0e…`；`DT_NEEDED` 相同；位流扩展代码节相同 | 目标读档与解压 |
| [aiohttp 3.13.1 #2](https://gitcode.com/ohos-pc-tpc-python/aiohttp/pull/2.diff) | 29 个补入文件；82 个成员、4 个 ELF 路径相同 | 旧 `a72213aa…` → `33d003c7…`；4 个 ELF 仅依赖 `libc.so`，代码节不同 | `33facbb7…`；4 个 ELF 的 `DT_NEEDED` 相同；4 个代码节不同 | 目标解析与依赖兼容 |
| [APSW 3.53.4.0 #1](https://gitcode.com/ohos-pc-tpc-python/apsw/pull/1.diff) | 前 8 个补丁按序逐字节相同；修复后 38 个成员、3 个 ELF 的路径集合与旧模板相同，33 个非 ELF 成员内容相同 | 旧 `fb743a17…` → 修复前 `82a0514b…`（94 个成员、59 个 ELF）→ 修复后 `b7b3c021…`（38 个成员、3 个 ELF）；ELF 仅依赖 `libc.so`，3 个代码节不同 | `48b26808…`（38 个成员、3 个 ELF）；3 个 ELF 的 `DT_NEEDED` 相同；`apsw/__init__` 和 `testextension.so` 的代码节相同，`apsw/_unicode` 不同 | 目标 SQLite 特性与扩展 |

旧 `expected_artifact` 对应的 Wheel 实物未取得。旧参考来自指定 PR 的清单、脚本和内嵌制品记录；新参考是工程构建的鸿蒙目标 Wheel。另取回了四份当前发布件，见“已取回的发布件”一节，它们的摘要都不等于旧 `expected_artifact`。本文对比的是构建输入与制品，不是鸿蒙 PC 同机原生验证报告。

## 证据定位

下文 `S` 指各包旧 `build/build.sh`，`M` 指旧 `build/manifest.yaml`。行号按文件自身 LF 计数，不是 `.diff` 行号。由上表 PR 的 `index` 核对新侧 Git blob；三份克隆的 S/M 与 PR 对象一致，acefile 从新增文件的 diff 还原字节并核对 blob。四份 S 的实算 SHA-256 均与 M 的 `build_sh_sha256` 相符。

| 包 | 克隆提交或取证入口 | S blob / M blob | S 摘要在 M 的行号；S 内嵌 wheel 清单范围 |
| --- | --- | --- | --- |
| aiocsv | `275cb53525b85d2cfa379ee773d1fd2eea4ffd9e` | `e96cf8f0f3c550101100834a8d364ffe931db029` / `3e00cc217862c2bf06c57730a84ea140c8159948` | M42；S2504–3017 |
| acefile | PR #1 diff 208、5315 行起；未据此推断提交号 | `5b55ef789fb46bce7f48499fe00d96092d1c7c3d` / `f522cb535a11811ddb3b41a074e9ed84d42aeb15` | M253；S1688–1996 |
| aiohttp | `961c3c42228a1cd4749ffab9556fb4251c489e82`，不是 #1 的 3.11.11 | `3f09088eed35a4ec40100b05964d5385194435c3` / `74a4529175bbbda5aed9f23e7c00a1e8c805ce0d` | M61；S2547–5378 |
| APSW | `a70bf3534736d6cfdbd7d1b56014d3763ff728bd` | `b723be9462b85ffcfffb7f01a78c382f82fc60e7` / `dc9695aa28adeef66c2bfd03b6d5e757ae673aa8` | M271；S2504–3879 |

新侧以配方、公共执行器及目标制品为依据。下文 `X` 后的数字是相应包交叉构建日志 `cross-<包名>.log` 的行号，用于定位编译、链接和签名命令。

## 鸿蒙目标 Wheel 的 SHA-256

旧值取自 M 的 `replay.expected_artifact.sha256`，并核对 S 的 `EXPECTED_WHEEL_SHA256`。新值由文件重算，分为普通构建和严格链接重建两种状态，每种各列未签原件与同名开发自签副本。普通构建的副本与此前目标交付文件及 `SHA256SUMS` 一致；严格重建的副本是本次逐项对照所用的新件。文件名均为 `<包名>-<版本>-cp312-cp312-ohos_aarch64.whl`。所有新值都与旧预期值不同。

| 包 / 证据 | 阶段 | SHA-256 |
| --- | --- | --- |
| aiocsv M106–109、S43–44 | 旧 expected | `4b2d12707940f123810e127e15f52c09fe190db1d11b08150d54ef1e37e78fde` |
| aiocsv | 普通构建未签 | `3c04bf4c990c09039b1875d948891e4fa400e66c5d59fd38c137b0236e371a13` |
| aiocsv | 普通构建自签副本 | `9cd7273c3129fb498fe038977fef5c8c4ddcd70d31ba1f7a43f8da150b21fc3e` |
| aiocsv | 严格重建未签 | `98da8a0099ad361bfaefeca7fd4942325dc2ef76ca819c00dafbaed2a3b61135` |
| aiocsv | 严格重建自签副本 | `0f2906123d4eca7f87b20ea60d8604cc920967a38239294a5ca616418379973f` |
| acefile M244–247、S31–32 | 旧 expected | `97e073fbdb3424a28591a00e806ac7bd3afc248b7431020bcefb0d6dc2023425` |
| acefile | 普通构建未签 | `c03db6b0590a94806fb5561f3f67006b558acf974ad411da6404d2c0460a47ee` |
| acefile | 普通构建自签副本 | `f0b31af887d9f11fb1e80bc2d944f815ed3f715cd703a7f201387bcef181f135` |
| acefile | 严格重建未签 | `a6da571c1564beb99c488632d303335104858d07032a3a1f1f51f661ef516466` |
| acefile | 严格重建自签副本 | `ca59bc0e5452476dc5d607336e9b95f06b96d67e5d9b19e62736bc560253e9af` |
| aiohttp M688–691、S44–45 | 旧 expected | `a72213aa74e6284b4f0a260ccd5e0da221ea43733e0149ba76fd2998aa318e09` |
| aiohttp | 普通构建未签 | `d50e1aeeb78df1043aa3f11df1c0ab1c00280e0622c6c4a52b1c5e60c14181c2` |
| aiohttp | 普通构建自签副本 | `33d003c79587c140000e25c32ba5d93a238992e4cb6ad56f061f167e3c286fdc` |
| aiohttp | 严格重建未签 | `3749a309a3b2085cb30051af84e2892ea88957196b69534022d6f8d85ec8fc31` |
| aiohttp | 严格重建自签副本 | `33facbb7f853135d948e99f64af372c6f1d00358cff9507c878a8288c33051d9` |
| APSW M261–264、S43–44 | 旧 expected | `fb743a17a0c59ab72060421c896e926826240d050c04589e54c621f47c0f440c` |
| APSW 修复前 | 普通构建未签 | `03558df522a8aa1e0890081aaaa7e711b7c3f1dd8a2bb2feeef0599241f2d76f` |
| APSW 修复前 | 普通构建自签副本 | `82a0514b01baf1aa675267a32afe272f01d7b57374abb4a1dcd59367fe281049` |
| APSW 修复后 | 普通构建未签 | `c314031d7b6ed70dc2d9670eb4c9d7cfe89658ad03ebe79c8aa6b6d4d42e372b` |
| APSW 修复后 | 普通构建自签副本 | `b7b3c0216d2ef75be3082aea44cc0695739c4719dc6a1e710c20544dff4caf60` |
| APSW | 严格重建未签 | `6432c603095cac1bfe5de1ca123c379ef51be0730bc273acd7add8c95d0f7e7f` |
| APSW | 严格重建自签副本 | `48b26808a2312743d1d81666704163eb08b8b9eb3de8da5ec218a2c5b471bc05` |

### 已取回的发布件

四份发布件保存在 `out/equivalence/reference/<包名>/` 下，文件名与目标 Wheel 相同。逐一重算 SHA-256 后，四份都不等于旧 `expected_artifact`，所以它们是另一种产物，不能当作旧基准。

| 包 | 发布件 SHA-256 | 旧 expected |
| --- | --- | --- |
| aiocsv | `af7cf02826473089f329a30d91940968d6b1333ffcddccb4336793d30cd7e61c` | `4b2d1270…`，不同 |
| acefile | `fbfa4917fa45579d1ae9aa0e18f37b6bef51a942356c6c105165c9dda027b4c2` | `97e073fb…`，不同 |
| aiohttp | `01564ae6264ea7573b385e287709c92e33505dfa6a0a938b977fcc17af0ca413` | `a72213aa…`，不同 |
| APSW | `5cb7758306d707cb4ae94183e8c8d72013da5c6a44eb33bfd3b8900f0d691b1c` | `fb743a17…`，不同 |

APSW 发布件与旧模板、与修复后产物都不相同：它有 36 个成员，缺少 `apsw/sqlite_extra_binaries/testextension.so` 和 `apsw/tests/__init__.py`；与旧模板相比有 11 个成员内容不同，其中 9 个是测试文件、`sqlite_extra.json`、`RECORD` 和 `WHEEL`；两个 ELF 带 `$ORIGIN` 搜索路径，显式依赖 `libpython3.12.so.1.0`，带有 `.codesign` 节；`WHEEL` 的生成器是 setuptools 84.0.0。

## 命令与工具链

旧列摘自各包 S 的调用点。新列按工程入口和执行器的实际参数展开，不存在每包独立的等价 shell。`PY` 表示构建解释器，`REPO` 为正式仓根目录，`R` 为下文各包在正式仓内的版本目录，`OUT` 为输出根目录，`SDK` 和 `HDR` 分别为鸿蒙 native SDK 与目标 Python 头文件目录。新列命令从 `migration/` 根目录执行。

| 阶段 | 旧：鸿蒙 PC 原生回放 | 新：工程目标构建 |
| --- | --- | --- |
| 调度 | `build/build.sh` 恢复源码、依赖、头文件与 sysconfig，调用内嵌 `prepare()`、`build()` | `PY -I "$REPO/builders/build.py" "$REPO/$R" --mode cross --out OUT --sdk SDK --headers HDR --self-sign` |
| 组装 | 校验 sdist；有补丁时 `apply_patch_group` 做逆向检查、预检再 `git … apply`；各包特例见下 | `fetch → unpack → prepare_inputs`，再逐个 `git apply --no-index -p1 --directory=<相对源码目录> <补丁>` |
| 生成 wheel | `cd "$builddir"` 后 `python3 -P -m build --wheel --no-isolation` | `PY -I -m build --wheel --no-isolation --outdir <产物目录> <源码目录>`，这四包没有额外 `config_settings` |
| 自签与验收 | `sign -selfSign 1`，另有 `sign -mode localSign -selfSign 1` 回退；尝试恢复历史签名元数据、校准 METADATA、按模板规范化 ZIP/RECORD，最后比较整包摘要 | 先 `audit()`，调用 `sign_wheel()` 写副本，再 `audit()`；用 `PY -I "$REPO/tools/sign_wheel.py" <副本> --sdk "$SDK" --check` 单独复查，不恢复历史签名字节 |
| 目标验证 | 最终摘要检查不等于安装或功能测试 | `--mode cross` 不运行目标代码，`--check` 仅检查开发自签状态 |

新侧出处：[入口](../../ohos-pypi-port/builders/build.py) 60–84（65–66 拒绝 `native`）、[执行器](../../ohos-pypi-port/builders/core/executor.py) 85–109、149–196、[PEP 517](../../ohos-pypi-port/builders/backends/pep517.py) 45–59、75–88、[上下文](../../ohos-pypi-port/builders/core/context.py) 68–104、[审核](../../ohos-pypi-port/builders/common/audit.py) 90–139、[签名工具](../../ohos-pypi-port/tools/sign_wheel.py) 44–74、159–216。

| 包 | S：prepare / build 至前端 | S：环境与主调用、失败重试 | S：签名实现 / 收尾至摘要门禁 | M：环境 / 工具链 |
| --- | --- | --- | --- | --- |
| aiocsv | 8489–8521 / 8522–8631 | 9141–9179；9615–9629 | 2458–2464 / 9669–9703 | 24–42 / 145–249 |
| acefile | 4589–4621 / 4622–4731 | 4946–4982；5016–5023 | 1642–1648 / 5055–5089 | 121–138 / 139–243 |
| aiohttp | 11154–11186 / 11187–11297 | 11807–11848；12284–12298 | 2501–2507 / 12338–12372 | 34–61 / 728–846 |
| APSW | 9351–9383 / 9384–9493 | 10003–10041；10497–10511 | 2458–2464 / 10551–10585 | 138–155 / 156–260 |

**已核对一致。** 旧 M 均为 setuptools、`configure_options: []`，目标 CPython 3.12.9。新目标计划为 CPython 3.12.9、aarch64、API 26。旧 `Python.h`、`pyconfig.h` 与目标头文件的 SHA-256 一致（分别以 `729ef157f602`、`da66db86560e` 开头）。这不能证明整套解释器、SDK 或 ABI 世代一致。

**编译与链接差异。** 旧 M 固定 clang/LLD 15.0.4 和鸿蒙 Python sysconfig。S 从 `CFLAGS/CXXFLAGS=-fPIC -O2` 出发，叠加头文件与路径映射。`build()` 组装 `LDFLAGS` 时显式传入 `$_PYTHON_LIB`，默认使用 `-Wl,--no-undefined`、`-static-libstdc++`，可由环境开关调整。脚本允许失败后撤销部分参数重试，未取得旧运行日志确认实际分支。

新 [compiler_env](../../ohos-pypi-port/builders/core/runtime.py) 152–165 用 SDK clang 指定鸿蒙 ARM64 目标和 SDK sysroot，链接加 `-shared`，归档用 `llvm-ar`。传入 `-fPIC -O2`、`CPPFLAGS=-IHDR`、`OHOS_CROSS_COMPILE=1`，由 `SETUPTOOLS_EXT_SUFFIX` 指定扩展后缀。普通构建不链接 libpython；严格链接重建在显式给出 `--target-libpython` 后，把通过静态核对的目标运行库只读挂载到隔离环境的固定路径，并在 `LDFLAGS` 中加入 `-L/target-python -lpython3.12`，构建后和自签后逐个核对 ELF 的 `DT_NEEDED`。两种状态都没有复现旧 sysconfig 的其余内容和失败重试策略。

**严格重建所用运行库的来源。** 现用 `libpython3.12.so.1.0` 的 SHA-256 为 `0f987ebc912975beb1000aff3211df4df2bb3c125e8906e1a05c7df96bf7f12c`，静态核对为 AArch64 共享对象、`DT_SONAME libpython3.12.so.1.0`、只依赖 `libc.so`、`Py_Version` 为 3.12.9，与目标头文件和旧清单记录的 Python 版本一致。[来源审计](../../out/equivalence/sdk-inputs/source-audit.json)确认它与工具仓中版本化运行库归档 `python-3.12.9-ohos-aarch64.tar.gz`（SHA-256 `156af606…`）内的同名成员逐字节一致。四份旧 PR 只记录了依赖名 `libpython3.12.so.1.0`，没有记录该库文件的摘要，因此不能认定现用库与历史构建所用的库字节一致。

**依赖差异。** 旧 M 共同固定 `build 1.6.1`、`pyproject-hooks 1.3.3`、`setuptools 84.2.1`、`wheel 0.48.0`。`packaging` 在 aiocsv/APSW 为 26.3，另两包为 26.4；`meson` 在 acefile 为 1.13.1，其余为 1.12.1。Meson 出现在依赖列表不代表使用 Meson 后端。新[工程依赖](../../ohos-pypi-port/builders/requirements-pilot.txt) 2–19 声明 `build 1.3.0`、`packaging 25.0`、`pyproject-hooks 1.3.3`、`setuptools 80.9.0`、`wheel 0.45.1`，未列 meson。目标 `WHEEL` 中的 `Generator` 为 `setuptools (80.9.0)`；其余声明版本不等于实际运行依赖快照。

## 九个共有 ELF 的逐项对照

按 S 内 `member_order` 的成员名、`sha256`、`elf_needed`、`elf_section_sha256` 与新自签 Wheel 对照。下表的 `<扩展>` 省略 CPython 3.12 鸿蒙 ARM64 扩展后缀，`.text` 列为新代码节 SHA-256 前 16 位。

### 普通构建

下表是普通构建（不链接 libpython）的结果。

| S 成员起始行 | 共有成员 | 新 `.text` 前缀 | 新动态符号表中未定义的 `Py` / `_Py` 前缀符号数 |
| --- | --- | --- | ---: |
| aiocsv 2574 | `aiocsv/_parser<扩展>` | `dcdd5a45fe12f906` | 46 |
| acefile 1695 | `acebitstream<扩展>` | `3bb053d7ea3f8986` | 17 |
| aiohttp 2865 | `aiohttp/_http_parser<扩展>` | `f3e9a1c1b6870ad5` | 181 |
| aiohttp 2974 | `aiohttp/_http_writer<扩展>` | `71d240bd2edef2d9` | 103 |
| aiohttp 3238 | `aiohttp/_websocket/mask<扩展>` | `32084ff5321accee` | 94 |
| aiohttp 3440 | `aiohttp/_websocket/reader_c<扩展>` | `ab212a44d1b9bb11` | 180 |
| APSW 2512 | `apsw/__init__<扩展>` | `e67e271038b5cbc4` | 176 |
| APSW 2652 | `apsw/_unicode<扩展>` | `6f5f079a65ac9d74` | 51 |
| APSW 3133 | `apsw/sqlite_extra_binaries/testextension.so` | `98a8c6c30e37455a` | 0 |

**普通构建的已确认差异：** 9/9 的成员全文、`.text`、`.dynsym` 和 `.codesign` 摘要与旧记录不同。旧 `DT_NEEDED` 均为 `libpython3.12.so.1.0`、`libc.so`；普通构建的共有成员均仅 `libc.so`。8 个 Python 扩展有相应 `PyInit_*` 定义，但仍需加载时解析 Python 符号，不能据此判定一定成功或一定失败。`testextension.so` 是 SQLite 扩展，不以 `PyInit_*` 验收。四包 ZIP 顺序均不同；共有非 ELF 文件中仅 `WHEEL`、`RECORD` 摘要不同，`METADATA` 相同。

### 严格链接重建

严格重建的四个自签副本与旧模板、与 `tests/fixtures/historical-wheel-members.json` 的成员路径集合和 ELF 路径集合完全相同（14、8、82、38 个成员，1、1、4、3 个 ELF）。9 个 ELF 的 `DT_NEEDED` 与各自模板记录逐项相同，都是 `libpython3.12.so.1.0` 和 `libc.so`，没有搜索路径；这是逐一对照旧 PR 的 `elf_needed` 之后得出的结论，只说明依赖相同。签名前后每个 ELF 的 `.text` 不变。

| 共有成员 | 旧 `.text` 前缀 | 严格重建 `.text` 前缀 | `.text` | 除 `.text` 外仍不同的节 |
| --- | --- | --- | --- | --- |
| `aiocsv/_parser<扩展>` | `399be4b832a8c800` | `b87f5f6b58ef60cf` | 不同 | `.text`、`.rodata`、`.dynsym`、`.dynamic`、重定位、`.plt`/`.got.plt`、`.eh_frame_hdr` |
| `acebitstream<扩展>` | `9715a950d8db5cbf` | `9715a950d8db5cbf` | 相同 | `.codesign`、`.comment`、调试信息和 `.symtab` |
| `aiohttp/_http_parser<扩展>` | `3404bbcd61ae6ce1` | `752bc28963d44829` | 不同 | `.text`、`.rodata`、`.dynsym`、`.dynamic`、重定位、`.plt`/`.got.plt`、`.eh_frame_hdr` |
| `aiohttp/_http_writer<扩展>` | `dbf11a8c22f5b9eb` | `5c5bf93bee01c7a0` | 不同 | `.text`、`.rodata`、`.dynsym`、`.dynamic`、重定位、`.plt`/`.got.plt`、`.eh_frame_hdr` |
| `aiohttp/_websocket/mask<扩展>` | `d6926e2732f2513d` | `1eaff81e2b5b4993` | 不同 | `.text`、`.rodata`、`.dynsym`、`.dynamic`、重定位、`.plt`/`.got.plt`、`.eh_frame_hdr` |
| `aiohttp/_websocket/reader_c<扩展>` | `ea5cf8347f1a0161` | `51464950e9bdd347` | 不同 | `.text`、`.rodata`、`.dynsym`、`.dynamic`、重定位、`.plt`/`.got.plt`、`.eh_frame_hdr` |
| `apsw/__init__<扩展>` | `b13d1466db6a0ec8` | `b13d1466db6a0ec8` | 相同 | `.codesign`、`.comment`、调试信息和 `.symtab` |
| `apsw/_unicode<扩展>` | `908b0597755c3283` | `8acd64ca685bfceb` | 不同 | `.text`、`.rodata`、`.dynsym`、`.dynamic`、重定位、`.plt`/`.got.plt`、`.eh_frame_hdr` |
| `apsw/sqlite_extra_binaries/testextension.so` | `cfe9f2b61595d0af` | `cfe9f2b61595d0af` | 相同 | `.codesign`、`.comment`、调试信息和 `.symtab` |

**严格重建的已确认差异：** 9/9 的 ELF 成员全文摘要与旧记录不同，`.codesign` 都不同；6 个 ELF 的 `.text` 不同。`.text` 相同的 3 个 ELF，其 `.text`、`.rodata`、`.data`、`.dynamic`、`.dynsym` 和重定位等装入时使用的节都与旧记录相同，差异只在签名节、编译器注释、调试信息和符号表；这不是字节一致，也没有在目标机上加载验证。共有非 ELF 成员中仍只有 `RECORD` 和 `WHEEL` 不同，其余 11、5、76、33 个成员与旧记录逐字节相同。

**签名前后对照。** 新目标标签为 `cp312-cp312-ohos_aarch64`，ELF 为 64 位小端 AArch64（183）。新原件与自签副本的对应 ELF `.text` 完全相同，副本均有 `.codesign`；非 ELF 成员中只有 `RECORD` 内容变化。SDK 报告 `self-sign` 不证明证书信任、正式签名或目标加载成功。旧件缺失，不能独立复验旧签名。

## 各包输入、构建差异与待验收项

四份主源码均从旧清华 PyPI 镜像改为 `files.pythonhosted.org` 的同路径 sdist。下列完整 SHA-256 已在 S、M、当前 `port.json` 与实际源码归档间核对。归档相同不等于补丁应用后的源码树相同。各包测试链接指向工程中的用例，不表示鸿蒙 PC 已通过这些测试。

### aiocsv 1.4.1

- **已核对一致**：[配方](../../ohos-pypi-port/archives/a/aiocsv/1.4.1/port.json) 与 S33–44、73、M5–22、255–270 对应；`aiocsv-1.4.1.tar.gz` 为 `bb663f9eabf88402ca2c325fd0df836eee7da34cf7c5476b5e6cf7d098cdebda`。无 overlay、无补丁。旧 M48–61 另含 `typing-extensions 4.16.0`；新 build 为 `setuptools>=61.0`、`wheel`，run 为 `typing_extensions`，目标 METADATA 同样声明它。
- **已确认差异**：S8631 用原生前端；新 `R=archives/a/aiocsv/1.4.1`，X59–60 记录 SDK clang 编译 `aiocsv/_parser.c`。交付解析器的代码和链接变化见上表。旧克隆另有 `lib/replay/source.zip`，74 个文件对 sdist 25 个，多 49 个，另有 `SOURCES.txt` 和 4 个测试文件不同；`_parser.c` 相同。S38–41 的携带路径为空，不能把这个 ZIP 当成选中的 sdist。
- **未验证**：[配方测试](../../ohos-pypi-port/archives/a/aiocsv/1.4.1/tests/test_aiocsv.py) 17–24 验证原生模块、每次至多 3 个字符、中文逗号字段和双引号转义；须在鸿蒙 PC 目标解释器运行，不能以此替代上游完整异步测试。

### acefile 0.6.14

- **已核对一致**：[配方](../../ohos-pypi-port/archives/a/acefile/0.6.14/port.json) 与 S23–32、58、M6–35 对应；`acefile-0.6.14.tar.gz` 为 `96957fd167136ef5bc1c133fe74da2453229ad19308d6b986cbcc3c76ed5511d`，无额外资源。旧 `patches/src/001-setup_py.patch`（PR diff 5574 行起，blob `4ea9dba84c267a2854ea2f5ec53d9d4402ceeb49`）与新 [0001](../../ohos-pypi-port/archives/a/acefile/0.6.14/patches/0001-declare-plain-text-description.patch) 的 SHA-256 均为 `498476960150d78e403c336509ce4eef8960adfcc58f9b049b6b275ecba8084f`。只增加 `long_description_content_type='text/plain'`，交付 METADATA 已见该值。
- **已确认差异**：S322–334、4923–4939 逆检后 `git … apply --whitespace=nowarn`；新执行器用逐补丁 `--no-index -p1`。M48–61 的完整工具锁改为 `setuptools>=61.0`、`wheel`，run 为空。S4731 对应新 `R=archives/a/acefile/0.6.14`；X22–23 使用 `-DLITTLE_ENDIAN_SWAP=1`，编译 `c/acebitstream.c` 和 `c/acebitstream_mod.c`。新包没有退回纯 Python；旧命令的逐条编译日志未取得，不能反推旧宏完全相同。
- **未验证**：M47 明言冻结脚本不测试主包。[配方测试](../../ohos-pypi-port/archives/a/acefile/0.6.14/tests/test_acefile.py) 9–15 核对扩展、文本类型、CRC32/CRC16 和非 ACE 拒绝；没有证明目标可解压有效归档，放行需补相同 ACE 样本的内容与损坏输入对照。

### aiohttp 3.13.1

**已核对一致。** [配方](../../ohos-pypi-port/archives/a/aiohttp/3.13.1/port.json) 的 `aiohttp-3.13.1.tar.gz` SHA-256 为 `4b7ee9c355015813a6aa085170b96ec22315dabc3d866fd77d147927000e9464`（S34–45、M854–904），无补丁、无子模块拉取。S82–85、2180–2222、11674–11718 的主源是 GitHub `v3.13.1` 标签归档，备源是 codeload；新 [build.json](../../ohos-pypi-port/archives/a/aiohttp/3.13.1/build/build.json) 直接使用备源。缓存实算 `d33e6a8d27d3088d01c59e5b070c6cdc988ac064fccc3dd32f77a9f46ea9f610`，与旧值相同。

- 旧 `source-overlays.json`、M868–896、新 `prepare[0].include` 三份路径列表按序相同。29 项是仓库配置、工作流及说明等，与 sdist 普通文件重合数为 0。目标源码树中这 29 个文件与标签归档逐字节一致。另核对 `vendor/llhttp/` 和 `_find_header.c`、`_http_parser.c`、`_http_writer.c`、`_websocket/{mask,reader_c}.c` 共 74 个文件，均与 sdist 一致。
- **已确认差异**：旧 S1772–1808 允许相同内容已存在、冲突则失败；新 [resources.py](../../ohos-pypi-port/builders/common/resources.py) 125–169、196–203、236–248 按 `strip_components=1` 白名单向 `source/.` 独占新建，已有文件也拒绝。这份输入没有路径冲突，组装结果一致，但冲突处理不同。S11297 对应新 `R=archives/a/aiohttp/3.13.1`。新显式把 `AIOHTTP_NO_EXTENSIONS`、`AIOHTTP_USE_SYSTEM_DEPS` 设为空字符串；`setup.py` 11–14 按布尔值判断。X131–146 实际编译 4 个扩展，解析器带 `-DLLHTTP_STRICT_MODE=0 -Ivendor/llhttp/build`，不是用 overlay 替换 llhttp。
- **依赖差异**：M9–29、556–589 有 `pkgconfig 1.6.0`、`cython 3.3.0`、`multidict 7.2.1`、`idna 3.21` 等。新 build 为 `pkgconfig`、`setuptools>=67.0`、`wheel`，使用 sdist 已生成的 C；不能从旧环境装有 Cython 推断当时重新生成过 C。新 run 与目标 METADATA 均含 `aiohappyeyeballs>=2.5.0`、`aiosignal>=1.4.0`、`attrs>=17.3.0`、`frozenlist>=1.1.1`、`multidict>=4.5,<7.0`、`propcache>=0.2.0`、`yarl>=1.17.0,<2.0`，另有仅 Python <3.11 的 `async-timeout`。旧 `multidict 7.2.1` 超出此约束。需查明旧构建环境与实际运行环境分别使用何版本，不应直接照搬旧锁。
- **未验证**：[配方测试](../../ohos-pypi-port/archives/a/aiohttp/3.13.1/tests/test_aiohttp.py) 14–52 核对四个模块、请求头序列化、分段请求和 chunked 响应，不开套接字。未验证设备依赖解析、真实网络、WebSocket 收发。M713 的运行编号不以包名开头，归属以版本、源码、PR 对象和输出清单交叉确认。

### APSW 3.53.4.0：先区分输入与交付集合

**已核对一致。** S33–44、M6–32 和新 [port.json](../../ohos-pypi-port/archives/a/apsw/3.53.4.0/port.json) 的 `apsw-3.53.4.0.tar.gz` 为 `4250fab667cc41c55170028ab095a9d4a4ae66363f4bc0720771c20519702625`。旧依赖见 M65–78，新 build 为 `setuptools>=77.0.1`、`wheel`，run 为空。S9493 对应新 `R=archives/a/apsw/3.53.4.0`；配方显式设置 `CFLAGS`、`CXXFLAGS` 为 `-fPIC -O2`。

#### 六份资源

旧 S10397–10413 将三份 `sources/apsw-fetch/` ZIP 写入 `$XDG_CACHE_HOME/apsw-setup/<URL 的 SHA-256 前 16 位>`，另恢复两个 `apsw/tests/` 文件。新 [build.json](../../ohos-pypi-port/archives/a/apsw/3.53.4.0/build/build.json) 将归档复制到资源根目录下的 `apsw-setup/`，将测试文件恢复到源码树。前五项与旧仓实际文件逐项一致，六项均已核对目标构建所用的文件摘要。

| 输入 | 目标键或路径 | SHA-256 |
| --- | --- | --- |
| `sqlite-src-3530400.zip` | `cf905d1e5f20c941` | `d18fa15aec74d8c17e1463f861095adc01b5ad190256acb4f91d22f0368d232b` |
| `sqlar-src-20180107193712-4824e73896.zip` | `3a1cbbbc7e069487` | `63bc4b3459fd00498f161d87d8b4516a581278da900001af183486458396806c` |
| `zlib132.zip` | `e2639c577603ce82` | `e8bf55f3017aa181690990cb58a994e77885da140609fc8f94abe9b65d2cae28` |
| 空测试包入口 | `apsw/tests/__init__.py` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| 异步元数据 | `apsw/tests/async_meta.json` | `dbec83ddfe15b96eef8dc987e6c1e770d6fb97ae2a6d952bfc40cbc03ee109c9` |
| `sqlite-autoconf-3530400.tar.gz` | `36a59966db2c379e` | `0e9483900e92cd5de8fd48d16bf9200145a61f7fd5be542a5ac81d8a9516eb9c` |

**已确认差异**：旧先补丁再恢复资源，新反之。测试文件的新 URL 固定到 `0245b264029acc57d726353facfb6cc013ff6166`，不是旧克隆 HEAD。第六项不在 S 的三 ZIP 预置表，新从 sdist `checksums` 固定；X19、23、27、31 均为缓存命中。不能据此证明旧运行实际取到的 autoconf 字节。

#### 补丁顺序与内容

S73、M33–53 定义 8 个 `patches/src/` 补丁，S496–549、9980–9996 用 `apply_patch_group`，有逆检和忽略空白差异的回退。新[补丁目录](../../ohos-pypi-port/archives/a/apsw/3.53.4.0/patches/)按配方顺序逐个应用。X2–11 显示 0001–0010。下表前八项是对旧克隆与当前文件分别重算**完整** SHA-256 后确认相同，表中只列前缀便于索引。

| 旧文件 → 新序号 | SHA-256 前缀 | 修改内容 |
| --- | --- | --- |
| `001-sqlite_extra_json.patch` → 0001 | `e8b629285b48` | 在 `sqlite_extra.json` 登记 `testextension` |
| `002-main_py.patch` → 0002 | `a93bc98fea1c` | 子进程验证异常钩子，从安装位置查找测试扩展 |
| `003-aiotest_py.patch` → 0003 | `4813ec369e24` | 异步测试缺 `showAll` 时默认 False |
| `004-extratest_py.patch` → 0004 | `ac20f8e7f5cc` | 扩展测试同样兼容无 `showAll` 的运行器 |
| `005-fork_checker_py.patch` → 0005 | `78c058ceacea` | 先清理遗留连接，再安装 fork 检查器 |
| `006-ftstests_py.patch` → 0006 | `e6432e91e4fa` | 分开检查有序得分与行号集合，接受浮点同分换序 |
| `007-checksums.patch` → 0007 | `2963ae81f1e3` | 删除已停用的独立 vec1 校验记录 |
| `008-setup_py.patch` → 0008 | `5198460c63ad` | 停止独立 vec1 取源，解析工具绝对路径；在 vend 清理后编译并打包 `testextension.so`，纳入异步测试 JSON |

**注意**：第八项确保测试扩展随包，不承诺所有 SQLite 附加工具都已生成。旧 S3102、3133、3849–3850 在 `sqlite_extra_binaries/` 下只列 README 和 `testextension.so`。

#### 修复前的交付集合与 SQLAR（历史状态）

本小节记录修复前的产物，用来说明差异从何而来；当前配方已不再产生这样的交付集合，修复后的结果见下一小节。

- 修复前的 0009（摘要 `6bee7891…`，与当前文件不同）：`tools/vend.py` 仍编译、链接 `compile_check`。当前 [0009](../../ohos-pypi-port/archives/a/apsw/3.53.4.0/patches/0009-cross-compiler-probe.patch) 改为修改 `setup.py`，交叉构建时不再调用 vend 构建附加工具。仅 `OHOS_CROSS_COMPILE=1` 时改用编译器 `-dM -E -x c -` 取宏与 clang 版本，避免交叉构建时直接执行目标探针。宏集合不等于实跑探针的输出，**不能据此推断旧原生流程为什么只产出 3 个 ELF**。
- 修复前的 0010（摘要 `d457f469…`，与当前文件不同）：交叉分支跳过 SQLite `configure`。当前 [0010](../../ohos-pypi-port/archives/a/apsw/3.53.4.0/patches/0010-ohos-sqlar-and-configure.patch) 只修改 `setup.py`，在交叉构建时跳过原生 `configure` 探测，不再涉及 SQLAR。原生分支的 `CC/CFLAGS/LDFLAGS` 改为环境值优先于 sysconfig，**也可能改变原生配置**。修复前的构建未定义 `_HAVE_SQLITE_CONFIG_H`，仍有 `APSW_USE_SQLITE_AMALGAMATION`、FTS5、RTREE、STAT4、SESSION 等定义。
- **修复前的交付集合差异**：旧 38 个成员全在修复前的 94 个成员中；新增 56 个均是 `apsw/sqlite_extra_binaries/` 下的 ELF（37 个 `.so`、19 个无扩展名工具），不能视为单纯修正标签。修复前的 59 个 ELF 中 47 个只依赖 `libc.so`，12 个另依赖 `libsqlite3_tool.so`。旧 S1258–1270 对非模板且非特定可清理项的多余成员报错，不能靠重排消除这批新增文件。

**修复前的 SQLAR 要分两件看。** 旧模板两件都没有，旧脚本预置了 SQLAR 源码不等于旧 wheel 交付了 SQLAR。

| 修复前的自签成员 | 编译与签名证据 | 自签成员 SHA-256 |
| --- | --- | --- |
| `sqlar.so` | X229 来自 `sqlite3/ext/misc/sqlar.c`，X755 签名；仅依赖 `libc.so` | `ca0281f20f7a4e4a26d93a7b429a8d45a55a7e510fde963910c2f6d061ef24b7` |
| `sqlite3_sqlar` | X389、391 来自 `sqlite3/sqlar/sqlar.c`，X774 签名；`RUNPATH=$ORIGIN`，依赖 `libsqlite3_tool.so`、`libc.so` | `7d8cc635560c3d23b74680becdeef900e585f3d5467b6809e1c9d52b66784fec` |

0010 只在交叉编译 **`sqlite3_sqlar` 工具** 时强制 `-include tools/ohos_sqlar.h`。组装后 `sqlar.c` 581 行解析 `-e`，283–294 行无 codec 时警告后仍调口令函数，185–200 行的两条路径都调 `getpass`。新宏替换为打印不支持加密并 `exit(EXIT_FAILURE)`；修复前交付的 ELF 含对应提示，动态字符串中未见 `getpass`。这是静态证据，不是已实跑 `-e`、`-ee` 或已验证退出码，更不是新增加密能力。

#### 修复后的交付集合

修复后的产物由当前配方（10 个补丁全部应用）生成。下表把普通构建和严格链接重建两种状态都与旧模板的内嵌记录逐项比较。

| 比较项 | 普通构建（修复后） | 严格链接重建（修复后） | 与旧模板是否相同 |
| --- | --- | --- | --- |
| 路径集合 | 38 个成员，3 个 ELF；没有缺失，也没有新增 | 同左 | 两种状态都相同 |
| 非 ELF 成员 | 35 个中 33 个逐字节相同；`RECORD` 和 `WHEEL` 不同 | 同左 | 两种状态都是 33 个相同，2 个不同 |
| ELF 依赖 | 三个 ELF 都只依赖 `libc.so`，没有搜索路径 | 三个 ELF 都依赖 `libpython3.12.so.1.0` 和 `libc.so`，没有搜索路径 | 普通构建不同；严格重建相同 |
| ELF 代码节 | 三个 ELF 的 `.text` 摘要以 `e67e2710`、`6f5f079a`、`98a8c6c3` 开头，与修复前相同 | `apsw/__init__` 和 `testextension.so` 的 `.text` 与旧记录相同；`apsw/_unicode` 不同 | 普通构建全部不同；严格重建 2 个相同，1 个不同 |
| 签名阶段 | 旧模板记录的 ELF 带签名数据；自签副本带 `.codesign` 节，未签名原件没有 | 同左 | 阶段相同，签名内容不同 |
| SQLAR | 没有 `sqlar.so`，也没有 `sqlite3_sqlar` | 同左 | 两种状态都相同：旧模板也不含 |

修复解决了交付集合的问题：新增的 56 个 ELF 和 SQLAR 工具都不再出现。严格链接重建进一步使三个 ELF 的依赖与旧记录相同，并使其中两个的代码节与旧记录相同。仍未解决的差异有三项：`apsw/_unicode` 的代码节与旧记录不同；`RECORD` 和 `WHEEL` 的内容不同（`WHEEL` 记录的生成器是 setuptools 80.9.0）；签名是开发自签，与旧记录的签名不同。此外，现用目标运行库无法与历史构建所用的库做摘要核对。这些差异不能靠解释放行，产物也没有在目标机上安装或运行。

**未验证**：[配方测试](../../ohos-pypi-port/archives/a/apsw/3.53.4.0/tests/test_apsw.py) 13–38 只覆盖捆绑 SQLite 3.53.4、约束回滚、FTS5、`testextension.half` 和异步元数据。未覆盖完整 `apsw.tests`、目标工具的可执行权限、SQLAR 操作与动态加载；修复前的 19 个工具被签过也不等于能运行。

## 鸿蒙 PC 同机修复与放行门槛

1. **先取得可验证的旧基准。** 从可信归档取回四份旧签名 wheel，逐一匹配上表 expected SHA-256，补齐旧执行日志、实际工具摘要、依赖锁、sysconfig、完整头文件与原始签名前产物。缺旧件时只能报告“对历史记录的差异”，不能出具同机等价结论。
2. **恢复原生路径。** 当前入口明确拒绝 `native`。需先提供受支持的鸿蒙 PC 原生执行路径，不注入交叉编译变量。经另行授权，在同一台鸿蒙 PC、同一解释器及 SDK 下隔离两套工作区，分别对旧基准和新执行器留存实际 argv、环境、源码树与补丁后摘要、失败重试、编译及链接日志。对齐目标 libpython、严格链接策略和路径映射；查明全部未定义符号的实际提供者，不能只改 wheel 文件名。
3. **APSW 的交付范围已经恢复，剩余差异另行验收。** 修复后的产物已回到旧 38 个成员、3 个 ELF 的精确集合，不再包含新增的 56 个 ELF 和 SQLAR 工具；严格链接重建后三个 ELF 的依赖与旧记录相同。仍需按第 4 步处理 `apsw/_unicode` 的代码节、`RECORD`/`WHEEL` 和签名的差异；补丁 `0010` 对原生分支配置的影响也要在原生路径上核实。
4. **同阶段逐层验收。** 比较签名前后成员集合、顺序、权限、时间戳、`METADATA/WHEEL/RECORD`、ELF 架构、节摘要、导出符号、`DT_NEEDED` 和搜索路径。以相同签名政策核验实际交付件，在目标机分别安装并跑同一套逐包测试及上述缺口用例，记录退出码和结果。严格“结果不变”要求最终同阶段 SHA-256 相同且同机测试通过。若仅容许签名或封装差异，须提供逐项归因和书面例外，另报内容或功能等价；上述目标交付件存在代码和依赖差异，不能套用该例外。
