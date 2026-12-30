#!/usr/bin/env python3
"""台鐵自動查詢／逐張訂票；可設定總張數，結果不明即停止。"""
import argparse
import getpass
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit, parse_qsl
from zoneinfo import ZoneInfo
import captcha_ocr

ROOT = 'https://www.trc.com.tw'
QUERY_PATH = '/tra-tip-web/tip/tip001/tip123/query'
SEARCH_PATH = '/tra-tip-web/tip/tip001/tip123/queryTrain'
BOOK_PATH = '/tra-tip-web/tip/tip001/tip123/bookingTicket'
MODIFY_PATH = '/tra-tip-web/tip/tip001/tip115/booking/modify'
TICKET_UPDATE_PATH = '/tra-tip-web/tip/tip001/tip115/booking/updateTicket'
DISCOUNT_PATH = '/tra-tip-web/tip/tip001/tip115/booking/discount'
DISCOUNT_UPDATE_PATH = '/tra-tip-web/tip/tip001/tip115/booking/updateDiscount'
RESULT_PATH = '/tra-tip-web/tip/tip001/tip115/showResult'
QUERY = ROOT + QUERY_PATH
HOSTS = {'www.trc.com.tw', 'www.railway.gov.tw'}
TYPES = {'3000': '11', 'taroko': '1', 'puyuma': '2',
         'tzechiang': '3', 'chukuang': '4', 'fuhsing': '5'}
# 台鐵現行站碼與官網車站名稱；要新增車站，在這裡加一行即可。
STATIONS = {'員林': ('3390', '員林'), '彰化': ('3360', '彰化'),
            '板橋': ('1020', '板橋'), '斗六': ('3470', '斗六')}
ORIGIN = STATIONS['員林']  # 預設出發站
DESTINATIONS = STATIONS
MAX_TICKETS = 2
# Only inspect a visible error box, NEVER the whole page for no-seat phrases.
ERROR_SELECTOR = '#errorDiv:visible, .info-error:visible, #alertInfo:visible, .search-trip-mag:visible'
NO_SEAT = re.compile(r'剩餘座位不足|已無剩餘座位|沒有剩餘座位|查無符合條件[的之]?列車|行程1 的車次均沒有空位|目前查無可售座位')
# Three short beeps in the page itself, so the alert is audible even when the terminal bell is muted.
BEEP_JS = '''() => { try {
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    [0, 0.25, 0.5].forEach(t => {
        const osc = ctx.createOscillator(), gain = ctx.createGain();
        osc.frequency.value = 880; gain.gain.value = 0.2;
        osc.connect(gain); gain.connect(ctx.destination);
        osc.start(ctx.currentTime + t); osc.stop(ctx.currentTime + t + 0.15);
    });
} catch (e) {} }'''
DANGER = re.compile(r'驗證|過於頻繁|過於頻密|稍後再試|系統忙碌|連線|逾時|停權|身分|身份|證號|必填')


def normalized(text):
    return re.sub(r'\s+', ' ', text).strip()


def is_no_seat(text, learned=None):
    text = normalized(text)
    if not text or DANGER.search(text):
        return False
    return text == learned if learned is not None else bool(NO_SEAT.search(text))


def is_confirmed_booking_sold_out(text):
    # Exact server rejection observed live and independently checked in order history.
    return normalized(text) in {
        '該區間剩餘座位不足',
        '輸入資料有誤，請依下方提示檢查後重新填寫。 該區間剩餘座位不足',
    }


def is_confirmed_verification_failure(text):
    return normalized(text) in {
        '驗證碼驗證失敗',
        '輸入資料有誤，請依下方提示檢查後重新填寫。 驗證碼驗證失敗',
    }


def set_choice(page, selector, desired=True):
    """Bootstrap button labels must be clicked instead of their nested inputs."""
    control = page.locator(selector)
    if control.is_checked() == desired:
        return
    cid = control.get_attribute('id')
    label = page.locator(f'label[for="{cid}"]') if cid else None
    if label is not None and label.count() == 1:
        label.click()
    else:
        control.set_checked(desired)
    if control.is_checked() != desired:
        raise RuntimeError('選項未成功切換，停止自動操作')


def candidate_from_cells(cells, start, end):
    if len(cells) != 10:
        return None
    cells = [normalized(c) for c in cells]
    if not re.fullmatch(r'\d{2}:\d{2}', cells[2]):
        return None
    if not start <= cells[2] <= end or not re.fullmatch(r'轉乘\s*0\s*次', cells[5]):
        return None
    # Standard reserved-seat train types only; no business cabin or transfers.
    match = re.search(r'(自強(?:\(3000\))?|普悠瑪|太魯閣|莒光|復興)\s+(\d+)', cells[0])
    if not match or '騰雲' in cells[0]:
        return None
    fare = re.fullmatch(r'([\d,]+)\s*元', cells[6])
    if not fare:
        return None
    return {'train_type': match[1], 'train_no': match[2], 'departure': cells[2],
            'arrival': cells[3], 'fare': int(fare[1].replace(',', ''))}


def success_code(text):
    if '訂票成功' not in text:
        return None
    match = re.search(r'訂票代碼\s*(\d{6,12})(?!\d)', text)
    return match[1] if match else None


def matches_journey(text, date, destination, origin=ORIGIN[1]):
    compact = re.sub(r'[^0-9A-Za-z/:\u4e00-\u9fff]', '', text).replace('臺', '台')
    destination = destination.replace('臺', '台')
    return (any(v in compact for v in (f'{date}{origin}到{destination}', f'{date}{origin}{destination}'))
            and bool(re.search(r'票數\s*[Xx×]\s*1(?!\d)', text)))


def finish_unpaid_flow(page, code, before_submit):
    """Complete the observed adult-ticket / onsite-payment flow without paying."""
    def check(expected_path):
        if urlsplit(page.url).path != expected_path:
            raise RuntimeError('票種流程頁面與實測結構不同')
        text = page.locator('body').inner_text()
        if not re.search(r'訂票代碼\s*' + re.escape(code) + r'(?!\d)', text):
            raise RuntimeError('票種流程訂票代碼不一致')
        if normalized(' '.join(page.locator(ERROR_SELECTOR).all_inner_texts())):
            raise RuntimeError('票種流程出現錯誤訊息')
        return text

    if urlsplit(page.url).path == RESULT_PATH:
        text = check(RESULT_PATH)
        if '您尚未付款' not in text or '全票' not in text:
            raise RuntimeError('最終頁未確認全票與未付款狀態')
        return
    check(MODIFY_PATH)
    form = page.locator('form#order')
    if urlsplit(form.get_attribute('action') or '').path != TICKET_UPDATE_PATH:
        raise RuntimeError('票種送出介面與實測結構不同')
    fare = form.locator('select[name$="ticketTypeCode"]')
    if fare.count() != 1 or form.locator('select').count() != 1:
        raise RuntimeError('票種或加購欄位與單張全票流程不同，請手動確認')
    fare.select_option(label='全票')
    before_submit(TICKET_UPDATE_PATH, 'ticket_type_pending')
    form.get_by_role('button', name='下一步', exact=True).click(timeout=15000)
    page.wait_for_url('**' + DISCOUNT_PATH, wait_until='domcontentloaded', timeout=15000)
    check(DISCOUNT_PATH)
    form = page.locator('form#order')
    if urlsplit(form.get_attribute('action') or '').path != DISCOUNT_UPDATE_PATH:
        raise RuntimeError('付款方式介面與實測結構不同')
    page.locator('#paymentMethod').select_option('ONSITE')
    before_submit(DISCOUNT_UPDATE_PATH, 'onsite_method_pending')
    form.get_by_role('button', name='下一步：付款/取票資訊', exact=True).click(timeout=15000)
    page.wait_for_url('**' + RESULT_PATH, wait_until='domcontentloaded', timeout=15000)
    text = check(RESULT_PATH)
    if '您尚未付款' not in text or '全票' not in text:
        raise RuntimeError('最終頁未確認全票與未付款狀態')


def save_booking_state(path, payload, exclusive=False):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    if exclusive:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    else:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.booking-')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)


def booking_progress(base, target):
    """Count durable, completed single-ticket receipts; never skip unresolved orders."""
    paths = ([base] if base.exists() else []) + sorted(base.parent.glob(base.stem + '-order-*.json'))
    codes = set()
    for path in paths:
        data = json.loads(path.read_text(encoding='utf-8'))
        if (data.get('status') != 'booked' or data.get('ui_stage') != 'complete'
                or data.get('quantity') != 1 or not data.get('booking_code')):
            raise RuntimeError(f'有尚未確認完成的訂位，請先查官網紀錄：{path}')
        if data['booking_code'] in codes:
            raise RuntimeError('訂位紀錄有重複代碼，停止並請核對')
        codes.add(data['booking_code'])
    if len(codes) >= target:
        return len(codes), None
    index = 1
    while True:
        candidate = base if index == 1 else base.with_name(f'{base.stem}-order-{index}.json')
        if not candidate.exists():
            return len(codes), candidate
        index += 1


class QueryGate:
    """Per-process outbound query POST gate; timestamps track actual dispatches."""
    def __init__(self, interval, limit):
        self.interval = interval
        self.limit = limit
        self.last = float('-inf')
        self.count = 0

    def remaining(self, now):
        return max(0, self.last + self.interval - now)

    def take(self, now):
        if (self.limit > 0 and self.count >= self.limit) or self.remaining(now) > 0:
            return False
        self.last = now
        self.count += 1
        return True


def notify(message):
    print('\a' + message, flush=True)
    if shutil.which('notify-send'):
        subprocess.Popen(['notify-send', '台鐵查票助手', message],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def state_root():
    """Per-user private state directory; XDG_STATE_HOME wins on every platform."""
    if os.environ.get('XDG_STATE_HOME'):
        base = Path(os.environ['XDG_STATE_HOME'])
    elif sys.platform == 'win32':
        base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
    else:
        base = Path.home() / '.local/state'
    return base / 'tra-ticket-helper'


def single_instance():
    # The OS releases both lock kinds automatically when the process exits, even after crashes.
    user = os.getuid() if hasattr(os, 'getuid') else re.sub(r'[^0-9A-Za-z_-]', '_', getpass.getuser())
    path = Path(tempfile.gettempdir()) / f'tra-poller-{user}.lock'
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    handle = os.fdopen(fd, 'r+')
    try:
        if sys.platform == 'win32':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):  # Windows reports a held lock as EACCES
        handle.close()
        raise RuntimeError('已有一份助手在執行，請先關閉它。')
    return handle


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--date', default='2026/09/28')
    ap.add_argument('--start', default='10:00')
    ap.add_argument('--end', default='16:00')
    ap.add_argument('--from', dest='origin', choices=STATIONS, default='員林', help='出發站')
    ap.add_argument('--to', '--destination', dest='destination', choices=STATIONS, default='板橋', help='抵達站')
    ap.add_argument('--allow-seat-change', action=argparse.BooleanOptionalAction, default=True)
    ap.add_argument('--types', default=','.join(TYPES))
    ap.add_argument('--train-no', default='', help='只訂指定車次，多個用逗號分隔，例如 152,156；省略表示時段內任一班')
    ap.add_argument('--interval', type=int, default=10, help='查詢 POST 最小間隔秒數，至少 10；網頁耗時可能使實際間隔更長')
    ap.add_argument('--max-attempts', type=int, default=0, help='最多查詢次數；0 表示持續到成功、錯誤、手動停止或乘車時段結束')
    ap.add_argument('--target-tickets', type=int, default=1, help=f'此日期路線累計訂位上限 1～{MAX_TICKETS} 張，每次訂 1 張，包含已保存的完成紀錄')
    ap.add_argument('--browser', default=shutil.which('chromium'), help='Arch 可用 /usr/bin/chromium')
    ap.add_argument('--channel', help='也可用 chrome 或 msedge')
    ap.add_argument('--debug-port', type=int, default=0, help='本機 Chromium 偵錯埠；0 關閉，供現場監看')
    ap.add_argument('--ocr-diagnostics', type=Path, help='僅偵錯：保存驗證碼圖片及辨識答案到指定本機資料夾')
    ap.add_argument('--passport', action='store_true')
    ap.add_argument('--auto-book', action=argparse.BooleanOptionalAction, default=True, help='有符合條件的車次時訂一張，預設開啟')
    ap.add_argument('--captcha-ocr', action='store_true', help='使用 OpenRouter 辨識英數字圖片驗證碼')
    ap.add_argument('--captcha-model', default=os.environ.get('TRA_CAPTCHA_MODEL', captcha_ocr.DEFAULT_MODEL))
    ap.add_argument('--captcha-input-selector', default=captcha_ocr.INPUT_SELECTOR)
    ap.add_argument('--captcha-image-selector', default=captcha_ocr.IMAGE_SELECTOR)
    ap.add_argument('--captcha-submit-selector', help='驗證彈窗內的確認按鈕 CSS selector')
    ap.add_argument('--captcha-length', type=int, default=0, help='固定字數；0 使用欄位 maxlength 或 4～8 碼')
    ap.add_argument('--captcha-timeout', type=int, default=20, help='單次辨識秒數上限，不自動重試')
    args = ap.parse_args()
    if args.interval < 10 or args.max_attempts < 0:
        ap.error('interval 至少 10；max-attempts 必須大於或等於 0')
    if not 1 <= args.target_tickets <= MAX_TICKETS:
        ap.error(f'target-tickets 必須介於 1～{MAX_TICKETS}')
    if not 0 <= args.captcha_length <= 12 or not 1 <= args.captcha_timeout <= 60:
        ap.error('captcha-length 必須介於 0～12；captcha-timeout 必須介於 1～60')
    if args.debug_port and not 1024 <= args.debug_port <= 65535:
        ap.error('debug-port 必須是 0 或介於 1024～65535')
    selected = args.types.split(',')
    wanted_trains = {t.strip() for t in args.train_no.split(',') if t.strip()}
    if any(not re.fullmatch(r'\d{1,4}', t) for t in wanted_trains):
        ap.error('--train-no 只能填車次號碼，多個用逗號分隔，例如 152,156')
    if any(t not in TYPES for t in selected):
        ap.error('車種：' + ','.join(TYPES))
    try:
        date = datetime.strptime(args.date, '%Y/%m/%d').date()
        start = datetime.strptime(args.start, '%H:%M').time()
        end = datetime.strptime(args.end, '%H:%M').time()
        if start >= end or start.minute not in (0, 30) or end.minute not in (0, 30):
            raise ValueError()
    except ValueError:
        ap.error('日期 YYYY/MM/DD；時段 HH:MM，整點或半點且結束晚於開始')
    deadline = datetime.combine(date, end, ZoneInfo('Asia/Taipei'))
    if datetime.now(ZoneInfo('Asia/Taipei')) >= deadline:
        ap.error('乘車時段已過期')
    if args.origin == args.destination:
        ap.error('出發站與抵達站不能相同')
    origin_code, origin_name = STATIONS[args.origin]
    destination_code, destination_name = STATIONS[args.destination]
    route_name = f'{origin_name}→{destination_name}'
    booking_base = state_root() / (date.strftime('%Y%m%d') + f'-{origin_code}-{destination_code}.json')
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        # Show the real cause: an installed package can still fail to load (e.g. a missing Windows DLL).
        ap.error(f'無法載入 playwright：{e}\n若尚未安裝，請執行 python -m pip install -r ../requirements.txt')
    try:
        lock = single_instance()
    except (RuntimeError, OSError, ImportError) as e:
        ap.error(str(e))
    try:
        completed, booking_file = booking_progress(booking_base, args.target_tickets)
    except (OSError, ValueError, RuntimeError) as e:
        lock.close()
        ap.error(str(e))
    if booking_file is None:
        lock.close()
        ap.error(f'已保存 {completed} 張完成訂位，達到目標 {args.target_tickets} 張，停止新增。')
    ocr = None
    if args.captcha_ocr:
        api_key = os.environ.get('OPENROUTER_API_KEY') or getpass.getpass('OpenRouter API Key（不回顯、不存檔）：')
        try:
            ocr = captcha_ocr.OpenRouterOCR(api_key, args.captcha_model, args.captcha_timeout)
        except captcha_ocr.CaptchaError as e:
            ap.error(str(e))
    pid = getpass.getpass('身分證／護照號碼（僅本機記憶體、不回顯）：').strip()
    if not pid:
        ap.error('自動查詢需要身分證／護照號碼，請重新執行並在本機輸入')
    commands = queue.Queue()

    def read_commands():
        while True:
            try:
                commands.put(input().strip().lower())
            except (EOFError, OSError):
                commands.put('q')
                return
    threading.Thread(target=read_commands, daemon=True).start()
    print(f'{args.date} {route_name} {args.start}～{args.end} 出發，一般座；累計目標 {args.target_tickets} 張，已完成 {completed} 張。')
    print(f'自動查詢最小間隔 {args.interval} 秒；' + (f'最多 {args.max_attempts} 次。' if args.max_attempts else '持續到成功、需要接手或時段結束。'))
    print('命令：p 暫停；c 繼續；n 確認當前錯誤框是無票並學習；d 匯出介面名稱；q 關閉。')
    print('每次選第一班符合條件的直達車、全票一張，累計達目標即停；不付款。' if args.auto_book else '只查票，選車訂位由你手動完成。')
    if ocr:
        print(f'圖片驗證碼 OCR：{args.captcha_model}；只上傳驗證碼圖片，失敗或拒絕時暫停。')
    gate = QueryGate(args.interval, args.max_attempts)
    state = {'mode': 'ready', 'armed': False, 'learned': None, 'error': '',
             'responded': False, 'submitted': False, 'document': False,
             'settle': 0.0, 'events': [], 'next': 0.0, 'quit': False,
             'hard_stop': False, 'booking_started': False, 'booking_armed': False,
             'book_responded': False, 'book_status': None, 'candidate': None, 'receipt': None,
             'captcha_attempted': set(), 'finalize_expected': None, 'finalize_sent': set(),
             'human_captcha': None}

    with sync_playwright() as p:
        # Allow the captcha alert sound without a prior click in the page.
        launch = {'headless': False, 'args': ['--autoplay-policy=no-user-gesture-required']}
        if args.debug_port:
            launch['args'] += [f'--remote-debugging-port={args.debug_port}', '--remote-debugging-address=127.0.0.1']
        if args.channel:
            launch['channel'] = args.channel
        elif args.browser:
            launch['executable_path'] = args.browser
        browser = p.chromium.launch(**launch)
        context = browser.new_context(locale='zh-TW', timezone_id='Asia/Taipei')
        page = context.new_page()
        page.set_default_timeout(10000)
        locally_blocked = set()

        def pause(reason, hard=False):
            state['mode'] = 'paused'
            state['armed'] = False
            state['booking_armed'] = False
            state['hard_stop'] = state['hard_stop'] or hard
            notify(reason)

        def block(route, reason, hard=False):
            # Keep our intentional cancellation distinct from a network failure.
            locally_blocked.add(route.request)
            pause('助手已在本機攔截請求，未送往網站：' + reason, hard=hard)
            route.abort('blockedbyclient')

        def guard(route):
            req = route.request
            u = urlsplit(req.url)
            if u.hostname in HOSTS and req.method == 'POST' and u.path == SEARCH_PATH:
                if state['booking_started'] or booking_file.exists():
                    block(route, '已送過訂位，停止新查詢以免重複訂票。請先到官網查訂票紀錄。', hard=True)
                    return
                now = time.monotonic()
                if not gate.take(now):
                    block(route, '查詢間隔未到或次數已達上限，已擋下重送。')
                    return
                if (not state['armed'] and state['human_captcha'] == 'query'
                        and state['mode'] == 'paused' and not state['hard_stop']):
                    # The person solved the captcha and pressed the page's own button: resume as if armed.
                    state['armed'] = True
                    state['mode'] = 'submitted'
                    state['timeout'] = now + 60
                    state['responded'] = state['document'] = False
                    print('已偵測到你完成驗證並送出查詢，自動接續。', flush=True)
                state['human_captcha'] = None
                if not state['armed']:
                    pause('偵測到手動查詢，已停止排程，請先查看結果。')
                state['armed'] = False
                state['submitted'] = True
                print(f'第 {gate.count} 次：已送出查詢。', flush=True)
            elif u.hostname in HOSTS and req.method == 'POST' and u.path == BOOK_PATH:
                if state['booking_started'] or booking_file.exists():
                    block(route, '已擋下重複訂位。請先查訂票紀錄。', hard=True)
                    return
                try:
                    save_booking_state(booking_file, {'status': 'pending', 'date': args.date, 'route': route_name, 'candidate': state['candidate']}, exclusive=True)
                except OSError:
                    block(route, '無法保存防重複紀錄，訂位尚未送出。', hard=True)
                    return
                state['booking_started'] = True
                state['document'] = False
                if not state['booking_armed']:
                    if state['human_captcha'] == 'booking' and not state['hard_stop']:
                        # Same single pending record as an automatic submit; only the wait resumes.
                        state['mode'] = 'booking'
                        state['timeout'] = time.monotonic() + 60
                        print('已偵測到你完成驗證並送出訂位。', flush=True)
                    else:
                        pause('已偵測到手動訂位，停止排程並等待結果。')
                state['human_captcha'] = None
                state['booking_armed'] = False
                print('訂位已送出，等待明確結果；結果不明時不會重送。', flush=True)
            elif (u.hostname in HOSTS and req.method == 'POST'
                  and u.path in (TICKET_UPDATE_PATH, DISCOUNT_UPDATE_PATH)
                  and state['finalize_expected'] == u.path):
                if u.path in state['finalize_sent']:
                    block(route, '已送出票種／取票方式設定，不自動重送。', hard=True)
                    return
                state['finalize_sent'].add(u.path)
                state['finalize_expected'] = None
            elif (u.hostname in HOSTS and req.method == 'POST'
                  and '/tip/tip001/' in u.path
                  and not u.path.endswith('/tip121/agree')
                  and state['mode'] not in ('paused', 'loading')):
                pause('你已進入其他操作，已停止自動重查。')
            route.continue_()
        context.route('**/tra-tip-web/tip/tip001/**', guard)

        def record(response):
            req = response.request
            u = urlsplit(req.url)
            if u.hostname not in HOSTS or '/tra-tip-web/' not in u.path:
                return
            if response.status in (403, 429) or response.status >= 500:
                pause(f'網站回應 HTTP {response.status}，本次自動排程已停止。' + (f' Retry-After: {response.headers.get("retry-after")}' if response.headers.get('retry-after') else ''), hard=True)
            if req.method == 'POST' and u.path == BOOK_PATH:
                state['book_responded'] = True
                state['book_status'] = response.status
            if req.method == 'POST' and u.path == SEARCH_PATH:
                state['responded'] = True
                if response.status >= 400:
                    pause(f'查詢失敗 HTTP {response.status}，停止重送。', hard=True)
            if '/tip/tip001/' in u.path and req.resource_type in ('document', 'xhr', 'fetch'):
                names = []
                if 'application/x-www-form-urlencoded' in req.headers.get('content-type', ''):
                    names = sorted({k for k, _ in parse_qsl(req.post_data or '')})
                state['events'].append({'method': req.method, 'path': u.path,
                                        'field_names': names, 'status': response.status})
        page.on('response', record)

        def loaded():
            if state['mode'] in ('submitted', 'booking') or (state['booking_started'] and not state['receipt']):
                state['document'] = True
                state['settle'] = time.monotonic()  # Server-rendered results: no extra two-second delay.
        page.on('domcontentloaded', loaded)

        def failed(req):
            if req in locally_blocked:
                locally_blocked.discard(req)
                return
            if urlsplit(req.url).path in (SEARCH_PATH, BOOK_PATH):
                # Only expose the browser error code, never a URL query or POST body.
                match = re.search(r'net::ERR_[A-Z0-9_]+', req.failure or '')
                code = match[0] if match else '未知網路錯誤'
                pause(f'網路失敗（{code}），無法確定伺服器結果，已停止重送。若送過訂位，請先查訂票紀錄。', hard=True)
        page.on('requestfailed', failed)

        def error_text():
            return normalized(' '.join(page.locator(ERROR_SELECTOR).all_inner_texts()))

        def challenge_visible():
            return (page.locator('#secondVerification:visible, #verifyCode:visible, iframe[src*="bframe"]:visible').count() > 0
                    or bool(captcha_ocr.visible_controls(page, args.captcha_input_selector)))

        def alert_human():
            page.bring_to_front()
            try:
                controls = captcha_ocr.visible_controls(page, args.captcha_input_selector)
                if controls:
                    controls[0].focus()  # type straight away, no click needed
                page.evaluate(BEEP_JS)
            except Exception:
                pass  # The alert is a convenience; never let it break the flow.

        def resolve_captcha(phase, confirm=False):
            if state['hard_stop'] or state['booking_started'] or booking_file.exists():
                pause('訂位已送出或結果待確認，不再自動處理驗證。請先查訂票紀錄。', hard=True)
                return False
            if not ocr:
                state['human_captcha'] = phase
                pause('出現驗證碼：請在瀏覽器輸入，再按網頁上的按鈕送出；程式會自動接續，不用輸入 c。')
                alert_human()
                return False
            if phase in state['captcha_attempted']:
                pause('這一步已辨識過一次，驗證仍未完成；請人工處理，不自動重試。')
                return False
            previous_mode = state['mode']
            state['captcha_attempted'].add(phase)
            try:
                # Locate the submit button before incurring an API charge.
                button = captcha_ocr.confirmation_button(page, args.captcha_submit_selector) if confirm else None
                snapshot = captcha_ocr.capture(page, args.captcha_input_selector,
                                               args.captcha_image_selector, args.captcha_length)
                state['mode'] = 'captcha'
                results = queue.Queue()

                def recognize():
                    try:
                        results.put((ocr.transcribe(snapshot.png, snapshot.length), None))
                    except captcha_ocr.CaptchaError as e:
                        results.put((None, str(e)))
                    except Exception:
                        results.put((None, '辨識服務發生錯誤，本次不重試。'))

                # Keep browser events and p/q commands responsive during the HTTP call.
                threading.Thread(target=recognize, daemon=True).start()
                until = time.monotonic() + args.captcha_timeout
                print('正在辨識英數字驗證碼…', flush=True)
                while results.empty():
                    if time.monotonic() >= until:
                        raise captcha_ocr.CaptchaError('圖片辨識逾時，本次不重試。')
                    page.wait_for_timeout(50)
                    while not commands.empty():
                        handle(commands.get_nowait())
                    if (state['quit'] or state['mode'] != 'captcha' or state['booking_started']
                            or page.is_closed()):
                        return False
                code, error = results.get_nowait()
                if error:
                    raise captcha_ocr.CaptchaError(error)
                if args.ocr_diagnostics:
                    args.ocr_diagnostics.mkdir(mode=0o700, parents=True, exist_ok=True)
                    name = f'{date:%Y%m%d}-{phase}-{time.time_ns()}'
                    (args.ocr_diagnostics / (name + '.png')).write_bytes(snapshot.png)
                    save_booking_state(args.ocr_diagnostics / (name + '.json'),
                                       {'model': args.captcha_model, 'answer': code})
                while not commands.empty():
                    handle(commands.get_nowait())
                if state['quit'] or state['mode'] != 'captcha' or page.is_closed():
                    return False
                if (state['hard_stop'] or state['booking_started'] or booking_file.exists()
                        or datetime.now(ZoneInfo('Asia/Taipei')) >= deadline):
                    raise captcha_ocr.CaptchaError('狀態已變更或乘車時段已結束，不送出驗證。')
                snapshot.fill(page, code)
                while not commands.empty():
                    handle(commands.get_nowait())
                if (state['quit'] or state['mode'] != 'captcha' or state['hard_stop']
                        or state['booking_started'] or booking_file.exists()):
                    return False
                state['mode'] = previous_mode
                print('驗證碼已填入。', flush=True)
                if confirm:
                    state['armed' if phase == 'query' else 'booking_armed'] = True
                    state['timeout'] = time.monotonic() + 60
                    button.click(timeout=15000)
                return True
            except captcha_ocr.CaptchaError as e:
                pause(str(e))
            except Exception:
                if state['mode'] != 'paused':
                    pause('驗證頁面已變更或操作失敗，請人工處理。')
            return False

        def fill():
            state['mode'] = 'loading'
            state['human_captcha'] = None
            state['captcha_attempted'].clear()
            state['responded'] = state['submitted'] = state['document'] = False
            page.goto(QUERY, wait_until='domcontentloaded', timeout=60000)
            if state['mode'] == 'paused':
                return
            cookie = page.get_by_role('button', name='接受並關閉', exact=True)
            if cookie.is_visible():
                cookie.click()
            if page.locator('.jconfirm:visible').count():
                pause('請閱讀並關閉公告，回終端輸入 c 後繼續填表。')
                return
            fill_current()

        def fill_current():
            set_choice(page, '#orderType2')
            set_choice(page, '#tripType1')
            set_choice(page, '#passport' if args.passport else '#personlType')
            page.locator('#pid').fill(pid)
            for selector, value in [('#startStation1', f'{origin_code}-{origin_name}'),
                                    ('#endStation1', f'{destination_code}-{destination_name}'),
                                    ('#rideDate1', args.date), ('#normalQty1', '1')]:
                page.locator(selector).fill(value)
                page.locator(selector).press('Tab')
            set_choice(page, '#startOrEndTime1')
            page.locator('#startTime1').select_option(args.start)
            page.locator('#endTime1').select_option(args.end)
            for name, value in TYPES.items():
                set_choice(page, f'input[name="ticketOrderParamList[0].trainTypeList"][value="{value}"]', name in selected)
            set_choice(page, '#pref1', args.allow_seat_change)
            set_choice(page, '#seatPref1')
            if state['mode'] != 'paused':
                state['mode'] = 'filled'

        def submit():
            if state['hard_stop'] or state['booking_started']:
                return
            if gate.remaining(time.monotonic()) > 0:
                state['mode'] = 'filled'
                return
            if challenge_visible() and not resolve_captcha('query'):
                return
            state['armed'] = True
            state['responded'] = state['submitted'] = state['document'] = False
            state['mode'] = 'submitted'
            state['timeout'] = time.monotonic() + 60
            page.locator('#queryForm input[type="submit"]').click(timeout=15000)

        def choose_and_book():
            if state['hard_stop']:
                return
            if not args.auto_book:
                pause('有可選車次，請在瀏覽器手動訂位。')
                return
            if state['booking_started'] or booking_file.exists():
                pause('已送過訂位，不再自動選車。', hard=True)
                return
            body = page.locator('body').inner_text()
            if not matches_journey(body, args.date, destination_name, origin_name):
                pause('結果頁日期、站點或票數未通過核對，停止選車。')
                return
            radios = page.locator('input[type="radio"][name="selectLoc[0]"]:visible')
            choices = []
            for radio in radios.all():
                row = radio.locator('xpath=ancestor::tr[1]')
                cells = row.locator(':scope > td').all_inner_texts()
                candidate = candidate_from_cells(cells, args.start, args.end)
                if candidate:
                    choices.append((candidate, radio.get_attribute('id')))
            if wanted_trains:
                choices = [item for item in choices if item[0]['train_no'] in wanted_trains]
                if not choices:
                    # Other trains have seats, but not the requested one: keep polling like a no-seat result.
                    print('有其他車次可訂，但指定車次 ' + ','.join(sorted(wanted_trains)) + ' 沒有符合條件的座位。', flush=True)
                    schedule(error_text())
                    return
            if not choices:
                pause('沒有能核對的直達一般座車次，請查看瀏覽器。')
                return
            candidate, cid = min(choices, key=lambda item: item[0]['departure'])
            if not cid or not re.fullmatch(r'route\d+', cid):
                pause('車次控制項與實測結構不同，停止選車。')
                return
            # Stable ID: the row's accessible name changes when checked.
            set_choice(page, f'#{cid}')
            state['candidate'] = candidate
            state['candidate_control'] = cid
            state['mode'] = 'prebooking'
            state['timeout'] = time.monotonic() + 30

        def submit_booking():
            if state['hard_stop'] or state['booking_started'] or booking_file.exists():
                pause('已有訂位紀錄或流程已停止，不再送出。', hard=True)
                return
            readiness = captcha_ocr.verification_status(page)
            if readiness == 'waiting':
                if time.monotonic() >= state['timeout']:
                    pause('網站背景驗證尚未完成，未送出訂位；請查看瀏覽器。')
                return
            if readiness == 'interactive':
                pause('出現互動式驗證，請在瀏覽器接手；尚未送出訂位。')
                page.bring_to_front()
                return
            if (urlsplit(page.url).path != SEARCH_PATH
                    or not page.locator('#' + state['candidate_control']).is_checked()):
                pause('選車頁或已選車次改變，未送出訂位。')
                return
            if challenge_visible() and not resolve_captcha('booking'):
                return
            candidate = state['candidate']
            print(f"選定 {candidate['train_type']} {candidate['train_no']} 次 {candidate['departure']}→{candidate['arrival']}，全票 {candidate['fare']} 元。")
            state['document'] = False
            state['book_responded'] = False
            state['booking_armed'] = True
            state['mode'] = 'booking'
            state['timeout'] = time.monotonic() + 60
            page.get_by_role('button', name='下一步：選擇票種', exact=True).click(timeout=15000)

        def finish_booking():
            nonlocal booking_file, completed
            body = page.locator('body').inner_text()
            code = success_code(body)
            if not code:
                return False
            state['receipt'] = code
            state['mode'] = 'booked'
            state['hard_stop'] = True
            payload = {'status': 'booked', 'booking_code': code, 'date': args.date,
                       'route': route_name, 'quantity': 1, 'candidate': state['candidate'],
                       'payment': 'unpaid', 'ui_stage': 'ticket_type'}
            try:
                save_booking_state(booking_file, payload)
                print(f'訂位紀錄：{booking_file}')
            except OSError:
                print('成功資訊未能寫入檔案，請立即記下下方訂票代碼。')
                notify(f'已取得訂位，訂票代碼 {code}；紀錄無法保存，請手動完成票種流程。')
                return True
            print(f'已取得訂位，訂票代碼 {code}；正在確認全票及車站／超商取票方式。', flush=True)

            def before_submit(path, stage):
                payload['ui_stage'] = stage
                save_booking_state(booking_file, payload)
                state['finalize_expected'] = path

            try:
                finish_unpaid_flow(page, code, before_submit)
                payload.update(ui_stage='complete', ticket_type='全票', payment_method='ONSITE')
                save_booking_state(booking_file, payload)
                completed, next_file = booking_progress(booking_base, args.target_tickets)
                notify(f'訂位及全票流程完成！訂票代碼 {code}，尚未付款；累計 {completed}/{args.target_tickets} 張。')
                if next_file is not None:
                    booking_file = next_file
                    state.update(mode='between_bookings', hard_stop=False,
                                 booking_started=False, booking_armed=False,
                                 book_responded=False, book_status=None, document=False,
                                 receipt=None, candidate=None, finalize_expected=None,
                                 finalize_sent=set(), captcha_attempted=set(),
                                 completed_url=page.url, next=max(time.monotonic(), gate.last + args.interval))
                    print('本張流程已完成，依查詢間隔繼續下一張。', flush=True)
                else:
                    print('已達累計張數目標，自動操作停止。', flush=True)
            except Exception:
                state['finalize_expected'] = None
                notify(f'已取得訂位，訂票代碼 {code}；後續票種／取票方式尚未確認完成，請在瀏覽器接手，勿重新訂票。')
            page.bring_to_front()
            return True

        def finish_sold_out():
            if (state['hard_stop'] or state['book_status'] != 200
                    or urlsplit(page.url).path != BOOK_PATH
                    or not is_confirmed_booking_sold_out(error_text())):
                return False
            # A known rejection is different from an unknown result or timeout.
            # Keep an audit record and only then release the duplicate-order lock.
            payload = {'status': 'rejected_sold_out', 'date': args.date,
                       'route': route_name, 'candidate': state['candidate']}
            try:
                save_booking_state(booking_file, payload)
                archive = booking_file.parent / 'archive'
                archive.mkdir(mode=0o700, exist_ok=True)
                booking_file.replace(archive / f'{booking_file.stem}.sold-out-{time.time_ns()}.json')
            except OSError:
                pause('無座位拒絕紀錄無法保存，保留防重複保護並停止。', hard=True)
                return False
            state['booking_started'] = state['booking_armed'] = False
            state['book_responded'] = state['document'] = False
            state['book_status'] = None
            state['candidate'] = None
            print('網站明確回覆「該區間剩餘座位不足」，此次訂位未成功，回到查票。', flush=True)
            schedule(error_text())
            return True

        def finish_verification_failure():
            if (state['book_status'] not in (200, 302, 303)
                    or urlsplit(page.url).path not in (BOOK_PATH, QUERY_PATH)
                    or not is_confirmed_verification_failure(error_text())):
                return False
            try:
                save_booking_state(booking_file, {'status': 'rejected_verification',
                    'date': args.date, 'route': route_name, 'candidate': state['candidate']})
                archive = booking_file.parent / 'archive'
                archive.mkdir(mode=0o700, exist_ok=True)
                booking_file.replace(archive / f'{booking_file.stem}.captcha-rejected-{time.time_ns()}.json')
            except OSError:
                pause('驗證失敗紀錄無法保存，保留防重複保護並停止。', hard=True)
                return True
            state['booking_started'] = state['booking_armed'] = False
            state['book_responded'] = state['document'] = False
            state['book_status'] = None
            pause('網站明確回覆「驗證碼驗證失敗」；這次沒有完成訂位，已保存失敗紀錄並停止，不自動重試。', hard=True)
            return True

        def schedule(text):
            if state['booking_started']:
                pause('已送過訂位，不再排程查詢。', hard=True)
                return
            state['error'] = normalized(text)
            state['next'] = max(time.monotonic(), gate.last + args.interval)
            state['mode'] = 'waiting'
            print(f'確認無票，約 {max(0, state["next"] - time.monotonic()):.1f} 秒後開始下一輪；不重疊請求。', flush=True)

        def handle(cmd):
            if cmd == 'q':
                state['quit'] = True
            elif cmd == 'p':
                pause('已暫停。')
            elif cmd == 'd':
                path = Path('tra_api_schema.json').resolve()
                path.write_text(json.dumps(state['events'], ensure_ascii=False, indent=2), encoding='utf-8')
                print(f'已匯出 {path}，只有路徑／欄位名稱／狀態碼。')
            elif cmd == 'n' and state['mode'] == 'paused':
                text = error_text()
                if state['hard_stop'] or state['booking_started']:
                    print('網站錯誤、結果不明或已送過訂位，本次不再自動查詢。')
                elif not state['submitted'] or not state['responded']:
                    print('尚未確認收到查詢回應，不能把此頁當成無票。')
                elif not text or DANGER.search(text):
                    print('沒有可學習的無票錯誤框，或訊息含驗證／資料／系統問題；維持暫停。')
                else:
                    state['learned'] = text
                    schedule(text)
            elif cmd == 'c' and state['mode'] == 'paused':
                if state['hard_stop']:
                    print('本次自動排程已停止；請保留頁面確認結果。')
                elif not state['submitted'] and urlsplit(page.url).path == QUERY_PATH:
                    state['mode'] = 'loading'
                    fill_current()
                elif state['booking_started']:
                    print('訂位已送出，先查結果，不會重送。')
                elif state['responded'] and urlsplit(page.url).path == SEARCH_PATH:
                    text = error_text()
                    if is_no_seat(text, state['learned']):
                        schedule(text)
                    elif page.locator('input[type="radio"][name="selectLoc[0]"]:visible').count():
                        choose_and_book()
                    else:
                        print('結果仍無法辨識，維持暫停。')
                else:
                    print('請先查看結果：若確定無票可用 n；有車次請直接在瀏覽器完成訂位。')

        try:
            while not state['quit'] and not page.is_closed():
                while not commands.empty():
                    handle(commands.get_nowait())
                if state['quit']:
                    break
                if datetime.now(ZoneInfo('Asia/Taipei')) >= deadline and state['mode'] != 'paused':
                    pause('乘車時段已結束，自動查詢停止。', hard=True)
                if args.max_attempts and gate.count >= args.max_attempts and state['mode'] in ('ready', 'waiting', 'filled', 'between_bookings'):
                    pause('已達本次查詢次數上限，排程停止。', hard=True)
                mode = state['mode']
                if state['booking_started'] and state['document'] and not state['receipt']:
                    if finish_booking():
                        mode = state['mode']
                    elif finish_verification_failure():
                        mode = state['mode']
                    elif finish_sold_out():
                        mode = state['mode']
                if mode == 'ready':
                    fill()
                elif mode == 'filled':
                    submit()
                elif mode == 'prebooking':
                    submit_booking()
                elif mode == 'submitted':
                    if state['document'] and state['responded'] and time.monotonic() >= state['settle']:
                        text = error_text()
                        if is_no_seat(text, state['learned']):
                            schedule(text)
                        elif page.locator('input[type="radio"][name="selectLoc[0]"]:visible').count():
                            choose_and_book()
                        else:
                            pause('查詢已有結果，但尚未辨識。請查看瀏覽器；確定無票才輸入 n。')
                            page.bring_to_front()
                    elif challenge_visible() and not state['submitted']:
                        resolve_captcha('query', confirm=True)
                    elif time.monotonic() > state['timeout']:
                        pause('送出未完成或沒有可辨識回應；請查看驗證／欄位錯誤，不會自動重送。')
                elif mode == 'booking':
                    if challenge_visible():
                        resolve_captcha('booking', confirm=True)
                    elif state['document'] and time.monotonic() >= state['settle']:
                        if not finish_booking():
                            pause('訂位結果未確認，已停止。先查訂票紀錄，勿重複訂票。', hard=True)
                    elif time.monotonic() > state['timeout']:
                        pause('訂位逾時，結果不明，已停止。先查訂票紀錄。', hard=True)
                elif mode == 'waiting':
                    # Before replacing any page, ensure it is still the SAME no-seat result.
                    if error_text() != state['error']:
                        pause('頁面已改變，自動重查暫停。')
                    elif time.monotonic() >= state['next']:
                        state['mode'] = 'ready'
                elif mode == 'between_bookings':
                    if page.url != state['completed_url']:
                        pause('完成訂位後頁面已由其他操作變更，下一張暫停。', hard=True)
                    elif time.monotonic() >= state['next']:
                        state['mode'] = 'ready'
                page.wait_for_timeout(250)  # Pumps local events; does NOT make HTTP requests.
        except (KeyboardInterrupt, EOFError):
            pass
        except Exception as e:
            if state['mode'] != 'paused':
                pause(f'自動操作停止（{type(e).__name__}）。請檢查瀏覽器；不會重送。', hard=True)
            while not page.is_closed():
                if not commands.empty() and commands.get_nowait() == 'q':
                    break
                try:
                    page.wait_for_timeout(250)
                except Exception:
                    break
        finally:
            browser.close()
            lock.close()


if __name__ == '__main__':
    main()
