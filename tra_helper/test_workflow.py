"""Complete main-loop tests with a fake browser and clock: zero network traffic."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch, Mock
import tra_helper as app


class FakeRequest:
    def __init__(self, path):
        self.url = app.ROOT + path
        self.method = 'POST'
        self.resource_type = 'document'
        self.headers = {}
        self.post_data = None
        self.failure = None


class FakeLocator:
    def __init__(self, page, selector):
        self.page, self.selector = page, selector
    def is_checked(self): return self.page.checked.get(self.selector, False)
    def get_attribute(self, name):
        if name == 'id': return 'route00' if 'selectLoc' in self.selector or self.selector == '#route00' else self.selector.lstrip('#')
        return None
    def count(self):
        if self.selector.startswith('label['): return 0
        if 'selectLoc' in self.selector: return int(self.page.stage == 'available')
        if '#secondVerification:visible' in self.selector: return int(self.page.captcha_visible)
        return 0
    def set_checked(self, value): self.page.checked[self.selector] = value
    def focus(self): self.page.focused += 1
    def is_visible(self): return False
    def fill(self, value): self.page.fields[self.selector] = value
    def press(self, value): pass
    def select_option(self, value): self.page.fields[self.selector] = value
    def all(self): return [FakeLocator(self.page, '#route00')] if self.count() else []
    def locator(self, selector): return FakeLocator(self.page, selector)
    def all_inner_texts(self):
        if self.selector == ':scope > td':
            return ['自強 114 大學生8折', '詳細', '10:30', '11:49', '01 小時 19 分', '轉乘 0 次', '331 元', '166 元', '', '選擇']
        if self.selector == app.ERROR_SELECTOR:
            if self.page.stage == 'verification_rejected':
                return ['輸入資料有誤，請依下方提示檢查後重新填寫。\n\n驗證碼驗證失敗']
            if self.page.stage == 'sold_out':
                return ['輸入資料有誤，請依下方提示檢查後重新填寫。\n\n該區間剩餘座位不足']
            return ['行程1 的車次均沒有空位，請重新調整查詢條件'] if self.page.stage == 'empty' else []
        return []
    def inner_text(self):
        if self.page.stage == 'success': return f'訂票成功！ 訂票代碼 {1234566 + self.page.book_count}'
        return f'2099/09/28 {self.page.origin} 到 {self.page.destination} 票數 X 1 10:00 ~ 18:00 出發'
    def click(self, **kwargs):
        if self.selector == '#queryForm input[type="submit"]':
            if self.page.scenario in ('captcha_query_modal', 'human_query_modal'):
                self.page.captcha_visible = True
                return
            self.page.dispatch(app.SEARCH_PATH)
        elif self.selector == '下一步：選擇票種':
            if self.page.scenario.startswith('captcha_booking') or self.page.scenario == 'human_booking_modal':
                self.page.captcha_visible = True
                return
            self.page.dispatch(app.BOOK_PATH)
        elif self.selector == 'captcha-confirm':
            self.page.confirm_clicks += 1
            assert self.page.captcha_fills[-1] == 'aB07'
            if self.page.scenario == 'captcha_booking_rejected':
                self.page.stage = 'blocked'
                return
            self.page.dispatch(app.SEARCH_PATH if self.page.scenario == 'captcha_query_modal' else app.BOOK_PATH)


class FakePage:
    def __init__(self, clock, directory, scenario):
        self.clock, self.directory, self.scenario = clock, directory, scenario
        self.stage = 'initial'
        self.url = app.QUERY
        self.callbacks = {}
        self.checked = {}
        self.fields = {}
        self.destination = '板橋'
        self.origin = '員林'
        self.requests = []
        self.query_count = 0
        self.book_count = 0
        self.closed = False
        self.guard = None
        self.pending_since = None
        self.captcha_visible = False
        self.captcha_fills = []
        self.confirm_clicks = 0
        self.focused = 0
        self.beeps = 0
        self.human_wait = 0
    def evaluate(self, script):
        if script == app.BEEP_JS: self.beeps += 1
    def on(self, event, callback): self.callbacks[event] = callback
    def set_default_timeout(self, timeout): pass
    def locator(self, selector): return FakeLocator(self, selector)
    def get_by_role(self, role, name, **kwargs): return FakeLocator(self, name)
    def bring_to_front(self): pass
    def goto(self, url, **kwargs):
        self.clock[0] += 0.5
        self.url, self.stage = url, 'form'
        self.captcha_visible = self.scenario == 'captcha_inline'
    def dispatch(self, path):
        request = FakeRequest(path)
        admitted = []
        def abort(code):
            admitted.append(False)
            request.failure = 'net::ERR_BLOCKED_BY_CLIENT'
            self.callbacks['requestfailed'](request)
        route = SimpleNamespace(request=request, abort=abort, continue_=lambda: admitted.append(True))
        self.guard(route)
        if admitted != [True]: return
        self.captcha_visible = False
        self.requests.append((path, self.clock[0]))
        self.clock[0] += 0.5
        status = 200
        if path == app.SEARCH_PATH:
            self.query_count += 1
            self.stage = 'empty' if self.query_count < 3 else 'available'
            if self.scenario == 'limited':
                status, self.stage = 429, 'limited'
        else:
            self.book_count += 1
            if self.scenario == 'booking_failure' or self.scenario == 'second_booking_failure' and self.book_count == 2:
                self.stage = 'failed'
                request.failure = 'net::ERR_CONNECTION_RESET'
                self.callbacks['requestfailed'](request)
                return
            self.stage = 'success'
            if self.scenario == 'sold_out_then_success' and self.book_count == 1:
                self.stage = 'sold_out'
            if self.scenario == 'verification_rejected':
                self.stage = 'verification_rejected'
        self.url = app.ROOT + (app.SEARCH_PATH if path == app.SEARCH_PATH else '/tra-tip-web/tip/tip001/tip115/booking/modify')
        if self.stage == 'sold_out': self.url = app.ROOT + app.BOOK_PATH
        if self.stage == 'verification_rejected':
            self.url = app.QUERY
            status = 302
        response = SimpleNamespace(request=request, status=status, headers={'retry-after': '60'} if status == 429 else {})
        self.callbacks['response'](response)
        self.callbacks['domcontentloaded']()
        if path == app.BOOK_PATH and self.scenario == 'blocked_after_booking':
            self.stage = 'blocked'
            self.dispatch(app.SEARCH_PATH)
        elif path == app.BOOK_PATH and self.scenario == 'captcha_after_booking_post':
            self.stage = 'blocked'
            self.captcha_visible = True
        elif path == app.SEARCH_PATH and self.scenario == 'double_query':
            self.stage = 'blocked'
            self.dispatch(app.SEARCH_PATH)
    def wait_for_timeout(self, milliseconds):
        self.clock[0] += milliseconds / 1000
        if self.scenario.startswith('human') and self.captcha_visible:
            # A person needs about 3 seconds to read, type and press the page's button.
            self.human_wait += milliseconds
            if self.human_wait >= 3000:
                self.human_wait, self.captcha_visible = 0, False
                self.dispatch(app.SEARCH_PATH if self.scenario == 'human_query_modal' else app.BOOK_PATH)
        if self.clock[0] > 100: raise AssertionError('The offline workflow did not terminate')
        if self.stage == 'success':
            receipts = [json.loads(p.read_text(encoding='utf-8')) for p in (self.directory / 'tra-ticket-helper').glob('*.json')]
            if sum(x.get('ui_stage') == 'complete' for x in receipts) >= self.target_total: self.closed = True
        elif self.stage in ('limited', 'failed', 'blocked', 'verification_rejected') or self.scenario == 'captcha_booking_refused' and self.captcha_visible:
            if self.pending_since is None: self.pending_since = self.clock[0]
            elif self.clock[0] - self.pending_since > 20: self.closed = True
    def is_closed(self): return self.closed


class WorkflowTests(unittest.TestCase):
    def run_scenario(self, scenario, captcha=False, target=1, existing=0, destination='板橋', end='16:00', extra=(), origin='員林'):
        with tempfile.TemporaryDirectory() as temp:
            directory, clock = Path(temp), [0.0]
            page = FakePage(clock, directory, scenario)
            page.destination = app.STATIONS[destination][1]
            page.origin = app.STATIONS[origin][1]
            page.expected_bookings = target - existing
            page.target_total = target
            for i in range(existing):
                base = directory / 'tra-ticket-helper' / '20990928-3390-1020.json'
                path = base if i == 0 else base.with_name(f'{base.stem}-order-{i+1}.json')
                app.save_booking_state(path, {'status': 'booked', 'ui_stage': 'complete', 'quantity': 1,
                                              'booking_code': str(7654321 + i)})
            context = SimpleNamespace(new_page=lambda: page,
                route=lambda pattern, handler: setattr(page, 'guard', handler))
            browser = SimpleNamespace(new_context=lambda **kw: context, close=lambda: None)
            runtime = SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kw: browser))
            module = ModuleType('playwright.sync_api')
            module.sync_playwright = lambda: contextlib.nullcontext(runtime)
            snapshot = SimpleNamespace(png=b'fake-cropped-image', length=4,
                                       fill=lambda page, code: page.captcha_fills.append(code))
            client = Mock()
            client.transcribe.return_value = 'aB07'
            if scenario == 'captcha_booking_refused':
                client.transcribe.side_effect = app.captcha_ocr.CaptchaError('模型拒絕，請人工處理。')
            # Run just the mocked OCR worker, not the interactive stdin reader.
            def thread(target, daemon):
                return SimpleNamespace(start=lambda: target() if target.__name__ == 'recognize' else None)
            with patch.dict(sys.modules, {'playwright': ModuleType('playwright'), 'playwright.sync_api': module}), \
                 patch.dict(os.environ, {'XDG_STATE_HOME': temp}), \
                 patch.object(sys, 'argv', ['tra_helper.py', '--date', '2099/09/28', '--target-tickets', str(target), '--from', origin, '--destination', destination, '--end', end] + list(extra) + (['--captcha-ocr'] if captcha else [])), \
                 patch.object(app.getpass, 'getpass', return_value='offline-placeholder'), \
                 patch.object(app, 'single_instance', return_value=Mock()), \
                 patch.object(app, 'finish_unpaid_flow'), \
                 patch.object(app.threading, 'Thread', side_effect=thread), \
                 patch.object(app.captcha_ocr, 'OpenRouterOCR', return_value=client), \
                 patch.object(app.captcha_ocr, 'verification_status', side_effect=(['waiting'] * 8 + ['ready']) if scenario == 'delayed_verification' else lambda page: 'ready'), \
                 patch.object(app.captcha_ocr, 'capture', return_value=snapshot), \
                 patch.object(app.captcha_ocr, 'confirmation_button', return_value=FakeLocator(page, 'captcha-confirm')), \
                 patch.object(app.time, 'monotonic', side_effect=lambda: clock[0]), \
                 patch.object(app, 'notify') as notice, \
                 contextlib.redirect_stdout(io.StringIO()):
                app.main()
            files = list((directory / 'tra-ticket-helper').glob('*.json'))
            saved = json.loads(files[0].read_text(encoding='utf-8')) if files else None
            self.last_saved = [json.loads(path.read_text(encoding='utf-8')) for path in files]
            self.last_filenames = [path.name for path in files]
            self.last_archived = [json.loads(path.read_text(encoding='utf-8')) for path in directory.rglob('archive/*.json')]
            self.last_page, self.last_ocr = page, client
            return page.requests, saved, notice.call_args_list

    def test_yuanlin_banqiao_route_and_extended_window_are_used_for_two_tickets(self):
        requests, _, _ = self.run_scenario('success', target=2, end='18:00')
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 2)
        self.assertEqual(self.last_page.fields['#startStation1'], '3390-員林')
        self.assertEqual(self.last_page.fields['#endStation1'], '1020-板橋')
        self.assertEqual(self.last_page.fields['#endTime1'], '18:00')
        self.assertTrue(all(x['route'] == '員林→板橋' for x in self.last_saved))
        self.assertTrue(all('-3390-1020' in name for name in self.last_filenames))

    def test_train_no_books_only_the_requested_train(self):
        requests, saved, _ = self.run_scenario('success', extra=['--train-no', '114'])
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 1)
        self.assertEqual(saved['candidate']['train_no'], '114')

    def test_train_no_keeps_polling_when_requested_train_is_absent(self):
        requests, saved, _ = self.run_scenario('success', extra=['--train-no', '999', '--max-attempts', '5'])
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 0)
        self.assertEqual(sum(path == app.SEARCH_PATH for path, _ in requests), 5)
        self.assertIsNone(saved)

    def test_invalid_train_no_is_rejected(self):
        with patch.object(sys, 'argv', ['tra_helper.py', '--date', '2099/09/28', '--train-no', '自強']), \
             patch('sys.stderr'), self.assertRaises(SystemExit):
            app.main()

    def test_changhua_to_douliu_route_uses_both_station_codes(self):
        requests, saved, _ = self.run_scenario('success', origin='彰化', destination='斗六')
        self.assertEqual(saved['status'], 'booked')
        self.assertEqual(self.last_page.fields['#startStation1'], '3360-彰化')
        self.assertEqual(self.last_page.fields['#endStation1'], '3470-斗六')
        self.assertEqual(saved['route'], '彰化→斗六')
        self.assertTrue(all('-3360-3470' in name for name in self.last_filenames))

    def test_same_origin_and_destination_is_rejected(self):
        with patch.object(sys, 'argv', ['tra_helper.py', '--date', '2099/09/28', '--from', '彰化', '--to', '彰化']), \
             patch('sys.stderr'), self.assertRaises(SystemExit):
            app.main()

    def test_more_than_two_tickets_is_rejected(self):
        with patch.object(sys, 'argv', ['tra_helper.py', '--date', '2099/09/28', '--target-tickets', '3']), \
             patch('sys.stderr'), self.assertRaises(SystemExit):
            app.main()

    def test_two_tickets_persist_separately_and_stop_exactly_at_target(self):
        requests, _, _ = self.run_scenario('success', target=2)
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 2)
        self.assertEqual(len(self.last_saved), 2)
        self.assertEqual(len({x['booking_code'] for x in self.last_saved}), 2)
        self.assertTrue(all(x['ui_stage'] == 'complete' for x in self.last_saved))
        queries = [at for path, at in requests if path == app.SEARCH_PATH]
        self.assertTrue(all(b-a >= 10 for a,b in zip(queries, queries[1:])))

    def test_resume_counts_existing_tickets_toward_total(self):
        requests, _, _ = self.run_scenario('success', target=2, existing=1)
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 1)
        self.assertEqual(len(self.last_saved), 2)

    def test_unknown_second_booking_stops_two_ticket_run(self):
        requests, _, _ = self.run_scenario('second_booking_failure', target=2)
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 2)
        self.assertEqual(sorted(x['status'] for x in self.last_saved), ['booked', 'pending'])

    def test_empty_empty_available_books_once_at_ten_second_intervals(self):
        requests, saved, _ = self.run_scenario('success')
        queries = [at for path, at in requests if path == app.SEARCH_PATH]
        books = [at for path, at in requests if path == app.BOOK_PATH]
        self.assertEqual(len(queries), 3)
        self.assertTrue(all(10 <= b-a < 12 for a,b in zip(queries, queries[1:])), queries)
        self.assertEqual(len(books), 1)
        self.assertLess(books[0] - queries[-1], 2, 'Do not add artificial booking delays')
        self.assertEqual(saved['status'], 'booked')
        self.assertEqual(saved['booking_code'], '1234567')
        self.assertEqual(saved['ui_stage'], 'complete')
        self.assertEqual(saved['payment_method'], 'ONSITE')
        self.assertNotIn('offline-placeholder', json.dumps(saved))

    def test_429_stops_without_retries_or_booking(self):
        requests, saved, notice = self.run_scenario('limited')
        self.assertEqual(len(requests), 1)
        self.assertIsNone(saved)
        self.assertTrue(any('429' in str(call) and '60' in str(call) for call in notice))

    def test_lost_booking_response_does_not_resubmit(self):
        requests, saved, notice = self.run_scenario('booking_failure')
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 1)
        self.assertEqual(saved['status'], 'pending')
        self.assertEqual(requests[-1][0], app.BOOK_PATH)
        self.assertTrue(any('net::ERR_CONNECTION_RESET' in str(call) for call in notice))

    def test_query_after_pending_booking_is_reported_as_local_block(self):
        requests, saved, notice = self.run_scenario('blocked_after_booking')
        self.assertEqual(saved['status'], 'pending')
        self.assertEqual(requests[-1][0], app.BOOK_PATH)
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 1)
        self.assertTrue(any('本機攔截' in str(call) and '已送過訂位' in str(call) for call in notice))
        self.assertFalse(any('網路失敗' in str(call) for call in notice))

    def test_fast_duplicate_query_is_reported_as_local_block(self):
        requests, saved, notice = self.run_scenario('double_query')
        self.assertEqual(len(requests), 1)
        self.assertIsNone(saved)
        self.assertTrue(any('本機攔截' in str(call) and '查詢間隔' in str(call) for call in notice))
        self.assertFalse(any('網路失敗' in str(call) for call in notice))

    def test_inline_captcha_and_query_modal_continue_to_one_booking(self):
        for scenario in ('captcha_inline', 'captcha_query_modal'):
            with self.subTest(scenario=scenario):
                requests, saved, _ = self.run_scenario(scenario, captcha=True)
                self.assertEqual(saved['status'], 'booked')
                self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 1)
                self.assertEqual(self.last_page.captcha_fills, ['aB07'] * 3)
                self.assertEqual(self.last_ocr.transcribe.call_count, 3)

    def test_human_solved_query_captcha_resumes_without_typing_c(self):
        requests, saved, notice = self.run_scenario('human_query_modal')
        self.assertEqual(saved['status'], 'booked')
        self.assertEqual(sum(path == app.SEARCH_PATH for path, _ in requests), 3)
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 1)
        self.assertEqual(self.last_page.beeps, 3)
        self.assertFalse(any('手動查詢' in str(call) for call in notice))

    def test_human_solved_booking_captcha_books_once_and_finishes(self):
        requests, saved, notice = self.run_scenario('human_booking_modal')
        self.assertEqual(saved['status'], 'booked')
        self.assertEqual(saved['ui_stage'], 'complete')
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 1)
        self.assertEqual(self.last_page.beeps, 1)
        self.assertFalse(any('手動訂位' in str(call) for call in notice))

    def test_captcha_appearing_after_booking_click_is_filled_and_submitted_once(self):
        requests, saved, _ = self.run_scenario('captcha_booking_modal', captcha=True)
        self.assertEqual(saved['status'], 'booked')
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 1)
        self.assertEqual(self.last_page.captcha_fills, ['aB07'])
        self.assertEqual(self.last_page.confirm_clicks, 1)

    def test_refusal_and_rejected_captcha_do_not_retry_or_create_pending_booking(self):
        for scenario in ('captcha_booking_refused', 'captcha_booking_rejected'):
            with self.subTest(scenario=scenario):
                requests, saved, notice = self.run_scenario(scenario, captcha=True)
                self.assertIsNone(saved)
                self.assertFalse(any(path == app.BOOK_PATH for path, _ in requests))
                self.assertEqual(self.last_ocr.transcribe.call_count, 1)
                self.assertLessEqual(self.last_page.confirm_clicks, 1)
                self.assertTrue(any('人工處理' in str(call) for call in notice))

    def test_captcha_after_booking_post_keeps_pending_and_never_resubmits(self):
        requests, saved, _ = self.run_scenario('captcha_after_booking_post', captcha=True)
        self.assertEqual(saved['status'], 'pending')
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 1)
        self.last_ocr.transcribe.assert_not_called()
        self.assertEqual(self.last_page.confirm_clicks, 0)

    def test_booking_waits_for_background_verification_before_dispatch(self):
        requests, saved, _ = self.run_scenario('delayed_verification')
        query_at = [at for path, at in requests if path == app.SEARCH_PATH][-1]
        book_at = [at for path, at in requests if path == app.BOOK_PATH]
        self.assertEqual(len(book_at), 1)
        self.assertGreaterEqual(book_at[0] - query_at, 2)
        self.assertEqual(saved['status'], 'booked')

    def test_explicit_sold_out_rejection_is_archived_before_next_query(self):
        requests, saved, _ = self.run_scenario('sold_out_then_success')
        books = [i for i, (path, _) in enumerate(requests) if path == app.BOOK_PATH]
        self.assertEqual(len(books), 2)
        self.assertEqual(requests[books[0] + 1][0], app.SEARCH_PATH)
        self.assertEqual(saved['status'], 'booked')
        self.assertEqual(len(self.last_archived), 1)
        self.assertEqual(self.last_archived[0]['status'], 'rejected_sold_out')

    def test_explicit_verification_failure_is_not_booked_or_left_pending(self):
        requests, saved, notice = self.run_scenario('verification_rejected')
        self.assertIsNone(saved)
        self.assertEqual(sum(path == app.BOOK_PATH for path, _ in requests), 1)
        self.assertEqual(self.last_archived[0]['status'], 'rejected_verification')
        self.assertTrue(any('驗證碼驗證失敗' in str(call) for call in notice))
        self.assertFalse(any('訂票成功' in str(call) for call in notice))


if __name__ == '__main__':
    unittest.main()
