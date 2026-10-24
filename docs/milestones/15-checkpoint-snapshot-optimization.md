# 扫描断点快照优化

日期：2026-10-23。承接[候选表与 JPEG 去重优化](14-candidate-memory-and-jpeg-optimization.md)，本轮仅改变 `src/recovery_core/journal.py` 的内存快照构建，未新增依赖。证据目录为 `artifacts/optimization-20261023-journal/`。

## 实现与持久化契约

短空闲区间较多时，PNG/JPEG 扫描每块保存一次累计候选。通用 `deepcopy` 会对候选的每个字符串、数字等重复执行复制分派。新增 `_snapshot` 对内建不可变 JSON 标量直接复用，对内建列表、字典递归复制；共享 memo 保留别名和循环，tuple 等其他类型委托标准库 `deepcopy`。扫描断点的数据域仍为现有 JSON 字段及内存阶段结果，没有增加自定义序列化格式。

四个快照入口统一使用该函数：保存部分进度、读取部分进度、缓存阶段结果及返回缓存结果。输入与缓存之间的深层隔离不变。仍先构造副本并更新内存，再调用 `atomic_json`，因此写盘失败后的异常处理可以重试保存最新进度。

`atomic_json`、检查点位置和频率均未改变：仍使用 UTF-8、紧凑 JSON、末尾换行、64 MiB 上限、临时文件写入、flush、fsync 和原子发布。取消传播、ContextVar 恢复、阶段结果 tuple 类型及旧断点格式保持兼容。最终结果的独占发布逻辑未改。

## 性能验证方法

新增 `tools/benchmark_journal.py`，使用当前真实 JPEG 解析器和合成 NTFS 镜像，每隔一个已分配簇放置一个可扫描的 512 字节空闲簇。两侧仅替换 journal 模块，共用当前已优化的 JPEG 实现，避免将上一轮去重收益混入本轮结果。Git 基线为 `69f4718342c8b001ebea4057012180fa83f975ac`，其 journal 与本轮修改前一致。

每组连续执行三次，交替前后顺序，报告中位数及全部原始样本。正式计时包含真实临时文件写入、fsync 和替换，不包含审计的读取和哈希。另运行独立审计，在每次发布后读取落盘文件，逐个比较长度和 SHA-256，并核对 fsync/replace 次数。最终比较候选及摘要，核对合成输入摘要未变。完成的 metadata 为合成候选，不包含元数据发现时间，也不是真实介质吞吐量。

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_journal.py --output artifacts/optimization-20261023-journal/benchmark-new.json --counts 400 1000 --metadata-counts 0 1000 --repeats 3 --baseline 69f4718342c8b001ebea4057012180fa83f975ac
```

每次使用新文件名，父目录须存在。最终源码的结果保存于 `benchmark-final.json`；`benchmark.json` 是将列表构建从生成器改为逐项 append 之前的测量，保留作为过程证据，不作为最终结果。列表改为 append 避免副本容器容量额外增加。

最终结果使用 Windows 11、Python 3.13.2，本机相同目录和文件系统：

| JPEG 候选 | 已完成 metadata 候选 | 优化前中位秒 | 优化后中位秒 | 耗时降低 |
| ---: | ---: | ---: | ---: | ---: |
| 400 | 0 | 2.3764 | 1.2677 | 46.7% |
| 400 | 1,000 | 2.9762 | 2.6627 | 10.5% |
| 1,000 | 0 | 7.2139 | 4.1784 | 42.1% |
| 1,000 | 1,000 | 12.6559 | 9.3389 | 26.2% |

四组候选和扫描摘要均一致，源镜像未改动，每个断点字节摘要及发布顺序完全一致。400 候选组均保存 401 次，1,000 候选组均保存 1,001 次，fsync 与 replace 次数逐项相同。四组累计写入分别为 45,867,767、291,592,146、285,356,395、898,748,174 字节，优化前后没有减少。

原始样本存在文件系统计时波动。例如最后一组基线为 11.72–15.14 秒，优化后为 8.87–12.61 秒；表格为本机三次中位数，不代表所有磁盘和输入的固定收益。完整 JSON 的写盘成本仍然显著。

最终 journal SHA-256 为 `97d456e6261483cd31e14efe72b709a2a7ef9a7d4354c2fb15486d9e051b5d74`，共享 JPEG SHA-256 为 `624fdf755427b2baccc1aaf06025c9bc753f1dd8ee2801086dbd609998e28091`。正式性能测试后不再改变业务源码。

## 回归范围

新增 `tests/test_journal_snapshots.py` 的 9 个测试方法：嵌套 partial 输入和返回副本隔离、阶段结果与缓存返回隔离、嵌套及无持久化阶段的上下文恢复、fsync/replace 失败后的旧磁盘快照与新内存快照、失败后恢复保存、跨 metadata/PNG/JPEG 汇总不污染缓存、循环与共享引用、tuple 和类型回退，以及复制失败保留旧状态和原异常。

已有取消续扫、目录队列、进度预算、源保护、64 MiB 上限、序列化/写入/发布失败、独占结果发布等用例继续纳入完整回归。

Windows 完整套件为 411 个测试方法，409 通过、0 失败、0 错误、2 跳过，含 3,870 个参数子用例。行覆盖率 90.92%、分支覆盖率 83.00%，88%/78% 门槛通过。两项跳过分别为 `test_destination_symlink_is_not_reused` 和 `test_file_and_directory_symlinks_are_rejected`，当前进程缺少 Windows 符号链接权限，报告保持 `status: incomplete`。证据为 `windows-final/tests.json`，可用以下命令在新目录复现：

```powershell
.\.venv\Scripts\python.exe -B tools/run_automated_tests.py --output artifacts/optimization-20261023-journal/windows-new --min-lines 88 --min-branches 78
```

Linux 完整套件同为 411 个方法，391 通过、0 失败、0 错误、20 项 Windows 专用测试跳过，含 3,856 个参数子用例。行覆盖率 88.32%、分支覆盖率 80.98%，85%/75% 门槛通过；Windows 跳过的两个符号链接用例在 Linux 实际通过。逐项合并两平台，411 个方法均至少在一个平台通过，各平台 `incomplete` 和跳过原因仍保留，未声称单平台无跳过。

Linux 使用已有 `node:20` 镜像 `sha256:33ed5ef90e835c40007b658b2d7cb1354b282bffcb53feceb305e9feff1d98e1`、Debian 12、Python 3.11.2；两平台均为 PySide6 6.8.3、coverage 7.16.1。沿用 `artifacts/optimization-20261023/run_linux_https.sh`：仓库只读挂载到 `/work`，本轮证据目录独立挂载到 `/evidence`，使用 `--rm --pull never`；依赖仅安装在隔离容器，Python wheel 使用本地缓存与哈希校验。安装下载耗时较长，但没有报错、重试修正或宿主依赖变更。输出为 `linux-final/`、`linux.log` 和 `linux-exit.json`，退出码 0。未运行远端 GitHub Actions。

真实 TSK 4.15.0 与原生 Qt 窗口的扩展验收通过：两段 JPEG 的独立原件 28,181 字节精确匹配 1/1，原路径未知计 0；取消续扫、完成 metadata 复用、预览导出、文件采集及采集镜像重开通过，源摘要未变。证据为 `extended-native/extended-acceptance.json`，使用既有 exFAT 冻结样本的新副本，没有访问物理设备。这不重计上一轮 NTFS/exFAT 原生流程的恢复率。

`final-summary.json` 核对正式基准与最终源码 SHA-256、两平台逐项结果、原生验收，以及本轮源码、测试、工具、文档的摘要；同时检查文档本地链接。`git diff --check` 通过，未改变此前保留的候选表和 JPEG 优化。

## 边界与交付

本轮降低快照构建的 CPU 开销，累计 JSON 序列化和写盘字节量没有减少。大量已完成元数据、慢盘及短区间频繁落盘仍可能主导耗时，不能将合成基准的比例直接当作实际恢复加速比。若进一步减少写入量或频率，需要单独设计兼容和耐久性方案。

本轮不重新打包、不提交或推送 Git，也未发布 GitHub Release。既有 rc2 便携包不包含这些源码优化。专用物理介质仍按用户要求暂缓，坏盘、TRIM、真实拔盘/掉电和 UAC 安全桌面未由软件镜像测试覆盖。
