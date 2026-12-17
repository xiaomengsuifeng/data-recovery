# 拾回 · 本地数据恢复

拾回从磁盘镜像中查找误删文件，支持 NTFS、FAT12/16/32 和 exFAT。查找、预览、导出均在本地完成。

**目前为 Rust R11 内部候选版，限文件镜像测试。** 本仓库只维护 Rust 桌面与引擎。旧版 Python 应用、C++ 辅助程序及其打包链已移除。冻结的旧包仍可独立读取旧会话，用户默认入口尚未切换。独立干净机、原始排序镜像、真人对照和实体设备仍待验收。详见[本轮复验](docs/milestones/62-rust-r11-retirement.md)。

## 开始前

停止向待恢复的原盘写数据。优先用镜像副本，程序、会话、导出目录均放在另一块物理盘上。请勿将恢复结果写回原盘。当前版本不支持直接采集物理盘或卷。

Windows 11 x64 内部包解压到新目录，保持 `shihui.exe` 和 `recovery.exe` 在一起，双击 `shihui.exe`。运行程序无需 Python、Qt 或外部 TSK 命令。源码构建见[开发说明](docs/development.md)。

## 查找与导出

选择镜像文件和已有的保存目录。按 F3 核对分区起始扇区、扇区大小和深度搜索选项，按 F5 查找。可按文件名、目录和类型筛选，用回车预览、空格勾选、F9 导出。按 F6 可重新打开本版会话或继续未完成的扫描。详见[桌面指南](docs/desktop-guide.md)。

**预览能打开也可能缺字节。** 缺少原始长度记录的渐进式 JPEG 默认跳过，仍可预览。桌面选择“是”仅放行当次导出，“否”继续导出其他文件，“取消”停止整批。导出的 `exported_unverified` 文件仍需核对内容。

### 命令行示例

在程序目录打开 PowerShell。示例使用从第 0 扇区开始的卷镜像，保存位置的父目录应已存在，扫描和导出分别使用新目录。

```powershell
.\recovery.exe doctor
.\recovery.exe inspect D:\images\sample.img
.\recovery.exe scan D:\images\sample.img --output E:\work\scan-01
.\recovery.exe query E:\work\scan-01 --limit 20
.\recovery.exe recover E:\work\scan-01 --destination E:\work\export-01
```

整盘镜像先用 `inspect` 确认分区，扫描时用 `--offset` 指定起始扇区。CLI 未限定 ID 或勾选项时会处理所有候选。只有明确接受上述风险时，才给本次 `recover` 添加 `--allow-unverified-progressive`。

`recover` 完成但有跳过、不完整或失败项时返回 **1**。请检查 `recovery.json` 中每项的状态和跳过原因。返回 0 也不能证明文件与原件相同。任务失败或来源变化返回 2，取消返回 130。完整参数见 `.\recovery.exe --help`。

## 验收与许可

[测试矩阵](docs/test-matrix.md) · [Windows 验收](docs/windows-testing.md) · [重构计划](docs/plans/2026-12-15-rust-rewrite.md) · [验收手册](docs/plans/2026-12-15-rust-acceptance.md)

项目代码采用 [MIT 许可](LICENSE)。第三方依赖按各自许可分发，见[第三方声明](THIRD_PARTY_NOTICES.md)。
