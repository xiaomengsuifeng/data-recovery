# R4　Windows 只读卷、镜像采集与坏区续采

**状态**　2026-12-16。按[重构总计划 R4](../plans/2026-12-15-rust-rewrite.md)和[验收手册](../plans/2026-12-15-rust-acceptance.md)完成普通文件采集、D5 采集故障、P2 和受限只读 VHD 接口验收。D8 实体设备与整包环境待验，实体盘原始读取入口保持关闭。下一阶段为 R5 原生 FAT 与 exFAT。

本机证据目录为 `artifacts/r4-acquisition-20261216-0935/`，下文证据路径均相对该目录。首组和复测分开保留。`verified/environment.json` 记录本机配置，`verified/p2/initial.json` 记录程序、基准脚本摘要和输入参数，`verified/d5-final/checks.json` 记录每次命令、注入点、计时、退出码和返回结果。证据与临时镜像不进入 Git。

## 逐项结论

| 计划要求 | 结果与证据 |
|---|---|
| 设备发现、物理盘关系和位置保护 | 通过。普通权限发现 3 个本地盘符并返回物理盘号，`raw_access=false`。真实目录句柄与临时目录联接、模拟同盘异分区、多盘卷交集、不完整映射、卷序列号变化均按预期处理。 |
| 只读设备进程、限时与分级重试 | 通过本阶段范围。专用 VHD 进程只读验证卷首及完整虚拟盘。普通镜像每源一个引擎、一个读取线程、一个源句柄、一个在途请求。只对介质错误缩小粒度，换盘和断开停止。 |
| 写入顺序、重启和旧结果保护 | 通过。第 2 块的 4 个强制中断点全部恢复，未登记数据不得复用。超时、短读、无进展、权限、失联、换盘、取消、模拟目标满盘均保留安全进度。旧目录字节不变。 |
| 缺失区间与恢复路径 | 通过。文件头、中、尾及元数据分别缺 512 字节，缺口位置、分类、预览和导出行为一致。真实全零区可读。补采后旧代号失效。完整 NTFS 采集经扫描、中文预览、导出，冻结旧版独立核对 4/4 路径和内容。 |
| 健康采集与 P2 | 通过。8,208 MiB 输入，每轮输出逐字节相同。首组和复测的中位吞吐分别为同机安全复制的 97.66% 与 99.71%，目标 ≥ 80%。 |
| 实物与发布环境 | 待 D8。未读取实体盘原始数据，未测真实坏盘、热拔插、断电、跨控制器或干净系统交付。旧桌面应用、SQLite 表结构及迁移均无变更。 |

## 采集与使用边界

[命令行](../../rust/crates/engine/src/commands.rs)在 `tsk-compare` 对照构建提供以下入口。普通构建不开启 TSK 或采集命令，故障注入另需 `r4-qa`。`devices` 仅查询卷映射。`acquire` 接受普通本地 `.img`、`.raw`、`.dd` 文件，拒绝设备路径、重解析路径和已存在的输出目录。普通文件复制允许源和输出位于同一物理盘。

```text
recovery devices
recovery acquire IMAGE --output NEW [--resume-from PREVIOUS] [--sector-size N] [--timeout SECONDS]
recovery coverage CAPTURE [--generation HASH]
recovery coverage CAPTURE --offset BYTE --length BYTES [--metadata-offset BYTE --metadata-length BYTES] [--generation HASH] [--preview | --destination NEW]
```

[采集调度](../../rust/crates/core/src/capture.rs)先读健康区域，16 MiB 失败块按 1 MiB、64 KiB、4 KiB 至扇区粒度递减，到扇区仍失败再重试一次。文件末尾允许不足一扇区。默认扇区 512 字节，单次读取默认 30 秒，范围 1 至 3,600 秒。[读取线程](../../rust/crates/engine/src/acquisition/reader.rs)在超时或取消时请求 [CancelSynchronousIo](https://learn.microsoft.com/en-us/windows/win32/api/ioapiset/nf-ioapiset-cancelsynchronousio)，缓冲区归读取线程持有。测试覆盖挂起模拟，未对阻塞驱动的取消时限作保证。

[采集引擎](../../rust/crates/engine/src/acquisition/mod.rs)先写 `image.r4` 并同步落盘，再把区间、摘要和上条记录的链式校验结果同步写入 [`ranges.r4log`](../../rust/crates/engine/src/acquisition/journal.rs)，最后通知客户端。未写完的尾行不构成提交，已完成记录校验失败则拒绝。最终逐段回读并计算全文件 SHA-256，写封存记录和 `acquisition-r4.json` 摘要。封存只说明数据和缺口均已登记，仍须看 `bad` 和 `pending`。日志最多 256 MiB，区间最多 100 万条，碎片密集时可先触达上限。

续采必须新建目录，需留出另一份镜像空间。先比对路径、长度、扇区、Windows 卷与文件标识、创建时间、写入时间和变更时间，再逐段比对旧镜像、当前源与已登记摘要。复核通过才创建新输出，复制已验证的数据并重试缺口，保留上代摘要。`stats.reads` 统计新采集请求，前置复核会额外读取已登记的源和旧输出。该策略优先保证一致性，续采开销随已完成字节增加。

`coverage` 无区间时核对已登记数据、坏区占位，若已封存还核对全镜像摘要。显式区间按字节计算，单次内容最多 64 MiB，缺口返回总数和前 512 项。依赖完整时允许预览前 512 字节或导出待核对的 `content.bin` 与 `range.json`，路径证据始终未知。可传 `--generation` 拒绝使用旧代号。

[NTFS 会话](../../rust/crates/engine/src/ntfs.rs)把采集代号写入 R2 的可选配置项。TSK 无法完整列出元数据依赖，`scan` 和 `jpeg` 对未封存或有缺口的镜像返回部分结果及缺口，不生成推测候选。完整采集可将 `CAPTURE/image.r4` 交给扫描入口。请连同日志保留整个目录。目录中存在 `ranges.r4log` 时普通镜像入口拒绝就地改名绕过。单独复制数据文件到其他目录并丢弃日志会失去缺口证据，裸字节无法重建这些信息。

## Windows 设备接口

[平台层](../../rust/crates/platform/src/disks.rs)从固定句柄解析卷 GUID、序列号与[卷所在物理盘区间](https://learn.microsoft.com/en-us/windows/win32/api/winioctl/ni-winioctl-ioctl_volume_get_volume_disk_extents)。每个检查点对程序、引擎、工作区、临时目录、数据库和输出父目录去重并固定路径，任一物理盘号相交或映射不明即拒绝。复核时重新解析，比较源和目标快照。测试用同一程序文件与目录代表 6 个角色，确认只检查两个唯一路径。模拟卷跨两个磁盘，与不同偏移的另一分区共享其中一盘时仍判冲突。真实目录联接未写入目标。

经本次单独授权，仅执行一次 UAC。用[固定样本生成器](../../tools/make_rust_vhd.py)创建 MBR 与 FAT16 分区的 34 MiB 固定 VHD。[专用测试进程](../../rust/crates/engine/examples/r4_vhd.rs)无参数，不接收任意设备名，无导出和会话写入。先核对同目录 VHD 的固定 SHA-256，再[按只读、无盘符方式挂载](https://learn.microsoft.com/en-us/windows/win32/api/virtdisk/ne-virtdisk-attach_virtual_disk_flag)，没有启用永久挂载。[设备读适配](../../rust/crates/platform/src/vhd.rs)核对句柄返回的设备号、长度和唯一分区区间 [1 MiB, 34 MiB)，检查未分配盘符，拒绝非对齐与越界请求。

2026-12-16 09:47:46 开始，09:47:47 结束。卷首 1 MiB 两次内容相同，虚拟整盘经调度器 3 次读取，仅在内存计算 SHA-256，结果为 `7eaa4bad0f1e77e55143614f7066247e913da680639da5888802b6837d619a3c`。`vhd.json` 记录进程退出码 0、前后均未挂载、VHD 文件摘要不变。只验证只读设备接口，未运行提权写镜像工作流。

挂载测试后将卷区间的 `chunks_exact` 遍历改为定长 `as_chunks` 遍历。已挂载版本的探针摘要以 `vhd.json` 为准，重编译的探针字节不同，未再次挂载。对当前实现补测 1 至 256 条映射的完整输入、额外容量和截断 1 字节，另用真实本地句柄核对映射及拦截结果，见 `verified/platform-debug.log` 与 `verified/platform-release.log`。

## D5 与回归

故障脚本（原 `tools/check_rust_acquisition.py`）种子 971612。`verified/d5-final/checks.json` 中 117 次 CLI 调用的退出码、状态和返回值均符合预期。限时注入、读写异常、修改和强制终止仅作用于测试副本与测试进程。

| 场景 | 实测结果 |
|---|---|
| 写入第 2 块前、短写后、数据落盘但登记前 | 进程被外部终止。三次重开都只认第 1 块 16 MiB。 |
| 第 2 块登记后、通知前 | 重开认 32 MiB，尾部 517 字节待采。四种情况均新建目录续采，逐字节等于源，旧结果摘要不变。 |
| 超时与取消 | 读取线程模拟挂起 10 秒，设置 1 秒超时，命令约 1.338 秒返回。真实进程间取消在首块落盘后发出，约 3.12 毫秒返回，重启复用 16 MiB。 |
| 短读、零进展、失联、权限不足、换盘、取消与目标满盘注入 | 保留首块，坏区数为零，其余均待采。跨边界取 12 字节时准确报告缺 8 字节，未创建导出目录。恢复后摘要一致。 |
| 校验失败 | 源路径或扇区变化、保持长度和修改时间的内容变化、已登记数据或日志损坏均拒绝。覆盖已有目录、非法参数、越界、空源和原始设备路径拒绝，单字节末扇区可采。 |

对 65,665 字节样本，在 [4096, 12288) 内容的 4096、8192、11776 及元数据 1024 各注入一次持续介质错误。每例有效 65,153 字节，精确缺 512 字节。29 次逻辑请求中 6 次失败，总请求 267,139 字节，重试 201,474 字节。无效依赖不返回预览、内容摘要或导出文件。另验真实的 512 字节全零区和无关完整区可用。故障撤销后，已登记有效区复核之外只补读 512 字节，旧代号被拒绝。

完整采集的 D1 样本由冻结包独立验证，见 `verified/d5-final/verification.json`。修改末尾无关块后，起始 128 字节仍可获得局部核验结论，整盘核验、既有会话预览与导出全部拒绝。独立 NTFS 基本、重名、路径未知三组结果在 `verified/ntfs/acceptance.json`。

Rust 工作区格式和 Clippy 检查通过，Debug、Release 各 53 项通过。各有 1 项需外部 NTFS 样本的测试按设计忽略，已在上面的三组独立运行。追加卷区间测试后单独重跑平台层，两个构建各 4 项通过。R2 会话 76 次调用与 9 个中断点通过，R3 的 8 次取消和 512 个变异样本通过，其中有效 96、拒绝 416。见 `verified/r2/acceptance.json` 与 `verified/r3/checks.json`。

`legacy.log` 记录 R0 指定的 74 项 R4 迁移用例全部通过。`fat32.json` 记录冻结 FAT32 原生工具 15 项读取用例和 36 项对齐及错误保持自测。该组复用旧工具验证行为基线，Rust 原生 FAT 恢复留给 R5。

## P2　健康文件采集吞吐

Windows 11 企业版 26300，i7-13700KF，24 个逻辑处理器，约 64 GiB 内存，Rust 1.100.1 Release。源与目标都在 D 盘 NTFS，同一块 Predator GM7000 4 TB NVMe，逻辑与物理扇区均为 512 字节。复测开始空闲 1,660,587,999,232 字节。电源计划为 GameTurbo 高性能，未改电源或缓存设置。系统控制器列表见环境记录，未单独确认供电状态或采集物理设备计数，缓存状态未知。

基准脚本（原 `tools/run_rust_acquisition.py`）使用种子 20261216，生成 513 个 16 MiB 块，随机载荷首 8 字节逐块写入序号，共 8,606,711,808 字节。源 SHA-256 为 `1f1d04b1491bdf12ccde4e1180c65fc2fa017b660fb48930c82764eea50e6249`。[独立复制基准](../../rust/crates/engine/examples/r4_copy.rs)与采集均逐块计算 SHA-256、同步数据、回读比较各块并计算整份输出摘要。采集另含进程启动、日志同步、通知、最终报告与退出。两端均计命令启动至退出，计时外再逐字节比较并确认源未变。

每格为安全复制 / Rust 采集，单位为秒。首次单列，之后交替顺序执行 3 轮。首组第 1 轮只有 78.95%，保留该轮并在加强缺口核对和同目录改名拦截后用同一条件完整复测，两个构建各自判定。

| 轮次 | 首组 | 复测 |
|---|---|---|
| 首次 | 19.591863 / 20.063384 | 16.447739 / 17.662653 |
| 1 | 16.286769 / 20.629793 | 16.878503 / 16.684332 |
| 2 | 16.342193 / 16.734381 | 16.385009 / 17.886654 |
| 3 | 16.424271 / 16.654872 | 16.987667 / 16.928439 |
| 中位耗时 | 16.342193 / 16.734381 | 16.878503 / 16.928439 |
| 中位吞吐 MiB/s | 502.26 / 490.49 | 486.30 / 484.86 |
| 吞吐比 | 97.66% | 99.71% |

复测正式轮采集范围 16.684332 至 17.886654 秒。打开中位 0.0057 秒，复制 8.9286 秒，其中写入、摘要及同步 7.2069 秒，登记 0.2136 秒。最终回读校验 7.8655 秒。各阶段分别取中位数。独立顺序读、写参考分别为 6,730.40 与 3,004.90 MiB/s，受系统缓存和测试方法影响，仅作同机参考。

两组原始数据见 `p2/acceptance.json` 与 `verified/p2/acceptance.json`。复测另以 QA 构建采样，`verified/p2/probe.json` 记录客户端和单个引擎、513 次提交、无逐块解释器，启动采样共 150 个句柄和 10 个线程，两个进程峰值专用提交内存之和约 18.24 MiB，引擎已退出。该采样不计入正式轮次。

## 复现

在仓库根目录使用 PowerShell 7.3 或更高版本、Windows x64 MSVC、已缓存的 Rust 锁定依赖、项目虚拟环境和 R0 冻结材料。下列命令仅执行普通权限测试。每次使用全新证据目录。P2 要求项目盘可用空间超过 24 GiB，含源、正式轮、预热、资源采样和顺序写参考，单组累计写入约 88 GiB 临时数据。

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
$id = [Guid]::NewGuid().ToString('N')
$out = (New-Item -ItemType Directory -Path "artifacts/r4-$id").FullName
$work = (New-Item -ItemType Directory -Path ".tmp/r4-$id").FullName
$env:TEMP = $work
$env:TMP = $work
Push-Location rust
try {
    cargo fmt --all --check
    cargo clippy --locked --offline --workspace --all-features --all-targets -- -D warnings
    cargo test --locked --offline --workspace --all-features
    cargo test --locked --offline --workspace --all-features --release
    cargo build --locked --offline --release --features r4-qa --bin recovery --example r4_copy
    Copy-Item -LiteralPath target/release/recovery.exe -Destination "$out/qa.exe"
    Copy-Item -LiteralPath target/release/examples/r4_copy.exe -Destination "$out/copy.exe"
    cargo build --locked --offline --release --features tsk-compare --bin recovery
    Copy-Item -LiteralPath target/release/recovery.exe -Destination "$out/recovery.exe"
    cargo build --locked --offline --release
} finally { Pop-Location }
.venv/Scripts/python.exe -B -X utf8 tools/run_rust_acquisition.py --exe "$out/recovery.exe" --qa "$out/qa.exe" --reference "$out/copy.exe" --output "$out/p2"
.venv/Scripts/python.exe -B -X utf8 tools/check_rust_acquisition.py --exe "$out/recovery.exe" --qa "$out/qa.exe" --output "$out/d5-final"
.venv/Scripts/python.exe -B -X utf8 tools/run_rust_ntfs.py --output "$out/ntfs"
.venv/Scripts/python.exe -B -X utf8 tools/run_rust_sessions.py --exe "$out/recovery.exe" --qa "$out/qa.exe" --output "$out/r2"
.venv/Scripts/python.exe -B -X utf8 tools/check_rust_jpeg.py --exe "$out/recovery.exe" --output "$out/r3"
$old = 'artifacts/fat-next-native-20261028'
$gate = (Get-Content "$old/build-manifest.json" -Raw | ConvertFrom-Json).io_gate
$exe = "$old/$($gate.harness)"
if ((Get-FileHash -LiteralPath $exe).Hash -ne $gate.harness_sha256 -or
    (Get-FileHash -LiteralPath "$old/$($gate.result)").Hash -ne $gate.result_sha256) {
    throw 'Unexpected harness digest'
}
.venv/Scripts/python.exe -B -X utf8 tools/native/test_fat32_io.py --harness $exe --result "$out/fat32.json"
$cases = (Get-Content artifacts/r0-inventory-20261216-final/migration.json -Raw | ConvertFrom-Json).cases
$ids = @($cases | Where-Object stage -eq R4 | ForEach-Object id)
if ($ids.Count -ne 74) { throw 'Unexpected migration suite' }
$env:PYTHONPATH = 'tests;src;tools'
.venv/Scripts/python.exe -B -X utf8 -m unittest @ids
```

VHD 单独验收。普通权限在 `rust/` 编译 `cargo build --locked --offline --release --features vhd-qa --example r4_vhd`。在项目根用 `tools/make_rust_vhd.py --directory DIR` 向 `.tmp/` 下专用新目录写样本，探针与固定文件同目录。先核对样本、探针摘要和未挂载状态。每次实际挂载另行授权并由用户确认 UAC，执行无参数测试进程，结束后复核退出码、未挂载状态和文件摘要。测试程序不放入用户发行包。
