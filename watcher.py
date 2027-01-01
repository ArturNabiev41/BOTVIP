import os, sys, json, subprocess, re, time, io, wave, math, struct, threading, ctypes, random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
try:
    import winsound
except ImportError:
    winsound = None
import cv2
from PIL import Image, ImageDraw, ImageFont
import imageio_ffmpeg, numpy as np, requests
try:
    import pyperclip
except ImportError:
    pyperclip = None
from rapidocr_onnxruntime import RapidOCR

try:
    ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_IDS  = [c.strip() for c in os.environ.get("CHAT_IDS", "").split(",") if c.strip()]
CHANNEL_ID = os.environ.get("CHANNEL_ID", "").strip()
RATE = 28
ERRORS_TO_ADMIN = True
DEADLINE = float(os.environ.get("DEADLINE", "0") or 0)
END_AFTER = 1800

STREAM_URL = os.environ.get("STREAM_URL", "")
QUALITY = "1080p60,1080p,720p60,720p,best"
FPS = 8
FRAME_W, FRAME_H = 1920, 1080
CROP = (0.0, 0.0, 1.0, 1.0)

CPU_CORES = int(os.environ.get("CPU_CORES", "2"))

DET_SIDE = 416
FAST_ZONE = (0.215, 0.45, 0.825, 0.565)
# быстрые зоны: плашка стрима и нижнее поле с купоном; новые места бот запоминает сам
FAST_ZONES = [FAST_ZONE, (0.35, 0.578, 0.935, 0.646)]
TRIGGER_FRAC = 0.0004
PERIODIC = 30.0
FAST_WINDOW = 12.0
SLOW = 2.0

VOLUME = 0.12
SEND_SCREENSHOT = True
DELETE_AFTER = 420
REFINE = 2.5
SAME = 0.75
TG_LOG = True
SCAN_LOG = True
DEBUG = False
USE_COLOR = False
FULL_SCAN = 0.05


def limit_resources(cores=CPU_CORES):
    try:
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k.SetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
        h = k.GetCurrentProcess()
        k.SetPriorityClass(h, 0x00000020)
        n = os.cpu_count() or 4
        mask = (1 << min(n, cores * 2)) - 1
        k.SetProcessAffinityMask(h, mask)
    except Exception:
        pass


ADMIN_ID = CHAT_IDS[0]

DASH = r"[-–—]"
B0, B1 = r"(?<![A-Z0-9])", r"(?![A-Z0-9])"
CODE_RE = re.compile(B0 + rf"([A-Z0-9]{{4}})\s?{DASH}\s?([A-Z0-9]{{4}})\s?{DASH}\s?([A-Z0-9]{{4}})\s?{DASH}\s?([A-Z0-9]{{4}})" + B1)
CODE_LOOSE = re.compile(B0 + rf"([A-Z0-9]{{4}})\s*{DASH}?\s*([A-Z0-9]{{4}})\s*{DASH}?\s*([A-Z0-9]{{4}})\s*{DASH}?\s*([A-Z0-9]{{4}})" + B1)
REQUIRE_DIGIT = True
ANCHOR_FULL = re.compile(rf"[A-Z0-9]{{2,5}}\s?{DASH}\s?[A-Z0-9]{{4}}\s?{DASH}\s?[A-Z0-9]{{2,5}}")
ANCHOR_PART = re.compile(rf"[A-Z0-9]{{2,4}}\s?{DASH}\s?[A-Z0-9]{{3,4}}\s?{DASH}?")

session = requests.Session()
session.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=40))
API = f"https://api.telegram.org/bot{BOT_TOKEN}"
sent_codes = []


def make_beep(freq=880, ms=180, vol=0.12):
    rate = 44100
    n = int(rate * ms / 1000)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        for i in range(n):
            fade = min(1, i / 500, (n - i) / 500)
            v = int(32767 * vol * fade * math.sin(2 * math.pi * freq * i / rate))
            w.writeframes(struct.pack("<h", v))
    return buf.getvalue()


BEEP = make_beep(vol=VOLUME)


def notify_sound():
    def _play():
        try:
            if winsound is None:
                return
            winsound.PlaySound(BEEP, winsound.SND_MEMORY)
        except Exception:
            pass
    threading.Thread(target=_play, daemon=True).start()


def similar(a, b):
    return SequenceMatcher(None, a, b).ratio()


def is_same_coupon(code):
    return any(similar(c, code) >= SAME for c in sent_codes[-6:])


GAME_WORDS = {"STAT", "TRAK", "AUTO", "CASE", "BATT", "OFFI", "CIAL", "SOUV", "KNIF", "GLOV", "DRAG", "LORE",
              "FACT", "NEW", "SKIN", "HYPE", "BEAS", "ASII"}


def match_code(t, loose=False):
    cands = [m for m in CODE_RE.finditer(t)]
    if not cands and loose:
        cands = [m for m in CODE_LOOSE.finditer(t) if len(re.findall(DASH, m.group(0))) >= 2]
    for m in cands:
        groups = m.groups()
        if any(g in GAME_WORDS for g in groups):
            continue
        code = "-".join(groups)
        if REQUIRE_DIGIT and not mixed(code):
            continue
        return code
    return None


PARTIAL_RE = re.compile(B0 + rf"[A-Z0-9]{{3,4}}\s?{DASH}\s?[A-Z0-9]{{4}}\s?{DASH}\s?[A-Z0-9]{{1,4}}" + B1)


def mixed(t):
    return bool(re.search(r"[0-9]", t) and re.search(r"[A-Z]", t))


def looks_like_code(t):
    t = t.upper()
    for m in PARTIAL_RE.finditer(t):
        groups = re.findall(r"[A-Z0-9]+", m.group(0))
        if mixed(m.group(0)) and not any(g in GAME_WORDS for g in groups):
            return True
    return False


def is_anchor(t):
    t = t.strip()
    return bool(ANCHOR_FULL.search(t) or ANCHOR_PART.fullmatch(t))


_last_report = {}


def explain(r=None, exc=None):
    if exc is not None:
        if isinstance(exc, requests.exceptions.Timeout):
            return "таймаут: Телеграм не ответил вовремя", False
        if isinstance(exc, requests.exceptions.ConnectionError):
            return "нет соединения с Телеграмом (интернет/блокировка)", False
        return f"{type(exc).__name__}: {exc}", False
    try:
        d = r.json()
        desc = d.get("description", "")
        retry = d.get("parameters", {}).get("retry_after")
    except Exception:
        desc, retry = r.text[:150], None
    low = desc.lower()
    code = r.status_code
    if code == 401:
        return "неверный токен бота (проверь BOT_TOKEN)", True
    if code == 403 and "blocked" in low:
        return "этот человек заблокировал бота", True
    if code == 403 and ("initiate" in low or "start" in low):
        return "этот человек не нажал Start у бота", True
    if code == 403:
        return f"доступ запрещён: {desc}", True
    if code == 400 and "chat not found" in low:
        return "неверный ID или человек не нажал Start у бота", True
    if code == 429:
        return f"слишком частые отправки, Телеграм просит подождать {retry} с", False
    return f"HTTP {code}: {desc}", False


GIST_ID = os.environ.get("GIST_ID", "")
GIST_TOKEN = os.environ.get("GIST_TOKEN", "")
PAID_IDS = set()


_paid_first = True


def refresh_paid():
    global PAID_IDS, _paid_first
    first, _paid_first = _paid_first, False
    if not (GIST_ID and GIST_TOKEN):
        if first:
            print("Платные подписчики: GIST_ID / GIST_TOKEN не переданы, работаю только с CHAT_IDS")
        return
    try:
        h = {"Authorization": f"Bearer {GIST_TOKEN}", "Accept": "application/vnd.github+json"}
        r = requests.get(f"https://api.github.com/gists/{GIST_ID}", headers=h, timeout=20)
        r.raise_for_status()
        f = r.json()["files"].get("subscribers.json")
        if not f:
            if first:
                print("Платные подписчики: в Gist нет файла subscribers.json")
            return
        txt = requests.get(f["raw_url"], headers=h, timeout=20).text if f.get("truncated") else f["content"]
        data = json.loads(txt or "{}")
        global SITE_URL
        SITE_URL = data.get("site_url") or SITE_URL
        users = data.get("users", {})
        now = time.time()
        new = {uid for uid, u in users.items() if u.get("until", 0) > now}
        for uid in new - PAID_IDS:
            print(f"::add-mask::{uid}")
        if first or new != PAID_IDS:
            print(f"Платных подписчиков: {len(new)}")
        PAID_IDS = new
    except Exception as e:
        print("Не удалось обновить подписчиков:", type(e).__name__, getattr(getattr(e, "response", None), "status_code", ""))


def paid_loop():
    while True:
        refresh_paid()
        time.sleep(60)


def recipients():
    if CHANNEL_ID:
        return [CHANNEL_ID]
    paid = [p for p in PAID_IDS if p not in CHAT_IDS]
    random.shuffle(paid)
    return list(CHAT_IDS) + paid


def report_error(chat_id, label, reason):
    last_error[chat_id] = reason
    print(f"Telegram ОШИБКА [ID {chat_id}] {label}: {reason}")
    if not ERRORS_TO_ADMIN or chat_id == ADMIN_ID or (chat_id not in CHAT_IDS and chat_id != CHANNEL_ID):
        return
    key = (chat_id, reason)
    now = time.time()
    if now - _last_report.get(key, 0) < 60:
        return
    _last_report[key] = now

    def _go():
        try:
            r = session.post(
                f"{API}/sendMessage",
                data={"chat_id": ADMIN_ID,
                      "text": f"⚠️ Не дошло до ID {chat_id}\nЧто: {label}\nПричина: {reason}"},
                timeout=10,
            )
            if r.ok:
                remember_service(ADMIN_ID, r)
        except Exception:
            pass
    threading.Thread(target=_go, daemon=True).start()


SITE_URL = os.environ.get("SITE_URL") or "https://case-battle.cl/"


def with_site(data):
    d = dict(data)
    text = d.get("caption") or d.get("text") or ""
    codes = re.findall(r"`([A-Z0-9]{4}(?:-[A-Z0-9]{4}){3})`", text)
    rows = [[{"text": f"📋 {c}", "copy_text": {"text": c}}] for c in codes]
    if SITE_URL:
        rows.append([{"text": "🎮 Открыть Case-Battle", "url": SITE_URL}])
    if codes:
        key = "caption" if "caption" in d else "text"
        d[key] = "🔄 Уточнение, жми на код:" if "Уточнение" in text else "🎟 Купон, жми на код:"
        if key == "caption":
            d.pop("caption", None)
            d.pop("parse_mode", None)
    if rows:
        d["reply_markup"] = json.dumps({"inline_keyboard": rows})
    return d


SERVICE_DELETE_AFTER = 3600
_del_lock = threading.Lock()
_del_log = None


def remember(chat_id, message_id, delay):
    global _del_log
    if not (GIST_ID and GIST_TOKEN):
        return
    h = {"Authorization": f"Bearer {GIST_TOKEN}", "Accept": "application/vnd.github+json"}
    url = f"https://api.github.com/gists/{GIST_ID}"
    with _del_lock:
        try:
            if _del_log is None:
                r = requests.get(url, headers=h, timeout=10)
                r.raise_for_status()
                f = r.json()["files"].get("watcher_msgs.json")
                _del_log = json.loads(f["content"]) if f else []
            now = time.time()
            _del_log = [x for x in _del_log if now - x[2] < 47 * 3600]
            _del_log.append([chat_id, message_id, int(now + delay)])
            requests.patch(url, headers=h, timeout=10,
                           json={"files": {"watcher_msgs.json": {"content": json.dumps(_del_log)}}}).raise_for_status()
        except Exception as e:
            print("Очередь удаления не записана:", type(e).__name__)


def remember_service(chat_id, resp):
    try:
        remember(chat_id, resp.json()["result"]["message_id"], SERVICE_DELETE_AFTER)
    except Exception:
        pass


def schedule_delete(chat_id, resp):
    if not DELETE_AFTER:
        return
    try:
        message_id = resp.json()["result"]["message_id"]
    except Exception:
        return

    def _del():
        try:
            requests.post(
                f"{API}/deleteMessage",
                data={"chat_id": chat_id, "message_id": message_id},
                timeout=10,
            )
        except Exception:
            pass

    t = threading.Timer(DELETE_AFTER, _del)
    t.daemon = True
    t.start()
    threading.Thread(target=remember, args=(chat_id, message_id, DELETE_AFTER), daemon=True).start()


_slot_lock = threading.Lock()
_next_slot = 0.0


def wait_slot():
    global _next_slot
    with _slot_lock:
        now = time.time()
        at = max(now, _next_slot)
        _next_slot = at + 1.0 / RATE
    time.sleep(max(0.0, at - now))


def pause_all(seconds):
    global _next_slot
    with _slot_lock:
        _next_slot = max(_next_slot, time.time() + seconds)


def send_one(chat_id, method, data, files, label):
    t0 = time.time()
    payload = dict(data)
    payload["chat_id"] = chat_id
    errors = 0
    for _ in range(6):
        wait_slot()
        try:
            r = session.post(f"{API}/{method}", data=payload, files=files, timeout=(5, 30))
        except Exception as e:
            reason, fatal = explain(exc=e)
            errors += 1
            if errors == 2:
                break
            print(f"Telegram [ID {chat_id}]: {label}: {reason}, повторяю")
            continue
        if r.ok:
            if label == "проверка при запуске":
                threading.Thread(target=remember_service, args=(chat_id, r), daemon=True).start()
            else:
                schedule_delete(chat_id, r)
            if TG_LOG:
                print(f"Telegram [ID {chat_id}]: {label} ушло за {time.time() - t0:.2f} с")
            return True, False, r
        reason, fatal = explain(r)
        if r.status_code != 429:
            break
        try:
            pause_all(r.json()["parameters"]["retry_after"])
        except Exception:
            pause_all(1)
    report_error(chat_id, label, reason)
    return False, fatal, None


pool = ThreadPoolExecutor(max_workers=32)


photo_pool = ThreadPoolExecutor(max_workers=8)


def attach_photo(chat_id, message_id, markup, jpg, shared):
    """Добавляет кадр в уже отправленное сообщение с кодом."""
    def edit(media, files):
        data = {"chat_id": chat_id, "message_id": message_id,
                "media": json.dumps({"type": "photo", "media": media})}
        if markup:
            data["reply_markup"] = markup
        for _ in range(3):
            wait_slot()
            try:
                r = session.post(f"{API}/editMessageMedia", data=data, files=files, timeout=(5, 30))
                if r.ok:
                    return r
                if r.status_code != 429:
                    print(f"Telegram [ID {chat_id}]: фото не добавилось: {explain(r)[0]}")
                    return None
                pause_all(r.json()["parameters"]["retry_after"])
            except Exception as e:
                print(f"Telegram [ID {chat_id}]: фото не добавилось: {explain(exc=e)[0]}")
        return None

    with shared["lock"]:
        if not shared.get("file_id"):
            r = edit("attach://photo", {"photo": ("code.jpg", jpg)})
            try:
                shared["file_id"] = r.json()["result"]["photo"][-1]["file_id"]
            except Exception:
                pass
            return
    edit(shared["file_id"], None)


def broadcast(method, data, files=None, label="", fallback=None, photo=None):
    shared = {"lock": threading.Lock()}

    def work(cid, data, files):
        ok, fatal, r = send_one(cid, method, with_site(data), files, label)
        if not ok and not fatal and fallback:
            ok, _, _ = send_one(cid, "sendMessage", with_site({"text": fallback, "parse_mode": "Markdown"}),
                                None, label + " (текстом)")
        if ok and photo:
            try:
                photo_pool.submit(attach_photo, cid, r.json()["result"]["message_id"],
                                  with_site(data).get("reply_markup"), photo, shared)
            except Exception as e:
                print("Фото не добавлено:", type(e).__name__)
        if not ok and label.startswith(("фото с кодом", "код текстом")):
            missed.setdefault(cid, Counter())[last_error.get(cid, "неизвестная ошибка")] += 1
        return r

    def run():
        ids, d, f = recipients(), data, files
        while ids and f:
            r = work(ids.pop(0), d, f)
            if r is not None:
                try:
                    d, f = {**d, "photo": r.json()["result"]["photo"][-1]["file_id"]}, None
                except Exception:
                    pass
        for cid in ids:
            pool.submit(work, cid, d, f)

    threading.Thread(target=run, daemon=True).start()


def send_text(text):
    broadcast("sendMessage", {"text": text, "parse_mode": "Markdown"}, label="код текстом")


def make_jpg(img, width=900):
    h, w = img.shape[:2]
    if w != width:
        interp = cv2.INTER_CUBIC if width > w else cv2.INTER_AREA
        img = cv2.resize(img, (width, max(1, int(h * width / w))), interpolation=interp)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return buf.tobytes() if ok else None


def send_code_with_photo(img, text):
    # сначала мгновенно уходит код с кнопками, потом в то же сообщение добавляется кадр
    broadcast("sendMessage", {"text": text, "parse_mode": "Markdown"}, label="код текстом",
              photo=make_jpg(img))


def deliver(code, photo=None, correction=False, info=""):
    global found_count
    if not correction:
        found_count += 1
    try:
        if pyperclip:
            pyperclip.copy(code)
    except Exception:
        pass
    notify_sound()
    print(("УТОЧНЕНИЕ: " if correction else "НАЙДЕН: ") + code + (f"  ({info})" if info else ""))
    title = "🔄 Уточнение:\n" if correction else ""
    text = f"{title}`{code}`" + variants(code)
    if SEND_SCREENSHOT and photo is not None and not correction:
        threading.Thread(target=send_code_with_photo, args=(photo.copy(), text), daemon=True).start()
    else:
        send_text(text)


def send_unread(photo):
    def _go():
        jpg = make_jpg(photo)
        if not jpg:
            return
        broadcast("sendPhoto",
                  {"caption": "⚠️ Купон есть, но код не прочитался. Смотри фото"},
                  {"photo": ("code.jpg", jpg)},
                  label="фото (код не прочитан)")
    threading.Thread(target=_go, daemon=True).start()
    notify_sound()
    print("КУПОН НЕ ПРОЧИТАН, отправил фото")


def keep_alive():
    while True:
        try:
            session.get(f"{API}/getMe", timeout=10)
        except Exception:
            pass
        time.sleep(20)


def check_telegram():
    results = {}

    def one(cid):
        ok, _, _ = send_one(cid, "sendMessage", {"text": "✅ Бот запущен"}, None, "проверка при запуске")
        results[cid] = ok

    ts = [threading.Thread(target=one, args=(c,), daemon=True) for c in CHAT_IDS]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=75)
    bad = [c for c in CHAT_IDS if not results.get(c)]
    print(f"Telegram: получают {len(CHAT_IDS) - len(bad)} из {len(CHAT_IDS)}"
          + (f" | НЕ получают: {', '.join(bad)}" if bad else ""))


def timecode(page_url):
    m = re.search(r"[?&#](?:t|start)=(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?(?=&|#|$)", page_url)
    if not m or not any(m.groups()):
        return None
    h, mi, sec = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + sec


class StreamReader:

    def __init__(self, page_url):
        self.page_url = page_url
        self.frame = None
        self.stamp = 0.0
        self.played = 0.0
        self.ever = False
        threading.Thread(target=self._run, daemon=True).start()

    def _resolve(self):
        p = subprocess.run([sys.executable, "-m", "streamlink", "--stream-url", self.page_url, QUALITY],
                           capture_output=True, text=True, timeout=60)
        out = p.stdout.strip()
        if p.returncode != 0 or not out.startswith("http"):
            raise RuntimeError((out or p.stderr.strip())[-300:])
        return out

    def _run(self):
        while True:
            proc = None
            try:
                url = self._resolve()
                cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "quiet", "-nostdin"]
                start = timecode(self.page_url)
                vod = start is not None or "/videos/" in self.page_url
                if vod:
                    pos = (start or 0) + int(self.played)
                    cmd += ["-re", "-ss", str(pos)]
                    if ".m3u8" in url:
                        cmd += ["-live_start_index", "0"]
                    print(f"Запись: смотрю с {pos // 3600}:{pos % 3600 // 60:02d}:{pos % 60:02d}")
                elif ".m3u8" in url:
                    cmd += ["-live_start_index", "-1"]
                cmd += ["-i", url, "-an",
                        "-vf", f"fps={FPS},scale={FRAME_W}:{FRAME_H}",
                        "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
                size = FRAME_W * FRAME_H * 3
                started = time.time()

                def watchdog(pr=proc):
                    while pr.poll() is None:
                        time.sleep(5)
                        if time.time() - max(self.stamp, started) > 30:
                            pr.kill()

                threading.Thread(target=watchdog, daemon=True).start()
                print("Стрим подключён")
                self.ever = True
                while True:
                    data = proc.stdout.read(size)
                    if len(data) < size:
                        break
                    self.frame = np.frombuffer(data, np.uint8).reshape(FRAME_H, FRAME_W, 3)
                    self.stamp = time.time()
                    if vod:
                        self.played += 1 / FPS
                print("Стрим прервался, переподключаюсь...")
            except Exception as e:
                print("Стрим недоступен (возможно, офлайн):", e)
            finally:
                if proc and proc.poll() is None:
                    proc.kill()
            time.sleep(15)


def crop_frame(frame):
    H, W = frame.shape[:2]
    l, t, r, b = CROP
    return np.ascontiguousarray(frame[int(H * t):int(H * b), int(W * l):int(W * r)])


def blue_text(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (95, 90, 90), (130, 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    return cv2.cvtColor(255 - mask, cv2.COLOR_GRAY2BGR)


def orange_trigger(frame):
    small = cv2.resize(frame, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (8, 170, 190), (28, 255, 255))
    return (mask.mean() / 255.0) > TRIGGER_FRAC


def banner_box(frame):
    small = cv2.resize(frame, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (8, 170, 190), (28, 255, 255))
    ys, xs = np.nonzero(mask)
    if len(xs) < 8:
        return None
    H, W = frame.shape[:2]
    x1 = max(0, int(np.percentile(xs, 2)) * 4 - 30)
    y1 = max(0, int(np.percentile(ys, 2)) * 4 - 70)
    y2 = min(H, int(np.percentile(ys, 98)) * 4 + 70)
    return x1, y1, W, y2


def photo_crop(frame, bbox):
    H, W = frame.shape[:2]
    x1, y1, x2, y2 = bbox
    w, h = x2 - x1, y2 - y1
    px = max(40, int(0.12 * w))
    py = max(70, int(1.6 * h))
    cx1, cx2 = max(0, int(x1 - px)), min(W, int(x2 + px))
    cy1, cy2 = max(0, int(y1 - py)), min(H, int(y2 + py))
    cw, ch = cx2 - cx1, cy2 - cy1
    need = int(cw / 4)
    if ch < need:
        extra = (need - ch) // 2
        cy1, cy2 = max(0, cy1 - extra), min(H, cy2 + extra)
    return frame[cy1:cy2, cx1:cx2]


def make_ocr():
    try:
        ocr = RapidOCR(intra_op_num_threads=CPU_CORES, inter_op_num_threads=1)
    except Exception:
        ocr = RapidOCR()
    seen = set()

    def walk(o, depth=0):
        if id(o) in seen or depth > 3:
            return
        seen.add(id(o))
        ops = getattr(o, "preprocess_op", None)
        if ops is not None:
            for op in (ops if isinstance(ops, (list, tuple)) else [ops]):
                if hasattr(op, "limit_side_len"):
                    op.limit_side_len = DET_SIDE
                    op.limit_type = "max"
        for v in list(getattr(o, "__dict__", {}).values()):
            if hasattr(v, "__dict__"):
                walk(v, depth + 1)

    walk(ocr)
    return ocr


def to_items(res):
    items = []
    for r in res:
        box, text = r[0], r[1]
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        items.append((min(xs), min(ys), max(xs), max(ys), str(text).upper()))
    return items


def join_items(items):
    if not items:
        return ""
    hs = sorted(i[3] - i[1] for i in items)
    lh = max(8, hs[len(hs) // 2])
    items = sorted(items, key=lambda i: (int(((i[1] + i[3]) / 2) // lh), i[0]))
    return " ".join(i[4] for i in items)


def group_line(anchor, items):
    box = [anchor[0], anchor[1], anchor[2], anchor[3]]
    h = anchor[3] - anchor[1]
    cy = (anchor[1] + anchor[3]) / 2
    texts = [anchor]
    pool = [i for i in items if i is not anchor and re.search(DASH, i[4])]
    changed = True
    while changed:
        changed = False
        for it in pool[:]:
            icy = (it[1] + it[3]) / 2
            if abs(icy - cy) > 0.6 * max(h, it[3] - it[1]):
                continue
            gap = max(it[0] - box[2], box[0] - it[2])
            if gap > 1.5 * h:
                continue
            box = [min(box[0], it[0]), min(box[1], it[1]), max(box[2], it[2]), max(box[3], it[3])]
            texts.append(it)
            pool.remove(it)
            changed = True
    return tuple(box), texts


DET_SCALE = 0.5


def ocr_lines(ocr, img):
    small = cv2.resize(img, None, fx=DET_SCALE, fy=DET_SCALE, interpolation=cv2.INTER_AREA)
    boxes, _ = ocr(small, use_det=True, use_cls=False, use_rec=False)
    H, W = img.shape[:2]
    lines = []
    for box in boxes or []:
        pts = np.array(box, np.float32) / DET_SCALE
        x1, y1 = (max(0, int(v)) for v in pts.min(axis=0))
        x2, y2 = min(W, int(pts[:, 0].max()) + 1), min(H, int(pts[:, 1].max()) + 1)
        if x2 - x1 < 20 or y2 - y1 < 8:
            continue
        res, _ = ocr(img[y1:y2, x1:x2], use_det=False, use_cls=False, use_rec=True)
        if res:
            lines.append((pts.tolist(), res[0][0]))
    return lines


def read_frame(ocr, frame):
    seen_bbox = None
    for mk in (None, blue_text):
        img = frame if mk is None else mk(frame)
        res = ocr_lines(ocr, img)
        if DEBUG:
            print("OCR:", " | ".join(str(r[1]) for r in (res or []))[:250])
        if not res:
            continue
        items = to_items(res)
        anchors = sorted((i for i in items if is_anchor(i[4])), key=lambda i: i[0] - i[2])
        for best in anchors:
            bbox, texts = group_line(best, items)
            line = join_items(texts)
            code = match_code(line, loose=True)
            if code:
                return code, bbox
            if looks_like_code(line) and seen_bbox is None:
                seen_bbox = bbox
    return None, seen_bbox


resolved = set()


CONFUSE = ["0ODQ", "1IL7", "8B", "5S", "2Z", "6G", "UV", "CG", "EF", "MN"]
FONT_FILES = [r"C:\Windows\Fonts\calibri.ttf",
              "/usr/share/fonts/truetype/crosextra/Carlito-Regular.ttf"]
_templates = {}


def normalize(mask):
    ys, xs = np.nonzero(mask > 127)
    m = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    img = cv2.resize(m, (40, 60), interpolation=cv2.INTER_AREA).astype(np.float32) / 255
    return cv2.GaussianBlur(img, (3, 3), 0), m.shape[1] / m.shape[0]


def templates():
    if not _templates:
        path = next((f for f in FONT_FILES if os.path.exists(f)), None)
        if path:
            font = ImageFont.truetype(path, 120)
            for ch in set("".join(CONFUSE)):
                im = Image.new("L", (200, 200), 0)
                ImageDraw.Draw(im).text((40, 20), ch, font=font, fill=255)
                _templates[ch] = normalize(np.array(im))
    return _templates


def fix_chars(zone, code):
    known = templates()
    if not known:
        return code
    gray = cv2.cvtColor(zone, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    boxes = [(int(st[0]), int(st[1]), int(st[2]), int(st[3]), n)
             for n, st in enumerate(stats) if n and st[4] > 150]
    if len(boxes) < 19:
        return code
    h = float(np.median([b[3] for b in boxes]))
    chars = sorted(b for b in boxes
                   if 0.85 * h <= b[3] <= 1.2 * h or (b[2] > 1.8 * b[3] and b[2] < h))
    if len(chars) != 19 or [i for i, b in enumerate(chars) if b[3] < 0.5 * h] != [4, 9, 14]:
        return code
    out, sure = list(code), True
    for i, ch in enumerate(code):
        group = set("".join(g for g in CONFUSE if ch in g))
        if not group:
            continue
        x, y, w, hh, n = chars[i]
        img, ratio = normalize((labels[y:y + hh, x:x + w] == n).astype(np.uint8) * 255)
        scores = sorted((float(np.mean((img - known[c][0]) ** 2)) + 0.3 * (ratio - known[c][1]) ** 2, c)
                        for c in group)
        if scores[0][0] < 0.8 * scores[1][0]:
            out[i] = scores[0][1]
        else:
            sure = False
    fixed = "".join(out)
    if sure:
        resolved.add(fixed)
    return fixed


def read_zone(ocr, frame, area):
    H, W = frame.shape[:2]
    l, t, r, b = area
    x1, y1, x2, y2 = int(W * l), int(H * t), int(W * r), int(H * b)
    zone = frame[y1:y2, x1:x2]
    for mk in (None, blue_text):
        img = zone if mk is None else mk(zone)
        res, _ = ocr(img, use_det=False, use_cls=False, use_rec=True)
        if not res:
            continue
        text = " ".join(str(v) for row in res for v in row if isinstance(v, str)).upper()
        if DEBUG:
            print("быстрое чтение:", text)
        code = match_code(text)
        if code:
            return fix_chars(zone, code), (x1, y1, x2, y2)
    return None, None


def read_fast(ocr, frame):
    first = (None, None)
    for area in list(FAST_ZONES):
        code, bbox = read_zone(ocr, frame, area)
        if code:
            if not is_same_coupon(code):
                return code, bbox
            if first[0] is None:
                first = (code, bbox)
    return first


def learn_zone(frame, bbox):
    """Запоминает место найденного купона, чтобы в следующий раз читать его сразу."""
    H, W = frame.shape[:2]
    zone = (max(0.0, bbox[0] / W - 0.006), max(0.0, bbox[1] / H - 0.004),
            min(1.0, bbox[2] / W + 0.006), min(1.0, bbox[3] / H + 0.004))
    if zone[3] - zone[1] > 0.14:
        return
    if any(max(abs(a - b) for a, b in zip(zone, z)) < 0.025 for z in FAST_ZONES):
        return
    FAST_ZONES.append(zone)
    del FAST_ZONES[2:-1]


def glyph_boxes(img_bgr):
    """Ищет 16 букв кода. Возвращает (рамки, маска) или (None, None)."""
    H = img_bgr.shape[0]
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0]

    def masks():
        yield cv2.inRange(hsv, (5, 110, 140), (28, 255, 255))
        yield cv2.inRange(hsv, (95, 90, 90), (130, 255, 255))
        for add in (0, 25, 45):
            yield ((gray > otsu + add) * 255).astype(np.uint8)
        yield ((gray <= otsu) * 255).astype(np.uint8)

    for m in masks():
        n, _, st, _ = cv2.connectedComponentsWithStats(m)
        boxes = [tuple(int(v) for v in st[i][:4]) for i in range(1, n) if st[i][4] >= 15 and st[i][3] >= 0.2 * H]
        if len(boxes) < 16:
            continue
        hmax = float(np.percentile([b[3] for b in boxes], 75))
        chars = sorted((b for b in boxes if 0.8 * hmax <= b[3] <= 1.35 * hmax), key=lambda b: b[0])
        if len(chars) == 16:
            return chars, m
    return None, None


def zero_or_o(img_bgr, mask, box):
    """Возвращает (символ, уверены ли)."""
    x, y, w, h = box
    glyph = mask[y:y + h, x:x + w] > 0
    center = glyph[int(h * 0.35):int(h * 0.65) + 1, int(w * 0.38):int(w * 0.62) + 1]
    if center.size and center.mean() > 0.15:
        return "0", True
    color = np.median(img_bgr[y:y + h, x:x + w][glyph], axis=0).astype(np.uint8)
    hue, sat, _ = cv2.cvtColor(color.reshape(1, 1, 3), cv2.COLOR_BGR2HSV)[0, 0]
    ratio = w / h
    border = 0.8 if (5 <= hue <= 28 and sat > 110) else 0.68
    return ("O" if ratio >= border else "0"), abs(ratio - border) > 0.02


def fix_zero_o(frame, bbox, code):
    """Различает 0 и O по форме буквы на картинке.
    Если уверенности нет, variants() добавит кнопку со вторым вариантом."""
    if "0" not in code and "O" not in code:
        return code
    try:
        H, W = frame.shape[:2]
        x1, y1, x2, y2 = (int(v) for v in bbox)
        crop = frame[max(0, y1):min(H, y2), max(0, x1):min(W, x2)]
        crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        chars, mask = glyph_boxes(crop)
        raw = code.replace("-", "")
        if not chars or len(raw) != 16:
            resolved.discard(code)
            return code
        out, sure = list(raw), True
        for i, c in enumerate(raw):
            if c in "0O":
                out[i], ok = zero_or_o(crop, mask, chars[i])
                sure = sure and ok
        fixed = "-".join("".join(out[k:k + 4]) for k in range(0, 16, 4))
        if sure:
            resolved.add(fixed)
        else:
            resolved.discard(fixed)
        if DEBUG and fixed != code:
            print(f"0/O: {code} -> {fixed}")
        return fixed
    except Exception as e:
        resolved.discard(code)
        if DEBUG:
            print("fix_zero_o:", e)
        return code


def variants(code):
    if code in resolved or ("0" not in code and "O" not in code):
        return ""
    alt = [code.replace("0", "O"), code.replace("O", "0")]
    return "\nЕсли не подошёл (O/0): " + " или ".join(f"`{a}`" for a in alt if a != code)


def read_smart(ocr, frame, trig):
    if trig:
        box = banner_box(frame)
        if box:
            x1, y1, x2, y2 = box
            code, b = read_frame(ocr, frame[y1:y2, x1:x2])
            bbox = (b[0] + x1, b[1] + y1, b[2] + x1, b[3] + y1) if b else None
            if bbox:
                return code, bbox
    return read_frame(ocr, frame)


NO_START = 45 * 60
NO_FRAMES = 5 * 60
found_count = 0
missed = {}
last_error = {}
watch_started = 0.0


def tell_admin(text):
    try:
        r = session.post(f"{API}/sendMessage", data={"chat_id": ADMIN_ID, "text": text}, timeout=10)
        if r.ok:
            remember_service(ADMIN_ID, r)
    except Exception as e:
        print("Не удалось написать админу:", type(e).__name__)


def write_status(running, stamp):
    if not (GIST_ID and GIST_TOKEN):
        return
    data = {"running": running, "updated": time.time(), "last_frame": stamp, "found": found_count}
    try:
        requests.patch(f"https://api.github.com/gists/{GIST_ID}",
                       headers={"Authorization": f"Bearer {GIST_TOKEN}", "Accept": "application/vnd.github+json"},
                       json={"files": {"status.json": {"content": json.dumps(data)}}}, timeout=20).raise_for_status()
    except Exception as e:
        print("Статус не записан:", type(e).__name__)


last_stamp = 0.0


def monitor(reader):
    global last_stamp
    alerted = False
    written = 0.0
    while True:
        now = time.time()
        last_stamp = reader.stamp
        bad = now - reader.stamp > NO_FRAMES if reader.stamp else now - watch_started > NO_START
        if bad and not alerted:
            tell_admin("⚠️ Нет картинки: " + ("стрим оборвался или уже закончился" if reader.stamp
                                               else "стрим так и не открылся"))
        elif alerted and not bad:
            tell_admin("✅ Картинка снова есть")
        alerted = bad
        if now - written >= 60:
            written = now
            write_status(True, reader.stamp)
        time.sleep(10)


def finish():
    if not watch_started:
        return
    write_status(False, last_stamp)
    lines = [f"ID {cid}: {reason} (раз: {n})" for cid, c in list(missed.items()) for reason, n in c.items()]
    report = "\n".join(lines) if lines else "ошибок отправки кодов не было"
    tell_admin(f"📊 Слежка завершена\nКупонов найдено: {found_count}\nНе дошло:\n{report}"[:4000])


def main():
    global watch_started
    if not BOT_TOKEN or not CHAT_IDS:
        sys.exit("Не заданы BOT_TOKEN / CHAT_IDS (переменные окружения)")
    page = (sys.argv[1] if len(sys.argv) > 1 else STREAM_URL) or input("Вставь ссылку на стрим: ")
    page = page.strip()
    limit_resources()
    ocr = make_ocr()

    refresh_paid()
    threading.Thread(target=paid_loop, daemon=True).start()
    threading.Thread(target=keep_alive, daemon=True).start()
    threading.Thread(target=check_telegram, daemon=True).start()

    h = int(FRAME_H * (CROP[3] - CROP[1]))
    w = int(FRAME_W * (CROP[2] - CROP[0]))
    print("Прогрев распознавания...")
    dummy = np.full((h, w, 3), 255, np.uint8)
    cv2.putText(dummy, "ABCD-1234-EFGH-5678", (20, h // 2),
                cv2.FONT_HERSHEY_SIMPLEX, 2, (0, 0, 0), 4)
    for _ in range(3):
        read_frame(ocr, dummy)
    print("Готово. Слежу... (Ctrl+C для выхода)")

    reader = StreamReader(page)
    watch_started = time.time()
    threading.Thread(target=monitor, args=(reader,), daemon=True).start()
    saved = False
    seen_stamp = 0.0
    last_scan = 0.0
    hold_until = 0.0
    unread = 0
    unread_block = 0.0
    cur = None
    trig_since = None
    last_trig = 0.0

    while True:
        try:
            now = time.time()
            if DEADLINE and now > DEADLINE:
                print("Время смены вышло, завершаюсь.")
                sys.exit(0)
            if reader.stamp and now - reader.stamp > END_AFTER:
                print("Стрим закончился, завершаюсь.")
                sys.exit(0)
            if now < hold_until:
                time.sleep(0.05)
                continue

            if reader.frame is None or reader.stamp == seen_stamp:
                time.sleep(0.05)
                continue
            seen_stamp = reader.stamp
            frame = crop_frame(reader.frame)
            if not saved:
                cv2.imwrite("debug_region.png", frame)
                saved = True
                print("Первый кадр сохранён в debug_region.png")
            now = time.time()

            trig = orange_trigger(frame) if USE_COLOR else False
            if trig:
                if trig_since is None:
                    trig_since = now
                last_trig = now
            elif now - last_trig > 2.0:
                trig_since = None
            if not USE_COLOR:
                interval = FULL_SCAN
            elif not trig:
                interval = PERIODIC
            elif cur and now < cur["until"]:
                interval = 0.3
            elif now - trig_since < FAST_WINDOW:
                interval = 0.1
            else:
                interval = SLOW
            t0 = time.time()
            code, bbox = read_fast(ocr, frame) if (trig or not USE_COLOR) else (None, None)
            if code:
                t_scan = time.time() - t0
                if SCAN_LOG:
                    print(f"быстрый скан: {t_scan:.2f} с, код={code}")
            else:
                if now - last_scan < interval:
                    time.sleep(0.03)
                    continue
                last_scan = now

                t0 = time.time()
                code, bbox = read_smart(ocr, frame, trig)
                t_scan = time.time() - t0
                last_scan = time.time()
                if SCAN_LOG:
                    print(f"скан: плашка={'да' if trig else 'нет'}, {t_scan:.2f} с, код={code or '-'}")

            if bbox is None:
                unread = 0
                continue

            if not code:
                unread += 1
                if unread >= 3 and now > unread_block:
                    unread = 0
                    unread_block = now + 10
                    send_unread(photo_crop(frame, bbox))
                continue
            unread = 0
            if bbox is not None:
                code = fix_zero_o(frame, bbox, code)

            if is_same_coupon(code):
                if cur and now < cur["until"]:
                    cur["counts"][code] += 1
                    c = cur["counts"]
                    if (not cur["fixed"] and code != cur["first"]
                            and similar(code, cur["first"]) >= SAME
                            and c[code] >= 2 and c[code] > c[cur["first"]]):
                        cur["fixed"] = True
                        sent_codes.append(code)
                        deliver(code, correction=True)
                else:
                    hold_until = time.time() + 3.0
                continue

            cv2.imwrite("last_coupon.png", frame)
            H, W = frame.shape[:2]
            print("место кода: " + ", ".join(f"{v:.3f}" for v in
                  (bbox[0] / W, bbox[1] / H, bbox[2] / W, bbox[3] / H))
                  + f" (распознавание {t_scan:.2f} с)")
            learn_zone(frame, bbox)
            sent_codes.append(code)
            cur = {"first": code, "counts": Counter({code: 1}),
                   "until": time.time() + REFINE, "fixed": False}
            deliver(code, photo_crop(frame, bbox),
                    info=f"распознавание {t_scan:.2f} с")

        except KeyboardInterrupt:
            raise
        except Exception as e:
            print("Ошибка в цикле:", e)
            time.sleep(0.2)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Остановлено.")
    finally:
        finish()
