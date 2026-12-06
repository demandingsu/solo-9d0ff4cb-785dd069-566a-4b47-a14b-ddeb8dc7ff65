# 谱务勘误台（Score Errata Desk）

为乐团谱务设计的移调分谱勘误 Web 应用：Flask + SQLite，Docker Compose 一键启动。

## 业务模型

* **总谱（实音）**：一个声部的总谱，每个音有固定 `音符编号`，保存 `实音`（MIDI 半音整数 0–127，60 = 中央 C）。可随时录入和修改，每次修改写入审计表 `score_edits`。
* **发分谱（版号快照）**：发谱时填写「记谱音比实音高/低几个半音」，即移调半音差
  `shift = 记谱音 − 实音`（降B单簧管 +2、F 圆号 −5 等，可正可负）。
  发谱对**此刻整份总谱**做快照，记谱音 = 实音 + shift。旧版永远按号查看原样，不随后续改音变化。
* **批量勘误**：每行 `版号, 音符编号, 改后的记谱音`。系统按**该版分谱自己的半音差**折回：
  `折回实音 = 改后记谱音 − shift`。

### 合并与冲突规则（同一事务内处理）

1. 同一音符的多条勘误，折回实音**全部一致**；
2. 且这些分谱发出之后、本批开始处理之前，总谱**没有动过该音**（查审计表）；

两个条件同时满足才**合并写回一次**（多条勘误只产生一次实音更新）。否则该音所有条目列为
**冲突并保留现值**，原因写入批次详情；同批其他音符不受影响、照常处理。无效版号、快照中
不存在的音符、折回值越界（超出 0–127）也各自记为冲突。

## 目录结构

```
app/
  __init__.py      Flask 工厂、页面路由与 JSON API
  db.py            SQLite 连接、建库与旧库迁移
  schema.sql       表结构（notes / issues / part_snapshots / errata /
                   errata_batches / score_edits）
  services.py      核心规则：录入、发谱快照、折回、冲突判定、合并写回、
                   批次摘要键集分页与旧库回填
  templates/       三个中文页面
tests/             25 个 pytest 用例（业务规则 + HTTP + 多线程并发 + 分页/迁移）
scripts/demo.py    对运行中的服务走完整演示流程
scripts/seed.py    播种演示数据
wsgi.py            gunicorn 入口
Dockerfile / docker-compose.yml / entrypoint.sh
```

## 勘误批次列表：分页与读量设计

旧实现每次打开首页、甚至点进单个批次，都要对整张 `errata` 明细表做
`GROUP BY batch_id` 全库聚合；勘误越多越慢。现改为：

* **批次摘要表 `errata_batches`**：一批一行，自增 `seq` 定入库顺序，
  `item_count / merged_count / conflict_count` 在批次提交时随事务直接落表。
* **首页键集分页（keyset pagination）**：按 `seq` 从新到旧，每页最多 20 批，
  查询固定为 `WHERE seq < ? ORDER BY seq DESC LIMIT 21`（多取 1 行判断是否有下一页），
  走主键，读量与全库批次总量无关。
* **翻页途中提交新批次不串页**：新批次 `seq` 大于当前游标，只会出现在不带游标的
  最新一页；继续往更早翻页时旧页面内容不变，每批在整个遍历中只出现一次。
  重新打开首页即可看到新批次。
* **旧 SQLite 库打开即用**：启动建表全部 `IF NOT EXISTS`；迁移只把历史批次按入库
  顺序补登摘要头，计数字段留 `NULL`，**迁移本身不重算全库条数**。
  列表定位到本页后，仅对本页上计数为 `NULL` 的旧批次，按 `batch_id IN (...)`
  经 `idx_errata_batch` 覆盖索引扫这几批的明细并回填（回填落库，只发生一次）；
  后页批次的明细完全不扫。
* **新批次零明细读取**：计数已在摘要表，列表 SQL 只引用 `errata_batches`。
* **提交原子性**：摘要行与明细行在勘误事务的同一 `BEGIN IMMEDIATE` 内写入，
  成功则一起可查，任一步失败整体回滚，不留半个批次。
* **详情页隔离**：`/errata/<batch_id>` 只按该批 `batch_id` 查明细与摘要，
  不再聚合全库。

## 用 Docker Compose 启动

```bash
docker compose up --build
# 打开 http://localhost:8000
```

SQLite 库保存在命名卷 `score-data`（容器内 `/data/score.db`），重建容器数据不丢。

## 本地（无 Docker）运行与自测

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
export SCORE_DB=./data/demo.db
python wsgi.py                      # 起服务
python scripts/seed.py              # 另一终端：播种
python scripts/demo.py              # 端到端演示（走 HTTP API）
python -m pytest tests/ -q          # 自测
```

网页上的手工演示路径：

1. 「① 总谱实音」批量框填 `1, 60` / `2, 62` / `3, 64` / `4, 65`，批量保存；
2. 「② 发分谱」分别发 `降B单簧管 高 2` 与 `F圆号 低 5`；
3. 「③ 批量勘误」填 `1, 2, 72` 和 `2, 2, 65`（音2 目标实音 70，两调折回一致，合并）；
4. 再提交一条针对已手工改动音符的勘误，观察「冲突·保留现值」。

## JSON API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/notes` | 总谱全部实音 |
| POST | `/api/notes` | 录入/修改（单对象或数组） |
| POST | `/api/issues` | 发谱 `{label, shift}`，返回新版号 |
| GET | `/api/parts/<version>` | 旧版分谱快照 |
| POST | `/api/errata` | 批量勘误，返回每音合并/冲突明细 |
| GET | `/api/errata/<batch_id>` | 批次留痕 |

## 并发与一致性

* SQLite 开 WAL；勘误批次以 `BEGIN IMMEDIATE` 取写锁，gunicorn 多 worker/多线程下写事务
  天然串行，应用层无需额外锁。
* 「发谱后是否动过」的判定上界取本批拿到写锁的时刻，锁内不可能再出现其他写入，避免
  「先合并后被并发改音覆盖」。
* 时间戳为带毫秒的 UTC ISO8601（定长字符串可直接比较），规避 SQLite `datetime('now')`
  秒级精度在快速连续操作下的误判。

## 实测结果（本仓库交付前）

* `pytest tests/ -q`：**25 passed**（原 17 个业务/HTTP/并发用例零改动全过，
  新增 8 个分页/迁移/原子性用例）；并发用例额外连跑 10 轮全部通过。
  新增覆盖：20 批/页键集分页与新到旧顺序、翻页途中提交新批次不串页且全程无重复、
  纯旧库（仅有 errata 明细）打开迁移、回填只扫本页旧批次明细、
  新批次列表 SQL 不碰明细表（SQLite trace 回调验证）、提交失败摘要与明细一起回滚、
  8 线程并发 40 批后 seq 连续且分页无重复无缺失、HTTP 分页链接与详情页隔离。
* **查询计划（`EXPLAIN QUERY PLAN`，100 批 / 5000 行明细实测）**：
  分页为 `SEARCH errata_batches USING INTEGER PRIMARY KEY (rowid<?)`；
  回填与详情均为 `SEARCH errata USING (COVERING) INDEX idx_errata_batch (batch_id=?)`，
  无全表扫描、无全库聚合。
* **旧库读量实测（45 个历史批次 / 360 行明细）**：首页 20 批回填后，
  后 25 批摘要计数仍为 `NULL`（明细零扫描）；翻到第二页只回填该页 20 批，
  第三页 5 批；已回填页面再次打开零明细 SQL。
* **gunicorn 等价启动**：用与 `entrypoint.sh` 完全相同的
  `gunicorn --workers 2 --threads 2 wsgi:app` 对纯旧库启动，
  首页 200、分页 200（20+3 批）、详情 200 且摘要计数正确；
  运行中经 HTTP 提交新批次后，旧游标页不含新批、重开首页可见，日志无 ERROR。
* `scripts/demo.py` 覆盖的原有端到端业务规则不受影响（同一套测试夹具持续验证）。

## 余项 / 已知边界

* 交付环境无 Docker 守护进程（也无 root），**未能在沙箱内实际 `docker compose up`**；
  Dockerfile/compose/entrypoint 未改动，已在本地用同一 gunicorn 命令等价验证
  （含旧库自动迁移、网页分页、HTTP 提交），请在有 Docker 的机器上执行一次确认。
  容器首次启动时 `entrypoint.sh` 调 `init_db()` 自动完成建表与旧库迁移，
  命名卷 `score-data` 中的既有 SQLite 库无需手工处理。
* 回填采用「首次翻到该页时按本页批次聚合并落库」的惰性策略，每个旧批次至多回填一次；
  回填是单独的短写事务（与勘误写事务互斥但极短）。
* 分页只提供「往更早批次翻」与「回最新一页」，未做跳页输入；批次量极大时可再加页内搜索。
* 音高用 MIDI 半音整数表示，未做音名/等音拼写（如 C#/Db）展示。
* 没有用户登录与权限控制，定位为团内谱务工具；暴露公网前需加认证和反向代理。
* 单文件 SQLite 适合单声部/中小规模；多声部、超大总谱或多实例部署需再评估。
