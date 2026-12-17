# 拾回自动测试与覆盖矩阵

当前 Rust 工作区的格式检查、两组 Clippy、全特性 Release 测试和默认构建步骤见[开发说明](development.md)。[验收手册](plans/2026-12-15-rust-acceptance.md)规定样本、计分口径和通过条件。[第 62 号里程碑](milestones/62-rust-r11-retirement.md)记录解压包 D1 至 D6、本机桌面、JPEG 导出和离线重建结果。

## 旧版本覆盖记录

以下为冻结的 0.3.0rc2 历史记录。旧版测试和打包脚本已移除，下列命令仅对应当时的源码，覆盖率不能用于评价 Rust 版。

第 42 轮集中修复与严格源码/新包验收见[软件收尾记录](milestones/42-comprehensive-software-closeout.md)。新增 `test_jpeg_tail_capacity.py`、`test_preview_text_boundaries.py`、`test_preview_zip_budget.py`、`test_runtime_downloads.py`、`test_exfat_warning_budget.py`、`test_ntfs_log_batch.py`，并扩展发布场景绑定回归。以下“尚未重新打包”描述对应历史轮次当时的状态，第 36–42 轮统一进入本次新包；最终包结果以 ZIP 旁同名报告为准。

2026-11-06 采集分段与解析取消边界修复新增 33 项测试、40 个参数子用例。管理员严格源码套件 **1,085/1,085 项通过、7,682 个参数子用例、零失败/错误/跳过**，行覆盖 **93.88%**、分支覆盖 **87.70%**；旧断点兼容、写入失败保护、分区/JPEG 取消及 exFAT 位图边界证据见[第 41 轮记录](milestones/41-acquisition-and-parser-boundaries.md)。尚未重新打包。

2026-11-06 目录断点与 Windows 导出名称优化新增 12 项测试、341 个参数子用例。管理员严格源码套件 **1,052/1,052 项通过、7,642 个参数子用例、零失败/错误/跳过**，行覆盖 **93.78%**、分支覆盖 **87.50%**；真实断点写入对照、取消续扫及临时目录导出证据见[第 40 轮记录](milestones/40-metadata-checkpoint-and-windows-names.md)。尚未重新打包。

2026-11-06 文档预览优化新增 11 项测试、166 个参数子用例，包括 Qt Worker 显示和取消清理。管理员严格源码套件 **1,040/1,040 项通过、7,301 个参数子用例、零失败/错误/跳过**，行覆盖 **93.76%**、分支覆盖 **87.46%**；输出等价、后续部件校验及性能取舍见[第 39 轮记录](milestones/39-document-preview-optimization.md)。尚未重新打包。

2026-11-06 FAT32 全零表块与核验取消优化新增 10 项测试、94 个参数子用例。管理员严格源码套件 **1,029/1,029 项通过、7,135 个参数子用例、零失败/错误/跳过**，行覆盖 **93.74%**、分支覆盖 **87.43%**；独立位图对照、取消复现和性能取舍见[第 38 轮记录](milestones/38-fat32-bitmap-and-cancellation.md)。尚未重新打包。

2026-11-06 PNG 局部搜索优化新增 7 项测试、277 个参数子用例。管理员严格源码套件 **1,019/1,019 项通过、7,041 个参数子用例、零失败/错误/跳过**，行覆盖 **93.72%**、分支覆盖 **87.42%**；搜索边界、逐次读取对照和性能取舍见[第 37 轮记录](milestones/37-png-search-window-optimization.md)。尚未重新打包。

2026-11-06 后续源码优化新增 12 项旧日志范围分组与 PNG/JPEG 输出回归。管理员严格套件 **1,012/1,012 项通过、6,764 个参数子用例、零失败/错误/跳过**，行覆盖 **93.70%**、分支覆盖 **87.39%**；结果与尚未重打包的边界见[日志范围查询与图片导出优化](milestones/36-log-range-and-output-optimization.md)。

2026-11-06 代码审查新增 21 项路径索引、局部位图、JPEG 搜索边界及日志短写回归。首次普通权限测试的两项符号链接跳过已在管理员环境补验：严格源码套件 **1,000/1,000 通过、6,083 个参数子用例、零失败/错误/跳过**，行覆盖 **93.68%**、分支覆盖 **87.31%**。新包使用独立运行时复验，最终结果绑定 ZIP 旁外置报告；历史权限限制、性能对照和新包入口见[代码审查与扫描优化](milestones/35-code-audit-and-scan-optimization.md)。

本轮增加预览宽窄往返、DPR、长名称完整复制与资源释放回归，以及包完整性、运行时来源、错误退出和循环资源门槛测试。源码全套、同一进程 10 万候选循环、新包独立运行时与四档原生界面的最终计数和证据见[预览与稳定性交付记录](milestones/33-preview-stability-delivery.md)及本轮 ZIP 旁的外置报告。以下 R2 和更早轮次的计数属于历史结果。

2026-10-29 R2 管理员严格回归为 **901/901 项通过、5,961 个参数子用例、零失败/错误/跳过**，行覆盖 93.41%、分支覆盖 86.84%。新增 `test_incremental_filter.py`、`test_preview_image.py`、`test_desktop_preview_worker.py`，扩展候选准备与可见结果选择回归，并补齐 QtTest 打包门禁。基准、取消/失败路径、新包独立运行时与原生验收入口见 [优化与重打包记录](milestones/32-desktop-optimization-package.md)；包内测试状态以新 ZIP 旁外置报告为准。

2026-10-28 新增 `test_result_proxy.py` 和基准独立排序参考测试，并扩展 `test_desktop_responsiveness.py`：覆盖纯数据后台映射、初始筛选、Qt 连续排序/筛选差分、精确大整数与 UTF-16、持久索引、预览身份、来源销毁、取消和失败保留旧会话。搜索即时/等待阈值、清空恢复全量及隐藏勾选也纳入回归。最终套件计数、三轮性能与原生窗口证据见 [结果列表映射与搜索优化](milestones/31-result-mapping-optimization.md)。

2026-10-28 软件收尾新增 `test_initial_filters.py`：扫描前名称/路径和类型组合、Unicode、空/无匹配、条件捕获、失败/取消重试、旧记录与续扫隔离，共 12 项测试。本轮严格无跳过回归、包内运行时、真实引擎与四档缩放的独立证据见 [软件收尾记录](milestones/28-software-closure.md)及新 ZIP 旁的验收报告；此前受符号链接权限限制的结果保留为历史记录。

2026-10-28 新增 `test_legacy_fat.py`、`test_fat32_boot_backup.py`、`test_png_fragments.py`，并扩展 CLI、桌面选项和真实 helper 门禁。FAT12/16 的十种布局、四类内容及 FAT32 备份引导/PNG 重组联合场景由 `run_fat_extensions_acceptance.py` 独立验收；计数、来源和环境限制见 [FAT 扩展记录](milestones/27-fat-extensions.md)及 ZIP 外置报告。

2026-10-27 FAT32 增强版新增残留链、活动 FAT1、大簇和旧 helper 能力门禁回归，并补充密集 ZIP 的 Office 校验读取预算、内嵌及重叠文档回归。普通 Python 全量测试、真实原生引擎门禁与大簇全流程、专用 USB 镜像内容恢复以及包内 Qt 验收分别留证；本轮最终计数、覆盖率和结果统一见 [增强验收记录](milestones/26-fat32-enhanced-recovery.md)及新 ZIP 旁外置报告。下列旧轮次数据保留为历史记录。

2026-10-27 打包收尾的管理员源码回归为 **723/723 项全部通过、4,682 个参数子用例、零失败/错误/跳过**，行覆盖 92.57%、分支覆盖 85.64%。此前两项符号链接权限用例已实际执行通过；新增 9 项包内运行时来源回归，清单测试覆盖内容验收脚本及独立夹具。包内结果另以新 ZIP 旁外置报告为准。[后续补验与新包说明](milestones/25-fat32-content-portable-package.md)

2026-10-27 FAT32 镜像内容深扫后的最终普通权限回归为 **714 项：712 通过、2 跳过、0 失败/错误**，4,667 个参数子用例；行覆盖 92.56%、分支覆盖 85.59%。两项既有符号链接测试受当前 Windows 创建权限限制，严格 `--require-no-skips` 返回 1、状态 `incomplete`，不能声称全套无跳过通过。真实 TSK 的三种合成布局各 4/4 内容匹配并排除 12 个负例，原生 Qt 内容流程及元数据回归通过。[本轮范围、报告及剩余验收](milestones/24-fat32-image-content-recovery.md)

2026-10-26 FAT32 实盘及打包修复后的管理员源码回归为 **673 项全部通过、4,605 个参数子用例、零失败/错误/跳过**，行覆盖 92.37%、分支覆盖 85.27%。新增格式化保护、12 个独立 USB 原件、包来源校验、Windows 原生代码页、辅助进程复用与取消/超时边界回归。专用 FAT32 USB 内容为 12/12、原路径为 11/12，短名缺失首字符保持未知。包内运行时重验和最终 ZIP 完整性使用独立外置报告，不能沿用源码通过结果。[本轮证据](milestones/23-fat32-usb-portable-package.md)

本文对应 0.3.0rc2 及其后续源码更新。2026-10-24 的 optimized 重打包及其[验收证据](milestones/17-optimized-portable-package.md)保持冻结；随后新增的 [Office 内容扫描](milestones/18-office-content-recovery.md)纳入新的 [office 便携包](milestones/19-office-portable-package.md)。测试按“支持功能、异常输入、资源边界、取消续接、来源与输出保护、界面和交付”组织。用例通过、代码覆盖率、独立原件匹配率是三个不同指标；不能互相替代，也不代表所有可能输入和硬件状态都已穷尽。

2026-10-25 完整目录遍历修复后的管理员源码回归为 562 项全部通过、0 跳过/失败/错误，4,307 个参数子用例，行覆盖 91.93%、分支覆盖 84.70%。新增超过 2,000 目录后的末端恢复、别名防环、取消续扫预算保留及完整范围证据检查；结果见[目录遍历与 R4 验收](milestones/21-complete-directory-traversal.md)。此前 R3 的 535 项、4,177 个参数子用例及实盘证据保留在 [USB 验收说明](milestones/20-physical-usb-validation.md)。此前 527 项版本普通权限复跑为 525 通过、2 项符号链接权限跳过。此前 Office 轮次的 470 项回归和 NTFS/exFAT 连续注入实验各 2/2 内容匹配，仍保留在 [Office 验收说明](milestones/18-office-content-recovery.md)。

## 一条命令运行软件回归

2026-10-26 FAT32 源码更新后的最终管理员回归为 **597 项全部通过、4,409 个参数子用例、零失败/错误/跳过**，行覆盖 92.21%、分支覆盖 85.06%。真实 TSK 的三种合成布局及 Windows 原生窗口验收见 [FAT32 记录](milestones/22-fat32-recovery.md)，其中碎片和覆盖负例仍保留实际不完整结果，不把验收通过解释为全恢复。

在项目根目录准备开发环境，`artifacts` 父目录需要存在。每次使用新的输出目录：

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[desktop,test,audit]'
New-Item -ItemType Directory -Force .\artifacts
.\.venv\Scripts\python.exe -B tools/run_automated_tests.py --output artifacts/tests-new --min-lines 88 --min-branches 78
```

管理员 PowerShell 中可追加 `--require-no-skips`，要求包括 Windows 符号链接保护在内的全部用例实际执行。非管理员环境可能跳过权限受限的用例，Linux 会跳过 Windows 专用测试。跳过原因始终保留，报告状态为 `incomplete`；只有使用 `--require-no-skips` 才会同时因跳过而返回非零。测试失败、没有发现测试或低于指定覆盖门槛均返回非零。

该入口使用临时合成文件和注入故障，不采集真实设备、不创建 VHD、不自动提权、不下载镜像。安装依赖是上面的独立准备步骤。Qt 用例默认离屏运行。

| 文件 | 用途 |
| --- | --- |
| `tests.json` | 每项用例、参数子用例、结果、耗时、跳过原因、环境与覆盖门槛 |
| `tests.log` | 完整 unittest 输出和失败堆栈 |
| `coverage.json` | 每个源文件的执行行、遗漏行、已覆盖和遗漏分支 |
| `coverage.txt` | 文件汇总及未覆盖行号；`Cover` 列是行与分支的合并指标 |
| `html/index.html` | 可点击源文件查看遗漏行和分支的 HTML 报告 |

覆盖统计包含整个 `src/`，没有删除难测模块或排除代码来提高百分比。行覆盖率与分支覆盖率分别计算；未给本进程采集的子进程、TSK 本体和 Qt 原生代码算入覆盖率。真实引擎及窗口验收另行记录。

## 支持功能及错误路径

FAT32 新增 BPB/簇数/表容量/根簇/活动表/源边界、raw/MBR/GPT/扩展分区、数字记录号和 4 GiB 文件边界、中文和缺失首字名称、负例状态、取消续扫及篡改选项拒绝、Windows 身份与异盘保护、桌面选项和名称提示测试，入口为 `test_fat32_core.py`、`test_fat32_integration.py`、`test_fat32_windows.py`、`test_fat32_desktop.py`。合成布局的真实引擎与原生窗口验收由 [FAT32 源码里程碑](milestones/22-fat32-recovery.md)集中记录；后续操作系统真实删除实验与新包证据独立记录于 [FAT32 实盘里程碑](milestones/23-fat32-usb-portable-package.md)，二者不混用。

FAT32 镜像内容深扫补充 FAT 分配位图、四种格式组合、JPEG 有界重组、目录记录为空、已分配/损坏/截断负例、逐阶段取消续扫、源变化和提取前重新校验。入口为 `test_fat32_allocation.py`、`test_fat32_carving.py`、`test_fat32_carving_evidence.py`；`test_fat32_partition_bounds.py` 覆盖手动偏移、MBR/GPT/逻辑分区边界及旧会话预览/导出拒绝。实际 TSK 与 Windows Qt 使用 `tools/run_fat32_carving_acceptance.py`，不访问物理设备。边界、命令及结果集中维护于[内容深扫验收](milestones/24-fat32-image-content-recovery.md)。

下表中的名称均位于源码仓库的 `tests/`。正常、空值、非法值和边界组合可在逐项报告中展开。

| 范围 | 自动检查的场景 | 主要用例文件 |
| --- | --- | --- |
| 分区与文件系统 | raw/MBR/GPT/EBR、512/4096 扇区、CRC、分区边界、循环链、畸形启动区、exFAT checksum/FAT/位图/簇堆、拒绝 TexFAT | `test_desktop_core.py`、`test_exfat.py`、`test_input_boundaries.py` |
| NTFS/exFAT 元数据 | 删除文件与目录、空文件、中文和长路径、重复记录、候选/目录预算、未知名称、受控提取 | `test_core.py`、`test_exfat.py`、`test_recycle_bin.py` |
| 完整目录遍历 | 单次组合根列表、超过 2,000 目录的末端文件、现存目录桥接、真实/虚拟孤立目录、别名防环、精确/超预算、根/子目录失败、取消后队列与预算保留、旧断点及非法状态 | `test_metadata_traversal.py`、`test_scan_resume.py` |
| exFAT 卷扫描范围 | 默认完整搜索及超时、可选可达目录遍历、虚拟目录排除、防环、三个预算、损坏记录、取消、镜像行为保持 | `test_exfat_directory_scan.py`、`test_desktop_scan_scope.py` |
| 回收站与旧日志 | `$I/$R` 关联、索引缺失/损坏、日志页和记录验证、历史记录复用、已分配簇排除、缺口片段、伪造候选拒绝 | `test_recycle_bin.py`、`test_ntfs_log.py` |
| 日志目录索引与写入 | 当前/历史目录、Unicode、歧义/复用/循环/深度边界、独立逐层参照、单次构建与取消、多段摘要、短写/无进展/写入异常/源截断 | `test_ntfs_log_paths.py`、`test_ntfs_log_io.py` |
| PNG | 签名跨块、CRC、块顺序/尺寸、截断、已分配空间拒绝、读取与候选预算、内容变化、预览导出复核 | `test_carving.py` |
| DOCX/XLSX 内容扫描 | ZIP/OPC 与 XML 校验、CRC/解压限制、伪造和截断归档、跨块签名、已分配区拒绝、候选预算、取消续扫、旧断点兼容、预览导出与短写 | `test_ooxml.py`、`test_office.py` |
| Office CLI/界面 | 默认关闭、选项传递、设备模式清除、忙碌/失败/取消状态、控件可达、文档分类及未知名称提示 | `test_extended_cli.py`、`test_office_ui.py` |
| 分配位图优化 | 全部单字节尾簇及 65,536 种双字节组合、跨块范围、均匀/稀疏/混合位图、局部窗口/非簇对齐/卷外范围、独立逐簇参照、填充/额外字节和截断、开始前及途中取消 | `test_bitmap.py`、`test_free_runs.py` |
| 扫描结果发布 | JSON 写入中断、fsync/发布失败后续扫、保留已有结果、最终进度写失败仍能重开 | `test_scan_publication.py` |
| 导出路径冲突 | 文件与目录同名、两种顺序、大小写、多层路径、生成后缀碰撞、路径规划取消 | `test_recovery_paths.py` |
| 大列表与会话状态 | Unicode 各列双向排序与 Qt 差分、大小跨整数边界、排序配置回退、显示/筛选一致性、增量选择、隐藏已选项、替换/清空/重载、失败重置保留状态、输入副本、无效索引、损坏会话、空预览 | `test_candidate_model.py`、`test_desktop_ui.py` |
| 结果页批量更新 | 扫描完成一次应用条件、手动输入信号恢复、打开记录清空旧条件、加载失败保留状态、全可见选择快路、部分可见保留隐藏选择、空结果与无匹配 | `test_desktop_result_updates.py` |
| 后台整理与输入合并 | 纯数据后台准备、GUI 线程原子提交、阶段进度、准备失败、扫描到整理移交、整理中/结果排队后/移交时取消、关闭窗口、旧会话与选择保留、连续输入合并、Enter/类型/清空/选择/预览立即应用条件 | `test_candidate_preparation.py`、`test_desktop_responsiveness.py` |
| JPEG | 基线/渐进标记、量化和 Huffman 表、采样/尺寸、扫描头、熵数据、重启标记、逐前缀截断、512 次固定种子变异 | `test_jpeg.py`、`test_jpeg_boundaries.py` |
| JPEG 碎片 | 顺序多段及邻近两段、有效尾部歧义拒绝、越界/重叠描述、分配变化、摘要变化、候选/签名/读取预算 | `test_jpeg.py`、`test_jpeg_boundaries.py` |
| JPEG 局部位图搜索 | 前后 4 MiB 及顺序 32 MiB 边界、允许尾部跨越起点搜索半径、全卷参照下候选/摘要/进度/读取预算保持一致 | `test_jpeg_search_window.py` |
| JPEG 去重与续扫 | 跨块签名、重复偏移不重复验证、相同内容不同位置、失败签名计数和预算、非法断点、取消后重建索引及候选上限 | `test_jpeg_scan_index.py` |
| JPEG 摘要内存 | bytes/bytearray 与 EOI 后缀、原缓冲区有界摘要、成功/异常后视图释放、损坏拒绝、真实连续/碎片提取、分配与摘要变化拒绝 | `test_jpeg_memory.py` |
| JPEG 长标记取消 | 头部及熵区连续 FF、FF00、重启标记、重启填充、64 KiB 检查边界、正常结果及异常分类保持一致 | `test_jpeg_cancellation.py` |
| 只读采集 | 文件/卷/整盘身份、扇区和块大小、超时/短读/坏扇区、先正常区再细分重试、零填充、短写循环、满盘、取消、断点和重复续采 | `test_acquisition.py`、`test_acquisition_boundaries.py`、`test_runtime_boundaries.py` |
| 采集状态保护 | 范围覆盖与上限、非法字段、源更换、目标篡改、good 区域摘要、锁、原子进度、失败后保留 pending 状态 | `test_acquisition.py`、`test_acquisition_boundaries.py` |
| 连续采集与旧断点 | 健康区合并、同上限续采、旧版满额断点、非尾部优先区间、坏区隔离及重试、末尾短块、目标篡改、短写取消和 fsync 失败后的摘要一致性 | `test_acquisition_ranges.py` |
| 分区识别取消 | 入口、读取前后、空 GPT 条目、格式及备份探测、源字节不变、Qt Worker 取消信号且无成功结果 | `test_partition_cancellation.py` |
| exFAT 位图目录边界 | 同簇/跨簇重复立即拒绝、零项/非活动项/错误长度、停止符、合法位图、大簇遍历及读取期间取消 | `test_exfat_bitmap_bounds.py` |
| 扫描断点 | 元数据目录队列、PNG/JPEG 块游标、完成阶段复用、版本/源/TSK/选项不符、损坏或过大 JSON、非法阶段、并发锁、fsync/替换失败 | `test_scan_resume.py`、`test_resume_boundaries.py`、`test_cli_boundaries.py` |
| 断点快照隔离 | 嵌套候选及阶段缓存隔离、别名与循环、tuple 与子类、嵌套上下文、写盘失败后保留新内存快照和旧磁盘快照 | `test_journal_snapshots.py` |
| 续扫锁范围 | 占用时不读取断点或源镜像、读取至发布持续持锁、预检错误/取消释放锁、并发调用不覆盖新进度 | `test_scan_locking.py` |
| 源与目标隔离 | 源摘要变化、真实卷身份契约、同物理盘/无法确定目标拒绝、重开后重新核对、路径穿越、符号/硬链接、Windows ACL | `test_windows_contract.py`、`test_windows_output.py`、`test_core.py`、`test_verification.py`、`test_runtime_boundaries.py` |
| 提取与报告 | 权限、目标空间、部分写入、取消、源断开、未处理数量、报告回退、已有目录/报告不覆盖、片段不算完整恢复 | `test_recovery_failures.py`、`test_cancellation.py`、`test_verification.py` |
| 独立验证 | 删除前原件与阶段摘要、零目标、重复内容一对一匹配、字节/文件名/目录分别计数、阶段/场景/大小分组、失败与跳过不计恢复 | `test_verification.py`、`test_fixture_validation.py`、`test_live_volume_validation.py` |
| 预览 | UTF-8/BOM/UTF-16/GB18030、二进制和短读、图片限制、Office 文字摘录、损坏 ZIP/XML、实体声明拒绝、XML/文档项数/字符数上限 | `test_desktop_core.py`、`test_desktop_ui.py`、`test_input_boundaries.py` |
| 子进程与编码 | stdout/stderr 限额、超时、取消、回收进程、二进制读取协议、pythonw 切换 console、Windows ANSI 严格解码 | `test_tsk_bounds.py`、`test_tsk_encoding.py`、`test_windows_failures.py`、`test_runtime_boundaries.py` |
| CLI | 参数类型和范围、来源互斥、命令分派、失败/部分/取消退出码、验证必须匹配且完成、坏断点返回错误而非堆栈 | `test_extended_cli.py`、`test_cli_boundaries.py` |
| Qt 状态与交互 | 筛选、数字排序、勾选和重置、工作线程信号/节流、取消和关闭、错误提示、预览、恢复报告、扫描/采集续接 | `test_desktop_ui.py`、`test_cancellation.py`、`test_runtime_boundaries.py` |
| 测试与验收入口 | 失败/跳过/子用例的区别、无用例失败、setup 失败、PowerShell 编码/语法、超时清理、恢复率统计 | `test_windows_fixture.py`、`test_windows_validation.py`、`test_runtime_boundaries.py` |
| USB 实盘验收工具 | 设备/分区身份、宿主机异盘与路径保护、所有权标记、独立样本、Office 输入拒绝、参考原件摘要、原生验收输入、仅按扫描原路径选择测试目录（含空文件）、超量/空集合/误选拒绝、范围警告和包内模块来源 | `test_usb_fixture.py`、`test_usb_recovery_validation.py` |
| 文件系统变更保护 | NTFS/exFAT/FAT32 之间切换、缺失/非法类型、恢复和预览提前拒绝、采集续接不读源且不改镜像/断点 | `test_volume_reformat.py` |

## 真实引擎、窗口与便携包

新增的 `test_runtime_cache.py` 与 `test_desktop_cache_release.py` 检查公开 C API、缺少入口及非 CPython 的降级、成功替换大结果触发和取消/失败不触发。`test_file_details.py` 覆盖长 Unicode 名称路径、未知原路径、无选择、切换/关闭、键盘滚动及原文复制。`test_release_checks.py` 和 `test_package_acceptance.py` 覆盖统一发布检查的缺失/损坏报告、短测冒充完整测量、恢复负例、运行时混用和超时回收。完整入口为 `run_package_acceptance.py --full-release`；[参数与阶段](development.md#构建-windows-便携包)及[本轮证据](milestones/34-compatibility-and-release-checks.md)单独维护。

这些检查使用独立保存的合成原件和冻结镜像，不能被上面的故障注入替代。原件清单只提供给验证器，不给恢复引擎。镜像样本生成方法见 [Windows 验收说明](windows-testing.md)。

```powershell
# 真实 TSK 逐阶段扫描、恢复并与独立原件核对；替换为完整样本目录。
.\.venv\Scripts\python.exe -B -m recovery_core validate-fixture D:\fixtures\exfat-fixture-ID --output artifacts/exfat-new --deep-png --tsk-bin D:\Tools\tsk\bin
.\.venv\Scripts\python.exe -B -m recovery_core validate-fixture D:\fixtures\ntfs-fixture-ID --output artifacts/ntfs-new --deep-png --deep-log --tsk-bin D:\Tools\tsk\bin

# 对直接删除阶段执行原生 Qt 流程，每档缩放单独运行并使用新目录。
.\.venv\Scripts\python.exe -B tools/run_desktop_acceptance.py --image D:\fixtures\after-direct-delete.img --manifest D:\fixtures\after-direct-delete.manifest.json --scale 1.25 --output artifacts/desktop-125-new --tsk-bin D:\Tools\tsk\bin

# 在新镜像副本中放入独立 JPEG 两段，验证重组、取消续扫、预览导出和文件采集。
.\.venv\Scripts\python.exe -B tools/run_extended_acceptance.py --image D:\fixtures\after-direct-delete.img --offset 128 --output artifacts/extended-new --tsk-bin D:\Tools\tsk\bin
```

缩放支持 `1 / 1.25 / 1.5 / 2`，偏移应替换为样本实际值。当前工具将指定比例固定为测试进程的实际像素比，不与系统缩放相乘；实际 DPR 断言继续保留。原生窗口工具检查控件可达、文本/图片预览、结果和原路径、重开会话、取消。其 UAC 取消检查使用故障注入，报告明确区分实际安全桌面操作。`run_extended_acceptance.py` 的碎片是人为散放在空闲区，不能代表 Windows 已验证所有碎片布局。

便携包用自己的 `runtime/python.exe` 执行 `check_package.py` 和 `validation/` 中相同的原生工具；后者必须追加 `--installed-runtime`，并核对报告内实际导入模块位于包目录。开发环境另运行 `tools/audit_windows_pe.py` 检查 PE 依赖。ZIP 的目录项、字节、摘要与已验收解压目录逐项比较，最终报告保存到包外。

GitHub Actions 配置 Linux/Windows × Python 3.11/3.13 的矩阵，并上传每次 JSON、完整日志和 HTML。本地通过不等于远端矩阵已经执行；远端状态以对应工作流为准。

## 仍需外部环境的验收

真实故障盘的超时、掉电/物理拔盘、SSD TRIM 后残留、不同控制器和存储拓扑、真实 UAC 安全桌面取消、跨显示器 DPI 动态切换无法由当前文件样本证明。专用物理 USB 的直接删除恢复实验见 [实盘记录](milestones/20-physical-usb-validation.md)，不替代这些场景。不支持的文件系统、加密解密和任意格式碎片恢复仍以[桌面说明](desktop-guide.md)的范围为准。

代码遗漏行/分支、以上环境缺口和无法完整恢复的样本分别保留在覆盖报告、本文和阶段验证报告中。测试全绿不表示这些缺口已消失。[历史续扫优化与回归结果](milestones/16-resume-lock-optimization.md) · [断点快照基准](milestones/15-checkpoint-snapshot-optimization.md) · [候选表和 JPEG 基准](milestones/14-candidate-memory-and-jpeg-optimization.md) · [此前 rc2 便携包验收](milestones/12-automated-coverage.md)
