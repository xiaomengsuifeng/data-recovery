# FAT32 镜像内容深扫

日期：2026-10-27。首次验收状态：开发及合成镜像功能验收完成；完整套件零失败/错误，但 2 项 Windows 符号链接权限用例跳过，无跳过门槛尚未通过。

后续收尾已在管理员环境完成 723 项零跳过回归，包含这里的两项权限用例；新包与来源校验见[内容深扫便携包](25-fat32-content-portable-package.md)。下文保留首次源码验收的实际结果。

## 范围与判定

FAT32 raw 分区镜像及整盘镜像中的 FAT32 分区可选 PNG、JPEG、DOCX、XLSX 内容扫描，复用现有格式校验器、预览、导出和镜像断点续扫；JPEG 保持既有有界重组范围。本轮只处理镜像，不写入 U 盘，不扩大实时卷、NTFS 日志、FAT12/16、损坏引导和任意碎片恢复的支持范围。

FAT32 数据区的第一簇编号为 2。FAT 项只解释低 28 位，零表示空闲，所有非零状态均排除；根目录起始簇始终排除。启用 FAT 镜像时，对各副本的占用状态取并集，任何副本非零都不视为空闲；关闭镜像时仅支持当前引擎已支持的活动 FAT0。分块只读 FAT 并生成有上限的位图，不依赖 FSInfo 的空闲簇估计，不缓存跨操作的分配状态。

字段依据为 [Microsoft FAT32 1.03 规范](https://www.cs.fsu.edu/~cop4610t/assignments/project3/spec/fatspec.pdf)第 12 页的 `BPB_ExtFlags` 和第 16–18 页的 FAT 项解释。副本占用状态取并集属于本项目的保守扫描策略。保留现有簇大小、FAT 容量和源长度校验，不以损坏或无法读取的 FAT 推断空闲。

内容候选沿用 `png_carving`、`jpeg_carving`、`office_carving`，无原名或原路径；扫描摘要标明 `fat32_unallocated_clusters`，导出为 `exported_unverified`。预览及导出重新读取 FAT 并验证范围、内容结构和摘要，源镜像变化会阻止预览、导出或续扫；仍可打开既有扫描记录查看候选。

自审发现手动 `--offset` 原先只按整镜像长度校验 BPB，可能绕过桌面的分区长度约束。本轮在 FAT32 服务入口及共享内容几何入口统一核对已声明的 MBR/GPT/逻辑分区，卷越过容器或偏移不对应分区起点时拒绝；扫描、续扫、预览和导出均受保护。没有分区表的 raw 镜像仍可指定前缀偏移。同步拒绝声明长度为零的逻辑分区，不把零解释成“无边界”。

旧元数据会话的预览也补上同一校验：回归先证实坏分区表即使对应正确源摘要仍可进入提取后端，修复后在读取内容前拒绝；正常镜像预览和实时卷的既有身份检查保持可用。

## 验收目标

- 分配层：低 28 位、坏簇/保留值、FAT 副本分歧、禁用镜像、根簇、分区偏移、扇区大小、尾簇、截断、取消和资源预算。
- 服务与界面：各格式及组合开关、默认关闭、实时卷及日志限制、内容预览导出、结果重开、逐阶段取消续扫、源变化、伪造描述和候选预算。
- 独立合成样本：目录记录为空，四类独立原件放入空闲簇；已分配、损坏及被占用簇截断的同类型负例不进入内容候选。原件摘要仅交给验证器。
- 真实 TSK 与原生 Windows Qt：raw 与非零分区偏移、512/4096 字节扇区，独立原件内容匹配、原路径未知、源镜像前后摘要一致。
- 完整自动套件与项目覆盖率门槛；保存实际结果，不用合成样本代替物理介质删除实验。

## 本轮结果

最终完整套件执行 **714 项：712 通过、2 跳过、0 失败、0 错误**，4,667 个参数子用例，耗时 59.239 秒。行覆盖率 **92.56%**，分支覆盖率 **85.59%**，高于 88% / 78% 门槛。命令保留 `--require-no-skips`，因此返回 1，报告状态为 `incomplete`，不是全绿验收。[自动测试报告](../../artifacts/fat32-content-suite-final-20261027/tests.json) · [覆盖率明细](../../artifacts/fat32-content-suite-final-20261027/coverage.txt)

两项跳过均为当前非管理员 Windows 环境缺少符号链接创建权限：`test_core.ServiceTests.test_destination_symlink_is_not_reused` 和 `test_verification.VerificationTests.test_file_and_directory_symlinks_are_rejected`。未修改系统设置、自动提权或弱化测试；这两项仍待具备权限的环境补验。

新用例覆盖 FAT 分配策略、四格式服务路径、逐阶段取消续扫、JPEG 两段有界重组、独立负例及分区边界。MBR/GPT 的 512/4096 字节扇区、扩展分区内外层、零长度逻辑分区、错误偏移、旧内容/元数据会话的预览保护均纳入回归；分区模块最终 10 项通过。

冻结源码后使用真实 TSK 4.15.0 重跑以下布局，四条命令均返回 0。[验收汇总及命令、报告摘要](../../artifacts/fat32-content-release-20261027/matrix.json) · [实际命令退出记录](../../artifacts/fat32-content-release-20261027/command-results.json)

| 合成镜像布局 | 实际验收 | 内容与负例结果 |
| --- | --- | --- |
| raw，512 字节扇区 | Windows Qt 原生窗口 | PNG/JPEG/DOCX/XLSX 各 1 份，4/4 内容 SHA-256 匹配，12 个负例排除 |
| MBR，偏移 128 扇区，512 字节扇区 | 核心与真实 TSK | 4/4 内容匹配，12 个负例排除 |
| MBR，偏移 128 扇区，4096 字节扇区 | 核心与真实 TSK | 4/4 内容匹配，12 个负例排除 |
| 既有 FAT32 元数据镜像 | Windows Qt 原生回归 | 8 个候选：5 份完整匹配、1 份部分文件、2 份内容不匹配负例，均符合预期 |

三种内容布局均先确认目录扫描无候选，再由内容扫描找到四份原件；已分配、损坏、被占用簇截断的样本不计入结果。原名、原目录正确数均为 0，导出状态保持 `exported_unverified`，由独立验证器确认内容相同。取消后续扫复用已完成元数据阶段；原生窗口完成格式开关、四类预览、中文文字显示、勾选导出及会话重开，工作线程正常结束。已检查 12 张内容与元数据流程截图。

34 个应用源码及验收工具/夹具文件在四次运行前后摘要一致，镜像和独立原件也未改变；最终再次与当前文件核对一致。运行模块来自当前 `src` 和 `.venv`，不是既有包内源码。上述结果只证明列明的合成镜像流程；未在本轮执行新的物理介质删除实验，也不代表任意碎片或损坏文件都可恢复。

## 可复现命令

在项目根目录执行，每个输出目录必须尚不存在。将 TSK 路径替换为本机工具位置。

```powershell
.\.venv\Scripts\python.exe -B tools/run_automated_tests.py --output artifacts/fat32-content-suite-new --min-lines 88 --min-branches 78 --require-no-skips
.\.venv\Scripts\python.exe -B tools/run_fat32_carving_acceptance.py --output artifacts/fat32-content-raw-new --tsk-bin D:\Tools\tsk\bin
.\.venv\Scripts\python.exe -B tools/run_fat32_carving_acceptance.py --offset 128 --output artifacts/fat32-content-mbr-new --tsk-bin D:\Tools\tsk\bin --no-desktop
.\.venv\Scripts\python.exe -B tools/run_fat32_carving_acceptance.py --offset 128 --sector-size 4096 --output artifacts/fat32-content-4k-new --tsk-bin D:\Tools\tsk\bin --no-desktop
```

默认运行真实 Windows Qt 流程，`--no-desktop` 明确只验证核心。工具自行生成新的合成 FAT32 镜像和独立原件，不接受已有磁盘或设备输入；先由 TSK 完成空目录扫描，再执行内容扫描、取消续接、预览、导出与原件校验。详细报告为输出目录中的 `fat32-carving-acceptance.json`，成功要求四类内容均匹配且所有负例被排除；原路径正确数必须为 0。普通权限环境可能有 Windows 符号链接测试跳过，`--require-no-skips` 会如实失败，不应以取消此门槛冒充无跳过。

## 交付边界

本次首次验收交付源码、自动测试和可复现验收工具，当时未提交 Git、发布或重新打包。用户随后授权的补验、新包和本地 Git 收尾独立记录在[后续交付](25-fat32-content-portable-package.md)；既有 2026-10-26 便携包保持冻结。实盘和旧包证据仍见[此前交付](23-fat32-usb-portable-package.md)。
