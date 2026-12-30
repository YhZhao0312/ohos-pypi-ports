# ohos-python-ports 工作区

这里有两个独立工程。**维护配方、构建和验证 Wheel 请进入正式仓；从旧仓转换配方或比对历史制品请进入迁移工程。**

| 工程 | 入口 | 内容 |
| --- | --- | --- |
| [ohos-pypi-port/](ohos-pypi-port/README.md) | [工程手册](ohos-pypi-port/docs/engineering-guide.md) · [构建与开发自签](ohos-pypi-port/docs/build-and-signing.md) | 正式配方、公共构建器、校验和签名工具、工程测试。可独立检出，不依赖迁移工程。 |
| [migration/](migration/README.md) | [旧配方转换](migration/docs/migration.md) · [历史等价性审查](migration/docs/build-equivalence.md) | 旧仓静态预览、迁移证据盘点、历史成员基线与制品对比。候选经人工复核后才能进入正式仓。 |

各 README 的命令都从对应工程根目录执行。迁移工具用 `--repo` 指向可信的正式仓根目录，默认取同级 `ohos-pypi-port/`。旧仓快照是转换输入，不是执行目标。工作区根目录的 `out/` 保留原有证据，不属于任一工程的源码或默认输入。

[SPEC-GAP.md](SPEC-GAP.md) 是标准仓格式差异分析：静态对照正式仓与上游规范的格式差别并提出上提建议。它不属于任一工程，不被任何脚本读取。
