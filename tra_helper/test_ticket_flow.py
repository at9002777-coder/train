"""Observed fare/onsite collection flow against local HTML; never contacts TRA."""
import unittest
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs
import tra_helper as app


class TicketFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest('Install playwright for local browser tests')
        cls.runtime = sync_playwright().start()
        cls.browser = cls.runtime.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.runtime.stop()

    def setUp(self):
        self.page = self.browser.new_page()
        self.requests = []
        self.stages = []
        self.pages = {
            app.MODIFY_PATH: f'''<p>訂票成功！ 訂票代碼 1234567</p>
                <form id="order" method="post" action="{app.TICKET_UPDATE_PATH}">
                <select name="orderMap['0'].ticketList[0].ticketTypeCode">
                <option value="1">全票</option><option value="2" selected>孩童</option></select>
                <button>下一步</button></form>''',
            app.DISCOUNT_PATH: f'''<p>訂票代碼 1234567 全票</p>
                <form id="order" method="post" action="{app.DISCOUNT_UPDATE_PATH}">
                <select id="paymentMethod" name="paymentMethod">
                <option value="ONLINE">網路付款</option><option value="ONSITE">車站窗口/超商 付款</option></select>
                <button>下一步：付款/取票資訊</button></form>''',
            app.RESULT_PATH: '<p>訂票代碼 1234567 您尚未付款! 全票 331元 3車42號</p>',
        }

        test = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                path = urlsplit(self.path).path
                body = self.rfile.read(int(self.headers.get('Content-Length', '0'))).decode()
                test.requests.append((path, parse_qs(body)))
                target = {app.TICKET_UPDATE_PATH: app.DISCOUNT_PATH,
                          app.DISCOUNT_UPDATE_PATH: app.RESULT_PATH}.get(path)
                if not target:
                    self.send_error(404)
                    return
                self.send_response(303)
                self.send_header('Location', target)
                self.end_headers()

            def do_GET(self):
                path = urlsplit(self.path).path
                if path not in test.pages:
                    self.send_error(404)
                    return
                body = test.pages[path].encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.page.route('**/*', lambda route: route.continue_()
                        if urlsplit(route.request.url).hostname == '127.0.0.1' else route.abort())
        self.page.goto(f'http://127.0.0.1:{self.server.server_port}' + app.MODIFY_PATH)

    def tearDown(self):
        self.page.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def run_flow(self):
        app.finish_unpaid_flow(self.page, '1234567', lambda path, stage: self.stages.append((path, stage)))

    def test_selects_one_adult_and_onsite_then_stops_at_unpaid_result(self):
        self.run_flow()
        self.assertEqual(urlsplit(self.page.url).path, app.RESULT_PATH)
        self.assertEqual(self.requests, [
            (app.TICKET_UPDATE_PATH, {"orderMap['0'].ticketList[0].ticketTypeCode": ['1']}),
            (app.DISCOUNT_UPDATE_PATH, {'paymentMethod': ['ONSITE']}),
        ])
        self.assertEqual([stage for _, stage in self.stages], ['ticket_type_pending', 'onsite_method_pending'])
        self.run_flow()
        self.assertEqual(len(self.requests), 2, 'An already complete flow must not submit again')

    def test_wrong_booking_code_or_unexpected_addon_controls_never_submit(self):
        with self.assertRaises(RuntimeError):
            app.finish_unpaid_flow(self.page, '7654321', lambda *_: None)
        self.page.locator('form').evaluate('el => el.append(document.createElement("select"))')
        with self.assertRaises(RuntimeError):
            self.run_flow()
        self.assertEqual(self.requests, [])

    def test_unexpected_form_action_is_not_clicked(self):
        self.page.locator('form').evaluate('el => el.action = "/charge-card"')
        with self.assertRaises(RuntimeError):
            self.run_flow()
        self.assertEqual(self.requests, [])

    def test_final_page_must_confirm_unpaid_status(self):
        self.pages[app.RESULT_PATH] = '<p>訂票代碼 1234567 全票 系統忙碌</p>'
        with self.assertRaises(RuntimeError):
            self.run_flow()
        self.assertEqual(len(self.requests), 2)


if __name__ == '__main__':
    unittest.main()
