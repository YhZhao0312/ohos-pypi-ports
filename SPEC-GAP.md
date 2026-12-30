# SPEC-GAP：ohos-pypi-port 与 ohos-ports-spec 的格式差异及上提建议

> 本文是静态研究结论，只读对照本工程的配方、Schema、实现与上游规范的固定提交源码；未编译、未运行测试、未运行校验器、未连接设备。文中标注"静态推断"的条目是按源码逻辑推出的结果，未经实际执行确认。本文不是构建系统的输入，不被任何脚本读取。

## 0. 结论摘要

| 编号 | 结论 | 归类 |
| --- | --- | --- |
| R1 | 本工程的 `package.json`、`port.json`、`compat.json` 在**字段层面**与上游 HEAD 基本同构：九个包三类文件使用的字段全部在上游 Schema 之内，没有私有字段。差异集中在**目录名**（`archives/` vs `packages/`）和**构建器支持范围**（上游允许、本工程拒绝）。 | — |
| R2 | 真正的**标准缺口**有五处：① 主源码之外的额外固定输入及其组装步骤（本工程 `build/build.json`）；② 就地 ELF 签名后的产物身份与签名前证据（上游只描述 detached 签名或 sigstore 地址）；③ 构建记录对 `build/` 下被引用文件（含额外输入声明）的来源记录；④ 上游重现性规则没有任何证据字段——既无输入集合的指纹，也无同一输入下多次构建的摘要，本工程强门禁所需的正是这两样加签名前后两阶段的比较；⑤ 迁移来源的固定提交：旧仓库的提交号只能留在 `review.json` 的证据和人工核对记录里，`migration` 没有对应字段（§12.1、§14.4）。 | B |
| R3 | 上游自 **v0.3.0 正式版**起（HEAD 同样）对 `category_source: auto` 的包要求 `upstream.keywords` 与 `upstream.requires`，缺失报 `taxonomy/basis-missing`（错误级）。本工程唯一的 `auto` 包 typing-extensions 两项都没有，按校验器源码推断会得到两条该错误。这是**有源码依据的静态推断，未运行校验器**，依据见 §4.1。 | A |
| R4 | 建议上提的最小集合为八个可选字段，分属六条提案（§14.1–§14.5、§17.1），均不改动既有字段、不改变既有文件的校验结果：`ecosystem.inputs_file`（引用 `build/` 下的额外输入声明）、`artifact.signing` 与同一提案的 `audit.machine_ok`（就地签名的证据与签名后复核）、`provenance.build_files[]`（被引用的 `build/` 文件摘要）、`result.reproducibility`（强门禁所需：输入指纹、两次独立构建的制品摘要、签名前后两阶段的比较结论）、`provenance.build_mode` 与 `dependencies[].sha256`（原生门禁所需：原生还是交叉构建、依赖制品摘要，见 §17）、`migration.from_commit`。门禁的判定阈值本身不建议写进规范。最简结论见 §17.2。 | B→上提 |
| R5 | 不宜上提：`archives/` 目录名、`local-summary.json`、`review.json`、custom 钩子的 Python 接口、`options.build_isolation` 占位、构建器的策略性收窄（仅 sdist、仅 setuptools 交叉等）。理由见 §15。 | C |

## 1. 范围与锁定信息

| 项目 | 取值 |
| --- | --- |
| 上游仓库 | `OpenHarmonyPCDeveloper/ohos-ports-spec` |
| 核对方式 | `git ls-remote` 读取 `HEAD`、`refs/heads/main`、`refs/tags/*`；随后按提交号下载源码包到独立临时目录阅读 |
| 查证时间 | 2026-12-29T14:01:42Z（UTC） |
| **锁定提交** | **`e67ddf701c415e91b679e5820a3f295f3e002811`**（`HEAD` = `refs/heads/main`） |
| 该提交的工具版本 | `tools/validate` 中 `__version__ = "0.3.0"` |
| 该提交相对标签的位置 | 在 `v0.3.0`（`a3ed941c1c2d88459674aa111016ba8d8b12751a`）之后；`CHANGELOG.md` 含 `[Unreleased]` 段，内容为：拒绝带本地后缀的版本目录名、按生态读取分类器分隔符与版本号比较次序、若干说明文字改为生态中立写法。**Schema 文件在 Unreleased 中没有变更**，`schema_version` 仍为 1，`taxonomy_version` 仍为 1。 |
| 标签序列 | v0.1.0 → v0.1.1（`1a282573bf9548fafe7d2899f1092e10235947ed`）→ v0.2.0 → v0.3.0 |
| 本地 v0.1.1 参考副本 | 本次联网成功，**未使用**本地副本作为依据；下文所有上游引用均指向锁定提交。 |
| 源码引用形式 | `https://github.com/OpenHarmonyPCDeveloper/ohos-ports-spec/blob/e67ddf701c415e91b679e5820a3f295f3e002811/<路径>`，下文以 `spec:<路径>#<行号或定义名>` 缩写 |

主仓已分为 `migration/`（迁移与等价性工具、文档、测试）与 `ohos-pypi-port/`（配方、构建器、工具、测试）。**未加前缀的路径均相对于 `ohos-pypi-port/`**；位于 `migration/` 下的路径写出 `migration/` 前缀。正文有三类省略前缀的写法：构建器内部文件省略 `builders/`（如 `core/runtime.py` 即 `ohos-pypi-port/builders/core/runtime.py`）；配方内的文件省略 `archives/<首字符>/<包名>/`（如 `aiohttp/3.13.1/build/build.json` 即 `archives/a/aiohttp/3.13.1/build/build.json`）；§14–§16 与附录中不带 `spec:` 的 `schema/`、`tools/`、`docs/`、`examples/`、`templates/`、`CHANGELOG.md` 指上游仓库中已有或拟新增、修改的文件。文中引用的工程路径已逐一核对存在；上游路径以 `spec:` 前缀标识，`builders/runtimes.json` 是上游规定但本工程尚未入仓的文件，文中会单独注明。

### 1.1 正式版本与 HEAD 的区别

| 范围 | 内容 | 对本文结论的影响 |
| --- | --- | --- |
| v0.3.0 正式版（`a3ed941c…`）已含 | `upstream.keywords` / `upstream.requires` 字段及 `taxonomy/basis-missing`、`taxonomy/auto-mismatch` 检查；`tools/classify`；`taxonomy.json` 的 `facet_rules` | §4.1 与 §10 关于 typing-extensions 的推断**适用于 v0.3.0 及之后的全部版本**，不是 HEAD 独有 |
| 仅 HEAD（Unreleased） | 版本目录名带本地后缀报 `version/local-suffix`；校验与分类工具改为按生态 Schema 的 `x-*` 关键字取分隔符与版本比较次序；若干说明文字改为生态中立写法 | 本工程九个版本目录名都没有本地后缀，这些改动不改变对本文任何结论的判断 |
| 两者相同 | 六类 Schema 文件、`schema_version = 1`、`taxonomy_version = 1`、`when` 文法、`record_id` 规则 | §14 的提案以 HEAD 的 Schema 为基线，与 v0.3.0 的 Schema 没有差别 |

下文凡写"HEAD"处均指锁定提交；凡结论同时适用于 v0.3.0 正式版的地方会写明。

## 2. 归类口径

| 代号 | 含义 | 判定依据 |
| --- | --- | --- |
| **A** | 官方已支持但工程未实现 | 上游 Schema 或校验器已定义该字段/取值并有语义；本工程配方未使用，或构建器 `check_support()` / `create_plan()` 明确拒绝 |
| **B** | 标准缺口 | 本工程有稳定的实际需求与已落地的数据，上游六类 Schema 均无处表达，且该需求不局限于本工程 |
| **C** | 仅本地约定 | 本工程自己定义的文件、接口或策略，上游有意不规定（例如脚本内部接口），或不属于元数据格式问题（例如目录改名） |

一行可能同时属于 A 与 C（例如 `custom` 后端：上游有字段，本工程的钩子接口是本地约定）。

## 3. 目录布局矩阵

| 项目 | 上游（锁定提交） | 本工程 | 归类 | 说明 |
| --- | --- | --- | --- | --- |
| 适配仓库根目录下的包目录 | `packages/<首字符>/<包名>/`（`spec:docs/目录规范.md`"仓库布局"） | `archives/<首字符>/<包名>/` | C | 上游 README 把第一个适配仓库名写为 `ohos-pypi-ports`，目录名 `packages/` 是规范的一部分。本工程 `tools/validate.py` 在校验时建立 `packages → archives` 的符号链接视图再调用上游校验器，因此**校验结果与目录名无关**，但第三方按规范直接扫描本仓库会找不到 `packages/`。这是改名问题，不是 Schema 问题。 |
| 首字符目录 | 字母或数字，与规范化包名首字符一致 | `a/`、`n/`、`o/`、`t/`，九包全部一致 | — | 静态核对一致 |
| 版本目录名 | PEP 440 规范化版本，`!` 换 `_`，不含本地后缀（Unreleased 新增 `version/local-suffix`） | `0.4.11`、`0.6.14`、`1.4.1`、`3.13.1`、`3.53.4.0`、`0.5.0`、`2.3.3`、`3.13.0`、`4.16.0` | — | 无纪元、无本地后缀，静态核对一致 |
| 版本目录允许的条目 | `port.json` / `compat.json` 二选一，以及 `patches/`、`build/`、`tests/`（`spec:tools/validate` `VERSION_ENTRY_DIRS`） | 九个版本目录均只含这三类 | — | `build/build.json` 位于被允许的 `build/` 下，不会触发 `dir/unexpected-entry` |
| 包目录允许的条目 | `package.json` 与版本目录 | 九个包目录一致 | — | — |
| 运行时登记文件 | `builders/runtimes.json`（Python 生态规定位置） | 预期同一路径，但**文件未入仓**；缺省时 `core/runtime.py` 以本机探测值合成运行时 | A | `core/runtime.py` 的 `_registry()` / `_validate_entry()` 已按上游 `runtimes.schema.json` 读取，但仓库里没有这份文件，配方也都没有 `matrix`。 |
| 记录文件（构建记录、验证记录） | 不在适配仓库内，由 CI 推送到记录仓库或对象存储 | 不生成；以工作目录内的 `local-summary.json` 代替，并标 `unofficial: true` | A / C | 见 §11 |
| 构建器与工具 | 规范不规定；`packages/` 之外的内容由生态仓库自定 | `builders/`、`tools/`、`migration/tools/` | C | 规范只要求"版本目录与包目录里不出现约定之外的条目" |

## 4. 六类元数据文件矩阵

上游在 `spec:tools/validate` 的 `KIND_SCHEMA` 中登记六种 `kind`。逐类对照如下。

### 4.1 `package.json`（kind = package）

| 字段 | 上游 | 本工程九份文件 | 归类 | 说明 |
| --- | --- | --- | --- | --- |
| `schema_version` / `kind` / `name` | 必填 | 全部 `1` / `package` / 与目录一致 | — | — |
| `category` / `topics` / `taxonomy_version` | 必填；取值须在 `taxonomy.json` 内 | 全部填写，`taxonomy_version: 1` | — | 取值是否仍在 HEAD 词表内属运行校验器才能确认的事项，本文不判断 |
| `category_source` | `auto` 或 `manual`；`manual` 时 `notes` 必填 | 八份 `manual`（均带 `notes`），一份 `auto`（typing-extensions，无 `notes`） | — | — |
| `role` / `interface` / `languages` | 必填，非空数组，取值来自词表 facets | 全部填写 | — | — |
| `audience` | 可选 | 未使用 | A | 无实际需求 |
| `keywords` | 可选 | 未使用 | A | 无实际需求 |
| `maintainers` | 可选 | 未使用 | A | 无实际需求 |
| `upstream.{registry_url,homepage,source_repo,summary,license,classifiers,harvested_at}` | 必填，快照由采集工具写入 | 全部填写；`orjson` 的 `homepage` 为 `null`（上游允许） | — | — |
| `upstream.keywords` / `upstream.requires` | 可选；**自 v0.3.0 正式版起**，`category_source: auto` 且 `taxonomy_version` 等于当前词表版本的包，缺任一项即报 `taxonomy/basis-missing`（错误级，`--lenient` 不豁免） | 九份均未填写；typing-extensions 的 `upstream` 只有 `classifiers`、`harvested_at`、`homepage`、`license`、`registry_url`、`source_repo`、`summary` 七个键 | **A（R3）** | **静态推断的依据**（`spec:tools/validate` `_check_auto_basis`，由 `check_package` 调用）：条件为 `category_source == "auto"` **且** `taxonomy_version == 当前词表版本`（本工程为 1，上游 `taxonomy.json` 亦为 1）；随后对 `keywords`、`requires` 各判断一次"是否为列表"，不是则以 `error(...)` 追加一条 `taxonomy/basis-missing`，路径分别为 `/upstream/keywords`、`/upstream/requires`。因此 typing-extensions 预计得到**两条**错误；八份 `manual` 包在函数入口即返回，不受影响。`--lenient` 只跳过 `additionalProperties` / `unevaluatedProperties` 两类，对此无效。修复方向是补采这两项或改为 `manual` 并写 `notes`，不涉及规范变更。**本文未运行校验器，以上不是校验结果。** |
| 生态扩展部分 | 无 | 无 | — | 两边一致 |

### 4.2 `port.json`（kind = port）

见 §5 逐字段矩阵。总体：本工程 `port.json` 没有上游 Schema 之外的字段；差异全部是"上游允许、本工程拒绝"。

### 4.3 `compat.json`（kind = compat）

见 §9。本工程唯一一份 `compat.json`（typing-extensions 4.16.0）使用的字段全部在上游 Schema 内。

### 4.4 构建记录（kind = build-record）

| 字段组 | 上游 | 本工程 | 归类 |
| --- | --- | --- | --- |
| `record_id` / `identity` | 由 `kind` + 生态 + 包名 + 版本 + 运行时键拼接后取 sha256 | `local-summary.json` 只有 `name`、`version`、`runtime`，无编号 | A |
| `runtime` | 登记条目的完整信息（`key`、`name`、`version`、`abi_tag`、`abi_generation`、`kernel`、`api_level`、`arch`、`artifact_sha256`） | `runtime` 为 `core/runtime.py` 的解析结果，缺省探测时 `abi_generation`、`artifact`、`kernel` 为 `null` | A |
| `artifact` | Python 生态：`filename`、`sha256`、`size`、`url`、`published_at`、`signature`（detached 签名或 sigstore 捆绑包的地址，`null` 表示无签名） | `audit` 内有整包 `sha256`；另有 `self_signed_wheel` 路径与 `signed_audit` | A / **B**（见 §11） |
| `patches_applied` / `patches_skipped` | `{file, sha256[]}` / `{file, reason[]}` | `patches`（仅文件名列表）、`patches_skipped`（含 `file` 与 `reason`） | A |
| `provenance` | `repo`、`commit`、`path`、`port_sha256`、`source`、`toolchain[]`、`dependencies[]`、`builder_version`、`build_parameters`、`workflow_run`、`started_at`、`finished_at` | 均未生成 | A / **B**（`build/` 文件无来源记录，见 §14.3） |
| `result` | `build`、`test{verdict,passed,failed,errors,skipped,duration_sec,log_url,known_failures_hit}`、`failure` | 只有末行状态字符串与 `host_tests` 命令列表，无计数与日志地址 | A |
| `metadata_snapshot` | `category`、`topics`、`taxonomy_version`、`license`、`summary` + 生态 `ecosystem` 快照 | 未生成 | A |
| `audit` | Python 生态：`platform_tag_ok`、`needed_libs[]`、`search_path_ok` | `audit()` 输出 `tag`、`machine`、`elf_count`、`modules[]`、`sha256`；`target_link` 另记录链接模式 | A / **B**（见 §14.2） |

### 4.5 验证记录（kind = verify-record）

| 字段 | 上游 | 本工程 | 归类 |
| --- | --- | --- | --- |
| `record_id` / `identity` / `runtime` | 同构建记录 | 无 | A |
| `installed[]` | `filename`、`sha256`、`source`（`official`/`mirror`/`adapted`）、`built_from_source` | `backends/compat.py` 校验文件名与摘要后不落盘 | A |
| `test` | 与构建记录共用 `test-result` 结构 | 只运行 `test.commands`，不记计数 | A |
| `provenance` | `repo`、`commit`、`path`、`compat_sha256`、`runner`、`workflow_run`、`started_at`、`finished_at` | 无 | A |
| `result` | `verdict`（`pass`/`fail`）、`log_url`、`failure` | 无 | A |

后果：按 `spec:docs/流程规则.md`"状态"一节，`compatible` 必须由一份 `verdict: pass` 的验证记录推导；本工程的 compat 验证只产生非官方摘要，因此 typing-extensions 在规范意义上**不能进入任何对外状态**。

### 4.6 运行时登记文件（kind = runtimes）

| 字段 | 上游 | 本工程 `core/runtime.py` | 归类 |
| --- | --- | --- | --- |
| 顶层 `schema_version` / `kind` / `ecosystem` / `default` / `runtimes` | 必填，`additionalProperties: false` | `_registry()` 要求键集合**恰好**等于这五项 | — |
| 条目通用字段 | `name`、`version`、`abi_generation`、`api_level`、`arch`、`artifact{url,sha256}` 必填；`abi_tag`、`kernel` 可空 | 一致 | — |
| Python 生态扩展 | `linkage`（字符串）、`bundled_libs[]` | `_validate_entry()` 接受这两个字段但不使用其值 | A（语义未落地） |
| `matrix` 消费方 | 校验器据登记文件检查 `matrix.runtimes`、`matrix_note`、`when/never-true` | `create_plan()` 检查当前运行时是否在 `matrix.runtimes` 内；不检查 `matrix_note`；九份配方均无 `matrix` | A |

## 5. `port.json` 通用字段逐字段矩阵

"本工程行为"一列依据 `builders/core/plan.py`（`_load_recipe`、`_check_runtime`、`_patches`、`create_plan`）与 `builders/core/executor.py`（`check_support`）。

| 字段 | 上游约束 | 本工程行为 | 归类 |
| --- | --- | --- | --- |
| `schema_version` | 整数常量 `1` | 必须是 `int` 且等于 `1`（`True` 被拒绝） | — |
| `kind` | `port` | 必须等于文件名的 stem | — |
| `name` | 通用：`^[A-Za-z0-9][A-Za-z0-9._+-]*$`；Python：PEP 503 规范化 | `canonicalize_name(name) == name`，并要求父目录名与首字符目录名一致 | — |
| `version` | 通用：`^[A-Za-z0-9][A-Za-z0-9._+!-]*$`；Python：PEP 440 规范化 | `str(Version(v)) == v`，目录名等于 `v.replace('!', '_')` | — |
| `requires_runtime` | 可选；Python：PEP 440 说明符 | 用 `SpecifierSet` 对运行时版本求值 | — |
| `platform_tag` | 可选；Python：`^[a-z0-9_]+$` | 必须存在且等于 `ohos_aarch64`，否则拒绝 | A（收窄：上游允许其他标签） |
| `retag_from` | 可选；改过标签时填写 | 出现即拒绝 | A |
| `provides` | 必填，非空唯一数组；Python：模块名 | host 模式要求非空模块名列表并逐一验证导入来源；cross 模式不校验导入 | — |
| `source.type = sdist` | `{type, url, sha256}` | 唯一支持的来源 | — |
| `source.type = git` | `{type, url, commit}` | 拒绝（`only sdist sources are supported`） | A |
| `source.url` | 通用 `url`：任意协议头 + 非空白 | 额外要求 `https://`、无用户名、无控制字符，重定向逐跳复核 | C（比上游更严的策略） |
| `release_date` | 可选，`YYYY-MM-DD` | 七份填写，透传 | — |
| `matrix` / `matrix_note` | 可选；省略取登记文件默认矩阵；矩阵缺默认运行时时 `matrix_note` 必填 | 只检查 `matrix.runtimes` 成员资格；`matrix_note` 不检查；配方未使用 | A |
| `patches[]` | `file`（`patches/NNNN-<名称>.patch`）、`sha256`、`origin`、`forwarded`、`applied_upstream`、`bug`、`description` 必填；`when` 可选；编号从 0001 连续 | 按原始序列核对编号与摘要（跳过的补丁也核对）；按 `when` 分成应用与跳过两组；拒绝未登记文件。补丁元数据字段（`origin` 等）不校验，交给上游校验器 | — |
| `patches[].when` | 通用 `when` 表达式 | `core/conditions.py` 实现同一文法：六个变量、全部运算符、`and`/`or`/括号、所有分支均做语法检查 | — |
| `requirements.build` / `.run` | 字符串数组；Python：PEP 508 | 逐条要求在构建环境中已安装并满足版本 | — |
| `requirements.host` | 字符串数组；Python：Conan 配方引用 | 非空即拒绝（`blockers and Conan host requirements are not supported`） | A（九份配方中仅 numpy 使用） |
| `test.commands` | 字符串或 `{run, when}` 对象 | 对象形式按 `when` 展开为 `run`；随后每条必须匹配 `python tests/<路径>.py` | A（收窄：上游允许任意 shell 命令） |
| `test.script` | 可选，`tests/` 下路径；`commands` 为空时必填 | 出现即在执行器拒绝 | A |
| `test.requires` | 可选，PEP 508 | 出现即拒绝 | A |
| `test.timeout_sec` | 可选，默认 600 | 支持，默认 600 | — |
| `test.env` | 可选，字符串值对象 | 支持，经 `checked_env()` 过滤受保护变量 | C（过滤策略） |
| `test.known_failures[]` | 可选，`test`、`reason`、`upstream_issue` 必填，`when` 可选 | 按 `when` 筛选后放入计划，但执行器拒绝非空列表 | A |
| `blockers[]` | 可选；非空表示现在不能构建 | 非空即拒绝生成计划（numpy） | — |
| `notes` | 可选 | 七份填写，透传 | — |
| `migration` | 可选；`from_repo`、`legacy_status`、`legacy_path`、`migrated_at` 必填 | 七份填写，透传；写了 `migration` 的条目允许补丁 `origin`/`forwarded` 取 `unknown`（acefile 的 `forwarded: "unknown"` 依赖此规则） | — |
| `ecosystem` | Python 生态 `$defs.port` + `$defs.port_file` | 见 §6 | — |

## 6. Python 生态扩展逐字段矩阵

依据 `spec:schema/ecosystems/python.schema.json` 的 `$defs.port` 与 `$defs.port_file`。

| 字段 | 上游 | 本工程 | 归类 |
| --- | --- | --- | --- |
| `name` | 常量 `python` | 必须为 `python` | — |
| `backend` | `setuptools` / `meson-python` / `scikit-build-core` / `maturin` / `cffi` / `hatchling` / `custom` | `_BACKENDS` 只含前四个；`cffi`、`hatchling` 拒绝；**交叉构建只开放 `setuptools`**，其余三个有分派接口但 `check_backend()` 在 cross 模式拒绝 | A |
| `script` | `backend = custom` 时必填，`build/` 下任意路径 | 必须恰好是 `build/build.py` | A（收窄） |
| `config_settings` | 值为字符串或非空字符串数组 | 支持字符串与数组（orjson 的 `build-args: "--frozen"`）；custom 后端下拒绝 | — |
| `env` | 任意字符串键值 | 支持，经 `checked_env()` 过滤；严格链接模式下拒绝 `LDFLAGS` | C（过滤策略） |
| `env_overrides[]` | `{when, env}` | 按 `when` 合并到 `env` | — |
| `cross_file` | `build/` 下路径（meson 交叉配置） | 出现即拒绝 | A |
| `abi` | `cp` 或 `abi3`，默认 `cp` | 只接受 `cp` | A |

## 7. 主源码、额外资源与 `build/build.json`

### 7.1 主源码

| 项目 | 上游 | 本工程 | 归类 |
| --- | --- | --- | --- |
| 固定方式 | sdist 用 `url + sha256`；git 用 `url + commit` | 仅 sdist，`url + sha256`；下载后缓存于 `cache/<sha256>/data`，命中时复核摘要 | — |
| 来源记录 | 构建记录 `provenance.source` 与 `port.json` 的 `source` 结构相同 | `local-summary.json` 的 `source` 原样透传 | A（记录层面） |

### 7.2 额外资源（`build/build.json`）

| 项目 | 上游 | 本工程 | 归类 |
| --- | --- | --- | --- |
| 存在性 | `build/` 目录被允许，但**没有任何字段引用其中的额外输入声明**；校验器对 `build/` 下所有文本文件只做写死路径扫描（`_check_hardcoded_paths`） | 两份配方使用：`aiohttp/3.13.1/build/build.json`（1 个归档资源 + 1 步 `overlay`，29 个白名单路径）、`apsw/3.53.4.0/build/build.json`（6 个资源 + 6 步 `copy`，含两个来自旧仓库固定提交的单文件） | **B** |
| 结构 | 无 | `builders/schemas/build.schema.json`（"Python port build.json v1"）：`schema_version`、`resources{name: {type: file\|archive, url, sha256}}`、`prepare[]`（`fetch` / `copy` / `extract` / `overlay`）、`toolchain.requires[]`、`options.build_isolation`（仅可为 `false`）；运行期由 `common/resources.py` 的 `validate_config()` 以代码复核 | C（本地 Schema） |
| 与上游 Schema 的关系 | — | 文档自述"本仓 v1 扩展，不是上层规范的 port Schema" | C |
| 对构建记录的贡献 | `provenance` 只记 `port_sha256`，不记 `build/` 下文件 | `local-summary.json` 不记 `build.json` 的摘要 | **B** |
| 与 hook 的耦合 | — | `custom_runner.HookContext.resource(name)` 只能取到 `build.json` 中 `copy` 到 `resources/` 的资源 | C |

**为什么是标准缺口而不是本地约定**：apsw 的上游 `setup.py` 在构建时会自行下载 SQLite、zlib 等源码，这是上游行为；要把这类构建做成可复现、可审计的适配，必须在主 sdist 之外固定这些输入的地址与摘要，并声明它们如何进入源码树。这一需求对所有调用 CMake、`setup.py` 自动下载或 vendoring 的 Python 包都存在，与具体构建器无关。上游"制品的完整性"一节列出的 sha256 登记位置（源码包、补丁、运行时制品、验证制品、构建产物）恰好缺少"构建期额外输入"这一类。

### 7.3 `build.json` 各字段的归类细化

| 字段/动作 | 建议 | 理由 |
| --- | --- | --- |
| `resources{name → type, url, sha256}` | **上提** | 与上游 `source`、`patches[].sha256`、`runtimes.*.artifact` 同构，是最小、最无争议的部分 |
| `prepare[]` 的 `fetch` / `copy` / `extract`（含 `target`、`destination`、`strip_components`） | **上提** | 三种动作语义清晰：只下载缓存、复制到源码树或资源目录、解包到目录 |
| `prepare[]` 的 `overlay`（`target: source`、`strip_components: 1`、`include[]` 白名单） | **暂不上提** | 它依赖本工程"单根源码树 + 只补入白名单文件 + 拒绝覆盖"的实现模型；上游规范未定义源码树组装后的不变量，先上提会把实现细节固化成规范。可在前三类动作被接受后作为后续提案 |
| `toolchain.requires[]` | **暂不上提** | 它声明的是构建机上的工具名（如 `cmake`），不安装、不固定版本；上游 `provenance.toolchain[]` 是记录而非声明。两者如何对应需要先在规范层面决定"工具是否要声明" |
| `options.build_isolation` | **不上提** | 目前只允许 `false`，是占位；没有可表达的语义 |
| URL 仅限 `https://` | **不上提** | 本工程的传输安全策略，比上游 `url` 定义更严；可在生态仓库的流水线规则里保留 |

## 8. custom 后端与 hook

| 项目 | 上游 | 本工程 | 归类 |
| --- | --- | --- | --- |
| 声明方式 | `ecosystem.backend = "custom"` + `ecosystem.script = "build/<文件>"` | 同上，但 `script` 只能是 `build/build.py` | A（收窄） |
| 脚本接口 | **不规定**；`spec:docs/权限与安全.md` 只要求脚本登记在 `build/`、在隔离账户与临时目录运行、不写死本机路径 | `backends/custom_runner.py` 定义 `HookContext`：可选 `prepare(ctx)`、必需 `build(ctx)`；`ctx.run()`、`ctx.resource()`、`ctx.build_wheel()`；主进程从不导入配方代码，runner 在沙箱中被加载 | C |
| 构建模式 | 未限制 | host 专用，cross 未验证；不接受 `config_settings` | A（收窄） |
| 审核边界 | 由流水线决定 | hook 产出的 wheel 仍经外层 `audit()`；多产物拒绝 | C |

判断：hook 的 Python 接口是**执行器实现**，不是数据格式，上游有意不规定；把它写进规范会让规范与某一构建器绑定。但"hook 可能需要读取额外输入声明中的资源"这一点，是 §7.2 缺口的延伸：上提 `inputs_file` 后，hook 读取资源的方式仍由各构建器自定。

## 9. 兼容包（`compat.json`）

| 字段 | 上游 | 本工程（typing-extensions 4.16.0） | 归类 |
| --- | --- | --- | --- |
| `schema_version` / `kind` / `name` / `version` | 必填 | 一致 | — |
| `requires_runtime` | 可选 | `>=3.9` | — |
| `provides` | 必填 | `["typing_extensions"]`（分发名与导入名不同） | — |
| `source.artifacts[]` | 必填，至少一项 `{filename, sha256}` | 一项 `py3-none-any` wheel | — |
| `matrix` / `matrix_note` | 可选 | 未使用 | A |
| `test.commands` | 字符串或对象 | 一条字符串命令 | — |
| `test.script` / `requires` / `env` / `known_failures` | 可选 | `env` 支持；`script`、`requires`、`known_failures` 出现即拒绝；compat 整体不接受 `test.env` | A |
| `known_issues[]` | 可选，`description`、`upstream_issue` | 未使用（`notes` 代替） | A |
| `notes` / `migration` | 可选 | 有 `notes`，无 `migration` | — |
| `ecosystem.install` | `wheel` 或 `sdist`；校验器核对制品扩展名 | 只接受 `wheel`；`sdist` 形式的 compat 不支持 | A |
| 制品范围 | 生态未限制 | 必须是**单个** `py3-none-any` wheel，`Root-Is-Purelib: true`，拒绝任何 ELF 成员 | A（收窄：带原生扩展的通用 wheel 在上游是合法的 compat 候选） |
| 验证产物 | 验证记录 | 不生成；不交叉构建、不重打包、不签名 | A |

## 10. 校验、发布与流水线

| 环节 | 上游（`spec:docs/流程规则.md`、`spec:docs/权限与安全.md`） | 本工程 | 归类 |
| --- | --- | --- | --- |
| 校验工具 | `tools/validate`：按六类 Schema 校验 + 交叉检查（目录结构、补丁文件、`when`、分类取值、记录编号、写死路径、密钥类键名）；`--repo` 校验整仓，`--strict` 把警告算错误，`--json` 机器可读，`--lenient` 让旧标签工具忽略不认识的新增字段 | `tools/validate.py` 不自带规则，只建立 `packages → archives` 符号链接视图后转调上游校验器；`runtimes.json` 存在时以 `--runtimes` 传入 | C（薄封装） |
| 构建器侧校验 | 规范不规定 | `create_plan()` 与 `check_support()` 做第二层：目录身份、补丁编号与摘要、`when` 求值、运行时门槛、后端与依赖；`build.json` 由 `validate_config()` 校验 | C |
| 流水线环节 | 校验 → 构建 → 发布 → 定时兜底；构建任务用 GitHub Actions 矩阵下发 | `.github/workflows/` 为空目录，没有已配置的工作流 | A |
| 发布顺序 | 先上传产物 → 再写构建记录 → 最后进入清单 | 不发布；`executor` 成功后只写工作目录内的 `local-summary.json` | A |
| 令牌 | 只在发布环节使用，只对主分支有效；PR 阶段的构建无凭据；`port.json` 不写发布设置 | 配方中没有发布相关字段；`provenance/secret-like-key` 规则对本工程无对象 | — |
| 会执行的代码 | 只有 `build/` 下被引用的脚本、`tests/` 下被引用的脚本、`test.commands` 三处，全部登记在版本目录 | 一致；另通过 `BuildContext` 按阶段分配读写权限、隔离网络与继承环境 | C（实现更严） |
| 本地编排工具 | 规范不规定 | `migration/tools/regression.py`、`migration/tools/check_p1.py`、`ohos-pypi-port/tools/run_profiles.py`：串行执行规范校验、工程测试、计划、构建、自签复查与 compat 验证，写 `summary.json` | C |

**静态推断的校验结果**（未运行校验器，仅供核对时参考）：

- 九份 `package.json` 中，typing-extensions 在 v0.3.0 及 HEAD 下预计各报两条 `taxonomy/basis-missing`（`/upstream/keywords`、`/upstream/requires`），依据见 §4.1；这是源码推断，不是校验器的实际输出。
- 仓库内没有 `builders/runtimes.json`，与矩阵有关的检查预计给出 `matrix/no-registry` 警告；九份配方都没有 `matrix`，没有其他矩阵项。
- `build/build.json` 中不含上游列出的写死路径前缀，`_check_hardcoded_paths` 预计不报错；两份文件都不是 `script`/`cross_file` 引用的对象，不会触发 `script/missing`。

## 11. 重现性与签名前后证据

### 11.1 重现性

| 项目 | 上游 | 本工程 | 归类 |
| --- | --- | --- | --- |
| 规则 | "源码、补丁、配方、工具链和运行时都相同时，产物的 sha256 必须相同"（`spec:docs/流程规则.md`"版本号和重新发布"） | 没有同等强度的声明；`compare_wheels.py` 提供**比较**手段：整包 sha256、成员增删、共有成员的内容摘要/大小/模式/时间戳/压缩方式、ZIP 顺序、每个 ELF 成员的 `DT_NEEDED` 与 `.text` 摘要 | C |
| 输入固定 | `provenance.source` + `patches_applied[].sha256` + `port_sha256` + `runtime.artifact_sha256` | `local-summary.json` 记 `source` 与补丁文件名；`cache/` 以摘要为目录名；`build.json` 的摘要不入摘要文件 | A / **B** |
| 历史对照 | 无 | `migration/tests/fixtures/historical-wheel-members.json`：四个核心包的精确成员路径集合与 ELF 路径集合；`regression.historical_baselines()` 校验夹具自身摘要 | C |
| 版本号策略 | 产物版本号始终是上游版本号，不带本地后缀 | 一致；`create_plan()` 拒绝带本地后缀的目录名（`Version` 规范化后与目录名比较） | — |

**与上游规则的关系**：上游写明了重现性规则，却没有给出证明它所需的证据字段——没有输入集合的指纹，也没有同一输入下多次构建的摘要。本工程的强门禁"同配方独立构建"（`migration/docs/hash-diagnosis.md`）恰好要求这两样证据，再加上签名前后两个阶段的比较。它作为上提提案见 §14.5；本节不重复其内容。同一文档中的另一项验收"旧基准重放"以旧仓库的产物为基准，只对迁移期有意义，不属于可上提的内容。

### 11.2 签名

| 项目 | 上游 | 本工程 | 归类 |
| --- | --- | --- | --- |
| 签名模型 | `artifact.signature`：detached 签名或 sigstore 捆绑包的**地址**；无签名为 `null`。签名是独立文件，不改变 wheel 字节 | **就地签名**：`tools/sign_wheel.py` 对 wheel 内每个 ELF 调用 SDK 签名工具，改写 ELF 字节并重写 `RECORD` 中对应摘要与大小，产出同名副本到 `dist-signed/`；原件保留在 `dist/` | **B** |
| 产物身份 | `artifact.sha256` 即发布产物的摘要；重现性规则以它为比较对象 | 签名后副本的 sha256 与原件不同；`local-summary.json` 分别记录 `audit`（原件）与 `signed_audit`（副本）的整包 `sha256` | **B** |
| 签名前检查 | `audit.needed_libs[]` + `search_path_ok` | `target_link.before_sign`：构建后、签名前逐个 ELF 核对 libpython 链接模式（`strict` 要求 `DT_NEEDED libpython3.12.so.1.0`；`experimental` 拒绝任何链接未核对 libpython 的成员） | C（策略）/ A（可映射到 `needed_libs`） |
| 签名后检查 | 无对应字段 | `target_link.after_sign`：签名改写了每个 ELF，重新核对链接模式不变；`sign_wheel.py --check` 查询每个 ELF 的签名状态 | **B** |
| 签名等级 | 规范未区分 | 仅开发自签（`-selfSign 1`），不使用正式证书，不验证信任链；`unofficial: true`、`device_tested: false` | C |
| 记录中的签名字段 | `signature` 为 `null` 会被读作"无签名" | 若把自签副本登记为 `artifact`，`signature` 只能填 `null`，与"每个 ELF 已带代码签名"的事实矛盾 | **B**（R2-②） |

**缺口的实质**：上游假设签名是"产物之外的附加物"，而鸿蒙 PC 的分发要求签名**进入**产物本身。规范因此缺少三样东西：① 表达"这个 wheel 的 ELF 成员已被就地签名"的字段；② 签名前产物的摘要，用于把"构建可复现"与"签名可复现"分开验证；③ 签名后对 ELF 的复核结果。详见 §14.2。

## 12. 旧迁移字段

### 12.1 旧仓库清单 → 规范字段

`migration/tools/migrate.py` 静态解析旧仓库的 `build/manifest.yaml`、`build/build.sh` 与 `patches/`，生成候选 `port.json` 与 `review.json`。旧字段与新字段的对应如下。

| 旧清单/脚本字段 | 去向 | 上游 `migration` 能否表达 | 归类 |
| --- | --- | --- | --- |
| 仓库名（所有者/仓库） | `migration.from_repo` | 能 | — |
| 条目状态（`built`、`blocked` 等） | `migration.legacy_status`，照原样记录 | 能 | — |
| 条目路径（`build/manifest.yaml`） | `migration.legacy_path` | 能 | — |
| 迁移日期 | `migration.migrated_at`；工具不写入当前日期，由人工填写 | 能 | — |
| **旧仓库的固定提交号** | 只存在于 `review.json` 的证据与人工核对记录中；配方 `notes` 里写的是 PR 链接 | **不能**：`migration` 没有 `from_commit` | **B**（见 §14.4） |
| `software` / `version` / `source.{kind,url,sha256}` | `name` / `version` / `source` | — | — |
| `build.system` | `ecosystem.backend`（仅自动映射已知值，其余阻断） | — | — |
| `build.makedepends` / `build.dependencies` / `replay.deps.build` | `requirements.build`；三者不一致时阻断，不合并 | — | — |
| 旧 `build.sh` 摘要（`replay.build_sh_sha256`） | `review.json.legacy` 证据 | 不是配方内容 | C |
| `patches_applied[]` | 补丁按原顺序复制、重编号、计算摘要后进入 `patches[]`；`origin`、`forwarded`、`applied_upstream`、`bug`、`description` 留空待人工补 | 能 | — |
| 旧 Wheel 身份、平台标签、ABI | `platform_tag` / `ecosystem.abi`（需人工核实后填写） | 能 | — |
| `build_date` | 不映射；文档明确它不是 `release_date` 也不是 `migrated_at` | — | — |
| 旧工具链版本（解释器、Clang、ar 等） | 只进 `review.json`，文档明确"是旧环境的线索，不是目标机版本" | 不是配方内容；构建记录的 `provenance.toolchain` 记录的是本次构建 | C |

### 12.2 `review.json`

| 项目 | 说明 | 归类 |
| --- | --- | --- |
| 性质 | 迁移暂存目录中的**人工复核清单**，`status` 为 `blocked` 或 `needs_review`，`validated` 恒为 `false`；不是配方，不是记录，不进入 `archives/` | C |
| 结构 | `inputs_sha256`、`legacy`（证据）、`script_literals`、`resource_hints`、`patches`（旧新路径映射）、`review[]{code, field, message, blocking}` | C |
| 与规范的关系 | 文档明确"`review.json` 的 `blocked` 不会自动变成 `port.json` 的 `blockers`" | — |
| 与 §7 的关系 | `resource_hints` 记录旧脚本中额外下载的线索（如 APSW 的 SQLite、SQLAR、zlib），是 `build.json` 资源的人工来源；两者之间没有自动转换 | C |

### 12.3 旧脚本中的额外下载

apsw 的 `build.json` 里有两个资源直接指向旧仓库固定提交下的单文件（`tests-init`、`async-meta`）。这类"来源是旧适配仓库而非上游"的输入在规范中没有标识；§14.1 的 `inputs_file` 提案沿用通用 `url` 定义，不强制区分来源，来源差异由 `url` 本身和 `notes` 说明。

## 13. 三类归属汇总

### A. 官方已支持但工程未实现（按建议处理顺序）

| 项 | 建议处理 |
| --- | --- |
| `package.json` 的 `upstream.keywords` / `requires`（`auto` 包） | 补采或改 `manual`；属数据修复，优先级最高 |
| `builders/runtimes.json` 入仓；配方使用 `matrix` / `matrix_note` | 需要先确定要登记的运行时集合与制品来源 |
| 构建记录、验证记录的生成 | 由流水线生成；本工程在接入 CI 时实现 |
| `source.type = git`、`retag_from`、`abi: abi3`、`cffi` / `hatchling`、`cross_file`、非 setuptools 后端的交叉构建、`requirements.host`、`test.script` / `requires` / `known_failures`、compat 的 `sdist` 安装与多制品 | 按实际包需求逐项开放；每一项都是上游已定义的语义，不需要规范变更 |
| `runtime_entry.linkage` / `bundled_libs` 的消费 | 先在上游明确 `linkage` 取值集合，再让运行时解析与 `target_link` 模式挂钩 |
| compat 的 `known_issues` | typing-extensions 可直接使用 |

### B. 标准缺口

| 项 | 对应提案 |
| --- | --- |
| 额外固定输入与组装步骤（`build.json` 的 `resources` + `prepare` 的 `fetch`/`copy`/`extract`） | §14.1 `ecosystem.inputs_file` + `common/inputs.schema.json` |
| 就地签名的产物身份与签名前后证据 | §14.2 `artifact.signing` + `audit` 可选字段 |
| 构建记录对 `build/` 下被引用文件的来源记录 | §14.3 `provenance.build_files[]` |
| 重现性规则缺少证据字段：输入指纹、两次独立构建的制品摘要、签名前后两阶段的比较 | §14.5 `result.reproducibility` |
| 迁移来源的固定提交 | §14.4 `migration.from_commit` |

### C. 仅本地约定（保留在工程内）

`archives/` 目录名（待改名）；`builders/schemas/build.schema.json` 中不上提的部分（`overlay`、`toolchain.requires`、`options`、`https` 限制）；custom 钩子接口；`local-summary.json`；`review.json`；`compare_wheels.py` 与历史成员夹具；"旧基准重放"验收与"同配方独立构建"门禁的判定阈值（证据字段可上提，见 §14.5；阈值本身留在使用方）；`checked_env()` 的受保护变量表；测试命令只允许 `python tests/<文件>.py`；`--target-libpython` 与 `target_link` 两种链接模式；`builders/profiles/` 下的依赖锁与安装脚本；`BuildContext` 的阶段权限模型；`regression.py` / `check_p1.py` / `run_profiles.py`。

## 14. 可上提的最小向后兼容 Schema

设计约束（全部来自上游自身的规则，`spec:CHANGELOG.md` 开头"兼容的规则"与 `spec:schema/ecosystems/README.md`）：

1. 只增加可选字段，不删除、不改名既有字段；`schema_version` 保持 `1`，以次版本发布。
2. 旧标签的校验工具对新字段会报 `schema/additionalProperties`，需用 `--lenient`；这是上游已记载的过渡方式，不是新问题。
3. 只用上游校验器支持的关键字（`spec:tools/validate` `SUPPORTED_KEYWORDS`：`type`、`enum`、`const`、`required`、`properties`、`additionalProperties`、`propertyNames`、`items`、`minItems`、`uniqueItems`、`oneOf`、`anyOf`、`allOf`、`if`/`then`、`$ref`、`$defs`、`pattern`、`minLength`、`minimum` 等）。
4. 对象一律 `additionalProperties: false`；条件必填用 `if`/`then` 并写 `x-condition`。
5. 每个字段写 `description`，因为 `docs/字段说明.md` 由它生成。

### 14.1 提案一：额外输入声明（`inputs`）

**改动点**

- 新增 `schema/common/inputs.schema.json`，`kind = "inputs"`，登记进 `KIND_SCHEMA`。
- `schema/ecosystems/python.schema.json` 的 `$defs.port` 增加可选字段 `inputs_file`。
- `tools/validate` 的 `PYTHON_BUILD_FILE_FIELDS` 增加 `("/ecosystem/inputs_file", "inputs_file")`，并在文件存在时按 `inputs` Schema 校验其内容（当前对 `script`、`cross_file` 只检查存在）。

**Schema 示例**

```json
// schema/common/inputs.schema.json（新文件）
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "额外输入声明",
  "description": "kind = inputs。放在版本目录的 build/ 下，由 port.json 的 ecosystem.inputs_file 引用。声明主源码之外、构建前必须按 sha256 固定并组装进源码树或资源目录的输入。",
  "type": "object",
  "additionalProperties": false,
  "required": ["schema_version", "kind", "resources", "prepare"],
  "properties": {
    "schema_version": {"type": "integer", "const": 1},
    "kind": {"type": "string", "const": "inputs"},
    "resources": {
      "type": "object",
      "minProperties": 1,
      "propertyNames": {"$ref": "basics.schema.json#/$defs/key"},
      "additionalProperties": {
        "type": "object",
        "additionalProperties": false,
        "required": ["type", "url", "sha256"],
        "properties": {
          "type": {
            "type": "string",
            "enum": ["file", "archive"],
            "description": "file 是单个文件，构建时原样放置；archive 是压缩包，只能用 extract 解包后使用。"
          },
          "url": {"description": "下载地址。", "$ref": "basics.schema.json#/$defs/url"},
          "sha256": {"description": "下载内容的 sha256，使用前核对。", "$ref": "basics.schema.json#/$defs/sha256"}
        }
      },
      "description": "按名称登记的额外输入，名称在文件内唯一。"
    },
    "prepare": {
      "type": "array",
      "items": {
        "oneOf": [
          {
            "x-condition": "只下载缓存时",
            "type": "object", "additionalProperties": false,
            "required": ["action", "resource"],
            "properties": {
              "action": {"const": "fetch"},
              "resource": {"$ref": "basics.schema.json#/$defs/key"}
            }
          },
          {
            "x-condition": "放置单个文件时",
            "type": "object", "additionalProperties": false,
            "required": ["action", "resource", "target", "destination"],
            "properties": {
              "action": {"const": "copy"},
              "resource": {"$ref": "basics.schema.json#/$defs/key"},
              "target": {"enum": ["source", "resources"]},
              "destination": {"$ref": "#/$defs/relative_path"}
            }
          },
          {
            "x-condition": "解包归档时",
            "type": "object", "additionalProperties": false,
            "required": ["action", "resource", "target", "destination"],
            "properties": {
              "action": {"const": "extract"},
              "resource": {"$ref": "basics.schema.json#/$defs/key"},
              "target": {"enum": ["source", "resources"]},
              "destination": {"$ref": "#/$defs/relative_path"},
              "strip_components": {"type": "integer", "minimum": 0, "default": 0}
            }
          }
        ]
      },
      "description": "构建前的组装步骤，按顺序执行。"
    }
  },
  "$defs": {
    "relative_path": {
      "type": "string",
      "pattern": "^(?!\\.{1,2}(?:/|$))(?!/)(?!.*//)[^/\\\\\\x00-\\x1f]+(?:/(?!\\.{1,2}(?:/|$))[^/\\\\\\x00-\\x1f]+)*$",
      "description": "相对路径：不以 / 开头，不含空段、. 或 .. 段，不含反斜杠和控制字符。"
    }
  }
}
```

```json
// schema/ecosystems/python.schema.json → $defs.port.properties 中追加
"inputs_file": {
  "description": "额外输入声明文件的路径，必须在 build/ 下；省略表示主源码之外没有其他输入。",
  "$ref": "#/$defs/build_path"
}
```

**语义**

| 项 | 规定 |
| --- | --- |
| 默认行为 | `inputs_file` 省略时，构建方**不得**获取 `source` 之外的任何网络输入；上游 `setup.py` 自行下载的行为由补丁或构建器禁用，不属于本声明 |
| `resources` | 名称 → `{type, url, sha256}`；每个资源在使用前核对 sha256；`archive` 只能经 `extract` 使用，`file` 经 `copy` 使用 |
| `prepare` | 按数组顺序执行；`fetch` 只下载并核对，不放置；`copy` 把 `file` 原样放到 `<target>/<destination>`；`extract` 把 `archive` 解到 `<target>/<destination>`，去掉 `strip_components` 层 |
| `target` | `source` 是解包后的主源码树；`resources` 是源码树之外的资源目录，供构建脚本按名称取用 |
| 不变量 | 任何步骤不得覆盖主源码树中已存在的文件；目标路径不得逃出 `target` 根目录；符号链接成员一律拒绝 |
| 与 `patches` 的顺序 | 组装输入 → 应用补丁 → 构建（与本工程 `executor._prepare()` 一致） |

**正例**（对应本工程 apsw 的两类真实用法）

```json
{
  "schema_version": 1,
  "kind": "inputs",
  "resources": {
    "sqlite-src": {
      "type": "archive",
      "url": "https://sqlite.org/2026/sqlite-src-3530400.zip",
      "sha256": "d18fa15aec74d8c17e1463f861095adc01b5ad190256acb4f91d22f0368d232b"
    },
    "tests-init": {
      "type": "file",
      "url": "https://example.invalid/apsw/tests/__init__.py",
      "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    }
  },
  "prepare": [
    {"action": "copy", "resource": "sqlite-src", "target": "resources", "destination": "apsw-setup/cf905d1e5f20c941"},
    {"action": "copy", "resource": "tests-init", "target": "source", "destination": "apsw/tests/__init__.py"}
  ]
}
```

**反例**

| 反例 | 应报告 |
| --- | --- |
| `ecosystem.inputs_file: "build.json"` | `schema/pattern`（不在 `build/` 下） |
| `inputs_file` 指向的文件不存在 | `script/missing`（沿用既有代码） |
| 资源缺 `sha256` | `schema/required` |
| `prepare` 里出现 `action: "overlay"` | `schema/oneOf`（不在本提案内） |
| `destination: "../x"` 或 `"a/../b"` | `schema/pattern` |
| `extract` 引用了 `type: "file"` 的资源 | 建议新增交叉检查 `inputs/type-mismatch` |
| `copy` 引用了 `type: "archive"` 的资源 | 同上 |

### 14.2 提案二：就地签名的证据（`artifact.signing`）

**改动点**：`schema/ecosystems/python.schema.json` 的 `$defs.build_record_artifact` 增加可选对象 `signing`；`$defs.build_record_audit` 增加可选 `machine_ok`。

**Schema 示例**

```json
// $defs.build_record_artifact.properties 中追加
"signing": {
  "type": "object",
  "additionalProperties": false,
  "required": ["kind", "before_sign_sha256", "elf_checked_after_sign"],
  "description": "签名进入产物本身时的证据。省略时 artifact.sha256 是未签名的构建产物，签名只通过 signature 地址引用。",
  "properties": {
    "kind": {
      "type": "string",
      "enum": ["in-place-elf"],
      "description": "in-place-elf：对 wheel 内每个 ELF 成员就地签名并重写 RECORD。"
    },
    "before_sign_sha256": {
      "description": "签名前 wheel 的 sha256，用于核对构建的可复现性；它不随签名工具或证书变化。",
      "$ref": "../common/basics.schema.json#/$defs/sha256"
    },
    "elf_checked_after_sign": {
      "type": "boolean",
      "description": "签名后是否逐个 ELF 复核了签名前的检查项（依赖库、链接方式）。"
    },
    "signer": {
      "type": "string",
      "minLength": 1,
      "description": "签名工具与方式的说明，例如 SDK 自签；不写证书内容。"
    }
  }
}
```

```json
// $defs.build_record_audit.properties 中追加
"machine_ok": {
  "type": "boolean",
  "description": "全部 ELF 成员的位数、字节序和架构是否与 platform_tag 一致；没有扩展模块时为 true。"
}
```

**语义与默认行为**

| 场景 | `artifact.sha256` | `artifact.signature` | `artifact.signing` |
| --- | --- | --- | --- |
| 未签名（默认） | 构建产物 | `null` | 省略 |
| detached 签名 / sigstore | 构建产物 | 签名文件地址 | 省略 |
| 就地签名 | **签名后**的 wheel | `null`（没有独立签名文件） | 必填，含 `before_sign_sha256` |

重现性规则相应补充一句：比较构建可复现性时，有 `signing` 的记录以 `before_sign_sha256` 为准，否则以 `artifact.sha256` 为准。

**正例**：交叉构建 → `audit` 记录 `needed_libs` → 自签 → 复核 → `artifact.sha256` 为副本摘要，`signing.kind = "in-place-elf"`，`before_sign_sha256` 为原件摘要，`elf_checked_after_sign = true`。
**反例**：`signing` 存在但 `signature` 非 `null`（建议交叉检查 `artifact/signing-conflict`）；`signing` 存在但 `elf_checked_after_sign = false` 却 `audit` 全通过（建议警告）。

### 14.3 提案三：被引用的 `build/` 文件的来源（`provenance.build_files[]`）

```json
// schema/build-record.schema.json → $defs.provenance.properties 中追加
"build_files": {
  "type": "array",
  "items": {
    "type": "object",
    "additionalProperties": false,
    "required": ["file", "sha256"],
    "properties": {
      "file": {"type": "string", "pattern": "^build/[A-Za-z0-9._/-]+$"},
      "sha256": {"$ref": "common/basics.schema.json#/$defs/sha256"}
    }
  },
  "description": "构建时实际读取的 build/ 下文件及其 sha256，至少覆盖 port.json 的 ecosystem.script、ecosystem.cross_file、ecosystem.inputs_file 所引用的文件。"
}
```

默认：`[]`。交叉检查：与 `metadata_snapshot.ecosystem` 中引用的文件集合比较，缺项报 `provenance/build-files`。这与 `patches_applied` 记录补丁摘要的做法对称，使 `port_sha256` 之外的输入也进入来源记录。

### 14.4 提案四：迁移来源的固定提交（`migration.from_commit`）

```json
// schema/common/basics.schema.json → $defs.migration.properties 中追加
"from_commit": {
  "description": "旧仓库中该条目所在提交的完整提交号；无法确定时省略。",
  "$ref": "#/$defs/commit"
}
```

可选字段，默认省略；旧校验器用 `--lenient` 即可。本工程 apsw 的两个旧仓库单文件资源已经依赖固定提交，把它显式写入 `migration` 可以让 `legacy_path` 可复核。

### 14.5 提案五：强门禁的证据（`result.reproducibility`）

**门禁来源**：本工程"同配方独立构建"验收（`migration/docs/hash-diagnosis.md`）：同一份锁定的配方及输入，在两个全新、相互独立的工作区得到最终件 A、B；两者的大小、SHA-256 和逐字节比较均须一致；先比较各自签名前的原件，再比较同一签名策略下的最终件；不得复用第一次的构建树、产物或签名。

**与上游的关系**：上游已有规则"源码、补丁、配方、工具链和运行时都相同时，产物的 sha256 必须相同"（`spec:docs/流程规则.md`"版本号和重新发布"），但构建记录里没有任何字段能证明这条规则被检查过。上游还有一条模型约束：同一个包版本在同一个运行时上只有一条构建记录，重新构建后更新它。因此两次独立构建的证据必须能放进**同一条**记录，前一次的摘要要被后一次的记录带上，否则会被覆盖丢失。

**改动点**：`schema/build-record.schema.json` 的 `$defs.result` 增加可选对象 `reproducibility`。它位于通用部分，不含生态字段。

**Schema 示例**

```json
// $defs.result.properties 中追加
"reproducibility": {
  "type": "object",
  "additionalProperties": false,
  "required": ["input_fingerprint", "builds", "final_identical", "pre_sign_identical"],
  "description": "同一输入下多次独立构建的比较证据。省略表示没有做这项检查，使用方不得据此假定产物可复现。",
  "properties": {
    "input_fingerprint": {
      "description": "锁定输入集合的 sha256，拼接规则见 docs/流程规则.md；本记录的 provenance 必须能重算出同一个值。",
      "$ref": "common/basics.schema.json#/$defs/sha256"
    },
    "builds": {
      "type": "array",
      "minItems": 2,
      "description": "参与比较的各次独立构建，按时间先后排列；最后一项就是本记录的 artifact。",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "required": ["final_sha256", "size", "started_at", "finished_at"],
        "properties": {
          "final_sha256": {"description": "这次构建的最终件 sha256。", "$ref": "common/basics.schema.json#/$defs/sha256"},
          "size": {"type": "integer", "minimum": 1, "description": "最终件大小，单位字节。"},
          "before_sign_sha256": {
            "description": "签名阶段之前产物的 sha256；没有签名阶段时为 null。",
            "anyOf": [{"type": "null"}, {"$ref": "common/basics.schema.json#/$defs/sha256"}]
          },
          "started_at": {"$ref": "common/basics.schema.json#/$defs/date-time"},
          "finished_at": {"$ref": "common/basics.schema.json#/$defs/date-time"},
          "workflow_run": {"description": "产生这次构建的流水线运行；用于审计各次构建确实相互独立。", "$ref": "common/basics.schema.json#/$defs/workflow-run"}
        }
      }
    },
    "final_identical": {"type": "boolean", "description": "各次构建的最终件逐字节比较是否全部一致。"},
    "pre_sign_identical": {"type": "boolean", "description": "各次构建签名前的原件逐字节比较是否全部一致；没有签名阶段时与 final_identical 相同。"}
  }
}
```

**输入指纹的拼接规则（建议，最终清单由上游决定）**

与 `record_id` 同一风格：各行为 `键=值`，按下面顺序用 `\n` 连接，UTF-8 编码，末尾不加换行，取 sha256。取值都不能含换行符。

| 顺序 | 行 | 来源 |
| --- | --- | --- |
| 1 | `source.url=…`、`source.sha256=…`（git 源码用 `source.commit=…`） | `provenance.source` |
| 2 | `port_sha256=…` | `provenance.port_sha256` |
| 3 | `patch=<file>:<sha256>`，每项一行，按 `patches` 原顺序，**含被跳过的补丁** | `port.json` 的 `patches[]` |
| 4 | `build_file=<file>:<sha256>`，按 `file` 排序 | `provenance.build_files[]`（依赖 §14.3） |
| 5 | `runtime=<键>`、`runtime_artifact=<sha256>` | `runtime.key`、`runtime.artifact_sha256` |
| 6 | `toolchain=<name>:<version>`，按 `name` 排序 | `provenance.toolchain[]` |
| 7 | `dependency=<name>:<version>`，按 `name` 排序 | `provenance.dependencies[]` |
| 8 | `builder_version=…` | `provenance.builder_version` |
| 9 | `build_parameters=<规范 JSON，键排序>` | `provenance.build_parameters` |

被跳过的补丁也计入指纹：它们属于锁定的配方内容，`when` 的求值结果由运行时决定，而运行时已由第 5 行计入。

**语义与默认行为**

| 项 | 规定 |
| --- | --- |
| 默认 | `reproducibility` 省略时不表示任何结论；`adapted` 的判定条件（§流程规则"状态"）**不因此改变** |
| 输入相同 | 参与比较的各次构建必须能从同一份 `provenance` 重算出同一个 `input_fingerprint` |
| 独立性 | "全新工作区、不复用"是流水线的过程性约束，文件本身无法证明；`builds[].workflow_run` 提供可审计的线索，两次构建的 `run_id` 与 `run_attempt` 完全相同时建议给出警告 |
| 最终件一致 | `final_identical` 是逐字节比较的结论；`final_sha256` 相等只是它的必要条件，`size` 相等亦然 |
| 签名前一致 | 有签名阶段时各次 `before_sign_sha256` 必须非空；"签名流程引入随机量或时间"的情形表达为 `pre_sign_identical: true` 且 `final_identical: false`，本工程门禁据此**不通过**最终件一致，但可以单独报告"签名前可复现" |
| 与 §14.2 的关系 | 签名阶段是否存在、是哪一种，由 `artifact.signing` 说明；本提案只记录每个阶段的摘要 |

**门禁要求与字段的对应**

| 门禁要求 | 承载字段 | 可否由文件证明 |
| --- | --- | --- |
| 同一份锁定配方及输入 | `input_fingerprint` | 能（可从 `provenance` 重算） |
| 两个全新、相互独立的工作区 | `builds[]` 各自的起止时间与 `workflow_run` | 只能提供线索，不能证明 |
| 最终件大小、SHA-256、逐字节一致 | `builds[].size`、`final_sha256`、`final_identical` | 能（摘要与大小可核，逐字节结论由构建机器给出） |
| 先比较签名前原件 | `builds[].before_sign_sha256`、`pre_sign_identical` | 能 |
| 同一签名策略 | `artifact.signing.kind`、`artifact.signing.signer`（§14.2） | 能 |
| 不得复用第一次的构建树、产物或签名 | — | 不能，属过程约束 |

**正例**：两次交叉构建，`input_fingerprint` 相同；`builds[0].final_sha256 = builds[1].final_sha256`，`before_sign_sha256` 亦相同；`final_identical` 与 `pre_sign_identical` 均为 `true`；`builds[1].final_sha256` 等于本记录的 `artifact.sha256`。

**反例与建议的交叉检查**

| 反例 | 建议报告 |
| --- | --- |
| `builds` 最后一项的 `final_sha256` 与 `artifact.sha256` 不同 | 错误 `record/reproducibility-artifact` |
| `final_identical: true` 但各 `final_sha256` 或 `size` 不全相同 | 错误 `result/reproducibility` |
| `pre_sign_identical: true` 但非空 `before_sign_sha256` 不全相同 | 错误 `result/reproducibility-pre-sign` |
| `input_fingerprint` 与按 `provenance` 重算的结果不同 | 错误 `record/input-fingerprint` |
| `result.build` 为 `failed` 却带有 `reproducibility` | 错误 `result/reproducibility` |
| 两次构建的 `workflow_run.run_id` 与 `run_attempt` 完全相同 | 警告 `record/reproducibility-same-run` |

**能否抽象上提**

| 部分 | 判断 | 理由 |
| --- | --- | --- |
| 输入指纹 | **可以，建议上提** | 生态中立；它只是把上游已经列举的"源码、补丁、配方、工具链、运行时"变成一个可重算的值，不引入新语义 |
| 两次独立构建的制品摘要 | **可以，建议上提** | 生态中立；没有它，上游的重现性规则无法被记录证明，而且"一条记录"的模型会让前一次的摘要丢失 |
| 签名前后两个阶段的摘要 | **可以，随 §14.2 一起上提** | 字段本身中立（`before_sign_sha256` 可为 `null`）；"就地签名"这一具体阶段是平台特有的，但其抽象"产物分两个阶段、各有摘要"是通用的 |
| 门禁的判定阈值（A/B 必须一致、不得复用、不得放宽） | **不上提为规范规则** | 这是本工程的验收策略。上游把发布状态交由使用方从记录推导，若把"必须可复现"写成 `adapted` 的硬性条件，会连带阻止其他生态的既有条目。证据入库、阈值留在使用方，与上游"发布状态不写在文件里"的原则一致 |

## 15. 不适合上提的内容及理由

| 内容 | 理由 |
| --- | --- |
| `archives/` 目录名 | 上游目录名是规范的一部分，本工程已有符号链接视图作为过渡；正确做法是改名，不是让规范接受第二个名字 |
| `local-summary.json` | 自述"非官方"，字段面向本工程调试（`Work:` 路径、`host_tests` 命令列表）；对应的上游形式是构建记录，应由 CI 生成 |
| `review.json` | 迁移暂存的人工复核清单，文档明确它不是配方或记录；它是工具输出格式，不属于适配仓库元数据 |
| custom 钩子的 `HookContext` 接口 | 上游有意不规定脚本内部接口；规定即绑定某一构建器。可作为生态仓库自己的文档 |
| `build.json` 的 `overlay`、`toolchain.requires`、`options.build_isolation`、`https` 限制 | 见 §7.3：前两者语义尚不稳定或是记录而非声明，后两者是占位或本工程策略 |
| `--target-libpython` 与两种链接模式 | 这是构建器的命令行策略，不是配方数据；配方不能决定是否链接 libpython。运行时登记条目的 `linkage` 已在上游，缺的是其取值集合的定义，应在文档层面解决 |
| `checked_env()` 的受保护变量表、测试命令白名单 | 本工程的安全策略，比规范更严；规范管"格式合法"，流水线管"策略" |
| `builders/profiles/` 下的依赖锁与 `install.py` | 环境准备方式，不是逐包元数据；上游把工具链与依赖的**记录**放在 `provenance.toolchain` / `dependencies`，准备方式由流水线决定 |
| `compare_wheels.py` 与 `historical-wheel-members.json` | 新旧构建等价性是迁移期的问题，其结论也只对迁移期有意义；不是通用格式 |
| `aiohttp` 的 29 个 `overlay` 白名单路径 | 它是本工程为复现旧构建而补入的 CI/模板文件，与鸿蒙适配本身无关；若上提 `overlay` 会把这一特例固化 |

## 16. 随记录演进与验证办法

### 16.1 演进规则（沿用上游既有约定）

| 事件 | 做法 |
| --- | --- |
| 新增可选字段 | `schema_version` 不变，发布新的次版本（标签次版本号加 1），`CHANGELOG` 记为 Added；旧标签工具用 `--lenient` |
| 删除或改名 | `schema_version` 加 1，发布新的次版本，旧字段保留到下一个主版本 |
| 新增交叉检查 | 同时给出错误代码与级别；涉及"应当但未必"的情形先用警告，`--strict` 下算错误 |
| 构建记录作废条件 | 现有规则只由 `taxonomy_version` 变化触发；§14.3 的 `build_files` 不引入新的作废条件，它只是来源记录 |
| 生态扩展 | 六个提案中只有 14.1 的 `inputs_file` 与 14.2 的 `signing`、`audit.machine_ok` 位于 Python 生态 Schema；`inputs.schema.json` 与 `build_files`、`from_commit`、`reproducibility`、`build_mode`、`dependencies[].sha256` 是通用定义，其他生态可直接复用 |

### 16.2 上游侧验证（按上游文档记载的途径，本文未执行）

| 步骤 | 依据 |
| --- | --- |
| 在 `tools/gen-fixtures` 中增加用例并重新生成 `tools/fixtures/files/` 与 `tools/fixtures/repo/`：合法样例 `inputs.json`、带 `inputs_file` 的 `port.json`、带 `signing` 的 `build-record`、带 `reproducibility` 的 `build-record`；不合法样例按 §14.1 与 §14.5 的反例表命名（如 `inputs-bad-destination`、`build-record-signing-conflict`、`build-record-reproducibility-artifact`） | `spec:tools/fixtures/README.md` |
| 运行 `tools/tests/test_validate.py`，其中 `test_schemas_use_supported_keywords` 会拒绝未支持的关键字 | `spec:schema/ecosystems/README.md` 步骤 5 |
| `python3 tools/gen-field-docs --output docs/字段说明.md` 重新生成字段说明 | 同上，步骤 6 |
| 持续集成在 Python 3.12–3.15 上运行测试并用第三方 `jsonschema` 核对 | `spec:CHANGELOG.md` 0.1.0 / 0.1.1 条目 |
| 在 `examples/packages/` 的示例包上加一个使用 `inputs_file` 的版本，`tools/validate --repo` 必须无错误 | `spec:README.md` 用法节 |

### 16.3 本工程侧验证（只读、不构建）

| 步骤 | 预期 |
| --- | --- |
| 把 `archives/` 改名为 `packages/` 后直接运行上游 `tools/validate --repo`（不再需要符号链接视图） | 除 §10 列出的静态推断项外无错误；typing-extensions 修复 `auto` 依据后无 `taxonomy/basis-missing` |
| 对两份 `build/build.json` 各加一行 `"kind": "inputs"`，按 §14.1 的 Schema 核对结构 | apsw 的六个 `copy` 步骤全部属于提案范围；aiohttp 的 `overlay` 步骤被拒绝，属预期，待后续提案 |
| 用旧标签校验器加 `--lenient` 检查改后的文件 | 不因新字段报错 |
| 逐条核对 §13 的 A 类清单，在构建器 `check_support()` 放开某一项之前，先确认对应上游字段的语义已被实现覆盖 | 避免出现"Schema 通过但构建器静默忽略"的情形 |

## 17. 原生可复现门禁与标准仓的交集

依据 `docs/platform-transition.md`（原生接入要求与放行条件）与 `migration/docs/hash-diagnosis.md`（同配方独立构建门禁）。逐项对照锁定的上游提交。

| 原生门禁要求 | 上游对应 | 归类 | 结论 |
| --- | --- | --- | --- |
| 原生运行时：鸿蒙 PC 上的 CPython 3.12 带头文件 | `runtimes.json` 条目，`artifact{url, sha256}` 必填；记录的 `runtime.artifact_sha256` 取自它 | A | 本工程尚未入仓 `builders/runtimes.json`；没有登记条目，原生构建的记录就不完整，§14.5 的输入指纹也缺第 5 行 |
| 每次构建新建独立工作目录；依赖只读缓存、离线、逐个校验哈希 | 规范不规定过程；`provenance.dependencies[]{name, version}` 只记版本 | C / **B** | 过程约束留在流水线。依赖只记版本不记摘要，与"逐个校验哈希"的门禁之间没有可核对的字段；可在 §14.5 的指纹第 7 行把 `dependency=` 行扩成 `name:version:sha256`，前提是 `dependencies[]` 增加可选 `sha256`（见下方提案六） |
| 目标三元组、sysroot 和工具版本写入记录 | `provenance.toolchain[]`、`provenance.build_parameters`（自由对象）、`runtime.api_level` | — | **已能表达，不需要新字段**：版本写入 `toolchain[]`；三元组与 sysroot 的**名称或版本**写入 `build_parameters`，不写本机绝对路径；SDK API 版本由 `runtime.api_level` 承担 |
| 记录由鸿蒙 PC 生成；本地结果标为 unofficial | 记录必须由 CI 生成，`provenance.workflow_run` 为必填（`run_id`、`run_attempt`、`url`） | — | 上游没有"unofficial"标志：有 `workflow_run` 的是正式记录，没有的就不是记录。**原生构建必须运行在能提供 `workflow_run` 的工作流里**（上游规定用 GitHub Actions，自建机器作为 runner），否则只能继续使用本地摘要 |
| **交叉产物和 unofficial 结果不能作为发布依据** | 构建记录的 `provenance` 十二个必填字段中没有构建机器或构建方式；`runtime` 只说明产物面向哪个运行时，不说明在哪种机器上构建；上游文档没有"原生 / 交叉"的概念 | **B** | **标准仓无法表达这一放行条件**：一份在 Linux 上交叉构建的产物，只要构建、测试、审核通过并发布，按上游规则同样是 `adapted`。需要新增可选字段，见提案六 |
| 开发自签生成同名副本，原件保留；`--check` 确认自签状态 | `artifact.signature`（独立签名地址） | B | 已在 §11.2 与 §14.2 覆盖 |
| 离线安装后运行配方测试，结果写入记录 | `result.test`（计数、`verdict`、`log_url`）；验证记录 | A | 字段齐备，本工程未生成 |
| 通过新旧 A/B 等价性验收后才发布 | 无对应 | C | 以旧仓库产物为基准的验收只对迁移期有意义，不上提（§11.1） |
| 同配方独立构建 A/B 一致 | 重现性规则有文字、无证据字段 | B | 已在 §14.5 覆盖 |
| 配方不能指定编译器路径 | 校验器只扫描 `build/`、`tests/` 下的脚本和 `test.commands` 中的写死路径；`ecosystem.env` 的值不在扫描范围内 | C | 本工程的 `checked_env()` 更严，保留为本地策略；可向上游提一个独立的小改进——把 `ecosystem.env` 的值纳入 `script/hardcoded-path` 检查，不涉及 Schema |

### 17.1 提案六：构建方式与依赖摘要（两个可选字段）

```json
// schema/build-record.schema.json → $defs.provenance.properties 中追加
"build_mode": {
  "type": "string",
  "enum": ["native", "cross"],
  "description": "native 表示构建机器本身运行在 runtime 所指的运行时上；cross 表示在其他机器上为目标运行时构建。省略表示没有记录。"
}
```

```json
// $defs.provenance.properties.dependencies.items.properties 中追加
"sha256": {
  "description": "安装时实际使用的制品 sha256；离线缓存按哈希安装时填写。",
  "$ref": "common/basics.schema.json#/$defs/sha256"
}
```

| 项 | 说明 |
| --- | --- |
| 默认行为 | 两者都可省略；省略 `build_mode` 时使用方不知道构建方式，需要区分的使用方（如本工程）应视为不满足放行条件 |
| 语义 | `build_mode` 描述的是**构建机器与运行时的关系**，与 `runtime`（产物面向的运行时）和 `identity.runtime`（记录编号的一部分）无关；它不参与 `record_id`，重新构建改用另一种方式时记录编号不变，只更新该字段和产物摘要 |
| 可否上提 | **可以**。字段生态中立；Rust、Go、C/C++ 的适配同样存在原生与交叉两种构建，而"交叉产物能否发布"由各生态仓库决定，规范只负责记录事实 |
| 正例 | 鸿蒙 PC 上原生构建：`runtime.key = "python-3.12"`，`build_mode = "native"`，`dependencies[]` 每项带 `sha256` |
| 反例 | `build_mode: "native"` 但 `workflow_run` 指向的运行与 `runtime` 明显不符——文件无法判断，不设交叉检查；`dependencies[].sha256` 与同条记录的指纹不一致——若 §14.5 被接受，指纹第 7 行改为包含该摘要即可由重算发现 |

加入后，上提的最小集合为八个可选字段，分属六条提案；§16.1 的演进规则不变。

### 17.2 面向使用者的最简结论

1. **配方不用改格式。** 九个包的三类元数据文件与标准仓的字段一致；只需把 `archives/` 改名为 `packages/`，并给 typing-extensions 补上 `upstream.keywords` 与 `upstream.requires`（或改为 `manual`）。
2. **原生门禁需要而标准仓没有的东西只有四样：** 额外输入声明、就地签名的证据、可复现的证据（输入指纹、两次构建摘要、签名前后比较）、构建方式（原生还是交叉）。四样都已在 §14 与 §17.1 给出只增不改的最小提案；依赖摘要是一个附带的小补充。
3. **门禁的判定阈值不上提。** 标准仓只记录事实；"A/B 必须一致""交叉产物不发布"仍由本工程的流水线执行。
4. **原生构建要进入正式记录，必须运行在能提供 `workflow_run` 的工作流里，并先把 `builders/runtimes.json` 登记好。** 在此之前，原生结果与交叉结果一样只是本地摘要。

## 18. 差异能否并入规则的逐项评估

本节回答一个问题：§13 列出的每一处差异，是否应该、以及能否作为字段写进标准仓。结论以锁定的上游提交为基线，仍是静态评估，未向上游提交任何内容。

### 18.1 判断标准

对每处差异依次问六个问题，任何一个给出否定的答案都不适合作为字段并入。

| 序 | 问题 | 为什么重要 |
| --- | --- | --- |
| Q1 | 它是**数据**还是**过程或策略**？ | 字段只能记录事实。"必须一致""不得复用""只允许某种命令"是策略，写进文件也无法被核对 |
| Q2 | 它由谁产生：维护者手写、构建机器生成，还是采集工具写入？ | 决定它属于六类文件中的哪一类；构建记录和验证记录"不手工编写"，维护者手写的字段不能放在这两类里 |
| Q3 | 它是所有生态共有的，还是只属于 Python 或鸿蒙？ | 共有的放通用 Schema；只属于 Python 的放 `ecosystems/python.schema.json`；只属于鸿蒙的最多到生态一级，而且要有其他包复用 |
| Q4 | 它的语义能否被第三方独立实现，而不依赖某一个构建器的行为？ | 语义未稳定的字段会把某一实现固化成规范 |
| Q5 | 并入的兼容代价是什么？ | 只增加可选字段最便宜（次版本即可）；新增文件种类要改校验器、样例、文档生成；改动发布状态的推导最贵，会影响所有生态的既有条目 |
| Q6 | 校验器能否对它做交叉检查？ | 没有任何可核对关系的字段只是注释，应该写进 `notes` |

另有一条前置检查：上游是否已有表达同一事实的字段。有则不新增。

### 18.2 标准缺口（B 类）：R4 的八个字段都可以并入，成熟度不同

下表把 §14 与 §17.1 的八个字段拆开评估，`result.reproducibility` 的三个组成部分各自成行。

| 字段 | Q1 数据 | Q2 产生者 | Q3 归属 | Q4 语义稳定 | Q5 兼容代价 | Q6 可校验 | 结论 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `ecosystem.inputs_file` 与 `kind = inputs`（§14.1） | 是 | 维护者手写 | 文件结构通用，引用字段在 Python 生态 | `fetch`/`copy`/`extract` 稳定；`overlay` 不稳定 | 新增文件种类加一个可选字段 | 是：摘要格式、路径、动作与资源类型的对应 | **并入**，分两步：先三种动作，`overlay` 暂缓 |
| `artifact.signing`、`audit.machine_ok`（§14.2） | 是 | 构建机器生成 | 字段通用；`in-place-elf` 这一种取值是平台特有的 | 稳定 | 两个可选字段 | 是：`signing` 与 `signature` 互斥、`before_sign_sha256` 格式 | **并入**；`kind` 的取值集合放在哪里登记需要上游决定 |
| `result.reproducibility` 的输入指纹（§14.5） | 是 | 构建机器生成 | 通用 | **拼接清单未定**；清单一旦改变，旧记录的指纹无法重算 | 一个可选字段加一条规则 | 是：从 `provenance` 重算 | **并入**，但清单和"清单变更时怎么办"要先在上游定下来 |
| `result.reproducibility` 的多次构建摘要（§14.5） | 是 | 构建机器生成 | 通用 | 稳定 | 随 `reproducibility` | 是：最后一项等于 `artifact.sha256` | **并入**；它填补的是"一条记录"模型下前一次摘要被覆盖丢失的空缺 |
| `result.reproducibility` 的签名前后比较（§14.5） | 是 | 构建机器生成 | 通用 | 稳定 | 随 `reproducibility` | 是：比较结论与非空摘要是否一致 | **并入**，与 `signing` 同一批评审 |
| `provenance.build_files[]`（§14.3） | 是 | 构建机器生成 | 通用 | 稳定 | 一个可选字段 | 是：与配方引用的文件集合比较 | **并入**，风险最低 |
| `provenance.build_mode`、`dependencies[].sha256`（§17.1） | 是 | 构建机器生成 | 通用 | "原生"的定义需要写准：构建机器本身运行在 `runtime` 所指的运行时上 | 两个可选字段 | `build_mode` 弱：文件无法核对机器与运行时的关系；`sha256` 强 | **并入**；`build_mode` 记录的是构建机器自述的事实，可信度来自流水线 |
| `migration.from_commit`（§14.4） | 是 | 维护者手写 | 通用 | 稳定 | 一个可选字段 | 是：格式 | **并入**，风险最低 |

八个子项全部通过 Q1–Q3 与 Q6，没有一个是策略或某一构建器的内部约定。两处需要上游先做决定，否则并入后会留下隐患：

- **输入指纹的清单与版本**。`record_id` 的拼接规则从未变过，所以没有版本问题；输入指纹牵涉的字段更多，后续生态增补时很可能要改清单。可行的做法是规则本身不编号，而是在必须改变时新增一个字段名，旧字段保留，让旧记录仍可核对。
- **可复现是否成为"已适配"的条件**。本节的建议是不成为：证据入库，阈值留给使用方。若上游决定成为条件，所有生态的既有记录都要重新构建才能取得证据，这是 Q5 中最贵的一种改动。

### 18.3 官方已支持但工程未实现（A 类）：不需要并入，需要实现

这些项上游已有字段和语义，并入的讨论不适用。逐项确认没有隐藏的规范问题：

| 差异 | 评估 |
| --- | --- |
| `upstream.keywords` / `requires`（typing-extensions） | 数据问题，补采或改为 `manual` 即可；规范本身合理——自动分类必须可重现 |
| `builders/runtimes.json`、`matrix`、`matrix_note` | 规范完整；本工程缺的是登记文件本身。登记前要先确定运行时制品的来源与摘要 |
| 构建记录、验证记录 | 规范完整，字段比本工程的本地摘要丰富得多；接入流水线时按 §18.5 的顺序补齐新字段 |
| `source.type = git`、`retag_from`、`abi3`、`cffi` / `hatchling`、`cross_file`、Conan `host` 依赖 | 规范完整，各有明确语义；本工程按包的实际需要逐项开放 |
| `test.script` / `requires` / `known_failures` | 规范完整；`known_failures` 的 `when` 与测试名写法依赖测试框架，开放时要同时决定测试框架 |
| compat 的 `sdist` 安装、多制品、`known_issues` | 规范完整。本工程只接受单个 `py3-none-any` wheel 是策略；带原生扩展的 wheel 本来就应当走 `port.json`，不是放宽 compat 的理由 |
| `audience`、`keywords`、`maintainers` | 可选字段，无需求就不填 |
| `runtime_entry.linkage` / `bundled_libs` | 见 §18.4：字段已有，缺的是取值集合的定义 |

### 18.4 仅本地约定（C 类）：多数不能并入，少数可以换成规则

| 差异 | 评估 | 结论 |
| --- | --- | --- |
| `archives/` 目录名 | 目录名是规范的一部分，不是字段 | **不并入**；改名 |
| `build.json` 的 `overlay` | 是数据，但 Q4 不过：白名单补入、拒绝覆盖、固定去掉一层，这些不变量只有本工程一个用例（aiohttp 的 29 个文件），而且该用例与鸿蒙适配本身无关 | **暂缓**；积累到两三个不同来源的用例后再评估 |
| `build.json` 的 `toolchain.requires` | 是数据，但现在的形式只是一个工具名列表，不固定版本，也不安装任何东西，作为标准字段太弱；上游把工具链放在 `provenance.toolchain` 记录，由流水线准备。若要声明，应当是"名称加版本范围"，并与 Conan 的 `requirements.host` 明确区分 | **暂缓**；先观察非 setuptools 后端开放交叉构建后的实际需求 |
| `options.build_isolation` | 只允许 `false`，没有可表达的语义 | **不并入** |
| URL 仅限 `https://` | 上游 `url` 允许任意协议头，是为了兼容 `git+ssh` 等来源；收紧会影响所有生态 | **不并入**；作为生态仓库流水线的策略 |
| custom 钩子的 Python 接口 | 不是数据，是某一构建器的实现 | **不并入** |
| `local-summary.json` | 是构建记录的非正式替代品，字段面向调试 | **不并入**；改为生成构建记录 |
| `review.json` | 迁移工具的输出，文档明确不是配方或记录 | **不并入** |
| `compare_wheels.py` 与历史成员夹具 | 工具与迁移期证据 | **不并入** |
| `checked_env()` 的受保护变量表、测试命令白名单、配方不能指定编译器路径 | 策略。但其中有一点可以换成**规则**而不是字段：上游校验器扫描写死路径时不含 `ecosystem.env` 的值，把值的扫描纳入 `script/hardcoded-path` 是一个独立的小改进，不改 Schema | 策略**不并入**；`env` 值扫描**可作为规则并入** |
| `--target-libpython` 与两种链接模式 | 配方不应决定是否链接解释器库，这是运行时属性。上游 `runtime_entry.linkage` 已有字段，但没有定义取值集合，本工程读到也不使用 | **不新增字段**；建议上游在文档中定义 `linkage` 的取值，之后本工程的链接模式由它推导 |
| `builders/profiles/` 下的依赖锁与 `install.py` | 环境准备方式，不是逐包元数据 | **不并入** |
| 门禁的判定阈值（两次构建必须一致、交叉产物不发布、不得复用） | 策略 | **不并入**；证据字段见 §18.2 |

### 18.5 建议的并入顺序

按风险从低到高分三批，每批可以独立被接受或拒绝。

| 批次 | 内容 | 理由 |
| --- | --- | --- |
| 第一批：只动构建记录与 `migration` | `provenance.build_files[]`、`provenance.build_mode`、`dependencies[].sha256`、`migration.from_commit` | 不涉及构建记录之外的手写文件，不新增文件种类，旧校验器加 `--lenient` 即可 |
| 第二批：可复现与签名的证据 | `result.reproducibility`、`artifact.signing`、`audit.machine_ok` | 需要上游先接受两条规则：输入指纹的拼接清单、就地签名与 `signature` 互斥 |
| 第三批：新增文件种类 | `kind = inputs` 与 `ecosystem.inputs_file` | 改动面最大：校验器的 `KIND_SCHEMA`、`PYTHON_BUILD_FILE_FIELDS`、样例生成、字段说明文档都要动 |

### 18.6 一句话结论

R4 的八个可选字段都可以并入标准仓，没有一个属于策略或某一构建器的内部约定；其中六个语义已经稳定，`result.reproducibility` 的输入指纹需要上游先定下拼接清单，`inputs` 中暂缓的 `overlay` 需要更多用例。其余差异要么是上游已有、本工程待实现的字段，要么是策略和实现，不应进入标准仓；只有"`ecosystem.env` 的值纳入写死路径扫描"和"定义 `linkage` 的取值"两项适合作为规则或文档改进并入。

## 附录：引用的固定提交源码位置

以下路径均相对于提交 `e67ddf701c415e91b679e5820a3f295f3e002811`。

| 内容 | 位置 |
| --- | --- |
| `port.json` Schema | `schema/port.schema.json` |
| `package.json` Schema | `schema/package.schema.json` |
| `compat.json` Schema | `schema/compat.schema.json` |
| Python 生态扩展 | `schema/ecosystems/python.schema.json` |
| 共用定义（哈希、时间、地址、`when`、矩阵、迁移、运行时条目、元数据快照） | `schema/common/basics.schema.json` |
| 补丁清单 / 依赖声明 / 测试声明 | `schema/common/patch.schema.json`、`requirements.schema.json`、`test.schema.json` |
| 构建记录 / 验证记录 / 运行时登记文件 | `schema/build-record.schema.json`、`schema/verify-record.schema.json`、`schema/runtimes.schema.json` |
| 校验工具（版本号、`KIND_SCHEMA`、`PYTHON_BUILD_FILE_FIELDS`、`VERSION_ENTRY_DIRS`、`SUPPORTED_KEYWORDS`、`--lenient`） | `tools/validate` |
| 目录规范 / 流程规则 / 权限与安全 | `docs/目录规范.md`、`docs/流程规则.md`、`docs/权限与安全.md` |
| 变更记录与兼容规则 | `CHANGELOG.md` |
| 示例包与模板 | `examples/packages/m/moonkite-fib/`、`templates/` |

