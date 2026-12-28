# Go 与 TypeScript 单实例回放

入口沿用 `runners/java-single/`。每台专用机在独立克隆中跑一对项目，使用与 [Java](README.md) 相同的 384 逻辑 CPU 主机检查、2 CPU 配额、不绑核、4 GiB、tmpfs、静态计时器、关闭模拟等待和三环境轮换。只在独占的受信任 Linux 测试机上以 root 执行回放。准备与分析可以离线完成。当前只做过离线验证。

| 项目 | 有效步数 | 关键命令及耗时下限 |
|---|---:|---|
| httpexpect #230 | 97 | 第 82、90、97 步 go test 各 1 秒 |
| Sucrase #800 | 132 | 第 90 步 npm run build 和 120 步 npm test 各 5 秒，第 123 步 Mocha 0.2 秒 |

每个项目仅代表该轨迹。高并发时的争用、模型等待、吞吐和尾延迟需另测。

## 1. 准备两份轨迹

按[实验流程](../../docs/workflow.md)在 ARM 和 x86 上分别建立实验卡、记录同一完整提交并完成机器预检。继承 [Java 上机条件](README.md#开跑前)。以下命令从仓库根目录执行。将 `REPLAYS` 指向密度指南的 `verified-384/replays`，`SINGLE_INPUTS` 指向仓库外新的私有输入目录。不要把原始轨迹、模板 ID、镜像锁或日志提交到 Git。

```bash
set -euo pipefail
: "${REPLAYS:?指定轨迹目录}" "${SINGLE_INPUTS:?指定新的绝对路径}"
export SINGLE_INPUTS
arch=$(uname -m)
runner=runners/java-single
mkdir -m 700 "$SINGLE_INPUTS"
cp "$REPLAYS"/{gavv__httpexpect-230,alangpierce__sucrase-800}.replay.json "$SINGLE_INPUTS/"
python3 -B "$runner/prepare_inputs.py" "$SINGLE_INPUTS" --go-ts --arch "$arch" --verify-only
```

无镜像锁时仅校验原件及去掉末尾 submit 的转换轨迹。使用 [配置](../../configs/go-ts-single.json) 中的步骤号和摘要。

## 2. 锁定镜像和模板

从指南的 `manifest-54.csv` 按实例名和平台查找源镜像。准备阶段在可联网环境补齐依赖，打包为各架构可供 Docker 和模板共同使用的离线镜像。不得只修改裸机解包目录。使用可信镜像，清除凭据和无关缓存，确保工作树干净。测量时禁用测试命令外网访问，保留回环及沙箱控制通道。

- 两个镜像都需要 Bash、Python 3、Git、GNU coreutils、util-linux、可用的 /root 和 /tmp。工作目录分别为 /httpexpect 和 /sucrase，保留 .git，/testbed 可缺省或为指向对应目录的软链接。项目和 /root 会分别复制到 2 GiB tmpfs，计入实例内存，请给编译和测试留足空间。
- Go 需预装匹配 go.mod 的工具链和完整模块缓存。执行器优先选用已缓存的 toolchain 指令对应版本，禁用工具链和模块下载，使用 GOMAXPROCS=2 和 GOFLAGS=-p=2。首步按原命令清空构建缓存。
- Sucrase 需要 Node 20.20.2、npm、Yarn 1.22.22、项目 node_modules、/opt/yarn-mirror 和 /root/.cache/yarn/v6。参考[现有离线准备逻辑](../density-native/suite/preload_yarn.py)打包 Node、Yarn 离线包装脚本、镜像源和缓存。该脚本依赖其他项目，不能在仅两项的工作区直接运行。原始 SWR 标签不保证具备这些依赖。执行器通过 NODE_OPTIONS 限制 Node 的 os.cpus 和 os.availableParallelism，空实例阶段核实为 2。
- 按平台核实镜像仓库摘要、源码提交、可执行工具及依赖版本。使用 docker image inspect 确认本机能按完整 RepoDigest 读取镜像。用同一用户态制作带 envd 的 READY 模板，每个项目各一个。按 Java 步骤核实机器和模板归属。

在每台机器的 `$SINGLE_INPUTS/images.lock.json` 填写实际值。arch 使用 aarch64 或 x86_64。下面是格式示例，占位值会被拒绝。

```json
{
  "arch": "aarch64",
  "images": {
    "httpexpect": "registry.example/replay/httpexpect@sha256:<64位摘要>",
    "sucrase": "registry.example/replay/sucrase@sha256:<64位摘要>"
  }
}
```

```bash
: "${HTTPEXPECT_TEMPLATE:?指定 Go 模板}" "${SUCRASE_TEMPLATE:?指定 TS 模板}"
: "${CUBE_VERSION_FILE:?指定平台版本文件}" "${experiment:?恢复本机实验名}"
export CUBE_VERSION_FILE
test -s "perf-results/$experiment/preflight.json"
python3 -B "$runner/prepare_inputs.py" "$SINGLE_INPUTS" --go-ts --arch "$arch" \
  --image-lock "$SINGLE_INPUTS/images.lock.json" \
  --httpexpect-template "$HTTPEXPECT_TEMPLATE" --sucrase-template "$SUCRASE_TEMPLATE"
(
  cd runners/density-native
  cases=(gavv__httpexpect-230 alangpierce__sucrase-800)
  python3 -B suite/prepare.py extract --root "$PWD" "${cases[@]}"
  python3 -B suite/seed.py "${cases[@]}"
)
gcc -O2 -static -o "$runner/meter" "$runner/meter.c"
```

## 3. 分阶段运行

使用同一 Bash 会话，检查 SDK 0.7.3 和 Python 3.11。任一命令失败时停止，保留证据。先执行空实例检查，核对三种环境的源码、工具和依赖摘要、资源配额及计时探针。

```bash
for case in httpexpect sucrase; do python3 -B "$runner/run.py" check "$case" "$experiment"; done
```

空实例均通过后，每个项目在裸机、Docker runc、单沙箱各试跑一次。

```bash
for case in httpexpect sucrase; do python3 -B "$runner/run.py" trial "$case" "$experiment"; done
```

核对每个试跑目录的 commands.log、steps.jsonl、changes.diff、submitted.patch、before.txt 和 result.json。两架构共用[历史 ARM 参考](../../perf-results/native55/kp/reference/)的逐步退出码、管道状态和两种补丁摘要。镜像按本机锁独立核验，历史参考文件保持原样。x86 暂无独立校准记录，任何差异均须先排查。检查关键命令有实际构建、运行测试且无依赖缺失。跨机确认 Go、Node、npm 和 Yarn 版本一致。

复核通过后再逐项测量。每机包含 6 次试跑以及 6 次预热和 36 次正式回放。

```bash
for case in httpexpect sucrase; do python3 -B "$runner/run.py" measure "$case" "$experiment"; done
python3 -B "$runner/analyze.py" "$experiment" --go-ts
```

## 4. 对比两个平台

在同一提交下，将两个完整实验目录保存在 perf-results 下，使用不同实验名。复算只需 Python 及仓库文件。

```bash
python3 -B runners/java-single/analyze.py "$arm_experiment" --go-ts --compare "$x86_experiment"
```

首个实验目录的 results 下生成 go-ts-pair-summary.csv 和 go-ts-pair-comparison.csv。单机输出省略 -pair。汇总报告各环境 6 次正式回放的中位数和样本标准差。比较表按中位数计算容器相对裸机、沙箱相对裸机和容器、各环境 ARM 相对 x86 的耗时增幅。正数表示更慢，分母为零时留空。

command_s 为内部命令累计秒数，external_s 为首条发出到末条返回的时间。setup_s、postcheck_s 和 cleanup_s 分列实例准备、复核和清理，lifecycle_s 包含完整生命周期。各命令类别在单次回放内按步骤加总，未分类命令计入 other_s。各类别的中位数之和可能不同于总耗时中位数。
