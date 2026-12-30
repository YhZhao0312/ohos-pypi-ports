# Wheel 转换后的哈希差异：定位与修复

**结论摘要。** 历史制品的整包 SHA-256 仍未复现，但差异已经逐层定位，不再是一个笼统的“哈希不一致”。真机重复构建门禁（`accept.py`）证明五个配方在同一配方两次独立构建下，签名前后的整包 SHA-256 全部一致并通过功能测试；改动源码包一个字节会被“源码缓存摘要不符”阻断，加入必然失败的测试会被“功能测试失败”阻断。真机逐层对照（`out/equivalence/device-compare/`，第二轮）显示，五个配方（含 arc4 的旧模板对照）在成员清单、非 ELF 内容（`RECORD` 除外）、`.rodata`、`DT_NEEDED` 和搜索路径上与旧件一致，新件的 `WHEEL` 与旧模板一致；`.text` 字节不一致，但 8 个可对照的扩展指令序列逐条一致、仅地址立即数不同（apsw `_unicode` 缺少可比对的历史件），apsw `testextension.so` 的 `.text` 逐字节一致。`.text` 差异的根因已全部查明：地址平移来自 `assert` 嵌入的 `__FILE__` 字符串，其中扩展源码路径由构建器的 `-ffile-prefix-map=<源码根目录>/` 映射处理，CPython 头文件内部断言嵌入的头文件目录路径使 `.rodata` 变长（exp8 样本多 88 字节，aiohttp `reader_c` 多 440 字节），在 `reader_c` 中还使一对 `adrp+ldr` 跨页、触发链接器插入 Cortex-A53 843419 勘误修补桩而多出两条指令；头文件目录映射 `-ffile-prefix-map=<头文件目录>=/__migbot__/python/include` 已纳入构建规则，映射后 `.rodata`、代码布局和指令序列与历史一致；剩余 139 条 `bl`、`ldr`、`b` 指令的目标地址差异来自动态符号排列顺序不同，当前工具链无法复现历史链接器的顺序，因此 `.text` 不能逐字节一致，但指令序列、符号集合和依赖一致，不影响功能。这一项**已归档，不再尝试**。加入头文件目录映射后，五个配方在第二轮门禁（`accept-14e2eb`）中两轮一致通过；acefile 的哈希与映射前相同，其余四个配方的哈希随之变化。归档层的差异（`RECORD` 重建、ZIP 归一化规则、`.codesign`）已有明确处理或说明。历史制品的字节等价在跨环境下无法证明，也不作为门禁。

## 先分清要相等的是哪两个文件

**现有四包的整包 SHA-256 均未复现旧基准。** 转换保留了配方中的许多声明，但没有冻结从源码到最终 ZIP 的每个字节。真机逐层对照把差异缩小到四处：`.text` 中的地址立即数，以及加入头文件目录映射前 `reader_c` 的少量代码布局差异（已由映射消除）、随之变化的 `RECORD`、归一化规则不同的 ZIP 容器，以及各自环境生成的 `.codesign`；成员清单、非 ELF 内容和链接依赖与旧基准一致。最早可观测的内容差异与产生差异的原因现在分别有了解释，见第 4 节。

下文证据路径相对工程根的 `out/`，不要求把输出目录提交进仓。`equivalence/final-review/summary.json` 对应其 `inputs` 指定的 `strict-regression` 轮次；`equivalence/strict-qa/` 是另一轮独立交叉构建；`equivalence/comparison/` 是 `compare_wheels.py` 对发布件与普通构建自签件的逐成员报告；`equivalence/device-compare/` 是真机上新旧件的逐层对照（当前为第二轮）；`hishell-acceptance/accept-14e2eb/gate/` 下各配方的 `accept.json` 是最新的真机重复构建门禁记录，映射前的各轮保留在 `accept-6d80bb` 等目录，完整摘要见 `coordination/status.md`。交叉构建轮次与真机轮次的文件不可混成一套，也不可把交叉构建或 SDK 自签状态当作鸿蒙 PC 原生运行结果。

| 比较对象 | 正确基准 | 判定 |
| --- | --- | --- |
| 旧基准重放 | 冻结的旧 PR、版本和产物阶段，旧清单 `expected_artifact.sha256` 对应的最终 wheel | 新最终件须命中可信的旧整包摘要；取得旧原件时先验真，再直接逐字节比较。只有脚本模板时可定位成员差异，不能将模板拼装件当旧原件。 |
| 同配方独立构建 | 同一份锁定配方及输入，在两个全新、相互独立的工作区得到的最终件 A、B | 两份最终件的大小、SHA-256 和逐字节比较均须一致。先比较各自签名前的原件，再比较同一签名策略下的最终件；不得复用第一次的构建树、产物或签名。 |

两项验收分别记录，不能互相替代。A 与 B 一致仍可能稳定地产出一个不同于旧基准的文件。若签名流程刻意引入随机量或时间，只能另报“签名前可复现”；不能据此放宽最终件一致的要求。功能验证、签名信任与字节相等也是不同结论。

## 1. 基准身份先于差异分析

`reference/manifest.json` 中四份同名同版本发布件的 `usable_as_historical_baseline` 全为 `false`。以下只列 SHA-256 前 12 位便于定位，判定必须用完整 64 位值。末列是 `final-review` 指向的开发自签件，不是发布索引中的文件。

| 包与旧 PR | 旧清单期望 | 同版本发布件实际 | 严格链接自签件 |
| --- | --- | --- | --- |
| [aiocsv 1.4.1 #1](https://gitcode.com/ohos-pc-tpc-python/aiocsv/pull/1.diff) | `4b2d12707940` | `af7cf0282647` | `0f2906123d4e` |
| [acefile 0.6.14 #1](https://gitcode.com/ohos-pc-tpc-python/acefile/pull/1.diff) | `97e073fbdb34` | `fbfa4917fa45` | `ca59bc0e5452` |
| [aiohttp 3.13.1 #2](https://gitcode.com/ohos-pc-tpc-python/aiohttp/pull/2.diff) | `a72213aa74e6` | `01564ae6264e` | `33facbb7f853` |
| [APSW 3.53.4.0 #1](https://gitcode.com/ohos-pc-tpc-python/apsw/pull/1.diff) | `fb743a17a0c5` | `5cb7758306d7` | `48b26808a231` |

**处理方式**：用旧清单绑定版本、文件名、阶段和整包摘要，另用已核定的脚本摘要绑定模板。发布件只可作为第三方样本，不能用它更新旧期望值。例如 APSW 发布件有 36 个成员，缺少模板中的 `apsw/sqlite_extra_binaries/testextension.so` 和 `apsw/tests/__init__.py`；对错基准进行修复反而会删掉应交付的成员。摘要不同证明文件不同，不能反推发布件为何改变。后续需从可信归档找回原件及签名阶段记录。

### 同版本发布件为何身份不符

`comparison/<包>-diagnostic.json` 的 `old_members` 记录了发布件每个成员的内容摘要、权限、时间戳和 ELF 字段，与 `final-review/summary.json` 的模板记录对照后，可以把“整包不同”拆到层：

| 包 | ELF 成员对模板 | `WHEEL` 对模板 | `RECORD` 对模板 | 成员与 ZIP 元数据 |
| --- | --- | --- | --- | --- |
| aiocsv | 相同：`_parser` 成员 `1eb4b3c5…`，`.text` `399be4b8…` | 不同：`28f5a5fd…` 对 `3fb14b2c…` | 不同 | 14 个成员；模式 0660/0770，`RECORD` 0664；时间戳统一为 2026-10-19 21:02:20 |
| acefile | 相同：`acebitstream` 成员 `6bae6a5f…`，`.text` `9715a950…` | 不同：`28f5a5fd…` | 不同 | 7 个成员，缺少模板中的 `licenses/LICENSE.md`；0660/0770；2026-09-01 01:47:50 |
| aiohttp | 相同：4 个成员 `fc929b60…`、`3e721ede…`、`3c56a79c…`、`d5691c4e…` 及其 `.text` | 相同：`3fb14b2c…` | 相同：`e4a1647a…` | 0660/0770（`RECORD` 0664）；各成员时间戳集中在 2026-12-12 13:55:36 前后；成员次序与新件不同 |
| APSW | 不同：`__init__`、`_unicode` 的成员和 `.text` 均不同 | 不同：发布件生成器为 setuptools 84.0.0 | 不同 | 36 个成员，缺 2 个；0755/0644；1980-01-01 00:00:00 |

由此可以把“同版本发布件身份不符”分成三种情况：

1. **aiohttp：成员内容就是历史内容，差异只在 ZIP 容器。** 发布件的 `RECORD` 与模板逐字节相同，而 `RECORD` 列出了全部 82 个成员的摘要和大小；4 个 ELF、`WHEEL`、`RECORD` 直接相同，其余非 ELF 成员与普通构建新件内容相同，而这些成员在普通构建中也与旧记录相同。因此发布件与旧 `expected_artifact` 的整包摘要不同，只能来自 `RECORD` 不覆盖的信息：成员次序、时间戳、权限位、压缩参数和头部字段。这是“整包摘要不同不等于内容不同”的直接证据，也说明历史流程本身没有冻结容器。
2. **aiocsv 与 acefile：编译产物未变，打包层被重新生成。** 两包发布件的 ELF 成员与模板逐字节相同，但 `WHEEL` 的生成器行和随之重算的 `RECORD` 不同，acefile 还少一个许可文件。第二轮新件的 `WHEEL` 与旧模板一致，说明这两份发布件是重新打包的版本；重新打包的过程没有记录，能确认的只有摘要。
3. **APSW：发布件是另一次构建。** 两个 ELF 的成员摘要和 `.text` 都与模板不同，并带 `$ORIGIN` 搜索路径（见[四包对照](equivalence-core.md)）。

对工程的意义：aiocsv、acefile、aiohttp 共 6 个历史 ELF 的实际字节可以从发布件取回，用于与新件做节、重定位和动态符号级的对照，这比只有摘要的模板多出一层证据。它们仍不能充当整包基准：APSW 的 3 个 ELF、aiocsv 与 acefile 的历史 `WHEEL` 和 `RECORD`、以及四包历史制品的容器字节都只有摘要或记录。使用发布件中的 ELF 时，先核对其成员摘要与模板记录一致，再解到新建空目录中静态阅读，不要安装或执行。

## 2. 沿构建链寻找最早的可观测差异

### 源码、资源与补丁

四份主 sdist 与旧清单摘要相同，下载地址变化本身不足以解释差异。旧过程可先检查补丁是否已经应用，再选择应用或回退策略；新[执行器](../../ohos-pypi-port/builders/core/executor.py)先按[资源规则](../../ohos-pypi-port/builders/common/resources.py)组装，再顺序应用补丁。**归档字节相同、补丁文件相同、最终源码树相同是三个不同断言。**

现有证据把这一层排除在原因之外：按 `final-review/summary.json` 各包 `non_elf` 的 `identical` 与 `different` 列表合计，严格轮次的 133 个非 ELF 成员中 125 个与模板逐字节相同，不同的只有每包的 `WHEEL` 和 `RECORD`（共 8 个），而这两个文件由打包工具生成，不来自源码树；真机对照中四个配方的非 ELF 内容（含 `METADATA`、`WHEEL`）与旧基准全部一致。

先固定每个输入的 SHA-256、补丁顺序及条件；分别在解包、资源组装、补丁、生成 C 文件后记录排序的相对路径、类型、权限、大小和内容摘要。保留每步增删改清单和实际补丁结果。遇到首个树差异，先修正资源选择、操作顺序或生成器，不要先修改编译参数。文件时间戳另记，避免把缓存失效导致的重新取源误判为编译问题。

### 原生与交叉、编译与链接

旧脚本面向鸿蒙 PC 原生环境，运行库为 CPython 3.12.9；最终验收已在鸿蒙 PC 上以原生构建进行，环境为 CPython 3.12.15 与 commandline-tools 26.0.0.201 的 Clang 15.0.4。不能用同为 CPython 3.12、同为 AArch64 或相同扩展后缀代替等价证明。旧仓 `manifest.yaml` 的 `sysconfig_data_b64` 与 `build.sh` 给出了历史构建环境：**历史构建是在鸿蒙设备上用 Clang 15.0.4 原生完成的；有效编译参数推断为 `-fPIC -O2`，不含 `-DNDEBUG` 和 `-fno-strict-overflow`**（依据两条：旧清单记录了 `-fPIC -O2`；真机实验显示加上这两项会改变 `.text` 大小。“环境变量 `CFLAGS=-fPIC -O2` 替换了 sysconfig 的 `CFLAGS`”是对该结果的解释，由 `.text` 大小实验推断）；`LDSHARED=clang -shared -lpython3.12`；`LDFLAGS` 含 `-Wl,--no-undefined`；签名使用 `binary-sign-tool` 的 selfSign 模式（旧脚本不在证据目录，未核对）。旧脚本另有静态 C++ 选项和失败后调整参数的分支，成功的构建不会触发。当前[运行时配置](../../ohos-pypi-port/builders/core/runtime.py)与[目标链接检查](../../ohos-pypi-port/builders/common/target_link.py)在显式指定目标库时启用严格链接，不等于复制整套旧工具链。

- 既有严格轮次的目标库 SHA-256 为 `0f987ebc912975beb1000aff3211df4df2bb3c125e8906e1a05c7df96bf7f12c`，与工具仓版本化归档 `python-3.12.9-ohos-aarch64.tar.gz`（`156af606…`）内的同名成员逐字节相同。旧 `Python.h`、`pyconfig.h` 摘要能对上；四份旧 PR 只记录了依赖名，没有记录该库文件的 SHA-256，历史运行库的字节身份无法证明（旧脚本不在证据目录，未核对）。SONAME 和头文件相同不能填补这个缺口。
- 原普通构建缺显式 libpython 依赖；严格模式下 9 个 ELF 的 `DT_NEEDED` 顺序均与旧模板相同：`libpython3.12.so.1.0`、`libc.so`，无 RPATH/RUNPATH。包括非 Python 扩展的 `testextension.so`。这是已修复的依赖差异，不是字节相等。
- 修复时锁定编译器、链接器、SDK/sysroot、目标解释器与 sysconfig、构建前端和后端的实际制品摘要。记录每个编译单元展开响应文件后的有序参数、有效宏、头文件搜索顺序、路径映射和链接输入次序，包括重试。依次比较预处理输出、目标文件的代码/常量/重定位、链接映射和最终 ELF。若目标文件一致而最终代码不同，先检查节布局、地址、链接脚本和重定位，不要只查源码。

### ELF、签名、RECORD 和外层 ZIP

从 `final-review/summary.json` 的 `packages.*.elf`、`non_elf` 和 `strict-qa/*/comparison.json` 可以把差异拆开：

1. **ELF**：四包共 142 个成员路径，9 个 ELF 路径均与模板一致；9 个 ELF 的完整内容无一相同。对照各节时分别检查 `.text`、`.rodata`、动态表、重定位、调试节、`.comment` 和 `.codesign`。例如 acefile 的代码节、动态符号表相同，但调试节、注释、符号表及签名节仍不同。`.debug_*` 与 `.comment` 节的差异来自 SDK 的启动目标文件（`crtbegin.o` 等）和工具链版本，不是扩展代码的调试信息：新件以 `-g0` 编译，调试节只含启动目标文件的内容（已用 readelf 核对真机新件：`.debug_info` 947 字节，字符串只有 `./toolchain/llvm-project/...` 和 `obj/third_party/musl/...`）。节摘要相同也不覆盖 ELF 头、对齐填充和节表。
2. **签名阶段**：同一轮原件与开发自签件的 9 个 `.text` 都未改变，全部 ELF 从未签名变为开发自签。模板记录的 ELF 含 `.codesign` 节，即模板描述的是签名后的最终件；与新件对照时应使用同阶段的开发自签副本。签名会改变 ELF 内容，但解释不了签名前已不同的机器码。旧脚本还有签名回退和历史元数据还原路径；旧签名原件、签名器版本、实际参数和可复现性需分别取证。不得复制旧签名、替换 ELF 或剥离签名后宣称最终件一致。
3. **元数据**：旧模板对新自签件，133 个非 ELF 中 125 个内容相同，差异限于每包的 `WHEEL` 与 `RECORD`，`METADATA` 均相同。旧流程锁定 setuptools 84.2.1、wheel 0.48.0、build 1.6.1，新工程声明 setuptools 80.9.0、wheel 0.45.1、build 1.3.0，且只有部分包有锁文件；`WHEEL` 中的 `Generator` 行随之变化。按最终成员字节逐行验证 `RECORD` 的 CSV 路径、无填充 URL 安全 Base64 SHA-256 和大小，自身为两个空字段。签名或改写 `WHEEL` 后必须重算对应行；不沿用旧哈希。即便字段值一致，行序、引号与换行仍可能改变文件字节。
4. **容器**：`strict-qa` 的四包原件和自签件都与模板的成员次序不同。`comparison/` 的报告给出了具体的容器差异：普通构建新件各成员的时间戳取自构建当时的时钟（例如 2026-12-29 02:54:58 前后，同一次构建内先后不等），模式为 0664/0775，`METADATA` 为 0644，`RECORD` 排在最后；发布件的 `RECORD` 按名称排序位于 `WHEEL` 之前，时间戳集中在同一时刻。时间戳取自构建时钟、权限位取自构建进程的掩码时，两次不同时刻或不同掩码下的构建必然得到不同的整包，即使成员内容完全相同。路径集合相同不能消除顺序差异；若解压后每个文件都相同而整包不同，比较本地文件头、中央目录、时间戳、权限、压缩方法与实际压缩流、标志、扩展字段、注释和 ZIP64 记录。现有证据未将每个容器因素都确认为差异来源。

**真机逐层对照的结果**（`equivalence/device-compare/`，工具为 [compare_wheels.py](../tools/compare_wheels.py) 的双文件模式）。第二轮（加入头文件路径映射与 `METADATA` 修补之后）：五个配方（含 arc4 的旧模板对照）的成员清单、非 ELF 内容（`RECORD` 除外）、`.rodata`、`DT_NEEDED`、搜索路径与旧件一致；新件的 `WHEEL` 与旧模板一致，发布件里不同的 `WHEEL` 来自重新打包；`RECORD` 随 ELF 摘要变化。`.text` 字节不一致，但 8 个可对照的扩展指令序列全部一致、仅地址立即数不同：aiocsv `_parser`、acefile `acebitstream`、apsw `__init__` 与 `testextension`、aiohttp `_http_parser`、`_http_writer`、`mask`、`reader_c`；apsw `testextension.so` 的 `.text` 逐字节一致。apsw `_unicode` 缺少可比对的历史件，无法对照。签名除写入 `.codesign` 节外，还把 `PT_GNU_RELRO` 的 `p_align` 从 1 改为 8。第一轮（映射前）`reader_c` 多两条指令，根因见第 4 节。

**归档项的真机结论。** `RECORD` 随 ELF 摘要变化，新流程按固定规则重建。ZIP 容器差异来自归一化规则：固定时间戳 1980-01-01、不压缩、固定权限、成员排序；新流程自身两次构建一致。`.codesign` 签名节不同，签名由 `binary-sign-tool` 在各自环境生成（旧脚本不在证据目录，未核对）；签名还把 `PT_GNU_RELRO` 的 `p_align` 从 1 改为 8。旧模板对每个 ELF 都记录了去签名摘要 `codesign_neutral_sha256`（把 `.codesign` 节的字节置零后对整个文件做 SHA-256），第二轮新件由 [compare_wheels.py](../tools/compare_wheels.py) 按同一算法计算并写入对照报告（新件没有 `.codesign` 节时记为 null 并附注说明）。对照结果：10 个 ELF（含 arc4）的新旧去签名摘要全部不同，例如 aiocsv `_parser` 旧件 `b502a336…`、新件 `a62d103a…`。这是预期结果：该摘要覆盖 `.codesign` 之外的整个文件，而新旧的 `.text` 地址立即数（动态符号顺序）、符号表与调试节、`PT_GNU_RELRO` 的对齐字段都不同；它证明的是差异不在签名本身。新流程自身的签名前件与签名后件相比，同时置零 `.codesign` 与 `PT_GNU_RELRO` 的 `p_align` 后的摘要 `sign_neutral_sha256` 相同（四个配方的 9 个 ELF），而 `codesign_neutral_sha256` 不同，即签名只改写了 `.codesign` 节和 `PT_GNU_RELRO` 的 `p_align`。

正式工程的 [reproducible.py](../../ohos-pypi-port/builders/common/reproducible.py) 中，`finalize_native` 保留后端原件；`_write_archive` 固定排序、权限和存储方式，`_timestamp` 按 `SOURCE_DATE_EPOCH` 生成 ZIP 时间（默认 1980-01-01），并逐行校验 `RECORD`。这是**新策略**，并非旧模板的压缩与顺序规则，不能倒推已有交叉产物已走此路径。若采用新的确定性格式，应另立版本化基准。真机门禁已确认原生新流程自身两次构建一致，见第 5 节。

### aiocsv 参数探针能证明什么

`flag-probe/evidence.json` 只涉及 `_parser`，保持链接命令不变。旧 sysconfig 含 `-DNDEBUG -g -O3 -Wall`，清单另记 `-fPIC -O2`。真机实验显示加上 `-DNDEBUG` 和 `-fno-strict-overflow` 会改变 `.text` 大小，由此推断历史有效编译参数就是 `-fPIC -O2`，不含这两项；“环境变量 `CFLAGS=-fPIC -O2` 替换了 sysconfig 的 `CFLAGS`”是对这一结果的解释（由 `.text` 大小实验推断）。因此下表中 E1、E2、E3、E5 的参数变化都不是历史构建的参数，它们改变 `.text` 与这一结论相符。

| 探针变化 | 最终 `.text` SHA-256 前缀 | 能否复现旧 `399be4b832a8` |
| --- | --- | --- |
| E0 严格回归基线 | `b87f5f6b58ef` | 否 |
| E1 添加 `-DNDEBUG` | `263f454e486c` | 否 |
| E2 替换为旧 sysconfig 参数组并保留末尾 `-O2` | `20b1dbfcf56c` | 否 |
| E3 追加 `-O3` | `6b19c63568df` | 否 |
| E4 移除额外 include 目录 | `b87f5f6b58ef` | 否，与 E0 相同 |
| E5 加 `-g` | `51b7ff1fad8b` | 否 |

**E4 的记录自相矛盾，以逐项摘要为准。** `experiments["E4-without-host-includes"]` 的 `text_sha256` 和 `member_sha256` 与 E0 完全相同（`b87f5f6b58ef…`、`d7a12308…`），即移除两个宿主 include 目录既不改变 `.text` 也不改变最终 ELF；但 `conclusions.attribution` 写成“`-DNDEBUG`、历史 sysconfig CFLAGS、`-O3`、`-g` 和移除宿主 include 目录各自改变 `.text`”。前四项有摘要支持，第五项没有。引用该文件时不要转述 `attribution` 对 E4 的说法。

此外，`conclusions.baseline` 称路径未映射时“节地址偏移 `0x80`、72 字节 PC 相对立即数改变”，但 `experiments` 中没有对应的实验条目和摘要，这只是文字记录，不能当作已验证数据；其方向与第 4 节“`__FILE__` 字符串长度不同导致节地址平移”的真机结论一致。E2 同时变更多个选项，不能单独归因。探针参数不应写回配方，历史参数以本节开头的结论为准。

## 3. 逐包修复顺序

| 版本 | 已证实 | 待验证及最小修复范围 |
| --- | --- | --- |
| [aiocsv 1.4.1](../../ohos-pypi-port/archives/a/aiocsv/1.4.1/port.json) | 14 个成员；无补丁或 overlay；第二轮真机门禁通过（签名前 `5958856c…`、签名后 `45d5deb2…`）；第二轮对照的成员清单、非 ELF 内容（`RECORD` 除外）、`.rodata`、`DT_NEEDED`、搜索路径与旧件一致，`_parser` 指令序列逐条一致、仅地址立即数不同。 | 历史字节等价已归档；`.text` 的地址差异见“.text 差异的根因与处理”。 |
| [acefile 0.6.14](../../ohos-pypi-port/archives/a/acefile/0.6.14/port.json) | 8 个成员；一份同摘要的纯文本长描述补丁；第二轮真机门禁通过（签名前 `68a75d25…`、签名后 `b609e3c7…`，与映射前相同，其扩展没有头文件断言）；`acebitstream` 指令序列逐条一致、仅地址立即数不同。 | 历史字节等价已归档。 |
| [aiohttp 3.13.1](../../ohos-pypi-port/archives/a/aiohttp/3.13.1/port.json) | 82 个成员；旧 #2 与新配方的 29 项白名单相同，不替换 llhttp；第二轮真机门禁两轮一致（签名前 `6c798a6b…`、签名后 `20635f5e…`）；`_http_parser`、`_http_writer`、`mask` 指令序列逐条一致、仅地址立即数不同；`reader_c` 在加入头文件目录映射后指令序列一致（exp9，`.rodata` 与旧件逐字节相同）。 | 历史字节等价已归档。 |
| [APSW 3.53.4.0](../../ohos-pypi-port/archives/a/apsw/3.53.4.0/port.json) | 38 个成员；旧八份补丁与新前八份对应，新侧另有两份；第二轮真机门禁通过（签名前 `cb574dd2…`、签名后 `5cd62fdc…`）；`__init__` 指令序列逐条一致、仅地址立即数不同；`testextension.so` 的 `.text` 逐字节一致。 | `_unicode` 缺少可比对的历史件，无法对照；历史字节等价已归档。 |
| [arc4 0.5.0](../../ohos-pypi-port/archives/a/arc4/0.5.0/port.json) | 第二轮真机门禁通过（签名前 `1676d8ac…`、签名后 `59ab58ec…`）；第二轮旧模板对照的成员清单、非 ELF 内容（`RECORD` 除外）、`.rodata`、`DT_NEEDED`、搜索路径与旧件一致（`device-compare/arc4-template-dist.json`）。 | 历史字节等价已归档。 |

更细的旧脚本、补丁与输入定位见[四包对照](equivalence-core.md)。签名后的整包差异与原件的构建差异要分开记账：以下是现有两轮报告中的 SHA-256 前缀，**不是控制全部变量后完成的双构建实验**。

| 包 | 严格回归原件 → 自签件 | 独立 QA 原件 → 自签件 |
| --- | --- | --- |
| aiocsv | `98da8a0099ad` → `0f2906123d4e` | `c706a5614eaa` → `8c84c821efa2` |
| acefile | `a6da571c1564` → `ca59bc0e5452` | `2fe8a95c6b62` → `1102c7e5b16b` |
| aiohttp | `3749a309a3b2` → `33facbb7f853` | `16c348e1a074` → `aa2b4eefdcd6` |
| APSW | `6432c603095c` → `48b26808a231` | `1502f07dd141` → `888f9c502ac1` |

四包在签名前就存在跨轮整包差异。两轮报告中的 ELF `.text` 与 `DT_NEEDED` 逐项相同，而时间戳、权限和次序都没有固定，所以原件差异应先在容器与元数据层定位，不必重新怀疑编译结果。这曾是交叉流程通不过两次独立构建门禁的原因；原生新流程采用归一化规则后，真机门禁已确认两次构建一致（第 5 节）。两轮交叉报告没有锁定全部工具、环境和文件时间，不能据此指定唯一责任环节。

## 4. 逐层根因、责任归类与状态

“归类”区分三种因素：**配方**指 `port.json`、补丁和资源声明；**构建工程**指执行器、打包与签名工具的实现；**环境**指工具链、运行库、构建机器与时刻等工程之外的条件。

| 层 | 已证实的差异 | 根因判断 | 归类 | 状态 |
| --- | --- | --- | --- | --- |
| 源码与补丁 | 4 份 sdist 摘要相同；交叉轮次 125/133 非 ELF 成员与模板相同（`final-review/summary.json` 各包 `non_elf` 列表合计）；两轮真机对照的非 ELF 内容一致（第二轮含 arc4，`RECORD` 除外；`METADATA`、`WHEEL` 均相同） | 不是差异来源 | — | 无需修复 |
| 编译参数 | 历史有效参数为 `-fPIC -O2`，由 `.text` 大小实验推断；加上 `-DNDEBUG`、`-fno-strict-overflow` 会改变 `.text` 大小 | 交叉轮次的 `.text` 差异来自参数和路径与历史不同 | 构建工程需记录参数 | **已查明**，新配方按 `-fPIC -O2` 编译 |
| 代码地址布局 | `assert` 嵌入的 `__FILE__` 字符串长度不同：一是扩展源码的路径，二是 CPython 头文件内部断言嵌入的头文件目录路径；后者使 `.rodata` 比模板变长（exp8 样本多 88 字节，1681 → 1769；aiohttp `reader_c` 多 440 字节，10 条字符串各多 44 字节），后续节的地址随之平移；`reader_c` 的 `.text` 因此后移 `0x1b8`，一对 `adrp+ldr` 跨页，链接器插入 Cortex-A53 843419 勘误修补桩，多出两条指令 | 源码根目录路径和头文件目录路径都与历史构建的形式不同 | 构建工程；头文件目录路径属于环境 | **已查明并修复**：源码根目录映射 `-ffile-prefix-map=<源码根目录>/` 已进入构建器并通过门禁；头文件目录映射 `-ffile-prefix-map=<头文件目录>=/__migbot__/python/include` 已纳入构建规则（`native.py` 的 `_flags()`，目标路径为常量 `HISTORICAL_HEADERS`，记录中以 `<headers>` 占位）；映射后 `.rodata`、代码布局和指令序列与历史一致。详见“.text 差异的根因与处理” |
| 链接布局 | 8 个可对照的扩展指令序列逐条一致，剩余 139 条 `bl`、`ldr`、`b` 指令的目标地址不同 | 动态符号的排列顺序不同：历史模板、目标文件符号表、当前 lld 三者的顺序互不相同；目标文件符号表与首次引用顺序两者前 18 个符号相同，完整顺序未比较；符号集合相同；设备上没有 GNU ld，现有 lld 参数均不能复现 | 环境（链接器） | **已查明，归档**：当前工具链无法复现历史链接器的动态符号顺序，`.text` 不能逐字节一致；不影响功能 |
| 链接依赖 | 两轮真机对照的 `DT_NEEDED`、搜索路径与旧基准全部一致（第二轮含 arc4） | 普通交叉构建曾缺少显式 libpython，严格模式已补 | 构建工程 | **已修复**，真机已验证 |
| 运行库 | 工作机交叉构建用的 libpython 与归档 `python-3.12.9-ohos-aarch64.tar.gz` 内成员相同（`0f987ebc…`）；真机现用的是 CPython 3.12.15 的 libpython（`645dfc76…`，见 `hishell-acceptance/environment.json`），与该归档成员不同；历史运行库没有摘要记录（旧脚本不在证据目录，未核对） | 历史运行库字节身份不可证；验收环境为 CPython 3.12.15 | 环境 | 阻塞历史字节等价；不列入门禁 |
| 签名 | `.codesign` 签名节不同；签名不改变 `.text`，但把 `PT_GNU_RELRO` 的 `p_align` 从 1 改为 8；新流程签名前后件的 `sign_neutral_sha256` 相同、`codesign_neutral_sha256` 不同 | 签名由 `binary-sign-tool` 在各自环境生成（旧脚本不在证据目录，未核对）；新旧件的去签名摘要 `codesign_neutral_sha256` 在 10 个 ELF 上全部不同，差异来自 `.text` 地址立即数、符号表与调试节、`PT_GNU_RELRO` 对齐字段，不在签名本身 | 环境、发布流程 | 已说明：签名只改写 `.codesign` 与 `PT_GNU_RELRO` 的 `p_align`；不作门禁 |
| `RECORD` 与 `WHEEL` | 第二轮五个配方的真机件 `METADATA`、`WHEEL` 与旧件相同（arc4 的 `METADATA` 第一轮与旧模板不同；差异是旧脚本在构建后补写的一行 `Description-Content-Type: text/x-rst`，新流程做同样的确定性修补后一致）；新件的 `WHEEL` 与旧模板一致，发布件里不同的 `WHEEL` 来自重新打包；`RECORD` 随 ELF 摘要变化 | 交叉轮次的 `WHEEL` 差异来自打包工具版本（推断）；`RECORD` 跟随 ELF 内容 | 构建工程 | 已处理：新流程按固定规则重建 `RECORD` |
| ZIP 容器 | 真机件与旧基准的容器字节不同；交叉轮次两轮原件互不相同 | 归一化规则：固定时间戳 1980-01-01、不压缩、固定权限、成员排序 | 构建工程 | **已修复**：新流程自身两次构建一致（真机门禁） |
| 配方转换 | `migrate.py` 对 aiocsv、aiohttp、apsw 各转换两次，14/14 文件一致；acefile 本机无旧仓 | — | 构建工程 | 已验证，acefile 未覆盖 |

### .text 差异的根因与处理

`.text` 与历史模板的差异分为两部分：代码布局的地址平移，以及指令目标地址。两部分的根因都已查明，处理方式如下。

**地址平移有两个来源，都来自 `assert` 嵌入的 `__FILE__` 字符串。**

1. 扩展自身源码的 `__FILE__`。构建器加入 `-ffile-prefix-map=<源码根目录>/`，使这部分路径与历史构建一致；这是构建规则。加入该映射后，aiocsv 与 acefile 重新跑双构建门禁，两轮哈希与此前完全相同，门禁通过（证据 `out/hishell-acceptance/accept-5365de/`）。
2. CPython 头文件内部断言嵌入的 `__FILE__`，内容是头文件目录路径。历史构建的头文件目录是 `/__migbot__/python/include/`（exp6c 已确认），这来自旧脚本的路径映射规则（旧脚本不在证据目录，未核对）；当前设备的头文件目录路径长度不同，每条 `__FILE__` 字符串多 44 字节，exp8 样本的两条字符串使 `.rodata` 多出 88 字节（1681 → 1769）。把当前头文件目录映射为该历史路径后，`.rodata` 为 1681 字节、`.text` 地址为 `0x2ca4`，与模板一致（exp8c 变体 B；证据 `out/hishell-acceptance/exp8-8d28ea/exp8c.log`）。**这条映射已纳入构建规则**：`native.py` 的 `_flags()` 加入 `-ffile-prefix-map=<头文件目录>=/__migbot__/python/include`（目标路径为常量 `HISTORICAL_HEADERS`，记录中以 `<headers>` 占位）。理由：它让 `.rodata`、代码布局和指令序列与历史一致，并避免勘误修补桩造成的代码差异（见下文 `reader_c`）。副作用是头文件断言信息里的路径显示为历史路径，与旧件相同。

**`reader_c` 多出的两条指令来自 Cortex-A53 843419 勘误修补桩。** aiohttp `reader_c` 有 10 条头文件路径字符串，设备的头文件目录比历史路径长 44 字符，`.rodata` 因此比旧件多 440 字节（17321 → 17761），`.text` 起始地址从 `0xb864` 后移到 `0xba1c`，即 `0x1b8`。后移使函数 `__Pyx_PyObject_FastCallDict` 中的一对 `adrp+ldr` 落到 4 KB 页边界（`adrp` 在页内偏移 `0xff8`，`ldr` 在下一页的 `0x000`），链接器为它插入勘误修补桩 `__CortexA53843419_13000`，这就是多出的两条指令：映射前比旧件多出的函数符号只有这一个，353 个函数的指令数在旧件、映射前、映射后三者中全部相同。加入头文件目录映射后，`reader_c` 的 `.rodata` 与旧件逐字节一致（17321 字节，摘要 `09f7f6ae…`），`.text` 起始地址一致（`0xb864`），屏蔽地址立即数和符号标注后 30357 条指令与旧件 0 条不同；`.text` 的原始摘要仍然不同，原因仍是下文的动态符号顺序。证据：`out/hishell-acceptance/exp9-363edb/exp9.log`、`exp9b.log`。

**剩余 139 条指令的目标地址差异，根因是动态符号的排列顺序不同。** 受影响的是 `bl`、`ldr`、`b` 指令。历史模板、目标文件符号表、当前 lld 三者的符号顺序互不相同；目标文件符号表与首次引用顺序两者前 18 个符号相同，完整顺序未比较；符号集合完全相同。设备上没有 GNU ld（ld.bfd）；两套 lld（OpenHarmony 与 BiSheng）结果相同；`-z now`、`-z lazy`、`--no-apply-dynamic-relocs`、`--no-relax`、`--icf=all`，以及此前试过的页大小、separate-code、rosegment、norelro、hash-style 参数，都不能复现模板的顺序。结论：当前工具链无法复现历史链接器的动态符号顺序，因此 `.text` 无法做到逐字节一致；但指令序列逐条一致，符号集合一致，依赖一致，差异只是跳转表（PLT）和全局偏移表（GOT）槽位顺序造成的地址不同，不影响功能。证据：`out/hishell-acceptance/` 下的 `exp4-cb2bbc`、`exp5-6c1c86`、`exp6-ad4b0f`、`exp7-422056`、`exp8-8d28ea`。

**处理方式：归档，不再尝试。** 历史字节等价不再作为目标；重复构建一致由门禁保证（第 5 节）。头文件目录映射纳入构建规则后门禁哈希随之变化，第二轮的值见第 5 节。

## 5. 四种结论与验收门禁

以下四件事必须分别记录，任何一项不能代替另一项：

| 结论 | 含义 | 现有证据 | 状态 | 是否门禁 |
| --- | --- | --- | --- | --- |
| 历史制品字节等价 | 新最终件命中旧 `expected_artifact` 的整包摘要 | 0/4 命中。第二轮五个配方（含 arc4）的成员清单、非 ELF 内容（`RECORD` 除外）、`.rodata`、`DT_NEEDED`、搜索路径一致；`.text` 8 个可对照扩展的指令序列一致、仅地址立即数不同，apsw `testextension.so` 的 `.text` 逐字节一致，动态符号集合一致；`_unicode` 无可比历史件；`RECORD`、容器、`.codesign` 按各自规则不同 | 未达成，**已归档**：当前工具链无法复现历史链接器的动态符号顺序；头文件目录路径差异已由映射消除 | **否**，只作诊断参考 |
| 同配方重复构建一致 | 同一配方两次独立构建的最终件 A、B 逐字节相同 | 真机门禁：第二轮五个配方两轮签名前后整包 SHA-256 一致（见下表），映射前的各轮也一致（`device-compare/consistency-report.md`）；反例：改动源码包一个字节被“源码缓存摘要不符”阻断，加入必然失败的测试被“功能测试失败”阻断 | **已通过**（aiocsv、acefile、aiohttp、apsw、arc4） | **是**，已满足 |
| 结构与依赖等价 | 成员清单、`DT_NEEDED`、搜索路径、非 ELF 内容与旧基准一致 | 第二轮真机对照：五个配方（含 arc4 的旧模板对照）全部一致 | **已通过**（真机，五个配方） | 必要条件，不是充分条件 |
| 目标机功能等价 | 在鸿蒙 PC 上安装并运行同一组测试 | 真机门禁中的功能测试通过（五个配方） | **已通过**（门禁所含测试） | **是**，已满足 |

真机门禁的整包 SHA-256 只列前 12 位，完整值见 `out/coordination/status.md`；证据是 `out/hishell-acceptance/accept-14e2eb/gate/` 下各配方的 `accept.json`。这是加入头文件路径映射与 `METADATA` 修补之后的值（第二轮，accept-14e2eb）；映射前的值（accept-6d80bb、accept-389da1）作为历史记录保留在 `device-compare/consistency-report.md`：

| 配方 | 签名前 | 签名后 |
| --- | --- | --- |
| aiocsv 1.4.1 | `5958856c…` | `45d5deb2…` |
| acefile 0.6.14 | `68a75d25…` | `b609e3c7…`（与映射前相同，其扩展没有头文件断言） |
| aiohttp 3.13.1 | `6c798a6b…` | `20635f5e…` |
| apsw 3.53.4.0 | `cb574dd2…` | `5cd62fdc…` |
| arc4 0.5.0 | `1676d8ac…` | `59ab58ec…` |

**历史字节等价为何不作为门禁。** 历史制品产生于另一个环境：历史运行库 libpython 没有摘要记录（旧脚本不在证据目录，未核对），容器字节也没有冻结（aiohttp 发布件已证明同一成员内容可以对应不同的整包摘要）。旧模板记录的去签名摘要已由 `compare_wheels.py` 对照：10 个 ELF 新旧全部不同，差异来自 `.text` 地址立即数、符号表与调试节和 `PT_GNU_RELRO` 对齐字段，不在签名本身，因此也不改变本段的结论。编译参数和链接依赖现已查明并与历史一致；`.text` 剩余的地址立即数差异来自动态符号排列顺序，当前工具链无法复现，已归档（第 4 节）。在这些输入无法恢复的情况下，追求跨环境的整包一致既做不到，也检验不了。旧模板和发布件中的 ELF 继续用于归因，不再作为放行条件。

**门禁如何执行。** `ohos-pypi-port/tools/accept.py` 只在鸿蒙 PC 原生 CPython 3.12 下以 `python -I` 运行，自身不构建：每一轮在全新工作目录用各自的锁定输入副本调用 `builders/build.py --mode native --self-sign`，两轮固定 `SOURCE_DATE_EPOCH=315532800`、`PYTHONHASHSEED=0`、区域设置和时区，然后比较两轮的签名前原件和开发自签副本。任一整包 SHA-256 不同即阻断，成员、权限、ELF 和 `RECORD` 的差异只用来解释原因；功能测试失败同样阻断。门禁已在真机执行并通过，第二轮五个配方的签名前、签名后摘要在两轮之间一致（上表）。通过的报告是本地非正式记录，不是发布记录。

### 第三轮复核（最终代码）

最终代码在真机上再跑一轮门禁，证据是 `out/hishell-acceptance/accept-4365e5/gate/` 下各配方的 `accept.json`。五个 setuptools 配方（aiocsv 1.4.1、acefile 0.6.14、aiohttp 3.13.1、apsw 3.53.4.0、arc4 0.5.0）各跑两轮，全部通过；每轮的签名前、签名后整包 SHA-256 与上表第二轮的值完全相同，哈希表不需要改动。这一轮同时确认了四项记录：编译参数中已无 `-Werror=timestamp`；`toolchain.git` 记录为 `/data/service/hnp/bin/git`（2.45.2）；环境白名单为七个变量；各轮构建日志中没有 `unknown warning option` 行。同一次运行还在真机上跑了单元测试：25 个模块共 371 个用例，除 `test_run_profiles` 的 1 个间歇性失败（已修正，改为按标准输出的 `Profiles:` 行选择目录）外，全部通过或按前提跳过。apsw 的首次尝试因源码下载遇到 HTTP 503 而没有产出（`apsw-attempt1`），改用只读源码缓存重跑后通过；这是网络问题，不是哈希问题。

**结论不变。** 新流程在最终代码上仍是同一配方两次独立构建逐字节一致；与历史 wheel 的整包字节级一致不可达，原因仍是历史签名、未冻结的时间戳和当前工具链无法复现的链接器符号顺序（第 4 节）。

### 旧配方自身的可重复性（真机重跑）

为回答“旧配方自己重复编译两次能否哈希一致”，把历史 `build/build.sh` 原件（摘要与固定清单一致）在鸿蒙 PC 上原样运行，证据在 `out/old-recipe-repeat/70ae41/`。运行时不改脚本，只用脚本自带的 `MIGBOT_*` 变量指向本机工具：SDK 26.0.0.201 的 clang、ld.lld、llvm-ar、llvm-readelf、binary-sign-tool，DevBox 安装的 bash 5.3.0 与 patchelf，以及 pkgconf 3.0.4。`TMPDIR` 设在任务目录内；`MIGBOT_NATIVE_PYTHON_RUNTIME_LIB` 指向任务目录内的 `libpython3.12.so.1.0` 副本，因为设备 sysconfig 的 `LIBDIR` 不存在。与历史记录环境相比有以下差异：SDK 26.0.0.18 → 26.0.0.201，Python 3.12.9 → 3.12.15，GNU ar 2.45 → llvm-ar，pkg-config 0.29.2 → pkgconf，bash 路径不同，`TMPDIR` 不同。

**aiocsv 的结果。** 三次有效构建的签名前原件 `.replay-raw.whl` 分别保存在 `aiocsv/run-A-3/keep/`、`aiocsv/run-B-1-keep/` 和 `run-A2-logs/keep-A-run2/`，与历史模板的对照报告是 `compare/oldA-raw-vs-template.json`。

1. 三次构建的签名前原件整包 SHA-256 各不相同：`00c7bf43…`、`881c3a0e…`、`367cd8f7…`。
2. 14 个成员的内容三次全部逐字节相同，成员顺序、权限位、压缩方式也相同；不同的只有 6 个 ZIP 条目的时间戳（`_parser…so` 和 5 个 `dist-info` 文件），取自构建时钟（例如 00:22:50 与 00:25:18 UTC）。原因与脚本一致：脚本第 9152 行 `unset SOURCE_DATE_EPOCH`，归档重排程序不恢复时间戳。
3. 今日旧脚本构建的 `aiocsv/_parser.cpython-312-aarch64-linux-ohos.so` 整文件 SHA-256 为 `39bee108…`，与新配方的真机产物（`out/hishell-acceptance/accept-4365e5/gate/aiocsv/round-1/dist/` 中的同名成员）逐字节相同。两件 wheel 的 14 个成员中 13 个内容相同，只有 `RECORD` 不同，成员顺序也不同。
4. 历史模板的同一 `.so` 为 `1eb4b3c5…`（`.text` 为 `399be4b8…`）；今日旧、新两件的 `.text` 均为 `e786d7b8…`，去签名摘要均为 `98909f74…`（模板为 `b502a336…`）。
5. 旧脚本运行到“校验无签名 ELF 身份并恢复 execution 的 .codesign 元数据”一步时，因去签名摘要与记录不同而拒绝贴回历史签名，以退出码 1 结束，没有走到整包 SHA 门禁。

**aiohttp 的结果。** 输入是历史 `build.sh` 原件和从 PR 补丁提取的 `manifest.yaml`，其中记录的 `build_sh_sha256` 与脚本一致；证据在 `aiohttp/device2/`，对照报告是 `compare/oldA-aiohttp-*.json` 和 `compare/oldB-aiohttp-*.json`。

1. run-A 的首次构建失败，日志原文为“任务级链接隔离 wrapper 挂不上（编译器起不来：…/native/llvm/bin/clang）——不是库编不过”，脚本按自带的兜底策略去掉 `CFLAGS`、`CXXFLAGS`、`CPPFLAGS`、`LDFLAGS` 后重试成功；run-B 的首次构建直接成功。两份签名前原件的整包 SHA-256 为 `4c0cce5f…`（578133 字节）和 `9689dd68…`（493842 字节），82 个成员中 5 个内容不同：`RECORD` 和 4 个 `.so`。
2. 兜底路径的产物（run-A）对历史模板：4 个 `.so` 的 `.text` 与 `.rodata` 均不同，`.data`、`.data.rel.ro`、`.bss` 和全部 `.debug_*` 节也不同。
3. 正常路径的产物（run-B）对历史模板：4 个 `.so` 的 `.rodata` 相同，`.text` 不同，属于地址排布，与 aiocsv 的情况相同。
4. 正常路径的产物（run-B）对新配方的真机产物（`out/hishell-acceptance/accept-4365e5/gate/aiohttp/round-1/dist/`）：`_http_writer` 的 38 个节全部相同，即整文件相同；`_http_parser`、`mask`、`reader_c` 只有 `.text` 与 `.codesign` 不同，其余 36 个节相同。4 个扩展去掉立即数和分支目标后的指令序列全部相同，指令数相同（54137、7073、4731、29731）。
5. 两次运行都停在脚本的 ELF 身份门禁（“去除 .codesign 后 ELF 仍不一致 … 恢复 execution .codesign 失败”），退出码 1。

aiohttp 旧配方在同一环境下两次构建的内容不一致，原因是脚本的兜底重试改变了编译参数；脚本第 9694 行自己也提示“产物可能不可复现”。正常路径下，旧配方今日编译出的代码与新配方相同，差异只有链接地址排布：旧脚本经包装器链接，新配方直接调用 clang 和 lld。

**apsw 的结果。** 输入是历史 `build.sh`、`manifest.yaml`，以及配方根目录下的 8 个补丁（`patches/`）和源码包（`sources/`），均从历史克隆同步；证据在 `apsw/attempt-2-pull/`，对照报告是 `compare/oldB-apsw-*.json`。

1. run-A、run-B 都完整构建成功（各约 95 秒）。两次签名前原件的 38 个成员内容全部相同；整包 SHA-256 不同（`bebb8840…` 与 `cb120f5c…`），差异只有 17 个 ZIP 条目的时间戳（取自构建时钟），权限位、压缩方式、成员顺序相同。
2. 正常产物对历史模板：`__init__` 与 `_unicode` 的 `.rodata` 相同、`.text` 不同（地址排布）；`testextension.so` 的 `.text` 与 `.rodata` 都与模板相同。
3. 正常产物对新配方的真机产物：`__init__…so`（442037 条指令）与 `testextension.so` 整文件相同；`_unicode…so` 只有 `.text` 与 `.codesign` 不同，其余 36 个节相同，指令序列相同（104310 条）。
4. 两次运行都停在 ELF 身份门禁（“去除 .codesign 后 ELF 仍不一致: apsw/__init__.cpython-312-aarch64-linux-ohos.so expected=5f44fefb… actual=d5a4143c…”），退出码 1；新配方的同一成员的去签名摘要也是 `d5a4143c…`。

**acefile 的结果。** 旧脚本要求解释器与记录完全一致（Python 3.12.9，且可执行文件的 SHA-256 等于记录值），没有回退；设备上只有 3.12.15，两次运行都立即退出（“找不到与 execution 记录版本/SHA256 一致的 Python：3.12.9”），没有产物，本实验未能覆盖。证据在 `acefile/`。

**结论。** 旧配方的整包不可重复，原因是时间戳；aiocsv、apsw 的成员内容可以重复，aiohttp 因兜底重试出现内容不一致。三个包在正常路径下今日编译的产物与新配方的代码相同：aiocsv 与 apsw 的部分扩展整文件相同（aiohttp 的 `_http_writer` 也是），其余只有链接地址排布不同。这说明新旧哈希不一致不是配方转换引入的。旧配方自身也无法复现历史 `.text`，差异来自历史环境与当前环境不同；第 4 节的归档结论不变，证据加强。acefile 未能覆盖。

## 6. 静态诊断与严格判定

以下命令从 `migration/` 根目录执行，供后续在具备工具的受控环境使用。输入均作为数据读取；不运行旧 shell、导入 wheel、安装包或恢复模板中的二进制载荷。不要将待审目录加入模块搜索路径。

### 只有旧脚本模板时

[compare_wheels.py](../tools/compare_wheels.py) 的 `--template` 模式直接读取旧 `build/build.sh` 内嵌的 wheel 模板。`PACKAGE` 取 `aiocsv`、`acefile`、`aiohttp`、`apsw` 之一；`BUILD_SH` 必须是与[四包固定清单](../tests/fixtures/historical-wheel-members.json)中 `build_sh_sha256` 逐字节一致的脚本，`NEW` 是同阶段、同文件名的候选 wheel。

```sh
python -I tools/compare_wheels.py --template aiocsv "$BUILD_SH" "$NEW" --json
```

工具的处理顺序和判定规则：

1. 先核对固定清单自身的 SHA-256，再核对脚本 SHA-256；任一不符即 `baseline_mismatch`，不读取候选件。PR 的统一 diff 须先还原为上述脚本字节（例如对空树应用补丁），工具不接受 diff。
2. 只在清单 `template_lines` 指定的行范围内定位含 `member_order` 的唯一 JSON 对象，要求恰好一个；JSON 重复键、`NaN` 等常量均视为基准无效。模板的成员名集合和 ELF 成员集合还须与清单一致。
3. 从脚本中唯一的字面量 `EXPECTED_WHEEL_SHA256` 取旧整包摘要作为基准；`--expected-old-sha256` 若给出，必须与它相同，否则报错，防止用发布索引或新件摘要替换基准。脚本声明 `EXPECTED_WHEEL` 时，候选件文件名必须一致。
4. 候选 wheel 走与双文件模式相同的成员解析和安全检查。模板记录的成员摘要、`elf_needed`、`.text` 摘要、`codesign_sha256`、`codesign_neutral_sha256` 分别对候选件的 `sha256`、`needed`、`text_sha256` 及同名字段；候选件 ELF 没有 `.codesign` 节时 `codesign_neutral_sha256` 为 null，并附 `codesign_neutral_note` 说明；模板没有记录的权限、时间戳、压缩参数不参与比较，也不会以空值报成差异。
5. 退出 0 当且仅当候选件整包 SHA-256 等于脚本中的旧摘要；模板字段全部相同而整包不同时仍退出 1，并提示容器字段不在模板内。2 表示基准或输入不可信、解析失败或工具不可用。

模板记录的是签名后的最终件，因此 `NEW` 应使用开发自签副本；`.text` 摘要与签名阶段无关，成员全文摘要则包含 `.codesign` 节。`codesign_neutral_sha256` 是把 `.codesign` 节字节置零后对整个成员取的 SHA-256，算法与旧脚本一致，用来对照签名之外的成员内容；`sign_neutral_sha256` 同时置零 `.codesign` 节和 `PT_GNU_RELRO` 的 `p_align`，用来检验新流程自身的签名是否只改写了这两处。标准输出为 JSON 时先看 `status`、`expected_old_sha256` 与 `new_sha256`，再看 `order_changed`、`removed`、`added` 和按成员列出的 `changed`。

`--template` 模式的解析器已按真实模板结构（wheel-archive-template/v1：`member_order` 为对象列表，每项含 `name`、`sha256`，ELF 成员另有 `elf_needed`、`elf_section_sha256`、`codesign_sha256`）实现，并通过离线测试（[test_compare_wheels.py](../tests/test_compare_wheels.py)）；真机逐层对照使用的是下面的双文件模式。

### 有旧原件，或需要检验两次独立构建时

同一工具的双文件模式提供同阶段两份 wheel 的严格字节比较；真机逐层对照（`out/equivalence/device-compare/`）即由此模式完成。旧件须给出可信整包摘要；A/B 比较则由构建编排保证两件来自不同工作区，工具自身不验证独立性。

```sh
python -I tools/compare_wheels.py "$OLD_WHEEL" "$NEW" --expected-old-sha256 "$EXPECTED" --json
python -I tools/compare_wheels.py "$FINAL_A" "$FINAL_B" --json
```

两个示例是独立门槛，分别保留退出码和报告；不得用后一条成功覆盖前一条失败。退出 0 才是所给两件逐字节相同，1 为不同，2 为输入、基准或解析错误。无旧原件时，不能声称完成直接字节比较。两种模式都不替代完整 wheel 审核、SDK 签名检查或功能测试。

### 工程集成的失败定位

1. **固定输入**：记录配方提交、脚本与模板身份、工具链和依赖锁、目标运行库、构建模式、签名策略、确定性时间参数。每次使用干净工作区，最多共用只读且验过摘要的输入缓存。缺少关键证据标为阻塞，不沿用其他版本或轮次的通过状态。
2. **保存分界点**：依次保留组装树清单、对象文件与链接映射、后端原件、规范化未签名件、签名后 ELF 和最终 wheel。每阶段记录文件大小、完整 SHA-256 与实际命令。先定位最早不同的一层，再改变单个变量复验；不得覆盖原始证据。
3. **分别设门**：历史重放比对冻结摘要，只作诊断；独立构建逐字节比对 A/B 最终件；再单列目标机运行验证。只有路径、依赖或代码节相同一律不足以放行。已知随机签名、不可取得旧签名或缺少原生执行证据时，明确列出未达到的门槛，不能通过换标签、复制历史内容或忽略 `RECORD` 解决。

### 遗留事项

**换回历史 SDK 版本的实验尚未进行。** 历史环境的链接器是 SDK 26.0.0.18 的 ld.lld；华为开发者联盟公开的版本说明和全部版本列表里没有 26.0.0.18（鸿蒙电脑版 DevEco Studio 的公开版本自 Beta1 26.0.0.201 起），DevBox 工具源只有 commandline-tools 26.0.0.201，安装接口没有版本参数。要进行这项实验，需要先取得 26.0.0.18 的安装包；查询记录在 `out/old-recipe-repeat/70ae41/sdk-query/`。
