# 旧配方转换与历史对照

本工程从旧 GitCode 仓提取候选配方，核对历史证据和目标 Wheel。它不维护正式配方或构建器。静态转换不执行旧脚本，不自动将候选写入正式仓。历史 `built`、路径集合相同、开发自签和目标运行通过是不同的结论。

## 目录与调用边界

以下命令从 `migration/` 根目录执行。需要正式仓时，`--repo` 指向包含 `archives/` 和 `builders/` 的**可信**仓库根目录，省略时取本项目同级的 `ohos-pypi-port/`，不依赖启动位置。两项目不必同时安装在固定路径。旧仓快照仅作为数据，切勿将它传给 `--repo`。

- [静态转换](tools/migrate.py)（Python 3.10+、PyYAML 6.x）读取 `build/manifest.yaml`、`build/build.sh` 与声明的补丁，只用目标仓路径保护 `archives/`。`--flat` 支持扁平 PR 快照。
- [迁移盘点](tools/check_p1.py) 检查迁移来源、依赖、补丁摘要、测试文件与类别覆盖；在目标仓调用公开 `builders/build.py --plan`。`--expect` 可重复，是存在性断言而不是筛选器。
- [历史回归](tools/regression.py) 在目标仓调用校验、工程测试、构建和签名工具。只从本项目读取[历史成员基线](tests/fixtures/historical-wheel-members.json)，不把基线复制到目标仓。该检查不是二次重建门禁。
- [制品对比](tools/compare_wheels.py) 直接接收两份 Wheel，不需要 `--repo`。比较同阶段文件的摘要、成员和 ELF，不执行包内代码。
- [历史头文件提取](tools/prepare_ohos_headers.py) 是可选的取证工具：从历史 PR 下载并按固定摘要提取 CPython 3.12.9 头文件到新目录。正式仓只接收已准备的头文件，不调用这个工具。

## 静态转换与复核

`LEGACY` 是旧仓只读快照，`STAGE` 必须是尚不存在且位于旧仓和目标 `archives/` 之外的路径。`REPO` 可改成独立检出的正式仓绝对路径。

```bash
REPO=../ohos-pypi-port
python -I tools/migrate.py "$LEGACY" --repo "$REPO" --out "$STAGE"
```

`needs_review`（0）仍需人工复核，`blocked`（1）有阻断项，参数或输入错误返回 2。先对照 `review.json` 和候选 `port.json`，核实依赖分类、补丁顺序、额外资源及功能测试，再由维护者决定是否纳入目标仓。不要直接复制整个暂存目录。

```bash
python -I tools/check_p1.py --repo "$REPO" --expect abess==0.4.11 --expect arc4==0.5.0 \
    --expect orjson==3.13.0 --expect numpy==2.3.3
```

盘点返回 0 表示证据、覆盖及计划检查通过；3 表示证据与覆盖完整但存在已识别的阻断；1 表示缺项或意外失败。它不验证远程文件内容。

## 历史回归与制品对照

回归会实际执行目标仓代码，可能下载缺失输入。使用具备目标构建依赖的解释器。`SPEC` 是规范仓，`SDK` 指向 `openharmony/native`，`HEADERS` 是目标 Python 头文件目录。`OUT` 使用独立可写目录；可选 `--cache` 只作为输入，输出不得在缓存内。需要严格链接时另传 `--target-libpython` 和真实目标运行库路径。

```bash
python -I tools/regression.py --repo "$REPO" --spec "$SPEC" --sdk "$SDK" \
    --headers "$HEADERS" --out "$OUT" --cache "$CACHE"
python -I tools/compare_wheels.py "$OLD_WHEEL" "$NEW_WHEEL" \
    --expected-old-sha256 "$EXPECTED_SHA256" --json
```

回归对 aiocsv、acefile、APSW、aiohttp 的未签原件与开发自签副本分别核对成员和 ELF 路径，并验证 typing-extensions 的兼容配方。按 `Regression:` 查找 `summary.json`、步骤日志与构建目录。首个失败步骤会中止后续工作。路径一致不是字节等价，也不代表鸿蒙 PC 验证通过。

## 测试和文档

本项目的测试从这里单独发现；`PORTS_REPO` 为调用实际计划入口的隔离测试指定目标仓。可选 `PORTS_EVIDENCE_ROOT` 指向只读历史输出根，用于旧制品负例；未设置时该用例直接跳过，不读取工作区的 `out/`。

```bash
PORTS_REPO="$REPO" python -I -B -m unittest discover -s tests
```

- [静态迁移说明](docs/migration.md) · [新旧构建等价性总审](docs/build-equivalence.md)
- [核心包逐项对照](docs/equivalence-core.md) · [扩展包逐项对照](docs/equivalence-p1.md) · [哈希差异定位](docs/hash-diagnosis.md)
