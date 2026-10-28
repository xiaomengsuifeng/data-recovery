# FAT12/16、备用引导与 PNG 两片段恢复

日期：2026-10-28。接续 [FAT32 增强版](26-fat32-enhanced-recovery.md)，本轮范围是以下三项软件能力，历史包和证据保持冻结。

## 支持范围

- FAT12/16：按 BPB 和数据簇数识别类型，支持固定根目录、FAT12 奇偶打包表项、双表占用信息保守合并。接入原有删除目录遍历、中文长名、预览、导出、镜像续扫和 PNG/JPEG/DOCX/XLSX 内容深扫。名称首字符丢失保持未知，内容导出仍为 `exported_unverified`。元数据提取使用固定 TSK，FAT32 专有残留链增强不宣称适用于 FAT12/16。
- FAT32 备用引导：主引导可读但无效时，仅检查第 6 扇区和主 BPB 中保留区内的备份指针。备份必须满足几何、位置和来源边界，多个有效备份拒绝自动选择。有效主引导优先；主引导声明的长度越界不触发回退。读取错误或短读不能转为成功。源盘保持只读，报告记录实际采用的扇区，不执行修复或写回，也不搜索任意丢失分区。
- PNG 两片段：默认关闭，CLI 为 `--reassemble-png`，桌面需先勾选 PNG 深扫。最多 8 MiB，切点限于头部前 8 个簇边界；尾部在起点前后 4 MiB 内择最近 128 个空闲簇。仅处理头部 IHDR 完整的两个不重叠片段，尾部可在头部之前。完整块结构与 CRC 校验后仍需人工核对；不同有效内容产生歧义时跳过。未覆盖范围、歧义数和搜索边界明确记录，预算耗尽报告未完成，不伪装全盘碎片搜索完成。

两片段的来源范围、簇对齐、占用状态、结构及摘要在导出时重新核对。扫描取消后保留选项、候选和预算，续扫不可切换重组策略。CRC 证明不了原件一致；源数据已覆盖、三段及任意碎片、损坏主备份同时缺失、解密和硬件故障维修不在本轮能力内。

增强 helper 能力标记升级为 `fat32-recovery-v3`。旧引擎与新记录不能混用，升级后需重新扫描，旧记录可用其对应旧包打开。

## 独立验收

```powershell
$env:PYTHONPATH = 'src;tests'
.\.venv\Scripts\python.exe -B tools/run_automated_tests.py --output artifacts/fat-new-tests --require-no-skips
.\.venv\Scripts\python.exe -B tools/run_fat_extensions_acceptance.py --output artifacts/fat-new-integration --tsk-bin D:\Tools\tsk\bin
$env:SHIHUI_FAT32_HELPER = 'D:\Tools\tsk\bin\fat32-scan.exe'
$env:SHIHUI_FAT32_NATIVE_RESULT = 'D:\Evidence\fat-native-new.json'
.\.venv\Scripts\python.exe -B tools/native/test_fat32_features.py
```

每次使用新输出路径。包内使用自带 `runtime/python.exe` 运行 `validation/` 中相应工具，并向集成工具传入 `--installed-runtime` 和同包的 `vendor/tsk/bin`。实际模块、工具和二进制摘要写入报告。

`run_fat_extensions_acceptance.py` 用独立生成器创建 FAT12/16 各 5 种布局，覆盖 512/1024/2048/4096 字节扇区、raw 和 MBR 偏移。每组 7 个删除元数据目标，其中 5 个精确内容匹配、2 个清零碎片/复用负例；另找回 4 类内容原件，排除 4 类占用簇内容和 1 个当前文件。每组都执行取消、续扫、预览、导出、幂等重开及源 SHA-256 不变检查。FAT32 联合样本在 MBR 内损坏主引导，通过备份扫描与提取 8 个元数据候选，并从分离的两个空闲簇恢复 1 个与独立原件一致的 PNG。

`test_fat32_features.py` 的真实 helper 测试扩展至 10 项，增加默认/非默认备份位置、512/4096 字节扇区、偏移、歧义、无效备份及有效主引导优先等案例。构建仍必须通过原有 51 条原生 I/O 故障门禁。Python 单测另覆盖 FAT12 字节边界、非法 BPB、预算、分配冲突、PNG 向前/向后片段、CRC 错误、有效尾部歧义、分配变化、描述符篡改、源变化和中断。

## 交付与外部边界

新包名为 `ShiHui-0.3.0rc2-fat-extensions-20261028-windows-x64.zip`，软件版本保持 `0.3.0rc2`。最终源码回归、包内复验、Qt 截图、清单和 ZIP 摘要以 ZIP 旁 `.validation.json` 与 `.sha256` 为准；缺失报告或失败时不能视为验收完成。源集成证据保存在 `artifacts/fat-extensions-integration4-20261028/`，初期验收脚本的失败记录保留用于追溯。

本轮使用合成镜像，没有重新格式化 U 盘，也没有执行 FAT12/16 物理删除实验。已有 FAT32 USB 实测属于历史证据，不能等同本轮新增能力实测。普通权限 Windows 的两项符号链接用例可能跳过，严格无跳过门禁会据实返回 `incomplete`；不借用旧轮次管理员结果宣称本轮通过。真实故障介质、拔盘、UAC 安全桌面取消及跨屏 DPI 切换仍需外部验收。
