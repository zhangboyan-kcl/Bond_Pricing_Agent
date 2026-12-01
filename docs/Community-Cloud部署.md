# Streamlit Community Cloud 部署与公开验收

这是独立的科创债金融科技研究作品。公开版以宁德时代真实研究为首页，提供三案例、六页、确定性复算及独立事后验证。默认以零付费请求运行。GitHub 仓库保存案例数据、报告、脱敏历史调用记录和发布说明。

## 账户部署

1. 登录 Streamlit Community Cloud。按页面提示连接 GitHub，使用对目标仓库有管理权限的账户。此步骤由账户持有人完成。[登录入口](https://share.streamlit.io/) · [官方 GitHub 授权说明](https://docs.streamlit.io/deploy/streamlit-community-cloud/get-started/connect-your-github-account)
2. 选择 **Create app → Yup, I have an app**，填写下表。App URL 可用平台生成的地址，也可填写可用子域名，例如 `bond-pricing-agent`。[官方部署说明](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy)
3. 在 **Advanced settings** 明确选择 Python **3.12**。首次演示保留 **Secrets** 空白，保存并点击 **Deploy**。根目录的 `requirements.txt` 安装依赖，`.streamlit/config.toml` 提供应用配置。研究文件按仓库根路径定位。[目录约定](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/file-organization)
4. 启动后进入 **App settings → Sharing**，确认 **This app is public and searchable**。复制平台提供的实际 HTTPS 地址，按下方清单用未登录窗口验收。[公开访问设置](https://docs.streamlit.io/deploy/streamlit-community-cloud/share-your-app)

| 配置 | 值 |
| --- | --- |
| Repository | `zhangboyan-kcl/Bond_Pricing_Agent` |
| Branch | `main` |
| Main file path | `app.py` |
| Python version | `3.12` |
| Streamlit 依赖 | `1.67.0`，已固定于 `requirements.txt` |
| 首次 Secrets | 留空，或使用 `[public_live]` 及 `enabled = false` |
| 展示配置 | 应用默认公开配置。 `BOND_APP_PROFILE=local` 用于本机开发 |

Community Cloud 按分支跟随 GitHub 更新。用于交付的发布版本以 GitHub 提交记录为准。网页地址由账户持有人创建应用后确定。

## 可选启用授权即时研究

公开展示和历史报告无需密钥。如果维护者确需开放自用的即时研究，在 **App settings → Secrets** 保存以下配置。生成一个 32 字节随机 URL 安全令牌，由维护者保管并仅交给付费操作员。配置项 `operator_token_sha256` 填该令牌 UTF-8 字节的 64 位小写 SHA-256 十六进制摘要。网页授权框填写令牌本身。DeepSeek API Key 只填入服务器端 Secrets 表中的 `api_key`。[官方 Secrets 管理](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/secrets-management)

```toml
[public_live]
enabled = true
api_key = ""
operator_token_sha256 = ""
```

在受控本机终端可生成令牌和摘要，终端输出只供配置时使用。

```bash
python -c 'import hashlib,secrets; t=secrets.token_urlsafe(32); print("Operator token:", t); print("SHA-256:", hashlib.sha256(t.encode("ascii")).hexdigest())'
```

- 实时研究进行服务端恒时比较，且要求本次明确同意发送公开事前证据。该入口使用固定的宁德时代任务、官方 DeepSeek 地址、`deepseek-v4-pro` 和思考强度 `high`。公开配置限制为内置资料。
- 每次授权启动预占 **8 次请求和 240,000 个 Token 的保守额度**。单次响应上限 5,600 Token，最多 8 轮，HTTP 超时 70 秒，重试关闭。
- 同一应用进程所有访客会话合计最多 **32 次预占请求及 960,000 个预占 Token**，同一时刻仅允许 **1 次**授权研究。启动即计额度，失败也保留预占，任务结束后释放并发位。
- 配额属于应用进程内的累计保守预算，重启或平台更换进程会重置。供应商账单以实际计费为准。跨重启的支出上限依赖独立持久配额或供应商账户控费。公开招聘展示可将 `enabled` 保持为 `false`，继续使用完整的历史与确定性功能。

## 公开访问验收清单

| 场景 | 应观察到的结果 |
| --- | --- |
| 未登录首次访问 | 默认选择 **26宁德时代MTN007B**，显示公开真实、条件性估值及正式定价待补证。侧栏有三个案例与六页。 |
| 历史 Agent 研究 | “历史真实运行”标明 2026-12-01，显示 V4 Pro、5/5 成功响应、13 次工具事件及脱敏清单。来源链接指向正式披露或仓库材料。 |
| 行业与信用 | 可查看窗口内发行、筛选权重、历史财务与同行比较。中创新航条款仍待核实，模拟案例标明模拟。 |
| 定价与敏感性 | 宁德时代中枢 **1.50752240%**，输入 −5 BP 后情景中枢 **1.45752240%**；中创新航显示暂停定价。 |
| 申购复核 | 宁德时代与中创新航显示人工复核，最低可接受收益率参考待补充。 |
| 独立事后验证 | 在模型验证页主动读取，才显示宁德时代 **1.55%** 实际发行利率和 **4.24776 BP** 误差。中创新航可看实际结果，保留缺少事前估值的状态。 |
| 付费访问边界 | 无 Secrets 时仅提供离线复算。配置授权服务时，无令牌、错误令牌或未确认的会话无法启动即时研究。授权、配额与并发逻辑可由本地测试复验。 |
| 交付检查 | 窄屏可阅读关键数字和访问侧栏。正文标识为个人研究作品。部署日志、页面及导出应保持 API Key 和操作员令牌隔离。 |

## 部署前实测

在独立 Python 3.12.14 虚拟环境，从根目录安装部署依赖。Streamlit 1.67.0 可启动，`pip check` 和本地环境已安装依赖漏洞扫描通过。保留原有 154 项用例，加上 11 项公开配置、授权、并发、累计预算、脱敏记录和公开界面测试，共 165 项通过。Chromium 核验三案例的 18 个页面组合，以及 390 像素窄屏。发布后从 GitHub 干净克隆复跑测试，核对了研究所需的文件均随仓库交付。冻结快照及定价代码与原提交一致，Decimal 复算逐字节对齐。此次验收沿用历史付费研究记录，并以本地及拦截执行验证付费入口。

用 Python 3.12 在仓库根运行本地部署预检。

```bash
python -m pip install -r requirements.txt
python -m pip check
python -m unittest discover -v
python -m streamlit run app.py --server.address 127.0.0.1
```

[冻结金融研究](real_cases/catl-2026-mtn007b/补证与定价回溯.md) · [历史真实研究验收](real_cases/catl-2026-mtn007b/Agent事前研究报告.md) · [脱敏工具记录](real_cases/catl-2026-mtn007b/historical_live_trace.json)
