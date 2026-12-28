# ARM64 裸机回放套件 · Java 单实例与 384 槽混合回放

此包可以用同一个回放器运行单实例和 55 项混合回放。两个模式都在宿主机内核运行，逐步启动相应镜像内的登录 Bash。单轮诊断固定标为无效，不能作为 1 倍场景的正式性能数据。此处的安装命令适用于 ARM64。

## 当前状态

- **384 槽没有合格成绩**：ARM 机型 A 和 x86 机型 B 都完整跑过，但都有少数轨迹的退出状态与参考不一致，整轮未通过严格校验。目前只能用于排查，不能据此比较两台机器或裸机与沙箱。
- **CPU 设置与新的单实例执行器不同**：本套件给每个槽绑定 2 个逻辑 CPU，384 槽时每个逻辑 CPU 由两个槽共用。[单实例执行器](../single/README.md) 不绑核，用 cgroup 限制每实例 2 CPU。两者的耗时不能直接比较。
- **输入需另外准备**：仓库不含 55 条轨迹（`suite/traces/`）和 Java 依赖缓存。镜像清单已附带，读取镜像需要相应仓库的权限。`prepare_host.sh` 只支持 ARM64，x86 机型 B 运行时用过的改动没有收录。

## 主机和输入

在专用 Linux ARM64 主机上，用 root 进入全新工作目录。路径只使用字母、数字、斜线、点、下划线和短横线。请先确认原始命令与镜像可信。只在准备阶段从外部拉取依赖。镜像文件系统解包后，业务进程以普通用户直接在宿主内核运行，使用 chroot、OverlayFS、独立的挂载、进程、网络、IPC 和主机名空间。各自仅有回环网络。每槽绑定两个不同物理核上的逻辑 CPU，内存上限 4 GiB，进程数上限 1,024。Docker 只用于镜像准备。

- 已验证的环境为 384 个逻辑 CPU、每核两个线程、大小相同的三级缓存域、约 1.5 TiB 物理内存，使用 cgroup v1 的 memory、cpuset 和 pids 控制器。需要内核支持 OverlayFS 和独立命名空间。需预留足够空间解包全部镜像，运行时另留 135 GiB 以上空闲空间。
- 使用系统 Python 3.11（含 tarfile 数据过滤支持）、Bash、Docker、Git、curl、GNU tar、lz4、zstd、gpgv、binutils、iproute2 和 util-linux。组号 50700 和用户号 52000 至 53383 需空闲。依赖宿主机现有的 CubeSandbox 只读检查接口（本机 3000 端口的 /sandboxes）。接口不可读或有其他沙箱时编排器停止。
- suite/traces.sha256 固定轨迹和槽位。archive/arm64/catalog.locked.json 固定平台镜像摘要。两个 Java 离线镜像按摘要从 Docker Hub 拉取，其余来自华为云 SWR 或本地相同摘要的缓存。五项 Java 依赖需另放入 archive/arm64/maven-inputs-arm64.tar.zst，或设置 LOCAL_MAVEN_REGISTRY 指向持有 preload_java.py 所列镜像层的本地仓库。仅有依赖清单时，无法从空仓库恢复这些缓存。
- 离线设置包含 Maven settings.xml、Go 本地工具链、Node 进程池按亲和性限制和 Yarn 离线缓存。Sucrase 使用 Node 20.20.2 与 Yarn 1.22.22，Svelte 使用 Yarn 1.22.19。源镜像不变。Java 使用毕昇 JDK 11、17 或 21。详见 suite/seed.py 和 suite/preload_yarn.py。

## 准备和检查

从仓库根目录进入 `runners/density-native/` 后运行。准备阶段下载失败可在同一输入锁和未开始测量的目录中重试。发现不完整文件时先检查具体报错。校准命令遇到异常会返回非零，保留日志供复核。请勿把失败项从清单中删除。

```bash
sha256sum -c SHA256SUMS
(cd suite && sha256sum --quiet -c traces.sha256)
python3 -B suite/plan.py
bash suite/prepare_host.sh
python3 -B suite/calibrate.py --jobs 8 --output calibration
```

检查 results/calibration 下每项的 tools.txt、audit.log、changes.diff、submitted.patch 和 result.json。核实后生成本机参考并运行单项。review.py 按参数顺序选取已有结果，重做单项后可将新目录名放在 calibration 前。原始 55 项均应有结果。

```bash
python3 -B suite/review.py calibration
python3 -B suite/fleet.py results/gate1 --slots 1 --delay-scale 0
python3 -B suite/summarize.py results/gate1
```

用同一实例分别测试等待开关。倍率 1 在执行每条命令前睡眠原轨迹记录的秒数，不请求真实模型。倍率 0 只去掉模拟等待，命令内部等待和超时仍然保留。

```bash
for scale in 0 1; do
  python3 -B suite/fleet.py "results/delay$scale" --slots 1 --case vaskoz__dailycodingproblem-go-763 --delay-scale "$scale" || break
  python3 -B suite/summarize.py "results/delay$scale"
done
```

下列诊断保留所有异常且预期返回非零。确认 summary.json 存在、fatal 为空、轨迹完整、无干扰后，再单独执行下一档。将 55 依次换成 192 和 384，并使用独立的输出目录。创建工作根目录下的 STOP 文件可请求停止。

```bash
python3 -B suite/fleet.py results/gate55 --slots 55 --delay-scale 0 --diagnostic
python3 -B suite/summarize.py results/gate55
```

## 对齐 JDBC 和 OpenRefine 的单实例测量

已按上文准备好镜像、参考和轨迹后，从工作根目录运行以下命令。第一个参数是新的结果目录名，第二个是模拟等待倍率，默认值为 1。

```bash
bash suite/single_java.sh keep1 1
```

每次只运行一条轨迹，先预热 JDBC #1838 和 OpenRefine #6161 各 1 次，再按相同顺序交替测量各 5 次。每条轨迹都创建全新的 OverlayFS 写入层，使用独立 tmpfs、4 GiB 内存限制、1,024 个进程上限、回环网络及镜像内的离线配置。准备文件系统、收集补丁和销毁工作区的时间不计入命令时间。每次调用均包含镜像中 `/bin/bash -l -c` 的启动耗时。单实例和 384 槽都使用相同的 worker.py、job.py、isolate.sh 和原始命令，不使用宿主机的登录配置。

| 轨迹 | 步数 | 每条模拟等待 | 384 槽首个对应位置 | 本机验证时的逻辑 CPU | Java 运行环境 |
|---|---:|---:|---:|---|---|
| JDBC #1838 | 56 | 671.06 秒 | 49 | 8、10 | 毕昇 JDK 17，Maven 由镜像内的 mavenrc 指向毕昇 JDK 21 |
| OpenRefine #6161 | 49 | 490.59 秒 | 4 | 48、50 | 毕昇 JDK 21 |

单槽从冻结的 384 槽表中取项目第一次出现时的 CPU 对和用户号。单槽目录仍编号为 1，原槽号见 plan.json 的 source_slot。实际 CPU 编号由主机拓扑决定。384 槽下同一逻辑 CPU 会被两个槽共享，单实例不会模拟这部分竞争。

倍率 1 下，仅等待就需要 6,969.90 秒。整个测量预计约 2 小时。若需要独立的无等待对照，可另用新目录和倍率 0。两种倍率分组统计。使用新目录可避免覆盖历史数据，根目录的 STOP 文件可用于中止正在进行的系列。

每次回放的数据位于 `results/keep1/<轨迹名>-r0` 至 `-r5`。r0 只用于预热，r1 至 r5 用于统计。每条的 summary.json 必须满足 valid 为真、matched 为 1 且 failed 为 0。正式样本另要求 include_in_stats 为真。脚本核对每步等待、退出码、管道状态、Maven 成功、补丁、轨迹完整性、内存和进程上限。输入锁在每次运行前及全部结束后复核。单项存在非预期差异即停止。

用 runs.csv 的 command_s 汇总命令总耗时，用 wall_s 汇总含模拟等待的回放时间。逐项报告正式样本的中位数和样本标准差。JDBC 第 34 步是 Maven，第 35、38、39、40、44 步为直接 Java 调用，其余 50 步单列。OpenRefine 第 41、42 步为 Maven，第 43、44 步为直接 Java 调用，其余 45 步单列。按每条轨迹先加总再取各类中位数，各类中位数之和可能与总耗时中位数不同。

## 验收约束

校准比较逐步 shell 退出码、管道各段退出码、源码差异、提交补丁、镜像和原始轨迹摘要。原始编辑轨迹包含失败尝试。NATS #5783 第 89 步在 60 秒处由原命令中止，管道末段返回 0，仍须单列为超时。Hipparchus #266 第 52 步在校准中有一项用例失败。单命令外层限时 300 秒。回放完整不等于所有测试通过。

正式 1 倍配置为 384 槽、每槽串行回放两条相同轨迹，共 768 条、63,540 步。正式入口需通过参考检查，参数为 `--slots 384 --rounds 2 --delay-scale 0` 或将等待倍率改成 1。当前只运行一次完整试跑，使用 warmup 阶段标记保留试跑属性。NATS 的已知限时和 goFeed 的已知断管单列，其他未解决的错误会阻止测量。结果由 summary.json、runs.csv、steps.csv 和 host.csv 组成。仅将同一等待倍率、输入一致且通过验证的轮次用于比较。

多槽回放在第一条轨迹前统一等待。所有工作进程初始化后按同一单调时钟时间起跑，第二条轨迹在各槽完成第一条后独立开始。summary.json 保存初始化和清理在内的总耗时、首条轨迹开始时间差及是否有全部槽位重叠的时刻。按有效回放时间比较时使用 runs.csv 的 start 与 end。未达到目标并发的轮次不计入正式结果。

执行 `python3 -B suite/check_trial.py results/gate55` 可以在保留原始记录的同时生成 review.csv。仅为已核实的只读查询记录 head 提前关闭管道产生的差异，要求输出长度一致且非零，末段退出 0，上游退出码只在 0 与 141 之间变化。goFeed 第 57 步按下述规则单列，其余构建和测试逐段匹配。复核存在其他异常时返回非零。

## 识别已知限时与断管

NATS #5783 仍须完成全部 107 步。第 89 步保留原命令和 60 秒限制。只有管道为 `[124, 0]`、shell 退出 0、实测时长达到 59.9 秒且小于回放器的 300 秒上限、其余检查正常时，才标为 `known_timeout`。任务计入总数与耗时，单项有效标记为否，不算通过。回放结果与校准一致记为 `matched`，其含义是轨迹行为匹配，不能据此声称所有应用测试成功。其他异常记为 `unexpected`，不得用于正式比较。

goFeed #259 第 57 步保留原始命令。只有 72 步齐全、原管道从校准的 `[1, 0]` 变成 `[141, 0]`、shell 退出 0 且其他检查正常时，才标为 `known_sigpipe`。该步骤中 head 读够 100 行后关闭管道，上游 go test 可能因 SIGPIPE 中止。该类任务计入总数和耗时，不计为通过。其他管道变化、补丁差异、额外超时和资源错误仍会拦截。

summary.json 中 completed 是产出记录的任务数，failed 包含两类已知非通过项和其他异常。整轮 valid 与各条状态分别统计。复核历史数据时保留原始 JSON 和退出码，另用当前规则生成的 review.csv 统计状态。

## 写入层

默认 `--upper disk` 在工作盘创建各槽独立写入目录。若共享文件系统的重命名锁造成等待，使用 `--upper tmpfs` 为每槽挂载独立的内存文件系统。两种配置保持相同 CPU 绑定，内存写入层与应用共同受单槽 4 GiB 约束，结果落入外部工作盘。预检时对每种配置分别使用新目录并保存主机内存、单槽峰值和 memory_failcnt。不同写入层的结果分开统计，两台机器正式比较时应使用相同设置。

在诊断目录的 plan.json 生成后，可在另一终端运行 `bash suite/sample_waits.sh results/gate384 > results/gate384/blocked.csv`，约每 10 秒采集一次专用用户的 D 状态进程和等待位置。采样在 summary.json 写出时结束。采样数据是瞬时计数，不能直接换算为累计等待秒数。

## 单次完整试跑

先用单轮 384 槽诊断验证资源。诊断命令预期返回非零，检查结果文件和异常后继续。每次用新目录。

```bash
python3 -B suite/fleet.py results/memory384 --slots 384 --delay-scale 0 --upper tmpfs --diagnostic
python3 -B suite/summarize.py results/memory384
python3 -B suite/check_trial.py results/memory384
```

在完整性和资源检查通过后，运行一次 384 槽双轮回放。参数依次为结果目录名、诊断目录名、等待倍率。倍率 1 保留模拟等待，倍率 0 取消模拟等待。

```bash
bash suite/series.sh preserve_wait memory384 1
```

诊断要求 384 条轨迹实际重叠、31,770 步齐全、无宿主干扰、无外层超时、无资源上限触发且无未解决的异常。完整试跑应为 768 条和 63,540 步。脚本只运行一次，不会自动追加重复测量。输出中的 warmup 和 include_in_stats=false 表示单次试跑不进入正式多轮性能汇总。

## 文件系统对照脚本（未实测）

`suite/fs_probe.sh` 仅供后续单独开展对照，默认流程不调用。第一个参数仅接受 ext4 或 xfs，第二个参数为新结果目录名。脚本要求独占运行锁、空闲主机和工作盘至少 200 GiB 可用空间，仅格式化新创建的 160 GiB 普通文件，不接受块设备路径。两组都通过 loop 在私有挂载命名空间中使用同一个数据盘，写入层是所有槽位共享的文件系统，仍按槽位分别创建目录。只读镜像层保持不变。该设计可对照不同上层文件系统，结果仍受到下层文件系统和 loop 的影响，不能当作独立物理盘测试。脚本只经过静态检查。
