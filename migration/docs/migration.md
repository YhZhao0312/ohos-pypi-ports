# 从旧 GitCode 配方生成静态预览

`tools/migrate.py` 只生成供人复核的候选，不提交、不发布、不调用构建器或官方校验器。它不执行、导入或展开旧脚本，不下载源码，不解压或应用补丁。**退出 0 也不表示配方通过校验**。不要把整个暂存目录复制到 `archives/`。

**占位符说明**：文中的 `<OHOS_TARGET>` 代表鸿蒙目标三元组，`<OHOS_SYSCONFIGDATA>` 代表目标解释器的 sysconfig 模块名。它们只是语义占位，真实取值见 目标仓的 `builders/core/runtime.py` 和对应的旧 PR；本文不伪造，也不改写正式 ABI。

## 适用范围

工程的主工作平台是**鸿蒙 PC**，整理配方、审查和原生构建都在其上进行。旧仓里的 `native` 是旧流程在鸿蒙 PC 上运行的方式，不是新入口已经支持 `--mode native` 的证据。静态预览不选择运行时，也不产生 `host`、`cross` 或目标测试结果。参见[鸿蒙 PC 原生接入工程要求](../../ohos-pypi-port/docs/platform-transition.md)、[工程指南](../../ohos-pypi-port/docs/engineering-guide.md)和[新旧构建等价性](build-equivalence.md)。

## 依赖与用法

使用 Python 3.10+ 和 PyYAML 6.x。迁移工具不依赖 SDK 或编译器，不必改动构建环境。工具解释器须能以 `-I` 导入 PyYAML；临时目录、权限和符号链接检查须符合预期。

从迁移工程根目录执行。`REPO` 指向可信正式配方仓，`--repo` 省略时按脚本位置选择同级 `ohos-pypi-port/`。该选项在预览阶段只用于保护目标仓 `archives/`，不执行该仓代码。先将 `MIGRATE_PY` 设为独立工具环境的解释器路径，`LEGACY_AIOCSV`、`LEGACY_APSW`、`LEGACY_A3S` 分别指向旧仓或 PR 快照的只读目录。`STAGE_PARENT` 是已存在、个人可写且位于输入与目标仓 `archives/` 之外的目录。没有 `mktemp` 时，用工具环境的 `tempfile.mkdtemp` 创建等价的独占暂存根。不要在旧仓目录中启动解释器。

```bash
set -eu
REPO=../ohos-pypi-port
"$MIGRATE_PY" -I -B -c 'import sys, yaml; print(sys.version, yaml.__version__)'
"$MIGRATE_PY" -I -B -m unittest discover -s tests -p test_migrate.py -v
stage=$(mktemp -d "$STAGE_PARENT/ports-migration-XXXXXXXX")
"$MIGRATE_PY" -I -B tools/migrate.py --repo "$REPO" "$LEGACY_AIOCSV" --out "$stage/aiocsv"
"$MIGRATE_PY" -I -B tools/migrate.py --repo "$REPO" "$LEGACY_APSW" --out "$stage/apsw"
# 扁平的 PR 快照是反例，必须返回 1，不能当成可用的 sdist。
rc=0
"$MIGRATE_PY" -I -B tools/migrate.py --repo "$REPO" "$LEGACY_A3S" --flat --out "$stage/a3s-lane" || rc=$?
test "$rc" -eq 1
printf '暂存根：%s\n' "$stage"
```

常规输入是 `build/manifest.yaml`、`build/build.sh` 和可选的 `patches/`。`--flat` 仅将前两个文件名改为 `build_manifest.yaml` 和 `build_build.sh`。输出必须是一个**尚不存在**的目录，不得位于输入或目标仓 `archives/` 内；拒绝已有目录、指向正式目录的别名、符号链接补丁及不安全的补丁路径。用新的 `stage` 重跑，可用 `diff -r 旧暂存根 新暂存根` 比较；输出不写当前日期、绝对工作路径或随机 ID。

| 退出码 | 结果 | 处理方式 |
|---|---|---|
| 0 | `needs_review` | 已生成候选，仍有人工复核项。 |
| 1 | `blocked` | 已输出诊断及不完整候选；按 `review.json` 中 `blocking: true` 定位冲突、缺失或不支持的字段。 |
| 2 | 输入、路径、解析或写入错误 | 看 stderr；不要使用可能残留的部分输出。换新目录再运行。 |

## 复核顺序

1. 在 `review.json` 查看 `inputs_sha256`、`legacy` 和 `script_literals`。脚本只匹配行首的简单赋值与有限数组，行号是文本证据，不代表代码会执行。重复 YAML 键不采用最后一个值；清单和脚本的包名、版本、来源、后端、预期 Wheel 或补丁顺序不一致时记录冲突。`replay.build_sh_sha256` 与脚本原始字节另行比对。不能用历史 `built`、旧 Wheel 摘要或镜像地址证明可复现。
2. 检查 `port.json`。`software` 规范化为 Python 包名，保留版本字面值，`build.system` 映射到已知后端。仅一致的历史 CPython OHOS Wheel 身份用于提取 `platform_tag` 和 ABI。只自动映射 `sdist`、HTTPS 地址和声明的 SHA256；不猜测 `crate`、Git、覆盖或子模块如何重建。`requirements.build` 是旧 `build.dependencies` 初稿，须剔除回放工具并分清构建、原生和运行依赖。不要把构建日期当发布日期、固定解释器当上游版本范围，或用包名猜导入名。
3. 对照 `resource_hints` 的脚本行号和截断片段，复核额外归档、测试文件及缓存还原行为。扫描不能识别全部动态下载、条件、内嵌代码或隐含环境；它不读取 `sources/` 的内容。必要时人工提炼受限资源和操作，不能直接移植回放脚本。
4. 依据 `patches_applied` 顺序核对 `review.json` 的 `patches` 旧新路径。工具仅按字节复制声明且可定位的补丁，重编号并计算 SHA256，不会推断未声明文件的顺序。检查 `-p1`、补丁内容、来源、转发情况、上游应用版本、问题链接和描述；缺少证据的字段留空缺，不伪造占位值。
5. 根据固定提交和上游证据另行补全迁移信息、依赖、`provides`、运行时范围及实际功能测试。完成独立审查后再进行正式规范校验、构建和验收。`review.json` 不是标准配方或发布记录。

## 旧仓证据与正式配方

以 [aiocsv PR #1](https://gitcode.com/ohos-pc-tpc-python/aiocsv/pull/1.diff) 为例，旧 `build.sh` 选择系统 Bash 和解释器、准备工作目录并重放工具链。清单记录 CPython 3.12.9、`<OHOS_SYSCONFIGDATA>`、Clang/LLD 15.0.4、GNU ar/ranlib 2.45 和 wheel 标签 `cp312-cp312-ohos_aarch64`。这些是旧环境的线索，不是目标机的系统版本、SDK API、可执行路径或已安装工具清单。保留版本、来源和摘要；重新探测目标解释器、头文件、链接库、可写目录和签名工具。不要将个人目录、系统工具路径、私有快照或旧 Wheel 的改标签步骤直接写入配方。

`review.json` 的 `blocked` 不会自动变成正式 `port.json` 的 `blockers`。须核对固定提交、PR diff、PyPI 对应版本 sdist 字节及 `pyproject.toml`，把未解决的目标库、配置或来源写清楚；无可信主源码时保留在暂存区。预览能识别的 `abi3`、`cffi`、`hatchling` 等也不等于[执行器](../../ohos-pypi-port/builders/core/executor.py)支持。`requirements.host` 表示 Conan 目标依赖，不是 `--mode host` 的 Python 工具。

仅在人工整理好正式配方后，从迁移工程根目录用 `VALIDATE_PY`（具备规范工具依赖的解释器）和 `SPEC`（固定的 `ohos-ports-spec` v0.1.1 根目录）校验目标仓的整个 `archives/`：

```bash
"$VALIDATE_PY" -I -B "$REPO/tools/validate.py" --repo "$REPO" --spec "$SPEC" --strict
```

[校验包装器](../../ohos-pypi-port/tools/validate.py)在临时目录创建指向 `archives/` 的 `packages` 符号链接，运行环境须具备这项文件系统能力。它不检查暂存候选的迁移等价性，也不代替目标仓 `build/build.json` 检查、构建或功能测试。

## 旧输入的静态预览

以下是旧输入的静态预览结果，不是当前 `archives/` 的补丁统计。例如 APSW 旧清单的 8 个补丁之外，新配方另有 `0009`、`0010` 两个涉及交叉构建的补丁，迁回原生时须逐项复核。

| 旧输入 | 静态预览 | 仍需处理 |
|---|---|---|
| aiocsv 1.4.1 | `needs_review`，sdist，0 个补丁 | 清单 `build.makedepends` 为 setuptools，脚本内嵌 `makedepends=()`；核实依赖分类和测试。 |
| APSW 3.53.4.0 | `needs_review`，sdist，8 个补丁 | 同样存在依赖差异；`build.sh` 第 10402 行涉及 SQLite、SQLAR、zlib，第 10412 行还原原测试输入，须单独核实。 |
| a3s-lane 0.4.0 | `blocked`，不写候选 `source` | PR 快照的 `source.kind=crate` 不能作为标准 sdist；脚本实际摘要也不同于清单声明。 |

## 解析边界

使用 PyYAML `SafeLoader` 的节点组合接口，不构造 YAML 对象；拒绝显式标签、锚点、别名、合并键、多文档和过深输入。单个清单最多 4 MiB、脚本 16 MiB；补丁单个最多 8 MiB、合计 32 MiB。静态预览不替代对不可信输入的隔离：使用只读、运行期间不变的旧仓快照和个人可写的独立暂存根；脚本片段及补丁也应当作不可信数据处理。
