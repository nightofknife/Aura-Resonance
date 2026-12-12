# 模板匹配执行与阶段计时

## 执行方式

[`VisionService`](../../plans/aura_base/src/services/vision_service.py) 的四类模板 API 共用同步请求内核。

- `find_template` / `find_template_async`
- `find_all_templates` / `find_all_templates_async`
- `find_templates_batch` / `find_templates_batch_async`
- `find_all_templates_batch` / `find_all_templates_batch_async`

同步入口直接在调用线程准备图像、匹配及包装结果，不再回到 scheduler 事件循环后向默认线程池二次提交工作。普通同步线程调用不再要求存在 scheduler loop。原先对 scheduler 事件循环线程调用同步接口的拒绝行为继续保留。

异步入口将整个请求交给后台线程，包括文件读取、解码和预处理。单模板入口使用 `asyncio.to_thread`，批量入口使用 `tracked_to_thread` 追踪排队和执行。每批只准备一次源图，结果仍按模板输入顺序返回。

预处理、颜色约定、蒙版、匹配方法、阈值、分数归一化、NMS、结果排序及 `debug_info` 不变。四类请求仍只捕获 `FileNotFoundError`、`TypeError`、`ValueError`，并返回各自原有失败结果；batch 蒙版数量不符仍向外抛出 `ValueError`。`cv2.error` 等其他异常继续传播。

## 批量匹配线程池

少于 4 张模板时在请求线程串行匹配。首次匹配至少 4 张模板时，服务实例按需创建线程池。单目标和多目标批量入口共享最多 8 个匹配线程。每个实例最多同时提交 16 个尚未完成的匹配，达到上限时提交方等待空位。这里的上限只计算模板匹配任务，不包含图像准备、异步入口使用的默认线程池或 OpenCV 内部线程。

服务退出时调用同步 `shutdown()`，等待已经进入图像准备和匹配阶段的批次完成，再回收池内线程。关停前仍在默认线程池排队的异步批次会在调度时取消，不再读取图像或重建线程池。重复调用安全，之后收到新的并行请求时会重建线程池。服务注册表清理时通过 `shutdown_on_clear` 声明执行这个钩子。直接创建独立服务的调用方应在结束使用后调用 `shutdown()`。

## 取消与图像所有权

批量入口遇到匹配异常时，按输入顺序传播首个错误，取消本批尚未开始的匹配，等待仍在读取图像的匹配完成。其他批次继续执行。

异步批量请求收到取消时，尚未开始的请求会跳过图像读取。已经开始的请求等到本批释放图像后才向调用方抛出 `CancelledError`。重复取消不会提前结束等待。OpenCV 计算无法强制中断，因此大批量任务可能增加取消等待时间。调用方应等到请求返回或抛出异常后再覆盖传入的帧。

单模板异步入口仍可能在调用方取消后继续运行。同步 Action 沿用原有取消标记和宽限等待。上述线程池和批量取消行为仅适用于这两个批量 API 及其异步入口，业务私有匹配、`find_color` 和截图流有各自的生命周期。

`vision_actions.find_image` 普通模式借用 capture 的独立图像，匹配路径不原地修改该源图；inspect 模式仍复制图像保留调试快照。后台 WGC 会原地更新共享帧，锁内快照复制仍保留。

## 启用采样计时

在启动应用的进程环境中设置 `AURA_VISION_TIMING_SAMPLE_EVERY`：

| 值 | 行为 |
| --- | --- |
| 未设置、`0`、负数或无效整数 | 关闭 |
| `1` | 记录每次调用 |
| `N > 1` | 每个 operation 分别记录第 1、1+N、1+2N 次调用 |

变量在私有计时模块首次导入时读取，变更后需要重启应用。计数器在同一进程内共享；同一个模板 API 的 sync / async 调用共用计数，不同 API 分别计数。`template_capture` 有自己的计数，由六个基础模板动作共享。

关闭时不创建请求计时器、不读取阶段时钟，也不记录事件。启用采样会引入时钟、统计锁和日志开销，尤其是 `N=1`，不应将其作为无开销运行模式。

实际开始执行的采样请求在工作结束时写入一条既有 RuntimeTrace `vision.timing` 事件，可在应用日志中搜索该事件名。使用既有 cid / activity 关联调用，不保存源图、模板像素或文件路径，不改写匹配结果的 `debug_info`。

## 事件字段

| 字段 | 含义 |
| --- | --- |
| `operation` | 四类模板 API 名或 `template_capture` |
| `execution` | 模板请求的 `sync` / `async` |
| `queue_ms` | async 从准备提交到 worker 开始的等待；sync 和捕获为 0 |
| `work_ms` | worker 或同步请求开始至结束的墙钟时间 |
| `total_ms` | 提交至工作结束的时间，包含 async 排队 |
| `stage_ms.source_prepare` | 源图准备耗时，batch 仍只执行一次 |
| `stage_ms.template_prepare_sum` | 模板准备耗时合计 |
| `stage_ms.mask_prepare_sum` | 蒙版准备耗时合计 |
| `stage_ms.match_sum` | 所有 `cv2.matchTemplate` 调用耗时之和 |
| `stage_ms.postprocess_sum` | 已完成的匹配后处理耗时之和，包含 all 的候选构造和 NMS |
| `stage_ms.batch_compute_wall` | batch 准备结束后，匹配排队、计算、结果收集及异常收尾的墙钟时间 |
| `stage_calls` | 各阶段记录次数 |
| `candidate_count` | all 请求过阈值像素候选数，batch 为合计；best 请求为 0 |
| `source_kind` / `source_shape` | 源图输入类型、数组形状；路径输入不额外解码以获取尺寸 |
| `template_count` / `path_template_count` | 列表/元组输入的模板总数、字符串路径模板数 |
| `use_grayscale` / `match_method` / `preprocess` | 当前准备及匹配配置 |
| `status` / `error_type` | 请求执行状态、异常类型，不包含异常正文 |

阶段缺失表示没有执行或没有完成该阶段。并行 batch 的 `*_sum` 可能大于请求墙钟时间，各阶段不能直接相加作为占比；`batch_compute_wall` 与其包含的 match / postprocess 也不能重复相加。

`completed` 表示调用正常返回，包括未识别到目标；`handled_error` 表示按既有契约将错误转换为失败结果；`failed` 表示异常继续向外传播。计时记录失败不覆盖原结果或异常。

`total_ms` 表示工作完成时间，不代表已取消的异步调用方等待了同样长的时间。排队后尚未开始的工作若被取消，可能不会有完成事件。

## 截图计时边界

基础 `vision_actions` 的六个截图入口单独记录 `template_capture`，附带 `action` 和 `region`。其 `work_ms` 为 `app.capture` 调用耗时，不包含后续路径解析或匹配。capture 返回 `success=False` 仍表示调用正常返回，保留原动作的失败处理；捕获异常标为 `failed` 并原样抛出。

业务直接调用 `app.capture`、直接调用 `cv2.matchTemplate` 的路径不自动覆盖。城市识别等业务已有的总耗时仍可保留，但不能直接当作纯匹配耗时。

## 2026-12-12 离线对照

以下数据比较 `b27fb777` 的临时线程池与服务级线程池。使用 Python 3.12.10、NumPy 2.4.6、OpenCV 4.13.0，在同一进程交替调用两版同步 `find_templates_batch`，参数使用默认值。每组先各预热 5 次，再交替执行 31 轮，每轮各执行 5 次。表中数值为每轮单次平均耗时的中位数，单位为毫秒。两版逐项比较了返回结果。

| 源图宽 × 高 | 模板数 | OpenCV 默认 32 线程，临时池 → 复用池 | OpenCV 单线程，临时池 → 复用池 |
| --- | ---: | ---: | ---: |
| 240 × 80 | 4 | 1.027 → 0.660 | 0.971 → 0.653 |
| 240 × 80 | 8 | 1.465 → 0.964 | 1.408 → 0.858 |
| 640 × 360 | 4 | 4.190 → 3.662 | 4.592 → 3.983 |
| 640 × 360 | 8 | 6.668 → 5.678 | 7.296 → 6.558 |

输入由 `np.random.default_rng(20261212)` 按上表尺寸先后生成两张三通道 `uint8` 源图，取值范围为 0 到 255。同一尺寸的两种批量共享源图。第 `i` 张模板从 `(8*i, 4*i)` 开始裁取宽 20、高 18 的区域并复制，`i` 从 0 开始。

另用 240 × 80 的源图连续匹配 20 批、每批 8 张模板。临时池在 OpenCV 默认线程设置下共创建 97 个匹配线程，单线程设置下共创建 95 个。复用池在两种设置下均创建 8 个，空闲时保留这 8 个线程，调用 `shutdown()` 后均已退出。线程创建数量随任务调度变化。以上仅覆盖合成图像上的单调用方热态匹配，未测真实窗口、截图等待、游戏批次分布或多调用方的吞吐。
