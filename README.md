# X Content Studio

一个自托管的 X（Twitter）内容工作台：**采集素材 → 找选题 → 按自己的风格写 → 人工审核 → 定时发布 → 复盘数据**，整条链路跑在自己的机器上，不依赖任何 SaaS 后台。

面向的是"一个人运营一个技术账号"这种场景——你需要的不是又一个 AI 写作框，而是一条能每天稳定出稿、并且出稿口径不会跑偏的流水线。

![概览](docs/images/overview.png)

## 界面

<table>
  <tr>
    <td width="50%">
      <img src="docs/images/items.png" alt="候选池"><br>
      <sub><b>候选池</b>：多源素材自动去重，带译文和话题归属，点一下就进生成</sub>
    </td>
    <td width="50%">
      <img src="docs/images/github.png" alt="GitHub 榜"><br>
      <sub><b>GitHub 实用性榜</b>：按可用性打分，不只看 star</sub>
    </td>
  </tr>
  <tr>
    <td>
      <img src="docs/images/hot.png" alt="热点榜"><br>
      <sub><b>热榜雷达</b>：动量、跨榜共现、只看跟我相关</sub>
    </td>
    <td>
      <img src="docs/images/drafts.png" alt="草稿审核"><br>
      <sub><b>草稿审核</b>：事实断言 + 风险标记，人工过一遍才进排期</sub>
    </td>
  </tr>
</table>

## 它解决什么问题

写一条能发的技术帖，真正花时间的不是打字，而是前面那堆活：今天写什么、素材哪来的、这条数据可不可信、上次那条为什么没人看。

所以这个项目把"写"以外的环节全部做成了模块：

| 环节 | 传统做法 | 这里的做法 |
| --- | --- | --- |
| 找选题 | 刷时间线靠灵感 | 多源采集 + 聚类，按热度/相关度排序 |
| 找素材 | 手动复制粘贴 | RSS / GitHub / 热榜 / X 链接，统一进内容库并去重 |
| 保证不瞎编 | 靠自觉 | 生成时拆出事实性断言，发布前必须逐条核对 |
| 保持风格 | 每次重新描述一遍 | 风格样本库 + 经验库，写之前自动注入 |
| 判断值不值得发 | 发完才知道 | 发布前给质量分和风险标记，发完回收互动数据 |

## 功能模块

| 模块 | 说明 |
| --- | --- |
| **内容采集** | RSS、GitHub、热榜、手动导入多通道；按 `canonical_url` + 内容指纹去重，不会重复入库 |
| **选题聚类** | 把采集到的条目按语义聚成选题，支持中英混排关键词匹配 |
| **三档固定栏目** | GitHub 实用工具 / AI 政策解读 / AI 资源分享，各自有独立的选材口径和写作结构，不混着写 |
| **风格样本** | 喂几篇你自己的高赞帖，生成时对齐句长、分段、开场方式 |
| **经验库** | 把"这条为什么扑了"沉淀成条目，下次写作前自动带上 |
| **帖子生成** | 支持单帖与串帖（thread），同时产出事实性断言、个人观点、建议切入角度、风险标记 |
| **草稿审核** | 生成结果先进 `pending_review`，必须人工过一遍才能排期，避免 AI 直接发出去 |
| **定时发布** | 按每日上限排队发布，走 X OAuth 2.0 官方接口，带 token 自动刷新 |
| **数据回收** | 发布后拉取曝光/点赞/转推，反哺选题权重 |
| **GitHub 榜** | 趋势榜 + 增长榜 + **实用性榜**（按名称/描述/README 信号打分，不只看 star） |
| **热榜雷达** | 6 个中文平台 + X 全球趋势；对每个条目做 `(时间, 排名, 热度)` 快照，算出爬升速度、持续性、跨榜共现，给出爆发/上升/平稳/回落四档判断 |
| **只看跟我相关** | 用关注词、已通过草稿、风格样本、经验条目拼出领域指纹，过滤热榜噪声 |
| **X 帖拆解** | 读原帖 → 抓评论区 → 拆出"他在问什么/已知事实/共识/分歧/坑/怎么做"，顺手生成一条可发帖，并自动存进草稿箱 |
| **拆解历史** | 每次拆解留档，可搜索、可重新打开、可补存草稿 |

## 技术栈

- **后端**：FastAPI + SQLAlchemy 2.0 + SQLite（零外部依赖，单文件数据库）
- **调度**：APScheduler，进程内跑，不需要 Redis / Celery
- **前端**：Vue 3 + Element Plus，构建产物直接放在 `app/static/admin/`，由后端内存托管，**不需要 npm**
- **模型**：任意 OpenAI 兼容接口（默认 DeepSeek）

选择这套组合的理由只有一个：`git clone` + `pip install` + 改 `.env` 就能跑，不用起容器、不用装数据库、不用配前端构建链。

## 快速开始

要求 Python 3.11+（开发环境用 3.13）。

```bash
git clone https://github.com/Frank-ren2019/x-content-studio.git
cd x-content-studio

python3 -m venv app/.venv
./app/.venv/bin/pip install -r app/requirements.txt

cp app/.env.example app/.env
# 打开 app/.env，至少改掉 SECRET_KEY 和 ADMIN_PASSWORD

./app/.venv/bin/python -m app.serve
```

打开 <http://localhost:8010/admin/>，用 `.env` 里的账号登录。

首次启动会自动建表，并写入一批默认内容源。数据库在 `app/data/app.db`，删掉它等于清空重来。

> 端口写在 `app/serve.py` 的 `PORT` 常量里，默认 8010。

## 配置

全部配置走 `app/.env`，也可以启动后在「设置」页里改（页面里改的值存在数据库，优先级高于 `.env`）。

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `SECRET_KEY` | ✅ | 会话签名 + Token 加密。**必须换成随机长字符串**，否则登录态可被伪造 |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | ✅ | 后台登录账号 |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | ✅ | OpenAI 兼容接口，生成与拆解都靠它 |
| `X_CLIENT_ID` / `X_CLIENT_SECRET` | 发布时需要 | X Developer Platform OAuth 2.0 应用 |
| `X_REDIRECT_URI` | 发布时需要 | 必须和 X 后台登记的回调地址完全一致 |
| `GITHUB_TOKEN` | 可选 | 不填也能跑，填了 GitHub 接口额度从 60/小时提到 5000/小时 |
| `SCHEDULER_ENABLED` | 可选 | 关掉后所有定时任务停止，适合只想手动操作时 |
| `MAX_POSTS_PER_DAY` | 可选 | 每日发布上限，默认 5 |

生成随机密钥：

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

评论抓取用的 Sorsa Key 不在 `.env` 里，在「设置 → 评论接口」填，加密后存数据库。

## 目录结构

```
app/
├── main.py              # 应用装配、生命周期、静态资源托管
├── serve.py             # 启动入口（双栈监听）
├── config.py            # 配置模型
├── models.py            # 数据表
├── routers/             # 各模块 HTTP 接口
├── services/            # 业务逻辑（采集/生成/发布/榜单/雷达…）
├── scripts/             # 需要真实浏览器时的一次性脚本
├── static/admin/        # 前端（已构建，无需 npm）
└── data/                # SQLite 数据库（不进仓库）
video/                   # 项目介绍视频的生成脚本
```

## 关于数据与隐私

这个仓库**不含任何数据**。`.gitignore` 已经挡住以下内容，请不要为了"方便"把它们提交上去：

- `app/.env` —— 明文密钥
- `app/data/app.db` —— 里面有你的 X 账号 ID、用户名、加密后的 access/refresh token、LLM Key、Sorsa Key，以及采集到的全部内容
- `app/.venv/`、`__pycache__/`

如果你 fork 之后要公开自己的部署，请先确认 `git status` 里没有这些文件。

## 设计取舍

**为什么评论抓取只留一条通道。** 早期版本还有一条"连本机浏览器 CDP、复制浏览器 Cookie"的兜底路径，它能用，但它要读用户浏览器里的登录态，既不可移植（绑定某台机器、某个浏览器），也有明确的合规风险。开源版本已经把这条通道移除，只保留 Sorsa 的只读 HTTP 接口。相关历史代码归档在本地 `.private/`，不在仓库内。

**为什么生成结果不能直接发。** 模型写的技术细节经常"看着对但不对"。所以生成阶段会把事实性断言单独抽出来，草稿必须经过人工审核状态流转才能进发布队列。这个限制是故意的，不建议改。

**关于 xguru。** 热榜雷达和拆解链路的**方法**参考了开源项目 [mileson/xguru](https://github.com/mileson/xguru)（AGPL-3.0）的思路，但代码是在 Python 里独立重写的，没有复制其源码。本项目选用 AGPL-3.0 是自主决定，不是因为被传染。

## License

[GNU AGPL-3.0](LICENSE)

简单说人话：

- ✅ 自己用、改、部署，随便
- ✅ 基于它做二次开发，也随便
- ⚠️ 但只要你**把它（或改过的版本）放在服务器上给别人用**——比如做成一个 SaaS 产品——就必须把完整源码提供给使用者
- ❌ 所以「拿去改改，闭源当成自己的商业 SaaS 卖」这条路是走不通的

如果你需要闭源商用授权，可以联系作者单独谈。

> 这不是法律意见。真要商用，请让法务看一遍 AGPL-3.0 原文。

## 已知限制

- 只支持单用户，没有多租户和权限体系
- SQLite 单文件，适合个人使用，不适合高并发
- 热榜依赖第三方聚合接口，对方改结构就会失效，需要跟着改解析
- 定时任务跑在 Web 进程里，多 worker 部署会重复执行，请保持单进程
