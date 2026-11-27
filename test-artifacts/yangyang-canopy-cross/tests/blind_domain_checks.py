"""盲评领域规则单测：指纹脱敏、锁卷判定、占批决策、等权 MAE 排榜。

仅使用标准库，可在没有 FastAPI 依赖的环境运行：
    python3.11 -I blind_domain_checks.py -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..', 'backend')))

from src.domain.blind import (  # noqa: E402
    batch_fingerprint,
    check_prediction_rows,
    compute_leaderboard,
    is_complete,
    missing_predictions,
    panel_decision,
    validate_blind_batch,
)


def seam(identifier, actual, seam_type='平缝', edge='折边'):
    return {'id': identifier, 'seam_type': seam_type, 'edge_finish': edge,
            'wrinkle_mm': actual}


class FingerprintTests(unittest.TestCase):
    def test_renamed_lot_same_content_has_same_fingerprint(self):
        _, seams_a = validate_blind_batch('RA-B01', [seam('RA-B01-01', 8.2), seam('RA-B01-02', 9.0)])
        _, seams_b = validate_blind_batch('RA-X99', [seam('RA-X99-07', 8.2), seam('RA-X99-08', 9.0)])
        self.assertEqual(batch_fingerprint(seams_a), batch_fingerprint(seams_b))

    def test_order_and_ids_ignored_but_measurements_matter(self):
        _, base = validate_blind_batch('L1', [seam('a', 1.0), seam('b', 2.0)])
        _, reordered = validate_blind_batch('L2', [seam('z', 2.0), seam('y', 1.0)])
        _, changed = validate_blind_batch('L3', [seam('a', 1.0), seam('b', 2.5)])
        self.assertEqual(batch_fingerprint(base), batch_fingerprint(reordered))
        self.assertNotEqual(batch_fingerprint(base), batch_fingerprint(changed))

    def test_validation_rejects_bad_rows(self):
        with self.assertRaises(ValueError):
            validate_blind_batch(' ', [seam('a', 1.0)])
        with self.assertRaises(ValueError):
            validate_blind_batch('L', [])
        with self.assertRaises(ValueError):
            validate_blind_batch('L', [seam('a', 30.01)])
        with self.assertRaises(ValueError):
            validate_blind_batch('L', [seam('a', 'abc')])
        with self.assertRaises(ValueError):
            validate_blind_batch('L', [seam('a', 1.0), seam('a', 2.0)])
        with self.assertRaises(ValueError):
            validate_blind_batch('L', [{'id': 'a', 'seam_type': '平缝',
                                        'edge_finish': '折边', 'wrinkle_mm': None}])


class PredictionAndLockTests(unittest.TestCase):
    def setUp(self):
        self.batches = [
            {'batch_id': 1, 'seams': [seam('1-1', 5.0), seam('1-2', 6.0)]},
            {'batch_id': 2, 'seams': [seam('2-1', 7.0)]},
        ]

    def test_prediction_rows_must_match_real_seams(self):
        ok = check_prediction_rows(self.batches, [
            {'batch_id': 1, 'seam_id': '1-1', 'pred_mm': 4.5},
            {'batch_id': 2, 'seam_id': '2-1', 'pred_mm': 8.0},
        ])
        self.assertEqual(2, len(ok))
        with self.assertRaises(ValueError):
            check_prediction_rows(self.batches, [{'batch_id': 9, 'seam_id': '1-1', 'pred_mm': 1.0}])
        with self.assertRaises(ValueError):
            check_prediction_rows(self.batches, [{'batch_id': 1, 'seam_id': 'nope', 'pred_mm': 1.0}])
        with self.assertRaises(ValueError):
            check_prediction_rows(self.batches, [{'batch_id': 1, 'seam_id': '1-1', 'pred_mm': 31.0}])
        with self.assertRaises(ValueError):
            check_prediction_rows(self.batches, [
                {'batch_id': 1, 'seam_id': '1-1', 'pred_mm': 1.0},
                {'batch_id': 1, 'seam_id': '1-1', 'pred_mm': 2.0}])

    def test_completion_requires_every_model_every_seam(self):
        models = [10, 20]
        pairs = [(10, 1, '1-1'), (10, 1, '1-2'), (10, 2, '2-1')]
        self.assertFalse(is_complete(models, self.batches, pairs))
        pairs += [(20, 1, '1-1'), (20, 1, '1-2'), (20, 2, '2-1')]
        self.assertTrue(is_complete(models, self.batches, pairs))
        missing = missing_predictions([10, 20], self.batches, pairs[:3])
        self.assertNotIn(10, missing)
        self.assertEqual(3, len(missing[20]))


class PanelAndLeaderboardTests(unittest.TestCase):
    def test_panel_decision_drops_only_overlapping_fingerprints(self):
        active = ['fp1', 'fp2', 'fp3']
        kept, nonempty = panel_decision(active, ['fp2'])
        self.assertEqual({'fp1', 'fp3'}, kept)
        self.assertTrue(nonempty)
        kept_all, _ = panel_decision(active, ['other'])
        self.assertEqual({'fp1', 'fp2', 'fp3'}, kept_all)
        kept_none, has_any = panel_decision(active, set(active))
        self.assertEqual(set(), kept_none)
        self.assertFalse(has_any)

    def test_leaderboard_uses_equal_weight_per_batch(self):
        # 批 1：X 误差 (1,2) MAE=1.5；Y 误差 (2,4) MAE=3.0
        # 批 2：X 误差 0；Y 误差 4
        # 宏 MAE：X=mean(1.5,0)=0.75；Y=mean(3.0,4.0)=3.5
        batches = [
            {'batch_id': 1, 'seams': [seam('1-1', 10.0), seam('1-2', 20.0)]},
            {'batch_id': 2, 'seams': [seam('2-1', 5.0)]},
        ]
        predictions = {
            1: {(1, '1-1'): 9.0, (1, '1-2'): 18.0, (2, '2-1'): 5.0},
            2: {(1, '1-1'): 12.0, (1, '1-2'): 24.0, (2, '2-1'): 9.0},
        }
        board = compute_leaderboard([1, 2], batches, predictions)
        self.assertEqual([1, 2], [entry['model_id'] for entry in board])
        self.assertEqual(0.75, board[0]['macro_mae_mm'])
        self.assertEqual(3.5, board[1]['macro_mae_mm'])
        self.assertEqual([1, 2], [entry['rank'] for entry in board])
        first_batch_x = next(item for item in board[0]['per_batch'] if item['batch_id'] == 1)
        self.assertEqual(1.5, first_batch_x['mae_mm'])
        self.assertEqual(2, board[0]['batch_count'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
