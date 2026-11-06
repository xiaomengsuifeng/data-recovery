# 结果操作、图片预览与整进程内存优化

日期：2026-10-29。版本仍为 0.3.0rc2，延续当前产品范围及会话格式。本轮完成筛选后批量勾选、连续收窄搜索、后台图片解码，以及整进程内存测量与优化。新包还包含第 29–31 轮尚未进入旧包的优化。

## 实现与行为

- 部分可见结果全选直接使用源行号快照，避免逐条建立并转换 Qt 索引；隐藏已选项、所选字节合计和一次更新通知保持原行为。
- 新查询包含旧查询、文件类型保持或从全部收窄时，只检查之前可见的行。退格、清空、扩大类型和源数据变化完整重建；并列顺序、UTF-16 名称顺序和大整数大小排序保持原语义。
- 双向行号表使用以不可变 bytes 为底层的紧凑 32 位整数视图。安装时持有独立视图，释放外部准备结果不使代理失效；拒绝可变底层、无效格式、重复和越界行号。候选字典仍复制隔离。
- 相同原目录共享显示字符串和 casefold 排序字符串，大小写不同的目录仍保留各自显示值。
- 图片在原有预览 Worker 内解码为 QImage，GUI 线程仅创建 QPixmap 并显示。保留 32 MiB 编码数据、4000 万像素和 64 MiB 解码分配边界；取消、关闭或切换文件后的迟到结果不显示。损坏图片完成后给出错误提示，不停留在“正在生成”。

Qt 原生解码调用无法在执行中强制中断，取消在解码前后检查。后台解码改善界面响应，不承诺缩短完整预览耗时；小 JPEG 会增加少量线程调度成本。未新增依赖、未改变恢复算法、未扩大 10 万候选预算。

## 可复现性能对照

基线为本轮开始保存的第 31 轮工作区源码，不是旧 Git HEAD。Windows 11、Python 3.13.2、PySide6 6.8.3；同机串行执行，前后交替三轮取中位数，输入和代码摘要写入 JSON。列表以完整候选 ID 序列、选择集合和字节数校验，不以行数代替正确性。图片比较实际 QLabel 渲染像素摘要。

10 万条结果的端到端结果如下，时间单位为毫秒：

| 操作 | 优化前 | 优化后 |
| --- | ---: | ---: |
| 选择 99% 可见结果 | 398.22 | 45.71 |
| 选择 50% 可见结果 | 208.36 | 28.27 |
| 连续收窄搜索序列 | 126.65 | 52.37 |
| 已无匹配后继续收窄 | 13.15 | 0.68 |
| 退格扩大搜索 | 25.61 | 25.84 |
| 扩大文件类型 | 35.76 | 37.88 |
| 清空筛选 | 113.97 | 115.94 |
| 全部可见时全选 | 40.89 | 44.20 |
| 初次完整载入 | 720.81 | 704.35 |
| 名称升序排列 | 56.81 | 59.87 |
| 大小升序排列 | 33.43 | 36.96 |
| 带初始稀疏条件载入 | 656.64 | 663.47 |

紧凑映射的转换增加约 2–4 毫秒的部分排序成本。普通载入、退格、清空和全可见选择没有普遍提速，保留其实际结果。连续搜索的收益随收窄比例变化，反向表仍按全部候选数分配。

4000×4000 图片，包含实际显示和 Worker 释放：

| 场景 | 优化前 | 优化后 |
| --- | ---: | ---: |
| PNG 最长 GUI 事件间隔 | 56.48 ms | 12.58 ms |
| PNG 完整预览耗时 | 58.28 ms | 59.84 ms |
| JPEG 最长 GUI 事件间隔 | 7.67 ms | 10.53 ms |
| JPEG 完整预览耗时 | 7.67 ms | 10.96 ms |

内存使用独立新进程、真实窗口和 Windows 进程计数器，包含输入报告、Python 和 Qt。等待 DeferredDelete 释放 Worker 后采样，避免测试驱动保留旧会话。下表单位 MiB（1024² 字节），三轮中位数：

| 阶段/指标 | 优化前 | 优化后 |
| --- | ---: | ---: |
| 载入后进程工作集 | 241.72 | 225.27 |
| 筛选并选择后工作集 | 255.42 | 226.99 |
| 替换会话后工作集 | 327.02 | 298.07 |
| 全流程工作集峰值 | 409.99 | 383.72 |
| 全流程私有提交峰值 | 510.61 | 485.11 |
| 双向行号表对象占用 | 6.86 | 0.76 |

峰值是整个进程生命周期峰值，不是某阶段局部峰值；不包含恢复源读取。这里使用重复目录合成样本，不代表所有真实数据布局的固定节省比例。计数器定义见 [Microsoft PROCESS_MEMORY_COUNTERS_EX](https://learn.microsoft.com/en-us/windows/win32/api/psapi/ns-psapi-process_memory_counters_ex)。

证据集中于本机 `artifacts/optimization-package-20261029/`：`incremental-benchmark.json`、`desktop-benchmark.json`、`preview-benchmark.json`、`memory-benchmark.json`。复现命令（输出路径必须尚不存在）：

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_incremental_filter.py --baseline-dir artifacts/optimization-package-20261029/baseline/src/recovery_desktop --output artifacts/incremental-new.json --counts 1000 10000 100000 --repeat 3
.\.venv\Scripts\python.exe -B tools/benchmark_desktop_responsiveness.py --baseline-dir artifacts/optimization-package-20261029/baseline/src/recovery_desktop --output artifacts/desktop-new.json --counts 1000 10000 100000 --repeat 3
.\.venv\Scripts\python.exe -B tools/benchmark_preview_image.py --baseline-app artifacts/optimization-package-20261029/baseline/src/recovery_desktop/app.py --output artifacts/preview-new.json --repeat 3
.\.venv\Scripts\python.exe -B tools/benchmark_desktop_memory.py --baseline-src artifacts/optimization-package-20261029/baseline/src --output artifacts/memory-new.json --repeat 3
```

基线参数执行可信的本地保存源码；其他机器需先保存待比较版本。基准输出和基线不进入发布源码，不可用旧报告替代新执行。

## 回归与新包

新增增量过滤、紧凑映射、图片解码和真实窗口预览回归，覆盖空/无匹配、退格与类型扩大、Unicode、取消、释放视图、无效底层、图像边界、EXIF、损坏图像和错误后旧会话保持。R2 补充 QtTest 打包门禁后，管理员源码严格测试 **901/901 项通过、5,961 个参数子用例，零失败/错误/跳过**；全部 src 行覆盖 **93.41%**、分支覆盖 **86.84%**，门槛分别为 88%/78%。证据为 R2 目录的 `source-tests/tests.json`、`coverage.json` 及 `source-exit.txt`（0）；首轮 900 项源码通过记录保留。

新包名称为 `ShiHui-0.3.0rc2-optimized-r2-20261029-windows-x64.zip`。构建冻结本文和对应源码；构建后的实际包验收写 ZIP 旁 `.validation.json`、`.validation.md` 和 `.sha256`，以其状态为准。旧包保留，版本号不变，未公开发布。

首次 optimized 包的运行依赖和完整性检查通过，但 27 项新增 QtTest 回归因精简包未收录 QtTest 而跳过，严格验收状态为 incomplete，不能交付为全通过。R2 从同一个 SHA-256 锁定的 PySide6 6.8.3 归档补齐 QtTest 验收组件，不变更依赖版本。失败包和原始记录保留于首轮证据目录；R2 严格源码和包验收另存于 `artifacts/optimization-package-20261029-r2/`。产品源码未因这次打包修复改变，上述基准仍绑定相同产品源码。

包验收要求：包内 Python/Qt/应用模块来源校验、严格零跳过全套回归、原生辅助程序门禁、真实 TSK 合成恢复流程、NTFS/exFAT 独立原件匹配、四档 Windows DPI、原生 10 万条结果与后台图片预览，以及最终 ZIP/清单/工作区文件逐项一致性。原生截图还需实际查看后才能记为视觉通过。

本轮全部使用软件和合成镜像。物理拔盘、真实坏盘、UAC 安全桌面和跨屏 DPI 切换不在本轮证据内；历史 USB 验收仍见对应里程碑，不挪作本包新测试。
