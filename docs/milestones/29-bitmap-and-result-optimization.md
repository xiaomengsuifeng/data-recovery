# 空闲空间遍历与结果页响应优化

日期：2026-10-28。基线提交为 `f4b280ca518d7aa081dbbfe53d170cdb7aa4c43d`。本轮优化现有恢复流程的 CPU 开销和结果页操作，不扩展文件格式、恢复判定或数据来源范围；无新增依赖。

## 实现范围

- `carving.free_runs` 对混合分配字节使用 256 项只读空闲区间表，避免反复逐位解释。保留整块及单字节全空闲/全占用快路径；区间只在物理相邻且均空闲时合并。末字节不超过实际簇数，每至多 512 字节位图检查一次取消，截断位图仍拒绝。
- 扫描完成直接将已捕获的名称和类型条件交给 `load_report`，阻断设置两个控件时的中间信号，再统一筛选一次。正常手动输入的信号保持有效；验证或行缓存准备失败时保留原会话、条件和选择；直接打开或续接扫描记录仍默认显示全部。
- 全部候选可见时，“选择当前结果”直接批量选择源模型行，省去逐行 Qt 索引转换。部分可见时仍按代理逐行映射，已有隐藏选择保留，字节总量与选择通知语义不变。

## 性能验证方法

证据位于 `artifacts/optimization-20261028/`。环境为 Windows 11 build 26300、Python 3.13.2、PySide6/Qt 6.8.3。正式基准与回归串行运行，避免互相占用 CPU；比较使用同一进程中的新旧实现交替执行，并记录源码摘要。

位图基准使用 256 KiB 内存位图、4 KiB 簇、最后三个填充位，旧版逐位实现仅保留于基准工具。每种布局各运行五轮，表中为中位数。

| 位图布局 | 旧版 | 优化后 |
| --- | ---: | ---: |
| 混合分配 | 193.44 ms | 120.10 ms |
| 空闲/占用簇交替 | 263.32 ms | 208.46 ms |
| 全空闲 | 0.158 ms | 0.158 ms |
| 全占用 | 0.225 ms | 0.226 ms |
| 稀疏占用 | 9.48 ms | 9.64 ms |

混合位图遍历耗时减少约 **37.9%**，交替簇减少约 **20.8%**。全空闲、全占用基本持平；稀疏占用样本增加约 0.16 ms（1.7%）。这是空闲区间枚举的 CPU 成本，不是整盘扫描速度或恢复成功率。

正式修改前基线及修改后的同轮旧实现对照分别保存在 `core-audit/free-runs-before.json` 和 `core-audit/free-runs-after.json`；表格使用后者的交替对照中位数。预计算表固定约 48 KiB，不随卷大小增长。

桌面基准从上述 Git 提交导出可信旧版 `app.py`，在内存中加载旧版窗口类，与当前窗口类共用未变更的候选模型。测量实际扫描完成回调及选择操作，后台扫描被隔离，Qt 使用离屏平台。候选 ID 集、选择总字节数、最终筛选条件和可见数均需一致；筛选调用计数单独运行，避免计数干扰耗时。

| 10 万候选操作，三轮中位数 | 旧版 | 优化后 |
| --- | ---: | ---: |
| 完整扫描完成回调、载入与初始筛选 | 10.067 秒 | 9.935 秒 |
| 全部可见时选择 | 0.437 秒 | 0.130 秒 |
| 部分可见时选择 | 0.284 秒 | 0.279 秒 |

全可见选择耗时减少约 **70.2%**。完整回调仅改善约 **1.3%**，载入排序仍是主要开销，不能声称大列表载入已无停顿。每 1,000 个候选的筛选判定由 3,000 次降至 2,000 次。1,000 / 10,000 / 100,000 三档原始样本、源码摘要和单独计数在 `ui-audit/benchmark-result-updates.json`，旧源码来源在 `ui-audit/baseline-source.json`。

在项目根目录使用新的证据文件运行：

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_free_runs.py --output artifacts/free-runs-new.json --repeats 5
.\.venv\Scripts\python.exe -B tools/benchmark_result_updates.py --baseline-app artifacts/app-baseline.py --baseline-ref f4b280ca518d7aa081dbbfe53d170cdb7aa4c43d --output artifacts/results-new.json --counts 10000 100000 --repeat 3
.\.venv\Scripts\python.exe -B tools/run_automated_tests.py --output artifacts/optimization-tests-new --min-lines 88 --min-branches 78 --require-no-skips
```

`--baseline-app` 必须是自行从可信提交导出的旧源码；该工具会执行其中的 Python 代码。位图工具无需历史检出。所有输出拒绝覆盖已有证据。Windows 无跳过套件需要具备创建符号链接的权限。

## 回归范围与交付边界

新增 `test_free_runs.py` 使用独立逐簇参照，覆盖 65,536 种双字节组合、所有单字节尾位、跨 512 字节块、固定种子混合布局、空卷、额外字节、截断、预先及途中取消；双字节枚举不重复算作独立测试方法。`test_desktop_result_updates.py` 覆盖一次筛选、信号恢复、默认打开、捕获首页条件、加载失败保留状态、全可见/部分可见/无匹配及空结果的选择行为。

- 管理员严格源码套件 **827/827 通过**，含 **4,973 个参数子用例**，零失败、错误、跳过。行覆盖 **93.04%**，分支覆盖 **86.29%**，分别超过 88% / 78% 门槛；没有排除源文件。证据为 `source-tests/tests.json`、`source-tests/coverage.json` 和 `source-tests/tests.log`。
- `native-fat32/validation.json`：实际 Windows Qt、真实 TSK 和 FAT32 辅助进程完成扫描、预览、选择、保存和重开；8 个元数据候选中，6 个正例逐字节匹配独立原件，2 个负例保持不匹配。窗口截图已检查，源镜像和原件摘要未变。
- `native-content/fat32-carving-acceptance.json`：PNG/JPEG/DOCX/XLSX 四种格式的扫描、取消续扫、原生窗口预览导出及重开通过，4/4 内容匹配独立原件，负例被排除。内容扫描原名和目录仍未知，原路径匹配为 0。源镜像、原件和执行源码摘要未变。

两项原生验收使用本轮源码和已有 TSK 二进制，记录 `installed_runtime: false`；这是源码集成验收，不是重新打包后的验证。所有样本均为合成镜像，本轮未操作物理设备。`final-summary.json` 汇总并核对基准、严格测试、原生报告和最终源文件摘要。

本轮为源码优化；此前 `ShiHui-0.3.0rc2-software-closure-20261028-windows-x64.zip` 保持冻结，不包含本轮改动。未重新打包、提交或推送 Git。真实故障介质、物理拔盘及其他硬件验收边界继续见 [软件收尾记录](28-software-closure.md)。
