# 续扫并发保护与占用检查优化

日期：2026-10-23。承接[断点快照优化](15-checkpoint-snapshot-optimization.md)，本轮只调整 `src/recovery_core/service.py` 的任务锁范围，不新增依赖。证据保存在 `artifacts/optimization-20261023-resume/`。

## 问题与修复

原来的 `resume_scan()` 先读取断点并计算整个源镜像的 SHA-256，再进入持锁扫描。因此，即使任务已被占用，第二次续扫仍先读取整个镜像；更严重的是，读取断点与获取锁之间存在旧状态覆盖新进度的窗口。

使用 Event 固定线程时序，在 34 KiB 合成镜像上复现：A 读取旧断点后暂停，B 续扫并取消，将游标从 2,560 推进到 4,608、候选从 1 增至 2；A 随后取得锁并基于旧断点继续，再次取消时将进度回退到 2,560 / 1 个候选。源摘要保持不变。过程和数据保存在 `reproduce_stale_resume.py` 与 `stale-resume.json`，该复现脚本针对修复前行为；修复后的行为由正式回归测试验证。

最终核对发现，初次复现记录的工作区字节摘要无法与 Git 基线对应，未据此推断换行格式。另从上述固定 Git 版本加载 service、保存源码字节并复跑同一 Event 时序，结果再次出现相同回退。完整证据位于 `baseline-reproduction/`，其中 `service-baseline.py` 与复现记录的摘要均为 `261f02072f797f01ed975c295547f7491a9797b6b0cfe1de6d0730f6fbf11a06`，与性能对照基线严格一致。初次记录保留作历史证据。

现在由 `scan()`、`resume_scan()` 持锁调用 `_continue_scan_locked()`。续扫从读取断点之前开始持锁，直到阶段执行、最终结果发布及断点保存结束。占用时立即返回原有错误；校验失败或取消均释放锁。预检错误仍保留原断点，正常续扫仍完整校验源镜像。未改变阶段格式、JSON 持久化、候选输出、已有结果保护或公开 API。

## 可复现对照

新增 `tools/benchmark_resume_lock.py`，从 Git 基线 `69f4718342c8b001ebea4057012180fa83f975ac` 加载旧 service 模块，两侧共用当前 journal 和其他依赖。合成 NTFS 启动区、创建暂停断点后，持有真实任务锁，再测量两侧的续扫拒绝。每组交替顺序执行 5 次，报告中位数和全部原始样本；另用不计时的审计记录断点读取及源哈希调用。

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_resume_lock.py --output artifacts/optimization-20261023-resume/benchmark-new.json --sizes-mib 16 128 --repeats 5 --baseline 69f4718342c8b001ebea4057012180fa83f975ac
```

输出父目录须存在，文件名须为新名称。本机 Windows 11、Python 3.13.2，最终数据见 `benchmark-verified.json`；此前 `benchmark-final.json` 保留为初次测量，后续仅将工具中的文件描述从 sparse 修正为 zero-filled，未修改业务源码：

| 合成镜像大小 | 优化前中位耗时 | 优化后中位耗时 | 拒绝前源哈希读取量 |
| ---: | ---: | ---: | ---: |
| 16 MiB | 12.826 ms | 0.266 ms | 16 MiB → 0 |
| 128 MiB | 94.320 ms | 0.276 ms | 128 MiB → 0 |

两组审计均显示：基线读取断点一次、完整源哈希一次；当前实现两项均为零。拒绝文案一致，没有进入扫描后端，源镜像与断点字节均未改变，没有生成最终结果或遗留临时断点。

这是已占用任务的拒绝延迟，采用合成文件和预热的文件系统缓存，不能解释为正常扫描速度、真实磁盘吞吐量或固定比例的加速。正常续扫的完整源校验未减少。service 当前 SHA-256 为 `3571da0d8f210c3533f16d85c87f80cdf9c45750a050c827e829e528c2d4461d`；共享 journal 为 `97d456e6261483cd31e14efe72b709a2a7ef9a7d4354c2fb15486d9e051b5d74`。性能基线来自指定 Git 对象，其摘要独立记录在基准报告中；问题复现时的工作区摘要保留在复现报告中。

## 回归与原生验收

新增 `tests/test_scan_locking.py` 的 6 个方法，覆盖占用时不读断点和源文件、从读取到最终发布持续持锁、正常扫描持续持锁、预检错误和取消释放锁且保留断点，以及 Event 控制的并发续扫。并发测试在 A 已读取断点时发起 B，断言 B 被拒绝，随后 A 取消并保留新进度，最终续扫不丢候选且不重复元数据。线程等待有超时和清理，不依赖 sleep。

- Windows 完整套件运行 417 个方法：415 通过、0 失败、0 错误、2 个符号链接权限跳过，含 3,873 个参数子用例。行覆盖率 90.93%、分支覆盖率 83.00%，88% / 78% 门槛通过。报告 `windows-final/tests.json` 保留 `incomplete` 及跳过原因。
- Linux 定向运行锁、续扫、原子发布、输入边界、取消、快照隔离共 42 项，全部通过；另运行 Windows 跳过的 2 项符号链接测试，均通过。本轮 417 个方法因此均至少在一个平台通过，但没有重新执行 Linux 全套。Linux 采用已有 `node:20` 容器、Python 3.11.2，仓库只读挂载，无宿主依赖安装。日志为 `linux-targeted.log`、`linux-symlinks.log`，各自退出码记录均为 0。
- 原生 Windows Qt 与真实 TSK 4.15.0 扩展验收通过：扫描取消续接、完成 metadata 复用、预览导出、文件采集及重开；两段合成 JPEG 与独立原件精确匹配 1/1（28,181 字节），原路径未知计 0，源摘要不变。报告为 `extended-native/extended-acceptance.json`，未使用物理设备。

Windows 完整回归可在新输出目录复现：

```powershell
.\.venv\Scripts\python.exe -B tools/run_automated_tests.py --output artifacts/optimization-20261023-resume/windows-new --min-lines 88 --min-branches 78
```

Linux 定向模块为 `test_scan_locking test_scan_resume test_scan_publication test_resume_boundaries test_cancellation test_journal_snapshots`，使用 `PYTHONPATH=/work/src:/work/tests` 运行标准库 `unittest -v`。符号链接补测分别为 `test_core.ServiceTests.test_destination_symlink_is_not_reused`、`test_verification.VerificationTests.test_file_and_directory_symlinks_are_rejected`。

`final-verified.json` 汇总并核对固定基线复现、当前业务源码摘要、逐项测试合并结果、原生验收及文档本地链接。最终 `git diff --check` 通过。

## 交付边界

本轮未提交或推送 Git，未重新打包；既有 rc2 便携包仍不含近期源码优化。专用物理介质测试继续按用户安排暂缓。上述结果不覆盖真实故障盘、TRIM、物理拔盘或掉电。
