# Office 恢复增强便携包

2026-10-24 的本轮交付名称为 `ShiHui-0.3.0rc2-office-20261024-windows-x64.zip`，包含此前性能及续扫优化、DOCX/XLSX 连续内容恢复、桌面/CLI 接入和独立 Office 验收工具。功能及边界见 [Office 内容恢复](18-office-content-recovery.md)。软件版本仍为 `0.3.0rc2`；此前缺少 Office 选项的 rc2 断点按关闭处理，新断点须用此包或兼容后续版本继续。

## 构建与使用

```powershell
.\.venv\Scripts\python.exe -B tools/build_windows_bundle.py --output dist/ShiHui-0.3.0rc2-office-20261024-windows-x64
.\dist\ShiHui-0.3.0rc2-office-20261024-windows-x64\runtime\python.exe -B .\dist\ShiHui-0.3.0rc2-office-20261024-windows-x64\check_package.py
```

构建器离线核对 `tools/runtime-lock.json` 锁定的归档长度和 SHA-256，沿用 Python 3.13.12、PySide6 6.8.3、TSK 4.15.0。输出目录和 ZIP 必须全新，旧包不覆盖。完整解压后双击 `Start-ShiHui.cmd`。`Check-Package.cmd` 核对文件清单及 Qt/TSK 启动。

包内 `validation/run_office_acceptance.py` 接受独立 DOCX/XLSX 原件及冻结镜像；必须使用包内 `runtime/python.exe`、包内 TSK，并加 `--installed-runtime`。只复制并修改验收工具新建的镜像副本，不能将真实物理介质传入。参数示例见 [功能验收说明](18-office-content-recovery.md)。

## 构建后的验收证据

本页随构建冻结，**不预先宣称验收通过**。最终状态、数量、跳过原因、来源模块和摘要保存在构建后生成的 `artifacts/office-package-acceptance-20261024/package-validation.json`，并复制为 ZIP 旁的 `.validation.json`；ZIP 摘要另存 `.sha256`。验收后不向包内写回报告，避免改变已验证字节和产生循环摘要。

本轮验收门槛包括：

- 用包内 Python/Qt 对当前完整测试集执行回归，记录所有 `recovery_core`、`recovery_desktop` 模块路径，确认没有导入开发目录实现；权限跳过保持 `incomplete`。
- 清单逐文件核对、147 个 PE 的位数和依赖审计、Qt/TSK 启动、ZIP 文件集合与每个文件摘要对比。
- 包内 NTFS/exFAT Office 连续注入实验：独立原件内容匹配、未知原路径、元数据保持、取消续扫、原生预览/导出、独立文档库重开；检查 100% 和 200% 缩放下的界面。
- 常规 NTFS/exFAT 直接删除镜像流程以及 JPEG 碎片重组、只读文件采集和续接回归。记录冻结输入扫描前后摘要，不借用旧包验收结果。
- 提交前核对包内应用源码及文档与待提交内容一致；提交后再次核对对应 Git blob，另存提交与交付物的关联证据。

## 验收限制

Office 实验是连续空闲区注入，不是真实文档删除或碎片恢复试验。既有 NTFS 回收站样本的不完整恢复仍是已知限制，不能因重新打包宣称解决。当前账号缺少 Windows 符号链接权限时相关测试保留跳过，不自动提权。

真实故障盘、TRIM、覆盖数据、物理拔盘、掉电及真实 UAC 取消未由此次镜像验收覆盖。专用物理介质继续按用户安排暂缓。本次交付为本地 ZIP 与 Git 提交，不包含 GitHub Release、签名、推送或外部发布。
