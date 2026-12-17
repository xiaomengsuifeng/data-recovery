# R7　统一内容扫描、碎片重组和批量提取验收

**结论**　2026-12-16，[R7](../plans/2026-12-15-rust-rewrite.md) 的 [D4 和 P4](../plans/2026-12-15-rust-acceptance.md) 文件镜像验收通过。五种文件系统、10 组输入中，旧版正确的 41 个连续目标全部保留。8 GiB 和 128 GiB 无命中镜像上，三路合扫耗时中位数分别为旧版的 15.62% 和 9.66%，基础读取放大均为 1.00 倍。

这些数字只适用于同范围的内容搜索。完整 CLI 另计源校验和会话开销。旧版桌面继续使用原后端。没有接触实体设备，未验收独立发布包或专项盲测。

## 四项交付

**共享读取**　[分配视图](../../rust/crates/core/src/allocation.rs)复用 R5 的 FAT、exFAT 和 R6 的 NTFS 解析器。一个任务的分区只生成一次位图。镜像 FAT 表冲突、已分配簇和有缺口的簇都排除。R4 的采集记录先按区间复核，分配元数据缺失立即拒绝。未封存或有未读范围时可提取已验证可读区内的候选，扫描状态保持未完成。

[签名索引](../../rust/crates/core/src/carve/signatures.rs)每次顺序读至多 1 MiB，复用同一块内存查找 PNG、JPEG、ZIP 本地头和目录结束标记。相邻块最多保留 7 字节，区间不连续时清空。每类标记最多保留 100,000 个偏移。先完成签名阶段，再启动校验，避免多个消费者长期占用读盘缓冲区。位图上限 64 MiB，超限明确拒绝，尚未实现窗口化位图。

**格式与预算**　[PNG](../../rust/crates/core/src/carve/png.rs)逐块检查长度、IHDR、调色板、IDAT 连续性、IEND 和 CRC。连续文件上限 256 MiB。复用 [R3 JPEG](../../rust/crates/core/src/jpeg/search.rs) 的基线熵校验、渐进式标记检查和空闲区间搜索，连续文件上限 64 MiB。PNG 和基线 JPEG 的两段搜索上限为 8 MiB、8 个头部切点、4 MiB 半径及 128 个尾部起点。多个不同内容同时成立时记录歧义，放弃该拼接。结果仅表示通过所列结构校验。

[Office](../../rust/crates/core/src/carve/office/mod.rs)根据 ZIP 结束记录反推起点，与本地头索引、连续空闲区间和中央目录交叉核对。检查成员名称、局部头、数据描述符、实际展开长度、完整 DEFLATE 流、CRC、[内容类型、关系和 XML](../../rust/crates/core/src/carve/office/xml.rs)。支持 DOCX 和 XLSX，拒绝加密、宏特征、ZIP64、越界路径和 DTD。限制归档 64 MiB、4,096 个成员、总展开 256 MiB、单 XML 8 MiB、深度 128 和 100,000 个元素。展开超过 1 MiB 的成员另限 200 倍压缩比。

[锁文件](../../rust/Cargo.lock)中的 [memchr 2.8.4](https://docs.rs/memchr/latest/memchr/memmem/struct.Finder.html) 用于复用字节匹配器，[flate2 1.1.11](https://docs.rs/flate2/latest/flate2/struct.Decompress.html) 用于流式解压与核对输入消耗，[roxmltree 0.21.3](https://docs.rs/roxmltree/latest/roxmltree/struct.ParsingOptions.html) 用于带节点限制的命名空间解析。逐项核对了当前发布文档与锁定版本。没有加入通用 ZIP 解包器，成员不落盘。

**并行与恢复**　[校验调度](../../rust/crates/core/src/carve/mod.rs)使用 1 至 3 个工作线程，共享源句柄，仅读取时串行。按分配视图覆盖区长度 B 分别给 PNG 分配 2B、JPEG 分配 max(2B, 16 MiB)、Office 分配 4B + 256 MiB 的开销预算。校验读取、重组读取和展开字节分账。DOCX、XLSX 共享容器校验，各格式候选上限独立。按首段镜像偏移、格式提交，保留重复内容、嵌套缩略图和来源区间。

[会话](../../rust/crates/engine/src/carve.rs)沿用 R2 SQLite 表和索引。首个已读块、后续每约 64 MiB 及签名阶段结束提交安全游标，摘要绑定源、预算、选项、尾部字节和签名索引。续扫时随源 SHA-256 复核重建前缀，再读取剩余空闲区间。已中断且尚未提交的校验阶段会从头重算，同一候选只计一次。可改变线程数。原会话保持只读，续扫写到新目录。`pending.json` 用于排查，提取不信任其中的范围。预算耗尽的结果会话不能据此扩大搜索预算。

**批量导出**　`carve --destination` 直接复用扫描的源、分配视图和已验证区间。[公共写入器](../../rust/crates/engine/src/export.rs)逐件同步并独立读回，记录实际长度、摘要、错误和缺口。`carve.json` 关联来源、ID、区间和校验级别，`recovery.json` 记录每项结果。原路径未知，成功写出统一标记 `exported_unverified`。只有独立原件比较才能判定完全一致。R7 提供同一次调用内的批量提取与会话查询，完整重开、兼容及预览属于 R8。

## D4 逐项结果

验证器（原 `tools/check_rust_carve.py`）使用[独立构造的输入](../../tools/rust_carve_fixtures.py)、历史镜像和冻结的 `0.3.0rc2` 包。运行前后核对 ZIP 的 SHA-256 `a427d7c39f25ffda8a3ddca50b4a31461182fa256a34904ba2b4eaa22dbce627` 和解包目录 489 个文件。旧版通过包内解释器调用原搜索函数，Rust 使用发布版 CLI。验证侧掌握原件，扫描进程只接收镜像和选项。

| 检查项 | 实测与判定 |
|---|---|
| 连续文件 | FAT12、FAT16、exFAT 各 4/4，NTFS 5/5，历史 FAT32 两批各 3 组、每组 4/4。合计 11 个 PNG、10 个 JPEG、10 个 DOCX、10 个 XLSX。旧版和 Rust 逐个核对偏移、类型、长度、SHA-256 和原路径状态。Rust 从磁盘读回导出物，再分别与独立原件及镜像区间逐字节比较，41/41 一致。 |
| 单扫与合扫 | 10 组分别跑四个单项、1 线程合扫和 3 线程合扫。FAT16 另跑 6 个两两组合和 4 个三项组合，覆盖全部 15 种非空组合。每格式上限同为 100,000，结果没有漏项或额外项。 |
| 证据与进度 | 线程间 ID、区间顺序、警告、字节、各路预算和未完成原因相同。重开 SQLite 核对进度和候选 ID。两批 FAT32 均有 512 字节扇区的裸卷与 LBA 128 分区、4,096 字节扇区的 LBA 128 分区，收尾组含第二张活动 FAT。历史重复样本按场景计数，不能据此估算真实恢复率。 |
| 边界 | PNG、JPEG、ZIP 两类标记逐一运行全部 15 个跨块切分点，覆盖最后合法起点、重叠 JPEG、短前缀、非相邻区间、无命中、空输入、读取不足。1 TiB 模拟偏移只验证寻址和缺口。2,048 组位图与有效位数组合核对空闲字节和区间求和。 |
| 正反例混合 | 34 个预登记有效输出逐一一致，40 个损坏或无效输入没有额外输出。另验已分配簇、冲突 FAT、跨边界和跨不连续区间的假签名。相同 PNG、外层 JPEG 与内嵌 JPEG 均保留。覆盖 PNG 块序和 CRC、截断 ZIP、错误偏移与 CRC、过量展开、路径穿越、关系缺失、宏特征、XML 过深或节点过多等。 |
| 碎片 | 禁用重组时独立两段 PNG 和 JPEG 均未输出。启用后两件原始字节完全一致。同前缀配两种有效尾部时各记 1 次歧义，输出 0 件。另做两格式单扫和 1 线程核对。 |
| 取消和续扫 | 冻结 128 MiB 镜像通过实际工作进程协议分别在第 1 和第 3 次提交后取消。新进程改为 1 线程，随 SHA-256 重建 36,864 和 124,817,408 字节的已查范围，新增签名读取分别为 124,780,544 和 0 字节。两次候选、范围、警告、预算和导出物与从头执行相同。重组开关改变返回 `invalid_session`，等长等时间副本改 1 字节返回 `source_changed`。 |
| 缺口和资源耗尽 | 登记坏区、尚未采集区各排除 512 字节，保留远端 JPEG，均报 `capture_gaps`。分配元数据缺失返回 `missing_range`。复现并修复全范围已读但未封存时显示完成的问题，改报 `capture_unsealed`，封存后才完成。签名、校验预算、候选上限分别中止对应工作，1 和 3 线程均保留另一格式的目标和相同失败分类。 |
| 批次中途失败 | 真实文件写入测试让中间一件的第二段落入分配簇。首尾两件正确，中间一件保留 512 字节及其摘要，标记 `failed`、`missing_range` 和缺少的逻辑区间 [512, 1024)。 |

**历史 JPEG**　扫描 `fragmented.img`，不传入答案文件。初版 R7 在同一头部反复读取重叠后缀，重组读到 265,916,416 字节触发预算中止。改为仅在该头部的搜索窗口中缓存已请求范围，缓存不跨候选或任务。维持 266,199,040 字节预算和原搜索上限，重组实际读取 17,334,272 字节，连续校验读取 65,536 字节。此次对照用于解释漏项修复，首轮没有完成重组，不能据此计算加速比。

原件 192 × 160、28,181 字节。镜像两段为 [7,127,040, 7,131,136) 和 [7,135,232, 7,159,317)，SHA-256 `466c7c95a63987491d81789eba32481419cb82e49c2f1917fe81ad3dc5664e95`，逐字节一致。合扫与 JPEG 单扫结论相同。合扫还导出 52,673 字节 PNG，两件导出读取合计 80,854 字节。

**独立输入**　额外使用 [Exif 样本](https://github.com/ianare/exif-samples/tree/master/jpg)的 8 张不同相机来源图片和 [libjpeg-turbo 测试集](https://github.com/libjpeg-turbo/libjpeg-turbo/tree/main/testimages)的 3 张图片。验证器固定文件名与摘要，独立解码尺寸。11 个外层原件中 10 个完全一致，1 个算术编码 JPEG（`testimgari.jpg`）未被接纳，不确定 0 个。9 个额外 JPEG 在外层文件内部且可独立解码，未增加原件命中数。样本尺寸小，未达到 R10 的 300 原件盲测要求，不能宣称恢复率领先。

## P4 逐项结果

**口径**　Windows 11 企业版 10.0.26300 x64，i7-13700KF（16 核 24 线程），可见内存 66,859,092 KiB。D 盘是 NTFS、Predator SSD GM7000 4TB、NVMe，测量期间剩余空间一次快照为 1,512,862,908,416 字节。台式机，GameTurbo 高性能电源方案。Rust 1.100.1，release 优化，保留溢出检查。未清缓存，缓存状态未知。不同阶段有编译和其他测试并行，首轮单列且所有慢轮均保留。最慢 Rust 轮也低于对应旧版最快轮耗时的 60%。

[生成器](../../tools/make_rust_pressure.py)按 `shihui-D3-v1` 写满两张 FAT32 镜像，512 字节扇区、32 KiB 簇、两张 FAT，重复的 4 MiB 块排除了格式前缀。写入后同步并独立读回，两版各组前后复核完整摘要。8 GiB 为 `5e74086bc8ed740ec334ef0227a810c3794b8d3351ae5963516eadd76334d97e`，128 GiB 为 `3263b21514f1809d2c033efd33db2e8692785c0b94c506c55856c1c82e1bdaf4`。

[计时脚本](../../tools/benchmark_rust_carve.py)比较[冻结版三次分格式调用](../../tools/rust_carve_reference.py)和[原生合扫](../../rust/crates/engine/examples/r7_search.rs)。双方都从进入搜索计至返回，含打开、构建分配视图、查找和校验，关闭重组，上限参数均为 10,000。无签名、无匹配，校验预算未消耗。旧版顺序执行，Rust 1 个同步读源、最多 3 个格式校验线程。每轮各启动一个计时进程，另记录进程墙钟时间。组前后完整哈希、CLI 会话、预览、导出不混入搜索。无命中组无预览和导出。旧版 CPU 统计当前解释器，Rust 统计进程内核加用户时间。

| 输入与版本 | 搜索秒数，首轮在前 | 中位 / 最慢 / 极差，秒 |
|---|---|---|
| 8 GiB 旧版 | 22.0201、22.4743、22.4966 | 22.4743 / 22.4966 / 0.4765 |
| 8 GiB Rust | 3.5094、6.4106、3.4528 | 3.5094 / 6.4106 / 2.9578 |
| 128 GiB 旧版 | 504.3913、531.8481、513.8790 | 513.8790 / 531.8481 / 27.4568 |
| 128 GiB Rust | 51.4203、49.6599、47.8497 | 49.6599 / 51.4203 / 3.5706 |

**判定**　中位加速比分别为 6.40 和 10.35。8 GiB 组旧版与 Rust 的中位 CPU 时间为 22.4531 和 3.5156 秒，128 GiB 组为 509.2188 和 47.0469 秒。六轮 Rust 的基础读取放大均为 1.00，达到 ≤ 1.05 的要求。以下均按程序发出的逻辑读请求统计，未计物理介质实际传输量。

| Rust 阶段 | 8 GiB | 128 GiB |
|---|---|---|
| 元数据字节 / 唯一空闲与基础读取字节 | 2,098,784 / 8,587,771,904 | 33,557,504 / 137,405,333,504 |
| 进度记录数 / 最后进度 | 129 / 100% | 2,049 / 100% |
| 打开、位图中位秒数 | 0.00135、0.00366 | 0.00139、0.14410 |
| 基础搜索、校验中位秒数 | 3.50340、0.00071 | 49.51253、0.00152 |
| 校验回读、重组回读、候选数 | 0、0、0 | 0、0、0 |

**压力组**　每组预热一次，再在 1 和 3 线程间交替顺序各跑 7 轮。各轮总请求、候选含来源及摘要一致，2 次进度通知均单调到达末尾。表内为三线程中位时间，CPU 包括进程启动和输出。首轮和其余所有采样见 `stress.json`。

| 场景 | 元数据 / 基础 / 校验 / 重组字节 | 搜索 / CPU 秒，候选数 |
|---|---|---|
| 连续命中 | 526,872 / 33,547,776 / 4,197,360 / 0 | 0.01850 / 0.03125，4 |
| 35,100 次伪签名检查 | 35,328 / 4,192,256 / 7,488,600 / 0 | 0.21377 / 0.28125，0 |
| 两段碎片 | 35,328 / 4,190,208 / 1,024 / 224,887 | 0.00655 / 0.01563，2 |
| 分配与空闲交替 | 35,328 / 2,127,872 / 16,384 / 0 | 0.01306 / 0.03125，32 |

只有连续命中组另有 2,270 字节的 Office 展开量。伪签名组包含 15,000 个 PNG、100 个 JPEG、20,000 对 ZIP 头尾。交替组放入 64 个 JPEG，跳过 32 个已分配位置。这里计搜索得到的候选，导出字节核对另见 D4。

**完整命令单次观察**　对相同两张镜像另跑一次 `carve`，计进程启动、工作进程、SQLite、前后两次源 SHA-256 和无命中报告。再次独立读回核对源，外部验证时间单列。这两次观察不用于计算加速比。

| 项目 | 8 GiB | 128 GiB |
|---|---|---|
| CLI 总耗时 | 10.7610 秒 | 174.8127 秒 |
| 源初验 / 末验 | 4.1886 / 4.6010 秒 | 64.7100 / 65.0600 秒 |
| 签名含检查点 / 累计提交 | 1.9205 / 0.0618 秒 | 44.8712 / 1.1377 秒 |
| 进度最终序号 / 外部验证 | 130 / 4.5766 秒 | 2,050 / 68.6313 秒 |

提交与签名计时有重叠，不能相加。普通镜像扫描接批量导出另加批次结束时的一次完整源复核。R4 采集镜像还有打开时的区间核对。128 GiB 完整扫描中，源初验与末验合计 129.77 秒。R8 需继续区分依赖区间验证与完整复核的承诺。

**资源抽样**　额外复跑 8 GiB 搜索，每约 100 毫秒采样。旧版和 Rust 观察到的进程峰值工作集分别为 28,123,136 和 6,254,592 字节，句柄上限 124 和 66，线程数上限 6 和 4。首次辅助采样等待进程结束才取标准输出，输出管道阻塞，停止该辅助进程后改为边采样边读取，保留修正后的数据。正式计时使用同步收取输出，没有该阻塞。128 GiB 完整 CLI 后半程另取 1,354 条进程记录，工作进程和客户端工作集峰值读数分别为 11,841,536 和 7,016,448 字节，句柄最高 104 和 84，线程最高 4 和 3。没有逐轮测所有资源，抽样值不代表产品内存上限。

## 回归、证据和复跑

Rust 工作区调试版、发布版各通过 82 项，均有 1 项需要冻结样本的测试由 NTFS 专用入口（原 `tools/run_rust_ntfs.py`） 另跑，基本、重名和未知路径三组通过。`cargo fmt` 和全目标 Clippy 零警告检查通过。R0 迁移清单中归入 R7 的旧版用例 145/145 通过，无跳过。旧版测试证明对照环境可复现，Rust 行为通过上述 CLI 和原生测试核验。

本机运行目录为 `artifacts/r7-carve-20261216-1237/`。以 `d4-final/`、`p4/`、`adapter/`、`final-debug.log` 和 `final-release.log` 为准。`jpeg-regression.json` 记录开发期前后差异。`p4/` 内有逐轮输入与构建摘要、进度时间序列、资源采样、完整命令、压力轮次和中位统计。大镜像已在验证后释放。正式 CLI 的 SHA-256 为 `4584c5aa989c090117a630865bf41c2fce536cc835f557b79f584fa80bddf64e`，P4 阶段计时器为 `dde93a4e846762b3e718c5b6d17eccf5c3451de576fb0296ab6396faa8ead2ec`。

在项目根目录使用已配置的 Rust MSVC 工具链、依赖缓存、Python 虚拟环境、冻结资料和 R0 清单。`$work` 指向新建的项目临时子目录，`$evidence` 指向新建的验收目录，`$external` 指向按 EXTERNAL 清单（原 `tools/check_rust_carve.py`） 准备的 11 张 JPEG。外部 JPEG 与 R0 原件只供独立验收，不随程序分发。使用阶段计时器前预留两张真实填充镜像的空间。

```powershell
$env:PYTHONPATH = "tools;tests;src"
$env:QT_QPA_PLATFORM = "offscreen"
$python = (Resolve-Path .venv/Scripts/python.exe).Path
Push-Location rust
cargo fmt --all -- --check
cargo clippy --offline --locked --workspace --all-features --all-targets -- -D warnings
cargo test --offline --locked --workspace --all-features
cargo test --offline --locked --workspace --all-features --release
cargo build --offline --locked --release --features tsk-compare --bin recovery
cargo build --offline --locked --release --features r2-qa --example r7_search
Pop-Location
$exe = (Resolve-Path rust/target/release/recovery.exe).Path
$search = (Resolve-Path rust/target/release/examples/r7_search.exe).Path
& $python -B tools/run_rust_ntfs.py --output "$evidence/adapter"
& $python -B tools/check_rust_carve.py --exe $exe --output "$evidence/d4-final" --external $external
foreach ($n in @(8, 128)) {
    & $python -B tools/make_rust_pressure.py --output "$work/d3-$n" --gib $n
}
& $python -B tools/benchmark_rust_carve.py baseline $work "$evidence/p4"
& $python -B tools/benchmark_rust_carve.py measure $work "$evidence/p4" --binary $search
& $python -B tools/benchmark_rust_carve.py stress $work "$evidence/p4" --binary $search
foreach ($n in @(8, 128)) {
    & $exe carve "$work/d3-$n/pressure.img" --output "$work/cli-$n" --threads 3 --max-candidates 10000
}
```

在已确认的镜像分区上使用 `recovery carve IMAGE --offset LBA --sector-size 512 --formats png,jpeg,docx,xlsx --threads 3 --reassemble --output NEW_SESSION --destination NEW_OUTPUT`。`--offset` 按扇区计，`--max-candidates` 对每格式生效，输出目录必须是新目录。测试构建沿用 `tsk-compare` 功能开关接入会话命令，`carve` 走原生读取和提取。旧对照适配器保留，尚未验收无依赖发布包。
