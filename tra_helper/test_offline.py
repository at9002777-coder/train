"""離線測試：不啟動瀏覽器、不呼叫台鐵。"""
import unittest
import tempfile
import json
import os
from pathlib import Path
from unittest.mock import patch
import tra_helper
from tra_helper import QueryGate, is_no_seat, set_choice, candidate_from_cells, success_code, save_booking_state, is_confirmed_booking_sold_out, booking_progress, matches_journey


class PollingTests(unittest.TestCase):
    def test_journey_check_requires_yuanlin_to_banqiao_single_ticket(self):
        self.assertTrue(matches_journey('2026/09/28 員林 到 板橋 票數 X 1', '2026/09/28', '板橋'))
        self.assertFalse(matches_journey('2026/09/28 彰化 到 板橋 票數 X 1', '2026/09/28', '板橋'))
        self.assertFalse(matches_journey('2026/09/28 員林 到 臺北 票數 X 1', '2026/09/28', '板橋'))
        self.assertFalse(matches_journey('2026/09/28 員林 到 板橋 票數 X 10', '2026/09/28', '板橋'))
        self.assertTrue(matches_journey('2026/09/28 彰化 到 斗六 票數 X 1', '2026/09/28', '斗六', '彰化'))
        self.assertFalse(matches_journey('2026/09/28 員林 到 斗六 票數 X 1', '2026/09/28', '斗六', '彰化'))

    def test_target_limit_survives_restart_and_unresolved_orders_block(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp) / '20260928-3390-1020.json'
            for i in range(5):
                count, path = booking_progress(base, 5)
                self.assertEqual(count, i)
                save_booking_state(path, {'status': 'pending'})
                with self.assertRaises(RuntimeError):
                    booking_progress(base, 5)
                save_booking_state(path, {'status': 'booked', 'booking_code': str(1234567+i),
                                          'quantity': 1, 'ui_stage': 'ticket_type_pending'})
                with self.assertRaises(RuntimeError):
                    booking_progress(base, 5)
                save_booking_state(path, {'status': 'booked', 'booking_code': str(1234567+i),
                                          'quantity': 1, 'ui_stage': 'complete'})
            self.assertEqual(booking_progress(base, 5), (5, None))
            self.assertEqual(booking_progress(base, 1), (5, None))

    def test_booking_rejection_requires_exact_known_message(self):
        self.assertTrue(is_confirmed_booking_sold_out('輸入資料有誤，請依下方提示檢查後重新填寫。\n\n該區間剩餘座位不足'))
        for text in ('該區間剩餘座位不足；訂票結果不明', '該區間剩餘座位不足 驗證碼錯誤', '剩餘座位不足', '訂票成功'):
            self.assertFalse(is_confirmed_booking_sold_out(text))

    def test_burst_is_blocked(self):
        gate = QueryGate(120, 60)
        self.assertTrue(gate.take(1000))
        self.assertFalse(gate.take(1000))
        self.assertFalse(gate.take(1119.999))
        self.assertTrue(gate.take(1120))
        self.assertEqual(gate.count, 2)

    def test_select_only_in_window_direct_train(self):
        row = ['自強 114 大學生8折', '詳細', '10:30', '11:49', '01 小時 19 分', '轉乘 0 次', '331 元', '166 元', '', '選擇']
        result = candidate_from_cells(row, '10:00', '16:00')
        self.assertEqual(result['train_no'], '114')
        self.assertEqual(result['fare'], 331)
        wrong_time = row.copy(); wrong_time[2] = '09:30'
        self.assertIsNone(candidate_from_cells(wrong_time, '10:00', '16:00'))
        transfer = row.copy(); transfer[5] = '轉乘 1 次'
        self.assertIsNone(candidate_from_cells(transfer, '10:00', '16:00'))
        self.assertIsNone(candidate_from_cells(row[:-1], '10:00', '16:00'))

    def test_success_needs_explicit_success_and_code(self):
        self.assertEqual(success_code('訂票成功！ 訂票代碼 1234567'), '1234567')
        self.assertIsNone(success_code('請輸入訂票代碼 1234567'))
        self.assertIsNone(success_code('目前可預訂的車次如下'))
        self.assertIsNone(success_code('訂票成功！ 讀取中'))

    def test_pending_booking_blocks_second_dispatch_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'state/20260928-3390-1020.json'
            save_booking_state(path, {'status': 'pending'}, exclusive=True)
            with self.assertRaises(FileExistsError):
                save_booking_state(path, {'status': 'pending'}, exclusive=True)
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['status'], 'pending')
            save_booking_state(path, {'status': 'booked', 'booking_code': '1234567'})
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['booking_code'], '1234567')

    def test_attempt_limit(self):
        gate = QueryGate(120, 2)
        self.assertTrue(gate.take(0))
        self.assertTrue(gate.take(120))
        self.assertFalse(gate.take(99999))

    def test_unknown_and_validation_are_not_no_seat(self):
        for text in ('', '輸入資料有誤，請依下方提示檢查後重新填寫。',
                     '請輸入驗證碼', '系統忙碌，剩餘座位不足',
                     '當日無座票', '訂票成功', '車次 123，剩餘座位 5'):
            self.assertFalse(is_no_seat(text), text)
        self.assertTrue(is_no_seat('訂票失敗：剩餘座位不足'))

    def test_observed_live_no_seat_response(self):
        self.assertTrue(is_no_seat('行程1 的車次均沒有空位，請重新調整查詢條件'))
        self.assertTrue(is_no_seat('系統依您所設定的訂票內容查詢，目前查無可售座位，請您調整訂票內容後再重新查詢！'))

    def test_bootstrap_label_click_and_idempotency(self):
        class Control:
            checked = False
            def is_checked(self): return self.checked
            def get_attribute(self, _): return 'orderType2'
            def set_checked(self, _): raise AssertionError('不得直接點 nested input')
        control = Control()
        class Label:
            clicks = 0
            def count(self): return 1
            def click(self):
                self.clicks += 1
                control.checked = not control.checked
        label = Label()
        class Page:
            def locator(self, selector):
                return control if selector == '#orderType2' else label
        page = Page()
        set_choice(page, '#orderType2', True)
        set_choice(page, '#orderType2', True)
        self.assertTrue(control.checked)
        self.assertEqual(label.clicks, 1)
        set_choice(page, '#orderType2', False)
        self.assertFalse(control.checked)

    def test_learned_message_must_match_exactly(self):
        learned = '本次查詢沒有符合的班次'
        self.assertTrue(is_no_seat(learned, learned))
        self.assertFalse(is_no_seat(learned + '；請輸入驗證碼', learned))
        self.assertFalse(is_no_seat('新狀態', learned))


class PlatformTests(unittest.TestCase):
    def test_state_root_per_platform(self):
        with patch.dict(os.environ, {'XDG_STATE_HOME': '/x/state'}):
            self.assertEqual(tra_helper.state_root(), Path('/x/state/tra-ticket-helper'))
        env = {k: v for k, v in os.environ.items() if k != 'XDG_STATE_HOME'}
        env['LOCALAPPDATA'] = 'C:/Users/u/AppData/Local'
        with patch.dict(os.environ, env, clear=True), patch.object(tra_helper.sys, 'platform', 'win32'):
            self.assertEqual(tra_helper.state_root(), Path('C:/Users/u/AppData/Local/tra-ticket-helper'))
        with patch.dict(os.environ, env, clear=True), patch.object(tra_helper.sys, 'platform', 'linux'):
            self.assertEqual(tra_helper.state_root(), Path.home() / '.local/state/tra-ticket-helper')

    def test_single_instance_blocks_second_copy(self):
        first = tra_helper.single_instance()
        try:
            with self.assertRaises(RuntimeError):
                tra_helper.single_instance()
        finally:
            first.close()
        tra_helper.single_instance().close()

    def test_booking_state_is_utf8(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'r.json'
            save_booking_state(path, {'route': '員林→板橋'})
            self.assertIn('員林→板橋'.encode('utf-8'), path.read_bytes())


if __name__ == '__main__':
    unittest.main()
