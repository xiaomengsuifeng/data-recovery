# FAT32 内容深扫便携包

日期：2026-10-27。延续 [FAT32 镜像内容深扫](24-fat32-image-content-recovery.md)，补齐权限用例，并将当前 FAT32 元数据和内容恢复能力打入新的 Windows 包。包名为 `ShiHui-0.3.0rc2-fat32-content-20261027-windows-x64.zip`；此前 2026-10-26 FAT32 包保持冻结。

## 范围与验收要求

本轮只使用独立合成镜像，不访问或格式化真实 U 盘。镜像可查找 PNG、JPEG、DOCX、XLSX 内容，包含预览、导出和取消续扫；原名与目录保持未知。实时卷仍只支持元数据扫描，内容深扫需先采集镜像。任意碎片、覆盖后数据、非首张活动 FAT 和大于 32 KiB 的簇不在本次扩展范围。

- 管理员环境执行完整源码套件，保留 `--require-no-skips` 和 88% 行 / 78% 分支覆盖门槛，实际执行此前跳过的符号链接保护用例；不修改系统设置或降低断言。
- 使用锁定归档离线构建，编译 FAT32 辅助程序，并纳入独立内容样本生成器及验收工具。
- 以包内 Python、Qt、应用源码及 TSK 执行完整回归、自检、PE 依赖检查、三种内容镜像布局及既有元数据回归；运行前后验证实际导入路径与摘要。
- raw/512 字节布局走原生 Qt 窗口，MBR 偏移 128 的 512/4096 字节布局走核心流程。每种布局均要求四类内容 4/4 匹配且 12 个负例排除；元数据负例保持部分或内容不匹配，不计作完整恢复。
- 验收后逐文件核对清单、解压目录、ZIP 成员及当前工作区交付源码；写 ZIP 旁外置 `.validation.json` 和 `.sha256`。不在构建后修改包内文件，不公开发布或推送。

## 可复现入口

打包前的管理员源码回归为 **723/723 项全部通过、4,682 个参数子用例，零失败/错误/跳过**，行覆盖率 **92.57%**、分支覆盖率 **85.64%**。此前两项符号链接测试均实际通过，未启用开发者模式或更改系统配置。[本轮源码报告](../../artifacts/fat32-content-package-20261027/source-tests/tests.json)

新增 `tools/run_fat32_carving_acceptance.py --installed-runtime`。包模式只添加相邻 `validation` 目录，校验 Python、恢复代码、Qt 普通及内嵌模块、TSK、验收脚本和独立夹具均来自同一包；不允许仓库或另一个包的模块混入。相关回归位于 `test_fat32_carving_packaging.py`，打包清单和 ZIP 成员由 `test_fat32_packaging.py` 核对。

在项目根目录中使用新的输出目录：

```powershell
.\.venv\Scripts\python.exe -B tools/run_automated_tests.py --output artifacts/tests-new --min-lines 88 --min-branches 78 --require-no-skips
.\.venv\Scripts\python.exe -B tools/build_windows_bundle.py --output dist/ShiHui-0.3.0rc2-fat32-content-20261027-windows-x64
$package = 'D:\path\ShiHui-0.3.0rc2-fat32-content-20261027-windows-x64'
& "$package\runtime\python.exe" -B "$package\check_package.py"
& "$package\runtime\python.exe" -B "$package\validation\run_fat32_carving_acceptance.py" --installed-runtime --output artifacts/content-native-new --tsk-bin "$package\vendor\tsk\bin"
& "$package\runtime\python.exe" -B "$package\validation\run_fat32_carving_acceptance.py" --installed-runtime --offset 128 --sector-size 4096 --no-desktop --output artifacts/content-4k-new --tsk-bin "$package\vendor\tsk\bin"
```

本轮命令、日志、完整源码与包内测试、原生截图及文件摘要保存在 `artifacts/fat32-content-package-20261027/`。构建后是否全部通过，以 ZIP 旁的 `ShiHui-0.3.0rc2-fat32-content-20261027-windows-x64.zip.validation.json` 为准；本页随包冻结，不用源码通过结果代替包内验收。此次未重做实盘删除实验，旧 USB 证据继续见[此前 FAT32 实盘交付](23-fat32-usb-portable-package.md)。
