# 从 Git 提交到可复核的实验记录

复算已有数据时，直接使用[数据集说明](../datasets/arm-a-java-quota-20261225/HOWTO.md)。下面的流程用于实际执行轨迹，或把一项实验交给其他人复跑。

## 1. 固定代码和输入

请使用独立的 Git 工作区。复跑时，从原实验卡或 Java 批次的 `plan.json` 取得 `git_commit`，在新克隆中执行 `git checkout --detach "$COMMIT"`。新实验也要记录完整提交号。先确认下列命令输出的版本符合预期，且已跟踪文件没有改动。

```sh
git rev-parse HEAD
git status --short --untracked-files=no
```

在仓库根目录建立实验目录。下例使用一个本地实验名，替换为自己的日期、问题和机器代称。每台机器单独建卡。改变基线、规模或阈值时，新建实验并在卡片中说明原因。

```sh
experiment=20261228-java-arm-a
work="perf-results/$experiment"
mkdir -m 700 "$work" && cp docs/experiment.md "$work/experiment.md"
```

将卡片登记到自己的实验总表，具体机器的进度和证据只保存在本地。将下列资料与卡片关联，记录可获取的位置、版本和校验值。公开仓库不包含全部输入。

| 资料 | 复跑前应核对的内容 |
| --- | --- |
| 执行代码 | 本仓库和所用外部驱动的完整 Git 提交、实际命令 |
| 测试负载 | 原始轨迹、转换后轨迹、源码版本、镜像摘要、离线依赖和已审核的参考结果 |
| 环境 | 机器身份、内核、平台与工具版本、CPU 和内存配额、调度范围、网络、缓存及等待策略 |
| 验收方法 | 关键步骤、预期退出码、补丁、编译产物、超时和排除规则、计时边界及波动阈值 |

## 2. 核对目标机和限制

确认测试机、项目、预计耗时和独占时段。先从可信资产记录取得机器身份摘要。如果系统未暴露预取器，先在固件界面核实，填写卡中的状态、来源和查看时间，同时把这份说明存入变量 `PREFETCH_EVIDENCE`。获准连接后，在控制端用实验卡中的 SSH 别名设置 `TARGET`，执行只读预检。卡片、连接别名和机器摘要仅保存在本地。

```sh
python3 -B experiment-checks/preflight.py "$work/experiment.md" "$TARGET"
```

预检通过后，在目标机上使用相同提交和实验名。若控制端与目标机分开，先在目标机的仓库根目录设置相同的 `experiment` 和 `work`，建立专用目录。将可信摘要设为 `MACHINE_SHA256`，保存预检基线。需要人工补证时，在首次执行前就给下方命令追加 `--manual "prefetch=$PREFETCH_EVIDENCE"`。对照实验卡逐项核准。

```sh
python3 -IB experiment-checks/env_snapshot.py --machine-id-sha256 "$MACHINE_SHA256" --out "$work/preflight.json"
```

缺项、身份不符或出现其他负载时先停查。采集失败也可能写出文件，快照工具拒绝覆盖。保留失败记录，补齐证据后换新实验目录重试。

## 3. 在同一版本上完成预检、试跑和测量

[单实例回放](../runners/single/README.md)按同一实验名保存各阶段证据。先用空实例验证约束，完成本机裸机校准并审核候选结果，再逐项试跑。人工复核输出和补丁后才能扩大规模。每组预热 1 次、正式测量 6 次。每批前后均需环境快照。发生干扰或约束失配时停止自己的实验，标明受影响批次，保留证据。修正后重新预检并整批重跑。

[裸机并发](../runners/density-native/README.md)和[沙箱并发](../runners/density-sandbox/README.md)各自保留原有命令和输出布局，现阶段用于诊断。沙箱驱动只使用 [AtomGit 的固定版本](../runners/density-sandbox/README.md#准备依赖)。记录驱动版本、生成配置、快照和结果目录。两套工具还没有统一工作量验收，不能将历史并发记录作为正式对照。

## 4. 复核、交接与发布

单实例的卡片和环境基线位于 `perf-results/<实验名>/`。完整保存该目录，包括 `raw/` 下的计划、逐步记录及每批快照。按入口说明生成 `results/` 下的汇总表。在卡中记录样本数、中位数、样本标准差、异常、结论边界和未解问题，同步总表。复跑首先核对工作量和资源约束，耗时会受硬件和背景负载影响。

交接时提供完整提交号、卡片、输入清单和获准共享的离线包。先按清单校验，再从空实例检查开始。私有资料留在受控位置。发布数据前复核有效性和可公开范围，去除主机标识、地址、凭据和内部路径。仅将可独立复算的脱敏材料提交到 `datasets/`，报告引用数据集及对应版本。

### 交付与历史追溯

- 报告和演示文稿在 [materials](https://github.com/North-C/materials) 维护。交接时附数据集、提交号和统计口径，图表由已核验的 CSV 生成。执行器目录不收报告副本。
- 历史复算从[冻结数据集](../datasets/arm-a-java-quota-20261225/HOWTO.md)开始。保留当时的执行代码、校验清单与[参考记录](../perf-results/native55/kp/reference/)。不要用当前驱动覆盖历史记录，也不要用历史测量为当前驱动背书。

## 5. 修改公共代码

在功能分支修改执行器或配置，避免向实验目录复制源码。根据变动运行离线测试和数据复算，区分模拟验证与真机实测。遵循[PR 规范](pull_requests.md)，按[模板](pull_request_template.md)提交草稿，自查通过后交由维护者评审和手动合并。正式实验记录合并后的完整提交号。不要用功能分支名代替提交号。

```sh
python3 -B -m unittest discover -s runners/single/tests
(cd runners/density-native && sha256sum -c SHA256SUMS)
```

沙箱模板测试另需外部轨迹，见[准备依赖](../runners/density-sandbox/README.md#准备依赖)。
