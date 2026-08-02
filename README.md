# PDF 施工进度识别组件

一个可独立运行、也可嵌入现有网站的 FastAPI 组件。用户上传招标文件或施工类 PDF 后，系统提取原文中明确出现的工程施工任务，建立最多五层 WBS，推断前置关系，并按项目开工日期和自然日工期生成参考进度表。

## 第一版已实现

- 单个 PDF：最大 50MB、1000 页。
- 文字页使用 PyMuPDF 直接提取。
- 文字层缺失、乱码或主要为图片的页面使用 RapidOCR。
- 本地高召回评分只负责排序，不直接永久删除低分页面。
- DeepSeek 对全部页面清单进行补漏，再对候选页面抽取任务。
- 只提取原文明确出现的施工任务，不根据施工常识补工序。
- 支持最多五层父子结构，必要的父阶段会标记为模型归纳。
- 支持 FS、SS、FF、SF、正负时距和多个前置任务。
- 没有前置关系时，DeepSeek 优先从已提取任务中匹配；无法可靠匹配时按独立任务处理。
- 具有明确节点语义且工期大于 0 时，拆为普通任务和 0 天完成里程碑。
- 完成型依赖（FS、FF）迁移到新增的完成里程碑；开始型依赖保留在原任务。
- 缺失工期必须由用户填写；冲突工期由用户选择。
- 原文有开始和结束日期时，按自然日反算工期。
- 循环依赖优先移除置信度最低的 DeepSeek 推断关系；纯原文关系形成循环时停止排程。
- 父阶段只作为汇总标题，日期由子任务最早开始和最晚结束汇总。
- 合同总工期只用于超期校验，不自动压缩任务。
- 页面支持阶段折叠、搜索、筛选、PDF 原文区域高亮。
- 导出完整 JSON 和精简 CSV。
- 文件和中间结果默认保留 24 小时。

## 暂未实现

- 最终任务表的新增、删除和自由修改。
- 甘特图编辑、资源分配、施工日历和多人协作。
- 数据库持久化和登录系统。
- 生产级分布式任务队列。当前后台任务运行在单个 FastAPI 进程内。

## Windows 启动

建议安装 Python 3.11。

1. 解压项目。
2. 双击 `run.bat`，或在项目目录执行：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

3. 打开 `.env`，填写：

```env
DEEPSEEK_API_KEY=你的APIKey
```

4. 启动：

```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

5. 浏览器访问 `http://127.0.0.1:8000`。

## DeepSeek 策略

默认配置：

```env
DEEPSEEK_FAST_MODEL=deepseek-v4-flash
DEEPSEEK_FALLBACK_MODEL=deepseek-v4-pro
```

一般页面筛选、任务抽取和关系匹配使用快速模型。请求失败、JSON 截断或结构异常时，自动调用回退模型。模型名都可以在 `.env` 中修改，以兼容账户当前可用模型。

## CSV 字段

```text
ID, WBS, 任务名称, 类型, 父任务, 工期, 前置关系, 开始日期, 结束日期
```

来源页码、工期来源、关系来源和警告保存在完整 JSON 以及网页校验视图中，不放入 CSV。

## 排程口径

- 使用自然日。
- 工期 5 天、9 月 1 日开始，则结束日期为 9 月 5 日。
- FS+0 的后续任务从前置任务结束后的下一天开始。
- SS、FF、SF 按包含首尾日期的离散自然日模型计算。
- 一个任务存在多个前置约束时，取满足全部约束的最晚开始日期。
- 没有可靠前置关系的独立任务从项目开工日期开始。
- 修改工期后的传播能力已经在后端排程引擎中实现，后续增加编辑界面时无需重写排程核心。

## 处理速度

设计目标是：1000 页、50MB 以内、文字页占比不低于 80% 的混合 PDF，在普通 4～8 核 CPU、网络和 DeepSeek API 正常时尽量控制在 10 分钟内。全扫描 PDF 的 OCR 时间取决于机器性能，不能保证 10 分钟。

## 测试

```bash
pytest -q
```

## 主要目录

```text
app/main.py                         API 与后台任务
app/services/pdf_parser.py          文字提取、OCR 和坐标
app/services/relevance.py           高召回页面评分
app/services/extraction_pipeline.py DeepSeek 抽取、去重、层级和关系
app/services/scheduler.py           循环修复与日期计算
app/services/export_service.py      JSON / CSV 导出
app/static/                          页面组件
tests/                               排程与里程碑测试
```

## 生产部署提醒

FastAPI 自带的进程内后台任务适合本地演示和单机第一版。若部署为多 Worker 或要求服务重启后自动续跑，应将 `_process_job` 替换为 Celery、RQ、Dramatiq 等任务队列，并把 `data/jobs` 替换为数据库与对象存储。
