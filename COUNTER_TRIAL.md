# 双柜试交办理

主台沿用 README 的启动方式、JSON 约定和旧业务入口。东、西柜各用一个独立的 SQLite 文件，分别以 `python3 -B -m edition.service --database east.sqlite3 --port 0 --counter east` 和 `python3 -B -m edition.service --database west.sqlite3 --port 0 --counter west` 启动。`--port 0` 时各端沿用原启动地址提示 `Workroom listening at http://127.0.0.1:<port>`。柜台装妥后，实交和封未交在主台停机期间照办。

采用口径在主台启动时公布并固定：`edition.service` 的 `--policy` 可取 `first_confirmed`（默认）或 `east_after_both`，也可用环境变量 `COUNTER_POLICY` 指定（CLI 参数优先）。`/counter-status` 与组状态中的 `policy` 回显该口径；每组开组时把当时的固定口径记入组记录，重开服务或重放核回均不改变。`python3 -B counter_day.py trial --policy east_after_both`（或 `COUNTER_POLICY=east_after_both python3 -B counter_day.py trial`）可复演等齐口径；不带参数时按默认 `first_confirmed` 复演，演练脚本按回显的 `policy` 自适应两种口径。

## 值班员的请求

各入口使用 POST JSON。`east` 和 `west` 在开组请求中是实听任次标识。任次须来自本稿、有效且实际覆盖所报讲词。每稿最多办成一组。占用已正式采用的任次或使其他已准入讲词无法共同取得独立依据时，开组返回 409，原准入和签发资格不变。

| 所在端与路径 | 请求字段 | 返回 |
| --- | --- | --- |
| 主台 `/counter-pair` | `revision`, `line_id`, `pair_no`, `east`, `west` | `pair_no` 和 `permits`。`permits.east` 与 `permits.west` 是各柜可原样带走的 JSON 凭据对象。 |
| 柜台 `/counter-load` | `permit` | `pair_no`, `counter`，表示该柜已装妥。重复递送原凭据可查回同一装妥结果。 |
| 柜台 `/counter-handoff` | `pair_no`, `counter`, `request_no`, `outcome` | 本柜原执。`outcome` 为 `delivered`（实交）或 `not_delivered`（封作未交）。 |
| 主台 `/counter-reconcile` | `pair_no`, `receipt` | 本次核回时的组状态。`receipt` 是从相应柜台领出的完整原执。 |
| 主台 `/counter-status` | `pair_no` | 当前组状态。 |

柜台原执可查 `pair_no`, `counter`, `request_no`, `revision`, `line_id`, `occurrence`, `outcome`。每柜每组只会有一个终局。成功同号同参重开可复领。已经封未交的柜重投原凭据可复领装妥结果，换号请求实交仍返回 409。错柜、串组、同号改参和资格冲突返回 409，未知引用返回 404，格式错误返回 400。

组状态含 `pair_no`, `revision`, `line_id`, `policy`, `receipts`, `pending`, `formal`。`policy` 是全服务固定的 `first_confirmed`（首份核实交即定）或 `east_after_both`（两柜终局齐备再定，双交东柜优先）。`receipts` 以柜名分列已核原执，`pending` 列尚无已核终局的柜名。`formal` 在已有正式采用时返回原 `/receipt` 形状的首执，可用其中的 `request_no` 沿原入口查领。尚未正式采用或两柜最终均未交时，`formal` 为 `null`。

核回已收件而尚待确定是否采用时返回 202。已有正式采用时，后到的真实原执照常核存。原执重投复领该件首次核回的状态码和响应，当前进展由 `/counter-status` 查询。两柜终局均为未交时，核回完成且原 `/issue` 可为该讲词首签。等齐口径下，若东柜实交已核实，西柜任次可立即用于普通签发，即使正式首执仍须等西柜终局。

## 现场演练

`python3 -B counter_day.py baseline` 用原入口冻结样稿、登记实听、批准 A 和 B、签发及按稿序封册，重开后再领原册。`python3 -B counter_day.py trial` 走双柜办理。演练使用独立的主台、东柜和西柜进程及库文件。运行清单的 `start` 入口提供原主台 HTTP 服务，`GET /health` 用于确认服务已启动。

样稿中 A、B 必发，C、D 可选。实听 p 覆盖 A、C，q 覆盖 A、B、D，r 只覆盖 B。批准 A、B 后给 A 开东 p、西 q 的试交。A 的普通首签回 409，B 凭 r 签发。停主台后两柜均实交。西柜重开并凭原号复领，主台先核西件。首核口径当即签给 A 出处 q，之后 C 可凭 p 签发，东件迟到仍须留原执。等齐口径第一件返 202，C 此时不能凭 p 获准，随后核齐东件才签给 A 出处 p。两种口径的成册中 A 都只列一次，两张实交原执均按组可查。

沿用同一组输入可复演三种情况。

- 实听 r 缺席时，尝试开同样的试交应返回 409。A、B 仍可按原办法成对签出，分别用 p 和 q。夹具的 `seed(base, spare=False)` 生成这组样稿。
- 东柜实交先核回而西柜未核时，D 可申请准入并凭 q 首签。之后西柜仍可凭已经装妥的原件实际试交，核回西件不改变 A 的正式出处 p。
- 两柜均封未交。西柜重开后重新递送原凭据，再换办理号请求实交，返回 409。主台核齐两份未交原执后，A 回到原签发流程，册内按普通首执认定出处。
