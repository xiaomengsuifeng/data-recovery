# 列表响应与 JPEG 内存优化

日期：2026-10-28。本轮在[上一轮位图及结果页优化](29-bitmap-and-result-optimization.md)的工作区基础上继续处理三项已确认的问题：大列表载入与排序、连续输入搜索、JPEG 提取中的整份摘要副本。不改变恢复范围、格式或判定，不增加依赖。

## 结果列表

达到 5,000 个候选时，载入在后台验证记录、复制候选并准备显示/排序/搜索缓存。每 256 个候选报告进度并检查取消。准备成功后才在 GUI 线程一次替换模型、会话、条件和选择；小列表保持同步路径。扫描和读取记录的工作线程结束后再移交整理任务，忙碌状态不会中途解除。取消、关闭、迟到的结果信号、校验失败或内存准备失败都不会替换旧会话和已有选择。首页的扫描条件仅在成功载入后清空。

最终 Qt 映射安装与排序仍在 GUI 线程同步执行。进入该阶段时显示“正在排列候选文件”，结束可取消的准备阶段。这一轮减少排序开销，没有实现任意规模列表完全无停顿。模型直接检查平面行列边界并创建索引，保留精确整数、UTF-16 字符串顺序、同值稳定性和 Qt 非默认配置的比较语义；没有添加每行 Unicode 排序副本。

达到 5,000 行的结果页将连续输入合并为末次输入后 150 毫秒的一次筛选，并显示等待提示。Enter、切换类型、清空搜索及“选择当前结果”立即应用最新条件；预览前也会应用待处理条件，避免预览已经被新条件排除的项目。隐藏的已选文件仍保留。新会话载入或窗口关闭会停止旧定时器。

## JPEG

`inspect_jpeg` 在 EOI 位置用有界 `memoryview` 计算原有 SHA-256，避免 `bytearray` 前缀切片复制整个 JPEG。视图在成功及异常路径均释放，包括异常 traceback 仍被保存时；调用者之后仍可扩展扫描缓冲区。EOI 后的数据不参与摘要，结构、基线熵、渐进标记、分配状态及导出前摘要检查均保留。

`tools/benchmark_jpeg_memory.py` 使用 1 / 16 / 48 MiB 的合法 APP 填充 JPEG，比较 bytes/bytearray、有无 EOI 尾部及真实提取路径。各场景三轮，耗时和 tracemalloc 分开采样；提取到独立摘要 sink，不保留另一份输出，原件摘要和每次位图复核均有断言。48 MiB 样本提取的 Python 追踪峰值由 **104,088,063 字节（99.27 MiB）降至 53,885,369 字节（51.39 MiB），降低约 48.2%**。bytearray 校验临时峰值由 50,335,302 降至 132,192 字节；恰好以 EOI 结尾的 bytes 负对照没有峰值改善。

这些数值不等于进程 RSS，也不代表完整照片集、真实介质或整个恢复流程的速度。基准使用合成位图后端；原生 TSK/Qt 集成另行验证。

## 复现与证据

本轮证据集中在 `artifacts/responsiveness-20261028/`。基线 `baseline/recovery_desktop/` 和 `baseline/recovery_core/jpeg.py` 保存了本轮开始时的实际工作区源码，包含上一轮未提交优化，不能仅用 `f4b280c` 代替本轮基线。桌面基准隔离加载旧 app/model/worker，使用相同 Unicode 候选交替测量实际窗口：完整载入、同步入口返回、10 毫秒 Qt 心跳的最大间隔，以及四次相邻输入的筛选次数和总延迟；逐个比较最终排序 ID、选择集和大小。

环境为 Windows 11 build 26300、Python 3.13.2、PySide6/Qt 6.8.3。`desktop-benchmark-final.json` 为最终版本，三轮中位数如下；较早的 `desktop-benchmark.json` 使用修复排序配置边界前的版本，只保留为过程记录，不能当作最终性能证据。

| Unicode 候选数 | 完整载入：基线 → 当前 | 四次连续输入至筛选完成：基线 → 当前 | 筛选配置次数：基线 → 当前 |
| --- | ---: | ---: | ---: |
| 1,000 | 0.091 → 0.074 秒 | 0.087 → 0.092 秒 | 4 → 4 |
| 10,000 | 1.070 → 0.875 秒 | 0.126 → 0.242 秒 | 4 → 1 |
| 100,000 | 12.646 → 10.126 秒 | 0.498 → 0.442 秒 | 4 → 1 |

10 万行完整载入耗时减少约 **19.9%**；载入入口约 0.314 毫秒返回，但这只是后台启动，**不能当作完整载入耗时**。同场测量的最大事件循环间隔从 **12.643 秒降至 9.488 秒**，仍有明显同步排序停顿。输入合并减少重复筛选，但主动等待 150 毫秒，因此 1 万行样本的最终显示延迟反而增加约 116 毫秒；Enter、清空、切类型、选择和预览提供立即执行路径。这些都是本机合成候选的结果，不是磁盘扫描吞吐或恢复率。

以下命令中的基线必须是自己保存的可信源码，因为基准会执行它。输出必须使用新路径，不能覆盖旧证据。

```powershell
.\.venv\Scripts\python.exe -B tools/benchmark_desktop_responsiveness.py --baseline-dir artifacts/responsiveness-20261028/baseline/recovery_desktop --output artifacts/desktop-new.json --counts 1000 10000 100000 --repeat 3
.\.venv\Scripts\python.exe -B tools/benchmark_jpeg_memory.py --baseline-file artifacts/responsiveness-20261028/baseline/recovery_core/jpeg.py --output artifacts/jpeg-new.json --sizes-mib 1 16 48 --repeats 3
.\.venv\Scripts\python.exe -B tools/run_automated_tests.py --output artifacts/responsiveness-tests-new --min-lines 88 --min-branches 78 --require-no-skips
```

测试覆盖正常、空列表、损坏输入、准备失败、GUI 线程边界、各种取消时序、搜索合并和立即执行的动作，以及 JPEG 输入/异常/真实提取校验。排序差分还覆盖手动阻断信号和 `QSignalBlocker` 后变更配置、空模型重置/切换来源、空筛选后恢复结果，防止配置缓存过期改变顺序。Windows 无跳过套件需要创建符号链接的权限。性能测量和完整回归串行运行，避免相互争用 CPU。

## 验收结果

- 管理员严格源码套件 **855/855 通过**，含 **5,640 个参数子用例**，零失败、错误、跳过。行覆盖 **93.17%**，分支覆盖 **86.49%**，分别通过 88% / 78% 门槛，没有排除源文件。证据：`source-tests/tests.json`、`coverage.json`、`tests.log`。
- `native-results/acceptance.json`：实际 Windows Qt 窗口载入 10 万个合成候选；准备阶段取消后保留旧会话及勾选，单次测得取消后约 34 毫秒结束任务；再次完整载入、连续输入、类型过滤和选择 2,777 个匹配项通过。等待搜索与筛选完成截图已检查。取消耗时是单次功能验收记录，不是性能保证。
- `native-fat32/validation.json`：当前源码与真实 TSK 完成元数据扫描、预览、选择、保存和重开，6 个正例逐字节匹配原件，2 个负例保持预期不匹配；源镜像与原件未变。
- `native-content/fat32-carving-acceptance.json`：四格式深扫、取消续扫、原生窗口预览、导出及重开通过，PNG/JPEG/DOCX/XLSX **4/4** 匹配独立原件，负例被排除；原路径匹配仍为 0，内容深扫没有恢复或虚构原名与目录。源镜像、原件和执行源码摘要未变。JPEG、XLSX 预览截图已检查。

原生恢复验收复用冻结便携包内的 TSK 二进制，运行本轮仓库源码，记录 `installed_runtime: false`，不是新包验收。`final-summary.json` 核对本轮全部测试输入、基准及原生报告的源码摘要，并绑定最终文档和证据文件摘要。字体目录提示出现在离屏测试日志中；Windows 原生截图中文字可读，测试没有跳过。

## 交付边界

本轮为源码优化，未修改物理设备。此前 `ShiHui-0.3.0rc2-software-closure-20261028-windows-x64.zip` 保持冻结，不包含本轮或上一轮源码优化；未重新打包、提交或推送。真实故障介质及硬件验收边界仍见[软件收尾记录](28-software-closure.md)。
