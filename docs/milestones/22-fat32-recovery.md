# FAT32 元数据恢复与源码验收

本页保留源码阶段的冻结记录；后续真实 FAT32 USB 删除实验、扫描修复及新包交付见 [实盘与便携包验收](23-fat32-usb-portable-package.md)。

日期：2026-10-26。先修正文档中已过时的 2,000 目录上限、未做 USB 实盘实验和旧交付状态，再补充 FAT32 元数据恢复。当前为 0.3.0rc2 后续源码更新，既有 `usb-r4-20261025` 便携包保持冻结，不包含本轮能力；本轮未重新打包或发布。

## 实现范围

- 自动识别 raw 卷镜像、MBR/GPT 和扩展分区中的 FAT32。按 BPB 与数据簇数判断类型，不依赖显示标签；检查 FAT 容量、根簇、卷/分区边界及活动表。接受 512/1024/2048/4096 字节扇区、最大 32 KiB 簇、单 FAT 或双 FAT 镜像布局。
- TSK 使用 `-f fat32` 读取删除记录和提取内容。复用完整目录遍历、取消、镜像续扫、预览、导出与会话重开；FAT32 单文件记录大小最多为 `0xffffffff` 字节。
- Windows 带盘符 FAT32 卷接入来源枚举、只读启动扇区检查、文件系统变更检测和异物理盘保护。目标盘查询仍覆盖所有文件系统。该接线已做故障注入回归，本轮没有实际 FAT32 卷删除实验。
- 桌面选择 FAT32 后清空并禁用 PNG/JPEG/Office 深扫、JPEG 重组和 NTFS 日志选项；CLI 和续扫同样拒绝不支持选项。FAT32 不使用 exFAT 的快速范围开关；实时卷仍不可断点续扫，应先采集镜像。
- 元数据方法记为 `fat32_metadata`。所有名称和内容保留待核对提示；短文件名首字节已删除时 TSK 可能输出 `_HORT.TXT`。任何路径分量以下划线开头时保守清空 `original_path`，不猜测丢失字符，仍能按观察路径导出。合法的下划线开头名称也可能因此被保守标为未知。

FAT32 删除可能清除簇链。引擎提取不代表完整或正确恢复；即使导出长度相同，也可能得到其他数据。长文件名的残留关联同样不证明原名准确。候选表、提示、预览与报告均保留这些边界。

实现参考 Microsoft 的 [FAT 文件系统规范](https://www.cs.fsu.edu/~cop4610t/assignments/project3/spec/fatspec.pdf)，以及固定 TSK 4.15.0 的 [BPB/类型识别](https://github.com/sleuthkit/sleuthkit/blob/sleuthkit-4.15.0/tsk/fs/fatxxfs.c)、[FAT 表读取](https://github.com/sleuthkit/sleuthkit/blob/sleuthkit-4.15.0/tsk/fs/fatfs.c)、[删除文件提取](https://github.com/sleuthkit/sleuthkit/blob/sleuthkit-4.15.0/tsk/fs/fatfs_meta.c)、[长短文件名处理](https://github.com/sleuthkit/sleuthkit/blob/sleuthkit-4.15.0/tsk/fs/fatxxfs_dent.c)。该版本引擎未按活动索引选择非首张 FAT；本轮通过冲突表样本实际确认，因此明确拒绝该布局，避免静默使用非活动表。

## 自动测试与真实引擎证据

材料位于 `artifacts/fat32-acceptance-20261026/`，使用源码开发环境 Python 3.13.2、PySide6/Qt 6.8.3，以及既有 R4 包内未修改的 TSK 4.15.0；使用包内引擎不代表本轮源码已打包。

最终管理员回归 `software-tests-admin/tests.json` 为 **597/597 项通过、4,409 个参数子用例、0 失败/错误/跳过**。行覆盖 92.21%、分支覆盖 85.06%，达到 88%/78% 门槛。此前普通权限运行 `software-tests/` 为 595 项中的 593 项通过、2 项符号链接权限跳过，无失败；其后新增 FAT32 名称提示及非法续扫选项回归，再运行最终管理员全套，保留两轮材料。

新增测试集中在 `test_fat32_core.py`、`test_fat32_integration.py`、`test_fat32_windows.py`、`test_fat32_desktop.py`，并扩展 `test_volume_reformat.py`。覆盖格式和源边界、分区偏移、记录与文件大小、未知名称、坏选项、取消续扫、预览导出、Windows 来源/目标保护和桌面状态。4 KiB 扇区及 GPT/扩展分区有自动几何测试；下面的真实引擎样本使用 512 字节扇区。

`tests/fat32_fixture.py` 独立构造约 32.52 MiB FAT32 镜像、原件和清单，不导入恢复实现。样本包含双 FAT、目录、UTF-16 长文件名槽、8.3 短名、空文件、删除目录、已分配活文件和人为构造的碎片/覆盖状态；它是合成布局，不是操作系统真实删除。

`native-01/acceptance.json` 记录三种真实 TSK 布局：双 FAT 镜像、MBR 偏移 128 扇区、关闭镜像并选择第一张活动表。每种都发现 8 个删除候选：

| 样本 | 实际结果 |
| --- | --- |
| 清零簇链的连续文件、中文长名、8.3 短名、空文件、删除目录内文件 | 5/5 内容长度与独立原件 SHA-256 匹配 |
| 保留簇链的 900 字节碎片文件 | 仅 512 字节，报告 `partial`，不计完整匹配 |
| 清零簇链的碎片文件、数据已复用文件 | 导出长度与记录相同，但原件 SHA-256 不匹配；保持 `exported_unverified` |
| 已分配活文件 | 不列入删除候选 |

5/5 是正例内容匹配数，不是所有候选恢复率；8.3 短名的首字符仍未知，不能计作原路径完整恢复。包含全部 8 个删除目标的 `verification.json` 保留实际不完整结果。验收总门槛通过表示正例和负例符合已约定行为，不表示所有文件恢复成功。

三种布局均完成已发现目录遍历，无失败/待处理队列或预算警告；源镜像前后 SHA-256 一致。另验证中文/空文件预览、取消后续扫及已完成断点重复打开。`active-second-native-probe.json` 独立记录非首张活动表的风险：实际 `icat` 输出匹配非活动 FAT0、不匹配活动 FAT1；产品在创建扫描输出前拒绝该布局。

## 原生桌面验收

最终 `native-ui-03/validation.json` 使用真实 Windows Qt 窗口和 TSK：装载 FAT32、清除并禁用深扫、点击扫描、筛选中文目标并预览、全选 8 个候选导出、重新打开会话。仅文件夹选择器返回值固定到验收目录，扫描、线程、提取和保存逻辑均实际执行。

独立核对再次得到 5 个正例匹配、1 个 `partial`、2 个同长度不匹配负例；源镜像、原件和执行期间源码摘要未变。五张窗口截图已逐一检查，`visual-review.json` 保存结论。前一轮发现默认列宽下 FAT32 名称提示截断，已缩短为“名称待核对 / 原名待确认”，完整警告保留于提示和预览；最终截图确认显示完整。较早的 `native-ui-01/02` 材料保留。

## 复现

以下输出目录必须不存在，其父目录需预先创建；工具不会格式化或读取真实设备，也不会覆盖既有结果：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B tools/run_automated_tests.py --output artifacts/tests-fat32-new --min-lines 88 --min-branches 78 --require-no-skips
.\.venv\Scripts\python.exe -X utf8 -B tools/run_fat32_acceptance.py --output artifacts/fat32-native-new --tsk-bin D:\Tools\tsk\bin
.\.venv\Scripts\python.exe -X utf8 -B tools/run_fat32_desktop_acceptance.py --output artifacts/fat32-desktop-new --tsk-bin D:\Tools\tsk\bin
```

首条要求管理员或具备 Windows 符号链接权限，第三条要求 Windows 原生 Qt。TSK 路径应替换为实际目录。源码运行和普通 `scan / recover / resume-scan` 命令见[开发说明](../development.md)。

## 仍未完成的范围

FAT32 真实 Windows/USB 删除及直接卷读取验收尚未完成；本轮没有改动 U 盘。FAT32 内容深扫、任意碎片恢复、非首张活动 FAT、大于 32 KiB 的簇、损坏引导修复、FAT12/16 均未实现。覆盖、TRIM、硬件故障不会因新增格式支持而获得恢复保证。后续重新打包时还需用新包运行自身检查及原生验收，不能沿用旧 R4 的通过结论。
