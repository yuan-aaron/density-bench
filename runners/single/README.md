# 单实例回放

Java、Go 和 TypeScript 共用此目录的执行器。每台机器、每组负载使用独立的 Git 克隆和实验名，避免覆盖已准备的镜像清单。

| 负载组 | 操作指南 | 配置 | 项目参数 |
| --- | --- | --- | --- |
| java | [Java](java.md) | [java.json](../../configs/single/java.json) | jdbc、refine |
| go-ts | [Go 和 TypeScript](go-ts.md) | [go-ts.json](../../configs/single/go-ts.json) | httpexpect、sucrase |

两组都用 `SINGLE_INPUTS` 指定仓库外的输入目录。从仓库根目录调用 `runners/single/prepare_inputs.py`、`runners/single/run.py` 和 `runners/single/analyze.py`。Go 和 TS 在准备与分析时加 `--go-ts`，运行时按项目参数选择。执行顺序为 check、trial、measure。详见各组指南和[实验流程](../../docs/workflow.md)。

## 从离线包校验 Go 和 TS

将整个 density-bench-single 目录传到测试机的 /home 下。在新目录中执行一次以下命令。已有 repo 目录时先核对版本，保留旧实验记录。

```bash
set -euo pipefail
cd /home/density-bench-single
sha256sum -c SHA256SUMS
git clone -b feature/go-ts-single density-bench-single.bundle repo
export SINGLE_INPUTS="$PWD/inputs/go-ts"
cd repo
python3 -B runners/single/prepare_inputs.py "$SINGLE_INPUTS" --go-ts --arch "$(uname -m)" --verify-only
```

包内已放好两条原始轨迹，无需再创建或复制输入目录。完成[机器预检](../../docs/workflow.md)后，在同一 Shell 设置 `runner=runners/single` 和 `arch=$(uname -m)`，继续[锁定镜像和模板](go-ts.md#2-锁定镜像和模板)。离线包不含镜像或模板。
