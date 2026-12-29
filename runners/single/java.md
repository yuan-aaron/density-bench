# Java 单实例回放执行器

用同一套脚本串行回放 JDBC #1838 和 OpenRefine #6161。每个项目分别在裸机、Docker runc 容器和 CubeSandbox 单沙箱中执行。每个实例用 4 GiB 内存，每 100 毫秒最多用 200 毫秒 CPU 时间。沿用父级允许的所有 CPU 和内存节点。每步内部时间由静态计时器用单调时钟测量，关闭模拟等待。

此目录供已准备好的 Linux 测试机使用。[历史数据集](../../datasets/arm-a-java-quota-20261225/HOWTO.md)里的执行器保持冻结，复算历史结果仍按数据集说明操作。

## 开跑前

脚本需要宿主 cgroup v1、384 个在线逻辑 CPU、ARM 机型 A 的 4 个或 x86 机型 B 的 8 个内存节点、Docker、CubeSandbox 本机服务及命令行工具、Python 3.11 和 CubeSandbox Python SDK 0.7.3。需获得独占时段及创建临时控制组的权限。只在受信任、隔离的测试机以 root 运行。继承的 CPU 配额已符合要求时，脚本只核验并记录“平台设置”。平台不限额时，脚本将该实例的整个虚拟机进程移入专用临时子组，记录“脚本设置”，核实每条线程后再回放。实例销毁时撤销子组。客体根据实际挂载的 cgroup v1 或 v2 控制器核验 CPU 和内存限制，缺项即停止。

本机还需 Git、支持静态链接的 GCC 和 GNU 工具。使用可信、路径简单且由操作者控制的完整 Git 工作区。镜像、模板和输入需预先准备好。x86 机型 B 已运行过整理前的执行代码。当前目录和分阶段检查只经过离线验证。ARM 机型 A 尚未用共用执行器做真机验证。

### 上机前核对

| 项目 | 执行器要求 |
| --- | --- |
| CPU 与调度 | 存在 CPU 频率策略，全核为 `performance`，允许使用逻辑 CPU 0–383，内存节点范围与机型相符 |
| 平台 | 本机 CubeAPI 端口 3000、单节点健康查询端口 3010、客体命令端口 49983 可用，节点健康且可调度 |
| 空闲状态 | 无其他活跃沙箱，1 分钟负载小于 25，入口采样 2 秒内整机 CPU 忙碌占比低于 6% |
| 容量 | 可用内存大于 80 GiB，根分区余量大于 6 GiB，实验目录余量大于 22 GiB，共享内存仍有余量。另需预留镜像解包空间 |

不满足条件就暂停并记录原因。不要修改共享机器的调速策略、清缓存或停止其他任务。

## 输入对应关系

以下命令在全新克隆的仓库根目录执行，使用 Bash。无需旧工程或其余 53 项轨迹。准备阶段只使用已获授权的输入，原件可能包含完整操作历史，不得提交。

### 1. 核对离线输入

向数据提供方取得下列文件，放在仓库外可写的专用目录。不要用同名精简轨迹替换校准原件。两项任务的步数、转换后校验值、源码提交、镜像和参考摘要见[负载配置](../../configs/single/workloads.json)。

```text
density-bench-single/inputs/
├── cases.json
├── microsoft__mssql-jdbc-1838.replay.json
├── openrefine__openrefine-6161.replay.json
└── x86-b/reference/                         # 仅 x86_64 需要
    ├── cases.json
├── microsoft__mssql-jdbc-1838.json
    └── openrefine__openrefine-6161.json
```

先在输入目录的 cases.json 中写入 `{"jdbc": {}, "refine": {}}`，也可按[统一清单](README.md)只选一项或混排其他项目。以下以两项 Java 为例。ARM 参考随冻结数据集提供。将 `SINGLE_INPUTS` 换成实际输入目录的绝对路径。先在不连接平台的情况下核对输入。准备机与目标机架构不同时，把 `arch` 显式设为 `x86_64` 或 `aarch64`。验证成功后输出两个项目的镜像引用。

```bash
set -euo pipefail
export SINGLE_INPUTS="$HOME/density-bench-single/inputs"
arch="$(uname -m)"
python3 -B runners/single/prepare_inputs.py "$SINGLE_INPUTS" --arch "$arch" --verify-only
```

### 2. 准备本机镜像与模板

单实例准备保留镜像自带的 JDK。预检从 JAVA_HOME 和 mvn -v 读取默认 JDK、Maven 实际使用的 JDK 以及 Maven 版本，允许同一镜像里两套 JDK 不同。三种环境必须一致。两条 Java 轨迹都调用 python3，镜像仍需具备可用的 Python 3 和离线 Maven 配置。

按[实验流程](../../docs/workflow.md)固定完整提交，按目标机建卡并通过预检，保留 `experiment`、`work` 和 `$work/preflight.json`。以下步骤仅在获准的 Linux 测试机上执行。SDK 固定为 `cubesandbox==0.7.3`，与并发测试的虚拟环境分开。确认有 GNU tar、Git、静态编译工具、Docker、CubeSandbox 本机服务及 `cubecli`、`cubemastercli`，解包前工作盘至少剩余 25 GiB。

在获准联网时，对上一步的两份完整引用分别执行 `docker pull "$IMAGE"`。离线部署时导入同摘要的镜像，确认 `docker image inspect "$IMAGE"` 能按摘要查到正确架构的镜像且 `RepoDigests` 匹配。普通标签或只有镜像 ID 的副本不能代替摘要。请平台管理员用对应镜像准备两份 READY 模板，分别限 2 vCPU、4 GiB。模板 ID 和平台版本文件因机器而异，不能照搬其他测试机的取值。

两个模板 ID 须不同，均以 `tpl-` 开头，余下字符限英文字母、数字、下划线或短横线。使用平台安装记录提供的版本文件，首行须为实际部署版本。准备脚本不联网，不创建沙箱，也不覆盖内容不同的目标文件。若工作区已用于其他负载，请使用新的克隆。

在 cases.json 中填写各自的实际模板 ID，例如 `{"jdbc":{"template":"tpl-example1"},"refine":{"template":"tpl-example2"}}`。

```bash
: "${CUBE_VERSION_FILE:?指定首行记录部署版本的文件}"
export CUBE_VERSION_FILE
test -s "$CUBE_VERSION_FILE"
python3 -B runners/single/prepare_inputs.py "$SINGLE_INPUTS"
```

脚本在输入目录生成 `images.csv`，在 `runners/density-native/` 内生成 `prep/catalog.json`、`suite/traces/` 两份转换轨迹及适用的 x86 参考文件。它先按架构验证参考文件，再核对原件和转换后的完整摘要。模板与镜像在目标机上的实际状态仍需在空实例检查时核实。

### 3. 构建裸机文件系统

仅在可信、独占的测试机上以 root 执行。切换用户后回到同一仓库根目录，重新激活该机受信任的 Python 3.11 环境。根据实验卡恢复 `experiment` 和两个绝对路径，避免因 `HOME` 改变而读错输入。核实工作区归属及 Git 提交，禁止用全局信任设置绕过目录检查。以下检查和后续操作使用同一 Bash 会话。

```bash
set -euo pipefail
: "${experiment:?恢复实验名}" "${SINGLE_INPUTS:?恢复校准输入绝对路径}"
: "${CUBE_VERSION_FILE:?恢复平台版本文件绝对路径}"
export SINGLE_INPUTS CUBE_VERSION_FILE
work="perf-results/$experiment"
test -s "$work/preflight.json"
test -s "$SINGLE_INPUTS/images.csv"
test -s "$CUBE_VERSION_FILE"
python3 -c 'import sys, importlib.metadata as m; assert sys.version_info[:2] == (3, 11) and m.version("cubesandbox") == "0.7.3"'
git rev-parse HEAD
```

核对组号 50700 和用户号 53049 未占用。解包复用既有工具，从清单读取任务。该步骤创建临时 Docker 容器用于导出文件系统，结束时移除。若失败，请保留诊断记录，在新工作区排除问题后重试。

```bash
python3 -B runners/single/prepare_inputs.py "$SINGLE_INPUTS" --extract
```

确认 `bases/` 下有两份文件系统、`prep/configured/` 下有两份配置。准备与测量之间不要变更代码、输入或模板。

## 按阶段运行

在测试机的仓库根目录执行。先审核代码，核实独占时段和上述输入。在以下各阶段，任一命令失败都应停下。保留失败目录，解决问题后用新实验名重新预检。

**1. 检查空实例。** 编译静态计时器，分别核实三种环境的资源限制、依赖、计时器和工作区。此阶段不执行轨迹。

```sh
gcc -O2 -static -o runners/single/meter runners/single/meter.c
python3 -B runners/single/run.py check "$experiment"
```

**2. 裸机校准。** 按[统一入口](README.md#分阶段运行)核对每个项目的实测结果，确认后再执行 approve。

```sh
python3 -B runners/single/calibrate.py run "$experiment"
cat "perf-results/$experiment/candidate.json"
```

```sh
python3 -B runners/single/calibrate.py approve "$experiment"
```

**3. 试跑。** 两项空实例检查均通过后执行。每个环境回放一次。核对 JDBC 第 34 步构建成功，OpenRefine 第 41、42 步输出正常，确认编译产物、管道状态及补丁与参考一致。

```sh
python3 -B runners/single/run.py trial "$experiment"
```

**4. 正式测量。** 两项试跑都通过并完成复核后执行。按[轮数配置](README.md#设置测量轮数)执行。仓库示例预热 1 次、正式测量 3 轮。复现历史基准时设为 1 次预热、6 轮正式测量。

```sh
python3 -B runners/single/run.py measure "$experiment"
```

在全部阶段为 `run.py` 追加 `--qemu PID START_TICKS` 可监控已确认的背景虚拟机。连续三个一秒区间占用超过一个 CPU 时停止。在实验目录创建 `STOP` 文件可请求停止。每批前后核对快照。客体挂钟偏移变化超过往返误差加 50 毫秒，或逐步挂钟与单调时钟差值波动超过 50 毫秒，均判无效。

## 复核与汇总

同一实验的各批记录位于 `$work/raw/<阶段>-<项目>/`。每批的 `plan.json` 保存 Git 提交、负载配置、输入摘要和实际参数。运行器会拒绝已跟踪文件有改动的工作区，并在复用前序记录时核对两个项目的版本、环境快照和背景监控参数。进入正式测量前还会复核两项试跑的逐步记录。每阶段对同一项目只写一次。清理与结束检查成功后才写 `verified.json`。

在相同提交下，从仓库根目录执行以下命令。无需连接平台或安装 SDK。异机复算时完整带走该实验目录，包括基线快照。

```sh
python3 -B runners/single/analyze.py "$experiment"
```

脚本重查工作量，用逐步记录核对每次命令累计秒数，再按已核实的记录值统计。序号从 0 开始，前 warmup 个样本只校验，后续 rounds 个样本进入统计。`$work/results/summary.csv` 按项目和环境给出样本数、中位数及样本标准差。比较前仍需审阅实验卡、环境证据和异常记录。
