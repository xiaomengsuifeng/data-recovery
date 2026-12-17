# 拾回 Rust R2 阶段验收记录

**状态**　2026-12-16 08:49，Windows 11 x64。R2 通过。NTFS 对照链路、独立 SQLite 会话、真实中断恢复和 P6 索引达到本阶段标准。下一阶段可进入 R3 的 JPEG 碎片重组。现有桌面、旧会话和交付包保持原状。

按[总计划 R2](../plans/2026-12-15-rust-rewrite.md)、[架构设计](../plans/2026-12-15-rust-architecture.md)和[验收手册 P6](../plans/2026-12-15-rust-acceptance.md)逐项记录。以下证据相对于本机仓库内的 `artifacts/r2-session-20261216-0835/`，被 Git 忽略。原件来自 [R0 冻结清单](43-rust-r0-r1.md)，校验器独立于 Rust 引擎。

## 验收结果

| 项目 | 判定 | 可复核结果 |
| --- | --- | --- |
| D1 文件与路径 | 通过 | 冻结 NTFS，512 字节扇区，起始 LBA 128。旧版 `verify` 重新读取 4 份导出，内容、路径、文件名、父目录均 4/4。另与原件逐字节比较 4/4。见 `cli/verification.json`、`cli/export/recovery.json`。 |
| 中文预览和导出 | 通过 | 前缀筛出 `/Samples/direct/中文.txt`。UTF-8 正文含换行与 SHA-256 一致，重开只导出选中的 79 字节文件。预览只返回文本或十六进制摘录，32 MiB 以上拒绝。 |
| 伪造 ID、属性与空选择 | 通过 | 拒绝伪造、重复和空 ID、空勾选、混用 `--selected` 和 ID、同 ID 伪造 inode。混入不存在的 ID 时整次勾选回滚。拒绝路径不建目标，已有目录不复用。 |
| 未知版本、损坏与换源 | 通过 | 拒绝数据库应用标识、格式版本、算法版本不匹配，拒绝截断库、硬链接锁文件、篡改的进度、区间及诊断。等长同修改时间的测试副本改动末字节，预览、导出、续扫均报 `source_changed`。 |
| 同名文件、文件与目录冲突 | 通过 | `cli/collision/recovery.json` 中同名文件增加 ` (2)` 后缀，嵌套目录保留，冲突文件改名为 `nested (2)`。包括空文件在内 4 份输出逐字节一致。 |
| 未知名称 | 通过 | `cli/unknown/recovery.json` 中保留原始代码页字节，原名为 `null`，稳定 ID 生成保存名。4 份输出逐字节一致。 |
| 三处中断 | 通过 | 3 个事务各验证 3 种中断，真实终止 9 个独立引擎。重开、续扫、再续扫均与连续扫描一致。 |
| 旧参数和 CLI | 通过 | `cli/acceptance.json` 记录 76 次对照版调用。正常 38 次，按上限返回部分结果 3 次，按预期拒绝 35 次。完整旧 CLI 对齐在 R8。 |
| 会话与单写者 | 通过 | 只允许一个写进程，已有写者时并发读正常，第二写者返回 `busy`。跨会话、切换排序、变更勾选后的旧选择游标均失效。 |
| P6 索引 | 通过 | 两档 8 组顺序与行数全部匹配。百万组已索引分页 P95 最大 0.901 ms，两进程专用提交内存峰值之和最高 183.78 MiB。 |

## 对照范围

当时的 TSK 适配器（已移除的 `tsk.rs`）只用于 `tsk-compare`。按小写文件名排序，将文件名、零字节和文件 SHA-256 二进制摘要顺次送入 SHA-256。固定 `fls.exe`、`icat.exe` 与 57 个 DLL，组合摘要 `6468806d58b0fbc42f673d9592239842891d5cbe6b01a23c5f568848efce0843`。验证程序单独核对历史 ZIP 和解包后的 489 个文件。对照工具目录由当前调用传入，未保存在扫描配置里。

镜像用 R1 的只读文件句柄和受检分区范围打开。对照引擎按 [fls 手册](https://www.sleuthkit.org/sleuthkit/man/fls.html)使用递归删除记录及补查删除目录。D1 的任务序列是根枚举、目录 43、目录 44。根据数据属性和名称证据去重，过滤已复用记录、命名流和非数据属性。按[系统代码页](https://learn.microsoft.com/en-us/windows/win32/api/stringapiset/nf-stringapiset-multibytetowidechar)逐字节往返核对，无法解码或存在问号时保留原始输出。无法从已经丢失信息的 ANSI 输出重建完整 Unicode 原名。

预览和导出从当前镜像重新枚举候选，复核稳定 ID、原始路径、属性编号、时间和长度，再按 [icat 手册](https://www.sleuthkit.org/sleuthkit/man/icat.html)提取。写入使用新建专用目录和拒绝覆盖的文件句柄，关闭后再读取并验证摘要。报告状态 `exported_unverified` 保留待核对语义。对照期仍有子进程和完整镜像哈希开销。没有测得性能收益，物理数据区间与快速预览也没有据此推定。

[扫描进度](../../rust/crates/engine/src/checkpoint.rs)记录配置和批次的连续摘要。每个目录的流按最多 512 条输入记录分批，最终批次先复核完整源。重开重新枚举已提交的前缀，比对已存记录和进度后再处理新批次。不能用旧进程输出流的字节位置续扫。

## SQLite 会话与断点

[会话定义](../../rust/crates/engine/src/schema.sql)与[事务实现](../../rust/crates/engine/src/store.rs)仅用于新建的私有目录。格式版本 1，单库 `session.sqlite3`、独占写锁 `writer.lock`。`rusqlite 0.44.0` 锁入 Cargo.lock，内置 SQLite 3.55.0。写入使用 [WAL](https://sqlite.org/wal.html) 和 [synchronous=FULL](https://www.sqlite.org/pragma.html#pragma_synchronous)，每批使用 `BEGIN IMMEDIATE`。提交成功后才向客户端发送序号与累计候选数。客户端按序确认。只读查询每页单独取得一致快照。

| 表 | 持久化内容 |
| --- | --- |
| `session` | 随机会话标识、源路径、完整 SHA-256、长度、扇区、偏移、算法、代码页、上限和勾选代次。 |
| `coverage`、`directories`、`diagnostics` | 覆盖批次、目录待办及完成位置、跳过原因及次数、候选预算和断点摘要。 |
| `candidates`、`ranges` | 稳定 ID、属性号、原始路径字节、可确认的原路径、大小和时间。按文件记录逻辑区间 `[0, size)`，空文件单独标记。TSK 对照路径没有物理段依据，物理起点为 `NULL`。 |
| `selection` | 已勾选的候选。一次替换的 ID 全部存在才允许提交。 |

[分页查询](../../rust/crates/engine/src/index.rs)按名称或大小与稳定 ID 的[组合键](https://www.sqlite.org/rowvalue.html)续取，每页最多 100 行并限制消息大小。游标绑定会话、断点、过滤、页长和排序，已选查询另绑定勾选代次。前缀使用范围查找，子串使用 `instr`，后者在稀疏匹配时可能读完剩余索引。常驻 `browse` 只交换一页，客户端不加载全量候选。批量导出仍需在引擎侧规划所选路径，不能用分页基准代替大批量导出基准。

### 实际进程中断

CLI 验收工具（原 `tools/run_rust_sessions.py`）和[进程探针](../../tools/rust_session_probe.py)使用独立的 `r2-qa` 发布优化构建，在每个指定位置暂停，核对被测引擎的句柄、父进程、PID 和程序文件，再从外部终止该引擎。普通和对照构建都不编译故障注入入口。下表每格依次记录客户端已收到的批次数、重开已落盘批次数、恢复后新增通知数。

| 终止位置 | 根枚举 | 目录 43 | 目录 44 |
| --- | --- | --- | --- |
| 事务提交前 | 0 / 0 / 3 | 1 / 1 / 2 | 2 / 2 / 1 |
| 事务已提交，尚未通知 | 0 / 1 / 2 | 1 / 2 / 1 | 2 / 3 / 0 |
| 客户端已确认通知 | 1 / 1 / 2 | 2 / 2 / 1 | 3 / 3 / 0 |

每次先独立打开中断库检查完整性、外键、所有已提交行和待办，再续扫。最终配置、候选、区间、覆盖、目录、诊断与不间断结果逐行相同。再续扫不增加通知或记录。原始证据在 `cli/acceptance.json` 的 `interrupts`，排除会话随机标识与勾选后的扫描快照摘要为 `1f439ed3e48767136e27fdd54de871c4d534e7bf13de9224c7e9844dfc792bb4`。触发的是进程退出，未模拟设备突然掉电。

额外破坏测试曾发现伪造的多余目录和孤立区间可以被忽略。重开现校验覆盖批次、目录完成数、末行边界与预算，续扫核对总数及实际内容。修复后重跑 CLI 和 P6，采用 `index/` 中的最终结果。早期 `p6/` 在一致性检查增强前采集，单独保留，未与最终轮次合并。

## 输入与回归

NTFS 验证工具（原 `tools/run_rust_ntfs.py`）在内存里派生两份受控镜像，只将新测试副本写入任务临时目录。原件目录只交给独立验证工具。冻结历史原件只用于基本组，派生样本用于验证行为，不能合并计算恢复率。

| 输入 | SHA-256 |
| --- | --- |
| 冻结 D1 | `8b03908b2190a705a7c2b92e9bbc0396eb844e8da7c5c30be1b5e5295cef2b16` |
| 空文件与命名冲突 | `c15c8053dab2e63841e09c89c5c29ca1b1b4dbac09fc4ae7e0a16b4d9f382f26` |
| 名称无法确认 | `219dcf7f94826e70228d062ea0356f2a431d8a46049d74825dbc648d12adde74` |
| 发布优化版适配器测试程序 | `6fa14e183cf77c32850bdacfd5ce5b5ea058a8fab485ab124692abce0be2a180` |
| 对照 CLI，保存在证据目录 `recovery.exe` | `b787c49c671e7d2ca5f9e938c62ec231800d2772aeee8154396c89792f1e72c7` |
| 中断与索引测量专用 QA 构建 | `a29f6500478f6c16587ec411b51d931d9652a24990a8fe7bf00342783c80ae29` |

格式与 Clippy 通过。`debug.log` 和 `release.log` 各 28 项通过，各有一项依赖历史输入的测试默认跳过，由 NTFS 验证工具另行运行基本组、冲突组和未知名称组，见 `ntfs/acceptance.json`。R1 普通构建的 64 个黑盒用例通过，见 `r1/acceptance.json`。旧版迁移清单的 109 项 R2 定向测试通过，见 `legacy.log`。旧版测试只验证对照基线。

事务单测在批次中途制造 ID 冲突，并用单连接 `max_page_count` 模拟 SQLite 空间不足。两个失败批次均回滚。重开后上一次提交的候选和进度完整，同一批可以重试，完成后重复提交被拒绝。未填满真实磁盘。补充检查见 `rpc.json`，对照构建拒绝合成命令和测试会话，超长输入被拒绝，浏览客户端异常退出后引擎退出并释放写锁。

## P6 索引实测

索引验收工具（原 `tools/run_rust_index.py`）使用固定种子 `20261216`。10 万组有 2,703 条原名未知、944 条长路径。100 万组有 27,028 条原名未知、9,446 条长路径。两组包含重名、中日韩、俄文及带重音字符。[Python 离线参考](../../tools/rust_index_reference.py)独立生成候选并全量排序，运行时不读取 Rust 输出，不纳入索引测量。

Windows 11 26300，i7-13700KF，约 64 GiB 内存，D 盘 NTFS，GM7000 NVMe SSD，测试时可用约 1.66 TB，高性能供电。Rust 1.100.1，MSVC x64，发布优化构建。详见 `index/environment.json`。一个命令行客户端、一个引擎，单次在途请求为 1。指标包含客户端与引擎间的消息传输。进程读写计数包含管道和缓存访问，未测物理介质吞吐。合成输入在内存中生成，结果写入本地 SSD。未修改机器缓存设置，首次缓存状态未知。

### 构建与重开

QA 构建生成合成数据，每批最多 32,768 个候选，共用实际会话写入及查询代码。每轮创建新目录，计时从创建客户端到接收最终结果并回收进程。预热各 1 次，再交替执行 7 轮。每次保存原始记录 `index/build-数量-轮次.json`，第 0 轮仅作预热。

| 建库时间（ms） | 10 万 | 100 万 |
| --- | ---: | ---: |
| 首次 | 760.57 | 25,163.76 |
| 第 1 轮 | 766.17 | 25,401.13 |
| 第 2 轮 | 773.61 | 25,283.35 |
| 第 3 轮 | 752.97 | 25,152.18 |
| 第 4 轮 | 768.42 | 25,212.89 |
| 第 5 轮 | 753.22 | 25,054.29 |
| 第 6 轮 | 777.63 | 25,148.67 |
| 第 7 轮 | 752.63 | 25,226.43 |
| 正式中位数 | 766.17 | 25,212.89 |

在第 2 批和第 15 批已提交未通知时分别终止两档建库，重开后从第 3 批和第 16 批开始产生新通知。最终断点与连续执行相同。对 4 个库按写入顺序核对 ID、大小及路径的完整摘要，均与离线参考相同。见 `index/restart-*.json`。两档各预热 1 次，再交替重启客户端与引擎各 100 次，确认勾选保留。启动到可查询的中位数分别为 27.40、27.11 ms，P95 分别为 31.50、29.70 ms。见 `index/reopens.json`。

### 分页、筛选与资源

逐页读取中断续建的两个会话。每种查询先预热首页，随后从头读到末尾，按实际返回顺序对每个 ID 和换行字节计算 SHA-256 并比较总行数。每次请求从发出到收到并解析 JSON 计时，取升序第 `ceil(0.95 × N)` 个耗时。下表为每次 100 行的完整页，尾页另计，所有行都参加顺序核对。

| 查询 | 10 万组行数 / P95（ms） | 100 万组行数 / P95（ms） |
| --- | ---: | ---: |
| 名称升序 | 100,000 / 0.737 | 1,000,000 / 0.866 |
| 大小降序 | 100,000 / 0.609 | 1,000,000 / 0.901 |
| 中文前缀 `中文` | 16,217 / 0.567 | 162,162 / 0.844 |
| 子串 `sumé` | 16,214 / 0.588 | 162,161 / 0.834 |

**已索引分页达标。** 百万组的两种全量排序各取 10,000 页，前缀取 1,621 个完整页，P95 均低于 150 ms。子串不计入已索引指标。百万组子串首次查询为 23.97 ms，另测 100 次首页 P95 为 9.268 ms，最后一页只有 61 条，需要扫描剩余名称，耗时 97.90 ms。详见 `index/reference.json`、`index/pages-*.json`。

**资源达标。** 两档分别预热 3 轮再执行 100 轮筛选、排序、替换勾选、读取勾选和清空过滤。替换两个勾选项的 P95 为 0.652、0.823 ms。两进程生命周期专用提交内存各自峰值相加，建库至重开各场景取最大值，分别为 73.75、183.78 MiB，低于 1 GiB。百万组仅列表场景为 147.63 MiB，库文件约 464.37 MiB。

沿用 [旧稳定性判据](https://github.com/xiaomengsuifeng/data-recovery/blob/20fe9c2adce597e2be29b822334bca1b2f9a67d2/tools/run_desktop_soak.py)分析两进程合计资源。10 万组正式轮首尾各 3 次的中位数差值，工作集、专用提交、句柄与线程均为 0。句柄最多 158 个，线程最多 8 个。两档均未触发增长或上限判据。每轮检查客户端及引擎的子进程，结束时等待已固定句柄的引擎退出。各档刻意中断建库 1 次，正常计时轮无超时、崩溃、取消或残留引擎。见 `index/cycles-*.json` 和 `index/acceptance.json`。

这些数据只覆盖命令行与引擎的合成索引。真实磁盘扫描、批量提取、图形界面及整机掉电不在本次性能结论内。未做等价旧版索引对比，不据此宣称提速或恢复率提高。

## 使用边界

普通构建只开放 `inspect`。`--features tsk-compare` 增加本阶段命令，必须显式传入锁定的 TSK 目录。`--features r2-qa` 另含合成数据和故障注入，仅供本地验收。未安装到旧包，未开放设备路径。

在仓库根目录可用以下 PowerShell 命令查询已验收的冻结会话并预览中文文件。路径对应本机证据目录，查询不会重扫镜像，预览需要原镜像和锁定工具仍可用。

```powershell
$run = (Resolve-Path "artifacts/r2-session-20261216-0835").Path
$tsk = (Resolve-Path "dist/ShiHui-0.3.0rc2-comprehensive-r2-20261106-windows-x64/vendor/tsk/bin").Path
$item = (& "$run/recovery.exe" query "$run/cli/session" --prefix 中文 | ConvertFrom-Json).report.rows[0]
& "$run/recovery.exe" preview "$run/cli/session" --id $item.id --tsk-bin $tsk
```

## 复跑

在仓库根目录使用 PowerShell 7，按 [R0 与 R1 说明](43-rust-r0-r1.md)准备本地工具链、历史包、已缓存依赖和冻结材料。使用新的结果目录，不调用真实设备。

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONUTF8 = '1'
if (Test-Path .tmp/rust-tools/msvc/bin/rustc.exe) {
    $env:Path = (Resolve-Path .tmp/rust-tools/msvc/bin).Path + ';' + $env:Path
    $env:CARGO_HOME = (Resolve-Path .tmp/rust-tools/cargo).Path
}
$out = (New-Item -ItemType Directory -Path ("artifacts/r2-session-" + [Guid]::NewGuid().ToString('N'))).FullName
$work = (New-Item -ItemType Directory -Path (".tmp/r2-check-" + [Guid]::NewGuid().ToString('N'))).FullName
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
    Copy-Item -LiteralPath target/release/recovery.exe -Destination "$out/recovery.exe"
    cargo build --locked --offline --release
} finally { Pop-Location }
.venv/Scripts/python.exe -B -X utf8 tools/run_rust_sessions.py --exe "$out/recovery.exe" --qa "$work/qa.exe" --output "$out/cli"
.venv/Scripts/python.exe -B -X utf8 tools/run_rust_index.py --exe "$work/qa.exe" --output "$out/index"
.venv/Scripts/python.exe -B -X utf8 tools/run_rust_ntfs.py --output "$out/ntfs"
.venv/Scripts/python.exe -B -X utf8 tools/run_rust_readonly.py --exe rust/target/release/recovery.exe --inventory artifacts/r0-inventory-20261216-final/inventory.json --output "$out/r1"
$cases = (Get-Content artifacts/r0-inventory-20261216-final/migration.json -Raw | ConvertFrom-Json).cases
$ids = @($cases | Where-Object stage -eq R2 | ForEach-Object id)
$env:PYTHONPATH = 'tests;src;tools'
.venv/Scripts/python.exe -B -X utf8 -m unittest @ids
```
