from fastapi import APIRouter

from src.controllers.dependencies import Actor, Admin, Db, Writer
from src.models.blind import BlindEvent
from src.schemas.blind import (
    BlindBatchCreate,
    BlindBatchInfo,
    BlindEventCreate,
    BlindModelCreate,
    BlindModelInfo,
    EventBatchAttach,
    PredictionSubmit,
)
from src.services import blind

router = APIRouter(prefix='/blind')


@router.get('/models', response_model=list[BlindModelInfo])
def models(session: Db, actor: Actor):
    return blind.list_models(session)


@router.post('/models', response_model=BlindModelInfo, status_code=201)
def create_model(payload: BlindModelCreate, session: Db, actor: Writer):
    return blind.register_model(session, payload, actor)


@router.get('/batches', response_model=list[BlindBatchInfo])
def batches(session: Db, actor: Actor):
    return blind.list_batches(session)


@router.post('/batches', response_model=BlindBatchInfo, status_code=201)
def create_batch(payload: BlindBatchCreate, session: Db, actor: Writer):
    return blind.register_batch(session, payload, actor)


@router.get('/events')
def events(session: Db, actor: Actor):
    return blind.list_events(session)


@router.post('/events', status_code=201)
def create_event(payload: BlindEventCreate, session: Db, actor: Writer):
    return blind.create_event(session, payload, actor)


@router.get('/events/{event_id}')
def event_detail(event_id: int, session: Db, actor: Actor):
    event = session.get(BlindEvent, event_id)
    if event is None:
        raise LookupError('找不到盲评场次。')
    return blind.event_detail(session, event)


@router.post('/events/{event_id}/batches', status_code=201)
def attach_batch(event_id: int, payload: EventBatchAttach, session: Db, actor: Writer):
    return blind.attach_batch(session, event_id, payload.batch_id, actor)


@router.post('/events/{event_id}/predictions')
def submit_predictions(event_id: int, payload: PredictionSubmit, session: Db, actor: Writer):
    return blind.submit_predictions(session, event_id, payload, actor)


@router.post('/events/{event_id}/lock')
def lock_event(event_id: int, session: Db, actor: Writer):
    return blind.lock_event(session, event_id, actor)


@router.post('/events/{event_id}/unveil')
def unveil(event_id: int, session: Db, actor: Admin):
    return blind.unveil(session, event_id, actor)


@router.get('/events/{event_id}/leaderboard')
def leaderboard(event_id: int, session: Db, actor: Actor):
    return blind.leaderboard(session, event_id, actor)
