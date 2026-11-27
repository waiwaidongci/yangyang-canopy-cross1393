from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class BlindModel(Base):
    """参加盲评的峰高模型，全局登记，锁卷后的场次不能再加入新模型。"""

    __tablename__ = 'blind_models'

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(140), unique=True)
    note: Mapped[str] = mapped_column(String(500), default='')
    created_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))


class BlindBatch(Base):
    """未揭榜的留出批。实测峰高在盲评接口中始终不下发，仅揭榜事务内部使用。"""

    __tablename__ = 'blind_batches'
    __table_args__ = (UniqueConstraint('fingerprint', name='uq_blind_batch_fingerprint'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    lot_id: Mapped[str] = mapped_column(String(64), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    seams: Mapped[list] = mapped_column(JSON)
    created_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))


class BlindEvent(Base):
    """一场盲评。状态：collecting 收卷 / locked 锁卷 / supplementing 待补卷 / unveiled 已揭榜。"""

    __tablename__ = 'blind_events'

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(140), unique=True)
    min_batches: Mapped[int]
    status: Mapped[str] = mapped_column(String(16), index=True)
    board: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))
    locked_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    unveiled_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class EventModel(Base):
    """场次与参评模型的多对多关系。"""

    __tablename__ = 'blind_event_models'
    __table_args__ = (UniqueConstraint('event_id', 'model_id', name='uq_event_model'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey('blind_events.id'), index=True)
    model_id: Mapped[int] = mapped_column(ForeignKey('blind_models.id'), index=True)


class EventBatch(Base):
    """场次与留出批的关系；并发揭榜后撤下的重叠批标记为 dropped，预测保留。"""

    __tablename__ = 'blind_event_batches'
    __table_args__ = (UniqueConstraint('event_id', 'batch_id', name='uq_event_batch'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey('blind_events.id'), index=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey('blind_batches.id'), index=True)
    state: Mapped[str] = mapped_column(String(16), default='on_panel')


class ConsumedBatch(Base):
    """已被某场揭榜占用的留出批指纹。唯一约束保证并发揭榜只有一场能占批。"""

    __tablename__ = 'blind_consumed_batches'
    __table_args__ = (UniqueConstraint('fingerprint', name='uq_consumed_fingerprint'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey('blind_events.id'), index=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey('blind_batches.id'))
    fingerprint: Mapped[str] = mapped_column(String(64))
    consumed_at: Mapped[str] = mapped_column(String(32))


class BlindPrediction(Base):
    """一个模型对一场内某条缝位的盲预测；锁卷前可覆盖，锁卷后冻结。"""

    __tablename__ = 'blind_predictions'
    __table_args__ = (
        UniqueConstraint('event_id', 'model_id', 'batch_id', 'seam_id', name='uq_blind_prediction'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey('blind_events.id'), index=True)
    model_id: Mapped[int] = mapped_column(ForeignKey('blind_models.id'), index=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey('blind_batches.id'))
    seam_id: Mapped[str] = mapped_column(String(64))
    pred_mm: Mapped[float]
    updated_at: Mapped[str] = mapped_column(String(32))
