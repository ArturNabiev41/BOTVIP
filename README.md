---
title: Watcher
sdk: docker
app_port: 7860
pinned: false
---

# Watcher: ищет купон на стриме и шлёт код в Telegram

## Настройка на GitHub (один раз)

**Settings → Secrets and variables → Actions**

Вкладка **Secrets** (секреты, их никто не видит):
- `BOT_TOKEN`: токен бота от @BotFather
- `CHAT_IDS`: Telegram ID получателей через запятую, без пробелов, например `111111111,222222222,333333333`.
  Первый ID главный (твой: сюда приходят ошибки), остальные получают коды бесплатно.

Вкладка **Variables**:
- `STREAM_URL`: ссылка на канал, например `https://www.twitch.tv/имя_канала`

## Расписание

Бот сам запускается в четверг в 17:30 МСК и в воскресенье в 13:30 МСК
(файл `.github/workflows/watch.yml`, время там в UTC), ждёт начала стрима и сам выключается после его конца.
Проверить вручную: **Actions → watch → Run workflow**.

## Платная подписка (Telegram Stars)

Бесплатно получают те, кто в `CHAT_IDS`. Остальные оплачивают подписку боту (папка `subbot/`).

1. **Gist с базой.** gist.github.com → создай **Secret gist**, имя файла `subscribers.json`, содержимое `{}`.
   ID это длинный хвост в адресе gist.
2. **Токен.** GitHub → Settings → Developer settings → Personal access tokens → Tokens (classic) →
   галочка только `gist`. Скопируй токен.
3. **В этом репозитории** (Actions → Secrets) добавь `GIST_ID` и `GIST_TOKEN`: watcher раз в минуту читает оплативших.
4. **Запусти `subbot`** (он должен работать постоянно). Вариант: Hugging Face Space с SDK Docker, в него загрузить
   файлы из папки `subbot/` (`subbot.py`, `Dockerfile`, `README.md`). В Settings → Variables and secrets:
   `BOT_TOKEN`, `CHAT_IDS`, `GIST_ID`, `GIST_TOKEN`, `PRICE_STARS` (цена, по умолчанию 150), `DAYS` (по умолчанию 30).
   Чтобы Space не засыпал, заведи на uptimerobot.com HTTP-монитор на адрес Space с интервалом 5 минут.
   Можно и просто на компьютере: `python subbot/subbot.py` с теми же переменными окружения.
5. Для проверки напиши боту `/start` с другого аккаунта.

### Оплата криптой (CryptoBot), необязательно, но удобно: деньги без заморозки

1. В Telegram открой @CryptoBot → **Crypto Pay** → **Create App** → скопируй API Token.
2. Добавь в `subbot` переменные: `CRYPTO_TOKEN` (токен) и `PRICE_RUB` (цена в рублях, по умолчанию 249).
   Если `CRYPTO_TOKEN` не задан, кнопки крипты в боте просто нет.
3. Счёт выставляется в рублях, подписчик платит эквивалент в USDT/TON и др. по текущему курсу.
   Бот сам проверяет оплату каждые 10 секунд и включает доступ.
4. Монеты копятся на балансе приложения в @CryptoBot. Дальше вывод: USDT на биржу (Bybit/Binance),
   там P2P-продажа за тенге на Kaspi.

Команды админа (первый ID из `CHAT_IDS`): `/grant ID [дней]`, `/revoke ID`, `/refund ID ID_платежа`, `/list`, `/stats`.
