# PrivateFinanceExpert · 个人 AI 投资分析系统

个人 A 股投资者的 AI 投资分析系统：系统化做研究、记录与校准判断、管理持仓、控制风险、复盘自己。
**核心边界：永不自动下单，不替用户做投资决策，只产出研究与认知支持。**

> **远程仓库**: https://github.com/yunfan990107-Jeffery/JefferyFinanceExpert
> 克隆: `git clone https://github.com/yunfan990107-Jeffery/JefferyFinanceExpert.git`
> 新 agent 如何上手见 [`docs/AI_CONTEXT.md`](docs/AI_CONTEXT.md)（**新 AI 先读这个！**），老版见 [`docs/ONBOARDING.md`](docs/ONBOARDING.md)。

## 文档索引（开发 agent 必读，按此顺序）
| 文件 | 作用 |
|---|---|
| [`docs/AI_CONTEXT.md`](docs/AI_CONTEXT.md) | **新 AI 上下文速览**（当前状态+架构+已知问题+红线） |
| [`CHANGELOG.md`](CHANGELOG.md) | 面向 AI 的详细变更日志 |
| [`docs/DEVLOG.md`](docs/DEVLOG.md) | 人类可读开发日志 |
| [`docs/ACCEPTANCE.md`](docs/ACCEPTANCE.md) | 验收清单 + 自验收方式 |
| [`docs/archive/tasks/`](docs/archive/tasks/) | 已完成的 P0/P1/P2 任务卡（历史参考） |

> 飞书镜像（人类档案）：架构主文档「V0.2.1 人类易读版」、「需求文档集(PRD)」、「开发文档集」（含以上各手册镜像）。代码与文档以本仓库为准。

## 平台分工
- **飞书** = 云端数据库/系统记录源（判断、持仓、决策、研究、复盘）
- **Git** = 纯代码库（本仓库），不放数据
- **WebUI** = Vite 构建的 React 18 模块化 SPA + FastAPI 薄接口层
- **本地数据** = K 线等可再生数据放 `data/`（不入 Git），通过 `scripts/build_*.py` 生成

## 技术栈
Python 3.13+ · FastAPI · Pydantic 2 · React 18 · Vite 5 · Lightweight Charts · DeepSeek V4 Flash · pandas · SQLite

## 快速开始
```bash
python -m venv .venv && source .venv/Scripts/activate   # Windows Git Bash
pip install -r requirements.txt
pip install -r requirements-dev.txt
cp .env.example .env        # 密钥只写本机 .env，默认模型 deepseek-v4-flash

# 构建本地数据库（首次）
python scripts/build_kline_db.py --years 2 --workers 4
python scripts/build_concept_db.py --years 2

# 启动后端 + 前端
python -m uvicorn api.main:app --port 8000 &
cd web && npm install --include=dev && npm run dev -- --port 3000
```

## 目录
```
web/        Vite + React 模块化前端（个股页为 K 线 / AI 研报分屏）
core/       数据快照、Z 哥指标、四路分析、综合决策、任务和报告生命周期
agents/     AI 角色提示词（quality_review.md）
templates/  研究/风险/决策模板
docs/       开发约定 + 任务卡(tasks/)
tests/      单元测试
data/       本地 K 线、概念板块、持仓和研报数据库（gitignore）
scripts/    建库与日更脚本
```

## 开发环境（本机）

| 项 | 值 |
|---|---|
| OS | Windows 11 x64 |
| Shell | Git Bash (MSYS2) |
| Python | 3.13.13 (Miniconda3 `C:\Users\Jeffery\miniconda3\`) |
| 虚拟环境 | `.venv`（项目根目录） |
| Node / npx | 可用 |
| 通达信服务器 | `218.75.126.9:7709`（pytdx 默认） |

### Git 远程

```
https://github.com/yunfan990107-Jeffery/JefferyFinanceExpert.git
```

> 如果 HTTPS 连不上（部分网络 443 端口被墙），切到 SSH：
> ```
> git remote set-url origin git@github.com:yunfan990107-Jeffery/JefferyFinanceExpert.git
> ```
> SSH 密钥：`~/.ssh/id_ed25519`（已添加至 GitHub）。

---

## 现状
个股分析已升级为严格的模块化决策引擎：统一不可变快照与质量门槛、Z 哥权威黄白线/砖型图、技术/基本面/行业宏观/新闻四路并行分析、短中长期动态权重、价格区间与触发条件、分批仓位、风险否决、有效期和事件失效。系统只生成研究建议，绝不自动下单。
