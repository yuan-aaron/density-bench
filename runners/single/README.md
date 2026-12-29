# 单实例回放

全部项目的轨迹、分组和验收标准统一维护在 [workloads.json](../../configs/single/workloads.json)。选择本次测试项目时，只编辑仓库外的 `$SINGLE_INPUTS/cases.json`。按 `cases` 内的项目顺序串行执行。命令行无需指定语言或项目。默认选择两项 Java 和四项较短的 Go、TS 轨迹，以下项目可任意组合，每个项目都有固定的轨迹、镜像要求和验收规则。

| 项目名 | 负载 | 准备说明 |
| --- | --- | --- |
| datree | Go · datreeio/datree #401 | [离线准备](go-ts.md) |
| konstraint | Go · plexsystems/konstraint #275 | [离线准备](go-ts.md) |
| urql | TypeScript · FormidableLabs/urql #410 | [离线准备](go-ts.md) |
| vuex-smart-module | TypeScript · ktsn/vuex-smart-module #243 | [离线准备](go-ts.md) |
| happy-dom | TypeScript · capricorn86/happy-dom #824 | [离线准备](go-ts.md) |
| httpexpect | Go | [工具链和模块缓存](go-ts.md) |
| sucrase | TypeScript | [Node 与 Yarn 离线依赖](go-ts.md) |
| kong | Go · alecthomas/kong #169 | [工具链和模块缓存](go-ts.md) |
| zod | TypeScript · fabien0102/ts-to-zod #240 | [ts-node 和 npm 离线依赖](go-ts.md) |
| jdbc | Java | [JDBC 输入](java.md) |
| refine | Java | [OpenRefine 输入](java.md) |

各项目沿用镜像内的工具版本，无需在 cases.json 填版本号。预检在 before.txt 中记录实际版本，并核对同一项目的裸机、Docker 和沙箱是否一致。Go 和 TS 镜像缺少 Python 3 时记录为 absent，轨迹直接调用 python3 时仍要求它可用。旧版 Node 缺少 os.availableParallelism 时，使用限额后的 os.cpus 数量。宿主机的执行器和 SDK 要求不变。

## 一条命令完成单实例测试

已准备好的测试机上，在仓库根目录执行：

```bash
./run-single
```

默认读取仓库同级的 `../inputs/cases.json`。也可用 `SINGLE_INPUTS` 或 `./run-single --inputs /path/to/inputs` 指定私有输入目录，命令行优先。请勿将模板 ID 写入 Git 跟踪的样例。只想查看计划时用 `./run-single --dry-run`，不会访问 Docker 或启动实例。入口等价于 `python3 -B runners/single/run.py all`，优先使用仓库同级的 `../venv/bin/python3`，也可通过 `SINGLE_PYTHON` 指向已安装 SDK 的 Python。

例如，只对 Datree 的沙箱做一次正式测量，替换示例模板 ID 后保存为私有 `cases.json`。

```json
{
  "environments": ["sandbox"],
  "warmup": 0,
  "rounds": 1,
  "cases": {
    "datree": {"template": "tpl-example"}
  }
}
```

命令按顺序完成主机快照、本机镜像锁定、输入准备、计时器编译、空实例检查、裸机校准、自动复核、试跑、预热、正式测量和汇总。上例会回放三次，分别为裸机校准、沙箱试跑、沙箱正式测量。仅最后一次计入统计。未选择 sandbox 时可省略模板，仍需测试机平台监控服务。自动复核会重算校准结果、检查命令状态、补丁及证据摘要，在 approved.json 标注 `approval_mode=automatic`。需人工审查日志时使用下方分阶段命令。

默认生成时间和架构组成的实验名，也可以指定 `./run-single my-run-01`。已有目录不会覆盖。失败后保留现场，查看 `perf-results/<实验名>/` 下的分阶段日志。成功后查看 `results/summary.csv` 和 `results/comparison.csv`。单环境没有可比较的百分比，相关列为空。

### 每台机器首次准备

- 按下文准备可信的独占测试机、离线轨迹、对应镜像和 READY 模板。镜像需要已导入本机 Docker。私有目录需包含所选项目的 `*.replay.json` 和所需参考文件。镜像摘要可由 `images.<架构>.json` 提供，也可按清单和项目默认镜像从本机 Docker 读取。使用派生镜像时务必指定对应摘要。一键模式允许从完整镜像清单选择部分项目，按 cases 顺序执行，不修改输入目录。
- 机器身份与 BIOS 预取证据可使用环境变量 `MACHINE_SHA256`、`PREFETCH_EVIDENCE`，或把本机已核实的 `preflight.json` 放在私有输入目录。只复用机器身份及手工预取说明，每次重新采集当前状态。未提供身份摘要时使用现场机器身份，无法自动读取预取设置时需提供证据。平台版本文件默认取 `/usr/local/services/cubetoolbox/VERSION.txt`，可设置 `CUBE_VERSION_FILE`。
- 每次运行在实验目录保存输入和准备记录的副本。解包目录按镜像复用，先查本工作区已准备的同版本数据，首次缺失会自动解包到 `runners/density-native/prep/single-cache/`。演练或正式测试期间不要删除正在使用的解包目录。更改项目、模板、环境或轮数后，直接重新执行命令。

## 从离线包开始

将整个 density-bench-single 目录传到测试机的 /home 下。先验包，再编辑本机清单。在新目录中执行一次以下命令。已有 repo 时请保留原实验，使用新目录解包。

```bash
set -euo pipefail
cd /home/density-bench-single
sha256sum -c SHA256SUMS
git clone -b feature/go-ts-single density-bench-single.bundle repo
export SINGLE_INPUTS="$PWD/inputs"
cd repo
runner=runners/single
python3 -B "$runner/prepare_inputs.py" "$SINGLE_INPUTS" --verify-only
python3 -B "$runner/run.py" check preview --dry-run
```

核对离线包中的轨迹是否覆盖[默认清单](../../configs/single/cases.json)。旧包需要按[项目指南](go-ts.md)补齐新轨迹。只测一个项目时删去其他键。加入 Java 时，先在同一输入目录补齐对应原件和适用的 x86 参考。只做轨迹校验和预览时，template 可以留空。

以下示例只选择 Go 和 TS。完整的默认清单还包含 jdbc、refine。

```json
{
  "warmup": 1,
  "rounds": 3,
  "cases": {
    "datree": {"template": ""},
    "konstraint": {"template": ""},
    "urql": {"template": ""},
    "vuex-smart-module": {"template": ""}
  }
}
```

### 设置测量轮数

- `warmup` 为每个项目在每个环境的预热次数，允许 0 或更大的整数。预热记录也会校验，但不参与统计。
- `rounds` 为每个环境的正式测量次数，至少为 1 的整数。只有一次测量时，样本标准差留空。
- 轮数只控制 `measure`。裸机校准仍为一次，`trial` 仍在每个环境各执行一次。六个默认项目按 1+3 执行时，测量阶段共预热 18 次、正式回放 54 次。
- 每满 6 轮沿用历史六种排列。余下的轮次从裸机、容器、沙箱开始轮换，配置 3 轮时每个环境在每个位置各执行一次。
- 旧版平铺清单仍可用。省略字段时分别沿用历史值 1 和 6。要对齐历史 Java 轮数，显式写入 `"warmup": 1, "rounds": 6`。
- `environments` 可选，默认 `["native", "container", "sandbox"]`。填写后 `check`、`trial`、`measure` 和汇总只处理所列环境，例如只跑沙箱：`"environments": ["sandbox"]`。取值必须是非空、不重复的环境列表；裸机校准仍固定执行 `native` 以生成参考基线。
- `check` 会保存清单和轮数。只改轮数时，可沿用已准备的镜像和输入，使用新实验名从预检开始。分阶段模式更换项目需重新准备输入、镜像锁和工作区。一键入口会自动建立独立的实验记录。

用 `python3 -B "$runner/run.py" measure preview --dry-run` 查看项目顺序和轮数。

## 准备测试机

按[实验流程](../../docs/workflow.md)完成独占机器预检和环境快照。按[主机要求](java.md#开跑前)准备工具和平台，按项目指南准备包含完整离线依赖的镜像。每台机器独立校准。先在本机 Docker 导入或拉取镜像，再采集摘要。

```bash
python3 -B "$runner/calibrate.py" images
```

此命令只读本机 Docker，按项目和本机架构查找 Java 的固定镜像或 Go、TS 的 source_images 标签。检查架构和仓库名，按清单顺序写入 `$SINGLE_INPUTS/images.aarch64.json` 或 `images.x86_64.json`。仅有镜像 ID、无可用 RepoDigest 时停止。若补齐依赖后使用不同仓库或标签，在首次采集时改用下例，可重复追加 --image。

```bash
python3 -B "$runner/calibrate.py" images --image datree=registry.example/replay/datree:offline
```

采集后核对镜像版本及模板来源，在 cases.json 填好对应的 template。每个模板 ID 必须唯一。已锁定的 Java 镜像不允许改写。兼容旧版在 cases.json 明确提供完整 Go、TS 镜像摘要的方式，和本机锁冲突时停止。镜像锁、候选和审核记录均不覆盖。

在已授权的专用测试机上，以 root 在仓库根目录执行。确认本机 Docker 能按摘要读取所有镜像，模板已就绪。解包按清单自动选择项目。首次准备后清单即固定，改变项目、顺序、镜像或模板需另建实验和工作区。

```bash
: "${experiment:?恢复本机实验名}" "${CUBE_VERSION_FILE:?指定平台版本文件}"
export SINGLE_INPUTS CUBE_VERSION_FILE
test -s "perf-results/$experiment/preflight.json"
test -s "$CUBE_VERSION_FILE"
python3 -B "$runner/prepare_inputs.py" "$SINGLE_INPUTS" --extract
gcc -O2 -static -o "$runner/meter" "$runner/meter.c"
```

## 分阶段运行

每个阶段只执行一条命令。某项失败即停止，保留失败记录。空实例检查通过后先做裸机校准。试跑后核对关键命令、退出码和补丁，再启动正式测量。

```bash
python3 -B "$runner/run.py" check "$experiment"
```

以下命令对每个项目单独回放一次裸机轨迹。校准沿用空实例检查的配额、工作区、计时器及干扰检查。它与预热、正式样本分别保存。

```bash
python3 -B "$runner/calibrate.py" run "$experiment"
cat "perf-results/$experiment/candidate.json"
```

逐项查看 `raw/calibrate-<项目>/native-0/` 的 commands.log、steps.jsonl、before.txt、after.txt 和 result.json。确认实际执行了编译和测试，非零退出符合轨迹，补丁一致。Go、TS 还需核对 changes.diff 和 submitted.patch。确认后执行下列命令。脚本重算候选，拒绝证据变化，通过后生成 approved.json。

```bash
python3 -B "$runner/calibrate.py" approve "$experiment"
```

试跑和测量绑定本机 approved.json、裸机参考结果、镜像摘要和环境基线。未审核或输入变更会阻止运行。

```bash
python3 -B "$runner/run.py" trial "$experiment"
```

```bash
python3 -B "$runner/run.py" measure "$experiment"
python3 -B "$runner/analyze.py" "$experiment"
```

汇总自动读取实验目录内保存的 cases.json。单机结果为 results/summary.csv 和 comparison.csv，按项目、环境及指标分行。两台机器的项目、顺序、预热次数和正式轮数应相同，镜像和模板分别配置。将两个完整实验目录放在同一提交的 perf-results 下，执行以下命令，结果在首个实验的 results/pair-summary.csv 和 pair-comparison.csv。

```bash
python3 -B runners/single/analyze.py "$arm_experiment" --compare "$x86_experiment"
```

## 配置与校准记录

| 字段 | 含义 |
| --- | --- |
| images、reference_sha256 | 两种架构分别锁定镜像和参考文件。仓库保留已核实的 Java 值。Go 和 TS 的空值表示尚无已发布的单实例记录。每台机器的实测值写入 approved.json 的 cases 下，保留本机架构键，不改 Git 配置 |
| source_images、seed_sha256 | Go 和 TS 初次校准使用的源镜像标签和历史工作量参考摘要。首次校准仍须匹配原轨迹、退出码、管道及补丁。历史并发参考不计作本机实测 |
| groups | 以 1 为起点的互斥步骤分组。Java 单列 maven_s 和 java_s，other_s 只含剩余步骤。与旧版仅扣除 Maven 的 other_s 口径不同 |
| initial_workspace | 可选。按镜像摘要限定历史工作区的文件和 Git 状态摘要，仅用于原 ARM 和 x86 Vuex 的已知锁文件差异。其他镜像仍须工作树干净 |
| min_seconds | 关键步骤的验收下限。0 表示只检查状态、输出等证据。observed_seconds 保存本次校准实测秒数，group_seconds 是各组累计秒数。单次校准不会自动改写下限 |
| artifacts | Java 保存输入 JAR 数、类文件和运行依赖数。Go、TS 保存依赖文件摘要 deps_sha256，另验收源码差异和提交补丁，不推断编译产物数量 |

如需发布经审核的 Go 或 TS 参考，应同时固定相应架构的 images 和 reference_sha256，并将审核过的裸机 result.json 作为 `$SINGLE_INPUTS/reference/<架构>/<instance_id>.json` 受控分发。已有历史实验用其原提交复算。新流程需要新的实验目录。
