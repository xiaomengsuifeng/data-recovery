# 拾回 Rust R10　新旧版恢复能力本机对照

本页保留首版的冻结结果。后续大文件断点、多段、渐进式 JPEG 与路径回归见[碎片专项独立复验](53-rust-r10-fragments.md)。本页样本在后续工作中只作回归使用。

**状态**　2026-12-16，完成 R9 的一批本机功能补项、21 组历史对照、exFAT 双段 JPEG 留出评测及大图边界试验。**本机合成样本上的产品净增益成立。R10 整体验收仍未通过，旧版继续作为默认入口。** 没有独立设备、同条件第三方对照或真人成绩，无法判断实际用户的总体恢复率或行业领先程度。

[总计划](../plans/2026-12-15-rust-rewrite.md)和[验收手册第 6 节](../plans/2026-12-15-rust-acceptance.md)给出判据。以下证据以 `artifacts/r10-local-20261216-1653/` 为根，所有输入均为测试镜像。未接触实体盘原始数据，未改数据库结构或系统设置。测试程序与旧程序分开保存。

## 一、实际多找回了什么

每组均使用相同的 60 个留出原件。每个原件只在组内计一次。完整恢复要求实际导出文件长度、SHA-256 和每个字节都与独立原件相同，文件名、缩略图、解码成功和导出状态均不能单独得分。

| exFAT 留出场景 | 旧包完整 | Rust 完整 | 新增 / 丢失 | 正确原路径，旧 → 新 |
|---|---:|---:|---:|---:|
| 连续删除 | 60/60 | 60/60 | 0 / 0 | 60 → 60 |
| 两段，分配链保留 | 29/60 | 60/60 | 31 / 0 | 9 → 60 |
| **两段，分配链清空，目录项仍在** | **29/60** | **59/60** | **30 / 0** | **9 → 9** |
| 两段，尾部局部覆盖 | 0/60 | 0/60 | 0 / 0 | 0 → 0 |

主指标为断链组，48.33% → 98.33%，提高 **50.00 个百分点**。按 30 个生成会话整组有放回抽样 10,000 次，配对差的 95% 区间为 +33.33 至 +65.00 个百分点，链保留组为 +35.00 至 +68.33。会话内两张图保持配对。两种碎片布局共用原件，不能把两组新增相加称作 61 个不同文件。区间只描述这套生成分布。

**来源拆分**　留出集只用 Rust 元数据时，连续、链保留、断链、覆盖四组依次为 60、60、0、0。只用 Rust 内容搜索时为 60、27、27、0。链保留组的收益来自正确读取已有链。断链组的增益依赖目录项与内容共同约束，不能推广到目录项也消失的场景。

**误拼和重复**　断链组旧版 89 条输出里有 29 个完整目标、7 个重复、33 个内容错误的元数据输出、18 个部分结果和 2 个内容误拼。Rust 59 条均与原件相同，未观察到误拼。只有 9 条可计正确原路径，其余 50 条仍要靠内容辨认。连续组 Rust 写出 120 份，链保留组写出 87 份，各含 60 和 27 份重复，使用者仍可能看到同一文件的多种来源。

**漏失与覆盖**　`J0289.jpg` 为反向排列的渐进式 JPEG，间隔 151 个空闲簇，两个版本均未恢复。58 个基线 JPEG 全部找回，2 个渐进式找回 1 个。覆盖组 Rust 仍导出 1 个受损文件 `J0259.jpg`，与磁盘上已被覆盖的内容一致，和原件不同。报告为 `exported_unverified`，注明 `progressive_markers_only`。这里仅检查了标记结构，原路径吻合也无法证明内容正确。两版均未作已验证完整声明，声明数为 0，错误完整声明率的分母为 0，记为不适用。不能据此声称误恢复风险为零。

**分组核对**　断链组正向 15 → 30/30，反向 14 → 29/30。二进制填充 9 → 24/24，ZIP 填充 20 → 35/36。头部超过 4 KiB 的 12 个目标从 0 到 12，间隔超过 128 个簇的 12 个从 0 到 11。上述分组有交集。逐个原件见 `hold-results/targets.json`，逐份输出、物理区间和校验方式见 `hold-results/exports.json`，分母和区间见 `hold-results/scores.json`。`audit.json` 另存逐目标差异和非完整导出。

## 二、算法边界

[目录扫描](../../rust/crates/core/src/fat/mod.rs)保留已解析且不属于孤立项的 exFAT 删除记录。竞争首簇不作为唯一线索。原有 JPEG 搜索先运行，拒绝与有效长度线索冲突的多段拼接。首个分配链接已清空时，才把未命中的起点交给[额外双段搜索](../../rust/crates/core/src/carve/guided.rs)。算法按文件长度、簇对齐和结束标记缩小范围，拒绝物理重叠、占用区间和多个不同内容均通过的组合。

仍限 8 MiB 文件、4 MiB 半径。原搜索保留 8 个头部边界、128 个尾部起点。额外搜索最多 32 个边界、128 对、每头累计语法检查 64 MiB。与原 JPEG 搜索共用 `max(16 MiB, 2 × 分区长度)` 读取预算。基线 JPEG 要检查熵编码。渐进式只允许按物理顺序相邻的两段空闲区，报告单独提示。对真实设备的陈旧目录、簇重用、多重嵌套和异常长度仍有误判风险。

[会话与导出](../../rust/crates/engine/src/native/task.rs)把新搜索开关保存在任务选项里。仅在有唯一且吻合的 JPG/JPEG 目录项、区间恰好按顺序衔接且无其他起点冲突时，记录目录路径和推断簇链。其他路径作为残留线索。`guided-ui/` 从桌面勾选 JPEG 与重组，找到反向存放的 `J0164.jpg`，按名称筛选、查看未知原路径、预览、导出后逐字节通过。旧 Rust 会话副本按旧搜索规则重放，候选和输出字节相同，连旧误拼也会保留。`session-replay/result.json` 记录两条警告顺序互换的差异。要使用新算法应新建任务重扫。

## 三、样本与评分纪律

- 使用 [生成器](../../tools/rust_fragment_fixtures.py)创建 300 个不同的合成原件，Pillow / libjpeg、Windows GDI+、Rust image 各 100 个。每个会话两张独立生成的 RGB 图。按会话分开发 90、调参 30、留出 30，共 600 个镜像、1,200 个目标与布局组合。留出组每种编码 20 张，部分尺寸另取。主试验采用 512 字节簇，图片边长 64 至 104 像素，首段 1 至 10 簇，间隔 3 至 151 簇，正反方向及已分配、空闲间隔均有。每个镜像仅放两个待恢复目标，目录项完好、断点规则有限，属于受控合成试验。
- 开发集旧包 100/180，改造前 Rust 94/180 且误拼 4 个。长度搜索后 173/180，排除长度冲突并限制渐进式后 177/180，最后补回 27 条原本可确认的路径。调参集旧包 32/60，Rust 59/60。开发集对照沿用了改造前的参照臂，最终只重跑 Rust 组合。调参与留出均使用冻结候选跑四臂。开发过程结果不参与留出计分。
- [冻结工具](../../tools/freeze_rust_pairs.py)先记录源码、二进制、脚本、种子、预算和两组已完成结果，再生成留出镜像。曾发现全特性构建重新链接了测试编码器，冻结检查拒绝了不同摘要。最终使用与开发、调参输入一致的编码器副本 `lab/r10_jpeg.exe`。`freeze.json` 的 SHA-256 为 `0876c034e25c68ac25f3c1b6346438c83e17e42f32d7323110bbd0410884928f`。未根据留出成绩改引擎或调整参数。
- [运行器](../../tools/run_rust_pairs.py)只向被测进程提供镜像路径、配置和输出位置。原件和答案位于独立目录，未做操作系统级访问隔离。旧版使用[旧包内解释器、服务和 TSK](../../tools/rust_legacy_pair.py)。新旧都开启 JPEG 深扫和碎片重组，另跑两种单一证据。每臂含扫描导出共 120 秒，留出串行，轮换顺序。每次核对来源前后摘要。缓存未受控，输出量不同，无等价性能加速结论。
- 全部运行结束后[评分器](../../tools/score_rust_pairs.py)才读取答案。另用[复核工具](../../tools/audit_rust_pairs.py)对照冻结记录、解码所有原件、检查跨集唯一性，直接比较实际文件、命中 ID 和新增内容区间。开发集复核最终组合，另两组复核所有臂。覆盖组跨三集合共 6 份受损导出，均不计完整。`audit-negative.json` 记录提前生成留出集、会话不足、配对残缺、输入错配、等长篡改和报告变动均被拒绝。此次由同一开发环境完成，留出集已开封，后续只能用作回归。

## 四、大图边界与历史回归

留出试验完成后另做[大图诊断](../../tools/check_rust_photo_scale.py)。保持原二进制，生成 8 个独立的 1920 × 1080 基线 JPEG，每个约 1.53 MB，使用 4 KiB 簇和 47 簇间隔。各例含一个目标。新旧均在 120 秒上限内完成。本组专门挑选边界，样本少，不并入盲评。

| 布局 | 旧包 | Rust |
|---|---:|---:|
| 连续 | 1/1 | 1/1 |
| 断链双段，首段 4 簇，正向且中间已分配 | 1/1 | 1/1 |
| 断链双段，首段 12 簇，反向 | 0/1 | 1/1 |
| 断链双段，首段 32 簇，正向和反向 | 0/2 | 2/2 |
| 断链双段，首段 33 簇或 187 簇（接近中间） | 0/2 | 0/2 |
| 断链三段，两个间隔均空闲 | 0/1 | 0/1 |

因此，6 个断链双段大图中由 **1/6 到 4/6**。可用原件与区间见 `large/inputs.json` 和 `large/results.json`。33 簇与 187 簇超出了额外搜索的 32 簇上限。这一上限针对额外搜索，不能推断所有超出 32 簇的文件都会失败，保留的分配链或顺序空闲段仍可能给出答案。三段样本需要识别两个断点。

[历史对照](../../tools/check_rust_history.py)直接调用旧包和冻结的新引擎，各自扫描、实际导出后核对已知原件。D0 的 NTFS 基本组均 4/4、exFAT 均 26/26、历史碎片 JPEG 均 1/1，前两组对应路径均正确。另有 18 个 NTFS 历史阶段，两版均 176/272 项内容正确、148/272 项内容与路径均正确，逐目标新增、丢失及正确路径丢失均为 0。各阶段可重复包含同一原件，96 个未匹配项不代表 96 张独立照片。详见 `history/history.json` 及各子目录的 `targets.json`。

## 五、R9 本机差距与回归

| 验收内容 | 本轮结果与证据 |
|---|---|
| 图像和文档 | [预览器](../../rust/crates/engine/src/native/render.rs)启用锁定的 image 0.25.10 中 GIF、BMP、WebP 和 TIFF 解码，取首帧缩略图。新增 [PPTX 与 ODT 文字摘录](../../rust/crates/core/src/carve/office/mod.rs)，没有开放这两类的内容雕刻。`parity-verified/views.json` 中 6 种有效输入预览正确，4 个截断图像和 5 个异常文档均回退字节预览。包括错误命名空间、脚本目录、CRC、DTD 和解压限制。 |
| 完整路径 | F11 按需查看完整名称和路径。旧会话中带中文和 emoji 的 1,028 字符路径在有原路径和仅有线索两种状态下均一致，Esc 返回，旧会话未变。校验复制按钮存在，未向用户剪贴板写入。 |
| 采集和导出 | [高级模式](../../rust/crates/desktop/src/window/actions.rs)新增 1 至 300 秒采集超时、0 至 10 次重试、以 MiB 为单位的单文件导出上限，默认 30 秒、1 次、1,024 MiB。续采沿用原选项，块大小仍为 16 MiB。非法参数拒绝，300 秒和 0 次生效，1 MiB 多 1 字节的目标在 1 MiB 时拒绝、2 MiB 时导出一致。 |
| 报告故障 | QA 引擎注入主报告失败和两处失败。前者显示实际备用报告位置，后者明确提示报告均未保存，两个预留文件为空，导出内容仍一致。只在 QA 构建注入故障。`parity-verified/parity.json` 记录实际文案和二进制摘要。 |
| D7 | `desktop-verified/local.json` 记录 100%、125%、150%、200% 和小窗口，每组各 5 张截图。已查看这 25 张和新增的 6 张预览、路径及报错截图。纯键盘导出、12 次预览、权限拒绝、取消、续扫、35,001 条中断重开、目录导出和源变更均有实际行为验证。128 MiB 镜像续采后摘要一致，独立读取原 MBR，重开偏移为 128 扇区。 |
| P6 | QA 压力引擎搭配同一个桌面程序。10 万条 × 100 轮，预热 3 轮，句柄差 +6、线程差 −4，专用提交内存首尾中位数增加 36,597,760 字节，斜率约 396,801 字节/轮，未触发持续增长规则，仍需跟踪。100 万条 × 3 轮后执行 100 次跳页点击，详情正确出现的 P95 为 31.436 ms，最大 35.107 ms，进程组各自峰值之和 771,502,080 字节，退出无残留。热分页四种查询 P95 为 0.954 至 1.058 ms，首次子串筛选 497.643 ms。原始记录在 `window-100000.json`、`window-1000000.json` 和 `pages.json`。 |
| P7 排序 | `desktop-verified/blind.json` 中 exFAT 36,833 行的 10 个目标均在前 10，FAT32 11,025 行的 12 个目标均在前 12。空文件分别排名 1、7。真人参与者 0，[真人方案](../plans/2026-12-16-rust-p7.md)继续保留，真人验收未通过。 |

**测试驱动修正**　最初几次桌面运行在 F6 重开、预览或不存在的路径上读到旧状态，另有一次新增测试错误地假定偏移为 0。保留 `window-final`、`window-recheck`、`desktop`、`desktop-run` 现场。驱动改为在相同的 GUI 消息队列给按键排入标记，确认窗口已处理后再读结果，检查后复原编辑框的修改标志。补查分区表并保留状态和文件内容断言。定向复测见 `key-queue`，最终整组通过见 `desktop-verified` 与 `parity-verified`。协议已升至版本 2，不混用不同版本的桌面和引擎。

**Rust 回归**　涵盖核心、协议、引擎和桌面，故运行全工作区 release 全特性测试。格式及 Clippy 严格检查通过，94 通过、0 失败。另 1 项依赖历史输入，单独运行后通过，含 NTFS 4 个原件的路径和字节、重名冲突、未知名称和真实空文件。见 `test-1.log`、`clippy-1.log`、`frozen/acceptance.json`。

## 六、构建、证据与未通过项

使用 Windows 11 x64 10.0.26300、Rust MSVC 1.100.1、Python 3.13.2 测试工具。旧包为 `ShiHui-0.3.0rc2-comprehensive-r2-20261106-windows-x64.zip`，核对了归档摘要与 489 个文件。对照时使用包内 TSK 4.15.0。新程序为静态 CRT 普通构建，验收脚本与 QA 程序不随本机体验包提供。

| 文件 | SHA-256 |
|---|---|
| 旧版 ZIP | `a427d7c39f25ffda8a3ddca50b4a31461182fa256a34904ba2b4eaa22dbce627` |
| `windows-x64/recovery.exe` | `deb03e8703993361bb93cfd9c386524ee0656a3e2392857fc9a8ab9a1344a5e4` |
| `windows-x64/shihui.exe` | `2cdb8d25a3669922bf29d1f08184d86f599704be42caeff510325c5f0198c95d` |
| `shihui-r10-windows-x64-test.zip` | `2dce7884e640f4925aefc807e49534db67e8ca3c461f33b712bea773962624a1` |
| `recheck-x64.zip` | `2f68eff47c86df71a3b4c91b8f579847e318255e0208dda2887f5869b74aaf71` |

本机体验 ZIP 为 3,516,411 字节，含两个程序和使用说明。重新解压、校验 CRC 和各文件摘要后用键盘完成一次实际导出，见 `test-bundle.json` 和 `unpacked/result.json`。复验包为 67,268,215 字节，含引擎、脚本和测试镜像，解压约 4.19 GB。`isolation/result.json` 中 D1 至 D5 本机隔离通过，`clean_machine_confirmed=false`。开发机仍有 Python。复验包不含桌面，不能代替最终分发包验收。

**尚未通过**　独立干净 Windows D1 至 D5、D8 设备和真实提权、断连、坏介质、跨屏 DPI、输入法、屏幕阅读器及真人 P7 仍缺证据。本轮仅复测部分 D6、D7 和 P6，早期阶段的 P1 至 P5 不转签给这份新二进制。P8 启动基准、许可与源码交付、切换演练均未签署。冻结时 PATH 未发现可用的 PhotoRec、Windows File Recovery 或 Recuva；未做竞品横评和真机专项。没有新增正式版、提交或公开发布。

**下一个算法实验**　先解决双段大文件的断点定位。用解码到的最后无错区间、残留文件长度和尾标记缩小搜索位置，优先验证首段超 32 簇、中部断裂、反向排列和其他照片交叉写入。保留现有读取及语法预算，单列误拼、超限、未完成与耗时。在新的独立原件和生成会话上冻结再验。渐进式缺少熵验证前，不放开任意反向拼接。

## 七、在新目录复跑

在项目根目录的独立 PowerShell 会话运行。需要已准备离线依赖的 Rust MSVC x64、带 PySide6 的项目虚拟环境、本地旧 ZIP 和解压目录、D0 冻结镜像及 R2、R6、R8 的测试材料。Pillow 仅供测试。遇任一步失败应停止该次试验并保留现场。以下按四臂重跑开发集，省去当时尝试多个算法版本的过程。相同种子重跑只能算回归。

```powershell
$id = Get-Date -Format 'yyyyMMdd-HHmmss'
$run = Join-Path $PWD "artifacts\r10-replay-$id"
$work = Join-Path $PWD ".tmp\r10-replay-$id"
$py = (Resolve-Path .venv\Scripts\python.exe).Path
$env:RUSTFLAGS = "-C target-feature=+crt-static"
$env:CARGO_TARGET_DIR = "$work\standard"
$env:PYTHONPATH = "$work\lib;tools;tests;src"
$env:PYTHONDONTWRITEBYTECODE = "1"
New-Item -ItemType Directory -Path "$run\windows-x64", $work
$env:TEMP = $env:TMP = $work
& $py -m pip install --target "$work\lib" Pillow==13.0.0
cargo build --manifest-path rust/Cargo.toml --workspace --locked --offline --release
cargo build --manifest-path rust/Cargo.toml -p shihui-engine --example r10_jpeg --locked --offline --release
$bin = "$env:CARGO_TARGET_DIR\release"
$enc = "$work\r10_jpeg.exe"
Copy-Item -LiteralPath "$bin\examples\r10_jpeg.exe" -Destination $enc
Copy-Item -LiteralPath "$bin\shihui.exe", "$bin\recovery.exe" -Destination "$run\windows-x64"
$exe = "$run\windows-x64\recovery.exe"
$ui = "$run\windows-x64\shihui.exe"
foreach ($set in 'dev', 'tune', 'hold') {
    $jobs = 3
    if ($set -eq 'hold') {
        & $py -B -X utf8 tools/freeze_rust_pairs.py $run --encoder $enc
        if ($LASTEXITCODE) { throw 'Freeze failed' }
        $enc = "$run\lab\r10_jpeg.exe"
        $jobs = 1
    }
    & $py -B -X utf8 tools/rust_fragment_fixtures.py "$run\$set" --encoder $enc --split $set
    if ($LASTEXITCODE) { throw 'Fixtures failed' }
    & $py -B -X utf8 tools/run_rust_pairs.py "$run\$set" "$run\$set-final" --engine $exe --workers $jobs
    if ($LASTEXITCODE) { throw 'Trial failed' }
    & $py -B -X utf8 tools/score_rust_pairs.py "$run\$set" "$run\$set-final" "$run\$set-results"
    if ($LASTEXITCODE) { throw 'Scoring failed' }
}
& $py -B -X utf8 tools/audit_rust_pairs.py $run
& $py -B -X utf8 tools/check_rust_history.py --engine $exe --output "$run\history"
& $py -B -X utf8 tools/check_rust_photo_scale.py --engine $exe --output "$run\large"
```

桌面需要交互式 Windows 会话。普通版和 QA 版分目录，QA 只作故障注入与压力测试。截图需人工复看。

```powershell
cargo build --manifest-path rust/Cargo.toml -p shihui-engine --features r4-qa --release --locked --offline --target-dir "$work\qa"
$qa = "$work\qa\release\shihui.exe"
Copy-Item -LiteralPath $ui -Destination $qa
& $py -B -X utf8 tools/check_rust_parity.py --exe $ui --qa $qa --output "$run\parity-verified"
& $py -B -X utf8 tools/check_rust_desktop.py --exe $ui --qa $qa --output "$run\desktop-verified"
& $py -B -X utf8 tools/prepare_rust_standalone.py --output "$run\recheck-x64"
& $py -B -X utf8 tools/prepare_rust_standalone.py --output "$run\recheck-x64" --exe $exe
& "$run\recheck-x64\check_rust_standalone.ps1" -Output "$run\isolation" -LocalIsolation
cargo fmt --manifest-path rust/Cargo.toml --all --check
cargo clippy --manifest-path rust/Cargo.toml --workspace --all-targets --all-features --release --locked --offline -- -D warnings
cargo test --manifest-path rust/Cargo.toml --workspace --all-features --release --locked --offline
& $py -B -X utf8 tools/run_rust_ntfs.py --output "$run\frozen"
```

项目内的测试工具会拒绝复用已有的正式输出目录。独立干净系统复验时使用 `recheck-x64.zip` 内的说明，不能带 `-LocalIsolation`。
