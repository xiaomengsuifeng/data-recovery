# 拾回 Rust R3 阶段验收记录

**状态**　2026-12-16 09:26，Windows 11 x64。R3 的 D4 JPEG 子集和 P1 通过，可以进入 R4。固定 NTFS 碎片镜像的 JPEG 搜索中位数为 0.272154 秒。按冻结 R0 计算为 29.86 倍，按本次同机交替运行的旧包计算为 19.20 倍。两者都超过事先确定的 3 倍门槛。

本记录对应[总计划 R3](../plans/2026-12-15-rust-rewrite.md)、[架构设计第 5.3 节](../plans/2026-12-15-rust-architecture.md)和[验收手册 D4、P1](../plans/2026-12-15-rust-acceptance.md)。以下证据路径均相对于本机 `artifacts/r3-jpeg-20261216-0919/`。原始运行目录被 Git 忽略。可用文末命令重建独立证据。

## 逐项验收

| 验收项 | 结果 | 核对依据 |
| --- | --- | --- |
| 冻结 D4 的两个片段 | 通过 | 旧包 `verify` 独立读回每轮导出，再用原件逐字节对照。1/1 内容完全一致，192 × 160，28,181 字节。原路径命中 0/1，保留 `content_only` 和 `exported_unverified`。见 `fragmented-7-7-verified.json`。 |
| 关闭重组 | 通过 | 同一镜像，旧版、朴素 Rust 与默认 Rust 均为零候选。见 `controls.json`、`off-0` 和 `off-7`。 |
| 真实分配位图与搜索量 | 通过 | 逐轮读取 NTFS 的 `$Bitmap`，签名扫描读取 124,817,408 字节，等于独立统计的空闲区总量。搜索与重组总尝试、剩余预算、熵校验请求、歧义和受限次数与旧包一致。见 `profile/case.json`、`fragmented.json`。 |
| 负例和边界 | 通过 | [内核测试](../../rust/crates/core/src/jpeg/tests.rs)覆盖全部截断点、错误填充、Huffman 表、重启序号、零尺寸及超大尺寸、错序、重复物理区间、不同有效尾部、尾部错位、空闲区断开、末尾合法偏移与跨块两种切分。8 MiB 少 1 字节和恰好 8 MiB 均按原件返回，多 1 字节拒绝。 |
| 优化开关 | 通过 | 碎片图的 8 种组合每轮候选、物理区间、内容、受限原因、拒绝分类与字节预算一致。连续图补测所有组合见 `continuous-masks/verified.json`。同内容不同起点分别保留。不同内容的两个有效尾段判歧义并拒绝导出。 |
| 分配和内容变化、资源上限 | 通过 | 重新分配、区间溢出、重叠、等长内容变化、短读、签名洪泛、候选超限或校验预算不足都不会作为完整结果返回。拒绝已有输出目录、伪造位图和尾段参数。详见 `checks/checks.json` 和 `release.log`。 |
| 独立进程取消 | 通过 | 普通对照构建的 8 种组合各运行一次。在累计读取传输量进入 165 至 400 MiB 区间时，向本次工作进程的控制管道发送取消。均返回 `cancelled`，均未创建输出目录。发送到退出为 3.59 至 4.37 ms。该范围只描述本次样本，未测物理盘阻塞。 |
| 变异输入 | 通过 | 复用旧测试种子 20260921，独立生成 512 个变异样本。旧包解析器接受 96 个，拒绝 416 个。普通 Rust 对照构建在真实位图的合成镜像上跑 8 种组合。每种的候选、偏移、区间、摘要和实际内容均与旧版一致。通过语法检查的变异图片仍属于待核对内容。 |
| 回归 | 通过 | `cargo fmt --all --check`、Clippy 全工作区零警告。Debug 和 Release 各通过 45 项，含 16 项 JPEG 内核测试和 1 项 JPEG 命令边界测试。各有 1 项需外部镜像，另由 `run_rust_ntfs.py` 跑基本、同名和名称未知三组，均通过。R0 迁移清单中 R3 对应的 47 项旧测试通过，无跳过。见 `debug.log`、`release.log`、`legacy.log` 和 `ntfs/acceptance.json`。 |

### 冻结样本与独立验证

[历史镜像和原件](../../tools/rust_baseline.py)分别为 `fragmented.img` 和 `original.jpg`。镜像 128 MiB，扇区 512 字节，分区起始 LBA 128。程序只接收镜像、几何参数、工具目录、限制和新输出路径。原件、清单和预期位置只在校验侧使用。

| 对象 | SHA-256 |
| --- | --- |
| 镜像 | `f088b528e6ed81b9ca246ac1f92532209c466786f44393ab66d018835386dd53` |
| 独立原件和实际导出 | `466c7c95a63987491d81789eba32481419cb82e49c2f1917fe81ad3dc5664e95` |
| 计时构建，`r2-qa` | `57fcace17ef81f301500fe42ef2b6aea8f143c9e3e6edad14046c9ba6ce9dfff` |
| 普通对照构建，`tsk-compare` | `60f18b6c2d6985cb6b909708b197b448825cf4ea62506e2190fa081f4666252b` |

扫描完成后核对出的区间为 `[7127040, 4096]`、`[7135232, 24085]`，单位是镜像字节偏移和长度。输出位置 `files/Carved/JPEG/jpeg_00000000006cc000.jpg` 由起点生成。旧包完整 ZIP、489 个包内文件、镜像、清单和原件均在运行前后核验。正式计时的程序单独固定在证据目录，不从构建缓存动态选取。

## 性能口径与数据

同机 Windows 11 企业版 build 26300，i7-13700KF，16 核 24 线程，内存 68,463,710,208 字节。源与输出同在 D 盘 NTFS，沿用 [R0 记录](43-rust-r0-r1.md)的 GM7000 NVMe 环境。运行前剩余 1,661,150,666,752 字节。控制器清单与运行后读取的高性能电源方案见 `environment.json`。未更改系统配置，实际供电及缓存状态未知。未采集控制器级物理读写和 TSK 子进程峰值，读取放大按逻辑请求计算。

Rust 1.100.1 MSVC x64，Release 优化并保留溢出检查。搜索单线程，同一时间只有一个测试任务。客户端与引擎分进程。沿用 `r2-qa` 的进程标识通知来采样，无故障注入。普通对照构建另做 D4、变异、取消和拒绝验收。Python 基准用冻结包自带解释器和 TSK。R0 的 10,000 条候选总额先被元数据占去 4 条，Rust 计时命令同样给 JPEG 9,996 条。

每组首轮单列，之后顺序和逆序交替 7 轮。每轮均启动新进程。`acceptance.json` 保留总判定，`<场景>-<轮次>.json` 含每次命令、退出状态、时长和资源。每个 Rust 输出目录的 `recovery.json` 保留候选、统计、错误和时间拆分。未删除异常轮次。

### P1 与连续图片

从进入 JPEG 搜索计至返回候选和范围摘要。包括卷几何、位图、签名查找、校验和重组。源打开、整镜像复核、导出和外部核验分开记录。加速比按旧版和 Rust 各自中位数相除。

| 场景 | 旧版搜索中位数 | 默认 Rust 搜索中位数 | 比值 |
| --- | ---: | ---: | ---: |
| 碎片镜像，R0 冻结判定 | 8.126919 s | 0.272154 s | 29.86 倍 |
| 同一碎片镜像，本轮旧包 | 5.224311 s | 0.272154 s | 19.20 倍 |
| 连续单图 | 0.133840 s | 0.052351 s | 2.56 倍 |
| 连续 8 图 | 0.170299 s | 0.050804 s | 3.35 倍 |

P1 门槛仅针对固定碎片镜像。R0 单轮旧版在 5.208 至 8.429 秒间，本轮旧包在 5.206 至 5.245 秒间。差异原因未确定，不能只选较大的比值。连续图使用新建的独立镜像副本，保留卷元数据与分配位图。Qt 编码固定种子 619，单图为 1 张基线图，多图为 5 张基线和 3 张渐进式的物理副本，覆盖两个跨块切分点。重复内容不是 8 个不同拍摄来源。

碎片搜索中，默认 Rust 的位图中位 24.92 ms，签名读取 20.97 ms，重组 221.17 ms。重组包含两段校验 120.76 ms。校验读取累计 45.61 ms，与重组计时有重叠。整批逻辑校验读取 265,981,952 字节，基础签名读取放大为 1.00。

客户端启动至引擎握手及进程标识返回中位 26.01 ms。打开和初始源哈希 86.70 ms，扫描后源复核 71.17 ms，导出及读回 32.42 ms，导出后源复核 72.70 ms。源持有只读句柄，导出前重新取位图并复查区间与摘要。

| 场景 | 旧包启动至导出完成 | Rust 启动至导出完成 |
| --- | ---: | ---: |
| 碎片镜像 | 6.314 s | 0.568 s |
| 连续单图 | 1.157 s | 0.350 s |
| 连续 8 图 | 1.512 s | 0.357 s |

端到端时间包含进程启动，不含外部验证。旧包还枚举元数据、保存扫描会话。R3 独立命令仅跑 JPEG 搜索与导出，未持久化扫描进度。端到端数据说明当前各自流程的等待时间，不能用于宣称整个应用同范围提速。

### 优化拆分

`--optimizations` 是三个位的组合。1 为 8 位 Huffman 前缀表，2 为完整熵输入复用，4 为公共解码前缀复用。0 为朴素 Rust。内核在 [entropy.rs](../../rust/crates/core/src/jpeg/entropy.rs) 按完整输入字节和本次扫描的熵起点比较。完整头部绑定尺寸、采样、表、重启间隔和选择器。缓存最多 256 项、累计键数据 8 MiB，单键不超过 256 KiB。前缀只保留最近一次输入的前 256 KiB 及至多 2,048 个完整 MCU 的检查点，包含位缓冲、剩余位数、字节位置、重启序号及 MCU 位置。MCU 是 JPEG 按采样方式组成的最小编码单元。每次搜索独享缓存，任务结束即释放。

| 开关 | 首轮 / 正式中位，ms | 实际解码次数 / 已解码 MCU | 两进程峰值之和，MiB |
| --- | ---: | ---: | ---: |
| 0 | 297.47 / 302.65 | 345 / 22,379 | 25.26 |
| 1 | 302.57 / 297.27 | 345 / 22,379 | 25.25 |
| 2 | 298.97 / 291.87 | 171 / 11,222 | 28.35 |
| 3 | 284.35 / 285.55 | 171 / 11,222 | 28.36 |
| 4 | 271.57 / 270.68 | 345 / 2,323 | 25.30 |
| 5 | 294.31 / 269.33 | 345 / 2,323 | 25.28 |
| 6 | 278.42 / 274.53 | 171 / 2,166 | 29.82 |
| 7 | 267.14 / 272.15 | 171 / 2,166 | 29.77 |

朴素 Rust 已达到 P1。单开公共前缀的作用最大。组合 5 与 7 的时间范围重叠，不能认定 7 最快。暂保留全开 7 作为对照默认值，复用 174 次完整输入，另有 170 次从公共前缀继续，实际解码 MCU 数最少。代价是相对组合 5 多约 4.49 MiB 的峰值专用提交。这里将客户端和引擎各自的峰值相加，不代表同时达到峰值。默认模式启动时对两个进程的采样最多 151 个句柄、9 个线程，另有两次串行位图子进程。旧包在 TSK 初始化后另启 5 个子进程。

### 搜索与拒绝证据

[搜索器](../../rust/crates/core/src/jpeg/search.rs)不改变物理搜索顺序。先验证连续数据，再尝试起点相距最多 32 MiB 的顺序空闲段，最多 32 段。两段搜索保留前 8 个簇边界和最近 128 个空闲尾段起点，范围为前后 4 MiB，右端不含。尾部有效内容允许越过起点窗口。连续输入上限 64 MiB，重组上限 8 MiB，像素上限 4,000 万。

本样本共 1,276 次尝试。连续和顺序各拒绝一次。1,274 次两段组合中，有 931 次数据不足、295 次系数错误、41 次填充错误、6 次熵数据过短和 1 次通过。两条路径合计有 345 次熵校验请求。旧包独立插桩统计同样为 931 次不完整、344 次无效和 1 次有效。插桩运行没有计入 P1。

两次受限必须保留。第一处是可选尾段超过 128 个，第二处是在第 44 个尾段起点处剩余预算不足以执行下一次回读。初始预算 266,199,040 字节，余 217,088 字节，歧义头数为零。此结果不保证所有可能的碎片组合都已穷尽。

## 范围和下一步

本阶段只接受普通 NTFS 镜像。[引擎入口](../../rust/crates/engine/src/jpeg.rs)在 `tsk-compare` 构建中提供 `recovery jpeg IMAGE --output NEW --offset 128 --sector-size 512 --tsk-bin DIR --reassemble-jpeg`。未开启 `--reassemble-jpeg` 时只做连续搜索。[位图读取](../../rust/crates/engine/src/tsk.rs)使用已锁定的 TSK 读取 NTFS 记录 6，不按原件位置取数。默认构建没有启用 TSK。

未改动 SQLite 格式、旧客户端、桌面和历史包。JPEG 会话续扫、预览接入、多文件系统及多格式联合扫描留给后续阶段。渐进式图片只查标记和扫描顺序，碎片重组仅支持基线图片。尚无盲测恢复率结论。下一步 R4 从模拟故障源和普通镜像采集开始，真实设备另行验收。

## 复现

在仓库根目录使用 PowerShell 7.3 或更高版本，沿用 R0 的冻结包、镜像、清单、迁移表和项目虚拟环境。需要已缓存的锁定依赖、Windows x64 MSVC 工具链及可用的 Rust 构建环境。每次选择全新的证据目录。基准脚本（原 `tools/run_rust_jpeg.py`）在碎片镜像上计时全部 8 种组合，连续图计时组合 0 和 7。补充检查（原 `tools/check_rust_jpeg.py`）执行普通构建的变异、取消和失败路径检查。上文连续图全组合对照为另一次补测，不计入 P1。

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONUTF8 = '1'
$env:QT_QPA_PLATFORM = 'offscreen'
if (Test-Path .tmp/rust-tools/msvc/bin/rustc.exe) {
    $env:Path = (Resolve-Path .tmp/rust-tools/msvc/bin).Path + ';' + $env:Path
    $env:CARGO_HOME = (Resolve-Path .tmp/rust-tools/cargo).Path
}
$out = Join-Path (Resolve-Path artifacts).Path ("r3-jpeg-" + [Guid]::NewGuid().ToString('N'))
$work = (New-Item -ItemType Directory -Path (".tmp/r3-check-" + [Guid]::NewGuid().ToString('N'))).FullName
$env:TEMP = $work
$env:TMP = $work
Push-Location rust
try {
    cargo fmt --all --check
    cargo clippy --locked --offline --workspace --all-features --all-targets -- -D warnings
    cargo test --locked --offline --workspace --features r2-qa
    cargo test --locked --offline --workspace --features r2-qa --release
    cargo build --locked --offline --release --features r2-qa
    Copy-Item -LiteralPath target/release/recovery.exe -Destination "$work/qa.exe"
    cargo build --locked --offline --release --features tsk-compare
    Copy-Item -LiteralPath target/release/recovery.exe -Destination "$work/comparison.exe"
    cargo build --locked --offline --release
} finally { Pop-Location }
.venv/Scripts/python.exe -B -X utf8 tools/run_rust_jpeg.py --exe "$work/qa.exe" --output $out
Copy-Item -LiteralPath "$work/comparison.exe" -Destination "$out/comparison.exe"
.venv/Scripts/python.exe -B -X utf8 tools/check_rust_jpeg.py --exe "$out/comparison.exe" --output "$out/checks"
.venv/Scripts/python.exe -B -X utf8 tools/run_rust_ntfs.py --output "$out/ntfs"
$cases = (Get-Content artifacts/r0-inventory-20261216-final/migration.json -Raw | ConvertFrom-Json).cases
$ids = @($cases | Where-Object stage -eq R3 | ForEach-Object id)
if ($ids.Count -ne 47) { throw "Unexpected migration suite" }
$env:PYTHONPATH = 'tests;src;tools'
.venv/Scripts/python.exe -B -X utf8 -m unittest @ids
```
