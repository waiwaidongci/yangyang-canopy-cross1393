import json
from random import Random

from sqlalchemy import func, select

from migrations.bootstrap import bootstrap
from src.config.database import Session
from src.constants.workflow import Role
from src.domain.blind import LOCKED, batch_fingerprint, validate_blind_batch
from src.domain.project import SPEC, demo_rows
from src.models.account import Account
from src.models.blind import BlindBatch, BlindEvent, BlindModel, BlindPrediction, EventBatch, EventModel
from src.models.dataset import Dataset
from src.services.catalog import add_dataset
from src.utils.security import hash_password
from src.utils.time import utc_stamp

DEMO_BLIND_MODELS = ['峰高-岭回归主效应', '峰高-交叉修正', '峰高-班组经验值']
DEMO_BLIND_EVENT = '装台组盲评-甲场'
DEMO_BLIND_PEER_EVENT = '装台组盲评-乙场'


def _blind_demo_batches():
    """固定种子生成 4 个未揭榜留出批，每批 3 条带实测的缝位。"""
    random = Random(261126)
    seams_types = ['平缝', '搭接缝', '暗扣缝']
    edges = ['折边', '锁边', '热切边']
    batches = []
    for lot_index in range(1, 5):
        lot = f'RA-B{lot_index:02d}'
        seams = []
        for position, (seam, edge) in enumerate(zip(seams_types, edges), start=1):
            height = 6.0 + 1.4 * lot_index + 0.5 * position + random.uniform(-0.5, 0.5)
            seams.append({
                'id': f'{lot}-{position:02d}', 'seam_type': seam, 'edge_finish': edge,
                'wrinkle_mm': round(min(30.0, max(0.0, height)), 2),
            })
        batches.append((lot, seams))
    return batches


def seed_blind(session, owner):
    if session.scalar(select(BlindEvent).where(BlindEvent.name == DEMO_BLIND_EVENT)):
        return
    models = []
    for name in DEMO_BLIND_MODELS:
        model = BlindModel(name=name, note='演示盲评模型', created_by=owner, created_at=utc_stamp())
        session.add(model)
        models.append(model)
    session.flush()

    batches = []
    for lot, seams in _blind_demo_batches():
        lot_id, cleaned = validate_blind_batch(lot, seams)
        batch = BlindBatch(lot_id=lot_id, fingerprint=batch_fingerprint(cleaned), seams=cleaned,
                           created_by=owner, created_at=utc_stamp())
        session.add(batch)
        batches.append(batch)
    session.flush()

    # 甲场含 4 批、乙场含其中 3 批，两场共用未揭榜留出批；门槛均为 3 批。
    plans = [(DEMO_BLIND_EVENT, batches), (DEMO_BLIND_PEER_EVENT, batches[:3])]
    random = Random(261127)
    for name, event_batches in plans:
        event = BlindEvent(name=name, min_batches=3, status=LOCKED, created_by=owner,
                           created_at=utc_stamp(), locked_at=utc_stamp())
        session.add(event)
        session.flush()
        for model in models:
            session.add(EventModel(event_id=event.id, model_id=model.id))
        for batch in event_batches:
            session.add(EventBatch(event_id=event.id, batch_id=batch.id, state='on_panel'))
            for seam in batch.seams:
                for model_index, model in enumerate(models):
                    pred = seam['wrinkle_mm'] + (-0.9, 0.35, 1.1)[model_index] \
                        + random.uniform(-0.3, 0.3)
                    session.add(BlindPrediction(
                        event_id=event.id, model_id=model.id, batch_id=batch.id,
                        seam_id=seam['id'], pred_mm=round(min(30.0, max(0.0, pred)), 4),
                        updated_at=utc_stamp()))


def seed():
    with Session.begin() as session:
        owner = None
        for role in Role:
            email = f'{role.value}@demo.local'
            account = session.scalar(select(Account).where(Account.email == email))
            if account is None:
                account = Account(email=email, role=role, password_hash=hash_password('Demo-2611!'))
                session.add(account)
                session.flush()
            if role == Role.ADMIN:
                owner = account.id
        name = SPEC['dataset_name']
        dataset = session.scalar(select(Dataset).where(Dataset.name == name))
        if not dataset:
            dataset = add_dataset(session, name, demo_rows(), owner)
        seed_blind(session, owner)
        return {'accounts': session.scalar(select(func.count()).select_from(Account)),
                'datasets': session.scalar(select(func.count()).select_from(Dataset)),
                'demo_rows': len(dataset.rows), 'checksum': dataset.checksum,
                'blind_events': session.scalar(select(func.count()).select_from(BlindEvent))}


if __name__ == '__main__':
    bootstrap()
    print(json.dumps(seed(), ensure_ascii=False))
