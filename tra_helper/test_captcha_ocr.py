"""OCR transport and DOM tests. API responses are mocked; no paid calls or real bookings."""
import base64
import io
import json
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

import captcha_ocr as ocr


PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6VvQAAAAASUVORK5CYII=')


class APITests(unittest.TestCase):
    def call(self, message, finish='stop', length=4):
        response = {'choices': [{'finish_reason': finish, 'message': message}]}
        opener = Mock()
        opener.open.return_value = io.BytesIO(json.dumps(response).encode())
        with patch.object(ocr, 'build_opener', return_value=opener):
            result = ocr.OpenRouterOCR('test-secret').transcribe(PNG, length)
        return result, opener.open.call_args

    def test_payload_contains_only_cropped_image_and_returns_case_unchanged(self):
        result, call = self.call({'content': '{"code":"aB07"}'})
        self.assertEqual(result, 'aB07')
        request = call.args[0]
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, 'https://openrouter.ai/api/v1/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer test-secret')
        self.assertEqual(payload['provider'], {'allow_fallbacks': False})
        content = payload['messages'][0]['content']
        self.assertIn('CAPTCHA', content[0]['text'])
        self.assertEqual(base64.b64decode(content[1]['image_url']['url'].split(',')[1]), PNG)
        self.assertNotIn('test-secret', request.data.decode())

    def test_refusal_truncation_uncertainty_and_wrong_formats_do_not_produce_a_code(self):
        for message, finish in [
            ({'content': '{"code":"Ab12"}', 'refusal': 'No'}, 'stop'),
            ({'content': '{"code":"Ab12"}'}, 'length'),
            ({'content': '{"code":null}'}, 'stop'),
            ({'content': 'Sorry, I cannot help.'}, 'stop'),
            ({'content': '{"code":"Ａb12"}'}, 'stop'),
            ({'content': '{"code":"Ab1"}'}, 'stop'),
            ({'content': '{"code":"Ab 12"}'}, 'stop'),
            ({'content': '```json\n{"code":"Ab12"}\n```'}, 'stop'),
        ]:
            with self.subTest(message=message, finish=finish), self.assertRaises(ocr.CaptchaError):
                self.call(message, finish)

    def test_api_errors_and_timeouts_are_not_retried_or_leaked(self):
        for error in [HTTPError('https://openrouter.ai', 429, 'private-body', {}, None),
                      URLError('test-secret'), TimeoutError('test-secret')]:
            opener = Mock()
            opener.open.side_effect = error
            with patch.object(ocr, 'build_opener', return_value=opener):
                with self.assertRaises(ocr.CaptchaError) as caught:
                    ocr.OpenRouterOCR('test-secret').transcribe(PNG)
            self.assertEqual(opener.open.call_count, 1)
            self.assertNotIn('test-secret', str(caught.exception))
            self.assertNotIn('private-body', str(caught.exception))

    def test_invalid_image_never_calls_api(self):
        with patch.object(ocr, 'build_opener') as opener, self.assertRaises(ocr.CaptchaError):
            ocr.OpenRouterOCR('test-secret').transcribe(b'not-an-image')
        opener.assert_not_called()


class BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest('Install playwright for local Chromium DOM tests')
        cls.runtime = sync_playwright().start()
        try:
            cls.browser = cls.runtime.chromium.launch(headless=True)
        except Exception:
            cls.runtime.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.runtime.stop()

    def setUp(self):
        self.page = self.browser.new_page()
        self.page.route('**/*', lambda route: route.abort())
        data = base64.b64encode(PNG).decode()
        self.html = (f'<div id="secondVerification"><img id="captchaImg" width="100" height="30" '
                     f'src="data:image/png;base64,{data}"><input id="verifyCode" maxlength="4">'
                     '<button onclick="window.sent = document.querySelector(\'#verifyCode\').value">確認</button></div>')
        self.page.set_content(self.html)

    def tearDown(self):
        self.page.close()

    def test_capture_fill_and_confirm_on_local_page(self):
        snapshot = ocr.capture(self.page)
        self.assertEqual(snapshot.length, 4)
        snapshot.fill(self.page, 'aB07')
        ocr.confirmation_button(self.page).click()
        self.assertEqual(self.page.evaluate('window.sent'), 'aB07')

    def test_refreshed_image_does_not_receive_stale_answer(self):
        snapshot = ocr.capture(self.page)
        self.page.locator('#captchaImg').evaluate('''async el => {
            const c=document.createElement('canvas'); c.width=1; c.height=1;
            c.getContext('2d').fillRect(0,0,1,1); el.src=c.toDataURL(); await el.decode();
        }''')
        with self.assertRaises(ocr.CaptchaError):
            snapshot.fill(self.page, 'Ab12')
        self.assertEqual(self.page.locator('#verifyCode').input_value(), '')

    def test_layout_and_sticky_overlay_do_not_change_the_captured_bitmap(self):
        snapshot = ocr.capture(self.page)
        self.page.locator('#captchaImg').evaluate("el => {el.style.filter='invert(1)';el.style.marginTop='200px';}")
        self.page.evaluate("() => {const div=document.createElement('div');div.style='position:fixed;inset:0;background:red;pointer-events:none';document.body.append(div);}")
        self.assertEqual(ocr.image_png(self.page.locator('#captchaImg')), snapshot.png)
        snapshot.fill(self.page, 'Ab12')
        self.assertEqual(self.page.locator('#verifyCode').input_value(), 'Ab12')

    def test_replaced_dom_and_user_input_are_preserved(self):
        snapshot = ocr.capture(self.page)
        self.page.set_content(self.html)
        with self.assertRaises(ocr.CaptchaError):
            snapshot.fill(self.page, 'Ab12')
        snapshot = ocr.capture(self.page)
        self.page.locator('#verifyCode').fill('USER')
        with self.assertRaises(ocr.CaptchaError):
            snapshot.fill(self.page, 'Ab12')
        self.assertEqual(self.page.locator('#verifyCode').input_value(), 'USER')

    def test_multiple_images_or_buttons_require_explicit_selector(self):
        self.page.locator('#captchaImg').evaluate('el => el.after(el.cloneNode())')
        with self.assertRaises(ocr.CaptchaError):
            ocr.capture(self.page)
        self.page.set_content(self.html)
        self.page.locator('button').evaluate('el => el.after(el.cloneNode(true))')
        with self.assertRaises(ocr.CaptchaError):
            ocr.confirmation_button(self.page)

    def test_interactive_challenge_is_not_sent_to_ocr(self):
        self.page.evaluate("() => {const f=document.createElement('iframe'); f.src='https://invalid.test/bframe'; document.body.append(f);}")
        with self.assertRaises(ocr.CaptchaError):
            ocr.capture(self.page)

    def test_background_verification_must_finish_before_booking(self):
        self.page.set_content('<div id="recaptchaDiv"><div id="secondVerification" hidden></div></div><input id="action-token" type="hidden">')
        self.assertEqual(ocr.verification_status(self.page), 'waiting')
        self.page.locator('#action-token').evaluate("e => e.value = 'test-token'")
        self.assertEqual(ocr.verification_status(self.page), 'waiting')
        self.page.locator('#secondVerification').evaluate('e => e.remove()')
        self.assertEqual(ocr.verification_status(self.page), 'ready')

    def test_live_site_image_id_and_delayed_image_loading(self):
        self.page.set_content('<div id="recaptchaDiv">' + self.html.replace('captchaImg', 'codeimg') + '</div>')
        self.assertEqual(ocr.verification_status(self.page), 'image')
        self.assertEqual(ocr.capture(self.page).length, 4)
        self.page.locator('#codeimg').evaluate("e => e.removeAttribute('src')")
        self.assertEqual(ocr.verification_status(self.page), 'waiting')


if __name__ == '__main__':
    unittest.main()
