# 拾回 Rust 重构 R0 与 R1 验收记录

**状态**　2026-12-16，Windows 11 x64 镜像范围通过。可按[总计划](../plans/2026-12-15-rust-rewrite.md)进入 R2。当前独立程序只接受本地测试镜像，输出布局和摘要。现有桌面、恢复程序和交付包保持原状。

判定依据为[架构设计](../plans/2026-12-15-rust-architecture.md)与[验收手册](../plans/2026-12-15-rust-acceptance.md)。下文证据路径均相对仓库根目录。`artifacts/` 仅在验收机本地保留，不进入 Git。压力数据按种子重建。复跑必须使用新的输出目录。

## R0　冻结对照

| 验收项 | 实测与结论 |
|---|---|
| D0 身份 | 把 2026-11-06 的外置报告、ZIP 大小和 SHA-256、解压目录 489 个文件逐一核对，复跑前后相同。旧包对应 `0cf75f5ea87d2f35c2734967f9509701a17a601e`。 |
| 工作区 | HEAD 为 `7514707c258ae1829cf24977eaa7d6801202e631`。旧代码 148 个输入文件摘要在本轮前后相同。已存在的 3 个桌面文件和 1 个桌面测试合计增加 406 行、删除 168 行，另有未跟踪的 `theme.py`，均未修改。 |
| 逐项迁移表 | 比较历史源码与包内测试 ID，再实际收集当前工作区。历史 1,141 项、7,878 个参数子用例均有去向。当前 1,142 项，新增桌面导航和语义样式同步测试归 R9。旧版全量结果只作历史参照。 |
| 对照复测 | 4 组各 1 轮预热、7 轮计时，交替正反顺序。32 次中同组目标集合、候选 ID、遍历范围、失败分类一致。每轮核对原镜像摘要，独立验证进程按清单读回导出文件。 |
| 工具链 | Windows 11 build 26300，i7-13700KF，16 核 24 线程，内存 68,463,710,208 字节，NTFS，NVMe GM7000。项目 Python 3.13.2，旧包 Python 3.13.12、TSK 4.15.0。Rust 和 Cargo 1.100.1，`x86_64-pc-windows-msvc`，MSVC 14.44.35207，Windows SDK 10.0.26100.0。 |

旧包为 `dist/ShiHui-0.3.0rc2-comprehensive-r2-20261106-windows-x64.zip`，119,971,555 字节，SHA-256 为 `a427d7c39f25ffda8a3ddca50b4a31461182fa256a34904ba2b4eaa22dbce627`。包内解释器加载包内引擎。只对目录调用、JPEG 搜索等入口做计时。扫描进程没有收到答案清单，验证器在导出完成后使用原件和清单。

### 样本登记与权限

本轮只使用仓库内既有合成样本、历史证据和本轮生成的测试数据。答案由验证侧持有。均属开发对照集，不能用于证明盲测增益。未引入用户文件，未开放设备访问。下表的「登记」表示已找到证据，后续工作不计为本轮通过项。

| 样本 | 证据、适用范围与待验项 |
|---|---|
| D0 | `artifacts/r0-20261215-c/initial.json` 记录包、输入、命令和运行器摘要。`artifacts/r0-inventory-20261216-final/` 保存 `inventory.json`、`migration.json`、`oracles.json` 和两份 D3 摘要。 |
| D1 | NTFS 直删 128 MiB，4 份独立原件，含 79 字节中文文本。另核对清空回收站后的旧日志导出，16,800 和 52,673 字节的两个文件与原件一致。`large-note.txt` 只有 `[4096, 15800)` 共 11,704 字节，逐字节匹配，缺少开头 4,096 字节，保留 `partial`。这项仅复核历史结果。[早期日志实验](07-ntfs-log-recovery.md)与[追加写入组](08-expanded-fixture-validation.md)单列，待 R6。 |
| D2 | FAT12、FAT16 各 5 组，包括 4 种扇区和偏移 0 或 128。FAT32 共 4 组，含备用引导、4 KiB 扇区活动表、MBR、raw。冻结 exFAT 直删镜像与 26 份独立原件。GPT 和 EBR 由 Rust 测试构造。分配表、簇链与目录语义待 R5。 |
| D3 | 合成 8 GiB 和 128 GiB FAT32，`shihui-D3-v1` 种子，重复的 4 MiB 数据块，实际写满、同步、独立读回。预期恢复目标数为 0。既有两份 USB 会话只作回放材料。2,001 和 35,001 目录、1,000 小文件、10 万和 100 万候选按后续能力另建。 |
| D4 | 128 MiB `fragmented.img` 与独立 `original.jpg` 冻结，28,181 字节。只导出重组目标，不推定原路径。其他格式、错误拼接和保留集待 R3、R7、R10。 |
| D5 | 511 字节镜像、损坏布局、同长度同时间变更副本、内存读取故障、管道中断、目录拒绝。旧版原生 51 项故障复跑结果单列。真实设备消失、采集及数据库故障、磁盘耗尽待相关阶段。 |
| D6 | 本次保留旧包扫描、预览、恢复、验证的命令和输出。旧版八条命令、旧会话兼容性、损坏和过期任务完整矩阵待 R8。 |
| D7 | 登记 exFAT、FAT32 大目录会话和旧桌面稳定性报告摘要。桌面盲排序、用户任务与交互 P95 待 R9、R10。 |
| D8 | 实物盘、同盘识别、提权、拔盘、真实坏介质和干净机发行验证待验。没有通过这些验证前不开启对应能力。 |

### 旧包对照结果

| 对照 | 逐次正确性 | 7 轮中位耗时，秒 |
|---|---|---|
| NTFS | 4/4 内容与路径匹配，中文文本预览成功 | 目录 0.227，扫描 0.452，预览 0.291，导出 0.518 |
| exFAT | 26/26 内容与路径匹配，逐项核对全部 28 份输出，两条额外重命名记录不重复计分 | 目录 0.494，扫描 0.749，导出 2.391 |
| JPEG | 1/1 与原件逐字节一致，原路径未知 | 重组搜索 8.127，扫描 8.584，导出 0.340 |
| 短镜像 | 8/8 在创建输出前拒绝，`boot_out_of_bounds` | 扫描 0.000378 |

目录和 JPEG 搜索包含在扫描耗时内。上述三组成功用例在 TSK 初始化后的子进程启动数分别为 8、34、5，包内 Python 进程的最大峰值私有提交分别为 24,449,024、25,006,080、58,245,120 字节。未合并子进程内存。JPEG 搜索范围 5.208 至 8.429 秒。缓存与供电状态未控制，源和输出同一测试卷，未测物理读放大。结果是旧版基线，不能推出 Rust 性能或恢复率提升。

完整计时、每轮命令、候选及对照输出见 `artifacts/r0-20261215-c/baseline.json` 和相邻的各轮 `verified.json`。另外逐份读取 8 轮的 248 个匹配文件，与 31 个独立原件逐字节核对，并确认每轮没有复用已匹配的输出，见 `artifacts/r0-inventory-20261216-final/byte-comparison.json`。首次两轮工具试跑分别遇到进程审计字段为空和把输出数等同于目标数的计数错误。保留 `-a`、`-b` 两个目录，修正测量方法后从新目录完整重跑。

## R1　只读引擎

[工作区](../../rust/Cargo.toml)分为内核、平台、协议和引擎四个 crate。`recovery.exe inspect` 是控制台客户端，通过独立的 `--worker` 子进程执行一个任务。Windows 采用仅本机的两条命名管道，父进程先连接并核对进程身份，再通过标准输入输出传递已连接的句柄。无网络监听。协议 v1 使用 4 字节小端长度和 UTF-8 JSON，单帧至多 1 MiB。只有完成事件确认任务结束。

输入限制为本地普通 `.img`、`.dd`、`.raw` 镜像。`--offset` 的单位为逻辑扇区，`--sector-size` 默认为 512，其他尺寸须显式传入。每个成功任务读取一次完整镜像计算 SHA-256，可用 `--expect-sha256` 绑定已知内容。未提供历史摘要时只给出本次观测。可选 `--output` 只允许在现有父目录下新建私有目录并生成 `inspection.json`。不生成恢复文件。

| 验收项 | 验证结果 |
|---|---|
| 只读区间 | 检查嵌套窗口、卷末空读和最后一字节、越界、跨源伪造窗口、加法和乘法溢出。种子 `0x5241573144530001` 的 16,384 组换算用 `u128` 独立核对。非法范围未到达底层。 |
| 分区 | raw、MBR、GPT、EBR 在 512、1024、2048、4096 字节扇区下均有成功与截短用例。GPT 头与条目 CRC、反向和重叠区间、保护 MBR、伪引导、EBR 循环与 127/128/129 级深度全部按预期处理。 |
| 冻结镜像 | 14 个 FAT 布局及 NTFS、exFAT、JPEG 三份镜像，各跑自动布局和指定起点，共 34 项。核对格式、起点、容器、备用引导和源摘要。自动布局使用已知扇区大小。 |
| 故障 | 空源、截断、短读、无进展、超时和断开分开断言。读取出错后冻结该读取器，失败缓冲区不交付。旧版原生工具复跑 15 条产品路径和 36 组读取故障。Rust 在 512/4096 扇区下重放相同的 6 种长度 × 3 种故障，共 36 组。15 条 TSK 文件系统、提取等旧版路径不计作 Rust 等价通过。 |
| 身份和输出 | 同长度、同修改时间分别改变卷标识、中间和最后一字节均拒绝。已有文件、已有目录、穿越、保留名均在读取数据前拒绝。源与输出重解析点均被拒绝。核对私有目录和文件权限只含当前用户与 SYSTEM。哨兵摘要不变。 |
| 协议 | 覆盖截断、零长度、过大帧、无效 UTF-8、未知和重复字段、版本不符、错误任务号、乱序进度、重复启动、客户端断开。每个有效任务只有一个终态。 |
| 进程 | 正常完成、收到首条进度后取消、引擎异常退出可区分。控制通道取消收到 `cancelled`。仅终止本次测试客户端启动且路径、父进程和命令行匹配的工作进程，客户端得到 `engine_exit`，退出码 2。正常、拒绝、取消、退出后源摘要一致，无遗留引擎进程。 |
| 构建和回归 | 格式检查、全部目标和特性 Clippy 零警告通过。调试和优化各 21 项 Rust 测试。常规和跟踪构建各跑 64 个进程用例，逐项终态相同。旧版关联 25 项、37 个参数子用例通过，无跳过。 |

### 差异与修正

- 旧测试中的简化 GPT 头没有填写当前、可用和备份 LBA。Rust 的有效样本补全了这些字段，损坏输入明确拒绝。旧版可能返回损坏 EBR 链的部分结果，R1 拒绝整条链。扇区大小显式指定，不在失败后换尺寸猜测。卷引导与有效分区条目同时成立时按歧义拒绝。以上属于保守边界，尚不能承诺损坏盘上的候选覆盖。
- 读取记录第一次与进度交错，整行写入后重跑。新增回归先复现首扇区伪装为 raw 以及错误读取修改调用方缓冲区，再分别修复。输出预检前，每个非法输出用例会读取 256 MiB 测试镜像，含探测共 258 次。修改后 4 个用例各 0 次，最终创建仍独占。
- `migration.json` 保留 R0 收集时状态。`artifacts/r1-20261216-final/crosswalk.json` 为 R1 的 25 项补充具体 Rust 测试与进程用例。映射只覆盖读取和分区边界，旧测试内的文件恢复、目录和桌面断言仍归对应后续阶段。


### 大镜像与最终证据

常规构建只运行 `inspect`，单读取队列，1 MiB 摘要读取块，每轮与已知摘要比对。两种尺寸交替正反顺序。跟踪构建对两份压力镜像各另跑一轮，从日志验证所有底层请求及完整摘要读取区间。最后由 Python 独立读回源文件。

| 输入 | 常规构建 3 次耗时，秒 | 跟踪构建读取次数 |
|---|---|---|
| 8 GiB | 4.571、4.279、4.735，中位 4.571 | 8,194 |
| 128 GiB | 68.801、69.484、67.898，中位 68.801 | 131,074 |

常规场景跟踪 2,277 次，合计 141,545 次，越界为零。成功场景的摘要读取区间连续覆盖整个镜像，另有布局探测。这里只统计程序向文件提交的逻辑读取请求。未测物理设备读量。常规构建关闭读取跟踪，证据中此时 `read_requests: 0` 表示未记录。大镜像为正确性压力复测，期间有其他本地测试运行，不能作 P 系列性能达标依据。

- `artifacts/r1-20261216-final/` 保存最终构建日志、测试日志、逐项关联表、每轮大镜像记录、区间日志和 `summary.json`。
- `artifacts/r1-20261216-trace-final/acceptance.json` 与 `artifacts/r1-20261216-release-final/acceptance.json` 保存逐项终态和命令。后者同目录的 `windows.json` 记录 ACL、目录重解析和工作进程意外终止。
- `artifacts/r1-20261216-extra/` 中 `legacy.json`、`native-io.json`、`toolchain.json` 分别为旧测试、旧版 51 项故障和构建输入。该目录的早期压力记录不计入最终运行。
- 常规版 SHA-256 为 `ebe4693b083adf91e8ae92d6cfdd7b5719999b2d101b62226ccfcca8e6c2f4fe`。跟踪版为 `fbd5f318ff6c46ca2fa4cc59060d08ba6e40865360398351c67a1ec9b189eacc`。两者均为研发构建。

## 复跑方法

在仓库根目录运行 PowerShell 7。需要既有旧包、历史样本和项目 Python 环境。构建依赖版本固定在 [Cargo.lock](../../rust/Cargo.lock)。本机项目内安装的 Rust 组件已与 [Rust 发行清单](https://static.rust-lang.org/dist/2026-11-27/channel-rust-stable.toml)的 SHA-256 对照。已有等价工具链时无需项目内安装。命名管道和目录权限设计参考 [Microsoft 管道访问控制](https://learn.microsoft.com/en-us/windows/win32/ipc/named-pipe-security-and-access-rights)与 [CreateDirectoryW](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createdirectoryw)，实测以 `windows.json` 为准。

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$python = '.\.venv\Scripts\python.exe'
$run = Get-Date -Format 'yyyyMMdd-HHmmss'
$out = "artifacts/r01-$run"
$scratch = ".tmp/r01-$run"
New-Item -ItemType Directory -Path $out, $scratch | Out-Null
$env:TMP = (Resolve-Path $scratch).Path
$env:TEMP = $env:TMP
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:QT_QPA_PLATFORM = 'offscreen'
if (Test-Path .tmp/rust-tools/msvc/bin/rustc.exe) {
    $env:Path = (Resolve-Path .tmp/rust-tools/msvc/bin).Path + ';' + $env:Path
    $env:CARGO_HOME = (Resolve-Path .tmp/rust-tools/cargo).Path
}
& $python -B -X utf8 tools/rust_inventory.py --output "$out/inventory"
& $python -B -X utf8 tools/rust_baseline.py --output "$out/baseline"
$ids = (Get-Content "$out/inventory/migration.json" -Raw | ConvertFrom-Json).cases |
    Where-Object stage -EQ R1 | Select-Object -ExpandProperty id
$env:PYTHONPATH = 'src;tests;.'
& $python -B -X utf8 -m unittest @ids
& $python -B -X utf8 tools/native/test_fat32_io.py --harness artifacts/fat-next-native-20261028/io-test/test-fat32-io.exe --result "$out/native-io.json"
```

旧版故障测试依赖匹配 `build-manifest.json` 的独立测试程序，本机核对其摘要为 `42d651cdac909249d64f8dc8520a45a4befdfce0238a497883c0c9080769f10c`。缺少该程序时按[原生测试说明](https://github.com/xiaomengsuifeng/data-recovery/blob/20fe9c2adce597e2be29b822334bca1b2f9a67d2/tools/native/README.md)准备。下列离线命令需要已缓存的锁定依赖，首次可在 `rust/` 执行 `cargo fetch --locked`。

```powershell
Push-Location rust
try {
    cargo fmt --all --check
    cargo clippy --locked --offline --workspace --all-features --all-targets -- -D warnings
    cargo test --locked --offline --workspace
    cargo test --locked --offline --workspace --release
    cargo build --locked --offline --release --features shihui-platform/trace-reads
    Copy-Item -LiteralPath target/release/recovery.exe -Destination "$env:TMP/trace.exe"
    cargo build --locked --offline --release
} finally {
    Pop-Location
}
$exe = 'rust/target/release/recovery.exe'
$inv = "$out/inventory/inventory.json"
& $python -B -X utf8 tools/run_rust_readonly.py --exe "$env:TMP/trace.exe" --inventory $inv --output "$out/trace" --trace
& $python -B -X utf8 tools/run_rust_readonly.py --exe $exe --inventory $inv --output "$out/release"
```

大盘复测约需 136 GiB 临时空间，另留系统和结果余量。Windows 专项脚本会在首个进度后终止本次启动的测试子进程，核对进程身份失败则拒绝注入。

```powershell
foreach ($gib in 8,128) {
    & $python -B -X utf8 tools/make_rust_pressure.py --gib $gib --output "$scratch/d3-$gib"
}
$PSNativeCommandUseErrorActionPreference = $false  # 专项脚本自行检查预期的非零退出码
./tools/check_rust_windows.ps1 -Exe $exe -Results "$out/release" -Pressure "$scratch/d3-8/pressure.img"
$PSNativeCommandUseErrorActionPreference = $true
foreach ($gib in 8,128,128,8,8,128) {
    $folder = "$scratch/d3-$gib"
    $sha = (Get-Content "$folder/pressure.json" -Raw | ConvertFrom-Json).sha256
    & $exe inspect "$folder/pressure.img" --expect-sha256 $sha
}
foreach ($gib in 8,128) {
    $folder = "$scratch/d3-$gib"
    $sha = (Get-Content "$folder/pressure.json" -Raw | ConvertFrom-Json).sha256
    & "$env:TMP/trace.exe" inspect "$folder/pressure.img" --expect-sha256 $sha 2> "$out/trace-$gib.log"
    if ((Get-FileHash -LiteralPath "$folder/pressure.img").Hash -ne $sha) { throw 'Source changed' }
}
```

本轮停止在 R1。R2 的首个判定点是冻结 NTFS 组的 4/4 恢复、中文预览和独立读回，同时覆盖会话中断和重新打开。本轮未建数据库、修改 CI、替换现有桌面或发布软件。
