# R6　原生 NTFS、回收站与历史记录验收

**结论**　2026-12-16，[R6](../plans/2026-12-15-rust-rewrite.md) 规定的 [D1 与 P3 NTFS 文件镜像验收](../plans/2026-12-15-rust-acceptance.md)通过。历史对照中的正确内容和原路径均保留。1,000 个小文件的批量导出中位耗时由 51.7178 秒降到 1.7758 秒，加速 29.12 倍。桌面应用未切换后端，未测试实体盘。

## 交付范围

[原生解析器](../../rust/crates/core/src/ntfs/mod.rs)从 R1 的分区只读窗口打开引导扇区、MFT、记录分配表和卷分配位图。按 1 MiB 读取 MFT，核对扇区修复数组、记录号、使用状态、属性长度和有效数据长度。解析 [数据段和属性列表](../../rust/crates/core/src/ntfs/record.rs)时核对扩展记录的双向引用、序列号、簇号差值、重叠及分区边界。驻留数据直接取记录内容，非驻留数据按逻辑顺序输出。显式稀疏段可补零，已占用簇与未初始化尾部形成缺口。

[目录](../../rust/crates/core/src/ntfs/index.rs)使用文件名属性与有效的 `$I30` 索引项，父链最多 64 层。保留已删目录的名称证据，父代次不符、断链、冲突或循环时不宣称原路径。路径检查通过后仅在 Windows 创建私有目录的 API 边界使用长路径形式。验收时发现 308 字符路径创建失败，修正后对实际保存路径和文件内容做了读回检查。未修改 Windows 设置。

[回收站](../../rust/crates/core/src/ntfs/recycle.rs)按同一卷、同一用户 SID 和完整后缀配对 `$I/$R`。验证唯一性、UTF-16 长度、结束符、原始大小与 UTC 时间，保留 7 位小数。配对属于待核对证据。清单保留 `$I`，默认导出跳过这类索引文件，用户显式选择仍可提取。

[历史记录](../../rust/crates/core/src/ntfs/history.rs)只读解析 `$LogFile` 1.1，检查重启区、日志页、跨页数据、事务闭合、回滚、MFT 物理映射和记录代次。为一批候选共建一次历史目录索引，结合当前分配状态计算尚存范围。证据包含记录号、序列号、日志序列号链、原件大小、逻辑偏移、镜像区间和 SHA-256。未向源回放日志。

[命令与会话](../../rust/crates/engine/src/native_ntfs.rs)沿用 R2 SQLite 结构。`ntfs.json` 保存证据与候选关联，不存驻留文件正文。每次重新预览或整批导出都从已校验镜像重建一次候选，核对源身份、检查点、SQLite 和证据文件。提取直接使用内存中重新推导的区间。扫描前后及导出前后各复核源，扫描接导出对普通镜像合计 4 次全量哈希，独立预览仍有 2 次。预览优化归 R8。

对原始 NTFS 卷镜像，Windows 引导消息可能落在 MBR 表项位置。仅当解析出的描述符全部是未知类型且起点超出磁盘、卷长度与末尾备用引导位置吻合、主备引导前 512 字节一致时才解除这类歧义。已知分区类型、扩展分区、保护 MBR、盘内可能的分区或不一致的备份继续拒绝。见[布局测试](../../rust/crates/core/tests/layouts.rs)。

## D1 逐项结果

冻结对照为 `ShiHui-0.3.0rc2-comprehensive-r2-20261106-windows-x64.zip`，SHA-256 为 `a427d7c39f25ffda8a3ddca50b4a31461182fa256a34904ba2b4eaa22dbce627`。核对 ZIP 和解包目录 489 个文件。验收工具（原 `tools/check_rust_ntfs.py`）分开保存旧日志组、独立复刻组、追加写入两组与收尾专项。

**基本组**　128 MiB 分区镜像，起点 LBA 128。独立原件 4/4 字节与路径一致。另测中文文本预览、低于文件长度 1 字节的上限、重名冲突、空文件及未知路径。

**历史 18 阶段**　逐阶段打开同一摘要的镜像，启用 `--deep-log --deep-png`。比较新旧全部输出的原路径、来源、状态、长度、摘要和相同输出的数量。复用冻结包的独立验证器，对每个目标核对内容、文件名、目录和路径是否与历史结果相同，命中后再与原件逐字节比较。下表每格为单组内容命中数、路径命中数和目标总数，两组同类输入分别执行。

| 状态 | 旧日志和独立复刻各一组 | 追加 4 MiB 和 32 MiB 各一组 |
|---|---|---|
| 删除前 | 0、0 / 0 | 0、0 / 0 |
| 直接删除后 | 4、4 / 4 | 26、26 / 26 |
| 移入回收站后 | 2、2 / 4 | 20、20 / 26 |
| 清空回收站后 | 6、6 / 8 | 28、28 / 34 |
| 追加写入后 | 无此阶段 | 2、0 / 34 |

合计 272 个阶段目标，内容匹配 176 次，内容和路径同时匹配 172 次，均与旧版逐目标相同。24 次回收站关联的原路径、删除时间一致。196 份实际输出中，192 份参与完整文件核对，4 份片段单列。两组追加写入后各仅存 2 个连续 PNG，原路径未知。重复阶段包含相同原件，以上计数不能外推真实恢复率。

**收尾版历史专项**　使用 `comprehensive-closeout-20261106-r2/scan-paths/ntfs-log` 独立核对。只开 `--deep-log`，扫描后关闭、按 ID 选择、重开会话批量提取并逐份预览。3 份日志序列号链、范围、摘要与旧记录一致，字节与独立原件相应区间一致。

| 原件 | 逻辑范围，右端不含 | 结果 |
|---|---|---|
| `report.txt` | [0, 16800) | 16,800 字节，全文件匹配 |
| `photo.png` | [0, 52673) | 52,673 字节，全文件匹配 |
| `large-note.txt` | [4096, 15800) | 11,704 字节，缺少头部 4,096 字节，`partial` |

前两份在导出报告中仍标 `exported_unverified`，由外部原件比对确认全等。片段摘要 `d34b766977410760f9abcb3bd17c6790454f8bfc4cd45b0bf712e6254a08f551`，保留片段后缀，整批返回 `partial` 和退出码 1。

**异常与边界**　[自建测试镜像](../../tools/rust_ntfs_fixtures.py)覆盖 7 个预期输出。正确关联 26 字节扩展记录，拒绝伪造反向引用。带负差值的数据段输出 4,103 字节，稀疏文件输出 8,197 字节。有效长度 1,234、声明大小 3,333 的文件只输出 1,234 字节并标为片段。另核对 308 字符路径、失去父链和空文件。

23 组镜像变异通过。损坏的修复数组、错记录号、伪造日志初始化、断链或回滚、错误的 MFT 位置和撤销数据、分区外数据段均不能授权提取。历史数据全部重新分配时不输出对应候选。只占用中间一簇时，`report.txt` 拆为 [0, 8192) 与 [12288, 16800)，不跨缺口拼接。`$I` 或 `$R` 多解、大小不符、时间无效时原路径保持未知。

11 项会话检查通过。涵盖显式导出 `$I`、篡改路径、起点、摘要、日志序列号、区间、SQLite 行、改位图并恢复修改时间、旧预览、等内容替换和候选上限。伪造会话被拒绝时未创建导出目录。

### D0 能力边界

| 类型 | 本次处理 | 证据与限制 |
|---|---|---|
| 驻留、非驻留、目录、回收站和历史记录 | 对照 D1 完整输出 | 上述冻结目标无已知损失 |
| 属性列表、稀疏文件和未初始化尾部 | 普通文件按验证过的段处理 | 有合成样本。未覆盖所有真实卷组合，`$MFT` 本身依赖属性列表时拒绝 |
| NTFS 压缩、EFS 和重解析点文件 | 跳过并保留 `unsupported` 诊断 | 通过标志变异验证拒绝。没有独立原件证明这三类可恢复，保留能力缺口 |
| 命名数据流 | 当前只导出未命名数据流 | 未独立恢复 ADS，不能宣称所有流保留 |
| 历史日志 | 1.1、512 字节扇区、4 KiB 日志页、1 KiB 记录 | 未支持 2.0、历史驻留数据、历史稀疏段与历史扩展列表 |
| 内容搜索 | 为 D1 保留连续未分配 PNG 的签名、结构和 CRC 校验 | 不解码像素，未做碎片组合，统一多格式扫描归 R7 |

读取普通卷最多处理 100 万个 MFT 记录，保留记录按使用长度累计限制 256 MiB，分配位图上限 64 MiB。日志路径另限 MFT 和日志各 64 MiB、10 万条日志、单个历史文件 256 MiB、总历史摘要数据 1 GiB。超出范围的行为为明确拒绝或跳过并记录，未验证大型生产卷。默认批量导出单文件上限 1 GiB，独立预览上限 32 MiB。

## P3　NTFS 千文件批量导出

Windows 11 企业版 26300，i7-13700KF，16 核 24 线程，约 64 GiB，GameTurbo 高性能方案。镜像、会话和输出共用 D 盘 NTFS，NVMe Predator SSD GM7000 4TB，剩余约 1.66 TB。源与目标存在同盘竞争。Rust 1.100.1 MSVC，release 优化、整数溢出检查开启。原生单源同步读取，队列深度 1。未清系统缓存，缓存状态未知。

计时脚本（原 `tools/benchmark_rust_ntfs.py`）使用冻结包解释器及原版 TSK，对照原生 CLI。基于删除前的 Windows 镜像构造原始卷，1,000 个驻留小文件与 R5 的 FAT32 分布一致，共 255,130 字节。输入 SHA-256 为 `0d9eb16d49dd65b0b041ba70f7f94841ee5f28fa9d82db87d6338c81e1ce4072`。每轮退出后在计时外独立读回所有路径、内容及报告摘要，另核对源未变化。排序后输出摘要固定为 `80435ce072c42711b2c3daf14d847363ca17419660ddbae48f9e5f4dbcd021e8`。

首轮预热不计中位数，随后交替先运行 Rust 和先运行旧版。下表单位为秒，箭头前为旧包，后为 Rust。扫描含建档，批量含源复核、证据重建、提取、写入及报告。端到端计时从启动命令到进程退出。

| 轮次 | 扫描 | 批量导出 | 端到端 |
|---|---|---|---|
| 预热 | 0.5176 → 0.1594 | 52.0575 → 1.8430 | 52.7183 → 2.0489 |
| 1 | 3.7486 → 0.1630 | 74.2637 → 1.7592 | 78.2483 → 2.4523 |
| 2 | 0.5265 → 0.1615 | 51.6695 → 1.7871 | 52.3374 → 1.9937 |
| 3 | 0.4588 → 0.1589 | 50.9929 → 1.8681 | 51.5933 → 2.0744 |
| 4 | 0.5030 → 0.1601 | 51.7178 → 1.7969 | 52.3683 → 2.0025 |
| 5 | 1.6245 → 0.1639 | 58.0561 → 1.7758 | 59.8581 → 2.1835 |
| 6 | 0.4566 → 0.1587 | 51.2555 → 1.7736 | 51.8493 → 1.9769 |
| 7 | 0.4970 → 0.1603 | 51.8103 → 1.7620 | 52.4443 → 1.9677 |
| 中位数 | 0.5030 → 0.1603 | 51.7178 → 1.7758 | 52.3683 → 2.0025 |

批量加速 29.12 倍，端到端加速 26.15 倍，均超过 2 倍。首次枚举中位数为旧版 72.64 ms、Rust 1.31 ms。旧版一次递归列出元数据，无后续逐目录调用。Rust 后续的目录索引、名称关联及候选构建合计中位 1.39 ms，扫描 14 个目录，未单独计时每个目录。两端枚举计时边界不同，不能直接比较单目录速度。Rust 扫描结束时的源复核中位 71.19 ms，提交 11.75 ms，导出时重新验证源及推导证据 78.01 ms。

每轮旧包启动 1,005 个子进程。原生代码在一个工作进程内完成目录遍历和批量提取。另用 `r2-qa` 构建独立采样，190 次快照观察到工作进程，无额外子进程，提交 1 次。两个进程均已退出，峰值专用提交量之和约 8.60 MiB，峰值可能不同时发生，快照可能遗漏瞬时进程。具体见 `p3/processes.json`。

这组输入主要衡量大量小文件的逐文件进程开销。未测试 TB 级源、大文件吞吐和真实磁盘恢复率。第 1 和第 5 轮旧版墙钟耗时偏高，均计入统计。部分计时与本机编译、定向测试重叠，未将波动归因于特定任务。即使用最快旧版对最慢 Rust，批量和端到端加速仍均超过 20 倍。

## 复查与复现

本机正式证据目录为 `artifacts/r6-ntfs-20261216-1056/verified/`。只计入该目录的结果，未混入修复长路径前的试跑。`summary.json` 汇总核查及摘要，`environment.json` 记录环境，`d1/acceptance.json` 保留逐阶段和拒绝用例，`d1/` 下分组保存会话、导出及验证清单，`p3/` 存全部原始计时。正式计时和 D1 使用同一 `recovery.exe`，SHA-256 为 `e21cc599e04f72baf0731d442e47b3631ed9c4361b16cdf427766abc52603044`。

格式检查、全目标全功能 Clippy（警告视为错误）和默认构建通过。Debug 和 Release 工作区全功能测试各通过 77 项，各有 1 项需要冻结镜像的测试由 `run_rust_ntfs.py` 单独运行通过。R1 只读回归 64 项通过，未单独跟踪读取请求。R2 会话回归 76 次命令和 9 次中断恢复通过。按 R0 `migration.json` 中阶段为 R6 的测试 ID 执行旧 Python 源码测试，99 项通过、无跳过。旧测试记录基线行为，不等同于 99 项均已迁入 Rust。

补齐测试后再次构建，`rebuild-check.json` 记录机器码段逐字节相同，差异仅为构建时间戳、调试标识和 40 处引用 `ntfs/mod.rs` 的源码行号随测试模块声明顺延两行。用重编译产物重跑完整 D1，核对 `rebuilt-d1/acceptance.json` 与首轮全部结果，去除输出报告自身的路径相关摘要及批次耗时后相同。P3 数值仅引用上文列出摘要的实测产物。

从仓库根目录执行，需要 R0 冻结旧包、镜像、各阶段历史报告与独立原件、项目 Python 和本地 MSVC Rust 离线工具链。使用全新输出目录。`tsk-compare` 是现有过渡命令集的特性开关，原生 NTFS 命令不会调用 TSK。

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$py = (Resolve-Path .venv/Scripts/python.exe).Path
$inv = (Resolve-Path artifacts/r0-inventory-20261216-final/inventory.json).Path
$out = (New-Item -ItemType Directory -Path artifacts/r6-replay).FullName
Push-Location rust
try {
    cargo fmt --all -- --check
    cargo clippy --offline --locked --workspace --all-features --all-targets -- -D warnings
    cargo test --offline --locked --workspace --all-features
    cargo test --offline --locked --workspace --all-features --release
    cargo build --offline --locked --release --features r2-qa --bin recovery
    Copy-Item -LiteralPath target/release/recovery.exe -Destination "$out/qa.exe"
    cargo build --offline --locked --release --features tsk-compare --bin recovery
    Copy-Item -LiteralPath target/release/recovery.exe -Destination "$out/recovery.exe"
} finally {
    Pop-Location
}
& $py -B -X utf8 tools/check_rust_ntfs.py --exe "$out/recovery.exe" --output "$out/d1"
& $py -B -X utf8 tools/benchmark_rust_ntfs.py --exe "$out/recovery.exe" --qa "$out/qa.exe" --output "$out/p3"
& $py -B -X utf8 tools/run_rust_readonly.py --exe "$out/recovery.exe" --inventory $inv --output "$out/readonly"
& $py -B -X utf8 tools/run_rust_sessions.py --exe "$out/recovery.exe" --qa "$out/qa.exe" --output "$out/sessions"
& $py -B -X utf8 tools/run_rust_ntfs.py --output "$out/adapter"
```

日常测试可用 `recovery ntfs IMAGE --offset 128 --output NEW --deep-log`，其中 128 仅适用于上述分区镜像。原始卷从 0 开始。随后用 `query SESSION`、`ntfs-preview SESSION --id ID`、`ntfs-recover SESSION --destination NEW --id ID` 检查指定候选。`--deep-png` 单独开启。

## 结构依据

MFT、记录、属性头和扩展条目分别核对 Microsoft 的 [MFT](https://learn.microsoft.com/en-us/windows/win32/devnotes/master-file-table)、[FILE](https://learn.microsoft.com/en-us/windows/win32/devnotes/file-record-segment-header)、[属性](https://learn.microsoft.com/en-us/windows/win32/devnotes/attribute-record-header)及[属性列表](https://learn.microsoft.com/en-us/windows/win32/devnotes/attribute-list-entry)文档。日志字段参考 [Linux NTFS3 的日志结构](https://raw.githubusercontent.com/torvalds/linux/v6.18/fs/ntfs3/fslog.c)，实际支持范围以本次镜像验收为限。长路径调用核对 [CreateDirectoryW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createdirectoryw) 和 [Windows 路径长度说明](https://learn.microsoft.com/en-us/windows/win32/fileio/maximum-file-path-limitation)。
