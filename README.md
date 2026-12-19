# 拾回 · 本地数据恢复

[![Windows 和 Ubuntu 持续集成](https://github.com/xiaomengsuifeng/data-recovery/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/xiaomengsuifeng/data-recovery/actions/workflows/tests.yml)

拾回是一款用 Rust 编写的本地数据恢复工具。通过 Windows 原生桌面或命令行，从磁盘镜像中查找误删文件，先预览，再按需导出。整个过程可离线完成，运行时无需 Python、Qt 或外部 TSK 命令。

**R11 内部候选版 · Windows 11 x64**　当前仅处理本地镜像文件，不支持直接采集物理磁盘或卷。尚未正式发布。

[桌面使用指南](docs/desktop-guide.md) · [源码构建](docs/development.md) · [测试与已知限制](docs/milestones/62-rust-r11-retirement.md)

## 恢复能力

| 场景 | 可以做什么 |
| --- | --- |
| 查找误删文件 | 扫描 NTFS、FAT12、FAT16、FAT32 和 exFAT，按文件名、目录或类型筛选结果。 |
| 目录信息缺失 | 按内容搜索 PNG、JPEG、DOCX 和 XLSX，尝试重组分散存放的 PNG 和 JPEG 碎片。 |
| 核对文件 | 预览图片、文本和部分文档。引擎会校验渐进式 JPEG 的各个扫描段。 |
| 中断后继续 | 重新打开已保存的会话，或从扫描检查点继续查找。 |
| 检查导出结果 | 在 `recovery.json` 中逐项查看状态、跳过原因和已导出文件的 SHA-256。 |

## 桌面快速上手

> **先保护原盘。** 停止向待恢复的磁盘写入数据。优先使用镜像副本，将程序、扫描会话和导出文件放在另一块物理磁盘上。

1. 完整解压内部候选包，保持 `shihui.exe` 和 `recovery.exe` 在同一目录，双击 `shihui.exe`。
2. 按 **F2** 选择镜像和已有的保存目录。按 **F3** 核对分区起始扇区、扇区大小和搜索选项，按 **F5** 开始查找。
3. 按 **Ctrl+F** 筛选，按 **F8** 预览，按空格勾选。更改筛选后仍会保留勾选，可用“仅已选”复查，再按 **F9** 导出。
4. 如需中断，按 **Esc** 请求取消并保留任务目录。下次按 **F6** 打开 `scan-progress.json` 继续扫描，或打开 `session.json` 查看已完成的结果。

**扫描会话已升级到 v8。** v7 及更早的会话和检查点请用原版本打开。要查找 FAT32 已删除文件的短名残片，请从原始镜像重新扫描，另选新目录保存结果。

看到 `?HORT.TXT` 时，可在“残留名称”中搜索 `HORT.TXT`。开头的 `?` 表示短名的首字节已丢失。原路径仍然未知，导出文件按候选 ID 命名。

### 渐进式 JPEG 的导出风险

**预览正常的图片仍可能缺少字节。** 缺少原始长度记录时，拾回保留预览，默认跳过这类渐进式 JPEG。完好图片也可能因此被跳过。

桌面确认框默认选“否”，继续导出其他文件。选“是”仅对本次导出有效，选“取消”则整批停止，不创建导出目录。请逐一核对标为 `exported_unverified` 的文件，有可信原件时可比较 SHA-256。

## 命令行示例

在程序目录打开 PowerShell。以下示例使用从第 0 扇区开始的卷镜像。请替换示例路径，确保父目录 `E:\work` 已存在，并为扫描和导出分别指定新目录。

**`query --limit 20` 只限制显示数量，不限制后续导出范围。** 最后一条命令会批量导出。如需指定文件，请给 `recover` 添加 `--id` 和候选 ID，或用 `--selected` 仅导出已勾选项。

```powershell
.\recovery.exe doctor
.\recovery.exe inspect D:\images\sample.img
.\recovery.exe scan D:\images\sample.img --output E:\work\scan-01
.\recovery.exe query E:\work\scan-01 --limit 20
.\recovery.exe recover E:\work\scan-01 --destination E:\work\export-01
```

对于整盘镜像，先用 `inspect` 确认分区，再为 `scan` 添加 `--offset` 指定起始扇区。常规扫描找不到图片时，可另选新目录，给 `scan` 添加 `--reassemble-jpeg` 或 `--reassemble-png` 尝试碎片重组。

只有明确接受渐进式 JPEG 缺字节的风险时，才为本次 `recover` 添加 `--allow-unverified-progressive`。

`recover` 返回 `1` 表示存在跳过、不完整或失败项，请查看导出目录中的 `recovery.json`。任务失败或来源变化返回 `2`，取消返回 `130`。返回 `0` 也不能证明文件与原件相同。完整参数见 `.\recovery.exe --help`。

## 从源码构建

在 Windows 上准备支持 Rust 2024 的稳定版工具链、x64 MSVC 和 Windows SDK。内置 SQLite 需要 C 编译器。在仓库根目录运行以下命令。

```powershell
cargo build --manifest-path rust/Cargo.toml --workspace --release --locked
.\rust\target\release\recovery.exe doctor
.\rust\target\release\shihui.exe
```

### 代码与验收工具

产品代码位于 [Rust 工作区](rust/crates)。`desktop` 提供 Windows 原生界面，`engine` 提供命令行和桌面工作进程，`core` 负责文件系统解析、碎片重组与内容校验。`platform` 封装系统访问，`protocol` 定义进程间通信格式。

[工具脚本](tools)和[测试目录](tests)中的 Python 与 PowerShell 用于生成样本、对比恢复结果、测试桌面操作和测量资源占用。构建和运行产品无需这些脚本。

[持续集成](.github/workflows/tests.yml)在 Windows 和 Ubuntu 上检查代码格式，对默认特性和全特性分别运行 Clippy，并执行 Release 测试、默认构建和命令行诊断。桌面窗口仅在 Windows 上构建。

## 验收与许可

正式发布前仍需在独立的干净 Windows 环境中验收，用原始镜像复测搜索结果排序，并完成真人对照测试和实物设备验证。版本迁移和复验结果见[第 62 号里程碑](docs/milestones/62-rust-r11-retirement.md)。

[测试矩阵](docs/test-matrix.md) · [Windows 验收](docs/windows-testing.md) · [验收手册](docs/plans/2026-12-15-rust-acceptance.md) · [重构计划](docs/plans/2026-12-15-rust-rewrite.md)

项目代码采用 [MIT 许可](LICENSE)。第三方依赖按各自许可分发，见[第三方声明](THIRD_PARTY_NOTICES.md)。
