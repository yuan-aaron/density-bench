# 单实例回放

只编辑仓库外的 `$SINGLE_INPUTS/cases.json`。文件中有几个项目，就按书写顺序串行执行几个。命令行无需指定语言或项目。内置的六个项目可任意组合，每个项目都有固定的轨迹、镜像要求和验收规则。

| 项目名 | 负载 | 准备说明 |
| --- | --- | --- |
| httpexpect | Go | [工具链和模块缓存](go-ts.md) |
| sucrase | TypeScript | [Node 与 Yarn 离线依赖](go-ts.md) |
| kong | Go · alecthomas/kong #169 | [工具链和模块缓存](go-ts.md) |
| zod | TypeScript · fabien0102/ts-to-zod #240 | [ts-node 和 npm 离线依赖](go-ts.md) |
| jdbc | Java | [JDBC 输入](java.md) |
| refine | Java | [OpenRefine 输入](java.md) |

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

包内附四条轨迹和[默认清单](../../configs/single/cases.json)，不含镜像或模板。只测一个项目时删去其他键。加入 Java 时，先在同一输入目录补齐对应原件和适用的 x86 参考。只做轨迹校验和预览时，image 和 template 可以留空。

```json
{
  "httpexpect": {
    "image": "",
    "template": ""
  },
  "sucrase": {
    "image": "",
    "template": ""
  },
  "kong": {
    "image": "",
    "template": ""
  },
  "zod": {
    "image": "",
    "template": ""
  }
}
```

## 准备测试机

按[实验流程](../../docs/workflow.md)完成独占机器预检和环境快照。按[主机要求](java.md#开跑前)准备工具和平台，在本机清单中补齐每个项目的模板 ID。httpexpect、sucrase、kong、zod 另填本机架构的完整镜像引用。jdbc、refine 的镜像已按架构锁定，只填 template。下例演示混合项目，使用前替换示例值，摘要必须是 64 位小写十六进制数。

```json
{
  "httpexpect": {"image": "registry.example/replay/httpexpect@sha256:<摘要>", "template": "tpl-example1"},
  "jdbc": {"template": "tpl-example2"}
}
```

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

每个阶段只执行一条命令。某项失败即停止，保留失败记录。空实例检查通过后才能试跑。试跑后核对关键命令、退出码和补丁，再启动正式测量。

```bash
python3 -B "$runner/run.py" check "$experiment"
```

```bash
python3 -B "$runner/run.py" trial "$experiment"
```

```bash
python3 -B "$runner/run.py" measure "$experiment"
python3 -B "$runner/analyze.py" "$experiment"
```

汇总自动读取实验目录内保存的 cases.json。单机结果为 results/summary.csv 和 comparison.csv，按项目、环境及指标分行。两台机器的项目及顺序应相同，镜像和模板分别配置。将两个完整实验目录放在同一提交的 perf-results 下，执行以下命令，结果在首个实验的 results/pair-summary.csv 和 pair-comparison.csv。

```bash
python3 -B runners/single/analyze.py "$arm_experiment" --compare "$x86_experiment"
```
