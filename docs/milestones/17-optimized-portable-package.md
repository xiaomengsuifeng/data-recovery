# 最新源码便携重打包

构建日期：2026-10-24。源码基线为 `9031270`，包含候选表与位图优化、JPEG 去重、断点快照和并发续扫修复。重打包文件名为 `ShiHui-0.3.0rc2-optimized-20261024-windows-x64.zip`，与此前 rc2 包分别保存。

软件与断点版本仍为 `0.3.0rc2`，未改变断点格式。续扫仍要求 TSK 版本、源路径、源 SHA-256 和选项通过验证。该包不是新算法版本，也不宣称提高既有样本的恢复率。此次仅同步交付文档，业务源码与上述提交一致。

## 构建与使用

运行时继续使用 `tools/runtime-lock.json` 锁定的官方归档：Python 3.13.12、PySide6 6.8.3、TSK 4.15.0。离线构建器逐个核对长度和 SHA-256，包含应用源码、第三方对应源码、许可、说明和验收工具；不包含开发环境、测试镜像或恢复数据。

```powershell
.\.venv\Scripts\python.exe -B tools/build_windows_bundle.py --output dist/ShiHui-0.3.0rc2-optimized-20261024-windows-x64
.\dist\ShiHui-0.3.0rc2-optimized-20261024-windows-x64\runtime\python.exe -B .\dist\ShiHui-0.3.0rc2-optimized-20261024-windows-x64\check_package.py
```

输出目录和同名 ZIP 必须不存在，复建时指定新的名称。完整解压后双击 `Start-ShiHui.cmd`，可通过 `Check-Package.cmd` 复核文件清单和 Qt/TSK 启动。使用旧包时应先结束正在运行的任务，再用新包打开既有扫描记录或断点。

## 验收及证据

本次验收使用包内 Python、Qt、TSK 和应用模块；原生验收脚本指定 `--installed-runtime`，自动测试记录实际模块路径，避免误用开发环境。验收矩阵包括：

- 完整包内自动测试，保留所有失败、跳过及权限原因。
- 文件清单与 PE 位数/依赖检查；ZIP 文件集合、每个字节摘要与已验收目录逐项比对。
- NTFS 直接删除样本的扫描、预览、导出、重开和取消。
- exFAT 直接删除样本在 100%、125%、150%、200% 缩放下的原生窗口流程及独立原件对照。
- JPEG 两段重组、扫描取消续接、完成阶段复用、只读文件采集与采集镜像重开。
- exFAT 阶段验证及 NTFS 四阶段 PNG/旧日志验证；后者历史结果为 6/8，仍按实际输出记录 `incomplete`。

测试使用既有冻结镜像及独立原件，不访问物理设备、不创建 VHD、不自动提权。验收产物保存于 `artifacts/package-acceptance-20261024/`；构建后的最终 `package-validation.json` 汇总实际执行结果，原生矩阵和逐项测试日志同时保留。交付 ZIP 旁的 `.sha256` 与 `.validation.json` 保存摘要和验收结果。这些文件均在构建后生成，不写回包内，避免循环摘要和验收后修改包。

## 边界

源码测试和镜像验收不能证明所有硬件状态下均可恢复。符号链接权限导致的跳过、既有 NTFS 样本缺失、真实坏盘、TRIM、物理拔盘、掉电和真实 UAC 取消分别记录，不以重新打包消除这些限制。专用物理介质按用户安排暂缓。本次未签名、未发布 GitHub Release，也未授权推送 Git。

恢复能力、历史基准与源保护约定见[桌面说明](../desktop-guide.md)、[测试矩阵](../test-matrix.md)和[续扫修复](16-resume-lock-optimization.md)。
