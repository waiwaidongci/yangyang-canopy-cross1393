"""峰高模型盲评端到端测试：锁卷藏实测、并发揭榜占批/撤批、补卷与幂等。

运行（依赖见 backend/requirements.txt）：
    PYTHONPATH=backend python3.11 -I \
      test-artifacts/yangyang-canopy-cross/tests/blind_flow_checks.py -v
"""

import os
import sys
import tempfile
import unittest

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'backend'))
# 隔离模式（-I）忽略 PYTHONPATH；沙箱里依赖装在独立目录时用该变量补入。
_EXTRA_LIBS = os.environ.get('BLIND_TEST_LIBS')
if _EXTRA_LIBS:
    sys.path.insert(0, _EXTRA_LIBS)
sys.path.insert(0, BACKEND)

_DB_FD, _DB_PATH = tempfile.mkstemp(suffix='.db')
os.environ['DATABASE_URL'] = f'sqlite:///{_DB_PATH}?timeout=30'
os.environ['JWT_SECRET'] = 'blind-test-secret'
os.environ['SEED_DEMO'] = 'false'

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from src.config.database import Session, engine  # noqa: E402
from src.constants.workflow import Role  # noqa: E402
from src.main import app  # noqa: E402
from src.models.account import Account  # noqa: E402
from src.models.blind import BlindPrediction, ConsumedBatch, EventBatch  # noqa: E402
from src.utils.security import hash_password  # noqa: E402


def batch_payload(lot, values):
    return {'lot_id': lot, 'seams': [
        {'id': f'{lot}-{i:02d}', 'seam_type': '平缝', 'edge_finish': '折边',
         'wrinkle_mm': value} for i, value in enumerate(values, start=1)]}


def seam_actuals_for(batches, values_map):
    return [(batch['id'], seam['id'], actual)
            for batch, values in zip(batches, values_map)
            for seam, actual in zip(batch['seams'], values)]


class BlindFlowChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        with cls.client:
            with Session.begin() as session:
                for role in Role:
                    session.add(Account(email=f'{role.value}@t.local', role=role,
                                        password_hash=hash_password('pw-123456')))
        cls.tokens = {}
        for role in Role:
            response = cls.client.post('/api/auth/login',
                                       json={'email': f'{role.value}@t.local', 'password': 'pw-123456'})
            cls.tokens[role] = response.json()['access_token']

    @classmethod
    def tearDownClass(cls):
        engine.dispose()
        os.close(_DB_FD)
        os.remove(_DB_PATH)

    def auth(self, role):
        return {'Authorization': f'Bearer {self.tokens[role]}'}

    def create_batch(self, lot, values):
        response = self.client.post('/api/blind/batches', json=batch_payload(lot, values),
                                    headers=self.auth(Role.ANALYST))
        self.assertEqual(201, response.status_code, response.text)
        return response.json()

    def create_model(self, name):
        response = self.client.post('/api/blind/models', json={'name': name},
                                    headers=self.auth(Role.ANALYST))
        self.assertEqual(201, response.status_code, response.text)
        return response.json()['id']

    @staticmethod
    def offset_predictions(seam_actuals, model_offset):
        return [{'batch_id': batch_id, 'seam_id': seam_id,
                 'pred_mm': round(actual + model_offset, 4)}
                for batch_id, seam_id, actual in seam_actuals]

    def test_full_lifecycle_lock_hide_and_unveil(self):
        # 三个模型、四个留出批，门槛 3 批。
        m1, m2, m3 = (self.create_model(n) for n in ('模型甲', '模型乙', '模型丙'))
        values_map = [[5.0 + i, 8.0 + i] for i in range(1, 5)]
        batches = [self.create_batch(f'RA-L{i}', values) for i, values in enumerate(values_map, start=1)]
        seam_actuals = seam_actuals_for(batches, values_map)

        response = self.client.post('/api/blind/events',
                                    json={'name': '甲场', 'min_batches': 3,
                                          'model_ids': [m1, m2, m3]},
                                    headers=self.auth(Role.ANALYST))
        self.assertEqual(201, response.status_code, response.text)
        event_id = response.json()['id']
        self.assertEqual('collecting', response.json()['status'])

        for batch in batches:
            response = self.client.post(f'/api/blind/events/{event_id}/batches',
                                        json={'batch_id': batch['id']},
                                        headers=self.auth(Role.ANALYST))
            self.assertEqual(201, response.status_code, response.text)

        # 揭榜前任何响应都不带实测峰高，也没有榜。
        listing = self.client.get('/api/blind/batches', headers=self.auth(Role.VIEWER)).json()
        self.assertTrue(all('wrinkle_mm' not in seam for item in listing
                            for seam in item['seams']))
        self.assertNotIn('board', self.client.get(
            f'/api/blind/events/{event_id}', headers=self.auth(Role.ANALYST)).json())
        self.assertEqual(409, self.client.get(
            f'/api/blind/events/{event_id}/leaderboard',
            headers=self.auth(Role.ANALYST)).status_code)

        # 只交两个模型时未交齐：显式锁卷被拒，并返回缺口。
        for model_id, offset in ((m1, 1.0), (m2, -0.5)):
            response = self.client.post(f'/api/blind/events/{event_id}/predictions',
                                        json={'model_id': model_id,
                                              'predictions': self.offset_predictions(seam_actuals, offset)},
                                        headers=self.auth(Role.ANALYST))
            self.assertEqual(200, response.status_code, response.text)
            self.assertEqual('collecting', response.json()['status'])
        response = self.client.post(f'/api/blind/events/{event_id}/lock',
                                    headers=self.auth(Role.ANALYST))
        self.assertEqual(422, response.status_code)
        self.assertEqual(sorted(item['seam_id'] for item in
                                response.json()['detail']['missing'][str(m3)]),
                         sorted(seam['id'] for batch in batches for seam in batch['seams']))

        # 第三个模型交齐后自动锁卷，之后预测冻结。
        response = self.client.post(f'/api/blind/events/{event_id}/predictions',
                                    json={'model_id': m3,
                                          'predictions': self.offset_predictions(seam_actuals, 1.5)},
                                    headers=self.auth(Role.ANALYST))
        self.assertEqual('locked', response.json()['status'])
        frozen = self.client.post(
            f'/api/blind/events/{event_id}/predictions',
            json={'model_id': m3, 'predictions': self.offset_predictions(seam_actuals[:1], 1.5)},
            headers=self.auth(Role.ANALYST))
        self.assertEqual(409, frozen.status_code)

        # 读者（装台班）不能揭榜。
        self.assertEqual(403, self.client.post(
            f'/api/blind/events/{event_id}/unveil',
            headers=self.auth(Role.VIEWER)).status_code)

        # 负责人揭榜：按各批等权 MAE 排榜，且重试幂等、不重复占批。
        before = self.client.get('/api/blind/batches', headers=self.auth(Role.ADMIN)).json()
        response = self.client.post(f'/api/blind/events/{event_id}/unveil',
                                    headers=self.auth(Role.ADMIN))
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual('unveiled', response.json()['status'])
        consumed_after_first = self._consumed_count()
        again = self.client.post(f'/api/blind/events/{event_id}/unveil',
                                 headers=self.auth(Role.ADMIN))
        self.assertEqual(200, again.status_code)
        self.assertEqual(consumed_after_first, self._consumed_count())

        board = self.client.get(f'/api/blind/events/{event_id}/leaderboard',
                                headers=self.auth(Role.VIEWER)).json()['board']
        self.assertEqual(4, len(board['used_batch_ids']))
        self.assertEqual([], board['dropped_batch_ids'])
        entries = board['entries']
        # 偏移绝对值即等权 MAE：0.5（乙）< 1.0（甲）< 1.5（丙）。
        self.assertEqual([m2, m1, m3], [entry['model_id'] for entry in entries])
        self.assertEqual([1, 2, 3], [entry['rank'] for entry in entries])
        self.assertEqual([0.5, 1.0, 1.5], [entry['macro_mae_mm'] for entry in entries])
        for entry in entries:
            self.assertEqual(4, entry['batch_count'])
        # 最优模型在首批（实测 6/9，预测各偏移 -0.5）的批内 MAE 就是 0.5。
        self.assertAlmostEqual(0.5, entries[0]['per_batch'][0]['mae_mm'], places=4)
        # 批号视图始终无实测；榜单只回误差，不回吐原始实测键。
        self.assertTrue(all('wrinkle_mm' not in seam for item in before
                            for seam in item['seams']))
        self.assertTrue(all('actual_mm' not in item for entry in entries
                            for item in entry['per_batch']))

    def test_renamed_duplicate_batch_is_rejected(self):
        first = self.create_batch('RA-DUP1', [3.0, 4.0])
        # 同内容换批号：指纹相同，登记被拒。
        response = self.client.post('/api/blind/batches',
                                    json=batch_payload('RA-FAKE', [3.0, 4.0]),
                                    headers=self.auth(Role.ANALYST))
        self.assertEqual(409, response.status_code)
        # 改一个实测值即可作为新批。
        other = self.create_batch('RA-DUP2', [3.0, 4.5])
        self.assertNotEqual(first['id'], other['id'])

    def test_concurrent_unveil_drops_overlap_and_supplement_then_rerank(self):
        m_a = self.create_model('并发模型A')
        m_b = self.create_model('并发模型B')
        # 甲场 4 批，乙场共用其中前 3 批，门槛都是 3。各批内容不同以保证指纹唯一。
        shared_values = [[7.0, 9.0], [6.5, 8.5], [8.0, 10.0]]
        shared = [self.create_batch(f'RA-S{i}', shared_values[i - 1]) for i in range(1, 4)]
        exclusive_values = [7.5, 9.5]
        exclusive = self.create_batch('RA-S4', exclusive_values)
        events = {}
        for name, event_batches, event_values in (
                ('并发甲场', shared + [exclusive], shared_values + [exclusive_values]),
                ('并发乙场', shared, shared_values)):
            response = self.client.post('/api/blind/events',
                                        json={'name': name, 'min_batches': 3,
                                              'model_ids': [m_a, m_b]},
                                        headers=self.auth(Role.ANALYST))
            self.assertEqual(201, response.status_code, response.text)
            event = response.json()
            events[name] = event
            for batch in event_batches:
                self.client.post(f"/api/blind/events/{event['id']}/batches",
                                 json={'batch_id': batch['id']},
                                 headers=self.auth(Role.ANALYST))
            detail = self.client.get(f"/api/blind/events/{event['id']}",
                                     headers=self.auth(Role.ANALYST)).json()
            model_offsets = ((m_a, 0.8), (m_b, -0.3))
            for model_id, offset in model_offsets:
                response = self.client.post(
                    f"/api/blind/events/{event['id']}/predictions",
                    json={'model_id': model_id,
                          'predictions': self.offset_predictions(
                              seam_actuals_for(event_batches, event_values), offset)},
                    headers=self.auth(Role.ANALYST))
                self.assertEqual(200, response.status_code, response.text)
            self.assertEqual('locked', response.json()['status'])

        first_id, second_id = events['并发甲场']['id'], events['并发乙场']['id']
        first = self.client.post(f'/api/blind/events/{first_id}/unveil',
                                 headers=self.auth(Role.ADMIN))
        self.assertEqual(200, first.status_code, first.text)
        self.assertEqual(4, len(first.json()['board']['used_batch_ids']))

        # 乙场揭榜：三个重叠批全被甲场占用，剩余 0 批 < 门槛 3，转补卷而不排榜。
        second = self.client.post(f'/api/blind/events/{second_id}/unveil',
                                  headers=self.auth(Role.ADMIN))
        self.assertEqual(422, second.status_code)
        self.assertEqual(3, second.json()['detail']['min_batches'])
        detail = self.client.get(f'/api/blind/events/{second_id}',
                                 headers=self.auth(Role.ANALYST)).json()
        self.assertEqual('supplementing', detail['status'])
        self.assertIsNone(detail.get('board'))
        # 撤下的批状态为 dropped，其上原预测仍完整保留。
        with Session() as session:
            states = set(session.scalars(select(EventBatch.state).where(
                EventBatch.event_id == second_id)))
            self.assertEqual({'dropped'}, states)
            # 乙场 3 批 × 2 缝 × 2 模型 = 12 条原预测，撤批后仍完整保留。
            prediction_count = session.scalar(
                select(func.count())
                .where(BlindPrediction.event_id == second_id)
                .select_from(BlindPrediction))
            self.assertEqual(12, prediction_count)

        # 添 3 个全新批补卷（被占用指纹的批无法再补入）。
        new_values = [[6.0 + i, 10.0 + i] for i in range(1, 4)]
        new_batches = [self.create_batch(f'RA-N{i}', values)
                       for i, values in enumerate(new_values, start=1)]
        for batch in new_batches:
            response = self.client.post(f'/api/blind/events/{second_id}/batches',
                                        json={'batch_id': batch['id']},
                                        headers=self.auth(Role.ANALYST))
            self.assertEqual(201, response.status_code, response.text)
            blocked = self.client.post(f'/api/blind/events/{second_id}/batches',
                                       json={'batch_id': shared[0]['id']},
                                       headers=self.auth(Role.ANALYST))
            self.assertEqual(409, blocked.status_code)
        detail = self.client.get(f'/api/blind/events/{second_id}',
                                 headers=self.auth(Role.ANALYST)).json()
        on_panel = [b for b in detail['batches'] if b['state'] == 'on_panel']
        new_actuals = seam_actuals_for(
            [{'id': b['id'], 'seams': b['seams']} for b in on_panel], new_values)
        for model_id, offset in ((m_a, 0.8), (m_b, -0.3)):
            response = self.client.post(
                f'/api/blind/events/{second_id}/predictions',
                json={'model_id': model_id,
                      'predictions': self.offset_predictions(new_actuals, offset)},
                headers=self.auth(Role.ANALYST))
            self.assertEqual(200, response.status_code, response.text)
        self.assertEqual('locked', response.json()['status'])

        # 重新揭榜：只按新补的 3 批排榜，旧重叠批保持 dropped，不重复占批。
        rerun = self.client.post(f'/api/blind/events/{second_id}/unveil',
                                 headers=self.auth(Role.ADMIN))
        self.assertEqual(200, rerun.status_code, rerun.text)
        board = rerun.json()['board']
        self.assertEqual(3, len(board['used_batch_ids']))
        self.assertEqual(sorted(b['id'] for b in shared), sorted(board['dropped_batch_ids']))
        entries = board['entries']
        self.assertEqual([m_b, m_a], [entry['model_id'] for entry in entries])
        self.assertEqual([0.3, 0.8], [entry['macro_mae_mm'] for entry in entries])
        for entry in entries:
            self.assertEqual(3, entry['batch_count'])
        with Session() as session:
            # 甲场占 4 个指纹、乙场新占 3 个，互不重复；重试不产生重复占批。
            fingerprints = session.scalars(select(ConsumedBatch.fingerprint)).all()
            self.assertEqual(7, len(fingerprints))
            self.assertEqual(7, len(set(fingerprints)))

    def test_viewer_cannot_write(self):
        response = self.client.post('/api/blind/models', json={'name': '越权模型'},
                                    headers=self.auth(Role.VIEWER))
        self.assertEqual(403, response.status_code)

    def _consumed_count(self):
        with Session() as session:
            return session.scalar(
                select(func.count()).where(ConsumedBatch.id.is_not(None))
                .select_from(ConsumedBatch))


if __name__ == '__main__':
    unittest.main(verbosity=2)
