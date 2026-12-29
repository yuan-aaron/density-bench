# Go 与 TypeScript 单实例回放

执行器位于 `runners/single/`。以下以四个项目为例，按[统一清单](README.md)选择其中任意项目，使用与 [Java](java.md) 相同的 384 逻辑 CPU 主机检查、2 CPU 配额、不绑核、4 GiB、tmpfs、静态计时器、关闭模拟等待和三环境轮换。只在独占的受信任 Linux 测试机上以 root 执行回放。准备与分析可以离线完成。当前只做过离线验证。

默认选择下表四项。[历史 ARM 裸机记录](../../perf-results/native55/kp/reference/)使用绑核方式，表中 command_s 只用于选型。当前执行器需在目标平台重新校准。

| 配置键 | 项目 | 步数 | 历史秒数 | 必须成功且有输出的步骤 |
|---|---|---:|---:|---|
| datree | Datree #401 | 57 | 11.04 | 41、42、43、56、57 |
| konstraint | Konstraint #275 | 99 | 25.14 | 58、59、87、88、99 |
| urql | urql #410 | 49 | 40.66 | 26、27 |
| vuex-smart-module | Vuex Smart Module #243 | 77 | 64.11 | 13、15、29、31、66、71 |

选择标准为独立构建和测试各有成功记录，并优先选择总时长较短的轨迹。表中秒数包含整条轨迹，不能当作编译时间。历史记录中没有同时符合条件且耗时在 10～30 秒的 TS 项目。

- Datree 第 35 步和 Konstraint 第 43、70、85 步执行独立的 `go build`。构建成功时可无输出，逐段退出码须与参考一致。第 57、99 步分别检查各自的最终测试。
- urql 第 26 步构建成功，第 27 步订阅交换模块的定向测试成功。第 24 步构建和第 28、33、34、47 步测试的历史管道为 `[1, 0]`。全量测试未通过，不能用末段命令的成功状态代替测试结果。
- Vuex Smart Module 第 13、29 步执行 `npm run build`，第 15、31、66、71 步执行 `npm run test:unit`。第 14 步 `npm test` 和部分独立 Jest 调试步骤在参考中返回非零，带 `|| true` 的命令不作为测试成功的证据。

四项未校准耗时下限，关键步骤的 min_seconds 暂设为 0。逐步比对管道退出码和补丁。

以下项目仍可在 cases.json 中选择。

| 项目 | 有效步数 | 关键命令及耗时下限 |
|---|---:|---|
| happy-dom #824 | 46 | 第 26 步编译及第 32、45 步测试。第 8 步管道曾出现退出码差异 |
| httpexpect #230 | 97 | 第 82、90、97 步 go test 各 1 秒 |
| Sucrase #800 | 132 | 第 90 步 npm run build 和 120 步 npm test 各 5 秒，第 123 步 Mocha 0.2 秒 |
| Kong #169 | 101 | 第 85、92、101 步 go test |
| ts-to-zod #240 | 100 | 第 72、73、74、89、96 步 npm test |

Kong 和 ts-to-zod 尚无单实例耗时下限，关键命令须有非空输出，逐段退出码和补丁均须匹配参考。Kong 第 84 步的 go test 经 head 截断，历史管道为 `[141, 0]`，单独复核，不能计作完整通过。第 81、91 步同时构建和运行，归为 go_build_run。

每个项目仅代表该轨迹。高并发时的争用、模型等待、吞吐和尾延迟需另测。

## 1. 准备四份轨迹

按[实验流程](../../docs/workflow.md)在 ARM 和 x86 上分别建立实验卡、记录同一完整提交并完成机器预检。继承 [Java 上机条件](java.md#开跑前)。以下命令从仓库根目录执行。将 `REPLAYS` 指向密度指南的 `verified-384/replays`，`SINGLE_INPUTS` 指向仓库外新的私有输入目录。不要把原始轨迹、模板 ID、镜像锁或日志提交到 Git。

```bash
set -euo pipefail
: "${REPLAYS:?指定轨迹目录}" "${SINGLE_INPUTS:?指定新的绝对路径}"
export SINGLE_INPUTS
arch=$(uname -m)
runner=runners/single
mkdir -m 700 "$SINGLE_INPUTS"
python3 -B -c 'import json; c=json.load(open("configs/single/cases.json")); c["cases"]={k:c["cases"][k] for k in ("datree","konstraint","urql","vuex-smart-module")}; print(json.dumps(c,indent=2))' > "$SINGLE_INPUTS/cases.json"
cp "$REPLAYS"/{datreeio__datree-401,plexsystems__konstraint-275,formidablelabs__urql-410,ktsn__vuex-smart-module-243}.replay.json "$SINGLE_INPUTS/"
python3 -B "$runner/prepare_inputs.py" "$SINGLE_INPUTS" --arch "$arch" --verify-only
```

未填镜像时仅校验原件及去掉末尾 submit 的转换轨迹。使用 [配置](../../configs/single/workloads.json) 中的步骤号和摘要。

## 2. 锁定镜像和模板

从指南的 `manifest-54.csv` 按实例名和平台查找源镜像。准备阶段在可联网环境补齐依赖，打包为各架构可供 Docker 和模板共同使用的离线镜像。不得只修改裸机解包目录。使用可信镜像，清除凭据和无关缓存，默认要求工作树干净。原 ARM 和 x86 Vuex 密度镜像自带 yarn.lock 改动和 package-lock.json，使用该镜像时保留原文件。执行器按镜像摘要核验登记的工作区和 Git 状态。测量时禁用测试命令外网访问，保留回环及沙箱控制通道。

- 仅在轨迹直接调用 python3 时要求镜像提供 Python 3。四个镜像都需要 Bash、Git、GNU coreutils、util-linux、可用的 /root 和 /tmp。默认四项的工作目录分别为 /datree、/konstraint、/urql 和 /vuex-smart-module，保留 .git，/testbed 可缺省或为指向对应目录的软链接。项目和 /root 会分别复制到 2 GiB tmpfs，计入实例内存，请给编译和测试留足空间。
- Go 需预装匹配 go.mod 的工具链和完整模块缓存。执行器优先选用已缓存的 toolchain 指令对应版本，禁用工具链和模块下载，使用 GOMAXPROCS=2 和 GOFLAGS=-p=2。首步按原命令清空构建缓存。
- urql 和 Vuex Smart Module 需要 Node、npm、npx、项目本地的 tsc 和完整 node_modules。核对 urql 根目录的 build、test 脚本和 Vuex Smart Module 的 build、test:unit 脚本及本地 Jest。
- Sucrase 需要 Node、npm、Yarn、项目 node_modules、/opt/yarn-mirror 和 /root/.cache/yarn/v6。参考[现有离线准备逻辑](../density-native/suite/preload_yarn.py)打包 Node、Yarn 离线包装脚本、镜像源和缓存。该脚本依赖其他项目，不能在仅含默认项目的工作区直接运行。原始 SWR 标签不保证具备这些依赖。执行器通过 NODE_OPTIONS 限制 Node 的 os.cpus 和 os.availableParallelism，空实例阶段核实为 2。
- 按平台核实镜像仓库摘要、源码提交、可执行工具及依赖版本。使用 docker image inspect 确认本机能按完整 RepoDigest 读取镜像。用同一用户态制作带 envd 的 READY 模板，每个项目各一个。按 Java 步骤核实机器和模板归属。

- ts-to-zod 需要 Node、npm、npx、项目本地的 ts-node、tsc 和 npm test 所需依赖。无需 Sucrase 专用的 Yarn 缓存。

在每台机器的 `$SINGLE_INPUTS/cases.json` 中填写 template。按[统一入口](README.md#准备测试机)采集本机 Docker 摘要、准备输入、解包和编译计时器。

## 3. 分阶段运行

使用同一 Bash 会话，检查 SDK 0.7.3 和 Python 3.11。任一命令失败时停止，保留证据。先执行空实例检查，核对三种环境的源码、工具和依赖摘要、资源配额及计时探针。

```bash
python3 -B "$runner/run.py" check "$experiment"
```

空实例均通过后，按[校准和审核步骤](README.md#分阶段运行)执行 `calibrate.py run`，审核候选后执行 `calibrate.py approve`。每个项目在裸机、Docker runc、单沙箱各试跑一次。

```bash
python3 -B "$runner/run.py" trial "$experiment"
```

核对每个试跑目录的 commands.log、steps.jsonl、changes.diff、submitted.patch、before.txt 和 result.json。首次校准对照[历史 ARM 工作量参考](../../perf-results/native55/kp/reference/)，试跑和测量对照本机审核过的裸机结果。检查关键命令有实际构建、运行测试且无依赖缺失。跨机分析时请对照各自的工具版本，记录可能影响结果的差异。

复核通过后再逐项测量。默认四项每机包含 4 次裸机校准、12 次试跑、12 次预热和 36 次正式回放（预热 1 次、正式 3 轮）。

```bash
python3 -B "$runner/run.py" measure "$experiment"
python3 -B "$runner/analyze.py" "$experiment"
```

## 4. 对比两个平台

在同一提交下，将两个完整实验目录保存在 perf-results 下，使用不同实验名。复算只需 Python 及仓库文件。

```bash
python3 -B runners/single/analyze.py "$arm_experiment" --compare "$x86_experiment"
```

首个实验目录的 results 下生成 pair-summary.csv 和 pair-comparison.csv。单机输出省略 pair-。汇总报告各环境按 rounds 指定次数的正式回放的中位数和样本标准差。比较表按中位数计算容器相对裸机、沙箱相对裸机和容器、各环境 ARM 相对 x86 的耗时增幅。正数表示更慢，分母为零时留空。

command_s 为内部命令累计秒数，external_s 为首条发出到末条返回的时间。setup_s、postcheck_s 和 cleanup_s 分列实例准备、复核和清理，lifecycle_s 包含完整生命周期。各命令类别在单次回放内按步骤加总，未分类命令计入 other_s。各类别的中位数之和可能不同于总耗时中位数。
