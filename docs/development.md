# 拾回 0.3.0rc2 开发说明

第 42 轮集中收尾的七项修复、回归与新包验收统一见[软件收尾记录](milestones/42-comprehensive-software-closeout.md)。`tools/benchmark_preview_zip.py` 对照 ZIP 预览预算，`tools/benchmark_ntfs_log_batch.py` 对照同次日志批量导出的重复验证工作；各工具参数见 `--help`。下载器使用独占临时文件并清理自身失败产物，既有及并发缓存不被覆盖。`--full-release` 将报告中的缩放、FAT32 布局及稳定性工作量与本次请求逐项核对。

只读采集的连续成功区间合并、格式 1 断点兼容及分区/JPEG/exFAT 边界修复见[第 41 轮记录](milestones/41-acquisition-and-parser-boundaries.md)。摘要只在目标写入和同步成功后更新，续采先校验全部已完成数据；坏区分段上限继续保留。

目录断点合并写入与 Windows 保留设备名保护见[第 40 轮记录](milestones/40-metadata-checkpoint-and-windows-names.md)。`tools/benchmark_metadata_journal.py --output <新文件路径>` 对照固定 Git 实现，核对候选、目录顺序及最终断点字节；使用合成列表和真实断点写入，不包含 TSK 执行或磁盘读取。

文档预览的按需文字摘录、部件校验及协作取消见[第 39 轮记录](milestones/39-document-preview-optimization.md)。`tools/benchmark_document_preview.py --output <新文件路径>` 对照固定 Git 实现，分别记录完整文档计算和文字摘录阶段；不包含恢复读取或 Qt 绘制。

FAT32 全零分配表块优化与哈希/结果核验的协作取消见[第 38 轮记录](milestones/38-fat32-bitmap-and-cancellation.md)。`tools/benchmark_fat32_bitmap.py --output <新文件路径>` 对照固定 Git 实现，核对位图和读取轨迹；仅测量内存内映射，磁盘读取范围保持不变。

PNG 碎片重组的局部位图查询与有界提示检查见[第 37 轮优化](milestones/37-png-search-window-optimization.md)。`tools/benchmark_png_search.py --output <新文件路径>` 对照固定 Git 实现，核对候选、读取预算及完整读取轨迹；仅测量内存内计算。

后续源码将旧日志数据范围查询改为批量位图遍历，并补齐 PNG/JPEG 短写保护。新基准入口为 `tools/benchmark_log_ranges.py --output <新文件路径>`；范围、回归和与现有包的区别见[日志范围查询与图片导出优化](milestones/36-log-range-and-output-optimization.md)。

2026-11-06 全仓扫描后的旧日志目录索引复用、JPEG 局部位图遍历和短写保护见[代码审查与扫描优化](milestones/35-code-audit-and-scan-optimization.md)。`tools/benchmark_scan_hotspots.py --output <新文件路径>` 比较固定 Git 基线与当前源码的路径解析、位图查询；这些是内存计算基准，不代表整盘恢复速度。

预览尺寸适配、完整名称复制、循环稳定性和 Windows 打包门禁见[预览与稳定性交付记录](milestones/33-preview-stability-delivery.md)。`tools/run_desktop_soak.py` 在同一 Windows 进程中反复载入、选择、预览、取消和清空；`tools/run_package_acceptance.py` 从新 ZIP 解压独立副本后运行自己的 Python/Qt、严格套件及 PE 依赖检查。GitHub Actions 的 `windows-package` job 依赖源码回归通过，并调用同一打包验收入口；本地结果不代表远端 job 已执行。

2026-10-29 的部分结果批量选择、收窄搜索、紧凑只读行号表、目录排序缓存共享和后台图片解码见 [本轮优化与重打包](milestones/32-desktop-optimization-package.md)。新增 `benchmark_incremental_filter.py`、`benchmark_preview_image.py`、`benchmark_desktop_memory.py` 分别记录完整交互、实际图片渲染和 Windows 整进程内存的前后对照。

空闲空间位图遍历和结果页批量更新的实现、前后基准与源码验收见 [2026-10-28 优化记录](milestones/29-bitmap-and-result-optimization.md)。对应工具为 `tools/benchmark_free_runs.py` 和 `tools/benchmark_result_updates.py`。

后续的大列表后台整理、搜索合并及 JPEG 内存优化见 [列表响应与 JPEG 内存记录](milestones/30-result-responsiveness-and-jpeg-memory.md)，对应基准入口为 `tools/benchmark_desktop_responsiveness.py` 和 `tools/benchmark_jpeg_memory.py`。

当前桌面使用 `result_proxy.py` 批量计算固定排序模式的行号映射，原 `CandidateFilter` 保留一般 Qt 配置支持。初始筛选、排序、对象生命周期和新版搜索阈值的实现与验证集中见 [结果映射优化](milestones/31-result-mapping-optimization.md)。当前版本的端到端结果列表对比使用 `benchmark_desktop_responsiveness.py`；`benchmark_result_updates.py` 对应第 29 轮冻结的同步载入版本，不适用于后续后台载入流程。

2026-10-28 的 FAT12/16、FAT32 备用引导和 PNG 两片段开发入口、边界及真实引擎命令集中见 [FAT 扩展记录](milestones/27-fat-extensions.md)。新增 CLI `scan --reassemble-png` 会同时启用 PNG 深扫；会话保存该选项，续扫不得变更。包内 `validation/run_fat_extensions_acceptance.py --installed-runtime` 验收实际随包模块及工具。

核心支持 NTFS / 标准 exFAT / FAT12 / FAT16 / FAT32 镜像及 Windows 卷入口，桌面采用 PySide6 / Qt Widgets，元数据读取由独立 TSK 4.15.0 进程提供；FAT32 辅助进程复用同一文件系统句柄，避免逐目录重建孤立记录缓存。FAT32 支持元数据恢复及镜像内容深扫；[元数据实现及合成负例](milestones/22-fat32-recovery.md)、[实盘与此前包证据](milestones/23-fat32-usb-portable-package.md)、[镜像内容深扫](milestones/24-fat32-image-content-recovery.md)分别记录。JPEG 解析、只读采集、FAT32 分配位图和进度记录使用 Python 标准库，无新增核心依赖；桌面增加 PySide6-Essentials。自己的代码采用 MIT，第三方组件单独按其许可使用，见[第三方声明](../THIRD_PARTY_NOTICES.md)。

## 本机桌面开发

使用 Python 3.11–3.13，并准备同版本的 `fls` 和 `icat`：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[desktop,test,audit]'
PYTHONPATH=src .venv/bin/python -B -m recovery_desktop --tsk-bin /absolute/path/tsk/bin
```

Windows 开发环境使用 `.venv\Scripts\python.exe`。便携包用户直接运行 `Start-ShiHui.cmd`，无需以上步骤。`RECOVERY_TSK_BIN` 可指定工具目录；打包启动器自动设置它。

循环稳定性验收在原生 Windows Qt 平台运行，不访问真实设备。工具单独记录 8 秒可见窗口初始化，再执行预热轮次和测量轮次；同时检查全部工作阶段的资源上限、清空后的持续增长和 Worker 零残留。采样逐轮落到同名 `.cycles.jsonl`，避免测量对象长期持有内存；最终 JSON 校验并包含完整采样。两份证据都必须使用新路径。示例的 100 轮均使用同一个进程：

```powershell
.\.venv\Scripts\python.exe -B tools/run_desktop_soak.py --count 100000 --cycles 100 --warmup 3 --output artifacts/desktop-soak-new.json
```

包模式用待验收包的 `runtime\python.exe` 执行上述工具，并增加 `--package <已解压包目录>`。报告区分初始化、每轮资源样本和进程生命周期峰值；只有达到记录的增长条件或资源预算才判失败，有限轮数通过不证明不存在任意微小或长期泄漏。

完整打包门禁使用构建报告中的 ZIP 和 SHA-256，以及同一次源码严格回归的测试数。先安装项目的 `audit` extra；所有输出路径必须尚不存在：

```powershell
$sourceGate = Get-Content -Raw -LiteralPath artifacts/source-new/tests.json | ConvertFrom-Json
$bundleGate = Get-Content -Raw -LiteralPath artifacts/build-new.json | ConvertFrom-Json
.\.venv\Scripts\python.exe -B tools/run_package_acceptance.py --archive $bundleGate.package --output artifacts/package-new --expected-tests $sourceGate.tests_run --expected-sha256 $bundleGate.sha256
```

验收运行期间冻结 `src/`、`tools/` 和 `tests/`。工具使用仓库的测试与夹具，应用和 Qt 来自新解压包；Windows 严格套件需要能创建测试符号链接的权限，权限不足时保留失败或跳过状态，不自动修改系统配置。包启动检查、测试和 PE 审计全部成功、包前后摘要不变，才写入 `status=passed`。CI 的测试 ZIP 作为 Actions 产物保存，不自动发布 GitHub Release。

Windows FAT32 完整扫描优先使用与 `fls.exe` 同目录、版本一致的 `fat32-scan.exe`。新便携包自带此程序；独立开发环境的构建方法和协议见仓库中的 `tools/native/README.md`，包内副本位于 `native/README.md`。增强程序通过 `fat32-recovery-v3` 能力协商，也用于 FAT32 预览与内容导出，支持残留簇链、活动 FAT1 和最大 512 KiB 簇。没有增强程序时普通旧布局保留原工具路径，特殊布局在创建扫描目录前拒绝。能力标识纳入后端身份，不同引擎的扫描记录不能混用；升级后应重新扫描，原记录仍可用对应旧包处理。NTFS/exFAT/FAT12/16 不使用此程序。[增强范围和独立门禁](milestones/26-fat32-enhanced-recovery.md)

PowerShell 开发环境可使用以下命令，TSK 目录替换为本机实际位置：

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[desktop,test,audit]'
.\.venv\Scripts\python.exe -B -m recovery_desktop --tsk-bin C:\Tools\sleuthkit-4.15.0-win32\bin
```

`src/recovery_core` 包含分区探测、扫描/导出、回收站关联、只读卷访问、预览、原件校验及隔离样本的分阶段验收。`src/recovery_desktop` 包含实际窗口、可筛选的候选模型和 QThread 任务。工作线程报告进度，合作式取消传播到哈希循环和子进程执行器。

## CLI

CLI 的扫描命令限定 raw 镜像，真实卷扫描通过桌面入口提供。

```sh
export PYTHONPATH="$PWD/src"
python3 -B -m recovery_core doctor --tsk-bin /path/to/tsk/bin
python3 -B -m recovery_core scan /path/to/disk.img --offset 2048 --output /path/to/scan-01 --tsk-bin /path/to/tsk/bin
python3 -B -m recovery_core recover /path/to/scan-01 --destination /path/to/recovered-01 --tsk-bin /path/to/tsk/bin
python3 -B -m recovery_core verify /path/to/recovered-01 --manifest /path/to/targets.manifest.json --output /path/to/verification-01.json
python3 -B -m recovery_core validate-fixture /path/to/ntfs-fixture-ID --output /path/to/validated-01 --tsk-bin /path/to/tsk/bin
```

偏移必须替换为实际文件系统起始扇区，分区镜像通常为 0。扇区大小默认 512，可使用 `--sector-size`。桌面自动读取布局。新建扫描、采集、导出需要新目录且父目录已存在；续接只接受本程序生成的进度目录。

`recover --id <候选ID>` 可以重复，限定目标。CLI 默认单文件上限 1 GiB，可用 `--max-file-bytes` 改变；桌面不采用该默认上限，没有收费额度。实际导出受空间、源文件状态及目标文件系统约束。

FAT32 使用同一 `scan / recover / resume-scan` 命令，无需 `--filesystem`。类型由 BPB 几何和数据簇数确认，不依赖 FAT32 文本标签；检查卷长度、FAT 容量、根簇及活动 FAT。元数据候选方法为 `fat32_metadata`、记录号为数字；名称证据记为 `fat32_directory_entry_unverified`，任一路径分量以下划线开头时保守记为 `fat32_name_incomplete` 并清空 `original_path`。预览和导出保留观察路径及警告。FAT32 镜像可启用 `--deep-png --deep-jpeg --deep-office`，JPEG 重组须与 `--deep-jpeg` 同用；`--deep-log` 仍在创建扫描目录前拒绝。实时卷仍不可内容深扫或续扫，应先采集镜像。FAT32 内容深扫及续扫使用 2026-10-27 内容版包或更新源码；2026-10-26 FAT32 包只支持元数据流程，旧 R4 包不支持 FAT32。

`scan --deep-png` 额外扫描所选 NTFS / exFAT / FAT12 / FAT16 / FAT32 分区的未分配空间，`validate-fixture --deep-png` 在其 NTFS/exFAT 各阶段使用同一选项。默认仍只扫描删除记录。核心 `carving.py` 根据 NTFS `$Bitmap`、exFAT 分配位图或 FAT12/16/32 的 FAT 项找到连续未分配范围，只以 PNG 签名、块长度、关键块顺序、IHDR 字段、CRC 和 IEND 判断边界；不读取原件清单或推断原名。内容深度扫描不接受实时卷。FAT32 的保守分配策略与独立样本入口见[内容恢复里程碑](milestones/24-fat32-image-content-recovery.md)。

`scan --deep-office` 在所选镜像分区的未分配空间查找连续 DOCX/XLSX。`office.py` 处理空闲区、跨块签名、候选和扫描断点，`ooxml.py` 使用标准库核对 ZIP/OPC 结构；不新增核心依赖。预览与导出重新验证范围、分配状态、结构、类型及 SHA-256，候选仍为 `exported_unverified`。格式边界、资源限制、独立文档验收命令集中维护于 [Office 内容扫描](milestones/18-office-content-recovery.md)。本轮 office 便携包包含该能力，构建后的验收单独记录于 [Office 增强包](milestones/19-office-portable-package.md)。

`validate-fixture` 接收 `New-RecoveryFixture.ps1` 生成的完整目录，先核对删除前原件和阶段镜像/清单，再逐阶段扫描、导出、验证。NTFS 为四阶段，可附加第五个写入阶段；exFAT 为删除前、直接删除后两阶段。输出在样本目录之外，几何参数自动核对；内容及路径全部匹配才退出 0。[Windows 自动生成与验收方法](windows-testing.md)

## 扩展功能 CLI 与进度格式

```powershell
.\.venv\Scripts\python.exe -B -m recovery_core scan D:\fixtures\disk.img --offset 128 --deep-jpeg --reassemble-jpeg --output D:\results\scan-new --tsk-bin D:\Tools\tsk\bin
.\.venv\Scripts\python.exe -B -m recovery_core resume-scan D:\results\scan-new --tsk-bin D:\Tools\tsk\bin
.\.venv\Scripts\python.exe -B -m recovery_core acquire --file D:\fixtures\disk.img --output D:\results\image-new --retries 1 --timeout 30
.\.venv\Scripts\python.exe -B -m recovery_core resume-acquire D:\results\image-new
```

设备采集可将 `--file` 换成 `--volume E:` 或 `--disk <核对过的磁盘编号>`，需要管理员权限以及另一物理盘上的程序和目标。单次读取由隐藏子进程以 `rb` 执行；超时、取消会结束并回收子进程。先完成大块正常读取，再按 64 KiB / 4 KiB / 逻辑扇区缩小失败范围，额外重试 0–10 次。`--block-bytes` 默认为 16 MiB，上限 64 MiB，必须扇区对齐。

`acquisition.json` 的 `ranges` 连续覆盖源大小，状态为 `good / bad / pending`；good 区域保存 SHA-256，最终 bad 区域用零占位。文件写入并 fsync 后，才原子发布进度；重启会核对源身份、目标 inode/尺寸及 good 区域摘要。文件源核对路径、inode、设备、大小及 mtime；设备源核对磁盘身份和布局，不证明活动源内容未变。目录锁防止并发续采。范围记录最多 200,000 项，JSON 最多 64 MiB。采集退出码：完整 0、含坏区 1、失败 2、取消 130。

`scan-progress.json` 记录软件/TSK 版本、完整镜像摘要、选项及各阶段状态。元数据保存已访问目录与剩余队列；PNG/JPEG/Office 每个扫描块保存游标、候选及资源预算；已完成阶段直接复用。重启需要版本、源路径和 SHA-256 一致。此前 rc2 的旧选项集合仍被接受，缺少 `deep_office` 等同关闭；含 Office 阶段却未启用该选项的断点拒绝续扫。NTFS 日志按阶段重新执行，实时卷不续扫。写入临时文件后原子替换，失败保留之前进度；最终 `session.json` 也先完整写入并同步，再以不覆盖模式原子发布，发布失败可从已完成阶段续接。Windows 使用拒绝覆盖的 rename；POSIX 使用硬链接发布，扫描记录目录须位于支持硬链接的文件系统，不支持时明确失败并保留进度。

`jpeg.py` 校验 SOI/EOI、量化表、Huffman 表、扫描头、尺寸和采样；基线顺序 DCT 消耗精确数量的块与熵数据，并检查填充和重启标记。渐进式仅检查标记、表与扫描顺序，标为 `progressive_markers`。连续 JPEG 上限 64 MiB / 4000 万像素；基线重组上限 8 MiB，最多 32 个物理顺序空闲段，或前 8 个头部簇边界与 ±4 MiB 内最近的 128 个空闲尾部簇。多个有效不同内容则跳过，达到搜索边界会记录。所有重组候选仍为待核对，最多 100,000 次签名尝试，额外读取预算为 max(16 MiB, 分区完整簇空间的两倍)。

JPEG 候选使用 `jpeg_carving`，保留字节区间、内容摘要、检查层级、重组标志，原名/目录为空。预览与导出重新核对全部区间未分配、结构及摘要；不把结构有效当成独立原件验证。exFAT 使用数字记录编号及 `exfat_metadata`，几何校验包括启动区 checksum、FAT/堆边界和分配位图；双 FAT TexFAT 明确拒绝。

## 报告与路径

- `session.json`：来源、几何参数、TSK 版本、候选记录、名称证据、警告与局限。
- `recovery.json`：每个输出路径、字节数、SHA-256、导出/部分/失败/跳过状态，以及来源复核状态。`destination` 记录结果根目录，`saved_path` 相对此目录。目标无法写入报告时，改存扫描目录下新的 `recovery-<随机ID>.json`，返回 `report_path`、`report_warning`；两处都失败则明确报错。
- `verification.json`：重新读取导出字节，按独立原件清单一对一匹配，分别统计内容、名称、目录。
- `fixture-validation.json`：隔离样本各阶段的状态与匹配结果；明确区分不同删除目标数和跨阶段验证次数。

输出为 `files/<安全处理后的原目录>/<文件名>`；保留中文，重名用候选 ID 和必要的递增后缀避让。历史记录中的文件与目录同名时，保留目录结构并给冲突文件加后缀，避免导出顺序导致漏文件。危险、保留或过长的路径片段被编码或缩短，原始记录保存在报告。不把镜像中的绝对路径当作宿主写入路径。没有 `$I` 证据的 `$R` 内容仍可导出，但原名记为未知。

内容候选使用 `recovery_method: png_carving`、空 `inode`、空 `original_path` 和 `path_evidence: content_only`；`carving` 描述镜像绝对字节偏移、扫描时摘要和检查范围。其他候选省略方法时兼容旧的 `ntfs_metadata` 会话。预览和导出共用提取入口，重新核对分区边界、分配位图、PNG 结构、扫描摘要及实际复制摘要；拒绝伪造的原路径、未知方法和越界描述。PNG 保存在 `files/Carved/PNG/`，重复内容不自动合并为同一原文件。

`scan --deep-log` 与 `validate-fixture --deep-log` 启用旧日志恢复，可与 `--deep-png` 同用。候选方法为 `ntfs_log`，描述中保留记录号/序列号、日志证据位置、历史原大小、逻辑偏移、物理区段及摘要。`content_status: fragment` 始终按 `partial` 导出，文件名包含 `.fragment-<偏移>`；验证器读回其字节但排除完整匹配资格。重新打开时从镜像重新推导候选，不能用修改会话来指定任意范围或名称。[支持范围和证据](milestones/07-ntfs-log-recovery.md)

Windows 私有输出目录显式授予当前用户 SID、SYSTEM 和 Administrators 访问权，子目录继承该 ACL；同一用户退出提权后仍可打开文件。Windows TSK 的文本管道按原生 ANSI 代码页严格解码，Unix 保持 UTF-8。本机实测 CP936 的直接删除中文名称；其他语言环境及代码页无法表示的名称仍需验证，不按逐条“猜编码”替换名称。

原件清单格式：

```json
{
  "schema_version": 1,
  "files": [
    {"original_path": "Z:\\Documents\\example.txt", "size": 5, "sha256": "<原件的64位十六进制SHA-256>"}
  ]
}
```

原件清单只给验证器，不提供给扫描引擎。零目标不会显示 100%，一个输出不重复匹配多个目标。预览、解码、长度和哈希存在都不能代替与原件的实际比较。

CLI 退出码：0 为完成（`verify` 还要求全部目标内容匹配且恢复任务完成），1 为文件级未全完成/验证未全匹配，2 为配置或运行失败，130 为取消。

## 来源保护与资源边界

镜像扫描/预览/导出前后比较 SHA-256，适合保持不变的 raw 文件，会增加大镜像耗时。Windows 模式通过只读 PowerShell 查询卷和物理磁盘，读取 `\\.\X:`，核对身份、容量、磁盘 ID。程序、扫描记录、工作目录及目标必须在另一块可确认的本地物理磁盘；重新打开会话后也重新核对。

程序不格式化、修复、锁定、冻结、创建快照或写入源卷。TSK 列表/版本输出与预览保存在内存，回收站索引临时读取使用指定工作目录。启动器禁止字节码写入。Windows 自身仍可能写入活动卷，因此 `live_volume_identity_only` 不等于镜像的 `unchanged` 内容证明。基本 NTFS 卷之外的存储拓扑和真实 Windows 行为仍需验收。

TSK stdout 按预算读取、stderr 最多 1 MiB，同时排空两条管道；超限、超时、取消会终止并回收子进程。完整扫描的组合根列表最多 64 MiB，单目录列表最多 32 MiB，候选最多 100,000；已发现真实目录按记录号去重，已访问与待处理合计最多 100,000，达到预算明确保留未完成状态。可选 exFAT 卷快速范围仍限 2,000 个目录。桌面 FAT12/16/32 卷和 exFAT 卷完整搜索每次 TSK 调用最多 3,600 秒，其他桌面调用为 600 秒，CLI 默认 120 秒可调整。[完整目录遍历与 R4 验收](milestones/21-complete-directory-traversal.md) · [FAT32 实盘超时修复](milestones/23-fat32-usb-portable-package.md)

PNG 以 1 MiB 块搜索、64 KiB 块校验，支持跨读取块边界的签名，但不跨已分配簇拼接。位图上限 64 MiB、单 PNG 上限 256 MiB、块数及签名尝试分别最多 100,000；重复签名解析的总读取预算为分区完整簇字节数的两倍。达到扫描上限报错，不写已完成会话。结构解析不展开图像压缩数据；实际解码由有内存和像素上限的 Qt 预览单独执行。

预览最多读取 32 MiB；Office ZIP 的 XML 每项不超过 2 MiB，最多 12 项，拒绝实体声明。图片限制解码内存与像素数。导出前检查可用空间，实际写入失败按逐文件异常保留结果。取消导出时保留报告，重新导出使用新目录；镜像扫描及采集可使用上述进度续接。

## 可复现验证

```sh
.venv/bin/python -B tools/run_automated_tests.py --output test-results
.venv/bin/python -B tools/run_nist_demo.py --fixture-cache artifacts/fixtures --output artifacts/nist-new --tsk-bin /path/to/tsk/bin
QT_QPA_PLATFORM=offscreen .venv/bin/python -B tools/run_desktop_demo.py --output artifacts/desktop-new --tsk-bin /path/to/tsk/bin
```

覆盖入口需要 `[desktop,test]` 开发依赖，输出每项测试/子用例、日志、JSON 和可浏览的 HTML；新目录不会覆盖之前证据。完整套件包含四阶段验收、Windows 兼容、PNG/JPEG、旧日志、片段、采集/扫描续接、异常处理及界面回归。当前用例数量与覆盖率见[预览与稳定性交付记录](milestones/33-preview-stability-delivery.md)；历史续扫占用基准及权限跳过见[续扫优化验收](milestones/16-resume-lock-optimization.md)，断点快照基准见[快照优化](milestones/15-checkpoint-snapshot-optimization.md)，候选表和 JPEG 去重基准见[此前优化](milestones/14-candidate-memory-and-jpeg-optimization.md)，逐功能检查及参数见[测试矩阵](test-matrix.md)。自动套件与实际 VHD 删除实验分别保存证据。`run_desktop_demo.py` 操作实际 Qt 窗口和工作线程，输出截图、扫描/恢复/校验报告；离屏渲染适用于开发 CI，不等于 Windows 原生窗口或真实磁盘测试。

`tools/run_desktop_acceptance.py` 对独立原件清单和 NTFS / exFAT 镜像执行完整原生窗口验收，通过 `--scale 1 / 1.25 / 1.5 / 2` 分别启动不同缩放的 Qt 进程；不改系统设置。当前源码入口在测试进程中关闭原生 DPI 倍乘，再设置指定比例，并断言实际像素比，避免系统已为 150% 时再次相乘。报告记录 `scale_mode: fixed_test_process_dpr`；真实跨屏切换仍需单独验收。它检查窗口范围、按钮可达、文本/图片预览、恢复内容与原路径、会话重开和取消后的状态。便携包用 `--installed-runtime` 保证测试包内模块；既有包的旧脚本仍保留原行为。[执行方法](milestones/10-software-completion.md)

`tools/run_png_carving_demo.py --image /path/to/image.img --offset 128 --output /path/to/new-output --tsk-bin /path/to/tsk/bin` 使用实际 Qt/TSK 扫描、解码 PNG、导出并重新打开会话。偏移按实际镜像填写，Windows 设置 `QT_QPA_PLATFORM=windows` 可验证原生窗口；工具仅核对导出与扫描时字节一致，删除前原件仍由 `validate-fixture` 独立验证。

`tools/run_ntfs_log_demo.py` 接受同样参数，验证历史文件及片段的扫描、预览、导出和会话重开；其输入需包含至少一个历史候选及片段。报告明确记录片段状态和实际导入模块位置。两个演示工具都支持 `--installed-runtime` 测试实际便携包。

使用便携包的 `runtime/python.exe` 执行该工具时加 `--installed-runtime`，避免工具默认将工作区源码放到导入路径前面。演示报告包含实际核心与桌面模块路径，便于核对测试对象确实是包内代码。

Windows 可用统一入口保存测试日志、环境信息及实际 Qt/TSK 演示结果。先准备 `artifacts` 父目录，将工具路径替换为本机实际位置；每次 `--output` 使用新目录：

```powershell
New-Item -ItemType Directory -Force .\artifacts
.\.venv\Scripts\python.exe -B tools\validate_windows.py --output '.\artifacts\Windows 验证 01' --tsk-bin C:\Tools\sleuthkit-4.15.0-win32\bin --qt-platform windows
```

该入口运行全部单元测试、TSK 启动检查、Windows PowerShell 5.1 语法检查、只读卷枚举，以及 NIST 镜像桌面演示；不创建测试卷或触发 UAC。`--qt-platform windows` 会短暂显示原生窗口，默认 `offscreen`。没有缓存时会下载并校验固定 NIST 样本，解压需要约 1 GiB 空间。输出中的 `tests.json` 逐项记录跳过原因，`validation.json` 汇总步骤结果，`desktop/` 保存截图和恢复证据。失败或超时返回非零退出码，已有输出不会覆盖。

普通用户运行时，符号链接用例可能因权限不足而跳过；2026-09-21 的管理员套件为 359 项，全部通过且无跳过，不代表新增用例也已在管理员环境执行。覆盖入口 `run_automated_tests.py --require-no-skips` 可要求无跳过验收。统一入口中的 `windows_image_workflow_verified` 仅表示镜像流程，`full_windows_acceptance_verified` 保持为 `false`。实际 VHD 实验的组合场景仍为 `incomplete`，不能用自动测试通过覆盖该结果。[该阶段源码记录与边界](milestones/16-resume-lock-optimization.md)

演示使用 NIST DFR-01 镜像，导出 4,296 字节的 `Bunda.txt`，与文档指定的删除后磁盘区域核对。这不是独立删除前原件，也不是普遍恢复率证据。[样本说明](../tests/integration/fixture-source.md)

[Windows 隔离样本脚本](windows-testing.md)已在管理员会话实际生成样本、执行 Shell 清空并自动验收。四阶段目标数为 0、4、4、8；单独元数据恢复匹配数为 0、4、0、4。增加 PNG 扫描后内容为 0、4、1、5；再启用旧日志后内容、原路径均为 0、4、2、6，另有未计入完整匹配的片段，整轮 `incomplete`。[镜像恢复结果](milestones/07-ntfs-log-recovery.md)

`tools/windows/Invoke-LiveVolumeValidation.ps1` 对现有合成样本创建只读 VHD 副本，通过实际“选择磁盘”入口扫描、预览、导出和重开，再与同阶段 raw 镜像和独立原件比较。它还检查同盘输出及卸载后的访问拒绝，最终核对源文件摘要和已有磁盘/分区清单。开发环境直接删除目标匹配 4/4；历史 `ShiHui-0.2.0-volume-validation` 包清空回收站后的普通扫描匹配 4/8，均与相应镜像基线一致。此处 `passed` 指流程和保护检查通过，恢复匹配数单列。[命令与证据](milestones/09-live-volume-validation.md)记录该阶段的虚拟卷范围；后续专用物理 USB 已完成受控删除恢复实验，独立见 [USB 实盘验收](milestones/20-physical-usb-validation.md)和 [R4 全范围验收](milestones/21-complete-directory-traversal.md)，实际拔盘、故障盘等场景仍待覆盖。

## 构建 Windows 便携包

构建后可用统一入口执行全部发布软件检查（需 Windows 开发环境的 `[audit]` 依赖）：

```powershell
$zip = 'dist/ShiHui-local-windows-x64.zip'
$sourceTests = Get-Content -Raw test-results/tests.json | ConvertFrom-Json
if ($sourceTests.status -ne 'passed' -or $sourceTests.skipped.Count -ne 0) { throw 'Source suite must pass without skips' }
$sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash
.venv/Scripts/python.exe -B tools/run_package_acceptance.py --archive $zip --output artifacts/release-new --expected-tests $sourceTests.tests_run --expected-sha256 $sha --full-release
```

`--full-release` 先完成新解压包的完整性、严格测试和 PE 审计，再用包内 Python/Qt/TSK 执行 FAT12/16 十组布局、FAT32 备用引导及 PNG 重组、三组 FAT32 四格式内容恢复、10 万条候选 × 100 轮原生窗口稳定性，以及四档缩放的名称路径详情交互。各步骤保存退出码、日志、报告摘要；缺失/损坏报告、跳过用例、内容或源摘要不符、资源门槛失败均不能通过。输出保留合成镜像及原件以便复核，需要数 GiB 空间；不访问真实介质。不要在验收过程中修改源码、测试或工具。

入口默认每阶段最多 1,200 秒，超时会回收本阶段子进程并失败；已有输出不覆盖。省略该参数仅执行基础包检查，不能称为完整发布软件验收。CI 同样使用完整入口，上传轻量报告、日志和界面截图，不上传临时合成镜像。远端未实际执行时，不能用本地结果代替远端 CI 状态。

当前完整包在 Windows 上构建，需要已安装 Visual Studio C++ Build Tools（x86/x64 工具）和 Windows SDK。构建器以现有 x86 TSK 静态库及官方头文件编译 FAT32 辅助进程；本轮实测 MSVC 19.44、SDK 10.0.26100。Python/Qt 仍使用锁定的 Windows 归档，不能把主机的虚拟环境复制进去。编译器版本与摘要会记录，但未锁定唯一工具链；同字节复现只对已经验证的工具链成立。

下面使用开发构建示例名；已验收交付的完整包名见[桌面指南](desktop-guide.md#启动)。

```powershell
.\.venv\Scripts\python.exe tools\fetch_windows_runtime.py
.\.venv\Scripts\python.exe -B tools\build_windows_bundle.py --output dist\ShiHui-local-windows-x64
.\.venv\Scripts\python.exe tools\audit_windows_pe.py dist\ShiHui-local-windows-x64 --output artifacts\windows-pe-audit.json
.\dist\ShiHui-local-windows-x64\runtime\python.exe -B .\dist\ShiHui-local-windows-x64\check_package.py
```

`tools/runtime-lock.json` 记录版本、来源、长度、SHA-256、选用模块和对应源码。下载器只下载构建依赖，软件恢复过程中不联网。错误归档或 `.incomplete` 文件会保留并报错，检查后移走该文件再重试。

离线构建器核对全部归档，创建新的 `dist` 目录与 ZIP，加入启动器、应用源码、使用说明、隔离样本生成及串联验收脚本、第三方对应源码/许可和逐文件清单。`native/` 包含辅助程序源码、构建脚本及 `fat32-helper-build.json`，后者记录本机构建路径、编译器和输入输出摘要。不含测试镜像、恢复数据或开发虚拟环境。输出已存在时用 `--output` 指定新名称。已发布的原始 0.2.0 包没有本轮新增入口，需要从当前源码重新构建。

`audit_windows_pe.py` 需 `[audit]` 开发依赖，静态核对 PE 位数及导入库。Python/Qt 是 x64，TSK 是单独的 x86 进程，运行库分开放置；此检查不能证明 Windows 动态加载行为。`check_package.py` 在非 Windows 仅核对清单，在 Windows 还实际启动 Qt 和 TSK。

尚未签名，也未完成全部 Windows 实机验收。原始发布包的启动检查记录保留在[历史 Windows 镜像记录](milestones/03-windows-image-validation.md)。已实际运行管理员隔离 VHD 删除实验和只读虚拟卷的设备读取，并修复脚本兼容、中文名称和提权输出目录问题；断连、权限、满盘和 UAC 取消的软件处理已自动验证，物理拔盘和真实安全桌面取消仍待外部环境验收。

包含 PNG 深度扫描的本地包以 `ShiHui-0.2.0-png-recovery-windows-x64` 命名，原始 0.2.0 Release、fixture-validation 和 windows-acceptance 本地包不含新增内容扫描。构建与验收证据见[内容扫描验收记录](milestones/06-png-content-recovery.md)。本轮没有发布新的 GitHub Release。

旧日志功能包 `ShiHui-0.2.0-log-recovery-windows-x64` 新增历史文件与片段恢复。[旧日志验收摘要](milestones/07-ntfs-log-recovery.md)

扩展样本验收包 `ShiHui-0.2.0-validation-windows-x64` 新增 `-Profile expanded -WritePressureMiB 4` 样本生成配置，以及 `Invoke-RecoveryValidation.ps1 -DeepPng -DeepLog` 串联选项。验证器支持追加写入后的第五阶段，并按删除场景和精确字节大小统计目标；该包对两组冻结基本样本和两组独立扩展样本完成实际复验。[结果与证据边界](milestones/08-expanded-fixture-validation.md)

上一轮本地包 `ShiHui-0.2.0-volume-validation-windows-x64` 包含直接卷验收脚本、Python 辅助工具和重新挂载盘符修复。包内 398 个文件清单及 147 个 PE 检查通过，实际包内 Qt/TSK 完成清空回收站阶段的只读虚拟卷验收。该轮 221 项管理员测试无失败、无跳过。[历史验收及包摘要](milestones/09-live-volume-validation.md)

此前候选包为 `ShiHui-0.3.0rc2-windows-x64`，包含 exFAT、JPEG 内容扫描与有界重组、只读采集及扫描续接，并修复坏区零填充短写和损坏断点的处理。359 项管理员测试全部通过，无失败或跳过。包内运行时与发布 ZIP 的最终校验另存到验收材料，不修改已生成的包。rc1 未完成扫描的断点仍需原版本继续，或在 rc2 重新扫描；已完成扫描记录不受此版本限制。2026-10-24 重打包为 `ShiHui-0.3.0rc2-optimized-20261024-windows-x64`，纳入后续源码优化，版本和断点格式保持不变。新包实际验收记录独立保存，不沿用此前管理员测试结果；尚未发布新的 GitHub Release。[重打包及验收](milestones/17-optimized-portable-package.md) · [包交付状态](milestones/12-automated-coverage.md) · [该阶段源码优化](milestones/16-resume-lock-optimization.md)

DOCX/XLSX 增强另打为 `ShiHui-0.3.0rc2-office-20261024-windows-x64`，保留 optimized 包不变。独立 Office 验收工具一并放入 `validation/`，包内运行时验收、摘要及提交关联记录见 [Office 增强包交付](milestones/19-office-portable-package.md)。
