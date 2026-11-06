# 代码审查与扫描优化

日期：2026-11-06。基线提交：`5a0eafeb983a479c659ef841b9d7aa6a5cb35ef0`。

## 范围与改动

基线工作区干净。对全部 175 个受版本管理的代码与配置文件建立清单、行数和摘要，其中 166 个 Python 文件通过 AST 语法扫描；合计 36,539 行。清单覆盖核心、桌面、测试、工具、原生辅助程序及构建配置，人工重点检查恢复扫描、目录遍历、采集续接、输出保护和桌面数据流。这是全仓静态扫描与重点路径审查，不等于逐行证明所有场景无缺陷。

1. `ntfs_log.py` 将历史路径所用的目录证据索引改为每次扫描按需构建一次，供多个候选复用。保留当前与历史目录的全部证据，以及序列号、歧义、循环和 64 层限制；索引构建期间支持取消，未知父目录查询不再写入索引。
2. `carving.py` 增加局部空闲位图遍历，`jpeg.py` 的碎片重组使用它直接定位需要的位图字节。保持邻近尾部起点 ±4 MiB、物理顺序起点 32 MiB、重组 8 MiB 及其他预算；窗口包含尾部可能继续读取的后缀。全卷内容扫描范围不变，截断位图仍拒绝。
3. `ntfs_log.copy_ranges` 检查输出写入长度。此前注入只写入 1/25 字节的输出流时，函数仍返回完整源内容的摘要；现在立即报错，不继续下一个片段。上层原有长度核对继续保留，磁盘写入异常与取消正常传播。

没有新增依赖，没有改变文件系统支持范围、恢复判定或源数据只读策略。采集持久化频率和 PNG 搜索限制诊断未作修改。

## 回归与覆盖

新增 21 项测试全部通过，覆盖独立逐簇/逐层参照、随机固定种子数据、正常/空值/非法范围/边界、路径歧义和取消，以及短写、无进展和输出异常。JPEG 采用同一合成镜像对比全卷与局部枚举，核对候选、内容 SHA-256、进度快照和读取预算。

全套命令：

```powershell
.\.venv\Scripts\python.exe -B tools/run_automated_tests.py --output artifacts/code-audit-20261106/source-tests --min-lines 88 --min-branches 78 --require-no-skips
```

首次普通权限结果：**1,000 项，998 通过，2 跳过，0 失败/错误；6,083 个参数子用例**。行覆盖 **93.67%**，分支覆盖 **87.27%**，均达到配置阈值。该次进程非管理员，以下两个既有用例无法创建符号链接，因此严格无跳过门禁返回 1，历史报告保持 **`incomplete`**：

- `test_core.ServiceTests.test_destination_symlink_is_not_reused`
- `test_verification.VerificationTests.test_file_and_directory_symlinks_are_rejected`

随后在管理员子进程用相同门禁及新目录 `artifacts/scan-optimization-release-20261106/source-tests` 复验：**1,000/1,000 项通过、6,083 个参数子用例、零失败/错误/跳过**，行覆盖 **93.68%**、分支覆盖 **87.31%**，退出码 0。未放宽断言、过滤用例或修改系统配置，本轮未触碰这两项用例及相应业务路径。

## 性能对照

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_scan_hotspots.py --baseline 5a0eafe --directories 5000 --files 1000 --bitmap-kib 1024 --repeats 3 --output artifacts/code-audit-20261106/benchmark.json
```

每组交替执行基线与当前实现，各测三次并取中位数，逐次比较结果完全一致。路径组计入新索引的构建成本；位图组用 1 MiB 位图描述约 32 GiB 卷，查询 16 MiB 窗口。位图基线调用未改动的全卷枚举再裁剪；路径基线从指定 Git 提交加载原函数。报告绑定基线提交、源码摘要及运行环境。

| 内存计算场景 | 基线中位数 | 当前中位数 |
| --- | ---: | ---: |
| 5,000 个目录、1,000 个历史路径 | 1,205.382 ms | 2.164 ms |
| 全空闲位图窗口 | 0.637 ms | 0.0065 ms |
| 全分配位图窗口 | 0.925 ms | 0.0033 ms |
| 稀疏分配位图窗口 | 40.745 ms | 0.0325 ms |
| 混合位图窗口 | 471.375 ms | 0.3446 ms |

这些结果仅反映指定数据下的索引和位图 CPU 成本，极短耗时存在计时波动。没有测量真实磁盘 I/O，不据此声称整盘扫描提速倍数或恢复率提升。

## 证据与交付边界

本地证据保存于 `artifacts/code-audit-20261106/`：`baseline-inventory.json`、基线源码副本、`benchmark.json`、`source-tests/tests.json`、完整日志和覆盖报告。

此前 `ShiHui-0.3.0rc2-compatibility-20261106-windows-x64.zip` 继续作为旧版冻结交付物，不能将本轮源码结果套用到旧包。此前 COM/RPC 未复现异常的根因仍未确认。

## 重新打包与验收

新包名为 `ShiHui-0.3.0rc2-scan-optimized-20261106-windows-x64.zip`。保留软件版本 `0.3.0rc2` 和现有断点协议；构建冻结源码、文档、测试与工具，并重新编译 FAT32 辅助程序、执行其原生 I/O 故障门禁。

新包使用 `run_package_acceptance.py --full-release` 从 ZIP 解压独立副本，执行包内严格 1,000 项测试、运行时来源和 PE 检查、FAT12/16 十组布局、FAT32 备用引导及 PNG 重组、三组 FAT32 内容恢复、10 万条候选 × 100 轮原生窗口稳定性和四档缩放。另以冻结镜像补验 NTFS/exFAT，以及本轮影响的 NTFS 日志完整文件/片段、JPEG 重组与续扫。

构建和验收记录保存于 `artifacts/scan-optimization-release-20261106/`，最终状态、摘要和证据绑定到 ZIP 旁同名 `.validation.md`、`.validation.json`、`.sha256`；只有实际通过后才写入成功状态，不回写已冻结包。Git 提交在软件验收成功后进行，提交号以 Git 日志及外置交付记录为准。

本轮为本地软件与包验收，不操作真实介质，也不代表物理拔盘、坏盘、跨显示器或 UAC 安全桌面取消已经验收。远端 CI、推送与公开 Release 另按实际执行状态记录。
