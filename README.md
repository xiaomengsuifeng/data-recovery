# 拾回 · 免费数据恢复

面向 Windows 普通用户的本地 NTFS / exFAT / FAT12 / FAT16 / FAT32 误删文件恢复工具。当前源码基于 **0.3.0rc2 软件候选版**，提供扫描、筛选、预览、导出、只读镜像采集与中断续接；镜像另有 PNG/JPEG 与 DOCX/XLSX 内容扫描、有界 PNG/JPEG 碎片重组。开源、无需账号、无恢复容量收费门槛。

主要解决直接删除、误删文件夹，以及清空回收站后仍留有可读取记录的文件恢复。文件是否能恢复取决于残留数据；不把候选数量或预览成功当作恢复成功率。

本次集中收尾修复 JPEG 重组容量、文本及文档预览边界、下载重试、验收场景绑定、exFAT 诊断预算与 NTFS 日志批量导出，统一纳入第 36–42 轮改动。源码与新包验证入口集中见[软件收尾记录](docs/milestones/42-comprehensive-software-closeout.md)，包验收结论绑定完整 ZIP 名称及旁置报告。

旧日志数据范围查询及 PNG/JPEG 导出短写保护见[第 36 轮记录](docs/milestones/36-log-range-and-output-optimization.md)。

PNG 碎片重组进一步减少重复遍历整卷位图；搜索范围、内容验证和读取预算保持一致，见[局部搜索优化与基准](docs/milestones/37-png-search-window-optimization.md)。

FAT32 分配表解析现在跳过全零块，并补齐空文件哈希及结果核验的取消检查；性能对照和验证范围见[分配表与核验取消优化](docs/milestones/38-fat32-bitmap-and-cancellation.md)。

文档预览按 32,000 字符上限收集摘录，减少长文档的多余文字拼接，并补齐取消检查；显示结果和后续部件校验保持一致，见[文档预览优化记录](docs/milestones/39-document-preview-optimization.md)。

目录扫描合并短时间内的重复断点写入，并补全 Windows 保留设备名的导出保护；性能对照、取消续扫与验证范围见[目录断点与导出名称优化](docs/milestones/40-metadata-checkpoint-and-windows-names.md)。

只读采集合并连续成功区间，解决健康数据耗尽分段记录上限及旧断点续采停滞；同时补齐分区识别、JPEG 长标记的取消检查，并提前拒绝 exFAT 重复位图项。兼容性与回归证据见[采集与解析边界修复](docs/milestones/41-acquisition-and-parser-boundaries.md)。

## Windows 使用

当前包的完整名称、启动方式和验收入口统一维护在[桌面指南](docs/desktop-guide.md#启动)。2026-11-06 集中收尾版的完整软件验收见[本轮交付记录](docs/milestones/42-comprehensive-software-closeout.md)；此前的索引及局部搜索基准保留在[第 35 轮记录](docs/milestones/35-code-audit-and-scan-optimization.md)。此前的完整名称详情、缓存兼容性和统一软件验收沿用，[相关说明](docs/milestones/34-compatibility-and-release-checks.md)。

此前完成筛选后的批量选择、增量搜索、后台图片解码和进程内存优化；10 万条结果中选择 99% 可见项约由 398 ms 降至 46 ms。当前包包含第 29–32 轮优化，性能取舍和历史包验收见 [此前优化与打包记录](docs/milestones/32-desktop-optimization-package.md)。

2026-10-28 后续源码优化空闲空间位图遍历、扫描完成后的筛选更新和大列表全选；基准、回归及与现有便携包的区别见 [本轮优化记录](docs/milestones/29-bitmap-and-result-optimization.md)。

同日继续优化候选列表后台整理、连续输入搜索和 JPEG 提取内存，详情见 [列表响应与 JPEG 内存优化](docs/milestones/30-result-responsiveness-and-jpeg-memory.md)。

最新源码将结果筛选和排序改为批量行号映射，初始条件在后台排序前生效，并缩短大列表搜索等待、中等列表立即搜索。[实现与验收记录](docs/milestones/31-result-mapping-optimization.md)

2026-10-28 软件收尾补齐扫描前的名称/原路径和文件类型输入。条件只筛选本次查找结果，底层仍扫描完整范围，完成后可清除或更改。该阶段产品范围、严格测试和包验收见 [软件收尾记录](docs/milestones/28-software-closure.md)。

2026-10-28 补充 FAT12/16 元数据及镜像内容恢复、FAT32 主引导损坏时的只读备份解释、PNG 两片段有界重组。新能力的范围与独立验收见 [FAT 扩展说明](docs/milestones/27-fat-extensions.md)。

2026-10-27 增强版补齐 FAT32 残留碎片簇链提取、非首张活动 FAT 和最大 512 KiB 簇读取。簇链损坏、冲突或循环会拒绝；完整导出仍需核对内容。[实现、验收与交付说明](docs/milestones/26-fat32-enhanced-recovery.md)

2026-10-27 新增 FAT32 镜像内容深扫，可在目录记录丢失后查找连续 PNG/JPEG/DOCX/XLSX，并沿用有界 JPEG 重组；候选原名和目录未知，结果需核对。只扫描未分配数据簇，实时卷需先采集镜像。[支持范围与源码验收](docs/milestones/24-fat32-image-content-recovery.md) · [新包范围与验收入口](docs/milestones/25-fat32-content-portable-package.md)。

2026-10-26 新增 FAT32 元数据恢复，覆盖删除文件、删除目录、中文长文件名、预览导出和镜像续扫。专用 FAT32 USB 完整搜索后，12 个独立删除样本内容均匹配原件，11 个长名原路径匹配，1 个短名首字符保持未知。该日期的包不含 FAT32 内容深扫。实现与合成负例见 [FAT32 元数据源码验收](docs/milestones/22-fat32-recovery.md)，实盘及包证据见 [此前交付记录](docs/milestones/23-fat32-usb-portable-package.md)。

按[桌面指南中的当前包名](docs/desktop-guide.md#启动)完整解压后双击 `Start-ShiHui.cmd`，包内自带 Python、Qt 和 TSK。直接读取设备需要管理员权限，软件、工作目录和输出需位于另一块物理磁盘。软件版本仍为 `0.3.0rc2`，旧包保持不变。实际验收状态与摘要保存在 ZIP 旁同名的 `.validation.md`、`.validation.json` 和 `.sha256` 文件中。[本次包说明](docs/milestones/33-preview-stability-delivery.md) · [此前 FAT32 实盘验收](docs/milestones/23-fat32-usb-portable-package.md)

此前 rc2 扩展自动测试，修复坏区零填充短写和损坏扫描断点的错误处理。已包含经所有者明确允许清空的专用 USB 实盘验收入口，设备身份、独立原件与结果分别留证。0.3.0rc2 为本地交付，尚未上传 GitHub Release；历史 0.2.0 包不含这些更新。GitHub 自动生成的 “Source code” 压缩包仅包含项目源码。

DOCX/XLSX 内容扫描可在名称记录丢失时查找仍完整、连续的普通 Office 文档；加密、宏和碎片文档不在本轮范围内。此前 optimized 包不含此能力，office 和后续 USB 包包含此能力。[Office 内容扫描与验收](docs/milestones/18-office-content-recovery.md)

- [桌面使用说明、支持范围和常见问题](docs/desktop-guide.md)
- [自动测试范围、运行命令与覆盖报告](docs/test-matrix.md)
- [续扫并发保护与占用检查优化](docs/milestones/16-resume-lock-optimization.md)
- [扫描断点快照优化与持久化回归](docs/milestones/15-checkpoint-snapshot-optimization.md)
- [候选表内存、排序与 JPEG 扫描优化](docs/milestones/14-candidate-memory-and-jpeg-optimization.md)
- [候选表与位图性能优化、恢复可靠性修复](docs/milestones/13-project-optimization.md)
- [0.3.0rc2 测试结果、修复与交付边界](docs/milestones/12-automated-coverage.md)
- [0.3.0rc1 四项扩展功能与验收证据](docs/milestones/11-extended-software.md)
- [0.2.1rc1 软件收尾、验证方法与交付边界](docs/milestones/10-software-completion.md)
- [0.2.0 开发验收与验证边界](docs/milestones/02-desktop-test-release.md)
- [Windows 隔离样本生成与真机验收](docs/windows-testing.md)
- [许可和对应源码说明](THIRD_PARTY_NOTICES.md)

Windows 卷枚举、只读访问、同物理盘拦截和管理员重启已实现。源码已完成原生 Qt 镜像流程、只读卷枚举及管理员隔离 VHD 删除实验。镜像可补充 PNG 内容扫描和旧日志恢复；缺少名称证据时保持原目录未知，有缺口的数据明确标为片段。[最新旧日志恢复验收](docs/milestones/07-ntfs-log-recovery.md)

## 开发与验证

桌面采用 PySide6 / Qt Widgets，核心采用 Python 标准库与独立运行的 The Sleuth Kit `fls` / `icat`。镜像模式自动识别 raw、MBR/GPT 和扩展分区中的 NTFS / 标准单 FAT exFAT / FAT12 / FAT16 / FAT32；直接扫描入口支持 Windows 上有盘符的这些卷。FAT12/16 本轮证据为独立合成镜像，FAT32 历史专用 USB 真实删除实验另行记录。整盘可只读采集为 raw 镜像。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[desktop,test,audit]'
PYTHONPATH=src .venv/bin/python -B -m recovery_desktop --tsk-bin /path/to/tsk/bin
.venv/bin/python -B tools/run_automated_tests.py --output test-results
```

开发桌面推荐 Python 3.11–3.13。包内运行时固定为 Python 3.13.12 x64。CLI 提供 `doctor / scan / resume-scan / acquire / resume-acquire / recover / verify / validate-fixture`；CLI 扫描入口限镜像，Windows 卷扫描通过桌面提供。

[开发命令、报告格式、可复现演示和 Windows 打包](docs/development.md)。Windows 包由固定上游归档离线组装，并在 Windows C++ 构建环境编译 FAT32 辅助进程；`tools/runtime-lock.json` 锁定下载地址、长度、SHA-256 和实际选用模块。包内附有对应开源组件源码、许可和辅助程序构建记录。

当前源码减少候选表内存与排序开销，修复大文件大小混排，加速 JPEG 候选去重，降低断点快照复制开销，并修复并发续扫时旧断点覆盖新进度的问题；结果见[候选表与 JPEG 优化](docs/milestones/14-candidate-memory-and-jpeg-optimization.md)、[快照优化](docs/milestones/15-checkpoint-snapshot-optimization.md)及[历史续扫验收](docs/milestones/16-resume-lock-optimization.md)。此前 rc2 管理员自动测试 359 项全部通过，包含 1,710 个参数子用例，详见[包版本验收](docs/milestones/12-automated-coverage.md)。真实 Windows exFAT 删除实验的内容、文件名和目录匹配均为 26/26；JPEG 碎片另用独立原件核验。原生窗口验收覆盖 100%、125%、150%、200% 缩放。NIST 历史样本的参考摘要来自删除后指定磁盘区域，[证据边界单独记录](tests/integration/fixture-source.md)。

隔离样本已保存 9 个删除前原件并生成四阶段镜像。同时启用 PNG 和旧日志扫描后，阶段内容匹配为 0/0、4/4、2/4、6/8，原路径匹配为 0、4、2、6。另导出 1 份文字片段，不计入完整恢复；仍有 2 个 TXT 未完整恢复，整轮保持 `incomplete`。另一独立生成的同类 Windows 样本得到相同计数。[使用方法](docs/windows-testing.md) · [验收报告](docs/milestones/07-ntfs-log-recovery.md)

另完成两组随机内容和长路径的扩展样本，每组 34 个删除目标。清空回收站后内容及原路径均为 28/34；追加 4 MiB 或 32 MiB 写入后均仅剩 2/34 的 PNG 内容，原路径未知。新增五阶段自动验收及按场景、大小统计，未启用缺乏正文证据的驻留日志恢复。[最新扩展验收](docs/milestones/08-expanded-fixture-validation.md)

已新增只读虚拟卷的直接扫描验收入口，实际验证桌面选择卷、预览、保存和重开，同盘输出及卷卸载后的访问会被拒绝。直接删除样本内容与路径均为 4/4，与同一 raw 镜像一致；输入和副本摘要未变。[最新直接卷验收](docs/milestones/09-live-volume-validation.md)

## 当前边界

- 支持 NTFS 未命名数据流、标准 exFAT 和 FAT12/16/32 的删除记录恢复；删除目录额外遍历、回收站 `$I/$R` 关联、中文名称与目录导出已实现。
- FAT32 支持元数据恢复、残留簇链提取及镜像内容深扫；增强包支持 BPB 指定的活动 FAT0/FAT1 和最大 512 KiB 簇。删除可能丢失短文件名首字符和簇链。名称与内容标为待核对，缺失首字符不猜原名；完整长度导出也可能不是原内容。
- 镜像可选 PNG 深度扫描，连续静态 PNG 最大 256 MiB；额外的两片段重组默认关闭，最大 8 MiB，仅搜索前 8 个簇边界和附近 128 个空闲尾簇。校验块结构与 CRC，不恢复原名与路径，可能产生重复或内嵌图片候选。
- 镜像可选旧 NTFS 日志恢复，支持部分日志格式中的非驻留数据及复用记录；片段单独标记、保存和统计，历史名称与内容仍需核对。
- JPEG 内容扫描最多 64 MiB / 4000 万像素；基线 JPEG 碎片重组最多 8 MiB，可尝试顺序空闲段或邻近两段拼接。歧义结果跳过，重组结果明确标为待核对，不推断原名与路径。
- 镜像可选 DOCX/XLSX 内容扫描，支持未分配空间中的连续、未加密普通文档，最大 64 MiB；核对 ZIP 记录、解压长度、CRC、OPC 主文档关系和 XML，不恢复原名与目录，也不证明正文与删除前一致。详细限制见 [Office 验收说明](docs/milestones/18-office-content-recovery.md)。
- 只读采集支持文件、Windows 卷和整盘，先读取正常区域，再缩小失败区域并有限重试；记录坏区、取消和续采进度。镜像扫描保存元数据目录队列及 PNG/JPEG/Office 块进度，可继续中断任务。
- FAT32 主引导无效时，可使用唯一有效的备用引导只读扫描，选择结果写入报告；不向源盘修复或写回。
- 暂不支持 TexFAT、APFS、任意格式的碎片重组、BitLocker/EFS 解密、硬件维修和 TRIM 逆转。
- 镜像模式在关键操作前后比较完整 SHA-256；真实卷只能核对设备身份，Windows 可能继续改变卷内容。
- 清空回收站、追加写入和只读虚拟卷的直接访问已完成隔离 VHD 实测；专用 USB 的直接删除实验单独记录于 [实盘验收](docs/milestones/20-physical-usb-validation.md)。物理拔盘、真实 UAC 取消及跨显示器 DPI 切换仍待外部环境验收。

## 产品与调研

- [第一版用户、问题与产品范围](docs/product-brief.md)
- [市场功能、实现方式与超越条件](docs/research/market-and-implementation.md)
- [竞品矩阵](docs/research/competitor-matrix.md)
- [开源组件审计](docs/research/opensource-audit.md)
- [公平对照测试方案](docs/research/benchmark-plan.md)
- [历史 0.1 原型验收](docs/milestones/01-ntfs-prototype.md)

研究核查日期为 2026-09-12，当前源码说明更新于 2026-10-29。尚未完成竞品实测，不宣称恢复率领先。当前价值是免费导出、清楚的本地流程、可审计的结果与开源实现；算法优势要通过独立样本验证。

## 开源许可与参与

本项目代码采用 [MIT License](LICENSE)。随便携包提供的 Python、Qt/PySide6、TSK 等组件遵循各自许可，见[第三方声明](THIRD_PARTY_NOTICES.md)；对应开源组件源码与许可文本随包提供。

欢迎提交 Issue 或 Pull Request。报告问题时提供软件版本、Windows 版本、介质/文件系统类型、操作步骤与错误信息；请先移除报告中的个人文件名和路径，不要上传个人磁盘镜像或恢复文件。复现与验证方法见[开发说明](docs/development.md)。
