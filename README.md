# density-bench · 编码轨迹离线回放

把编码智能体执行过的命令按原顺序重放，检查各环境是否完成了相同工作，再比较命令耗时。本仓库统一维护测试代码、配置、验收和复现指南。新实验使用 Git 管理的执行器。已发布数据集保留当时的源码、记录和复算方法。

[实验流程](docs/workflow.md) · [PR 规范](docs/pull_requests.md) · [PR 模板](docs/pull_request_template.md)

## 选择入口

[单实例统一入口](runners/single/README.md)按输入目录的 `cases.json` 依次运行所选项目，可混排不同语言。

| 任务 | 从哪里开始 | 适用范围 |
| --- | --- | --- |
| 在电脑上复核已发布的数字 | [数据集复算说明](datasets/arm-a-java-quota-20261225/HOWTO.md) | Python 3 即可，无需测试机 |
| 在测试机上做新实验 | [工作流程与实验卡](docs/workflow.md) | 先固定提交和输入，再确认目标机及独占时段 |
| 对比裸机、普通容器和单沙箱 | [Java 单实例](runners/single/java.md) | JDBC 和 OpenRefine，不绑核，每实例限 2 CPU、4 GiB |
| 对比 Go、TS 双平台单实例 | [Go 与 TS 单实例](runners/single/go-ts.md) | httpexpect、Kong、Sucrase 和 ts-to-zod，沿用 Java 三环境配额，已离线验证 |
| 排查裸机并发回放 | [裸机执行器](runners/density-native/README.md) | 55 项轨迹，最多 384 槽，绑核，准备脚本仅支持 ARM64 |
| 排查沙箱并发回放 | [沙箱工具](runners/density-sandbox/README.md) | 模板、配置和验收，回放依赖外部 agent-benchmark |

**当前不能直接比较两种 384 实例回放。** 裸机整轮尚未通过严格验收。沙箱历史运行有超时，缺少管道逐段退出码和补丁核验。两者的资源限制和计时边界也不同。

## 先复算一份完整的数据

在仓库根目录执行以下命令。macOS 可用 `shasum -a 256 -c SHA256SUMS` 代替第一条校验命令。

```sh
cd datasets/arm-a-java-quota-20261225
sha256sum -c SHA256SUMS
python3 -B analyze.py
```

预期核对 42 次回放、2,205 个步骤，其中 36 次正式回放。脚本重建统计表，未修改的输入应得到与仓库一致的结果。测试时没有记录睿频、硬件预取器和 RCU 设置。详见[同机结果及适用范围](datasets/arm-a-java-quota-20261225/RESULTS.md)。

## 代码和数据如何分工

- [runners/](runners/) 按场景维护执行器。[Java 配置](configs/single/java.json)和 [Go、TS 配置](configs/single/go-ts.json)由单实例执行器和[工作量检查器](experiment-checks/check_replay.py)共同读取。两种裸机回放共用[逐步校验代码](runners/density-native/suite/validate.py)。
- [experiment-checks/](experiment-checks/) 提供目标机预检、每批环境快照和工作量核验。[历史参考](perf-results/native55/kp/reference/)保留在原路径。
- 新实验的卡片、环境快照和原始记录只存本地。[datasets/](datasets/) 只收经审核、可公开复算的数据。请勿在冻结数据集里开发执行器。
- [Java 输入与复跑步骤](runners/single/java.md#输入对应关系)在本仓库维护。镜像按架构和摘要选择，另需校准轨迹、依赖包及测试平台。
- [agent-benchmark](https://atomgit.com/boostkit/agent-benchmark) 是独立维护的上游测试套件。沙箱并发场景按[指定提交](runners/density-sandbox/README.md#准备依赖)安装驱动。此处维护模板适配、场景配置与结果检查，不复制上游源码。
- [图表报告和演示文稿](https://github.com/North-C/materials/tree/main/ai_sandbox/cubesandbox/perf/reports/java-replay-offline-arm-a-x86-b-20261224)与[沙箱密度历史记录](https://github.com/North-C/materials/tree/main/ai_sandbox/cubesandbox/benchmark/swe-replay-density/results)在 materials 维护。
