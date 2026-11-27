"""峰高模型盲评：锁卷、并发揭榜占批与逐批等权 MAE 排榜的纯领域规则。

一场盲评（BlindEvent）在锁卷前收集若干未揭榜的留出批与各模型逐缝预测；
锁卷后到揭榜前，实测峰高与误差对所有接口隐藏。两场盲评可共用同一留出批，
揭榜时由数据库事务串行化，先提交的一场占下全部在榜批，另一场撤掉重叠批。
"""

import hashlib
import json
import math
from collections import defaultdict
from statistics import mean

from .records import MAX_WRINKLE_MM

COLLECTING = "collecting"
LOCKED = "locked"
SUPPLEMENTING = "supplementing"
UNVEILED = "unveiled"

# event_batch.state
ON_PANEL = "on_panel"
DROPPED = "dropped"

MIN_LIMIT = 1
MAX_LIMIT = 20
DEFAULT_MIN_BATCHES = 3


class BlindBatchError(ValueError):
    """留出批内容不满足盲评登记口径。"""


def _blind_text(raw, label, line):
    if not isinstance(raw, str) or not raw.strip():
        raise BlindBatchError(f"第 {line} 条的「{label}」必须填写文本。")
    value = raw.strip()
    if len(value) > 64 or any(not char.isprintable() for char in value):
        raise BlindBatchError(f"第 {line} 条的「{label}」应为 1～64 个可显示字符。")
    return value


def _actual(raw, line):
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise BlindBatchError(f"第 {line} 条必须填写数值型皱褶峰高。")
    try:
        value = float(raw)
    except (ValueError, OverflowError) as exc:
        raise BlindBatchError(f"第 {line} 条必须填写数值型皱褶峰高。") from exc
    if not math.isfinite(value) or not 0 <= value <= MAX_WRINKLE_MM:
        raise BlindBatchError(f"第 {line} 条的皱褶峰高必须是 0～{MAX_WRINKLE_MM:g} mm 的有限值。")
    return value


def validate_blind_batch(lot_id, seams):
    """校验一整个留出批：批号文本、缝位编号唯一、每条带 0～30 mm 实测。"""
    lot = _blind_text(lot_id, "裁缝批次", 0)
    if not isinstance(seams, list) or not seams:
        raise BlindBatchError(f"批次「{lot}」至少需要一条缝位记录。")
    normalized = []
    seen = set()
    for line, seam in enumerate(seams, start=1):
        required = {"id", "seam_type", "edge_finish", "wrinkle_mm"}
        if not isinstance(seam, dict) or set(seam) != required:
            raise BlindBatchError(
                f"第 {line} 条字段应恰好为 id、seam_type、edge_finish、wrinkle_mm。")
        identifier = _blind_text(seam["id"], "缝位编号", line)
        if identifier in seen:
            raise BlindBatchError(f"批次「{lot}」内缝位编号「{identifier}」重复。")
        seen.add(identifier)
        normalized.append({
            "id": identifier,
            "seam_type": _blind_text(seam["seam_type"], "缝型", line),
            "edge_finish": _blind_text(seam["edge_finish"], "布边处理", line),
            "wrinkle_mm": _actual(seam["wrinkle_mm"], line),
        })
    return lot, normalized


def batch_fingerprint(seams):
    """批号脱敏指纹：只看缝位内容，换批号重传同一批得到同一指纹。

    忽略缝位编号与顺序，按缝型、布边、实测三元组计数后哈希，
    因此"已用批只改批号重传"会被识别为同一批，不能再次占用。
    """
    canonical = json.dumps(
        sorted((s["seam_type"], s["edge_finish"], float(s["wrinkle_mm"])) for s in seams),
        ensure_ascii=False, separators=(",", ":"), sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def seam_index(batches):
    """event_batches -> {batch_id: {seam_id: seam_payload}}。"""
    return {batch["batch_id"]: {seam["id"]: seam for seam in batch["seams"]} for batch in batches}


def check_prediction_rows(batches, rows):
    """预测明细只能引用本场所含批次的真实缝位，且数值在量程内。"""
    index = seam_index(batches)
    if not isinstance(rows, list) or not rows:
        raise BlindBatchError("预测至少包含一条缝位。")
    seen = set()
    cleaned = []
    for line, row in enumerate(rows, start=1):
        if not isinstance(row, dict) or set(row) != {"batch_id", "seam_id", "pred_mm"}:
            raise BlindBatchError(
                f"第 {line} 条预测字段应恰好为 batch_id、seam_id、pred_mm。")
        batch_id = row["batch_id"]
        seam_id = row["seam_id"]
        if not isinstance(batch_id, int) or not isinstance(seam_id, str):
            raise BlindBatchError(f"第 {line} 条预测的批次或缝位编号格式不正确。")
        if batch_id not in index:
            raise BlindBatchError(f"第 {line} 条预测引用的批次不在本场盲评中。")
        if seam_id not in index[batch_id]:
            raise BlindBatchError(
                f"第 {line} 条预测的缝位「{seam_id}」不属于批次 {batch_id}。")
        key = (batch_id, seam_id)
        if key in seen:
            raise BlindBatchError(f"批次 {batch_id} 的缝位「{seam_id}」预测重复。")
        seen.add(key)
        if isinstance(row["pred_mm"], bool) or not isinstance(row["pred_mm"], (int, float)):
            raise BlindBatchError(f"第 {line} 条预测必须是数值。")
        pred = float(row["pred_mm"])
        if not math.isfinite(pred) or not 0 <= pred <= MAX_WRINKLE_MM:
            raise BlindBatchError(f"第 {line} 条预测必须是 0～{MAX_WRINKLE_MM:g} mm 的有限值。")
        cleaned.append({"batch_id": batch_id, "seam_id": seam_id, "pred_mm": pred})
    return cleaned


def is_complete(model_ids, batches, prediction_pairs):
    """交卷条件：每个模型都对本场全部批次的全部缝位提交预测。"""
    if not model_ids or not batches:
        return False
    expected = {(model_id, b["batch_id"], seam["id"])
                for model_id in model_ids for b in batches for seam in b["seams"]}
    return expected.issubset(set(prediction_pairs))


def panel_decision(active_fingerprints, consumed_fingerprints):
    """并发揭榜的占批决策（在占批事务内调用）。

    返回 (本场所用指纹集合, 是否达标)。先揭榜的一场占下全部在榜批；
    重叠批已被另一场占用时本场撤掉它们，只保留其余批的原预测。
    """
    consumed = set(consumed_fingerprints)
    kept = [fingerprint for fingerprint in active_fingerprints if fingerprint not in consumed]
    return set(kept), bool(kept)


def compute_leaderboard(model_ids, active_batches, predictions):
    """按各批等权的平均绝对误差排榜。

    active_batches: [{batch_id, seams:[{id, wrinkle_mm, ...}]}]
    predictions: {model_id: {(batch_id, seam_id): pred_mm}}
    每个在榜批先算批内 MAE，再对批次等权平均；批内按缝位等权。
    """
    actuals = {
        batch["batch_id"]: {seam["id"]: float(seam["wrinkle_mm"]) for seam in batch["seams"]}
        for batch in active_batches
    }
    board = []
    for model_id in sorted(model_ids):
        per_batch = []
        for batch_id, seams in sorted(actuals.items()):
            preds = predictions.get(model_id, {})
            errors = [abs(actual - preds[(batch_id, seam_id)]) for seam_id, actual in seams.items()]
            per_batch.append({"batch_id": batch_id, "mae_mm": mean(errors), "samples": len(errors)})
        board.append({
            "model_id": model_id,
            "macro_mae_mm": mean(item["mae_mm"] for item in per_batch),
            "batch_count": len(per_batch),
            "per_batch": per_batch,
        })
    board.sort(key=lambda item: (item["macro_mae_mm"], item["model_id"]))
    for rank, item in enumerate(board, start=1):
        item["rank"] = rank
        item["macro_mae_mm"] = round(item["macro_mae_mm"], 4)
        for batch_item in item["per_batch"]:
            batch_item["mae_mm"] = round(batch_item["mae_mm"], 4)
    return board


def missing_predictions(model_ids, batches, prediction_pairs):
    """列出每个模型还缺哪些 (批次, 缝位)，供锁卷前的补卷提示。"""
    existing = set(prediction_pairs)
    missing = defaultdict(list)
    for model_id in model_ids:
        for batch in batches:
            for seam in batch["seams"]:
                if (model_id, batch["batch_id"], seam["id"]) not in existing:
                    missing[model_id].append({
                        "batch_id": batch["batch_id"], "seam_id": seam["id"]})
    return dict(missing)
