"""峰高模型盲评的业务流转：登记留出批、交卷锁卷、并发揭榜与补卷。"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.domain.blind import (
    COLLECTING,
    DROPPED,
    LOCKED,
    MAX_LIMIT,
    MIN_LIMIT,
    ON_PANEL,
    SUPPLEMENTING,
    UNVEILED,
    batch_fingerprint,
    check_prediction_rows,
    compute_leaderboard,
    is_complete,
    missing_predictions,
    panel_decision,
    validate_blind_batch,
)
from src.models.blind import (
    BlindBatch,
    BlindEvent,
    BlindModel,
    BlindPrediction,
    ConsumedBatch,
    EventBatch,
    EventModel,
)
from src.utils.time import utc_stamp


# ---------------------------------------------------------------- 视图装配

def model_info(model):
    return {'id': model.id, 'name': model.name, 'note': model.note,
            'created_at': model.created_at}


def batch_view(batch):
    """盲评接口永不返回实测峰高，只给批号与缝位骨架（含缝型、布边，不含实测）。"""
    return {
        'id': batch.id, 'lot_id': batch.lot_id,
        'seams': [{'id': seam['id'], 'seam_type': seam['seam_type'],
                   'edge_finish': seam['edge_finish']} for seam in batch.seams],
        'created_at': batch.created_at,
    }


def _event_batches(session, event_id, state=None):
    statement = select(EventBatch, BlindBatch).join(
        BlindBatch, EventBatch.batch_id == BlindBatch.id
    ).where(EventBatch.event_id == event_id)
    if state is not None:
        statement = statement.where(EventBatch.state == state)
    return session.execute(statement.order_by(BlindBatch.id)).all()


def _model_ids(session, event_id):
    return list(session.scalars(
        select(EventModel.model_id).where(EventModel.event_id == event_id)
        .order_by(EventModel.model_id)))


def _prediction_pairs(session, event_id):
    return session.execute(
        select(BlindPrediction.model_id, BlindPrediction.batch_id, BlindPrediction.seam_id)
        .where(BlindPrediction.event_id == event_id)
    ).all()


def event_detail(session, event):
    links = _event_batches(session, event.id)
    batches = [{
        **batch_view(batch), 'state': link.state,
    } for link, batch in links]
    model_ids = _model_ids(session, event.id)
    models = [model_info(session.get(BlindModel, model_id)) for model_id in model_ids]
    data = {
        'id': event.id, 'name': event.name, 'min_batches': event.min_batches,
        'status': event.status, 'models': models, 'batches': batches,
        'created_at': event.created_at, 'locked_at': event.locked_at,
        'unveiled_at': event.unveiled_at,
    }
    if event.status in (COLLECTING, SUPPLEMENTING):
        active = [{'batch_id': batch.id, 'seams': batch.seams}
                  for link, batch in links if link.state == ON_PANEL]
        data['missing'] = missing_predictions(model_ids, active, _prediction_pairs(session, event.id))
    if event.status == UNVEILED:
        data['board'] = event.board
    return data


# ---------------------------------------------------------------- 模型与批次

def register_model(session, payload, actor):
    model = BlindModel(name=payload.name, note=payload.note,
                       created_by=actor.id, created_at=utc_stamp())
    session.add(model)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, f'模型「{payload.name}」已登记。')
    return model_info(model)


def list_models(session):
    return [model_info(model) for model in
            session.scalars(select(BlindModel).order_by(BlindModel.id))]


def register_batch(session, payload, actor):
    lot_id, seams = validate_blind_batch(
        payload.lot_id, [seam.model_dump() for seam in payload.seams])
    fingerprint = batch_fingerprint(seams)
    existing = session.scalar(select(BlindBatch).where(BlindBatch.fingerprint == fingerprint))
    if existing is not None:
        consumed = session.scalar(
            select(ConsumedBatch).where(ConsumedBatch.fingerprint == fingerprint))
        if consumed is not None:
            raise HTTPException(409, '该留出批已在揭榜中占用，改批号重传也不能再次使用。')
        raise HTTPException(409, f'该留出批内容与批次「{existing.lot_id}」完全相同，不能重复登记。')
    batch = BlindBatch(lot_id=lot_id, fingerprint=fingerprint, seams=seams,
                       created_by=actor.id, created_at=utc_stamp())
    session.add(batch)
    session.commit()
    return batch_view(batch)


def list_batches(session):
    rows = []
    for batch in session.scalars(select(BlindBatch).order_by(BlindBatch.id)):
        consumed = session.scalar(
            select(ConsumedBatch.event_id).where(ConsumedBatch.batch_id == batch.id))
        view = batch_view(batch)
        view['consumed_by_event'] = consumed
        rows.append(view)
    return rows


# ---------------------------------------------------------------- 场次

def _validate_min_batches(value):
    if not isinstance(value, int) or not MIN_LIMIT <= value <= MAX_LIMIT:
        raise ValueError(f'原门槛批次数必须是 {MIN_LIMIT}～{MAX_LIMIT} 的整数。')


def create_event(session, payload, actor):
    _validate_min_batches(payload.min_batches)
    models = list(session.scalars(select(BlindModel).where(BlindModel.id.in_(payload.model_ids))))
    if len(models) != len(set(payload.model_ids)) or not models:
        raise LookupError('参评模型不存在或重复。')
    event = BlindEvent(name=payload.name, min_batches=payload.min_batches,
                       status=COLLECTING, created_by=actor.id, created_at=utc_stamp())
    session.add(event)
    session.flush()
    for model in models:
        session.add(EventModel(event_id=event.id, model_id=model.id))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, f'盲评场次「{payload.name}」已存在。')
    return event_detail(session, event)


def attach_batch(session, event_id, batch_id, actor):
    event = session.get(BlindEvent, event_id)
    if event is None:
        raise LookupError('找不到盲评场次。')
    if event.status not in (COLLECTING, SUPPLEMENTING):
        raise HTTPException(409, '场次已锁卷或已揭榜，不能再加入批次。')
    batch = session.get(BlindBatch, batch_id)
    if batch is None:
        raise LookupError('找不到留出批。')
    if session.scalar(select(ConsumedBatch).where(ConsumedBatch.fingerprint == batch.fingerprint)):
        raise HTTPException(409, '该留出批已被揭榜占用，不能补入本场。')
    if session.scalar(select(EventBatch).where(
            EventBatch.event_id == event_id, EventBatch.batch_id == batch_id)):
        raise HTTPException(409, '该批次已在本场盲评中。')
    session.add(EventBatch(event_id=event_id, batch_id=batch_id, state=ON_PANEL))
    session.commit()
    return event_detail(session, event)


def _active_links(session, event_id):
    return _event_batches(session, event_id, state=ON_PANEL)


def _try_auto_lock(session, event):
    """交齐各缝预测就锁卷：提交后自动判定，不依赖额外人工动作。"""
    if event.status not in (COLLECTING, SUPPLEMENTING):
        return
    model_ids = _model_ids(session, event.id)
    links = _active_links(session, event.id)
    active = [{'batch_id': batch.id, 'seams': batch.seams} for _, batch in links]
    if is_complete(model_ids, active, _prediction_pairs(session, event.id)):
        event.status = LOCKED
        event.locked_at = utc_stamp()


def submit_predictions(session, event_id, payload, actor):
    event = session.get(BlindEvent, event_id)
    if event is None:
        raise LookupError('找不到盲评场次。')
    if event.status not in (COLLECTING, SUPPLEMENTING):
        raise HTTPException(409, '场次已锁卷，预测冻结，不能再提交或修改。')
    model = session.get(BlindModel, payload.model_id)
    if model is None or not session.scalar(select(EventModel).where(
            EventModel.event_id == event_id, EventModel.model_id == payload.model_id)):
        raise LookupError('模型不存在或未参加本场盲评。')
    links = _active_links(session, event_id)
    active = [{'batch_id': batch.id, 'seams': batch.seams} for _, batch in links]
    rows = check_prediction_rows(active, [row.model_dump() for row in payload.predictions])
    stamp = utc_stamp()
    for row in rows:
        existing = session.scalar(select(BlindPrediction).where(
            BlindPrediction.event_id == event_id,
            BlindPrediction.model_id == payload.model_id,
            BlindPrediction.batch_id == row['batch_id'],
            BlindPrediction.seam_id == row['seam_id']))
        if existing is None:
            session.add(BlindPrediction(
                event_id=event_id, model_id=payload.model_id, batch_id=row['batch_id'],
                seam_id=row['seam_id'], pred_mm=row['pred_mm'], updated_at=stamp))
        else:
            existing.pred_mm = row['pred_mm']
            existing.updated_at = stamp
    session.flush()
    _try_auto_lock(session, event)
    session.commit()
    return event_detail(session, event)


def lock_event(session, event_id, actor):
    """显式锁卷接口：未交齐时给出每个模型所缺缝位，不锁卷。"""
    event = session.get(BlindEvent, event_id)
    if event is None:
        raise LookupError('找不到盲评场次。')
    if event.status == LOCKED:
        return event_detail(session, event)
    if event.status == UNVEILED:
        raise HTTPException(409, '场次已揭榜，无需锁卷。')
    model_ids = _model_ids(session, event.id)
    links = _active_links(session, event_id)
    active = [{'batch_id': batch.id, 'seams': batch.seams} for _, batch in links]
    missing = missing_predictions(model_ids, active, _prediction_pairs(session, event_id))
    if missing:
        raise HTTPException(422, {'message': '尚有缝位未交齐预测，不能锁卷。', 'missing': missing})
    event.status = LOCKED
    event.locked_at = utc_stamp()
    session.commit()
    return event_detail(session, event)


# ---------------------------------------------------------------- 揭榜

def _load_predictions(session, event_id, batch_ids):
    predictions = {}
    for pred in session.scalars(select(BlindPrediction).where(
            BlindPrediction.event_id == event_id,
            BlindPrediction.batch_id.in_(batch_ids))):
        predictions.setdefault(pred.model_id, {})[(pred.batch_id, pred.seam_id)] = pred.pred_mm
    return predictions


def unveil(session, event_id, actor):
    """揭榜：占批事务串行化。重试揭榜不重复占批，只回原榜。"""
    event = session.get(BlindEvent, event_id)
    if event is None:
        raise LookupError('找不到盲评场次。')
    if event.status == UNVEILED:
        return event_detail(session, event)
    if event.status not in (LOCKED, SUPPLEMENTING):
        raise HTTPException(409, '只有锁卷后的场次才能揭榜。')

    # 占批事务：ConsumedBatch.fingerprint 唯一约束决定并发揭榜的胜负。
    try:
        with session.begin_nested():
            links = _active_links(session, event_id)
            fingerprints = [batch.fingerprint for _, batch in links]
            # 只看其他场次的占用；本场补卷重试时自己已占的批仍然保留。
            consumed_others = set(session.scalars(
                select(ConsumedBatch.fingerprint).where(ConsumedBatch.event_id != event_id)))
            kept_fingerprints, _ = panel_decision(fingerprints, consumed_others)
            stamp = utc_stamp()
            kept_batch_ids = set()
            for link, batch in links:
                if batch.fingerprint in kept_fingerprints:
                    if not session.scalar(select(ConsumedBatch).where(
                            ConsumedBatch.fingerprint == batch.fingerprint)):
                        session.add(ConsumedBatch(
                            event_id=event_id, batch_id=batch.id,
                            fingerprint=batch.fingerprint, consumed_at=stamp))
                    kept_batch_ids.add(batch.id)
                else:
                    # 另一场先占的重叠批：撤下，但保留其上的原预测。
                    link.state = DROPPED
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, '并发揭榜冲突，请重试本场揭榜。')

    kept_links = [(link, batch) for link, batch in _active_links(session, event_id)
                  if batch.id in kept_batch_ids]
    if len(kept_links) < event.min_batches:
        # 剩余批不够原门槛：不排榜，转待补卷，等新批补卷后重新锁卷揭榜。
        event.status = SUPPLEMENTING
        event.board = None
        session.commit()
        raise HTTPException(422, {
            'message': f'撤掉重叠批后仅剩 {len(kept_links)} 批，不足原门槛 '
                       f'{event.min_batches} 批，请添新批补卷后重新揭榜。',
            'kept_batch_ids': sorted(kept_batch_ids),
            'min_batches': event.min_batches,
        })

    active_batches = [{'batch_id': batch.id, 'seams': batch.seams} for _, batch in kept_links]
    model_ids = _model_ids(session, event_id)
    predictions = _load_predictions(session, event_id, sorted(kept_batch_ids))
    board = compute_leaderboard(model_ids, active_batches, predictions)
    lot_names = {batch.id: batch.lot_id for _, batch in kept_links}
    for entry in board:
        for item in entry['per_batch']:
            item['lot_id'] = lot_names[item['batch_id']]
    event.board = {
        'ranked_by': '各批等权平均绝对误差（MAE，mm）',
        'min_batches': event.min_batches,
        'used_batch_ids': sorted(kept_batch_ids),
        'dropped_batch_ids': sorted(
            batch.id for link, batch in _event_batches(session, event_id, state=DROPPED)),
        'entries': board,
    }
    event.status = UNVEILED
    event.unveiled_at = utc_stamp()
    session.commit()
    return event_detail(session, event)


def leaderboard(session, event_id, actor):
    event = session.get(BlindEvent, event_id)
    if event is None:
        raise LookupError('找不到盲评场次。')
    if event.status != UNVEILED:
        raise HTTPException(409, '揭榜前实测与误差封存，暂不提供排榜。')
    return {'event_id': event.id, 'name': event.name, 'board': event.board,
            'unveiled_at': event.unveiled_at}


def list_events(session):
    return [event_detail(session, event)
            for event in session.scalars(select(BlindEvent).order_by(BlindEvent.id.desc()))]
