# 剧场天幕缝位交叉检查

小型传统机器学习后端。受支持度约束的交叉特征与组外诊断。提供台账校验与导入、参数校验与同步计算、结果复核和 CSV 导出。完整业务口径见 [BUSINESS.md](BUSINESS.md)。

## 本地运行

```sh
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19341/api/health
curl -fsS http://127.0.0.1:19341/api/spec
```

API 默认监听 `127.0.0.1:19341`。接口文档在 `/api/docs`，机器可读规范在 `/api/openapi.json`。数据保存在 SQLite 具名卷中，`docker compose down` 后仍可使用。服务首次启动会装载模拟业务数据。

| 本地演示账号 | 口令 | 权限 |
|---|---|---|
| `analyst@demo.local` | `Demo-2611!` | 导入数据、运行计算、核对结果 |
| `admin@demo.local` | `Demo-2611!` | 分析员权限及结果复核 |
| `viewer@demo.local` | `Demo-2611!` | 查阅来源、已批准的结果并导出 CSV |

## API 工作流

1. `POST /api/auth/login` 接收带 `email`、`password` 的 JSON。后续业务请求通过 `Authorization: Bearer <access_token>` 鉴权。
2. `GET /api/spec` 查看 CSV 列、参数和结果口径。`GET /api/datasets` 查找演示台账，或用 `POST /api/datasets` 提交带 `name`、`csv` 的 JSON。
3. `POST /api/runs` 提交 `dataset_id`、`label` 和可选的 `settings`。响应包含运行 ID 及最终状态。`GET /api/runs/{id}` 返回业务指标、表格或失败原因。
4. 负责人调用 `POST /api/runs/{id}/review`，提交 `decision`（`approved` 或 `rejected`）和 `note`。批准后可通过 `GET /api/runs/{id}/export/{table_key}` 下载业务表。表名和字段从运行结果取得。

## 峰高模型盲评

`/api/blind` 提供装台组的峰高模型盲评。分析员登记参评模型（`/blind/models`）和未揭榜留出批（`/blind/batches`，接口始终不返回实测峰高），创建场次并挂批（`/blind/events`、`/blind/events/{id}/batches`），各模型提交逐缝预测（`/blind/events/{id}/predictions`）。交齐各缝预测后自动锁卷，锁卷后预测冻结。负责人 `POST /blind/events/{id}/unveil` 揭榜：并发揭榜由占批指纹唯一约束串行化，先揭榜的一场占下在榜批，另一场撤掉重叠批、保留其余批原预测；剩余批不足原门槛则转待补卷，添新批补卷后重新揭榜。榜单按各批等权平均绝对误差排榜，揭榜前不开放（`/blind/events/{id}/leaderboard`）。完整口径见 [BUSINESS.md](BUSINESS.md) 的“峰高模型盲评”。

测试（依赖见 `backend/requirements.txt`，在仓库根目录；隔离模式 `-I` 下若依赖装在独立目录，用 `BLIND_TEST_LIBS` 指向该目录）：

```sh
python3.11 -I test-artifacts/yangyang-canopy-cross/tests/blind_domain_checks.py -v
BLIND_TEST_LIBS=<依赖目录> python3.11 -I \
  test-artifacts/yangyang-canopy-cross/tests/blind_flow_checks.py -v
```

## 代码与配置

- `backend/src/domain` 实现数据规范、模拟样本和业务算法。
- `backend/src/services` 与 `backend/src/models` 实现台账、计算、用户权限和复核记录。
- `backend/src/routes`、`schemas` 和 `controllers` 提供 FastAPI 接口与输入输出约束。
- `backend/migrations` 和 `backend/scripts` 提供 SQLite 初始化和可重复执行的演示数据装载。

可在 `.env` 中配置 `BACKEND_PORT`、`SEED_DEMO` 和 `JWT_SECRET`。演示账号、默认签名密钥及模拟台账用于本地验证。启用演示数据也可执行 `docker compose exec -T backend python -m scripts.seed_demo`。
