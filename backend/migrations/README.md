应用启动时执行 `bootstrap.py`，为 SQLite 建立账号、台账、运行和复核表。重复启动使用同一数据卷。

盲评模块另建 6 张表：`blind_models`（参评模型）、`blind_batches`（未揭榜留出批，含批号脱敏指纹与实测）、`blind_events`（场次与榜单）、`blind_event_models` / `blind_event_batches`（场次关系，撤批记为 dropped）、`blind_consumed_batches`（揭榜占批，指纹唯一）、`blind_predictions`（逐缝盲预测）。
