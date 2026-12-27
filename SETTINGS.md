# Что и где менять

Карта: что можно поменять, в каком файле это лежит и нужен ли перезапуск.
Три уровня — **`.env`** (кто вы и где), **файлы кода** (слова и кнопки), **база** (цены и часы).

---

## 1. Быстрая шпаргалка

| Хочу поменять | Где | Перезапуск |
|---|---|---|
| Имя, адрес, таймзона | `.env` → `MASTER_NAME`, `MASTER_ADDRESS`, `TZ` | да |
| Кто видит заявки (мастер) | панель → «Мастера» (база) или `.env` → `MASTER_TG_ID` | нет / да |
| Кто владелец | `.env` → `OWNER_TG_ID` | да |
| Цены, названия услуг, длительность | `py -m bot.admin` (база) | нет |
| Рабочие часы по дням | `py -m bot.admin hours …` | нет |
| Отпуск, перерыв в середине дня | `py -m bot.admin off …` | нет |
| Правила: отмена, горизонт, автоподтверждение | `py -m bot.admin set …`; автоподтверждение ещё и кнопкой в панели — только владелец | частично |
| Тексты всех сообщений | `bot/texts.py` | **нет — подхватывается на ходу** |
| Надписи на кнопках | `bot/texts.py`, константы `BTN_*` | **нет — подхватывается на ходу** |
| Состав карточек и прайса (какие поля, в каком порядке) | `bot/views.py` | да |
| Список команд бота | `bot/main.py` → `COMMANDS` | да |
| Названия дней недели, формат суммы | `bot/timeutil.py` | да |
| Стартовые услуги «для новой базы» | `bot/bootstrap.py` | только для пустой базы |
| Название бота, фото, ссылка | @BotFather — см. [GUIDE.md](GUIDE.md) | нет |

`texts.py` — единственный файл, который бот перечитывает сам: сохранили и через пару секунд
новые слова уже в Telegram. Остальные `.py` подхватываются только после перезапуска
(закрыть окно с ботом и снова `py -m bot`) — это касается `views.py`, `timeutil.py`,
`keyboards`, `handlers`.

---

## 2. Цены, услуги, часы — это база, а не файлы

Услуги и расписание лежат в `data/bot.db`, поэтому в тексте кода их искать бесполезно.
Для правки есть консольная админка — ничего устанавливать не нужно:

```
py -m bot.admin
```

Она показывает всё, что сейчас в базе: услуги с ценами, часы по дням, настройки, ближайшие перерывы.

### Услуги: названия, цены, длительность

```
py -m bot.admin price day_makeup              посмотреть цену и длительность услуги
py -m bot.admin price day_makeup 5000         поменять цену, в рублях («4 500» или «4500,50»)
py -m bot.admin rename day_makeup "Дневной макияж на выход"    название
py -m bot.admin duration day_makeup 120       длительность, минуты
py -m bot.admin buffer day_makeup 20          буфер на уборку после визита, минуты
py -m bot.admin add glitter 4500 60 Блёстки на праздник         новая услуга
py -m bot.admin hide brows                    убрать услугу из прайса
py -m bot.admin unhide brows                  вернуть в прайс
```

`day_makeup` — это `code` услуги, он виден в выводе `py -m bot.admin`. Можно указывать
и номер (id). Услугу нельзя удалить совсем: `hide` прячет её из прайса, но старые записи
и история клиентов остаются целыми.

Название в `rename` можно писать без кавычек — вся строка после кода станет названием.
В `add` порядок такой: код, цена, минуты, потом название.

Цена хранится в копейках — вводите в рублях, админка пересчитает сама.

**Перезапуск не нужен.** Название и цена лежат в базе, бот читает их при каждом показе
прайса, поэтому правка видна сразу. Название при этом обновляется везде — в прайсе,
в кнопках выбора услуги и в карточках записей, включая старые (оно берётся из справочника,
а не копируется в запись). Цена в уже созданной записи остаётся той, по которой клиент
записывался, — это правильно, иначе история поездки в бухгалтерии поехала бы.

### Рабочие часы

```
py -m bot.admin hours пн 10:00-20:00              один интервал
py -m bot.admin hours сб 10:00-14:00,15:00-18:00  перерыв на обед между ними
py -m bot.admin hours вс -                        выходной
```

Дни можно писать как `пн ср сб` или числами `0`–`6` (0 — понедельник).
Эта команда **заменяет** часы указанного дня целиком, а не добавляет к ним.

### Перерывы и отпуск

```
py -m bot.admin off 2026-12-31 10:00 16:00 отпуск
py -m bot.admin off 2026-12-15 13:00 14:00 обед
```

На эти интервалы запись не предлагается; уже существующие записи не отменяются — их нужно
отменить вручную (в боте, из карточки записи).

### Правила работы

```
py -m bot.admin set auto_confirm 0     0 — подтверждать каждую заявку вручную, 1 — записывать сразу
py -m bot.admin set cancel_hours 24    за сколько часов клиент ещё может отменить сам
py -m bot.admin set horizon_days 45    на сколько дней вперёд открыта запись
py -m bot.admin set slot_step_min 15   шаг сетки окон
py -m bot.admin set min_lead_min 180   за сколько минут до визита запись ещё возможна
py -m bot.admin set pending_ttl_min 720  сколько заявка ждёт подтверждения, потом снимается
py -m bot.admin set max_bookings_day 5   лимит записей в день (0 — без лимита)
py -m bot.admin set repeat_weeks 6       через сколько недель после визита напомнить записаться снова (0 — выкл)
```

`auto_confirm` удобнее переключать кнопкой в «Панели мастера» — это то же самое.

`cancel_hours`, `pending_ttl_min` и `horizon_days` читаются фоновым циклом напоминаний
один раз при старте: после их смены **перезапустите бота**, иначе напоминания и автоснятие
заявок продолжат работать по старым числам. Остальные настройки подхватываются сразу;
`repeat_weeks` применяется к следующему визиту, отмеченному «Пришёл».

### Если базу нужно посмотреть глазами

`data/bot.db` — обычный SQLite. Подойдёт [DB Browser for SQLite](https://sqlitebrowser.org/)
(бесплатный, Windows). Перед правками руками закройте бота и сделайте копию файла.
Всё, что можно, лучше менять через `py -m bot.admin`: он не даст сохранить «18:00-09:00»
или цену текстом.

---

## 3. Слова: один файл на всё

**`bot/texts.py`** — единственное место, где живут фразы: сообщения, подписи кнопок, ответы
на нажатия. Обработчики, клавиатуры и карточки своих слов не держат — это проверяется тестом.

Главное: **этот файл бот перечитывает на ходу**. Сохранили — через пару секунд новые слова
уже в Telegram, перезапуск не нужен. Если файл с ошибкой, бот продолжит работать на прежнем
тексте и напишет в лог, что не смог перечитать.

| Что | Константы |
|---|---|
| Первый экран и меню | `START` (приветствие без адреса и списка), `MENU` |
| Правило отмены (только в меню) | `CANCEL_RULE` |
| Кнопки главного меню | `BTN_BOOK`, `BTN_PRICE`, `BTN_MY`, `BTN_PREP`, `BTN_NEWS`, `BTN_MASTER` |
| Кнопки навигации | `BTN_BACK`, `BTN_BACK_DAY`, `BTN_MORE_DAYS`, `BTN_NO_SLOTS` |
| Кнопки записи | `BTN_CONSENT_YES`, `BTN_SKIP`, `BTN_CONFIRM`, `BTN_REBOOK`, `BTN_BOOK_AGAIN`, `BTN_PAY_CASH`, `BTN_PAY_TRANSFER`, `PHONE_BUTTON` |
| Оплата | `PAYMENT_ASK`, `PAYMENT_LABELS`, `SUMMARY_PAYMENT` |
| Предоплата | `PREPAY_ASK`, `PREPAY_RULE`, `BTN_PREPAY_DONE`, `PREPAY_THANKS`, `SUMMARY_DEPOSIT`, `PREPAY_CLIENT_NOTE`, `MASTER_DEPOSIT_*`, `DEPOSIT_STATUS_LABELS`, `BTN_DEPOSIT_OK`, `BTN_DEPOSIT_NO`, `DEPOSIT_CONFIRMED_CLIENT`, `PROOF_*`, `CANCELLED_DEPOSIT_*` |
| Онлайн-оплата | `BTN_PAY_ONLINE`, `PREPAY_ONLINE_*`, `SUMMARY_DEPOSIT_ONLINE`, `PAYMENT_INVOICE_*`, `PAYMENT_ONLINE_FAILED`, `PAYMENT_UNAVAILABLE`, `PAYMENT_ALREADY_PAID`, `PAYMENT_NO_DEPOSIT`, `PAYMENT_EXPIRED`, `PAYMENT_UNKNOWN`, `TITLE_DEPOSIT_PAID` |
| Возврат предоплаты | `BTN_REFUND_SENT`, `BTN_REFUND_ACK`, `REFUND_ASK_PROOF`, `REFUND_NEED_PHOTO`, `REFUND_CLOSED_MASTER`, `REFUND_CLIENT_HEADER`, `REFUND_CLIENT_HINT`, `REFUND_ACK_CLIENT`, `REFUND_ACK_MASTER`, `ALERT_REFUND_*` |
| Перенос по подтверждению | `MOVE_REQUESTED`, `MOVE_REQUEST_CARD`, `BTN_MOVE_APPROVE`, `BTN_MOVE_DECLINE`, `MOVE_APPROVED_CLIENT`, `MOVE_DECLINED_CLIENT`, `ALERT_MOVE_*`, `TITLE_MOVE_*` |
| Кнопки клиента | `BTN_MOVE`, `BTN_CANCEL`, `BTN_CANCEL_YES`, `BTN_KEEP` |
| Кнопки мастера | `BTN_DONE`, `BTN_NOSHOW`, `BTN_CANCEL_BOOKING`, `BTN_ACCEPT`, `BTN_REJECT`, `BTN_TODAY`, `BTN_ALL`, `BTN_BROADCAST`, `BTN_BROADCAST_SEND`, `BTN_TOP`, `BTN_TOP_CLIENT`, `BTN_BACK_TO_LIST`, `BTN_BACK_TO_TOP`, `BTN_CLIENTS_LIST`, `BTN_CLIENTS_WRITE`, `BTN_CLIENTS_PREV`, `BTN_CLIENTS_NEXT`, `BTN_CLIENTS_BACK`, `BTN_TOGGLE_ON`, `BTN_TOGGLE_OFF` |
| Кнопки отзывов и портфолио | `BTN_REVIEWS`, `BTN_WORKS`, `BTN_PORTFOLIO_ALBUM`, `BTN_BACK_TO_PORTFOLIO`, `BTN_REVIEW_PUBLISH`, `BTN_REVIEW_HIDE`, `BTN_REVIEW_VIEW`, `BTN_BACK_TO_REVIEWS`, `BTN_PHOTO_BEFORE`, `BTN_PHOTO_AFTER`, `BTN_PHOTO_PUBLISH`, `BTN_PHOTO_HIDE`, `BTN_PHOTO_CONSENT_YES`, `BTN_PHOTO_CONSENT_NO` |
| Список клиентов (владелец) | `CLIENTS_LIST_HEADER`, `CLIENTS_LIST_LINE`, `CLIENTS_LIST_TELEGRAM`, `CLIENTS_LIST_NO_PHONE`, `CLIENTS_PAGE_INFO`, `CLIENTS_CARD`, `CLIENTS_CARD_NO_TG`, `CLIENTS_LIST_EMPTY`, `NO_ACCESS_CLIENTS` |
| Заметки о клиенте | `BTN_CLIENT_NOTES`, `BTN_FIELD_*`, `BTN_CLIENT_FIELD_BACK`, `CLIENT_NOTES_HUB`, `CLIENT_ASK_*`, `CLIENT_FIELD_*` |
| Кнопки подписки | `BTN_SUBSCRIBE`, `BTN_UNSUBSCRIBE` |
| Подписи с данными (шаблоны) | `BTN_SERVICE`, `BTN_DAY`, `BTN_MY_BOOKING` |
| Прайс | `PRICE_HEADER`, `PRICE_FOOTER`, `SERVICE_LINE`, `NO_SERVICES` |
| Подготовка к визиту | `PREP` |
| Согласие | `CONSENT`, `CONSENT_DONE`, `CONSENT_REQUIRED` |
| Вопросы при записи | `ASK_NAME`, `ASK_NAME_RETRY`, `ASK_PHONE`, `PHONE_RETRY`, `ASK_COMMENT` |
| Экраны выбора | `PICK_SERVICE_HEADER`, `PICK_DAY_HEADER`, `PICK_TIME_HEADER`, `SERVICE_NOT_FOUND` |
| Проверка перед подтверждением | `SUMMARY_*` |
| Итоги записи | `BOOKED`, `PENDING_CLIENT`, `CONFIRMED_CLIENT`, `REJECTED_CLIENT`, `EXPIRED_CLIENT` |
| Подсказки и ответы клиенту | `CONFIRM_HINT`, `NOTHING_BOOKED`, `ALERT_BOOKED`, `DATA_LOST`, `NO_DATA` |
| Отмена и перенос | `CANCELLED_OK`, `NOTHING_TO_CANCEL`, `CANCEL_CONFIRM`, `CANCEL_CONFIRM_REFUND`, `CANCEL_LATE_WARNING_PREPAY`, `CANCEL_LATE_WARNING_PLAIN`, `BTN_CANCEL_ANYWAY`, `MOVE_*` |
| Напоминания | `REMIND_24`, `REMIND_2`, `REPEAT_REMIND`, `REPEAT_WEEK_*` |
| «Мои записи» | `MY_BOOKINGS_HEADER`, `MY_BOOKINGS_EMPTY`, `MY_BOOKING_LINE`, `MY_STATS`, `STATUS_LABEL` |
| Панель мастера | `MASTER_PANEL`, `MASTER_HINT_*`, `MASTER_TODAY_*`, `MASTER_ALL_*`, `MASTER_TOP_*` |
| Карточки | `BOOKED_MASTER`, `MASTER_WAITING`, `MASTER_NO_COMMENT`, `CLIENT_NO_NAME` |
| Заголовки карточек | `TITLE_*` |
| Всплывашки мастера | `ALERT_*`, `DONE_MARKED`, `NOSHOW_MARKED`, `MASTER_CANCELLED`, `CLIENT_NOT_FOUND`, `BOOKING_NOT_FOUND` |
| Сообщения клиенту от мастера | `CLIENT_THANKS`, `CLIENT_MASTER_CANCELLED` |
| Мастера | `BTN_MASTERS`, `BTN_MASTERS_ADD`, `BTN_MASTER_DELETE`, `BTN_MASTER_DELETE_LABEL`, `BTN_MASTER_RESTORE`, `BTN_MASTER_RENAME`, `BTN_MASTER_DELETE_YES`, `BTN_MASTER_CANCEL`, `BTN_MASTER_NAME_KEEP`, `BTN_PICK_USER`, `MASTER_LIST_*`, `MASTER_ADD_*`, `MASTER_ASK_NAME*`, `MASTER_NAME_*`, `MASTER_RENAME_*`, `MASTER_GREETING*`, `MASTER_BYE`, `MASTER_REMOVE_*`, `MASTER_ALREADY_MASTER` |
| Служебные | `NO_ACCESS`, `NO_ACCESS_OWNER`, `UNKNOWN`, `ERROR`, `MIDWAY`, `EMPTY_VALUE`, `ADDRESS_FALLBACK` |
| Подписка на новости | `SUBSCRIPTION_ON`, `SUBSCRIPTION_OFF`, `NEWS_INTRO`, `NEWS_SUBSCRIBED` |
| Рассылка подписчикам (владелец) | `BROADCAST_INTRO`, `BROADCAST_EMPTY`, `BROADCAST_TOO_LONG`, `BROADCAST_PREVIEW`, `BROADCAST_NO_SUBSCRIBERS`, `BROADCAST_DONE`, `ALERT_BROADCAST_STARTED`, `NO_ACCESS_BROADCAST` |
| Отзывы клиента | `REVIEW_ASK`, `REVIEW_RATING_ASK`, `REVIEW_COMMENT_TOO_LONG`, `REVIEW_NEED_TEXT`, `REVIEW_THANKS`, `REVIEW_NOT_FOUND`, `REVIEW_BOOKING_NOT_DONE`, `REVIEW_ALREADY`, `REVIEW_CLIENT_PUBLISHED` |
| Отзывы у мастера | `TITLE_REVIEW_*`, `REVIEW_MASTER_*`, `MASTER_REVIEWS_*`, `REVIEWS_*`, `REVIEW_STATUS_*`, `ALERT_REVIEW_*` |
| Фото до/после и портфолио | `PHOTO_ASK_*`, `PHOTO_SAVED`, `PHOTO_NEED_PHOTO`, `PHOTO_BOOKING_NOT_DONE`, `PHOTO_PUBLISH_*`, `PHOTO_HIDDEN`, `PHOTO_CONSENT_*`, `WORK_PHOTO_*`, `WORKS_*`, `PORTFOLIO_*`, `ALERT_PHOTO_*` |
| Описания в меню команд Telegram | `CMD_START`, `CMD_MENU`, `CMD_ID` |
| Слова-ответы «да» и «нет» | `AGREE_WORDS`, `CANCEL_WORDS` |

Правила, чтобы ничего не сломать:

1. **`{в_фигурных_скобках}`** — подстановки, их имена менять нельзя. Например
   `{service}`, `{when}`, `{price}`, `{address}`, `{master}`. Удалите — бот упадёт при отправке.
   Если сомневаетесь — оставьте строку как есть и меняйте только текст вокруг.
2. **`<b>…</b>`** — жирный шрифт (HTML). Пара тегов должна оставаться парой.
   Одиночный `<` в тексте не пишите — Telegram отклонит сообщение.
3. Кавычки строк: текст в `"…"`; если внутри нужны кавычки, используйте «ёлочки» —
   так проще и красивее, чем экранировать.
4. Каждая строка в скобках заканчивается `\n` — это перенос строки. Убираете `\n` — строки
   склеятся.

**Хочу убрать строку про отмену.** Она живёт в `CANCEL_RULE` и показывается в меню (`/menu`):

```python
CANCEL_RULE = "Отмена бесплатно не позже чем за {cancel_hours} ч до визита."
```

Поставьте `CANCEL_RULE = ""` — строка исчезнет из меню. Приветствие `/start` — это отдельный
текст `START`, правило туда не добавляется. Сохранили файл, подождали пару секунд — всё,
перезапускать бота не нужно.

**Проверить правку, не запуская бота** (и заодно убедиться, что файл сохранён и читается):

```
py -m bot.texts
py -m bot.texts | findstr Прайс
```

## 4. Почему кнопки тоже в texts.py

Раньше надписи кнопок лежали в `bot/keyboards/common.py`, и правка `texts.py` не меняла
то, что видно на кнопке. Теперь `keyboards/common.py` только собирает клавиатуру из
констант `BTN_*`, своих текстов не содержит.

```python
def main_menu(is_master: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [(texts.BTN_BOOK, "menu:book")],    # текст — из texts.py, "menu:book" — код действия
        [(texts.BTN_PRICE, "menu:price")],
        ...
```

Хотите переименовать кнопку — правьте `BTN_*` в `texts.py`. Второй элемент пары
(`"menu:book"`) трогать нельзя: по нему бот понимает, что делать.

Чтобы это не разъехалось снова, тест `tests/test_texts.py` падает, если в клавиатурах,
карточках или обработчиках появится собственный русский текст.

## 5. Состав карточек и прайса

**`bot/views.py`** — из каких данных и в каком порядке собирается карточка: сколько строк
в прайсе, что попадает в карточку записи и в карточку клиента. Слов здесь нет — они
берутся из `texts.py`, поэтому формулировки правятся там. `views.py` трогают, когда нужно
добавить или убрать **поле** (например, убрать телефон из карточки или добавить адрес).

## 6. Имя, адрес, таймзона, доступы

**`.env`** (в папке `tg-bot`):

```
BOT_TOKEN=...            токен бота
MASTER_TG_ID=769673058   мастера: видят заявки и расписание
OWNER_TG_ID=371728389, 769673058   владельцы: мастера + режим подтверждения
MASTER_NAME=Ксения       подставляется в тексты
MASTER_ADDRESS=...       адрес: приветствие, подтверждение, напоминание
PREPAY_AMOUNT=500        предоплата в рублях; пусто или 0 — выключена
PREPAY_PHONE=+71231231212     номер для перевода
PREPAY_RECIPIENT=Ксения Валерьевна Р.   получатель
PREPAY_BANK=Сбербанк     банк в тексте реквизитов
PAYMENT_PROVIDER_TOKEN=...   токен провайдера Telegram Payments; пусто — онлайн-оплата выключена
PAYMENT_CURRENCY=RUB     валюта счёта
DB_PATH=data/bot.db      где лежит база
TZ=Europe/Moscow         в каком поясе показывать время
```

После правки `.env` — перезапуск. `.env.example` — образец для новой установки,
на работу не влияет.

**Две роли, они вложены:**

- **мастер** — видит заявки, подтверждает, отмечает визиты, отменяет записи;
- **владелец** — умеет всё то же самое, плюс добавляет и убирает мастеров и переключает
  режим подтверждения.

То есть владелец всегда имеет полный доступ, даже если его нет в `MASTER_TG_ID`.
Один человек может быть и тем и другим — тогда его ID стоит в обеих строках.
Если `OWNER_TG_ID` не заполнить, владельцем считается мастер (так работали прежние
установки) — это же и есть запасной вход, если доступ потерян.

**Мастера, добавленные кнопкой**, живут не здесь, а в базе (таблица `masters`):
владелец добавляет и убирает их в панели, `.env` при этом не трогается. Такие мастера
видят заявки, но настроек и списка мастеров у них нет.

## 7. Команды в меню Telegram

**`bot/main.py`**, список `COMMANDS`. Бот публикует его сам при каждом запуске, поэтому
`/setcommands` в BotFather бесполезен — он будет перезаписан.

## 8. Названия дней недели и формат суммы

**`bot/timeutil.py`**: `WEEKDAYS` (полные), `WEEKDAYS_SHORT` (в кнопках дней),
`money()` (формат «4 500 ₽»), `plural()` (1 визит / 2 визита / 5 визитов).

## 9. Ловушка: `bootstrap.py`

**`bot/bootstrap.py`** — стартовые услуги, часы и настройки. Они записываются **только
в пустую базу**. Поменяли там цены — на работающем боте ничего не изменится, правьте
через `py -m bot.admin`. Этот файл нужен, чтобы развернуть бота с нуля или для тестов.

---

## 10. Проверка после правок

Правка `texts.py`: сохранить файл → подождать 2 секунды → открыть `/start` в боте.
Перезапуск не нужен. Если в логе появилось «texts.py не перечитан (ошибка в файле)» —
в тексте синтаксическая ошибка, бот пока работает на прежних словах.

Правка любого другого `.py`: перезапустить бота, затем:

1. `/start` — приветствие, адрес, кнопки.
2. «Прайс» — цены и длительность.
3. Пройти запись на завтра — время и текст подтверждения.
4. `py -m bot.stats` — отчёт собирается, база читается.
5. `py -m unittest discover -s tests -t .` — 209 тестов не сломались.

Если что-то сломалось в тексте — бот напишет в лог `TelegramBadRequest: can't parse entities`:
это почти всегда незакрытый `<b>` или одиночный `<` в тексте. Верните строку из копии файла.

**Бэкап перед правками:** скопируйте папку `tg-bot` (или хотя бы `data/bot.db` и `bot/`)
в другую папку с датой — откат занимает полминуты.
