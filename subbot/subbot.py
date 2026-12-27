import os, re, sys, json, time, threading, html, traceback
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
FREE_IDS = [c.strip() for c in os.environ.get("CHAT_IDS", "").split(",") if c.strip()]
ADMIN_ID = FREE_IDS[0] if FREE_IDS else ""
GIST_ID = os.environ.get("GIST_ID", "")
GIST_TOKEN = os.environ.get("GIST_TOKEN", "")
PRICE = int(os.environ.get("PRICE_STARS", "150"))
DAYS = int(os.environ.get("DAYS", "30"))
DELETE_AFTER_HOURS = max(1, min(47, int(os.environ.get("DELETE_AFTER_HOURS", "1"))))
DELETE_AFTER_SECONDS = DELETE_AFTER_HOURS * 3600
PORT = int(os.environ.get("PORT", "7860"))
CRYPTO_TOKEN = os.environ.get("CRYPTO_TOKEN", "")
PRICE_RUB = os.environ.get("PRICE_RUB", "249")
CRYPTO_HOST = os.environ.get("CRYPTO_HOST", "https://pay.crypt.bot").rstrip("/")
KASPI_PHONE = os.environ.get("KASPI_PHONE", "")
KASPI_NAME = os.environ.get("KASPI_NAME", "")
PRICE_KZT = os.environ.get("PRICE_KZT", "")
KASPI_ON = bool(KASPI_PHONE and PRICE_KZT)
ADMIN_CONTACT = os.environ.get("ADMIN_CONTACT", "").lstrip("@")
CHANNEL_ID = os.environ.get("CHANNEL_ID", "").strip()
FILE = "subscribers.json"
API = f"https://api.telegram.org/bot{BOT_TOKEN}"
GH = {"Authorization": f"Bearer {GIST_TOKEN}", "Accept": "application/vnd.github+json"}
MSK = timezone(timedelta(hours=3))
S = requests.Session()


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def fmt(ts):
    return datetime.fromtimestamp(ts, MSK).strftime("%d.%m.%Y %H:%M МСК")


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.data = {"users": {}, "charges": {}, "crypto_pending": {}, "kaspi_pending": {}, "kaspi_seq": 0, "delete_queue": []}
        self.dirty = False

    def load(self):
        r = requests.get(f"https://api.github.com/gists/{GIST_ID}", headers=GH, timeout=20)
        r.raise_for_status()
        f = r.json()["files"].get(FILE)
        if not f:
            raise RuntimeError(f"В Gist нет файла {FILE}")
        txt = requests.get(f["raw_url"], headers=GH, timeout=20).text if f.get("truncated") else f["content"]
        d = json.loads(txt or "{}")
        d.setdefault("users", {})
        d.setdefault("charges", {})
        d.setdefault("crypto_pending", {})
        d.setdefault("kaspi_pending", {})
        d.setdefault("kaspi_seq", 0)
        d.setdefault("delete_queue", [])
        self.data = d

    def _push(self):
        with self.lock:
            payload = json.dumps(self.data, ensure_ascii=False, indent=1)
        r = requests.patch(f"https://api.github.com/gists/{GIST_ID}", headers=GH, timeout=20,
                           json={"files": {FILE: {"content": payload}}})
        r.raise_for_status()

    def touch(self):
        self.dirty = True
        try:
            self._push()
            self.dirty = False
        except Exception as e:
            log("Gist: не сохранилось, повторю:", type(e).__name__)

    def flusher(self):
        while True:
            time.sleep(30)
            if self.dirty:
                try:
                    self._push()
                    self.dirty = False
                except Exception as e:
                    log("Gist: повтор не удался:", type(e).__name__)


store = Store()


def user(uid):
    return store.data["users"].setdefault(str(uid), {"until": 0})


def is_active(uid):
    return store.data["users"].get(str(uid), {}).get("until", 0) > time.time()


def queue_message_deletion(chat_id, message_id):
    if chat_id is None or message_id is None:
        return
    try:
        item = {"chat_id": int(chat_id), "message_id": int(message_id),
                "delete_at": int(time.time()) + DELETE_AFTER_SECONDS}
        with store.lock:
            queue = store.data.setdefault("delete_queue", [])
            if not any(x.get("chat_id") == item["chat_id"] and x.get("message_id") == item["message_id"] for x in queue):
                queue.append(item)
            store.dirty = True
    except Exception as e:
        log("delete queue:", type(e).__name__)


def keep_message(chat_id, message_id):
    try:
        key = (int(chat_id), int(message_id))
    except (TypeError, ValueError):
        return
    with store.lock:
        queue = store.data.get("delete_queue", [])
        rest = [x for x in queue if (x.get("chat_id"), x.get("message_id")) != key]
        if len(rest) != len(queue):
            store.data["delete_queue"] = rest
            store.dirty = True


def tg(method, keep=False, **p):
    for k, v in list(p.items()):
        if isinstance(v, (dict, list)):
            p[k] = json.dumps(v, ensure_ascii=False)
    try:
        r = S.post(f"{API}/{method}", data=p, timeout=65)
        j = r.json()
    except Exception as e:
        log(f"tg {method}: {type(e).__name__}")
        return {"ok": False}
    if not j.get("ok"):
        log(f"tg {method}: {j.get('description')}")
    elif not keep and method in {"sendMessage", "sendPhoto", "sendDocument", "sendInvoice",
                                 "copyMessage", "forwardMessage"}:
        result = j.get("result") or {}
        message_id = result.get("message_id")
        if message_id is not None:
            queue_message_deletion(p.get("chat_id"), message_id)
    return j


watcher_done = set()


def cleanup_watcher():
    try:
        r = requests.get(f"https://api.github.com/gists/{GIST_ID}", headers=GH, timeout=20)
        r.raise_for_status()
        f = r.json()["files"].get("watcher_msgs.json")
        items = json.loads(f["content"]) if f else []
    except Exception as e:
        log("cleanup watcher:", type(e).__name__)
        return
    now = time.time()
    for chat_id, message_id, delete_at in items:
        if delete_at <= now and (chat_id, message_id) not in watcher_done:
            tg("deleteMessage", chat_id=chat_id, message_id=message_id)
            watcher_done.add((chat_id, message_id))


def cleanup_messages():
    while True:
        time.sleep(60)
        cleanup_watcher()
        now = int(time.time())
        with store.lock:
            queue = list(store.data.get("delete_queue", []))
        if not queue:
            continue
        due = [item for item in queue if item.get("delete_at", now + 1) <= now]
        if not due:
            continue
        processed = set()
        for item in due:
            result = tg("deleteMessage", chat_id=item.get("chat_id"), message_id=item.get("message_id"))
            processed.add((item.get("chat_id"), item.get("message_id")))
            if not result.get("ok"):
                log("cleanup: сообщение не удалено:", item.get("chat_id"), item.get("message_id"),
                    result.get("description", "unknown error"))
        with store.lock:
            store.data["delete_queue"] = [
                item for item in store.data.get("delete_queue", [])
                if (item.get("chat_id"), item.get("message_id")) not in processed
            ]
            store.dirty = True


def send(chat, text, kb=None, keep=False):
    p = {"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if kb:
        p["reply_markup"] = {"inline_keyboard": kb}
    return tg("sendMessage", keep=keep, **p)


def pay_kb(status=True):
    kb = [[{"text": f"⭐ Оплатить {PRICE} Stars — {DAYS} дн.", "callback_data": "pay"}]]
    if CRYPTO_TOKEN:
        kb.append([{"text": f"₿ Оплатить {PRICE_RUB} ₽ криптой — {DAYS} дн.", "callback_data": "paycrypto"}])
    if KASPI_ON:
        kb.append([{"text": f"🟥 Kaspi (Казахстан) — {PRICE_KZT} ₸", "callback_data": "paykaspi"}])
    if status:
        kb.append([{"text": "📅 Моя подписка", "callback_data": "status"}])
    return kb


def status_text(uid):
    if str(uid) in FREE_IDS:
        return "✅ У тебя бесплатный доступ без ограничений."
    u = store.data["users"].get(str(uid))
    if u and u.get("until", 0) > time.time():
        return f"✅ Подписка активна до <b>{fmt(u['until'])}</b>."
    if u and u.get("until", 0):
        return f"❌ Подписка закончилась {fmt(u['until'])}."
    return "❌ Подписки нет."


def send_invoice(uid):
    tg("sendInvoice", chat_id=uid, title=f"Подписка на {DAYS} дней",
       description=f"Коды купонов в Telegram во время стримов. Срок: {DAYS} дней. "
                   "Если подписка уже есть, срок продлится.",
       payload=f"sub:{uid}:{int(time.time())}", currency="XTR",
       prices=[{"label": f"{DAYS} дней", "amount": PRICE}])


USER_COMMANDS = [
    {"command": "start", "description": "Меню и оплата"},
    {"command": "support", "description": "Написать админу"},
]
ADMIN_COMMANDS = USER_COMMANDS + [
    {"command": "add", "description": "Дать доступ: ID дни"},
    {"command": "del", "description": "Отключить: ID"},
    {"command": "check", "description": "Заявки Kaspi"},
    {"command": "pays", "description": "Платежи: ID"},
    {"command": "refund", "description": "Вернуть звёзды: ID"},
    {"command": "list", "description": "Подписчики и статистика"},
    {"command": "send", "description": "Рассылка: текст"},
    {"command": "bot", "description": "Работает ли слежка"},
    {"command": "chat", "description": "Поддержка: включить или остановить"},
    {"command": "close", "description": "Завершить чат: ID"},
    {"command": "mute", "description": "Замьютить: ID минуты"},
    {"command": "unmute", "description": "Размьютить: ID"},
]
ALIASES = {"/add": "/grant", "/del": "/revoke", "/check": "/pending", "/pays": "/payments", "/send": "/broadcast"}


def setup_menu():
    tg("setMyCommands", commands=USER_COMMANDS)
    tg("setMyCommands", commands=ADMIN_COMMANDS, scope={"type": "chat", "chat_id": int(ADMIN_ID)})
    tg("setChatMenuButton", menu_button={"type": "commands"})


def start_text():
    where = "в наш закрытый канал" if CHANNEL_ID else "тебе в этот чат"
    t = (f"👋 Привет! Этот бот присылает коды купонов со стримов и из канала Case-Battle {where} "
         "сразу, как они появляются.\n\n"
         f"Подписка на {DAYS} дней:\n• <b>{PRICE} ⭐</b> звёздами Telegram")
    if CRYPTO_TOKEN:
        t += f"\n• <b>{PRICE_RUB} ₽</b> криптой (USDT, TON и др., по текущему курсу)"
    if KASPI_ON:
        t += f"\n• <b>{PRICE_KZT} ₸</b> переводом на Kaspi (для Казахстана)"
    return t + "\nКоды со стрима удаляются через 3 минуты, из канала Case-Battle через 5 минут."


def credit(uid, key, info, frm=None):
    uid = str(uid)
    with store.lock:
        if key in store.data["charges"]:
            return None
        u = user(uid)
        u["until"] = max(time.time(), u.get("until", 0)) + DAYS * 86400
        if frm:
            u["name"] = frm.get("first_name", u.get("name", ""))
            u["username"] = frm.get("username", u.get("username", ""))
        u.pop("reminded", None)
        u.pop("expired_notified", None)
        store.data["charges"][key] = {**info, "user": uid, "ts": int(time.time())}
        until = u["until"]
    store.touch()
    return until


def notify_paid(uid, until, summary, key):
    send(uid, f"✅ Оплата получена! Подписка активна до <b>{fmt(until)}</b>.\n"
              + ("Коды выходят в закрытом канале." if CHANNEL_ID else
                 "Коды будут приходить сюда во время стримов."), keep=True)
    send_channel_link(uid)
    if ADMIN_ID:
        u = store.data["users"].get(str(uid), {})
        who = f"@{u['username']}" if u.get("username") else html.escape(u.get("name", ""))
        send(ADMIN_ID, f"💰 Оплата {summary} от {who} (<code>{uid}</code>)\n"
                       f"До {fmt(until)}\nID платежа: <code>{key}</code>", keep=True)


def on_paid(m):
    uid = str(m["from"]["id"])
    sp = m["successful_payment"]
    charge = sp["telegram_payment_charge_id"]
    if not sp.get("invoice_payload", "").startswith(f"sub:{uid}:"):
        log("Платёж с чужим payload, пропускаю:", charge)
        return
    until = credit(uid, charge, {"kind": "stars", "stars": sp["total_amount"]}, m["from"])
    if until:
        notify_paid(uid, until, f"{sp['total_amount']} ⭐", charge)


def crypto_call(method, **params):
    try:
        r = S.post(f"{CRYPTO_HOST}/api/{method}", json=params, timeout=30,
                   headers={"Crypto-Pay-API-Token": CRYPTO_TOKEN})
        j = r.json()
    except Exception as e:
        log(f"crypto {method}: {type(e).__name__}")
        return None
    if not j.get("ok"):
        log(f"crypto {method}: {j.get('error')}")
        return None
    return j["result"]


def send_crypto_invoice(uid, frm=None):
    inv = crypto_call("createInvoice", currency_type="fiat", fiat="RUB", amount=str(PRICE_RUB),
                      accepted_assets="USDT,TON,USDC,TRX,BTC,ETH,LTC",
                      description=f"Подписка на {DAYS} дней", payload=f"sub:{uid}",
                      expires_in=3600, allow_comments=False, allow_anonymous=False)
    if not inv:
        return send(uid, "Не получилось создать счёт, попробуй чуть позже или оплати звёздами.")
    with store.lock:
        store.data["crypto_pending"][str(inv["invoice_id"])] = {
            "user": str(uid), "ts": int(time.time()),
            "name": (frm or {}).get("first_name", ""), "username": (frm or {}).get("username", "")}
    store.touch()
    url = inv.get("bot_invoice_url") or inv.get("pay_url")
    send(uid, f"Счёт на <b>{PRICE_RUB} ₽</b> создан. Выбери монету и оплати в течение часа. "
              "Доступ включится сам, как только платёж пройдёт.",
         [[{"text": "Оплатить в CryptoBot", "url": url}]])


def crypto_poller():
    while True:
        time.sleep(10)
        try:
            pend = dict(store.data["crypto_pending"])
            if not pend:
                continue
            res = crypto_call("getInvoices", invoice_ids=",".join(pend))
            items = res.get("items", []) if isinstance(res, dict) else (res or [])
            changed = False
            for it in items:
                iid = str(it["invoice_id"])
                p = pend.get(iid)
                if not p:
                    continue
                if it["status"] == "paid":
                    until = credit(p["user"], f"crypto:{iid}",
                                   {"kind": "crypto", "rub": PRICE_RUB,
                                    "paid": f"{it.get('paid_amount', '?')} {it.get('paid_asset', '')}".strip()},
                                   {"first_name": p.get("name", ""), "username": p.get("username", "")})
                    if until:
                        notify_paid(p["user"], until,
                                    f"{PRICE_RUB} ₽ ({it.get('paid_amount', '?')} {it.get('paid_asset', '')})",
                                    f"crypto:{iid}")
                    store.data["crypto_pending"].pop(iid, None)
                    changed = True
                elif it["status"] == "expired":
                    store.data["crypto_pending"].pop(iid, None)
                    changed = True
            for iid, p in pend.items():
                if time.time() - p["ts"] > 2 * 86400:
                    store.data["crypto_pending"].pop(iid, None)
                    changed = True
            if changed:
                store.touch()
        except Exception:
            log("crypto_poller:", traceback.format_exc())


broadcast_pending = {}


def broadcast_targets(only_active):
    ids = set(store.data["users"].keys())
    if only_active:
        ids = {i for i in ids if is_active(i)}
    else:
        ids |= set(FREE_IDS)
    ids.discard(str(ADMIN_ID))
    return sorted(ids)


def broadcast_prepare(raw):
    body = raw.split(None, 1)[1] if len(raw.split(None, 1)) > 1 else ""
    only_active = body.lower().startswith("active ")
    if only_active:
        body = body[7:]
    body = body.strip()
    if not body:
        return send(ADMIN_ID, "Формат: <code>/broadcast текст</code> (всем, кто писал боту)\n"
                              "или <code>/broadcast active текст</code> (только с активной подпиской).")
    n = len(broadcast_targets(only_active))
    broadcast_pending["x"] = {"text": body, "active": only_active}
    send(ADMIN_ID, f"Так увидят получатели ({n} чел.):\n\n{html.escape(body)}",
         [[{"text": f"📣 Отправить {n}", "callback_data": "bcok"},
           {"text": "Отмена", "callback_data": "bcno"}]])


def broadcast_run(text, only_active):
    ids = broadcast_targets(only_active)
    ok = bad = 0
    for i in ids:
        for _ in range(3):
            j = tg("sendMessage", chat_id=i, text="📣 " + html.escape(text), parse_mode="HTML")
            wait = (j.get("parameters") or {}).get("retry_after")
            if not wait:
                break
            time.sleep(wait + 0.5)
        if j.get("ok"):
            ok += 1
        else:
            bad += 1
        time.sleep(0.1)
    send(ADMIN_ID, f"Рассылка завершена: доставлено {ok}, не доставлено {bad} (заблокировали бота или не писали ему).")


CHAT_TTL = 6 * 3600
chat_open = {}
support_map = {}


def end_kb():
    return [[{"text": "❌ Завершить чат", "callback_data": "support_end"}]]


def support_kb():
    kb = [[{"text": "✉️ Написать админу", "callback_data": "support"}]]
    if ADMIN_CONTACT:
        kb.append([{"text": f"Или напрямую: @{ADMIN_CONTACT}", "url": f"https://t.me/{ADMIN_CONTACT}"}])
    return kb


SUPPORT_KEEP = 24 * 3600


def support_mark(uid, chat_id, result):
    message_id = result.get("result", {}).get("message_id") if isinstance(result, dict) else result
    if message_id is None or chat_id is None:
        return
    queue_message_deletion(chat_id, message_id)
    with store.lock:
        for x in store.data.get("delete_queue", []):
            if x.get("chat_id") == int(chat_id) and x.get("message_id") == int(message_id):
                x["sup"] = str(uid)
                x["delete_at"] = int(time.time()) + SUPPORT_KEEP
        store.dirty = True


def support_purge(uid):
    with store.lock:
        for x in store.data.get("delete_queue", []):
            if x.get("sup") == str(uid):
                x["delete_at"] = int(time.time())
        store.dirty = True


def support_open(uid):
    c = chat_open.get(str(uid))
    if c and time.time() - c["ts"] < CHAT_TTL:
        return c
    chat_open.pop(str(uid), None)
    return None


def support_start(uid):
    chat_open[str(uid)] = {"ts": time.time(), "n": 0}
    r = send(uid, "💬 Ты в чате с админом. Пиши сколько нужно: текст, фото, скриншоты. "
                  "Ответы придут сюда.\n\nЧтобы выйти, нажми кнопку или отправь /stop.", end_kb())
    support_mark(uid, uid, r)


def support_end(uid, by_admin=False):
    if chat_open.pop(str(uid), None) is None and not by_admin:
        return send(uid, "Чат с админом и так закрыт.")
    support_purge(uid)
    send(uid, "Админ завершил чат. Если понадобится, нажми /support." if by_admin
         else "Чат с админом закрыт. Если понадобится, нажми /support.")


def support_relay(m):
    uid = str(m["from"]["id"])
    c = support_open(uid)
    if not c:
        return
    c["ts"] = time.time()
    who = f"@{m['from']['username']}" if m["from"].get("username") else html.escape(m["from"].get("first_name", ""))
    kb = [[{"text": "👤 Профиль", "url": f"https://t.me/{m['from']['username']}"}]] if m["from"].get("username") else None
    head = f"✉️ Сообщение от {who}\nID: <code>{uid}</code>"
    tail = "\n\n<i>Чтобы ответить, нажми «Ответить» на это сообщение.</i>"
    if m.get("text"):
        text = head + "\n\n" + html.escape(m["text"]) + tail
        r = send(ADMIN_ID, text, kb)
        if not r.get("ok") and kb:
            r = send(ADMIN_ID, text)
        sent = [r]
    else:
        r1 = send(ADMIN_ID, head + tail, kb)
        if not r1.get("ok") and kb:
            r1 = send(ADMIN_ID, head + tail)
        r2 = tg("copyMessage", chat_id=ADMIN_ID, from_chat_id=m["chat"]["id"], message_id=m["message_id"])
        sent = [r1, r2]
    support_mark(uid, m["chat"]["id"], m["message_id"])
    for r in sent:
        if r.get("ok"):
            support_map[r["result"]["message_id"]] = uid
            support_mark(uid, ADMIN_ID, r)
    if all(r.get("ok") for r in sent):
        if c["n"] == 0:
            support_mark(uid, uid, send(uid, "Передал админу. Можешь писать дальше, ответ придёт сюда.", end_kb()))
        c["n"] += 1
    else:
        log("support_relay: не доставлено админу:", [r.get("description") for r in sent])
        send(uid, "Не получилось передать сообщение, попробуй позже.")


def support_reply(m):
    rep = m.get("reply_to_message") or {}
    target = support_map.get(rep.get("message_id"))
    if not target:
        found = re.search(r"ID: (\d+)", rep.get("text", ""))
        target = found.group(1) if found else None
    if not target:
        return False
    if m.get("text"):
        r = send(target, "💬 Ответ администратора:\n\n" + html.escape(m["text"]), end_kb())
    else:
        r = tg("copyMessage", chat_id=target, from_chat_id=m["chat"]["id"], message_id=m["message_id"],
               reply_markup={"inline_keyboard": end_kb()})
    if r.get("ok"):
        chat_open[str(target)] = {"ts": time.time(), "n": 1}
        support_mark(target, ADMIN_ID, m["message_id"])
        support_mark(target, target, r)
        support_mark(target, ADMIN_ID, send(ADMIN_ID, "Отправлено."))
    else:
        send(ADMIN_ID, "Не доставлено: " + html.escape(str(r.get("description"))))
    return True


kaspi_wait = {}


def kaspi_instructions(uid):
    kaspi_wait[str(uid)] = time.time()
    name = f"\n    Получатель: <b>{html.escape(KASPI_NAME)}</b>" if KASPI_NAME else ""
    send(uid, f"Оплата переводом на Kaspi (работает для плательщиков из Казахстана).\n\n"
              f"1. Переведи <b>{PRICE_KZT} ₸</b> на Kaspi: <code>{html.escape(KASPI_PHONE)}</code>{name}\n"
              "   (перед переводом сверь имя получателя в приложении)\n"
              f"2. В комментарии к переводу напиши свой ID: <code>{uid}</code>\n"
              "3. Пришли сюда скриншот чека (фото).\n\n"
              f"После проверки доступ включится на {DAYS} дней.")


def on_kaspi_photo(m):
    uid = str(m["from"]["id"])
    if not KASPI_ON or not ADMIN_ID:
        return
    if any(p["user"] == uid for p in store.data["kaspi_pending"].values()):
        return send(uid, "Твоя заявка уже на проверке, подожди немного.")
    if time.time() - kaspi_wait.get(uid, 0) > 86400:
        return
    if m.get("photo"):
        kind, file_id = "photo", m["photo"][-1]["file_id"]
    else:
        kind, file_id = "document", m["document"]["file_id"]
    keep_message(m["chat"]["id"], m["message_id"])
    with store.lock:
        store.data["kaspi_seq"] += 1
        req = str(store.data["kaspi_seq"])
        store.data["kaspi_pending"][req] = {"user": uid, "ts": int(time.time()), "kind": kind, "file_id": file_id,
                                            "name": m["from"].get("first_name", ""),
                                            "username": m["from"].get("username", "")}
    store.touch()
    kaspi_wait.pop(uid, None)
    show_kaspi_request(req)
    send(uid, "Чек получен, проверяю. Обычно это занимает недолго.")


def show_kaspi_request(req):
    p = store.data["kaspi_pending"].get(req)
    if not p:
        return
    uid = p["user"]
    shot = None
    if p.get("file_id"):
        method = "sendPhoto" if p["kind"] == "photo" else "sendDocument"
        r = tg(method, keep=True, chat_id=ADMIN_ID, caption=f"Чек к заявке №{req}, ID {uid}",
               **{p["kind"]: p["file_id"]})
        if r.get("ok"):
            shot = r["result"]["message_id"]
    who = f"@{p['username']}" if p.get("username") else html.escape(p.get("name", ""))
    note = "" if p.get("file_id") else "\nЧек старой заявки бот не сохранил: поищи в чате или проверь по Kaspi."
    r = send(ADMIN_ID, f"🟥 Kaspi №{req}: {PRICE_KZT} ₸ от {who} (<code>{uid}</code>), {fmt(p['ts'])}\n"
                       f"Сверь перевод в приложении Kaspi: сумма и комментарий <code>{uid}</code>.{note}",
             [[{"text": "✅ Подтвердить", "callback_data": f"kok:{req}"},
               {"text": "❌ Отклонить", "callback_data": f"kno:{req}"}]], keep=True)
    with store.lock:
        if r.get("ok"):
            p.setdefault("admin_msgs", []).append([shot, r["result"]["message_id"]])
    store.touch()


def show_pending():
    reqs = sorted(store.data["kaspi_pending"], key=int)
    if not reqs:
        return send(ADMIN_ID, "Заявок Kaspi на проверке нет.")
    send(ADMIN_ID, f"Заявок на проверке: {len(reqs)}" + (" (показываю первые 10)" if len(reqs) > 10 else ""))
    for req in reqs[:10]:
        for pair in store.data["kaspi_pending"].get(req, {}).pop("admin_msgs", []):
            for mid in pair:
                if mid:
                    delete_msg(ADMIN_ID, mid)
        show_kaspi_request(req)
        time.sleep(0.1)


def last_stars_payment(uid):
    rows = [(c.get("ts", 0), k) for k, c in list(store.data["charges"].items())
            if c.get("user") == uid and c.get("kind") == "stars" and not c.get("refunded")]
    return max(rows) if rows else None


def ask_refund(uid):
    p = last_stars_payment(uid)
    if not p:
        return send(ADMIN_ID, "Нет платежей звёздами, которые можно вернуть.")
    ts, key = p
    stars = store.data["charges"][key].get("stars")
    send(ADMIN_ID, f"Вернуть {stars} ⭐ за {fmt(ts)} человеку <code>{html.escape(uid)}</code>?",
         [[{"text": "↩️ Да, вернуть", "callback_data": f"rf:{uid}:{ts}"}]])


def show_payments(uid):
    rows = sorted(((c.get("ts", 0), k, c) for k, c in list(store.data["charges"].items()) if c.get("user") == uid),
                  reverse=True)
    if not rows:
        return send(ADMIN_ID, f"Платежей от <code>{html.escape(uid)}</code> нет.")
    lines = [f"Платежи <code>{html.escape(uid)}</code> (всего {len(rows)}):"]
    for ts, key, c in rows[:15]:
        kind = c.get("kind")
        amount = (f"{c.get('stars')} ⭐" if kind == "stars" else
                  f"{c.get('rub')} ₽ крипта" if kind == "crypto" else f"{c.get('kzt')} ₸ Kaspi")
        mark = " (возвращён)" if c.get("refunded") else ""
        lines.append(f"\n{fmt(ts)}: {amount}{mark}\n<code>{html.escape(key)}</code>")
    send(ADMIN_ID, "\n".join(lines))


def kaspi_cleanup(p, ok):
    for shot, ask in p.get("admin_msgs", []):
        delete_msg(ADMIN_ID, ask)
        if shot and not ok:
            queue_message_deletion(ADMIN_ID, shot)


def kaspi_decide(req, ok):
    with store.lock:
        p = store.data["kaspi_pending"].pop(req, None)
    if not p:
        return send(ADMIN_ID, "Эта заявка уже обработана.")
    uid = p["user"]
    kaspi_cleanup(p, ok)
    if not ok:
        store.touch()
        send(ADMIN_ID, f"Заявка <code>{uid}</code> отклонена.")
        return send(uid, "Платёж не подтверждён. Если это ошибка, нажми кнопку ниже и напиши админу.", support_kb())
    until = credit(uid, f"kaspi:{req}", {"kind": "kaspi", "kzt": PRICE_KZT},
                   {"first_name": p.get("name", ""), "username": p.get("username", "")})
    if not until:
        return
    notify_paid(uid, until, f"{PRICE_KZT} ₸ (Kaspi)", f"kaspi:{req}")


def admin_cmd(cmd, args):
    if cmd == "/grant" and args:
        uid = args[0]
        days = int(args[1]) if len(args) > 1 else DAYS
        with store.lock:
            u = user(uid)
            u["until"] = max(time.time(), u.get("until", 0)) + days * 86400
            until = u["until"]
        store.touch()
        send(ADMIN_ID, f"Выдано {days} дн. для <code>{uid}</code>, до {fmt(until)}")
        send(uid, f"🎁 Тебе открыт доступ до <b>{fmt(until)}</b>.", keep=True)
        send_channel_link(uid)
    elif cmd == "/revoke" and args:
        with store.lock:
            u = store.data["users"].get(args[0])
            if u:
                u["until"] = 0
        store.touch()
        send(ADMIN_ID, f"Доступ для <code>{args[0]}</code> отключён.")
    elif cmd == "/refund" and len(args) >= 2:
        j = tg("refundStarPayment", user_id=args[0], telegram_payment_charge_id=args[1])
        if j.get("ok"):
            with store.lock:
                u = store.data["users"].get(args[0])
                if u:
                    new_until = u.get("until", 0) - DAYS * 86400
                    u["until"] = new_until if new_until > time.time() else 0
                c = store.data["charges"].get(args[1])
                if c:
                    c["refunded"] = int(time.time())
            store.touch()
            send(args[0], "↩️ Звёзды за подписку возвращены.", keep=True)
            send(ADMIN_ID, "Звёзды возвращены, срок уменьшен.")
        else:
            send(ADMIN_ID, "Не получилось вернуть: " + html.escape(str(j.get("description"))))
    elif cmd == "/refund" and len(args) == 1:
        ask_refund(args[0])
    elif cmd == "/pending":
        show_pending()
    elif cmd == "/payments" and args:
        show_payments(args[0])
    elif cmd == "/list":
        now = time.time()
        rows = [(u["until"], uid, u) for uid, u in store.data["users"].items() if u.get("until", 0) > now]
        rows.sort()
        lines = [f"Активных: {len(rows)}"] + [
            f"<code>{uid}</code> {('@' + u['username']) if u.get('username') else html.escape(u.get('name', ''))} — до {fmt(t)}"
            for t, uid, u in rows]
        text = "\n".join(lines)
        for i in range(0, len(text), 3800):
            send(ADMIN_ID, text[i:i + 3800])
        admin_cmd("/stats", [])
    elif cmd == "/stats":
        now = time.time()
        ch = store.data["charges"].values()
        total = sum(c.get("stars", 0) for c in ch)
        crypto_n = sum(1 for c in ch if c.get("kind") == "crypto")
        kaspi_n = sum(1 for c in ch if c.get("kind") == "kaspi")
        act = sum(1 for u in store.data["users"].values() if u.get("until", 0) > now)
        send(ADMIN_ID, f"Активных подписчиков: {act}\nПлатежей: {len(store.data['charges'])} (криптой: {crypto_n}, ≈{crypto_n * int(float(PRICE_RUB))} ₽; Kaspi: {kaspi_n})\nВсего звёзд: {total} ⭐")
    else:
        send(ADMIN_ID, "Команды:\n/add ID [дни]: дать доступ\n/del ID: отключить\n/check: заявки Kaspi\n"
                       "/pays ID: платежи\n/refund ID: вернуть звёзды\n/list: подписчики и статистика\n"
                       "/send текст: рассылка\n/bot: работает ли слежка\n/chat: остановить чат\n\n"
                       "Ответить человеку: «Ответить» на его сообщение.")


def watcher_status():
    try:
        r = requests.get(f"https://api.github.com/gists/{GIST_ID}", headers=GH, timeout=20)
        r.raise_for_status()
        f = r.json()["files"].get("status.json")
        if not f:
            return "Статуса ещё нет: watcher ни разу не запускался."
        d = json.loads(f["content"])
    except Exception as e:
        return f"Не удалось прочитать статус: {type(e).__name__}"
    now = time.time()
    if not d["running"]:
        return f"🔴 Слежка выключена с {fmt(d['updated'])}"
    if now - d["updated"] > 180:
        return f"⚠️ Watcher не отвечает с {fmt(d['updated'])}"
    frame = f"{int(d['updated'] - d['last_frame'])} с назад" if d["last_frame"] else "ещё не было"
    return f"🟢 Слежка идёт\nПоследний кадр: {frame}\nКупонов найдено: {d['found']}"


def on_message(m):
    if m["chat"]["type"] != "private":
        return
    if "successful_payment" in m:
        return on_paid(m)
    uid = str(m["from"]["id"])
    if uid not in store.data["users"]:
        with store.lock:
            user(uid)
        store.touch()
    if uid == ADMIN_ID and m.get("reply_to_message") and support_reply(m):
        return
    is_photo = m.get("photo") or (m.get("document") and str(m["document"].get("mime_type", "")).startswith("image/"))
    chat = support_open(uid) if uid != ADMIN_ID else None
    if is_photo:
        if chat and chat["ts"] >= kaspi_wait.get(uid, 0) and not (m.get("caption") or "").startswith("/"):
            return support_relay(m)
        return on_kaspi_photo(m)
    parts = (m.get("text") or "").split()
    if not parts:
        return support_relay(m) if chat else None
    cmd, args = parts[0].split("@")[0].lower(), parts[1:]
    if uid == ADMIN_ID and cmd in ("/grant", "/revoke", "/refund", "/list", "/stats", "/admin", "/pending", "/payments"):
        return admin_cmd(cmd, args)
    if uid == ADMIN_ID and cmd == "/bot":
        return send(ADMIN_ID, watcher_status())
    if uid == ADMIN_ID and cmd == "/broadcast":
        return broadcast_prepare(m["text"])
    if uid == ADMIN_ID and cmd == "/close" and args:
        return support_end(args[0], by_admin=True)
    if cmd == "/support":
        return support_start(uid)
    if cmd == "/stop":
        return support_end(uid)
    if not cmd.startswith("/") and chat:
        return support_relay(m)
    if cmd == "/help":
        cmd = "/start"
    if cmd == "/pay":
        return send_menu(uid, "Выбери способ оплаты:", pay_kb(False))
    if has_access(uid):
        unban(uid)
    kb = channel_kb() if has_access(uid) else []
    if cmd == "/status":
        return send_menu(uid, status_text(uid), kb + ([] if uid in FREE_IDS else pay_kb(False)))
    text = start_text() + "\n\n" + status_text(uid)
    buttons = kb + ([] if uid in FREE_IDS else pay_kb())
    if cmd != "/start":
        return send_menu(uid, text, buttons)
    send_welcome(uid, text, buttons)


def send_welcome(uid, text, kb):
    r = send(uid, text, kb, keep=True)
    if r.get("ok"):
        with store.lock:
            welcome = store.data.setdefault("welcome", {})
            old = welcome.get(str(uid))
            welcome[str(uid)] = r["result"]["message_id"]
        store.touch()
        if old:
            delete_msg(uid, old)


def on_callback(c):
    uid = str(c["from"]["id"])
    tg("answerCallbackQuery", callback_query_id=c["id"])
    if c.get("data") == "pay":
        send_invoice(uid)
    elif uid == ADMIN_ID and c.get("data") in ("bcok", "bcno"):
        b = broadcast_pending.pop("x", None)
        if c["data"] == "bcno" or not b:
            send(ADMIN_ID, "Отменено." if b else "Рассылка уже отправлена или устарела.")
        else:
            send(ADMIN_ID, "Отправляю…")
            threading.Thread(target=broadcast_run, args=(b["text"], b["active"]), daemon=True).start()
    elif c.get("data") == "support":
        support_start(uid)
    elif c.get("data") == "support_end":
        support_end(uid)
    elif c.get("data") == "paykaspi" and KASPI_ON:
        kaspi_instructions(uid)
    elif uid == ADMIN_ID and str(c.get("data", "")).startswith("rf:"):
        _, target, ts = c["data"].split(":")
        p = last_stars_payment(target)
        if p and str(p[0]) == ts:
            admin_cmd("/refund", [target, p[1]])
        else:
            send(ADMIN_ID, "Этот платёж уже возвращён или есть более новый.")
    elif uid == ADMIN_ID and str(c.get("data", "")).startswith(("kok:", "kno:")):
        kaspi_decide(c["data"][4:], c["data"].startswith("kok:"))
    elif c.get("data") == "paycrypto" and CRYPTO_TOKEN:
        send_crypto_invoice(uid, c["from"])
    elif c.get("data") == "status":
        send_menu(uid, status_text(uid), (channel_kb() if has_access(uid) else []) + pay_kb(False))


def has_access(uid):
    return str(uid) in FREE_IDS or is_active(uid)


invite = {}


def channel_link():
    if invite.get("channel") != CHANNEL_ID:
        r = tg("createChatInviteLink", chat_id=CHANNEL_ID, creates_join_request="true")
        if not r.get("ok"):
            log("InviteLink не создана:", r.get("description"))
            return None
        invite["link"], invite["channel"] = r["result"]["invite_link"], CHANNEL_ID
        log("InviteLink создана заново")
    return invite["link"]


def channel_kb():
    link = channel_link() if CHANNEL_ID else None
    return [[{"text": "📢 Канал с кодами", "url": link}]] if link else []


def unban(uid):
    if CHANNEL_ID and str(uid) != ADMIN_ID:
        r = tg("unbanChatMember", chat_id=CHANNEL_ID, user_id=uid, only_if_banned="true")
        if not r.get("ok"):
            log("unban:", r.get("description"))


def send_channel_link(uid):
    unban(uid)
    kb = channel_kb()
    if kb:
        send(uid, "Вступи в канал с кодами (заявка одобрится сама):", kb, keep=True)


def on_join_request(r):
    if str(r["chat"]["id"]) != CHANNEL_ID:
        return
    uid = str(r["from"]["id"])
    if not has_access(uid):
        tg("declineChatJoinRequest", chat_id=CHANNEL_ID, user_id=uid)
        return send(uid, "Для входа в канал нужна подписка.", pay_kb(False))
    if tg("approveChatJoinRequest", chat_id=CHANNEL_ID, user_id=uid).get("ok"):
        with store.lock:
            user(uid)["in_channel"] = True
        store.touch()


def channel_sweep():
    while True:
        try:
            changed = False
            for uid, u in list(store.data["users"].items()):
                if not u.get("in_channel") or has_access(uid):
                    continue
                if tg("banChatMember", chat_id=CHANNEL_ID, user_id=uid).get("ok"):
                    tg("unbanChatMember", chat_id=CHANNEL_ID, user_id=uid, only_if_banned="true")
                    with store.lock:
                        u.pop("in_channel", None)
                    changed = True
                time.sleep(0.1)
            if changed:
                store.touch()
        except Exception:
            log("channel_sweep:", traceback.format_exc())
        time.sleep(60)


def on_precheckout(q):
    ok = q.get("invoice_payload", "").startswith(f"sub:{q['from']['id']}:") and q.get("currency") == "XTR"
    if ok:
        tg("answerPreCheckoutQuery", pre_checkout_query_id=q["id"], ok="true")
    else:
        tg("answerPreCheckoutQuery", pre_checkout_query_id=q["id"], ok="false",
           error_message="Не удалось создать платёж, нажми «Оплатить» ещё раз")


def remind_once():
    now, changed = time.time(), False
    for uid, u in list(store.data["users"].items()):
        until = u.get("until", 0)
        if not until or uid in FREE_IDS:
            continue
        left = until - now
        if 0 < left <= 3 * 86400:
            stage = 1 if left <= 86400 else 3
            mark = f"{int(until)}:{stage}"
            if u.get("reminded") != mark:
                when = "меньше суток" if stage == 1 else "меньше 3 дней"
                send(uid, f"⏰ Подписка скоро закончится: осталось {when} (до {fmt(until)}). "
                          "Продли сейчас, оставшиеся дни не сгорят.", pay_kb(False))
                u["reminded"], changed = mark, True
        elif left <= 0 and u.get("expired_notified") != until:
            send(uid, "Подписка закончилась. Чтобы снова получать коды, оплати её.", pay_kb(False))
            u["expired_notified"], changed = until, True
    if changed:
        store.touch()


PROMO_CHANNEL = os.environ.get("PROMO_CHANNEL", "casebattle_official")
PROMO_EVERY = 20
SITE_URL = os.environ.get("SITE_URL") or "https://case-battle.cl/"
STARS = "*＊✱✳"
PROMO_RE = re.compile(r"(?<![A-Z0-9*-])[A-Z0-9*]{4}(?:-[A-Z0-9*]{4}){3}(?![A-Z0-9*-])")


def promo_codes(page):
    found = []
    for body in re.findall(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', page, re.S):
        text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", body)))
        text = re.sub("[\ufe0f\u20e3]", "", text)
        text = re.sub(f"[{re.escape(STARS)}]", "*", text)
        text = re.sub("[‐‑‒–—]", "-", text).upper()
        for line in text.split("\n"):
            if "ЗАКОНЧ" in line:
                continue
            for code in PROMO_RE.findall(line):
                if any(c.isdigit() or c == "*" for c in code):
                    found.append(code)
    return found


def promo_variants(code):
    if code.count("*") > 2:
        return [code]
    out = [code]
    while "*" in out[0]:
        out = [c.replace("*", str(d), 1) for c in out for d in range(10)]
    return out


SITE_RE = re.compile(r"https://(?:www\.)?case-battle\.[a-z]{2,10}(?![\w.-])", re.I)


def site_url():
    return store.data.get("site_url") or SITE_URL


def site_from_page(page):
    found = None
    for body in re.findall(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', page, re.S):
        text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", body)))
        low = text.lower()
        if "адрес" in low and ("официальн" in low or "новый" in low):
            links = SITE_RE.findall(text)
            if links:
                found = links[-1].lower()
    return found


def site_check(page):
    new = site_from_page(page)
    if not new or new == store.data.get("site_seen"):
        return
    changed = new != site_url().rstrip("/").lower()
    with store.lock:
        store.data["site_seen"] = new
        store.data["site_url"] = new
    store.touch()
    if not changed:
        return
    for chat in promo_targets():
        send(chat, new, keep=True)
        time.sleep(0.05)


def promo_targets():
    if CHANNEL_ID:
        return [CHANNEL_ID]
    users = [u for u in list(store.data["users"]) if is_active(u) and u not in FREE_IDS]
    return FREE_IDS + users


def promo_send(code):
    variants = promo_variants(code)
    text = "🎁 <b>Промокод из канала Case-Battle</b>\n"
    if "*" in code:
        text += f"Загадка: <code>{code}</code>\nВарианты:\n"
    text += "\n".join(f"<code>{v}</code>" for v in variants)
    for chat in promo_targets():
        r = send(chat, text, [[{"text": "🎮 Открыть Case-Battle", "url": site_url()}]])
        if r.get("ok"):
            message_id = r["result"]["message_id"]
            with store.lock:
                for x in store.data.get("delete_queue", []):
                    if x.get("message_id") == message_id and str(x.get("chat_id")) == str(chat):
                        x["delete_at"] = int(time.time()) + 300
                store.dirty = True
        time.sleep(0.05)


def promo_check():
    r = requests.get(f"https://t.me/s/{PROMO_CHANNEL}", timeout=20)
    r.raise_for_status()
    site_check(r.text)
    codes = promo_codes(r.text)
    seen = store.data.get("promo_seen")
    if seen is None:
        if "tgme_widget_message_text" not in r.text:
            return log("promo: постов на странице нет")
        with store.lock:
            store.data["promo_seen"] = codes
        store.touch()
        return log(f"promo: слежу за каналом, старых кодов: {len(codes)}")
    for code in dict.fromkeys(codes):
        if code not in seen:
            with store.lock:
                store.data["promo_seen"] = (store.data["promo_seen"] + [code])[-200:]
            store.touch()
            promo_send(code)


def promo_watch():
    while True:
        try:
            promo_check()
        except Exception as e:
            log("promo:", type(e).__name__)
        time.sleep(PROMO_EVERY)


def reminders():
    while True:
        time.sleep(600)
        try:
            remind_once()
        except Exception:
            log("reminders:", traceback.format_exc())


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()

    def log_message(self, *a):
        pass


SPAM_LIMIT, SPAM_SEC, SPAM_MUTE_MIN = 10, 15, 10
spam_log = {}


def chat_off():
    return store.data.get("chat_off", False)


def muted_until(uid):
    return store.data.get("muted", {}).get(str(uid), 0)


def chat_panel():
    now = time.time()
    n = sum(1 for t in store.data.get("muted", {}).values() if t > now)
    text = ("🔴 <b>Чат остановлен</b>" if chat_off() else "🟢 <b>Чат работает</b>") + f"\nВ муте: {n}"
    button = "▶️ Включить чат" if chat_off() else "⛔ Остановить чат"
    return text, [[{"text": button, "callback_data": "chat_on" if chat_off() else "chat_off"}]]


def mute(uid, minutes):
    until = time.time() + minutes * 60
    with store.lock:
        store.data.setdefault("muted", {})[str(uid)] = until
    store.touch()
    send(uid, f"🔇 Ты в муте в чате с админом до {fmt(until)}.")
    send(ADMIN_ID, f"🔇 <code>{uid}</code> в муте до {fmt(until)}",
         [[{"text": "🔊 Снять мут", "callback_data": f"unmute:{uid}"}]])


def unmute(uid):
    with store.lock:
        store.data.get("muted", {}).pop(str(uid), None)
    store.touch()
    send(ADMIN_ID, f"🔊 Мут с <code>{html.escape(str(uid))}</code> снят.")


def chat_blocked(uid):
    if str(uid) == ADMIN_ID:
        return False
    if chat_off():
        send(uid, "⛔ Чат с админом временно остановлен. Попробуй позже.")
        return True
    if muted_until(uid) > time.time():
        send(uid, f"🔇 Ты в муте до {fmt(muted_until(uid))}.")
        return True
    return False


_support_start, _support_relay = support_start, support_relay
_on_message, _on_callback = on_message, on_callback


def support_start(uid):
    if not chat_blocked(uid):
        _support_start(uid)


def support_relay(m):
    uid = str(m["from"]["id"])
    c = support_open(uid)
    if not c or chat_blocked(uid):
        return
    now = time.time()
    recent = [t for t in spam_log.get(uid, []) if now - t < SPAM_SEC] + [now]
    spam_log[uid] = recent
    if len(recent) > SPAM_LIMIT:
        return mute(uid, SPAM_MUTE_MIN)
    first = c["n"] == 0
    _support_relay(m)
    if first:
        r = send(ADMIN_ID, f"Управление <code>{uid}</code>:",
                 [[{"text": "🔇 1 час", "callback_data": f"mute:{uid}:60"},
                   {"text": "🔇 сутки", "callback_data": f"mute:{uid}:1440"}],
                  [{"text": "❌ Завершить чат", "callback_data": f"end:{uid}"}]])
        support_mark(uid, ADMIN_ID, r)


def on_message(m):
    uid = str(m.get("from", {}).get("id", ""))
    parts = (m.get("text") or "").split()
    cmd = parts[0].split("@")[0].lower() if parts else ""
    if m["chat"]["type"] == "private" and uid == ADMIN_ID and cmd in ("/chat", "/mute", "/unmute"):
        args = parts[1:]
        if cmd == "/chat":
            return send(ADMIN_ID, *chat_panel())
        if cmd == "/mute" and args and args[0].isdigit():
            minutes = int(args[1]) if len(args) > 1 and args[1].isdigit() else 60
            return mute(args[0], minutes)
        if cmd == "/unmute" and args:
            return unmute(args[0])
        return send(ADMIN_ID, "Формат: /mute ID минуты или /unmute ID")
    return _on_message(m)


def on_callback(c):
    uid, data = str(c["from"]["id"]), str(c.get("data", ""))
    if uid != ADMIN_ID or not data.startswith(("chat_", "mute:", "unmute:", "end:")):
        return _on_callback(c)
    note = "Готово"
    if data.startswith("chat_"):
        with store.lock:
            store.data["chat_off"] = data == "chat_off"
        store.touch()
        note = "Чат остановлен" if chat_off() else "Чат включён"
        text, kb = chat_panel()
        tg("editMessageText", chat_id=ADMIN_ID, message_id=c["message"]["message_id"],
           text=text, parse_mode="HTML", reply_markup={"inline_keyboard": kb})
    elif data.startswith("end:"):
        support_end(data.split(":", 1)[1], by_admin=True)
        note = "Чат завершён"
    elif data.startswith("mute:"):
        _, target, minutes = data.split(":")
        mute(target, int(minutes))
    else:
        unmute(data.split(":", 1)[1])
    tg("answerCallbackQuery", callback_query_id=c["id"], text=note, show_alert="true")


menu_ids = {}
CLEAN_COMMANDS = {"/start", "/help", "/pay", "/status", "/support", "/stop", "/chat", "/mute", "/unmute",
                  "/list", "/stats", "/admin", "/grant", "/revoke", "/refund", "/broadcast", "/close", "/bot",
                  "/pending", "/payments"}


def delete_msg(chat, message_id):
    tg("deleteMessage", chat_id=chat, message_id=message_id)


def send_menu(uid, text, kb=None):
    r = send(uid, text, kb)
    if r.get("ok"):
        old = menu_ids.get(str(uid))
        menu_ids[str(uid)] = r["result"]["message_id"]
        if old:
            delete_msg(uid, old)
    return r


_handle_message = on_message


def on_message(m):
    if (m.get("chat") or {}).get("type") == "private" and "successful_payment" not in m:
        queue_message_deletion(m["chat"].get("id"), m.get("message_id"))
    words = (m.get("text") or "").split(None, 1)
    if words and str(m.get("from", {}).get("id")) == ADMIN_ID:
        short = ALIASES.get(words[0].split("@")[0].lower())
        if short:
            m = {**m, "text": " ".join([short] + words[1:])}
    _handle_message(m)
    parts = (m.get("text") or "").split()
    if m["chat"]["type"] == "private" and parts and parts[0].split("@")[0].lower() in CLEAN_COMMANDS:
        delete_msg(m["chat"]["id"], m["message_id"])


def main():
    miss = [n for n, v in [("BOT_TOKEN", BOT_TOKEN), ("CHAT_IDS", ADMIN_ID), ("GIST_ID", GIST_ID),
                           ("GIST_TOKEN", GIST_TOKEN)] if not v]
    if miss:
        sys.exit("Не заданы переменные: " + ", ".join(miss))
    store.load()
    log(f"Подписчиков в базе: {len(store.data['users'])}")
    threading.Thread(target=lambda: HTTPServer(("0.0.0.0", PORT), Health).serve_forever(), daemon=True).start()
    threading.Thread(target=store.flusher, daemon=True).start()
    threading.Thread(target=cleanup_messages, daemon=True).start()
    threading.Thread(target=reminders, daemon=True).start()
    threading.Thread(target=promo_watch, daemon=True).start()
    if CRYPTO_TOKEN:
        me = crypto_call("getMe")
        log("CryptoBot подключён:" if me else "CryptoBot: токен не принят, проверь CRYPTO_TOKEN/CRYPTO_HOST", me or "")
        threading.Thread(target=crypto_poller, daemon=True).start()
    tg("deleteWebhook")
    setup_menu()
    if CHANNEL_ID:
        threading.Thread(target=channel_sweep, daemon=True).start()
    offset, fails = 0, 0
    log(f"Бот подписок запущен; очистка сообщений через {DELETE_AFTER_HOURS} ч.")
    while True:
        j = tg("getUpdates", offset=offset, timeout=50,
               allowed_updates=["message", "callback_query", "pre_checkout_query", "chat_join_request"])
        if not j.get("ok"):
            fails += 1
            time.sleep(min(30, 2 * fails))
            continue
        fails = 0
        for up in j["result"]:
            offset = up["update_id"] + 1
            try:
                if "pre_checkout_query" in up:
                    on_precheckout(up["pre_checkout_query"])
                elif "callback_query" in up:
                    on_callback(up["callback_query"])
                elif "chat_join_request" in up:
                    on_join_request(up["chat_join_request"])
                elif "message" in up:
                    on_message(up["message"])
            except Exception:
                log("ошибка обработчика:", traceback.format_exc())


if __name__ == "__main__":
    main()
