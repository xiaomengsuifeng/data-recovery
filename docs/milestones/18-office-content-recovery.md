# DOCX / XLSX 内容恢复

2026-10-24 在现有 rc2 源码上增加连续 Office 文档内容扫描，用于文件名或目录记录已经丢失、文档本体仍完整保留在未分配空间的情况。只读取 NTFS / 标准 exFAT raw 镜像；默认关闭，不接受实时卷。

## 使用与结果

桌面镜像模式勾选“深度查找 DOCX / XLSX 文档”，随后可筛选文档、查看文字摘录和保存。CLI 使用 `scan --deep-office`：

```powershell
.\.venv\Scripts\python.exe -B -m recovery_core scan D:\fixtures\disk.img --offset 128 --deep-office --output D:\results\office-scan-new --tsk-bin D:\Tools\tsk\bin
.\.venv\Scripts\python.exe -B -m recovery_core resume-scan D:\results\office-scan-new --tsk-bin D:\Tools\tsk\bin
.\.venv\Scripts\python.exe -B -m recovery_core recover D:\results\office-scan-new --destination D:\results\office-recovered-new --tsk-bin D:\Tools\tsk\bin
```

偏移以实际分区起始扇区为准。输出目录必须是新目录，父目录已存在。生成名称形如 `files/Carved/Office/docx_00000000001a9011.docx`，编号来自镜像位置；`original_path` 为空，原文件名与目录未知。与元数据结果可能重复。结构通过的导出仍记录为 `exported_unverified`，只有另行对照独立原件，才能确认内容一致。

## 实现及边界

- `office.py` 复用 NTFS/exFAT 分配位图，只搜索连续未分配范围，支持非簇对齐、跨扫描块签名、取消续扫和候选去重。不会拼接文档碎片，也不会越过已分配簇。
- `ooxml.py` 使用标准库核对 ZIP 本地与中央记录、条目范围、压缩数据终点、实际展开长度、CRC、OPC 内容类型与主文档关系、各 XML 部件格式及主 XML 根。支持 stored/deflate、带或不带签名的数据描述符，以及普通 DOCX/XLSX 的 Transitional/Strict 主文档命名空间。
- 不执行宏、外部关系或外部资源，也不将归档内部路径展开到磁盘。不支持加密、宏、ZIP64、多卷 ZIP、特殊文件、记录间填充、URI 百分号转义部件名及替代 Unicode 路径 extra。不是完整 Office schema 或所有内部关系图验证器，不保证任意损坏文档能由 Office 打开。
- 单文档最多 64 MiB，累计展开最多 256 MiB、4096 条目；单 XML 最多 8 MiB、100,000 个节点、128 层；展开超过 1 MiB 的单条目最多压缩体积的 200 倍。每个候选最多检查 128 个结束记录，单次扫描最多尝试 100,000 个签名。
- 解析读取与实际解压字节计入共享预算：分区完整簇空间的 4 倍加 256 MiB。签名数、全局预算或用户候选上限耗尽会明确报错并保留可用断点，不伪装为完整扫描。超过格式限制的单个文档被排除。
- 普通 ZIP 和伪造 ZIP 头尽早拒绝；已知本地尺寸时沿记录定位终点，避免每个无效签名都向后搜索整个上限。未知长度的数据描述符使用有界终点搜索。
- 预览、导出重新核对来源、分配范围、格式、大小和 SHA-256；导出再次计算实际写出字节的摘要。短写、源变化和取消保留明确的部分结果，不计为完整导出。

文字预览沿用既有 32 MiB 文件上限及单 XML 2 MiB 的摘录限制；可恢复的文档不一定能够预览全文，超过预览限制仍可保存。

扫描断点保存 Office 游标、已接受范围、候选、签名次数和剩余预算。完成阶段可直接复用；此前 rc2 缺少 `deep_office` 的断点继续按关闭处理。含 Office 阶段却未启用相应选项的断点被拒绝。旧便携包不认识新选项，应使用本轮源码续扫新断点。

格式依据：[PKWARE APPNOTE](https://pkware.cachefly.net/webdocs/casestudies/APPNOTE.TXT)、[ECMA-376](https://ecma-international.org/publications-and-standards/standards/ecma-376/)。本实现采用上述明确列出的保守子集。

## 自动回归与独立验收

新增格式、扫描、CLI 和界面回归覆盖正常文档、空输入、畸形记录、CRC/解压大小伪造、恶意 XML、资源上限、已分配区、跨块签名、取消续扫、旧断点、输出短写及源变化。最终在本机 Python 3.13.2 / Qt 离屏环境执行完整回归：**470 项，468 通过，0 失败、0 错误，2 项跳过；3981 个子用例**。行覆盖率 **91.19%**、分支覆盖率 **83.55%**，通过项目 88% / 78% 门槛；统计范围是全部 `src/`，不含验收工具和子进程执行。

两项跳过分别是目标符号链接复用和验证时文件/目录符号链接拒绝，原因是当前 Windows 用户没有符号链接权限。因此 `tests.json` 状态仍为 `incomplete`，没有将其描述为零跳过或硬件全场景验收。最终证据为 `artifacts/office-recovery-20261024/tests-final-repaired/`，控制器记录完整命令、退出码 0 和耗时 27.077 秒。

首次全量运行出现 Windows 验收工具超时后临时文件仍被后代进程占用，原日志保留于 `tests-final/`。后续未稳定复现；自审确认 `taskkill /T` 后只等待直接子进程，缺少后代退出确认。`tools/validate_windows.py` 现保留该任务进程树句柄、用创建时间排除复用 PID 的旧孤儿，并在统一 15 秒期限内确认退出；采集、终止或等待失败仍记录 `cleanup_error`。新增真实嵌套及故障路径回归，定向 12 项通过后再执行上述全量回归。诊断证据见 `timeout-study-final/summary.json`，异步终止语义依据 [Microsoft TerminateProcess 文档](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-terminateprocess)。

独立原件由 python-docx 1.2.0 与 openpyxl 3.1.5 生成，含中文和随机内容；原件摘要在扫描前记录，不传入恢复算法。验收工具 `tools/run_office_acceptance.py` 复制既有冻结镜像，根据当前分配位图在副本的连续零填充空闲区写入文档，然后执行实际 TSK、Qt `windows` 预览、导出与逐字节验证。工具不会修改原始冻结镜像或访问物理设备。

```powershell
.\.venv\Scripts\python.exe -B tools/run_office_acceptance.py --image D:\fixtures\after-direct-delete.img --offset 128 --docx D:\originals\independent.docx --xlsx D:\originals\independent.xlsx --tsk-bin D:\Tools\tsk\bin --output artifacts/office-acceptance-new
```

工具直接从两份原件计算摘要和提取前四段非空文本，原件需包含可预览的正文并小于等于 32 MiB。本轮另外保存 `originals/originals.json` 记录生成器版本、原件摘要和标识，工具不依赖该文件。源码开发环境默认启用项目 `src`；仅在验收实际安装的运行时时指定 `--installed-runtime`。输出目录必须全新。

| 镜像 | 关闭 Office 时元数据候选 | 新增 DOCX / XLSX | 独立原件内容匹配 | 原路径匹配 | 原生流程耗时 |
| --- | ---: | --- | --- | ---: | ---: |
| exFAT，分区偏移 128 扇区 | 28，注入前后相同 | 各 1 | 2/2 | 0 | 7.239 秒 |
| NTFS，分区偏移 128 扇区 | 4，注入前后相同 | 各 1 | 2/2 | 0 | 6.098 秒 |

两种镜像均通过扫描取消、复用已完成元数据阶段续扫、原生预览及导出。导出结果再由独立文档库重开并核对中文标识通过。成功运行期间关键源码 SHA 未改变，原件、冻结源镜像及注入副本扫描前后 SHA 一致。两轮使用相同两份原件，合计是四次内容匹配，不是四份独立文档。

以上是**真实文件系统镜像副本中的连续空闲区注入实验**，不是该文档真实删除、碎片恢复、TRIM、覆盖或故障物理介质试验。不能将这两份样本的内容匹配率推广为真实用户恢复率。耗时记录仅供复现，不作为前后性能提升结论。

本轮证据保存在 `artifacts/office-recovery-20261024/`：原件与独立生成器、完整命令和源码 SHA、逐项测试及覆盖报告、原生窗口截图、恢复及独立库重开报告。首次 exFAT 命令因错误的 TSK 目录在初始化时失败，日志保留；更正后使用全新目录 `native-exfat-attempt2/` 成功执行。NTFS 结果位于 `native-ntfs/`；该轮将验收工具取消时机改为第二个 Office 块事件，确保首个空闲区偏移较大时也先保存断点，恢复源码未变。

## 交付状态

该功能及验收工具纳入 `ShiHui-0.3.0rc2-office-20261024-windows-x64.zip`，构建后的包内运行时验收另见 [Office 增强包](19-office-portable-package.md)，不将上文源码测试当作包内测试。此前 optimized 包及其验收证据保持冻结，不包含本轮 Office 内容扫描。独立文档库仅用于验收原件，不是软件运行依赖。物理介质验收继续按用户安排暂缓。
