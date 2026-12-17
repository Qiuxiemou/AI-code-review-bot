# AI-code-review-bot

用 GitHub App 接收 PR 事件，结合对应提交的 CI 结果审查变更，以中文给出功能、格式与注释建议。审查意见只能定位到补丁中的新增行。线上模型沿用 Gemini 配置。

## 本地验证

使用 Python 3.12。在项目根目录执行以下命令。安装依赖后，单元测试和离线回放都不需要 GitHub 或模型凭据。

~~~bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-bench.txt
python -m pytest -q
bash reproduce.sh
~~~

测试范围由 pytest.ini 限定在 tests 目录。根目录的 test_webhook_local.py 会读取 .env 并请求本地服务，只用于手动联调。

## 预览审查

运行线上预览前，请安装 requirements.txt 中的服务依赖，核对 worker/publish_review.py 和 worker/tasks.py 的目标仓库，并配置 GitHub App 及模型凭据。下面的命令会请求在线服务，可能产生模型费用。请将 123 换成目标 PR 号。

~~~bash
python -m worker.publish_review 123
python -m worker.publish_review 123 --advisory
python -m worker.publish_review 123 --exhaustive
~~~

常规命令默认预览。--advisory 包含可选建议。--exhaustive 进一步比较跨文件上下文，并列出各个方法、文件或表达式的独立意见。这两个预览选项都不能和 --publish 同用。CI 任务在常规模式下发布，并核对排队时和执行时的提交 SHA。

| 配置 | 默认值 | 作用 |
| --- | --- | --- |
| REVIEW_CONTRACTS | 1 | 启用本地契约和语义检查 |
| REVIEW_FOLLOWUP | 0 | 设为 1 时增加一次模型复核阶段 |
| REVIEW_STANDARDS | 0 | 设为 1 时从基分支读取并匹配支持的仓库规范 |
| REVIEW_CONTEXT_FILES | 0 | 大于零时按变更规模获取指定数量的文件上下文，启用前核对数据范围 |
| REVIEW_JOB_TIMEOUT | 900 | CI 完成后入队的审查任务超时秒数，原固定值为 120 |

## 离线评测

V10 对 Qodo 的 100 个 PR 进行历史回放。完整预览匹配 465/580 个参考问题，召回率 80.17%。保留合并时为 73.10%。这批样本用于规则开发，复用旧审查和判定记录，不能据此推断线上默认配置在新仓库的效果。

- [评测方法、分数与限制](bench/README.md)
- [中文评测报告](bench/reports/秋实代码审查第十版评测.docx)
- [新增命中与原始片段](bench/reports/matches.csv)
- [分组指标](bench/reports/summary.json)
- [从 634e035 升级的累积补丁和 V9 至 V10 的增量补丁](bench/reports/patches.zip)

补丁只用于对照或单独应用到相应旧版本。当前分支已包含全部代码，无需再应用补丁。
