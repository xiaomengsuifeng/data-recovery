# 专用 USB 实盘删除恢复验收

本页保留初轮至 R3 的历史证据；后续 2,000 目录限制修复、重新全范围验收和 R4 包见[完整目录遍历记录](21-complete-directory-traversal.md)。历史受限扫描不会因后续修复而改记为通过。

2026-10-25 新增专用物理 USB 卷的受控样本和原生桌面验收入口。它与已有 VHD 验收分开：仅用于所有者明确允许清空的测试盘，支持 NTFS / exFAT，不增加 FAT32 恢复能力。

## 工具与执行

`tools/windows/Invoke-UsbRecoveryValidation.ps1` 默认只预检。必须明确传入盘号、序列号、设备 UniqueId、型号、物理容量、现有单分区偏移与长度、盘符，以及宿主机 Python、TSK 和输出父目录；附加 `-FormatAndTest` 才执行格式化、写入和删除。需要 Windows PowerShell 5.1、管理员身份以及装有当前项目和 PySide6 的 Python。

设备参数应在确认测试盘后独立记录，不能在格式化命令中动态选择“第一块 USB”。调用方式为：

```powershell
# $authorized 是经人工核对、明确允许清空的设备参数 Hashtable。
# 必需键：DiskNumber, SerialNumber, UniqueId, FriendlyName, DiskBytes,
# PartitionOffset, PartitionBytes, DriveLetter, FileSystem, OutputParent, Python, TskBin。
# FileSystem 仅允许 NTFS / exFAT；可选 DocxOriginal / XlsxOriginal。
& .\tools\windows\Invoke-UsbRecoveryValidation.ps1 @authorized
# 检查预检输出后，在管理员 PowerShell 中明确执行破坏性测试：
& .\tools\windows\Invoke-UsbRecoveryValidation.ps1 @authorized -FormatAndTest
```

脚本每次生成新的 `usb-<filesystem>-<ID>` 目录，保留独立原件、清单、设备计划、步骤日志及 `workflow.json`。格式化前验证 Python、Qt、TSK、Office 原件和宿主机路径；宿主机目录必须位于另一块物理盘且路径没有重解析点。格式化绑定已复核的卷对象，只操作现有分区，不重新分区。格式化后以卷标和随机标记确认本轮所有权，写入、刷新和删除前再次核对设备。只删除本轮明确列出的文件和验证过的目录。

格式化采用 Windows Storage 的 [Format-Volume](https://learn.microsoft.com/en-us/powershell/module/storage/format-volume?view=windowsserver2025-ps)，未启用 Full；写入和删除后对复核过的卷调用 [Write-VolumeCache](https://learn.microsoft.com/en-us/powershell/module/storage/write-volumecache?view=windowsserver2025-ps)。脚本不修改 TRIM 或系统存储设置。

`tools/usb_fixture.py` 在宿主盘生成 8 个独立目标：空文件、中文小文本、长文本、512 KiB 随机二进制、两张 PNG、删除目录内文件及长中文路径。传入独立 DOCX / XLSX 原件后共 10 个目标，文件内容及 SHA-256 清单保存在源设备之外。Office 输入先用标准库检查 ZIP 完整性和主文档类型，不使用恢复引擎生成参考答案。

`tools/usb_recovery_validation.py` 仅扫描和读取源卷，使用真实 Windows Qt 窗口，验证：

- 选择指定卷；关闭五个仅用于镜像的深度扫描选项，记录 exFAT 扫描范围及扫描耗时。
- 同物理盘工作目录和导出目录被拒绝，拒绝后没有创建目标。
- 保留总候选数，仅依据扫描发现的 `/Samples/` 原路径选择本轮测试目录的文件（含空文件），预览文本和 PNG、导出到宿主盘、重开扫描记录。发现为空、超出计划目标数量或实际选择集合不一致时拒绝；少于目标则继续独立核验并报告缺失。
- 导出结束后才读取参考清单，重新计算原件 SHA-256，逐项核对内容、文件名、目录和路径。
- 保存窗口截图、恢复报告和独立核验报告；记录扫描警告及 `scan_scope_complete`，快速范围或存在扫描警告时不能判定全范围完成。样本恢复通过与全范围完成分开记录；失败保留证据，不自动格式化重试。

可对仍保留本轮标记和删除状态的设备重新执行只读验收，`--output` 必须为另一个新目录：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B tools/usb_recovery_validation.py --plan D:\UsbTests\usb-ntfs-ID\plan.json --output D:\UsbTests\retry-new --tsk-bin D:\Tools\tsk\bin
```

exFAT 验收默认完整搜索；可明确追加 `--exfat-scan-scope quick` 验证快速范围。两者各自使用新的输出目录。完整搜索的原生验收等待上限为 122 分钟，包含文件和目录两次长调用；其他界面操作仍最多等待 10 分钟，取消后等待工作线程清理。失败保持失败，不自动切换为快速扫描来获得通过结果。

## exFAT 扫描范围

桌面默认勾选“exFAT 卷完整搜索孤立记录（较慢）”，其单次引擎调用上限从 600 秒延至 3,600 秒，可以取消。镜像、NTFS 和提取过程保留原有上限与算法。完整范围包含引擎的孤立记录搜索，仍受候选、目录、超时和输出预算约束，不等于穷尽所有可恢复内容。

取消勾选时，仅对 Windows exFAT 卷采用逐目录遍历：包括仍可达的已删除目录，跳过引擎虚拟目录，保留删除证据检查、目录防环、取消以及数量预算。最多检查 2,000 个目录、100,000 个待处理目录和 100,000 个候选；子目录失败会记录未完成范围并保留其他结果，根目录失败仍报错。报告始终注明没有做全卷孤立记录搜索。这个选项不影响普通镜像，也不读写镜像续扫断点。

原因核对了 TSK 4.15 的 [目录遍历实现](https://github.com/sleuthkit/sleuthkit/blob/sleuthkit-4.15.0/tsk/fs/fs_dir.c#L712)及[孤立记录搜索](https://github.com/sleuthkit/sleuthkit/blob/sleuthkit-4.15.0/tsk/fs/fs_dir.c#L1286)：根目录递归会进入虚拟孤立目录；`-d` / `-F` 只控制输出。官方 [fls 手册](https://www.sleuthkit.org/sleuthkit/man/fls.html)还明确递归不自动跟随删除目录，因此快速路径同时遍历可达的现存和删除目录。

## 验收记录

材料保存在 `artifacts/usb-acceptance-20261025/`。测试设备为所有者确认可清空的 Teclast CoolFlash 58.6 GiB USB，原 FAT32 卷由 Windows 格式化为测试文件系统；所有原件与导出保存在另一块物理盘 D:。

NTFS 首轮以及保护修复后的只读复核均为 10/10 内容、原路径证据匹配；界面文本/PNG 预览、同盘输出拒绝、重开记录通过。首次材料位于 `usb-ntfs-86a0c901881f481ba04e08953da1c51c/`，修复后材料位于 `ntfs-fixed-readonly/`。

首次 exFAT 轮次 `usb-exfat-50d20cf2d9d544dbac2f6e2b7abc7d77/` 保留为失败：原测试卷标 `USB_` 加 8 位随机字符，共 12 字符，超过 [exFAT 规范 7.3.2](https://github.com/MicrosoftDocs/win32/blob/docs/desktop-src/FileIO/exfat-specification.md) 的 11 字符上限。Windows 完成格式化但卷标为空，后续身份复核拒绝，尚未复制或删除样本。脚本改为 11 字符 `USB` 加 8 位随机字符，完整 32 位所有权标记不变，并加入真实 PowerShell 赋值表达式的回归测试。

保护修复后，真实 NTFS→exFAT 切换仍保持原卷 GUID、容量、物理盘身份与扇区尺寸；旧记录的身份检查、恢复、预览及采集身份检查均因文件系统变更被拒绝，没有创建恢复目录，见 `stale-ntfs-rejections-before-samples.json`。exFAT 后续轮次、管理员补测及最终设备状态由 `usb-validation.json` 汇总，保留各轮成功或失败的原始证据。

卷标修复后的 exFAT 轮次 `usb-exfat-7719b6d8fc58464e85efa956288f730f/` 成功格式化、写入并删除样本，但原来的完整扫描在验收工具 600 秒等待期限内没有完成；总耗时 617.039 秒，清理后工作线程已停止，保持失败记录。同一卷状态下，单目录只读诊断完成 6 个目录、发现 10 个删除目标，合计引擎调用 1.321 秒，见 `exfat-nonrecursive-probe.json`。两者扫描范围不同，不能据此计算同范围性能提升。后续快速和延长等待后的完整验收均复用此删除状态，不再次格式化。

快速范围的原生窗口验收 `exfat-quick-readonly/` 已通过：10 个目标内容及原路径证据全部匹配，扫描阶段 10.594 秒、整套界面验收 97.649 秒；包括空文件、中文长路径、删除目录、PNG、DOCX 和 XLSX。预览、同盘拦截、导出和重开通过，报告明确记录快速范围。

完整搜索 `exfat-full-readonly/scan-20261025-124701-3326bd/` 产生 36,833 个候选，但触及已有的 2,000 个删除目录遍历上限，报告明确警告部分路径未遍历，**全范围验收未通过**。根目录文件和目录两次引擎调用分别约 10 分钟，随后补充遍历；不能将这些耗时与快速范围解释为同范围性能比较。旧验收工具默认导出全部候选，造成大量零字节孤立候选写出；该批量验收进程已按进程身份检查后停止，原扫描和部分输出保留，见 `full-validation-stopped.json`。当前工具只选择发现的测试目录，仍记录全部候选和扫描警告，不删除、隐藏或改写引擎候选。保存记录的目标复核独立记录，不把重新打开记录描述为再次完整扫描。

保存完整搜索记录的原生窗口复核 `exfat-full-saved-targets-r2/` 已通过登记目标验收：保留 36,833 个总候选，仅选中发现于测试目录的 10 个文件，内容及原路径证据均为 10/10，文本和 PNG 预览、导出及重开通过。源身份和扫描记录摘要复核一致，整套复核 50.643 秒（未重新扫描）；`scan_scope_complete=false`，不能据此撤销全范围限制。首个保存记录复核因把扫描附加的空闲容量字段与未含该字段的设备计划整体比较而停止，保留失败材料；随后逐项比较全部计划身份字段，没有弱化任何已记录的设备字段。

最终管理员源码回归为 535 项全部通过、0 跳过/失败/错误，4,177 个参数子用例；行覆盖 91.74%、分支覆盖 84.29%，见 `software-tests-admin-r3/tests.json`。此前 527 项版本的普通权限复跑 525 通过、2 项符号链接权限跳过。首个管理员启动脚本被原生 stderr 的 Qt 字体诊断中断，保留未完成的 `software-tests-admin/`；改用 Start-Process 分别捕获 stdout/stderr 和进程退出码后完成全部用例，没有改动测试断言。软件模拟用例不替代实盘验证。

本轮同时修复 `windows.check_volume()` 对文件系统类型变更的漏检。此前相同卷 GUID、容量、物理盘身份和扇区尺寸下，NTFS 改为 exFAT 仍可通过身份检查。现在要求新旧记录均明确为 NTFS / exFAT 且类型相同（忽略大小写）；缺失或非法类型同样要求重新扫描或采集。恢复与预览在提取前停止，采集续接在读取源或修改镜像前停止。TSK 原有记录号检查可阻止跨格式文件提取，但不能代替采集续接的源身份检查。

## 新便携包

交付名称为 `ShiHui-0.3.0rc2-usb-r3-20261025-windows-x64.zip`，版本仍为 0.3.0rc2，使用既有锁定的 Python 3.13.12、Qt/PySide6 6.8.3 和 TSK 4.15.0。包含核心保护修复、exFAT 卷扫描范围选择及 `validation/usb_recovery_validation.py` 只读验收工具；生成、格式化测试盘仍通过源码中的显式授权参数入口执行。此前第一轮 USB 包和 R2 均保留；首轮未包含扫描范围选择，R2 验收工具尚未限制测试目录选择。

```powershell
.\.venv\Scripts\python.exe -B tools/build_windows_bundle.py --output dist/ShiHui-0.3.0rc2-usb-r3-20261025-windows-x64
# 在包根目录、管理员 PowerShell 中，对已生成且仍连接的测试卷进行只读复核：
.\runtime\python.exe -X utf8 -B .\validation\usb_recovery_validation.py --installed-runtime --plan D:\UsbTests\usb-exfat-ID\plan.json --output D:\UsbTests\package-check-new --tsk-bin .\vendor\tsk\bin
```

本页随包冻结，不预先宣称构建后的检查已通过。`artifacts/usb-package-r3-acceptance-20261025/` 记录包内 Python 的 535 项回归、所有应用/Qt 模块来源、清单/PE 检查、ZIP 与解压目录逐文件摘要、源码/文档一致性及包内原生 USB 复核。最终汇总复制为 ZIP 旁的 `.validation.json`，ZIP 摘要另存 `.sha256`。检查报告保存在包外，旧 Office 包和初轮 USB 包保留；本轮不自动提交、推送或发布 GitHub Release。

## 范围限制

本流程是直接删除后的元数据恢复实验。格式化用于准备新测试文件系统，不代表恢复格式化前原有数据的实验。未验证真实故障、数据覆盖、TRIM 后数据、任意碎片、掉电、物理拔盘或 UAC 取消；也未穷尽硬件和文件系统状态。

实时卷只能核对设备身份，不能宣称源字节始终不变。结果只适用于登记的独立目标，不能解释为对其他 U 盘的普遍恢复率。既有便携包保持冻结；本页新增测试工具属于当前源码。

同一种文件系统重新格式化、且现有身份字段均未变化时，本轮检查仍无法识别。原路径匹配统计核对报告中的原始路径证据；实际导出路径继续执行安全编码、过长名称缩短和冲突消解，原名保留在恢复报告中。
