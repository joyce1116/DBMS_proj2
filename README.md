[数据库设计文档](./数据库设计⽂档.md) 中包含完整 ER 图和各表的字段说明，并解释了如何拆表、设置主外键与索引，以及如何保证评分统计和事务处理的正确性。

# 豆瓣系统开发

基于 Python、Flask 和 PostgreSQL 的电影评分与兴趣社区。游客可以搜索电影、按分类筛选、浏览榜单和公开片单。登录后可以标记观看状态、发表或修改评分与短评、管理片单、点赞、关注用户并查看动态。

仓库已提供 [10 部电影和 20 条来源短评](data/movies.json)。首次运行可直接导入，无需访问豆瓣。所有业务数据均保存在 PostgreSQL 中。

## 本地运行

以下步骤使用 Windows PowerShell，验证环境为 Python 3.13.9 和 PostgreSQL 14.24。请先安装 Python 和 PostgreSQL，启动 PostgreSQL 服务，然后在包含 `douban/` 和 [requirements.txt](requirements.txt) 的项目根目录打开 PowerShell。

### 1. 安装依赖

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

后续命令直接使用虚拟环境中的 Python，无需激活环境。

### 2. 创建 PostgreSQL 数据库

在 pgAdmin 中使用有建库权限的账号连接本地服务器，选择维护数据库 `postgres`，打开查询工具，单独执行以下语句。若已创建项目专用库，可跳过这一步。

```sql
CREATE DATABASE new_douban_test;
```

首次初始化需要一个空的数据库模式（schema）。新建专用库后，通常可以直接使用默认的 `public` 模式。运行项目的数据库账号需要有权在此模式中建表，运行自动测试还需要有权在项目库内创建模式（`CREATE SCHEMA`）。

### 3. 配置数据库连接

将 [配置模板](.env.example) 复制为根目录下的 `.env`。以下命令会保留已有配置。

```powershell
if (-not (Test-Path -LiteralPath .env)) {
    Copy-Item -LiteralPath .env.example -Destination .env
}
```

打开 `.env`，将 `PGPASSWORD` 的占位值替换为本机 PostgreSQL 账号的密码，并按实际情况调整其余参数。

```dotenv
PGHOST=127.0.0.1
PGPORT=5432
PGDATABASE=new_douban_test
PGUSER=postgres
PGPASSWORD=replace_with_your_password
```

`PGDATABASE` 应与第 2 步创建的库名一致，`PGUSER` 是数据库登录角色。系统中的同名环境变量优先于 `.env`。真实密码只保存在本地，`.env` 已由 Git 忽略。

### 4. 初始化表结构并导入样本

```powershell
.\.venv\Scripts\python.exe -m douban check --input data/movies.json
.\.venv\Scripts\python.exe -m douban init-db
.\.venv\Scripts\python.exe -m douban import-data --input data/movies.json
```

**首次建表直接运行 `init-db`，无需预先执行 [schema.sql](schema.sql)。** `init-db` 按顺序执行 [迁移脚本](migrations/) 并登记版本。`schema.sql` 用于单独查看或验证完整表结构，先在同一模式执行它会导致初始化因缺少迁移记录而停止。

首次导入成功后，终端应显示处理了 **10 部电影、20 条来源短评**。库中还应有 11 位导演、13 个分类、12 条电影导演关联和 30 条电影分类关联。再次初始化会跳过已应用的版本。重复导入按来源编号更新资料，保留本站账号和互动记录。

### 5. 启动服务

```powershell
.\.venv\Scripts\python.exe -m douban serve --port 5000
```

保持终端运行，打开 [电影首页](http://127.0.0.1:5000/)。用 `Ctrl+C` 停止服务。下次启动时，如果数据库结构和样本没有变化，只需启动 PostgreSQL 并执行本步命令。

| 验证入口 | 新库导入后的预期结果 |
| --- | --- |
| [数据库连接检查](http://127.0.0.1:5000/api/health) | 返回 `{"status":"ok"}` |
| [电影列表](http://127.0.0.1:5000/api/movies) | `total` 为 10 |
| [按科幻分类筛选](http://127.0.0.1:5000/?tag=科幻) | 显示《星际穿越》和《盗梦空间》 |
| [豆瓣来源榜](http://127.0.0.1:5000/rankings?basis=source) | 按豆瓣 10 分制均分排序，首位为《肖申克的救赎》 |
| [本站高分榜](http://127.0.0.1:5000/rankings) | 暂无本站评分。注册并为电影打星后，该片进入榜单 |

## 功能验证与测试

使用普通窗口和隐私窗口分别[注册](http://127.0.0.1:5000/register)两个账号，密码长度为 8～128 个字符。在没有本站评分的《千与千寻》详情页分别提交 5 星和 4 星短评，刷新后应显示 2 人评分、均分 4.5，4 星和 5 星各 1 人。可继续给对方的短评点赞，点击作者昵称关注对方，在[社区](http://127.0.0.1:5000/community)查看动态，或在[片单](http://127.0.0.1:5000/collections)中添加电影和推荐语。

另开 PowerShell 窗口，在项目根目录运行全量测试。测试会自行连接 PostgreSQL，无需先启动 Flask。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

全量测试共 100 项，其中社区测试 22 项。全部通过时，终端显示 `Ran 100 tests` 和 `OK`，无跳过项。数据库测试在独立模式内执行，结束时回滚。如果出现 `skipped`，请检查数据库连接配置。手工测试可在浏览器中打开本地的 [tests/manual.html](tests/manual.html)，按步骤核对输入、预期结果和数据库查询。

## 重新生成样本（可选）

本项目保留了 [公开电影详情页 HTML](data/html/)。在线请求遇到安全验证后，本批样本通过浏览器保存页面，再由 [解析程序](douban/scraper.py) 和 [清洗程序](douban/data.py) 批量处理。以下命令将复现结果写入临时目录，保留仓库中的原始 JSON。

```powershell
.\.venv\Scripts\python.exe -m douban parse-html --input data/html --output tmp/movies.json
.\.venv\Scripts\python.exe -m douban check --input tmp/movies.json
```

若要导入重新生成的文件，将第 4 步 `import-data` 命令的输入改为 `tmp/movies.json`。在线采集命令的参数可通过 `.\.venv\Scripts\python.exe -m douban fetch --help` 查看。遇到访问限制时程序会停止采集。

## 常见问题

| 现象 | 处理方式 |
| --- | --- |
| 连接失败或接口返回 503 | 确认 PostgreSQL 正在运行，核对主机、端口、库名和账号密码，再检查第 4 步是否成功 |
| 提示目标模式已有对象但缺少迁移记录 | 使用新的空项目库，更新 `PGDATABASE` 后从第 4 步开始。保留原库中的已有数据 |
| 端口 5000 被占用 | 将启动参数改为 `--port 5050`，访问 [http://127.0.0.1:5050/](http://127.0.0.1:5050/) |
| 重新导入后仍能看到本站评分 | 导入会保留用户数据。需要空白演示环境时，可为演示另建一个空库 |
