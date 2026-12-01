# 科创债一级发行定价与信用研究 Agent

项目提供三个内置案例，覆盖事前证据、研究定价、申购复核与独立事后验证。核心定价由 Python 执行，DeepSeek 用工具证据生成研究分析。

| 案例 | 研究状态 | 展示内容 |
| --- | --- | --- |
| 26宁德时代MTN007B | 条件性估值 | 四日官方曲线、同主体可比、行情代理、敏感性与独立发行结果验证 |
| 26中创新航MTN001 | 暂停定价 | 未确认条款、同行财务、缺证拦截与发行结果留存 |
| DEMO-TARGET | 模拟估值 · 完整流程 | 发行定价、三档偿债压力、询价与人工复核 |

有效真实输入通过引擎定价闸门后显示“正式估值”。正式估值仍须另行通过申购和准入复核。

```bash
bash scripts/setup_environment.sh
.venv/bin/python -m streamlit run app.py --server.address 127.0.0.1
.venv/bin/python -m unittest discover -v
```

侧栏切换案例和六个页面。网页默认以公开展示配置打开宁德时代案例，提供历史真实报告、脱敏执行记录和本地复算。授权即时研究使用服务端 Secrets 和 `deepseek-v4-pro` 的 `high` 思考强度。本机开发配置和终端 Agent 保留原有环境变量入口。实际发行数据在“模型验证与项目说明”页主动读取。[Community Cloud 部署与公开验收](docs/Community-Cloud部署.md)

```bash
.venv/bin/python -m bond_agent --builtin catl --mode offline
.venv/bin/python -m bond_agent --builtin catl --mode llm --provider deepseek --log logs/catl-preissue.json
.venv/bin/python -m bond_pricing.verification --builtin catl
```

[宁德时代补证及定价研究](docs/real_cases/catl-2026-mtn007b/补证与定价回溯.md) · [旗舰思考研究摘要](docs/real_cases/catl-2026-mtn007b/Agent事前研究报告.md) · [中创新航事前研究](docs/real_cases/calb-2026-mtn001/README.md) · [系统使用说明](docs/系统使用说明.md) · [真实联调验收](docs/真实联调验收.md)

## 原型与重建记录

项目按可恢复附件和业务验收要求分阶段重建。历史源码和原测试套件未能恢复。

## 原始附件 README · Codex 开发原型 V1.1

1. 解压项目，将文件夹及业务说明文档添加至 Codex；先要求读取 `AGENTS.md`、检查原有代码并运行 `python pricing.py`。
2. `AGENTS.md` 包含业务SOP及待开发任务；`target.json`、`comparables.csv` 为模拟数据；`pricing.py` 为原始离线测算工具；`demo_result.json` 为示例运行结果。
3. 正常结果：3只入选，2只排除；加权发行利差50BP，估值中枢2.28%，情景区间2.18%–2.38%，询价2.35%比中枢高7BP，偿债覆盖1.0465倍，仍待审批。
4. 此包仅实现可复现离线定价计算及 Codex开发指令原型，没有 API 工具注册、实时市场接口、真实交易、真实全行业样本或正式信用评级。用真实数据时须更新筛选条件、财务数据和利差调整依据。
5. 可选历史验证目标：26中联重科MTN002(科创债)，发行日2026-07-09，5年期。另行获取发行前材料及同期限可比样本；本包模拟三年期数据不能用于该券。发行结果作为事后对照：https://www.chinamoney.com.cn/chinese/ltss1/20260710/3373806.html
6. 计划使用大模型API工具调用及Streamlit构建独立应用。Codex是开发工具，不是已接入的运行时定价Agent。尚未实现改进模型、API调用、在线部署或真实回测。

## 重建 V2.0 金融引擎

```bash
python pricing.py
python -m bond_pricing
python -m bond_pricing --case private_data/case.json --output output/pricing.json
python -m unittest discover -v
```

Python 3.11 及以上。原始案例继续复现 2.28%。重建 V2.0 的原附件衍生模拟中枢为 2.28071747%，本地引擎输出计算、证据、缺失及复核事项。自备案例和导出目录需先创建。

- [金融模型说明](docs/金融模型说明.md)
- [数据字段](docs/数据字段.md)
- [重建记录和实际测试](docs/重建记录.md)

## Agent 工具调用

```bash
python -m bond_agent --mode offline --task "完整科创债打新分析" --log logs/offline.json
python -m bond_agent --mode mock --task "分析模拟科技制造公司偿债能力"
```

[技术架构与运行模式](docs/Agent技术架构.md) · [工具接口和业务流程](docs/工具调用流程.md)

## Streamlit 应用

在 Linux 或 Codex Cloud 的项目根目录运行以下命令。启动和测试均直接使用项目虚拟环境的解释器。

```bash
bash scripts/setup_environment.sh
.venv/bin/python -m streamlit run app.py --server.address 127.0.0.1
```

支持目标券切换、本地资料导入、离线与 Mock 演示、真实模式、工具明细与报告导出。详细启动、API 和本地部署说明见 [使用手册](docs/系统使用说明.md)。


## OpenAI / DeepSeek

默认 DeepSeek `deepseek-flash`，可从页面或 `BOND_MODEL_PROVIDER` 切换 OpenAI。环境变量参考 `.env.example`。先运行离线或 Mock 演示即可核验财务结果。真实模式需服务端凭证和显式运行。独立的真实连接和多轮工具脚本见 [模型服务配置](docs/模型服务配置.md)。

真实 DeepSeek 联调、报告修正和用量统计见 [真实联调验收](docs/真实联调验收.md)。重建版的测试结果和与历史版本的差异见 [重建记录](docs/重建记录.md)。

## 真实科创债案例研究

中创新航绿色科创债的事前数据、发行样本、财务资料和定价所需证据缺口见 [一级发行数据准备](docs/real_cases/calb-2026-mtn001/README.md)。

宁德时代七期绿色科创债品种二的候选筛查、历史发行、主体信用与数据补证见 [第二阶段研究](docs/real_cases/catl-2026-mtn007b/README.md)。
