# 社区电台单室排练服务

晚间口播班用这项服务登记本室逐拍原声，分别办理节目出声和主持耳返，并保存场记次日要查的节目班册。话筒和伴奏记录器的输入使用整数样值，适用于本地排练核对。

## 运行

依赖 Python 3.11 标准库。在项目根目录执行以下命令。回归入口 `check_project.py` 由项目运行环境提供。

```sh
python3 -B check_project.py
python3 -B -m unittest -v tests.test_close.TestClose.test_reopen_book
```

第二条命令使用临时 SQLite 数据库和自动分配的环回端口，实际办理出拍、补件、签存与复领。输出中的 `POINTWISE_SCENARIO` 包含独立手算预期和通过 API 取得的结果。

手动开班与启动服务。

```sh
python3 -B -m studio.sources.service --db studio.sqlite3 init
python3 -B -m studio.sources.service --db studio.sqlite3 serve --port 8000
```

服务监听 `127.0.0.1`。初始化建立样例房间 `room-a`、主持话筒 `a-mic` 和伴奏 `a-bed`，重复执行只补缺项。音务可用以下本地命令登记或维护器材。在同一房间重新登记同一输入号会更新其类型和启停，已归另一房间的输入号会被拒绝。

```sh
python3 -B -m studio.sources.service --db studio.sqlite3 register room-a a-spare backing --disabled
python3 -B -m studio.sources.service --db studio.sqlite3 availability room-a a-spare enabled
```

器材类型为 `mic` 或 `backing`。房间号、输入号与原声号可使用字母、数字、下划线，后续字符也可使用点和连字符，长度为 1 至 128 字符。非 ASCII 路径字符在请求中使用 UTF-8 百分号编码。发行号和班册号由服务分配，为正整数。

## HTTP 办理

POST 使用 UTF-8 JSON 对象。下表中的编号用于展示数据形状，实际请求沿用上一步返回的编号。

| 方法与路径 | 请求示例 | 成功响应 |
| --- | --- | --- |
| `GET /rooms/room-a/sources` | 无请求体 | `200`，含 `room` 及 `sources`，逐项给出 `input`、`kind`、`available` |
| `POST /editions` | `{"room":"room-a","host":"a-mic","program":{"a-mic":1,"a-bed":1},"monitor":{"a-mic":1,"a-bed":1}}` | `201`，含 `edition`、`room`、`host`、有效 `program`、有效 `monitor` 和 `admitted` |
| `POST /takes` | `{"edition":1,"take_id":"mic-1","input":"a-mic","beat":1,"sample":8}` | `200`，返回已确认的原件 |
| `POST /outputs` | `{"edition":1,"output":"program","beat":1}` | `200`，含 `receipt`、`edition`、`output`、`beat`、`value`、`take_ids` |
| `POST /books` | `{"edition":1,"end_beat":3}` | `200`，含 `book`、`edition`、`end_beat`、`coverage`、`receipts` |
| `GET /books/1` | 无请求体 | `200`，返回同一份班册 |

一天的办理顺序如下。

1. 音务开库并核对本室来源。导播可从房间清单看出器材是否可用。
2. 导播建立发行。主持输入和两张表的全部引用都要属于本室且可用，主持输入必须是话筒。冻结时从耳返表排除本席话筒，实收资格取主持输入与两张有效表的并集。以后修改器材或另行发行时，旧发行保留原资格和增益。Python 存取接口 `studio.plans.editions.find_edition` 可按发行号读取快照。
3. 台端先交第 2 拍伴奏 5，再交第 1 拍话筒 8。第 1 拍节目仍等本拍伴奏。待件响应为 `202`，带 `state: pending`、发行、输出、原拍及 `missing_inputs`，此时没有首执。
4. 第 1 拍补交伴奏 6 后重投节目。该拍节目值为 10，出处为 `bed-1` 和 `mic-1`。请求 `monitor` 得到独立的耳返首执，值为 6，出处仅为 `bed-1`。
5. 台端交齐第 3 拍话筒 -4、伴奏 1，节目值为 -3。第 2 拍已有伴奏，可以先办耳返，节目仍等话筒。
6. 场记请签到第 3 拍，服务回 `202` 和 `missing_beat: 2`。第 2 拍耳返首执不能替代节目首执。
7. 台端补第 2 拍话筒 0，节目出声为 5。场记重投收场，签出的节目拍为 1、2、3，值依次为 10、5、-3，逐拍附有实际原声号。
8. 重开同一数据库，场记按册号查询或重投原结束拍，取得相同的班册。范围外后续出声可以继续，已经签出的证据保持签存值。

拍号及结束拍使用正整数。样值和增益使用有符号整数，布尔值、小数和 `null` 均不计为整数。样值 0 表示原声已到。每个有效配线输入都需要实收，包括增益为 0 的输入。合值按 `sum(样值 × 增益)` 计算，仅将最终总和限制到 `[-10,10]`。空有效配线立即产生值 0、出处为空的首执。出处按输入号排序，班册按整数拍序排序。超出 SQLite 有符号整数范围的合法拍号、样值和增益在库中以十进制表示。

同原声号同参重投、同输出同拍重投、同发行同结束拍重投分别复领已提交的原件、首执和班册。待件或待补拍的办理可在补齐后重投。错误响应含 `error` 及 `message`。非法结构、整数或输出类型返回 `400`。未知房间、出拍或收场的未知发行、未知班册返回 `404`。发行资格冲突、串场交件、原声号改参、同一位置另号交件及已签班册改结束拍返回 `409`。并发办理经 SQLite 写事务核定一次并提交后应答。
