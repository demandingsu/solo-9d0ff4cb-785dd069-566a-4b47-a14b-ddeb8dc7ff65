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
  db.py            SQLite 连接、建库
  schema.sql       表结构（notes / issues / part_snapshots / errata / score_edits）
  services.py      核心规则：录入、发谱快照、折回、冲突判定、合并写回
  templates/       三个中文页面
tests/             17 个 pytest 用例（业务规则 + HTTP + 多线程并发）
scripts/demo.py    对运行中的服务走完整演示流程
scripts/seed.py    播种演示数据
wsgi.py            gunicorn 入口
Dockerfile / docker-compose.yml / entrypoint.sh
```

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

* `pytest tests/ -q`：**17 passed**；并发用例额外连跑 10 轮全部通过。
  覆盖：快照不变性、跨调合并、折回不一致冲突、发谱后改音冲突且同批他音照常、
  无效版号/缺音/越界、负移调往返、多线程 50 次自增无丢更新、并发勘误串行化、
  同目标并发批次只写回一次。
* `scripts/demo.py` 对真实运行的 HTTP 服务端到端跑通，最终总谱
  音1=60（冲突保留）、音2=70（跨调合并）、音3=80（冲突保留）、音4=66（合并），
  旧版 `/parts/1`、`/parts/2` 仍为发谱原样。
* 容器入口使用的 gunicorn 命令在本地等价启动验证通过（HTTP 200、写库正常）。

## 余项 / 已知边界

* 交付环境无 Docker 守护进程且无 root，**未能在沙箱内实际 `docker compose up`**；
  Dockerfile/compose 已按标准 python:3.11-slim 编写并在本地用同一 gunicorn 命令等价验证，
  请在有 Docker 的机器上执行一次确认。
* 音高用 MIDI 半音整数表示，未做音名/等音拼写（如 C#/Db）展示。
* 没有用户登录与权限控制，定位为团内谱务工具；暴露公网前需加认证和反向代理。
* 单文件 SQLite 适合单声部/中小规模；多声部、超大总谱或多实例部署需再评估。
