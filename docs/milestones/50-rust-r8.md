# 拾回 Rust R8　可信预览、命令行与旧任务复核

**状态**　2026-12-16 本机文件镜像、故障注入、D6 和 P5 验证完成。按用户要求，保留干净机复验包和未通过项。**尚未签署 R8 全部验收或引擎切换。** 当前 Windows 已安装 Python，本机进程隔离无法证明在无开发依赖的独立系统上运行成功。

本轮依据[重构计划的 R8](../plans/2026-12-15-rust-rewrite.md)、[完整性设计](../plans/2026-12-15-rust-architecture.md)和[验收手册](../plans/2026-12-15-rust-acceptance.md)。以下证据路径均相对本机 `artifacts/r8-preview-20261216-1346/`。输入与导出仅作本地验收，没有向外发布。

## 逐项判定

| 计划项 | 结果 | 可核对的证据 |
| --- | --- | --- |
| 1 依赖区间、预览、批量导出 | 本机通过 | `acceptance/tamper.json`、`content.json`、`strict.json` 及 `p5-static/` |
| 2 八命令、旧任务、受控重验 | 本机通过，有明确兼容差异 | `acceptance/snapshots.json`、`fields.json`、`legacy.json`、`independent.json` |
| 3 故障恢复 | 文件镜像与注入范围通过 | `regression/`、`d5-recheck/checks.json`、`r2-cli/acceptance.json`、`acceptance/` |
| 4 无 Python、Qt、TSK 的干净 Windows 上跑 D1 至 D5 | **待验** | `clean-isolation/result.json` 中 `mode=local_isolation`、`clean_machine_confirmed=false`。本机发现 `python.exe` 和 `py.exe` |
| 4 旧验证器在独立验收机复核 | **待验** | 本机不同进程重读 35 组输出，保留独立机上的二次核验要求 |

D8 实盘、拔盘、真实坏介质和提权场景没有在本轮执行。未改桌面端、系统配置或数据库结构。用户侧应用仍沿用原入口。R9 的窗口响应和 R11 的发布包体积未计入本轮成绩。

## 实现和信任边界

[原生任务入口](../../rust/crates/engine/src/native/mod.rs)与[提取逻辑](../../rust/crates/engine/src/native/task.rs)共用 FAT、exFAT、NTFS 和 R7 内容搜索。普通构建不调用 Python、Qt、TSK 或自有 C++ 辅助程序。`tsk-compare` 和带注入开关的 `r4-qa` 是对照与测试专用构建，均未放入复验包。

[区间校验](../../rust/crates/engine/src/native/guard.rs)在同一次顺序读取中计算整镜像 SHA-256 和 4 MiB 分块摘要。分块绑定路径、身份、长度、扇区、偏移、采集代次、序号和实际块长。摘要表只留在活跃任务内。跨进程重开必须从源重建，并核对扫描参数、完成凭据、检查点和候选记录，不能直接采信 SQLite 或旧 JSON 中的地址。

`preview-session SESSION` 接收逐行的 `{"id":"候选 ID"}`，可在同一任务中连续预览。每次重取源身份，保守复核规划阶段读取的元数据、分配表和当前所需内容块。展示和提取使用核对过的缓冲区。普通请求只声明 `related_ranges_verified`。多片段组合退回 `full_recheck`。单次 `preview SESSION --id ID` 也要承担打开成本。

[预览实现](../../rust/crates/engine/src/native/render.rs)保留 32 MiB 文件限制。PNG、JPEG 先检查宽高、单边 16,384 和 1,600 万像素限制，再设置解码分配预算 128 MiB，输出边长最多 256 的 RGBA 缩略图。这里使用锁定的 `image 0.25.10`，仅启用 PNG、JPEG，参见 [ImageReader](https://docs.rs/image/latest/image/struct.ImageReader.html) 与 [Limits](https://docs.rs/image/latest/image/struct.Limits.html)。解码预算不代表整个进程的内存上限。

文本按 UTF-8 或带字节序标记的 UTF-16 读取至多 64 KiB，DOCX、XLSX 通过受限的包结构和 XML 校验后展示摘录。二进制或格式失败显示至多 4 KiB 十六进制。实测超过上限 1 字节时预览拒绝，文件仍可单独导出。已查看实际生成的 PNG、JPEG 和重组 JPEG 缩略图，样图留在 `d6/`。

[导出](../../rust/crates/engine/src/export.rs)按批次在开始、结束各做一次完整源校验。目标只新建，写入后同步并读回，成功写入仍标记 `exported_unverified`。1 和 1,000 文件实测均为两次整镜像哈希。批末源变化时保留已有文件并报告 `requires_recheck`，不会沿用成功结论。

## D6　旧 CLI 与原生命令

[参数解析](../../rust/crates/engine/src/commands.rs)与对照脚本（原 `tools/check_rust_preview.py`）覆盖 8 条旧命令。71 份快照包含旧、新、无效参数、部分结果、取消、源变化、错误和恢复分支。`fields.json` 记录有效调用按顶层字段的增删与不同值，`snapshots.json` 保留原始字段、退出码及对应调用。以下差异限于实测样本。新旧工作目录、运行时版本和随机 ID 可不同，候选引用必须保持一一映射。

| 命令 | 字段与行为映射 |
| --- | --- |
| `doctor` | `prototype_version` 从旧包版本改用 Rust 工作区版本 `0.1.0`。`executables` 为空，`versions.native` 替代外部工具版本。保留 `input_mode`，增加 `filesystems`、`preview`、`live_acquisition=false`。 |
| `scan` | 保留 `candidate_count`、`session`、`warnings`。`scanned` 改为 `completed` 或 `partial`，警告按原生解析器实际结果报告。新增 `full_hashes` 和 `resume_mode`。新 `session.json` 是第 2 版凭据，记录选项、来源、检查点与 SQLite 索引，`scan-progress.json` 用于重演，不内嵌旧候选数组。 |
| `resume-scan` | 旧版对已完成任务仍返回 `scanned`、`candidate_count`、`session` 和 0。原生版对已完成任务返回 `failed/already_exists` 和 2。中断任务核对来源后在新目录重演，返回 `resume_mode=verified_replay`，不声称从旧目录游标续读。 |
| `recover` | 结果保留计数、身份、路径和 `source_verification`。更新 `prototype_version`、`integrity_note` 和目录，新增 `error`、`full_hashes`。`recovery.json` 逐项记录原路径依据、实际输出位置、字节数、偏移、摘要和警告。默认不把回收站配对元数据当作用户文件导出。主报告失败时返回 `report_fallback`。 |
| `verify` | 同一批实际导出的结果由两个验证器重读，JSON 和退出码一致。跨版本各自导出时，`outputs[].candidate_id`、`targets[].matched_candidate_id` 和 `path_candidate_ids` 做双射后比较，保留空值、内容和路径语义。 |
| `acquire` | `schema_version`、`acquisition_version` 升至 2。`image.img` 改为 `image.r4`，报告与镜像路径同步改变。`source` 提供路径、大小和扇区长度。旧 `kind/inode/device/mtime_ns` 源子字段及 `image_identity` 不再直接输出，按 R4 身份与区间记录复核。`good_bytes`、`bad_bytes`、`pending_bytes` 对应 `coverage.good/bad/pending`，`image_sha256` 对应 `coverage.raw_sha256`，不再使用旧 `limitations` 常量。新增 `ranges_file`、代次、封存、缺口和统计信息。 |
| `resume-acquire` | 已完成的旧任务返回原采集报告和 0。原生版返回 `failed/already_exists` 和 2。中断任务复核已登记范围，在新目录复用可信范围并返回新采集报告。 |
| `validate-fixture` | `backend.native` 替代 `fls/icat/fat32-scan/fat32-recovery`。冻结 exFAT 的 `before-delete` 阶段，旧版对仍分配的两个重命名别名计入 `candidate_count` 和 `recovery_counts.exported_unverified_count` 各 2，原生版均为 0。对应 `rename-79.txt`、`rename-511.txt`。删除后均为 28 候选，独立核对 26/26 个目标的内容与路径。其余阶段字段逐项一致。 |

**参数与退出码**　`--offset` 按扇区，`--sector-size` 允许 512、1,024、2,048、4,096。`--max-candidates` 默认 10,000，上限 1,000,000，内容搜索各通道最多 100,000。`scan` 对 FAT 使用快速范围，完整搜索沿用 `fat --scope full`。`--deep-log` 限 NTFS，`--deep-png`、`--deep-jpeg`、`--deep-office` 分别启用内容搜索，两个 `--reassemble-png`、`--reassemble-jpeg` 开关各自隐含对应格式。

`--id` 可重复传入不同的 64 字符十六进制 ID，旧 ID 不直接复用。拒绝空 ID、无匹配和重复项，`--selected` 使用当前会话选择。`--max-file-bytes` 默认 1 GiB，允许 1 至 `i64::MAX`。采集块默认 16 MiB，允许 512 字节至 64 MiB 且按 512 字节对齐，重试 0 至 10 次，超时 1 至 300 秒。旧外部工具的正数 `--timeout` 仅保留参数检查，采集超时单独执行。普通版拒绝 `--tsk-bin` 及等号写法。`--volume`、`--disk` 在打开设备前拒绝。续扫、续采可用 `--output` 指定新目录。

`0` 表示完成，`1` 表示存在缺失、跳过、部分结果或核验未通过，`2` 表示参数、处理、源变化或报告未保存，`130` 表示取消。参数错误提供 JSON 诊断，旧版 argparse 可能只输出错误文本。导出即使 `status=completed`，仍需检查退出码与逐项计数。历史样本存在已知缺失时，验收要求对应的 1 和正确的逐目标证据，不把它算为全部恢复。

### 旧文件只读导入

[旧任务入口](../../rust/crates/engine/src/native/legacy.rs)使用 `legacy FILE [--source IMAGE [--output NEW]]`。不执行旧参数里的程序，不把旧候选地址当作写出依据。`session.json`、`scan-progress.json`、`acquisition.json`、`recovery.json` 分别覆盖完整、取消、损坏、过期、源变更、版本不符，共 24 组。各组目录清单及 SHA-256 在操作前后相同。

查看报告与验证原件分开。既有恢复报告只读展示。旧扫描会话有匹配来源时可重新扫描，旧进度需要匹配的旧版本或新扫描。旧采集检查身份、范围、占位与摘要后可从指定源重新采集。显式提供输出时只写新位置。过期、错误代次、缺口伪造、重叠、占位篡改与摘要冲突均有拒绝或要求重建的路径。旧任务不在原地升级。


## D5　异常和一致性

| 范围 | 处理与实测 |
| --- | --- |
| 依赖变更 | 在新建 exFAT 镜像保持长度和修改时间，先测同块，再将位图、目录、内容、无关尾部放到第 0、1、2、3 个 4 MiB 块。两个会话并发重开。前三类修改均拒绝预览，最后一类只声明相关区间已验。四种变更均阻止严格导出。相同内容和时间的文件替换也拒绝。见 `acceptance/tamper-spread.json`。 |
| 数据损坏 | 分别破坏 SQLite、候选大小、扫描参数和凭据，未新建错误输出。另验采集代次、已登记范围、重复、缺口和占位。R2 会话专项 76 次 CLI 调用，9 次中断，覆盖并发、锁冲突和选择。SQLite 页预算触发真实 `SQLITE_FULL`，验证事务回滚。 |
| 输入和工作进程 | R1 文件镜像 64 例。8 GiB 任务首条进度后结束工作进程，客户端报告 `engine_exit`，无残留工作进程，重解析源与目标均被拒绝。原 FAT32 15 例和对齐与持续错误 36 例复跑，另由 Rust 读取器和 FAT 测试覆盖对应行为。 |
| 采集中断 | R4 专项 117 次调用和 4 个中断位置，含短写、落盘与登记次序、缺口重试、过期证据。开发初跑 `d5-r4/` 中断诊断受 stderr 混入影响，修正后以 `d5-recheck/checks.json` 为准，保留初跑记录。 |
| 输出和报告 | 新建 Windows 测试目录明确禁止创建文件与子目录。实际扫描、导出均返回 2 和 `access_denied`，目录为空，源摘要不变。另验重名、保留名、已有目标和哨兵。注入短写、满盘、批末源变化、取消和报告写失败。主报告失败时落到会话下 `recovery-report/recovery.json`。两处失败返回 2 和 `report_not_saved`，保留 4 个已写出文件。 |
| 消息与属性 | 协议覆盖异常长度、截断、未知版本、重复或乱序和断开。[固定种子测试](../../rust/crates/engine/src/native/properties.rs)用 `0x528020261216` 检查 8,192 次帧、收据 JSON 与预览输入变异及 65,536 组扇区运算。旧文件语义另用 24 组和定向非法输入验证。有限预算没有发现新的崩溃，不推断已穷尽。 |

**构建回归**　此次改动跨读源、验证、提取、报告和进程边界，运行 Rust 工作区全量测试。默认特性 85 项通过，全特性 Debug 与 Release 各 87 项通过，均 0 失败。各轮同一个需冻结输入的测试默认忽略，已单独运行 3 组配置，见 `r2-d1/acceptance.json`。`cargo fmt --all -- --check` 和全目标、全特性 Clippy 拒绝警告检查通过。R0 映射到 R8 的旧版测试 142 项全部通过。旧测试用作对照，不能直接换算为 Rust 覆盖率。

## D1 至 D5　文件镜像与隔离执行

优先复验包为 `clean-x64.zip`，含 242 个条目，压缩 66,729,015 字节，展开 4,186,690,960 字节。包含冻结输入、测试清单及脚本，体积不代表应用运行包。静态链接版 `recovery.exe` 为 6,001,664 字节。

| 对象 | SHA-256 |
| --- | --- |
| `clean-x64.zip` | `7dafd898289b08ccd8849d7b3d7f9bd8c0001bfa8637fea38daceb8594550f9b` |
| 包内 `recovery.exe` | `b7541176908ceedfc47854e38e7928fa9f71ad8eb75c20900a041fa48ba10075` |
| D0 旧版对照 ZIP | `a427d7c39f25ffda8a3ddca50b4a31461182fa256a34904ba2b4eaa22dbce627` |

常规 MSVC 构建的 `standalone.zip` 单独留作参照。它会加载 `VCRUNTIME140.dll`。在项目临时目录用 `-C target-feature=+crt-static` 重新构建，静态版导入表与主进程、预览进程的已加载模块中均未出现该 DLL 或旧引擎。见 `regression/imports.json` 和 `clean-isolation/result.json`。

两份 ZIP 均做 CRC 校验、真实解压和 Windows PowerShell 5.1 本机隔离运行。每个子进程清空继承环境后只带必要系统变量，PATH 仅有系统目录，临时和用户目录指向新输出位置。样本前后核对清单。静态包记录 70 条命令，另有常驻预览会话。返回 1 或 2 的预设反例按预期判断。不能据此证明宿主未安装某种软件。

| 类别 | 隔离实测与补充证据 |
| --- | --- |
| D1 | 4 组 NTFS 共 18 阶段，272 次目标观察，176 次内容匹配，172 次路径匹配。基本组 4/4。两组扩展实验依次为 26/26、20/26、28/34、2/34，末阶段原路径均为 0/34。日志含两个完整内容和一个 11,704 字节片段。开发期 R6 专项另有 23 例异常与 11 例重放。 |
| D2 | 14 个 FAT 布局与冻结 exFAT 的 26/26 内容、路径。常规版 R5 专项另有 120 项，含 4 GiB 减 1 字节文件和预算边界。 |
| D3 | 2,001 与 35,001 目录样本包含下级目录后分别访问 2,002 与 35,002 个目录。1,000 个 FAT32 文件逐一核对摘要。另有 8 GiB 输入和独立的 128 GiB P5 测试。没有重跑历史 USB 实盘或在此包内重跑百万候选索引基准。 |
| D4 | 10 组多格式合扫，另有两片段组合 2 个正确结果和冲突组 0 个。历史碎片 JPEG 原件 28,181 字节，192 × 160，内容 1/1，路径未知。开发期 R7 的专用边界和历史样本结果另见 `d4-r7/`。 |
| D5 | 包内执行目录冲突、保护哨兵、拒绝旧后端、文件采集和同大小同时间修改。QA 注入、主动中断、权限与损坏测试在开发机单列，没有放进普通构建。 |

两个验证器在本机分别从相同的 35 个导出目录读回文件。原件清单取自已知输入端，核对 377 次目标观察，内容匹配 259 次，路径匹配 243 次。两份 JSON 与退出状态一致。观察数包含多次出现的目标和预期缺失，不能用作真实用户恢复率。`acceptance/independent.json` 保留每组清单、报告摘要与结果。跨机复核仍待完成。


## P5　128 GiB 预览

Windows 11 x64 10.0.26300，i7-13700KF，16 核 24 线程，约 64 GiB 内存。D 盘为 NTFS，Predator GM7000 4 TB NVMe。电源方案、空间快照和工具链详见 `regression/host.json`。Rust 1.100.1，x64 MSVC Release，单个常驻预览工作进程，依次提交请求。系统缓存状态未知，未清缓存。源和输出同一 SSD，部分轮次与其他回归并行，未扣除等待时间。

[基准工具](../../tools/benchmark_rust_preview.py)实际写满 128 GiB FAT32 合成镜像，背景为重复 4 MiB 数据。100 个不同文件跨盘分布，大小从 79 字节到 1 MiB。最终镜像 SHA-256 为 `1c6c6f443579ea1abc0defdd9728703d82ecea3f88c2428d15b91e0660e50d70`。独立记录目标偏移、长度、摘要和首行。

以静态复验版为准。用相同镜像和参数的既有会话重开，另用静态版复核全新建档。打开 3 个独立进程，每次预热 100 个文件，再交替正序和倒序执行 7 轮各 100 个文件，每轮取排序后的第 95 项。计时从写入请求前，到完整响应解析并确认文字首行可读。逐个另验大小、SHA-256、完整性范围和全盘哈希计数。这里只测 CLI，没有计入未来的 GUI 绘制时间。

| 进程与打开用时 | 预热 P95 | 7 轮正式 P95 范围与中位数 |
| --- | --- | --- |
| 1，125.89 秒 | 44.68 ms | 39.45 至 41.52 ms，中位 40.22 ms |
| 2，129.03 秒 | 45.87 ms | 45.53 至 49.77 ms，中位 46.58 ms |
| 3，129.99 秒 | 43.04 ms | 39.03 至 42.74 ms，中位 41.49 ms |

**达标范围**　2,100 次计时请求，另有 300 次预热。21 个 P95 的中位数为 41.52 ms，最慢一轮 49.77 ms，单次最大 55.72 ms。各轮均低于 500 ms，额外整镜像哈希为 0。每次保守核验 40 或 44 MiB 的块，不能解释为只读取该文件长度。原始逐次计时见 `p5-static/p5-run-0.json` 至 `p5-run-2.json`。

**另计成本**　同一静态版独立首次扫描并建档耗时 128.15 秒，得到 100 个候选、一次整镜像哈希。每次跨进程重开都重新建立内存分块摘要，三次中位 129.03 秒。128 MiB 历史镜像上的两片段 JPEG 每次额外完整复核一次，预热后 7 次中位 82.29 ms。见 `p5-static/scan.json`、`fallback.json`。两种完整性保证分别报告，不以局部核验延迟计算相对旧全镜像核验的倍数。常规版 `p5-kit/` 与此前试跑独立保存。

## 未通过项和复验步骤

**尚缺独立环境证据。** 使用未安装 Python、Qt、TSK 的独立 Windows x64 主机，记录系统镜像来源、系统版本和软件清单。确认 `clean-x64.zip` 的 SHA-256 后，整包解压到短路径，例如 `D:\R8`。普通权限下在解压目录使用 64 位 PowerShell 和全新输出目录。

```powershell
.\check_rust_standalone.ps1 -Output D:\R8-result
```

独立机不传 `-LocalIsolation`。保留整个输出目录，包括 `result.json`、`commands.jsonl`、各组导出、报告和失败记录。脚本即使通过也不自动对主机是否干净作保证。核对输入前后摘要、运行时模块、各组实际输出、预期失败和退出码。包内不含故障注入构建、128 GiB 压力输入或旧引擎。D1 至 D5 中未被便携子集覆盖的项目要逐项补证或保留未验状态。

**尚缺独立验收机复核。** 由独立对照端使用可信原包、固定版本的旧验证器和新 CLI，指向带回的完整结果目录。以下命令在对照工程根目录执行，变量 `$kit`、`$returned`、`$qa` 和 `$newEvidence` 分别指向可信的解压目录、返回目录、单独的 `r4-qa` 构建和新的对照输出位置。当前脚本先执行本机 D5、D6 回归，再核对带回的导出。单独的 QA 构建不得复制给干净机。

```powershell
python -B tools/check_rust_preview.py --exe "$kit\recovery.exe" --qa $qa --output $newEvidence --recheck $kit $returned
```

本机已经将 35 组输出复制到不同路径并重复运行两个验证器，结果见 `transfer/independent.json`。改变目录的测试没有替代独立机器。任何跨机差异都应保留具体目标和字节证据，不能选取较高结果。`summary.json` 的 `accepted` 保持 `false`，`evidence.sha256.json` 记录源文件与关键证据摘要。

### 复现本机构建和测量

在已准备离线依赖的项目根目录运行。`$work` 是新建的项目临时根目录，`$kit` 和 `$newEvidence` 是尚不存在的结果路径。构建和生成输入的脚本只在开发机执行。`RUSTFLAGS` 与 `CARGO_TARGET_DIR` 只需设置在本次构建进程中。

```powershell
$env:CARGO_TARGET_DIR = "$work\static-target"
$env:RUSTFLAGS = "-C target-feature=+crt-static"
cargo build --manifest-path rust/Cargo.toml --bin recovery --release --locked --offline
$binary = "$work\static-target\release\recovery.exe"
python -B tools/prepare_rust_standalone.py --output $kit
python -B tools/prepare_rust_standalone.py --output $kit --exe $binary
python -B tools/benchmark_rust_preview.py "$work\p5.img" "$work\p5-truth.json" --create 128
& $binary scan "$work\p5.img" --output "$work\p5-scan"
python -B tools/benchmark_rust_preview.py "$work\p5.img" "$work\p5-truth.json" --exe $binary
```

测量需要至少 128 GiB 加工作空间。首次扫描与跨进程重开分别计时。`p5-truth.json` 保留生成参数和文件清单，不保留本轮临时压力镜像。需重新构建时给新的可执行文件和 ZIP 计算各自摘要。
