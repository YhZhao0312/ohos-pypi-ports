# ohos-pypi-port

面向鸿蒙 PC 的 Python 三方库配方仓。工程维护上游版本、输入摘要、补丁、构建配置和功能测试，目标是在鸿蒙 PC 上完成从配方维护到制品验证的全过程。

**当前没有本工程在鸿蒙 PC 上原生执行通过的结论。** 现有入口可以为 OHOS aarch64 交叉构建 wheel（`cross`），也提供在鸿蒙 PC 本机构建、签名、安装并测试的 `native` 模式和双构建验收门禁 `tools/accept.py`。后两者的代码已经实现，但尚未在真机上执行验证，状态为**待真机验证**。生成目标制品、通过静态审核或完成开发自签，都不能证明制品已在鸿蒙 PC 上安装、加载并正常运行。

## 文档导航

- [工程手册](docs/engineering-guide.md)：工程使用和开发的主入口。
- [文件地图](docs/file-reference.md)：按职责查找目录、模块和配置。
- [构建流程、原生签名与验收门禁](docs/build-and-signing.md)：三种模式的参数、调用链、原生工具链与环境变量、产物目录、可复现规则、验收门禁和排错。
- [目标构建输入](docs/p1-target-inputs.md)：核对 NumPy 和 orjson 的工具链与运行依赖。
- [原生接入](docs/platform-transition.md)：鸿蒙 PC 原生执行的前提和待验证事项。

## 工程入口

以下命令从仓库根目录调用。`SPEC` 指向可信的 [ohos-ports-spec](https://github.com/OpenHarmonyPCDeveloper/ohos-ports-spec) 规范仓根目录；`SDK` 指向鸿蒙 SDK 的 `openharmony/native` 目录；`HEADERS` 指向匹配目标运行时的 Python 开发头文件目录；`OUTPUT` 是自选的工作根目录。

```bash
# 校验仓库中的包元数据和版本配方。
python -I tools/validate.py --spec "$SPEC" --strict

# 预览目标包的交叉构建计划，不下载、构建或签名。
python -I builders/build.py --package aiocsv --version 1.4.1 --mode cross \
    --sdk "$SDK" --headers "$HEADERS" --plan

# 也可以直接指定版本目录。需要保留开发自签副本时加 --self-sign。
python -I builders/build.py archives/a/aiocsv/1.4.1 --mode cross \
    --sdk "$SDK" --headers "$HEADERS" --out "$OUTPUT" --self-sign

# native：仅鸿蒙 PC，待真机验证。在本机构建、安装并测试，不接受 --sdk 和 --headers。
python -I builders/build.py archives/a/aiocsv/1.4.1 --mode native --out "$OUTPUT" --self-sign

# 双构建验收门禁：仅鸿蒙 PC，待真机验证。ACCEPT_OUT 必须是不存在的新目录。
python -I tools/accept.py archives/a/aiocsv/1.4.1 --out "$ACCEPT_OUT" --rounds 2
```

[规范校验器包装入口](tools/validate.py) 通过临时目录把 `archives/` 映射为规范仓要求的 `packages/`，不调整仓库布局。[构建入口](builders/build.py) 另行检查配方、运行时、后端、依赖和本仓扩展配置。规范校验和计划检查不能相互替代。

实际构建时，按终端的 `Work:` 定位本次工作目录。交叉构建的 `dist/` 保存原件，`dist-signed/` 保存可选的同名开发自签副本。原生构建另有 `dist-raw/`（后端原始输出），`dist/` 是规范化后的未签名 wheel，`dist-signed/` 含自签副本和 `sign-record.json`。检查结果见 `local-summary.json`，它不是正式发布记录。交叉构建默认不链接目标 libpython；只有显式给出 `--target-libpython` 并通过静态核对才是严格链接模式，两种模式都不能代替目标运行验证。原生模式不读取 `--sdk` 和 `--headers`，工具链、运行库和签名工具由 `OHOS_NATIVE_LLVM`、`OHOS_NATIVE_SYSROOT`、`OHOS_NATIVE_LIBPYTHON`、`OHOS_SIGN_TOOL` 或本机路径解析，缺少工具时构建器报错停止，不换用其他工具。详见[构建流程、原生签名与验收门禁](docs/build-and-signing.md)。

## 配方组织

配方放在 `archives/<首字符>/<规范包名>/<版本>/`。包名按 PEP 503 规范化，版本采用 PEP 440 规范形式，目录名中的 `!` 改为 `_`。同一个包共用一份 `package.json`，每个版本只能选择 `port.json` 或 `compat.json` 之一。

| 文件或目录 | 维护内容 |
| --- | --- |
| `package.json` | 包级身份、分类、上游信息等跨版本元数据 |
| `port.json` | 需要构建的版本：源码与摘要、目标平台、依赖、后端、补丁和功能测试 |
| `compat.json` | 直接验证未修改的上游制品：文件名、摘要、导入模块和测试，不重打包 |
| `build/build.json` | 本仓可选的资源、准备操作、工具要求和构建选项，见[配置 Schema](builders/schemas/build.schema.json) |
| `patches/` | 按 `0001-描述.patch` 起连续编号，在配方中登记摘要、来源和修改原因 |
| `tests/` | 安装后的功能测试脚本，由配方的 `test.commands` 引用 |

可从 [aiocsv](archives/a/aiocsv/1.4.1/) 查看无补丁扩展配方，从 [aiohttp](archives/a/aiohttp/3.13.1/) 查看额外源码的白名单增补，从 [APSW](archives/a/apsw/3.53.4.0/) 查看多资源与补丁顺序，从 [typing-extensions](archives/t/typing-extensions/4.16.0/) 查看上游制品验证配方。

## 工程开发与验收

- [builders/core/](builders/core/) 解析运行时、筛选条件、生成计划并调度执行；[builders/common/](builders/common/) 负责输入校验、资源组装和 wheel 审核；[builders/backends/](builders/backends/) 实现具体构建与验证流程。
- [builders/core/native.py](builders/core/native.py) 实现鸿蒙 PC 本机的工具链预检、构建步骤和安装测试；[builders/common/reproducible.py](builders/common/reproducible.py) 负责 wheel 规范化、原生自签和签名记录。两者的原生路径待真机验证。
- [工程测试](tests/) 与配方的安装后功能测试分开维护。工程测试从本仓根目录运行 `python -I -B -m unittest discover -s tests`，不需要其他项目的测试或夹具。
- [sign_wheel.py](tools/sign_wheel.py) 对 OHOS 目标 wheel 生成开发自签副本或只读复查。证书信任、正式签名、发布授权和目标平台验收须分别确认。
- [accept.py](tools/accept.py) 是原生配方的双构建验收门禁：每一轮用私有的固定输入副本独立执行 `--mode native --self-sign`，再与第一轮比较签名前后 wheel 的整包 SHA-256。任何不一致、输入变化、测试失败或非原生环境都使门禁失败。通过的 `accept.json` 只是本地非正式记录，不是发布记录。门禁待真机验证。

上层规范参考：[目录规则](https://github.com/OpenHarmonyPCDeveloper/ohos-ports-spec/blob/v0.1.1/docs/目录规范.md) · [字段说明](https://github.com/OpenHarmonyPCDeveloper/ohos-ports-spec/blob/v0.1.1/docs/字段说明.md) · [流程与状态](https://github.com/OpenHarmonyPCDeveloper/ohos-ports-spec/blob/v0.1.1/docs/流程规则.md) · [权限与安全](https://github.com/OpenHarmonyPCDeveloper/ohos-ports-spec/blob/v0.1.1/docs/权限与安全.md) · [Python 生态 Schema](https://github.com/OpenHarmonyPCDeveloper/ohos-ports-spec/blob/v0.1.1/schema/ecosystems/python.schema.json)。
