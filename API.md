# ZeroCams API (cursedapi v1.2)

Base URL: `/v1`. JSON-ответы и общие соглашения соответствуют **cursedapi v1.2**; локальная копия спецификации находится в [`docs/cursedapi/`](docs/cursedapi/README.md). Описание ниже сверено с текущими `app/routers/**`, `app/schemas/**`, `app/deps/**` и `app/core/**`. Полный справочник кодов: [`docs/cursedapi/docs/codes.md`](docs/cursedapi/docs/codes.md).

Обозначения в таблицах эндпоинтов:

- **Права** — кто допускается: `public` (без токена), `access` (действующий bearer сессии: user или admin), `admin` (только роль admin из БД), `access | share:<type>` (bearer ИЛИ share-токен, см. «Аутентификация»).
- **Тело** — содержимое `data` запроса (`data.<ключ>`); все тела — Request object `{data, options}` (см. ниже). `—` = тела нет.
- **Ответ** — ключ в `data` ответа. `custom` — не CursedJSON (бинарный/потоковый/WebSocket ответ, без конверта на успехе; ошибки до начала отдачи тела — обычный конверт).
- Rate limit указан в конце каждого раздела в формате «ёмкость / пополнение в минуту» на IP.

---

## 1. Общие соглашения

### 1.1 Envelope

Каждый JSON-ответ — CursedJSON envelope из пяти обязательных полей:

```json
{
  "code": "000",
  "code_detail": "Success.",
  "error": {},
  "metadata": {
    "request_id": "f47ac10b-58cc-4372-a567-0e02b2c3d479",
    "generated_at": 1760000000,
    "duration": 0.012345,
    "cursed_version": "1.2"
  },
  "data": {}
}
```

- `code` — строка из трёх цифр. Стандартные коды cursedapi занимают `000–383`, коды ZeroHome — `384–511`; HTTP-статус определяется кодом. Клиенту следует опираться на `code`, не на текст ошибки.
- `code_detail` — описание кода; `error` всегда присутствует и равен `{}` при успехе.
- `metadata` содержит `request_id`, `generated_at` (Unix time UTC) и `cursed_version: "1.2"`; `duration`, `warnings`, `deprecated`, `expand` и прикладные метаданные добавляются, когда применимы. `metadata.page` не используется.
- `data` всегда присутствует. Обычный list GET возвращает `settings` и массив ресурса; bulk GET возвращает массив ресурса без `settings`.
- Для не-JSON ответа конверта нет: код передаётся в `cursed-code`; `cursed-version` обязателен и там. Для CursedJSON заголовок `cursed-code` не дублирует поле `code`.

Справочник стандартных кодов — [`docs/cursedapi/docs/codes.md`](docs/cursedapi/docs/codes.md), реестр сервисных кодов — [`docs/migration_codes.md`](docs/migration_codes.md). ZeroHome использует именованные константы `app/core/codes.py`; номера стандартных кодов отличаются от v1.1.

### 1.2 Request object

JSON-тела с данными используют Request object:

```json
{
  "data": { "<ключ ресурса>": { "...": "..." } },
  "options": { "partial_allowed": false }
}
```

`data` обязателен, если endpoint принимает тело; одиночный объект находится под ключом в единственном числе (`cam`, `user`), bulk-массив — во множественном (`cams`, `users`). `options` необязателен, неизвестные опции игнорируются. `partial_allowed` относится к bulk; если одновременно передан query-параметр, значение из `options` имеет приоритет. DELETE и action endpoints могут иметь особые правила тела, указанные в разделе ресурса. Не-JSON тело и пустое тело там, где оно обязательно, возвращают ошибку.

### 1.3 Коды ответов

Используются коды cursedapi v1.2 из `app/core/codes.py`; не переносите числовые коды из v1.1. Наиболее частые:

| Код | HTTP | Значение в текущем API |
|---|---:|---|
| `000` | 200 | Успех |
| `002` / `004` / `007` | 200 | Изменено / частично изменено / изменений нет |
| `009` / `012` | 200 | Удалено / частично удалено |
| `014` | 200 | Авторизация выполнена |
| `019` | 200 | Пустой результат списка |
| `039` / `041` | 201 | Создано / частично создано |
| `059`, `063`, `066` | 400 | Неверный запрос / JSON / query-параметры |
| `068`, `070`, `269` | 400 / 422 | Обязательное поле / неверный тип / ошибка валидации |
| `153` | 400 | Функция не поддерживается endpoint-ом, включая `filter` |
| `158` | 400 | Превышен максимальный `limit` |
| `167`, `170`, `177` | 401 | Ошибка токена / токен истёк / токен не передан |
| `186`, `189` | 403 | Недостаточно роли / доступ к объекту запрещён |
| `215`, `217`, `226` | 404 / 404 / 405 | Объект не найден / маршрут не найден / метод не разрешён |
| `297`, `300` | 422 | Пустая позиция списка / длины списков поиска не совпадают |
| `314`, `319`, `321` | 429 | Общий лимит / лимит попыток входа / лимит endpoint-а |
| `384–511` | зависит от кода | Пространство сервисных кодов; см. справочник и `app/core/codes.py` |

Это краткая выборка, не полный список. Для интеграций сверяйтесь со стандартом v1.2 и [реестром сервисных кодов](docs/migration_codes.md). Код — строка из трёх цифр, не HTTP-статус. Новые прикладные ошибки:

| Код | HTTP | Константа | Ситуация |
|---|---:|---|---|
| `396` | 400 | `INVITATION_ALREADY_EXISTS` | Этот адрес уже приглашён к устройству. |
| `397` | 400 | `INVITATION_OWNER_FORBIDDEN` | Попытка пригласить владельца устройства. |
| `398` | 400 | `CONNECTION_DISABLED` | Ручная синхронизация отключённого соединения. |
| `399` | 400 | `IMPORTED_CAMERA_READ_ONLY` | Попытка изменить импортированную камеру. |
| `400` | 400 | `IMPORTED_CAMERA_DELETE_VIA_CONNECTION` | Попытка удалить импортированную камеру отдельно от соединения. |
| `401` | 409 | `ONVIF_CAMERA_AUTH_REJECTED` | Камера отклонила ONVIF-авторизацию или заблокировала её; включая период backoff. |
| `402` | 409 | `ONVIF_CAMERA_TIMEOUT` | Время ожидания ONVIF-ответа от камеры истекло. |
| `403` | 400 | `CLOUD_CAMERA_REQUIRES_HLS` | Прежний ответ для облачного `/stream`; номер сохранён, камеры Уфанета теперь поддерживают fMP4. |

Эти коды заменяют более общие в перечисленных случаях; старые коды `384–395` остаются зарегистрированными для остальных сценариев. Например, `"401"` в поле `code` означает ошибку ONVIF с HTTP 409, а не HTTP 401.

### 1.4 Аутентификация

Одна сессия — один непрозрачный bearer-токен (32 случайных байта, base64url). В БД хранится только SHA-256 токена; роль берётся из текущей записи пользователя. Источник истины — БД: logout и удаление сессии немедленно отзывают токен во всех воркерах. Сессия истекает при `last_seen <= now - 30 суток` и физически удаляется при обращении, перечислении сессий и фоновым заданием (раз в час, включая запуск). `last_seen` обновляется не чаще раза в 60 секунд (UTC Unix seconds), асинхронно фоновой записью вне пути запроса: запись может задержаться ещё на несколько секунд (при остановке сервера ожидающие обновления сбрасываются в БД). Период бездействия отсчитывается от **сохранённого** времени; значение может отставать от последнего запроса менее чем на 60 секунд плюс эта задержка. Изменение версии браузера (только цифры в User-Agent) обновляет UA; иное изменение удаляет сессию.

| Токен | Выдаётся | Принимается |
|---|---|---|
| **bearer сессии** | `POST /auth/register`, `POST /auth/login`, разовый `POST /auth/new-refresh` | все защищённые эндпоинты (роль admin определяется по БД) |
| **старый session JWT** | ранее выданный токен | только `POST /auth/new-refresh`, пока JWT и сессия действительны |
| **share JWT** | `POST /sharings` (поле `token`) | только эндпоинты с пометкой `share:<type>` (см. ниже) |

**Переход:** старый access JWT не принимается ни на одном маршруте, даже при существующей сессии. Клиент обменивает старый session/refresh JWT один раз через `/auth/new-refresh`; если его нет или он истёк, требуется повторный login. Миграция сохраняет старые строки сессий с `token_hash = NULL` для обмена; повторный/конкурентный обмен невозможен после первого успешного commit. Новый токен никогда не появляется в ответе до commit. Перед запуском новой версии обязательно применить Alembic-миграцию `47400_session_bearer`; существующие строки не удаляются. До завершения перехода оставьте прежний `JWT_SECRET_SESSION`: смена ключа делает старые refresh JWT непригодными для обмена; секреты старых access JWT более не используются. Старый `/auth/access` удалён.

Передача:

- `Authorization: Bearer <token>` — везде.
- `?token=<token>` — **только** на эндпоинтах, которые встраиваются в `<video>`/`<img>`/`hls.js`/WebSocket: стрим, PTZ, live-снимок, HLS, `GET /switches/{id}`, `POST /switches/{id}/state`, файл и снимок записи, WebRTC. Header `Authorization: Bearer` на них имеет приоритет. На остальных эндпоинтах `?token=` игнорируется (будет `177`).
- **Dash-encoding**: в `?token=` клиент может вставлять `-` после каждых 10 символов (обход CDN/WAF). Проверяются обе формы — исходная и снятая по позициям; это поддерживается и на WebSocket. Заголовок передаётся без преобразования.

Правила проверки:

| Ситуация | Код |
|---|---|
| Нет `Authorization` / пустой Bearer (на query-эндпоинтах — нет ни header, ни `?token=`) | `177` (401) |
| Схема не `Bearer` на обычном эндпоинте | `167` |
| Токен просрочен | `170` |
| Неизвестный/отозванный bearer, старый access JWT или неподходящий тип токена | `167` (401) |
| Неверная подпись/формат/алгоритм legacy refresh JWT на `/auth/new-refresh` | `167`–`174`, `139` |
| Сессия пользователя без роли admin на admin-эндпоинте | `186` (403) |
| Share-токен на `share:*` эндпоинте, но другой `type`/`device_type`/`device_id`/`filename`, либо запись `sharings` удалена (токен отозван) | `167` |

Все ответы 401 содержат `WWW-Authenticate: Bearer`.

**Share-токены** (создание — `POST /sharings`):

| `type` | `device_type` | Даёт доступ к |
|---|---|---|
| `stream` | `cams` | `GET /cams/{id}/stream`, `GET|POST /cams/{id}/ptz`, `GET /cams/{id}/snapshot`, `GET /cams/{id}/hls/playlist.m3u8`, `GET /cams/{id}/hls/{segment}`, WS `/cams/{id}/webrtc` (только этой камеры; без HLS-архива) |
| `device_use` | `switches` | `GET /switches/{id}`, `POST /switches/{id}/state`, `POST /switches/{id}/open` (только этого выключателя) |
| `record` | `cams` | `GET /cams/{id}/recordings/{recording_id}/file` и `/snapshot` — только для камеры и файла из токена |

Share-токен не даёт доступа к остальным эндпоинтам: на них он даёт `401/167`. Share-токен обходит проверки видимости/приглашений для своей камеры/выключателя.

С bearer-сессией **admin** управляет всеми устройствами, а **владелец** (`owner`) — своими. Принятое приглашение на устройство даёт права просмотра и использования включённого устройства. Принятое приглашение на соединение даёт права просмотра и использования его включённых и доступных устройств. Поля с учётными данными скрыты от гостей.

### 1.5 List-query (GET-списки)

Параметры и их доступность зависят от конкретного списка; `OPTIONS` публикует функции по HTTP-методу. Для стандартного `list_query` применяются следующие значения:

| Параметр | По умолчанию | Описание и ошибки |
|---|---|---|
| `limit` | 25 | 1..255 (у endpoint-а максимум может быть ниже). Нечисловое значение или `<1` — `129`; больше максимума — `158` |
| `offset` | 0 | Неотрицательное целое; неверное значение — `129` |
| `sort_by` | — | Поле или список полей из белого списка endpoint-а; недопустимое поле — `125` |
| `order` | `asc` | Только `asc` или `desc`; одно значение для всех `sort_by` либо по одному на поле; неверное значение/число направлений — `066` |
| `search` | — | Искомые значения, разделённые запятыми |
| `search_column` | — | Поля из белого списка; обязательно вместе с `search`, иначе `066`; недопустимое поле — `127` |
| `search_method` | `include` | Только методы сравнения: `equals`, `exactly`, `include`, `starts`, `ends`, `exclude`; неверный метод — `066` |
| `filter` | — | Поддерживается в списках сессий и подключений. Формат — Base64url без `=`. Ошибка выражения — `066`. На списках без поддержки — `153` |
| `expand` | endpoint-specific | Неподдерживаемое имя отношения — `160` (`EXPAND_NOT_SUPPORTED`); если expansion вообще не реализован на endpoint-е — `351` (`EXPAND_NOT_IMPLEMENTED`) |

Списки параметров разделяются запятыми. Значение с запятой заключайте в кавычки, например `search='Smith, John'`; одинаковые кавычки внутри значения удваиваются. Пустая позиция (`a,,b` или хвостовая запятая) — `297`; незакрытые/неправильно расположенные кавычки — `066`.

**Мультипоиск.** Значения `search`, `search_column` и `search_method` сопоставляются позиционно: i-е значение — i-му полю и методу сравнения. Сравнения:

| `search_method` | Условие |
|---|---|
| `equals`, `exactly` | точное равенство `=`; для целочисленного поля значение должно быть целым, иначе `066` |
| `include` | содержит подстроку (`LIKE %value%`, метод по умолчанию) |
| `starts` | начинается с (`LIKE value%`) |
| `ends` | заканчивается на (`LIKE %value`) |
| `exclude` | не содержит подстроку (`NOT LIKE %value%`) |

Одиночное значение `search_column` или `search_method` применяется ко всем значениям `search`. В остальных случаях длины списков должны совпадать; несовпадение — `300`. `search` и `search_column` должны передаваться вместе. Все простые условия соединяются через **AND**. Для логических выражений в списках сессий и подключений используйте [расширенный фильтр](docs/cursedapi/docs/filter.md). `OPTIONS` объявляет `GET.filter` и ссылку на схему с разрешёнными полями, операторами и пределами. Фильтр применяется вместе с правилами доступа и простым поиском до подсчёта `total`.

Пример: `?search=john,doe&search_column=name,surname&search_method=equals,include` означает `name = john AND surname LIKE %doe%`.

**Ответ списка.** Обычный list GET возвращает `data.settings` и массив ресурса. `settings` содержит `total`, `limit`, `offset`, нормализованный `order` (`asc`/`desc`), а также `sort_by`, `search`, `search_method`, `search_column` и `filter`. Если фильтр передан, `settings.filter` содержит его нормализованное представление Base64url, иначе `null`. Пустой список возвращается с кодом `019`; `metadata.page` не используется. Bulk GET возвращает выбранный массив без `settings` (см. [Bulk](#16-bulk)).

### 1.6 Bulk

Доступные bulk-операции зависят от ресурса. `{ids}` — целые через запятую, например `1,2,5`; дубликаты молча отбрасываются, порядок сохраняется; нецелая позиция → `269` с `error.path.ids`. Лимиты: **users 100, sessions 100, cams 100, switches 100, invitations 100, sharings 100, connections 50**. Превышение лимита элементов в теле или `ids` в пути возвращает `132`.

| Ресурс | POST bulk | GET bulk/{ids} | PATCH bulk/{ids} | DELETE bulk/{ids} | Максимум |
|---|---:|---:|---:|---:|---:|
| users | да | да | да | да | 100 |
| sessions | — | да | — | да | 100 |
| cams | да | да | да | да | 100 |
| switches | да | да | да | да | 100 |
| connections | да | да | да | да | 50 |
| invitations | да | да | — | да | 100 |
| sharings | да | да | — | да | 100 |
| push-settings, motion, stats | — | — | — | — | — |

| Операция | Путь | Тело |
|---|---|---|
| Создание | `POST /<ресурс>/bulk` | `data.<множ.>[]` — массив объектов создания |
| Чтение | `GET /<ресурс>/bulk/{ids}` | — |
| Изменение | `PATCH /<ресурс>/bulk/{ids}` | у cams, switches, connections: `data.<множ.>[]` — массив патчей, **i-й элемент применяется к i-му id**; у users также `data.users[]` — массив патчей, выровненный по `ids` в том же порядке. Длина массива должна совпадать с числом ids, иначе `269` |
| Удаление | `DELETE /<ресурс>/bulk/{ids}` | у users, sessions, cams, switches, connections, invitations и sharings принимается необязательное Request body с `options.partial_allowed`; также поддерживается query `?partial_allowed=`, при конфликте приоритет у тела. Если тело передано, `data` обязателен, например `{"data": {}, "options": {"partial_allowed": true}}` |

Режимы:

- **Атомарный** (`partial_allowed` не задан/`false`): первая же ошибка отклоняет весь запрос кодом этой ошибки (`269`, `215`, `189`, ...); ничего не применяется. Ответ успеха — `039`/`002`/`009`, `data.<множ.> = [объекты]` (для удаления — `[{"id": n}]`).
- **Частичный** (`partial_allowed=true`): применяется всё, что можно; если есть и успехи, и ошибки — `041`/`004`/`012` и Bulk object:

```json
{
  "code": "004", "code_detail": "Partially edited successfully.", "error": {},
  "metadata": {"…": "…"},
  "data": {"cams": {
    "succeeded": [ {"id": 1, "name": "z"} ],
    "failed": [ {"id": 7, "error": {"error": "Object not found"}} ]
  }}
}
```

  В `failed[].id` — id объекта (PATCH/DELETE) либо **индекс элемента запроса** (POST). Если провалились все элементы — HTTP-ошибка с общим кодом причины (если причина у всех одна; иначе `269`), а `data.<множ.>` несёт `{succeeded: [], failed: [...]}`.
- Невалидные элементы в атомарном режиме дают `269` без применения чего-либо.

Различия по ресурсам: `GET /cams|switches|connections|sessions/bulk/{ids}` атомарны — при любом отсутствующем **или невидимом** id весь запрос отвечает `215`, ни один объект не возвращается; `partial_allowed` для GET не поддерживается; `GET /users/bulk/{ids}` при чужих id отвечает `189`. Bulk GET возвращает только массив ресурса, без `data.settings`.

### 1.7 Заголовки

Во всех HTTP-ответах приложения (включая ошибки и OPTIONS; WebSocket handshake не входит в HTTP middleware):

| Заголовок | Значение |
|---|---|
| `cursed-version` | `1.2` |
| `cursed-duration` | время обработки, сек |
| `cursed-request-id` | уникальный id запроса (совпадает с `metadata.request_id`) |
| `cursed-deprecation` | `true` — только на устаревших маршрутах (сейчас таких нет) |
| `Cache-Control: no-store, no-cache, must-revalidate, max-age=0`, `Pragma: no-cache`, `Expires: 0` | по умолчанию; у эндпоинтов, выставляющих свой `Cache-Control` (файл записи, снимок записи, HLS-сегмент), он сохраняется |

**Rate limit.** Глобальный лимит 300 HTTP-запросов/мин на IP (ёмкость 300, пополнение 300/мин) применяется к HTTP-запросам; WebSocket handshake этим middleware не ограничивается. Для WebRTC действует отдельная корзина `cams_webrtc` (20 / 20). HTTP-заголовки `cursed-rate-limit-limit`, `cursed-rate-limit-remaining`, `cursed-rate-limit-reset` (unix-время полного пополнения), `cursed-rate-limit-policy` (`300;w=60`) возвращаются на успешных ответах. Отдельные лимиты эндпоинтов (указаны в разделах) — отдельные «корзины» на IP; при превышении: HTTP 429, код `321` (логин — `319`, глобальный — `314`), заголовки `Retry-After` и `cursed-retry-after` (сек), а для лимита эндпоинта — свои `cursed-rate-limit-*` с `remaining: 0`. Лимит проверяется до аутентификации.

**Корзины rate limit эндпоинтов** (на IP; имя корзины уникально для набора лимитов — одинаковое имя имеют только эндпоинты с одинаковым лимитом):

| Корзина | Ёмкость / в мин. | Эндпоинты |
|---|---|---|
| `cams_snapshot_live` | 600 / 600 | `GET /cams/{id}/snapshot` |
| `cams_recording_snapshot` | 3000 / 3000 (кэш 1 очко, генерация 3) | `GET /cams/{id}/recordings/{rid}/snapshot` |
| `switches_state_read` | 300 / 300 | `GET /switches/{id}` |
| `switches_state_write` | 30 / 30 | `POST /switches/{id}/state` |
| `cams_webrtc` | 20 / 20 | подключение WS `/cams/{id}/webrtc` |
| `webrtc_ice` | 60 / 60 | `GET /webrtc/ice` |
| `cams_stream` | 30 / 30 (open 10, attach 3) | `GET /cams/{id}/stream` |
| `cams_hls` | 240 / 240 | HLS прямого эфира |
| `cams_hls_archive` | 50 / 50 | HLS архива Ufanet |
| `cams_ptz_move` / `cams_recording_file` | 15 / 15 · 20 / 20 | PTZ POST · файл записи |
| `*_read` (users, cams, switches, connections, shares, invitations, push_settings, motion) | 60 / 60 | чтение |
| `*_write` (users, cams, switches, shares, invitations, push_settings) | 20 / 20 | запись |
| `connections_write` · `motion_write` · `motion_control` · `motion_photo` | 10 / 10 · 30 / 30 · 10 / 10 · 100 / 60 | |
| `stats` · `config` · `config_time` | 20 / 20 · 20 / 120 · 20 / 120 | `config_time`: `GET /config/time` |
| `cluster` | 20 / 20 | `GET /cluster` |
| `assignments` | 60 / 60 | `GET /assignments` и `GET /assignments/{function}/{resource_id}` |
| `system_settings_read` / `system_settings_write` | 60 / 60 · 30 / 30 | GET list/by key · PATCH by key |
| `nodes_read` / `nodes_write` | 60 / 60 · 30 / 30 | GET list/by id · PATCH by id |
| `auth_register` / `auth_login` / `auth_new_refresh` / `auth_logout` | 3 / 0.3 · 5 / 1 · 20 / 20 · 30 / 30 | |


**OPTIONS** на существующем HTTP-пути (включая пути с id) возвращает CursedJSON `data.endpoint = {path, methods, supported_functions}`. `Allow` содержит доступные методы и `OPTIONS`; запрещённый метод возвращает HTTP 405 с кодом `226` и `Allow`. Неизвестный путь возвращает `217`. WebSocket-only маршруты не включаются в HTTP OPTIONS.

`cursed-supported-functions` перечисляет включённые функции с привязкой к методу, например `GET.limit,GET.search,POST.bulk`; если дополнительных функций нет — `none`. Текущий middleware также выставляет `cursed-version`, `cursed-bulk`, `cursed-max-bulk`, `cursed-paging`, `cursed-paging-max-limit` (если известен), `cursed-streaming`, `cursed-search`, `cursed-auth` и `cursed-cache`.

Дополнительные объявленные функции `x-*`: `GET /config` — `x-client-version`; `GET /cams/{id}/snapshot` и `GET /cams/{id}/recordings/{rid}/snapshot` — `x-snapshot`; `GET /cams/{id}/recordings` — `x-time_range`; `GET /cams/{id}/recordings/{rid}/file` — `x-file`; `GET /stats` и `GET /stats/motion` — `x-period`; `POST /cams/{id}/motion/start` — `x-start`; `POST /cams/{id}/motion/stop` — `x-stop`.

Для маршрутов с зарегистрированным контрактом `OPTIONS` добавляет `cursed-schema-url`, если есть доступный контракт. GET по этой ссылке возвращает `data.schema` с запросами и ответами доступных методов. Для защищённых методов нужен Bearer **сессии**; share-токен сам по себе для discovery не подходит, даже если подходит для использования ресурса. Ранее существовавшее объявление методов и возможностей в `Allow` и `cursed-supported-functions` сохранено; наличие метода там не означает права на его выполнение или чтение защищённой схемы. Схемы возвращаются с `Cache-Control: private, no-store`. Поддержка фильтра определяется по `GET.filter` в `cursed-supported-functions`.

Спецификация v1.2 описывает `cursed-request-type` и `cursed-response-type`, однако текущий `options_headers()` их пока не формирует.

OPTIONS учитывает глобальный rate limit.

### 1.8 Служебные пути

Без авторизации, формат CursedJSON:

| Метод | Путь | Ответ |
|---|---|---|
| GET | `/v1/health` | `data = {"status": "ok"}` |
| GET | `/v1/version` | `data.version = {"api": "v1", "supported": ["v1"], "cursed": "1.2", "app": "<версия приложения>"}` |
| GET | `/v1/docs` | Swagger UI (FastAPI), custom, не CursedJSON |
| GET | `/v1/openapi.json` | OpenAPI-схема. Зарегистрированные контракты включают модели CursedJSON и варианты ответа с кодами |
| GET | `/v1/cursedapi.md` | Markdown, автоматически собранный из зарегистрированных контрактов |

---

## 2. Config и runtime-ресурсы

`/v1/config` оставлен для публичной конфигурации клиента. Runtime-настройки, ноды и назначения вынесены в отдельные ресурсы; путей `/v1/config/runtime...` в текущей реализации нет. Runtime-ресурсы доступны только admin bearer-сессии.

### Публичная конфигурация клиента

| Метод | Путь | Права | Ответ |
|---|---|---|---|
| GET | `/v1/config?v=…` | public | `data.config = {version, actual_version}`; `000`, `384` (необязательное обновление), `387` (обновление обязательно) |
| GET | `/v1/config/frontend` | public | `data.config = {version}` — версия приложения |
| GET | `/v1/config/frontend/supported_streams` | public | `data.streams[]` — доступные форматы этой установки |
| GET | `/v1/config/time` | public | `data.time` — UTC Unix timestamp в секундах; rate limit `config_time` |

Для `/v1/config`, `v` должен иметь вид `vMAJOR.MINOR.PATCH-Release|Beta|Alpha`. Неверный формат — `059`; неизвестная или обязательная к обновлению версия — сервисный код `387`; доступное необязательное обновление — `384`.

### Настройки системы

| Метод | Путь | Тело | Результат |
|---|---|---|---|
| GET | `/v1/global_settings` | List-query | `data.global_settings[]`, `data.settings`; `metadata.revision` |
| GET | `/v1/global_settings/{key}` | — | `data.global_setting = {key, value}`, `metadata.revision` |
| PATCH | `/v1/global_settings/{key}` | Request object `data.global_setting.value` | Обновляет одно разрешённое глобальное значение; возвращает `data.global_setting`, `metadata.revision` и `metadata.restart_required: true` |

Доступ к этим маршрутам есть только у администратора. Ответы содержат сохранённые значения, включая секреты, и имеют заголовок `Cache-Control: private, no-store`. Набор разрешённых ключей определяется runtime-конфигурацией приложения. Список поддерживает сортировку и поиск по `key`.

### Ноды

| Метод | Путь | Тело | Результат |
|---|---|---|---|
| GET | `/v1/nodes` | List-query | `data.nodes[]` и `data.settings`; поля включают `node_id`, `address`, `started_at`, `heartbeat_at`, `version`, `settings`, `capabilities` |
| GET | `/v1/nodes/{node_id}` | — | `data.node` с теми же полями |
| GET/PATCH | `/v1/nodes/{node_id}/node_settings` | PATCH: карта `data.node_settings` | Полная карта `data.node_settings`, `metadata.revision`; PATCH также возвращает `metadata.restart_required: true` |
| GET/PATCH | `/v1/nodes/{node_id}/node_capabilities` | PATCH: карта `data.node_capabilities` | Полная карта `data.node_capabilities`, `metadata.revision`; PATCH также возвращает `metadata.restart_required: true` |

Ноды регистрируются приложением при запуске. API позволяет читать и менять локальную конфигурацию ноды, но не создавать или удалять ноды. Неизвестная нода — `215`.

В `data.node_capabilities` PATCH принимает `enabled` и `capacity`. Поле `supported` доступно для чтения. В кластерном режиме `capacity` ограничивает число камер на ноде отдельно для `ingest` и `motion`. Значение `null` снимает лимит, а `0` исключает ноду из назначений для этой функции. Кластер учитывает новый лимит при очередной сверке назначений.

### Назначения

API показывает назначения в режиме чтения. Активные ноды захватывают, продлевают и освобождают аренды с проверкой поколения и владельца.

| Метод | Путь | Ответ |
|---|---|---|
| GET | `/v1/assignments` | List-query, `data.assignments[]` и `data.settings` |
| GET | `/v1/assignments/{function}/{resource_id}` | `data.assignment` |

Объект содержит `function`, `resource_id`, `owner_node_id`, `generation`, `expires_at`, `updated_at`. Несуществующее назначение — `215`. Ни системные, ни node-local секреты не возвращаются открытым значением.

## 3. Auth

Префикс `/v1/auth`. Тело — Request object.

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|
| POST | `/v1/auth/register` | public | `data.user = {name, surname, email, password}` | `039` (201), `data = {"user":{"id":n},"token":"<bearer>"}` | `269`, `115`, `321` |
| POST | `/v1/auth/login` | public | `data.credentials = {email, password}` | `014`, `data = {"token": "<bearer>"}` | `269`, `113`, `319` |
| POST | `/v1/auth/new-refresh` | старый session JWT | — | `036`, `data = {"token": "<bearer>"}` | `167`–`177`, `139` |
| POST | `/v1/auth/logout` | bearer | — | `034`, `data.session = {"id": sid}` | `167`–`177` |

Поля: `name`, `surname` — 1..64; `email` — валидный email ≤ 255 (приводится к нижнему регистру); `password` — 1..128. Регистрация всегда создаёт роль `user`.

- **register/login**: создают запись сессии (`ua` из `User-Agent`, `ip`); возвращают одноразово показанный непрозрачный bearer-токен. При регистрации выдаются также `data.user.id`.
- **new-refresh**: проверяет подпись, срок и владельца старого session JWT, существование и срок сессии, User-Agent по прежнему правилу; атомарно заменяет пустой `token_hash` новым хешем. Только один конкурентный запрос может успешно обменять JWT; повторный запрос получает `167`. Не принимает старый access JWT, новый bearer или истёкший refresh.
- **logout**: удаляет сессию, на которую указывает bearer.
- Rate limit: register 3 / 0.3 в мин; login 5 / 1 в мин (код `319`); new-refresh 20 / 20; logout 30 / 30.

---

## 4. Users

Префикс `/v1/users`. Ключи тела: `user` (один), `users` (bulk). Права доступа к объекту: admin — любой пользователь; user — только себя (чужой → `189`).

Объект `user` (`UserOut`; пароль наружу не отдаётся):

```json
{"id": 1, "name": "Ivan", "surname": "Petrov", "email": "ivan@example.com", "role": "user",
 "allow_record": 0, "allow_tuya_local": 0, "local_connections_allowed": false, "motion_detection_allowed": 0,
 "push": null, "push_metadata": null, "added_at": 1760000000, "updated_at": 1760000000}
```

`push` — `null | "telegram"`; `push_metadata` — `null | {"telegram": {"bot_token": "...", "telegram_id": 123}}`.

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|
| GET | `/v1/users` | access (user видит только себя) | list-query | `data.users[]` + `settings` | `125`–`129`, `158`, `297`, `300`, `066`, `351` |
| POST | `/v1/users` | admin | `data.user = {name, surname, email, password, role?, local_connections_allowed?}` | `039`, `data.user` | `186`, `269`, `115` |
| POST | `/v1/users/bulk` | admin | `data.users[]` (≤ 100) | Bulk (`039`/`041`) | `186`, `269`, `073`, `115`, `132` |
| GET | `/v1/users/bulk/{ids}` | access | — | `data.users[]` в порядке ids | `189`, `215`, `269`, `132` |
| PATCH | `/v1/users/bulk/{ids}` | access | `data.users[]` — патчи в порядке соответствующих ids | Bulk (`002`/`004`) | `189`, `215`, `269`, `115`, `132` |
| DELETE | `/v1/users/bulk/{ids}` | admin | необязательный Request body с `options.partial_allowed` или `?partial_allowed` | Bulk (`009`/`012`), `[{id}]` | `186`, `215`, `269`, `132` |
| GET | `/v1/users/me` | access (действующий bearer; текущий пользователь) | — | `data.user` | `215` |
| GET | `/v1/users/{id}` | access (своё или admin) | — | `data.user` | `189`, `215` |
| PATCH | `/v1/users/{id}` | access (своё или admin) | `data.user = {…}` (все поля необязательны) | `002`/`007`, `data.user` | `189`, `215`, `269`, `115` |
| DELETE | `/v1/users/{id}` | admin | — | `009`, `data.user = {"id": n}` | `186`, `215` |

- При создании пользователя администратор может задать `role` (`admin|user`, по умолчанию `user`) и `local_connections_allowed` (`true|false`, по умолчанию `false`). Остальные поля создания: `name` и `surname` длиной 1..64, `email` до 255 символов, `password` длиной 1..128.
- Патч поддерживает `name`, `surname`, `email`, `password`, `role`, `allow_record` (0/1), `allow_tuya_local` (0/1), `local_connections_allowed` (логическое значение), `motion_detection_allowed` (0/1), `push` (`telegram`) и `push_metadata`. Только администратор может менять роль и разрешения. Если обычный пользователь прислал эти поля, сервер пропускает их и возвращает предупреждение `Fields ignored (admin only): …` в `metadata.warnings`. Для `push = "telegram"` требуется `push_metadata.telegram`. Если передать `push_metadata` без `push`, сервер вернёт `269`. Если ничего не изменилось, сервер вернёт `007`.
- Удаление пользователя каскадно удаляет его камеры (с приглашениями и share-ссылками, останавливает стримы), выключатели (с приглашениями и ссылками), соединения и сессии. Удаление самого себя не запрещено.
- Сортировка/поиск по: `id, name, surname, email, role, added_at, updated_at`.
- Rate limit: чтение 60 / 60 (`users_read`), запись 20 / 20 (`users_write`; общая корзина с sessions).

---

## 5. Sessions

Префикс `/v1/users/{user_id}/sessions`. Доступ: свои сессии или admin (иначе `189`); несуществующий пользователь → `215`. Ключи: `session`, `sessions`. Bulk лимит 100.

Объект `session`: `{"id": 3, "uid": 1, "ua": "Mozilla/5.0 …", "ip": "203.0.113.5", "last_login": 1760000000, "last_seen": 1760000000, "updated_at": 1760000000, "added_at": 1760000000}`.

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|
| GET | `/v1/users/{user_id}/sessions` | access (свои/admin) | list-query | `data.sessions[]` + `settings` | `189`, `215`, query-коды |
| GET | `/v1/users/{user_id}/sessions/bulk/{ids}` | access | — | `data.sessions[]` | `189`, `215`, `269`, `132` |
| DELETE | `/v1/users/{user_id}/sessions/bulk/{ids}` | access | необязательный Request body с `options.partial_allowed` или `?partial_allowed` | Bulk `009`/`012`, `[{id}]` | `189`, `215`, `269`, `132` |
| GET | `/v1/users/{user_id}/sessions/{id}` | access | — | `data.session` | `189`, `215` |
| DELETE | `/v1/users/{user_id}/sessions/{id}` | access | — | `009`, `data.session = {"id": n}` | `189`, `215` |

Сортировка/поиск по: `id, uid, ua, ip, last_login, added_at, updated_at`. Сессия чужого пользователя (id не принадлежит `user_id`) → `215`. Rate limit — как у users.

---

## 6. Cams

Префикс `/v1/cams`. Ключи: `cam`, `cams`. Bulk лимит 100.

Объект камеры зависит от прав: **владелец/admin** получают `CamOutFull`, **приглашённый** — `CamOutRestricted`.

`CamOutFull`:

```json
{"id": 1, "owner": 1, "name": "Gate", "enabled": 1, "notify": 0,
 "protocol": "rtsp", "address": "192.168.1.10", "port": 554, "path": "/stream1",
 "username": "admin", "password": "secret",
 "control_protocol": "onvif", "control_address": "192.168.1.10", "control_port": 80,
 "control_username": "admin", "control_password": "secret",
 "onvif_enabled": 0, "onvif_snapshot_enabled": 0, "onvif_ptz_enabled": 0,
 "record": 0, "record_type": null, "record_metadata": null,
 "last_used": null, "last_used_by": null, "last_watched": null, "last_watched_by": null,
 "updated_at": 1760000000, "added_at": 1760000000}
```

`CamOutRestricted` содержит только: `id, owner, name, enabled, protocol, address, port, path, control_protocol, onvif_enabled, onvif_snapshot_enabled, onvif_ptz_enabled, record, record_type, last_used, last_used_by, last_watched, last_watched_by, updated_at, added_at` (без `notify`, `username`, `password`, `control_address|port|username|password`, `record_metadata`).

Оба варианта включают read-only поля активности: `last_used` / `last_used_by` фиксируют успешную команду PTZ, `last_watched` / `last_watched_by` — начало выдачи прямого эфира. Время в Unix-секундах, автор — ID пользователя; неизвестные значения и автор при использовании share-ссылки равны `null`. Превью, архив, чтение позиции PTZ и обычное чтение камеры не обновляют эти поля. fMP4 учитывается по первому отправленному фрагменту, WebRTC — по первому кадру, переданному медиатранспорту. HLS учитывается по первому обслуженному live-сегменту после 30 секунд без сегментов для этой сессии на данной ноде; это приближение, не подтверждение показа кадра в браузере.

В обоих вариантах ответа `protocol` — тип источника: `rtsp` для обычной камеры, `ufanet-smart-home` для камеры, импортированной из Умного дома Уфанет. В старых записях возможны `null` и другие строки. `ufanet-smart-home` назначает интеграция; в `CamCreate` и `CamPatch` это значение не принимается.

Поля создания (`CamCreate`): `protocol` (`rtsp`, **обязательно**), `address` 1..255 (**обязательно**), `port` 1..65535 (**обязательно**), `username` 1..255 (**обязательно**), `password` 1..128 (**обязательно**), `name` ≤ 255, `enabled` 0/1, `notify` 0/1, `path` ≤ 255, `control_protocol` (`onvif`), `control_address`, `control_port` 1..65535, `control_username`, `control_password`. Патч (`CamPatch`) дополнительно принимает `record`, `record_type`, `record_metadata`, `onvif_enabled`, `onvif_snapshot_enabled`, `onvif_ptz_enabled` в `data.cam` (или `data.cams[]` для bulk). Для изменения настроек записи требуется `allow_record = 1` у вызывающего пользователя. Включение `notify` (0→1) отправляет push-уведомление. Изменение `control_*` или передача ONVIF-флагов сбрасывает ONVIF-кэш.

### 6.1 CRUD

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|
| GET | `/v1/cams` | access (видимые) | list-query | `data.cams[]` + `settings` | query-коды |
| POST | `/v1/cams` | access | `data.cam = {…}` | `039`, `data.cam` (владелец — вызвавший) | `269` |
| POST | `/v1/cams/bulk` | access | `data.cams[]` | Bulk `039`/`041` | `269`, `073`, `132` |
| GET | `/v1/cams/bulk/{ids}` | access | — | `data.cams[]` в порядке ids; любой отсутствующий/невидимый id → `215` для всего запроса | `215`, `269`, `132` |
| PATCH | `/v1/cams/bulk/{ids}` | access (владелец/admin) | `data.cams[]` — i-й патч к i-му id | Bulk `002`/`004` | `189`, `215`, `269`, `132`, `399` |
| DELETE | `/v1/cams/bulk/{ids}` | access (владелец/admin) | необязательный Request body с `options.partial_allowed` или `?partial_allowed` | Bulk `009`/`012`, `[{id}]` | `189`, `215`, `269`, `132`, `400` |
| GET | `/v1/cams/{id}` | access (видимая) | — | `data.cam` | `215` |
| PATCH | `/v1/cams/{id}` | access (владелец/admin) | `data.cam = {…}` | `002`/`007`, `data.cam` | `189`, `215`, `269`, `399` |
| DELETE | `/v1/cams/{id}` | access (владелец/admin) | — | `009`, `data.cam = {"id": n}` | `189`, `215`, `400` |

Сортировка/поиск по: `id, name, address, protocol, enabled, added_at, updated_at`. Без `sort_by` порядок по `id`. Удаление камеры останавливает стрим/HLS, удаляет приглашения и share-ссылки. Rate limit: чтение 60 / 60 (`cams_read`), запись 20 / 20 (`cams_write`).

### 6.2 Стрим, PTZ, снимок (share:stream)

Права для четырёх эндпоинтов ниже: **access | share:stream** (`Authorization` или dash-encoded `?token=`). Для bearer сессии действует видимость камеры (`215`), приглашённый тоже может стримить и управлять PTZ.

| Метод | Путь | Тело | Ответ | Ошибки |
|---|---|---|---|---|
| GET | `/v1/cams/{id}/stream` | — | **custom**: поток `video/mp4` (fragmented MP4) | `167`–`177`, `215`, `321`, `332`, `361` |
| GET | `/v1/cams/{id}/ptz` | — | `data.ptz = {"pan": 0.0, "tilt": 0.0, "zoom": 0.0}` | `388`, `401`, `402`, `363`, `215`, auth-коды |
| POST | `/v1/cams/{id}/ptz` | `data.ptz = {pan?, tilt?, zoom?}` (хотя бы одно, float, без NaN/Inf) | `data.ptz = {"id", "pan", "tilt", "zoom"}` (echo команды) | `388`, `401`, `402`, `363`, `059`, `269`, auth-коды |
| GET | `/v1/cams/{id}/snapshot` | — | **custom**: `image/jpeg` (ONVIF-снимок; иначе при `INGEST_ENABLED` и живом хабе — последний GOP хаба, декодированный локальным ffmpeg без нового подключения к камере (кадр может быть старше «сейчас» до длины GOP, ~3 с); иначе кадр через ffmpeg из RTSP). Формат ответа не меняется | `215`, `321`, `332`, auth-коды |

- Стрим: ёмкость бюджета `cams_stream` 30 / 30 в мин.; открытие нового стрима стоит 10 очков, подключение к уже активному — 3.
- Стрим при `INGEST_ENABLED`: источник — постоянный ingest камеры (перекодировка по требованию, общая для всех зрителей). Формат ответа не меняется. При перезапуске ingest (смена настроек камеры, сбой, плановый перезапуск без зрителей) поток завершается штатно, клиент должен переподключиться (новый init-сегмент).
- PTZ: `388` — не задан `control_protocol` или PTZ не настроен/не поддерживается; `401` / HTTP 409 — камера отклонила учётные данные ONVIF или заблокировала доступ; `402` / HTTP 409 — таймаут ONVIF; `363` — прочая ошибка связи/протокола ONVIF; `059` — значение вне диапазона камеры. После отказа/блокировки камера не опрашивается по ONVIF в течение `ONVIF_AUTH_BACKOFF_SECONDS` (1800 с), код `401` отдаётся сразу; backoff сбрасывается сменой `control_*` или ONVIF-настроек. Rate limit: GET 60 / 60 (`cams_read`), POST 15 / 15 (`cams_ptz_move`).
- Код `402` охватывает истечение `ONVIF_TIMEOUT_SECONDS` и `TimeoutError` операции ONVIF. Транспортные исключения, не являющиеся `TimeoutError` (например, `httpx.ReadTimeout`), как и прежде, преобразуются в `363` / HTTP 502, если не распознаны как отказ авторизации.
- Снимок: 600 / 600 (`cams_snapshot_live`). Любая ошибка ONVIF-снимка (включая отказ авторизации и backoff) не отдаётся клиенту: используется фолбэк (хаб / RTSP).

Ошибка до начала отдачи потока/файла — обычный конверт (например `332` при неудачном запуске стрима); после старта потока ошибка конвертом не передаётся.

### 6.3 ONVIF-настройки

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|

Rate limit 20 / 20 (`cams_write`). Всегда возвращает `002` (даже без изменений). Приглашённый (не владелец) получает `189`.

### 6.4 Запись и записи

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|
| GET | `/v1/cams/{id}/recordings` | access (видимая камера) | list-query + `from`, `to` (unix-секунды) | `data.recordings[]` + `settings` | `389`, `215`, `066`, query-коды |
| GET | `/v1/cams/{id}/recordings/{recording_id}` | access (видимая камера) | — | `data.recording` | `389`, `215` |
| GET | `/v1/cams/{id}/recordings/{recording_id}/file` | access \| share:record | — | **custom**: файл (`video/mp4`) | `389`, `215`, auth-коды |
| GET | `/v1/cams/{id}/recordings/{recording_id}/snapshot?at=<сек>` | access \| share:record | — | **custom**: `image/jpeg` | `389`, `215`, `066`, `332`, `321` |

- `record_type` — `local`; `record_metadata = {"local": {"path": "<каталог>"}}`. При `record = 1` обязательны `record_type` (иначе `269`) и существующий читаемый каталог (иначе `059`). `386` — у пользователя не включён `allow_record`.
- Объект `recording`: `{"id": "2026-01-01_12-00.mp4", "filename": "2026-01-01_12-00.mp4", "format": "mp4", "started_at": 1760000000, "size_bytes": 1048576}`. `id` = имя файла. Поддерживаются файлы `.mp4`; `started_at` — mtime файла.
- Список записей: лимит по умолчанию **25**, максимум **255**; сортировка/поиск по `id, filename, format, started_at, size_bytes`; по умолчанию новые первыми (`started_at` по убыванию). `from`/`to` — фильтр по `started_at` (неверное число → `066`). OPTIONS показывает `x-time_range`. Фильтрация и сортировка выполняются в памяти по файловой системе.
- Файл: для валидного видео отдаётся `Cache-Control: public, max-age=2073600`. Снимок: `at` — секунда видео (≥ 0, иначе `066`); кэшированный снимок — `Cache-Control: public, max-age=2073600`; ошибка генерации — `332`.
- Файл записи поддерживает `Range` и `If-Range`: полный ответ `200` с `video/mp4`, один диапазон `206` с `Content-Range`, несколько — `206 multipart/byteranges`; неверный Range даёт `400 text/plain`, диапазон вне файла — `416 text/plain` и `Content-Range: bytes */<размер>`. Это ответы без CursedJSON с кодом в `cursed-code`. Сам `FileResponse` в этой версии не реализует ответ `304` на `If-None-Match` или `If-Modified-Since`.
- `record`-share-токен (с `?token=` dash-encoded) действует только для одной камеры и одного файла (`filename` токена = `recording_id`); для остальных эндпоинтов записей нужен access.
- Rate limit: чтение 60 / 60 (`cams_read`), запись 20 / 20, файл 20 / 20 (`cams_recording_file`), снимок записи — бюджет `cams_recording_snapshot` 3000 / 3000: кэш 1 очко, генерация 3 очка.

### 6.5 HLS (если `HLS_ENABLED`)

Права: **access | share:stream**. Бюджет прямого эфира `cams_hls` 240 / 240, 1 очко за запрос. У HLS-архива Ufanet отдельный бюджет 50 / 50.

| Метод | Путь | Ответ | Ошибки |
|---|---|---|---|
| GET | `/v1/cams/{id}/hls/playlist.m3u8` | **custom**: `application/vnd.apple.mpegurl`; если токен передан в `?token=`, он дописывается к URL каждого сегмента | `059` (HLS отключён), `215`, `332`, `321` |
| GET | `/v1/cams/{id}/hls/{segment}` | **custom**: локальный сегмент `*.ts` с `video/mp2t`; для облачной камеры Content-Type определяет провайдер, запасной — `application/octet-stream` | `059`, `219` (не `.ts`/нет файла), `215`, `332`, `321` |
| GET | `/v1/cams/{id}/hls/archive/playlist.m3u8?start=…&duration=…` | **custom**: плейлист облачного архива Ufanet, `application/vnd.apple.mpegurl` | `059`, `215`, `332`, `321` |
| GET | `/v1/cams/{id}/hls/archive/resource/{key}?start=…&duration=…` | **custom**: ресурс облачного архива с Content-Type провайдера, запасной — `application/octet-stream` | `059`, `219`, `332`, `321` |

HLS-сессия запускается первым запросом плейлиста и останавливается после `HLS_IDLE_TIMEOUT_SECONDS` без запросов; после перезапуска источника нумерация сегментов продолжается, а плейлист помечается `EXT-X-DISCONTINUITY`.

Архивные маршруты требуют access-токен сессии (не share), `start` ≥ 1 и `duration` от 1 до 86400 секунд; те же параметры используются при запросе ресурсов из плейлиста. Локальный live-сегмент поддерживает Range, как файл записи, в том числе `206`, `400` и `416`. На этих ответах streaming middleware ставит `cursed-code: 017`; облачный сегмент Range не обрабатывает. Для фото события движения Range поддерживается только у старого локального файла, но не у фото из объектного хранилища.

В кластере каждая нода обслуживает `/stream`, HLS и WebRTC локально. Для обычных камер источник fMP4 поступает от владельца аренды `ingest`. HLS-плейлист и его сегменты запрашиваются у одной ноды.

### 6.6 WebRTC (если `WEBRTC_ENABLED`)

`WS /v1/cams/{id}/webrtc?token=<bearer или share:stream токен>` — **custom WebSocket** (не CursedJSON). Токен — только в query, dash-кодирование поддерживается (обязателен; без него — отказ рукопожатия). При ошибке авторизации, отключении WebRTC или превышении лимита сервер вызывает `close(1008)` до `accept`: клиент обычно получает отказ HTTP-рукопожатия `403`, а не кадр закрытия WebSocket. Права на камеру проверяются так же, как у stream/PTZ: access-токен — владелец, admin или приглашённый (accepted, камера `enabled`); share-токен — тип `stream` для этой камеры и неотозванная ссылка. Rate limit подключения: 20 / 20 (`cams_webrtc`).

Протокол (JSON-сообщения): сервер → клиент `{"type": "offer", "sdp": "..."}`; клиент → сервер `{"type": "answer", "sdp": "..."}` и `{"type": "ice_candidate", "candidate": ...}`, где `candidate` — объект из `RTCIceCandidate.toJSON()` или `null` после завершения сбора; ошибки: `{"type": "error", "message": "..."}` (нет SDP, неизвестный тип сообщения, ошибка обработки answer — после неё соединение закрывается).

**ICE-серверы для клиента.** `GET /v1/webrtc/ice` — `Authorization: Bearer <bearer сессии или share:stream токен>` (share-токен любой камеры, ссылка не отозвана; `?token=` не принимается; session-токен и share других типов — `167`; без токена — `177`). Rate limit 60 / 60 (`webrtc_ice`, `321`). Ответ `000`: `data.ice = {"ice_servers": [{"urls": ["stun:..."]}, {"urls": ["turn:host:3478?transport=udp", "turns:host:5349?transport=tcp"], "username": "<unix-время истечения>", "credential": "<HMAC-SHA1 base64>"}], "ttl": 3600}`. STUN — из `WEBRTC_STUN_SERVER`; TURN (udp) — `WEBRTC_TURN_SERVER` + `WEBRTC_TURN_SECRET` с временными учётными данными (coturn `use-auth-secret`, срок `WEBRTC_TURN_CREDENTIAL_TTL_SECONDS`, по умолчанию 3600); `turns:` (tcp) добавляется при заданном `WEBRTC_TURNS_SERVER`. Секрет в ответ не попадает; если TURN не настроен — только STUN, если ничего нет — `ice_servers: []`. Эндпоинт не зависит от `WEBRTC_ENABLED`.

**Адреса в SDP.** При `WEBRTC_HIDE_PRIVATE_CANDIDATES=true` (по умолчанию) в SDP-offer сервера нет кандидатов с адресами 10/8, 172.16/12, 192.168/16, 127/8, 169.254/16, 100.64/10, 0.0.0.0, `::1`, `fc00::/7`, `fe80::/10` (и IPv4-mapped вариантов); `raddr` приватного происхождения заменяется на `0.0.0.0 rport 0`, `c=`/`m=` указывают на первый оставшийся кандидат или `0.0.0.0:9`. Публичность обеспечивают relay (TURN сервера) и server-reflexive (STUN); при заданных `WEBRTC_PUBLIC_IP` и `WEBRTC_UDP_PORT_MIN/MAX` дополнительно добавляется srflx-кандидат `WEBRTC_PUBLIC_IP:<локальный порт>` (нужен проброс UDP 1:1 этого диапазона). Клиентам из той же LAN нужен hairpin NAT либо relay.

При `INGEST_ENABLED` и онлайн-хабе камеры видео берётся из постоянного ingest (камера не опрашивается заново на каждое подключение, первый кадр быстрее; иначе — прежний путь через RTSP). При перезапуске ingest сервер закрывает WS кодом `1012` (причина «Поток завершён»): клиент переподключается, новая сессия стартует на новом потоке; прочие сбои потока — `1011`.

**Звук.** Если у камеры есть аудиодорожка (она объявлена в init-сегменте ingest-хаба), в offer добавляется второй `m=audio` (sendonly, Opus, моно 48 кГц), синхронизированный с видео общей временной шкалой; решение принимается до создания offer — без звука в потоке (или без хаба: прямой RTSP-путь только видео) аудио-трансивера нет. Звук включён по умолчанию, отключается `WEBRTC_AUDIO_ENABLED=false`. Сбой аудио-декодера не обрывает сессию: дальше идёт тишина, видео продолжается.

---

## 7. Switches

Префикс `/v1/switches`. Ключи: `switch`, `switches`. Bulk лимит 100. Видимость — как у камер (владелец/admin/приглашённый с `enabled=1`; невидимый — `215`). Список возвращает только корневые выключатели (`parent = null`); у «мастер»-выключателя в ответе есть массив `children` (видимые дочерние каналы), у одиночного `GET` и bulk-GET — тоже.

`SwitchOutFull` (владелец/admin):

```json
{"id": 5, "owner": 1, "name": "Light", "enabled": 1, "notify": 0,
 "control_protocol": "tuya_cloud",
 "control_metadata": {"access_id": "…", "access_secret": "…", "endpoint": "openapi.tuyaeu.com", "device_id": "…", "dp_codes": null, "dp_code": "switch_1", "region": null},
 "state": 0, "state_updated_at": 1760000000, "updated_at": 1760000000, "added_at": 1760000000,
 "last_used": null, "last_used_by": null, "children": null}
```

`SwitchOutRestricted` (приглашённый): `id, owner, name, enabled, control_protocol, state, state_updated_at, last_used, last_used_by, updated_at, added_at, children` (без `notify`, `control_metadata`).

`last_used` (Unix-секунды) и `last_used_by` (ID пользователя или `null` для share-ссылки) отражают последнюю успешно отправленную команду на этот выключатель или СКУД. Чтение состояния и фоновая синхронизация не меняют эти поля.

Поля создания: `control_protocol` ∈ `tuya_local|tuya_cloud|custom` (**обязательно**), `control_metadata` (объект; формат зависит от протокола, лишние ключи отклоняются), `name` ≤ 255, `enabled` 0/1, `notify` 0/1.

`control_metadata`:

- `tuya_local`: `{device_id, ip, local_key, version}` (все обязательны; требуется `allow_tuya_local = 1` у пользователя, иначе `385`).
- `tuya_cloud`: `{access_id, access_secret, endpoint, device_id}` с необязательным `region`. Можно передать `dp_codes` (список для мастер-строки) либо `dp_code` (один код). `endpoint` принимает известный хост Tuya OpenAPI или код региона из списка для подключений.
- `custom`: `{on: {request, response?}, off: {request, response?}, sync?: {request, response}}`, где `request = {url (http/https), method (GET|POST|PUT|PATCH|DELETE), headers?, body?}`, `response = {path ("status://" | "header://<имя>" | "json://body…"), map: {<значение>: 0|1}}`.

Патч поддерживает поля `name`, `enabled`, `notify`, `control_protocol` и `control_metadata`. Для смены протокола нужны оба поля `control_*`, иначе API отвечает `269`. Переключение на Tuya Cloud или Ufanet запрещено. Для выключателей, созданных синхронизацией, PATCH и DELETE возвращают `189`. Чтение, приглашения, ссылки и команды остаются доступны по правилам доступа к устройству.

Для любого локального адреса в `custom.on`, `custom.off` и `custom.sync` требуется `local_connections_allowed = true` у владельца выключателя. Сервер проверяет адреса при записи и при каждом HTTP-подключении. Приглашённый или пользователь со ссылкой `device_use` может управлять таким выключателем без собственного флага. Отзыв разрешения у владельца блокирует его локальные адреса. Запросы не следуют перенаправлениям.

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|
| GET | `/v1/switches` | access (видимые) | list-query | `data.switches[]` + `settings` | query-коды |
| POST | `/v1/switches` | access | `data.switch = {…}` | `039`, `data.switch` | `189`, `385`, `269` |
| POST | `/v1/switches/bulk` | access | `data.switches[]` | Bulk `039`/`041` | `189`, `385`, `269`, `073`, `132` |
| GET | `/v1/switches/bulk/{ids}` | access | — | `data.switches[]` | `215`, `269`, `132` |
| PATCH | `/v1/switches/bulk/{ids}` | access (владелец/admin) | `data.switches[]` — i-й патч к i-му id | Bulk `002`/`004` | `189`, `385`, `215`, `269`, `132` |
| DELETE | `/v1/switches/bulk/{ids}` | access (владелец/admin) | необязательное `{options}` или `?partial_allowed` | Bulk `009`/`012` | `189`, `215`, `269`, `132` |
| GET | `/v1/switches/{switch_id}` | access (видимый) | — | `data.switch` | `215` |
| PATCH | `/v1/switches/{switch_id}` | access (владелец/admin) | `data.switch = {…}` | `002`/`007`, `data.switch` | `189`, `385`, `215`, `269` |
| DELETE | `/v1/switches/{switch_id}` | access (владелец/admin) | — | `009`, `data.switch = {"id": n}` | `189`, `215` |
| POST | `/v1/switches/{id}/state` | access \| share:device_use | `data.state = {"state": 0\|1}` | `data.state = {"state", "state_updated_at"}` | `189`, `215`, `269`, `332`, auth-коды |
| POST | `/v1/switches/{id}/open` | access \| share:device_use | — | `data.open = {"success": true}` | `215`, `269`, `361`, auth-коды |

- `POST …/state` отправляет команду устройству; при ошибке — `332`; для мастер-строки состояние применяется ко всем дочерним, для дочерней пересчитывается агрегат мастера. Для СКУД Ufanet используйте `POST …/open`: команда `POST …/state` не поддерживается. Сохранённое состояние обычных выключателей читают из `GET /v1/switches/{id}`. Токен `share:device_use` даёт ограниченный ответ без метаданных управления, активности и дочерних устройств. Неизвестный `control_protocol` у выключателя → `059`.
- Сортировка/поиск по: `id, name, enabled, control_protocol, state, added_at, updated_at`.
- Rate limit: чтение 60 / 60 (`switches_read`), запись 20 / 20 (`switches_write`), состояние — раздельные корзины: GET 300 / 300 (`switches_state_read`), POST 30 / 30 (`switches_state_write`); открытие СКУД — 30 / 30 (`switches_open`).

---

## 8. Connections

Префикс `/v1/connections`. Ключи `connection` и `connections`. Bulk лимит **50**. Поддерживаются провайдеры `tuya_cloud` и `ufanet-smart-home`. Синхронизация Tuya создаёт выключатели `added_by = auto`. Список и детали доступны владельцу, admin и адресату принятого приглашения на включённое соединение. В ответе гостю `meta` пуст, а `last_sync_error` равен `null`.

Объект `connection`:

```json
{"id": 2, "uid": 1, "provider": "tuya_cloud", "name": "My Tuya",
 "meta": {"access_id": "abc", "endpoint": "openapi.tuyaeu.com", "tuya_uid": null},
 "enabled": 1, "last_synced_at": 1760000000, "last_sync_error": null,
 "added_at": 1760000000, "updated_at": 1760000000}
```

При создании требуются `provider`, `name` длиной 1..255 и `meta`. Поле `enabled` принимает 0/1 и по умолчанию равно 1. Для `tuya_cloud` формат `meta` — `{access_id, access_secret, endpoint, tuya_uid?}`, где `endpoint` — код региона `cn|us|us-e|eu|eu-w|in|sg` либо хост из справочника Tuya. Для `ufanet-smart-home` передаются `{contract, password}`. Патч поддерживает `name`, `enabled` и полную замену `meta`. Невалидный `meta` в патче возвращает `393`. Включённое подключение синхронизируется после создания, изменения реквизитов и по ручному запросу.

При переименовании подключения Ufanet сохраняются устройства и выданный доступ. При изменении реквизитов или флага `enabled` камеры и СКУД удаляются вместе с приглашениями и ссылками. Если подключение включено, доступные камеры и shared СКУД импортируются заново с `enabled = 1`. Новые выключатели Tuya также создаются включёнными в сервисе, а их физическое состояние берётся из ответа Tuya. Существующие отключённые импортированные устройства сохраняют значение `enabled`. Пустой каталог СКУД при действующей авторизации считается успешным ответом и отмечает прежние СКУД недоступными до повторного появления в каталоге. Ошибки получения характеристик Tuya сохраняют ранее импортированные устройства. Ошибки чтения состояния Tuya сохраняют последнее известное состояние. Поля `status`, `last_checked_at` и `last_sync_error` отражают результат синхронизации обоих провайдеров.

Камеры Ufanet поддерживают снимок, live HLS, fMP4 (`/stream`) и WebRTC (`/webrtc`, только видео) через существующие маршруты. fMP4 и WebRTC используют live-источник провайдера серверным способом и не зависят от `HLS_ENABLED`; они не передают клиенту URL и токены провайдера. При окончании live-источника нужно переподключиться. Ошибка запуска fMP4 для доступной камеры — `361` (HTTP 502). `GET /v1/cams/{id}/hls/archive/playlist.m3u8?start=<unix>&duration=<секунды>` выдаёт архивный HLS, длительность от 1 до 86400 секунд. `GET /v1/cams/{id}/hls/archive/resource/{key}` выдаёт ресурс плейлиста и принимает те же параметры времени. Оба запроса требуют авторизацию сессии и доступ к камере. `POST /v1/switches/{id}/open` открывает включённую shared СКУД владельцем, администратором, приглашённым пользователем или по ссылке `share:device_use`. При неоднозначном ответе результат открытия неизвестен.

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|
| GET | `/v1/connections` | access | list-query | `data.connections[]` + `settings` | query-коды |
| POST | `/v1/connections` | access | `data.connection = {…}` | `039`, `data.connection` | `269` |
| POST | `/v1/connections/bulk` | access | `data.connections[]` (≤ 50) | Bulk `039`/`041` | `269`, `073`, `132` |
| GET | `/v1/connections/bulk/{ids}` | access | — | `data.connections[]` | `215`, `269`, `132` |
| PATCH | `/v1/connections/bulk/{ids}` | access (владелец/admin) | `data.connections[]` — i-й патч к i-му id | Bulk `002`/`004` | `189`, `215`, `269`, `132`, `393` |
| DELETE | `/v1/connections/bulk/{ids}` | access (владелец/admin) | необязательное `{options}` или `?partial_allowed` | Bulk `009`/`012` | `189`, `215`, `269`, `132` |
| GET | `/v1/connections/{connection_id}` | access | — | `data.connection` | `215` |
| PATCH | `/v1/connections/{connection_id}` | access (владелец/admin) | `data.connection = {…}` | `002`/`007`, `data.connection` | `189`, `215`, `269`, `393` |
| DELETE | `/v1/connections/{connection_id}` | access (владелец/admin) | — | `009`, `data.connection = {"id": n}` | `189`, `215` |
| POST | `/v1/connections/{connection_id}/sync` | access (владелец/admin) | — | `000`, `data.connection` | `215`, `189`, `398` (соединение выключено) |

Удаление соединения удаляет его приглашения, авто-выключатели и импортированные камеры вместе с приглашениями и share-ссылками устройств. При перепривязке к другому аккаунту провайдера приглашения на соединение отзываются. Переименование, отключение и повторное включение соединения или обновление пароля того же аккаунта сохраняют приглашения. Сортировка и поиск поддерживают `id, provider, name, enabled, added_at, updated_at`. Rate limit для чтения 60 / 60 (`connections_read`), для записи и sync 10 / 10 (`connections_write`).

---

## 9. Invitations

Префикс `/v1/invitations`. Ключи `invitation` и `invitations`. Адресат получает доступ после `accept`. Для `device_type = "connections"` поле `device_id` содержит ID соединения.

При принятии приглашения на соединение сервер удаляет ожидающие и принятые приглашения этого адресата на устройства в этом соединении. Пока приглашение на соединение ожидает ответа, действуют существующие одиночные приглашения. После принятия создание и принятие дубликатов блокируются. Удаление приглашения на соединение прекращает доступ через него. Ранее удалённые одиночные приглашения при этом не восстанавливаются.

Принятое приглашение на соединение даёт доступ к его включённым и доступным текущим и будущим устройствам: прямому эфиру, снимкам, доступному архиву, просмотру событий движения, PTZ, чтению и изменению состояния выключателей и открытию СКУД (если устройство поддерживает соответствующую операцию). Уведомления не подключаются автоматически. Изменение настроек, удаление устройств и событий, синхронизация соединения и выдача доступа остаются за владельцем или admin. HLS проверяет доступ при запросе каждого сегмента. Длительные гостевые MP4- и WebRTC-потоки проверяют доступ примерно каждые пять секунд.

Для приглашения на соединение сервер сохраняет ID аккаунта, если адресат уже зарегистрирован. Если аккаунт появится позже, сервер привяжет приглашение к его ID при принятии, в том числе при принятии администратором. Смена email сохраняет ожидающее или принятое приглашение за привязанным аккаунтом. Регистрация по-прежнему допускает email без подтверждения.

Объект `invitation`: `{"id": 4, "device_type": "cams", "device_id": 1, "email": "friend@example.com", "invited_by": 1, "status": "pending", "added_at": 1760000000, "updated_at": null}` (`status`: `pending|accepted`; `updated_at` может быть `null`).

Видимость: admin — все; остальные — отправленные ими или адресованные на их email (иначе `215`).

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|
| GET | `/v1/invitations` | access | list-query | `data.invitations[]` + `settings` | query-коды |
| GET | `/v1/invitations/pending` | access (только входящие текущего аккаунта, включая admin) | list-query; по умолчанию `sort_by=id&order=desc` | `data.invitations[]` + `settings` | query-коды |
| GET | `/v1/invitations/{id}` | access (видимое) | — | `data.invitation` | `215` |
| POST | `/v1/invitations/bulk` | access (владелец устройств/admin) | `data.invitations[]` (≤ 100) | Bulk: создание приглашений | `215`, `189`, `390`, `396`, `397`, `269`, `132` |
| GET | `/v1/invitations/bulk/{ids}` | access | — | `data.invitations[]` без `settings` (до 100 ids) | `215`, `269`, `132` |
| POST | `/v1/invitations` | access (владелец цели/admin) | `data.invitation = {device_type: "cams"\|"switches"\|"connections", device_id, email}` | `039`, `data.invitation` (`status = pending`) | `215`, `189`, `390`, `396`, `397`, `269` |
| POST | `/v1/invitations/{id}/accept` | access (адресат или admin) | — | `002`/`007`, `data.invitation` | `215`, `189`, `396`, `397` |
| POST | `/v1/invitations/{id}/decline` | access (адресат или admin) | — | `009`, `data.invitation = {"id": n}` (приглашение удаляется) | `215`, `189` |
| DELETE | `/v1/invitations/bulk/{ids}` | access (отправитель, адресат, владелец соединения или admin) | необязательный Request body с `options.partial_allowed` или `?partial_allowed` (до 100 ids) | Bulk `009`/`012` | `215`, `189`, `269`, `132` |
| DELETE | `/v1/invitations/{id}` | access (отправитель, адресат, владелец соединения или admin) | — | `009`, `data.invitation = {"id": n}` | `215`, `189` |

`396` / HTTP 400 — адрес уже приглашён к этому устройству (сравнение email без учёта регистра); `397` / HTTP 400 — попытка пригласить владельца. `390` / HTTP 400 сохраняется, например, для повтора одного адреса в ещё не выполненном атомарном bulk-запросе. При частичном bulk-успехе корневой код — `041`, причины отдельных элементов приведены в `failed[].error` без отдельного машинного кода. При полном отказе с `partial_allowed=true` однородные причины дают их общий код; разные причины только из `390`/`396`/`397` дают прежний общий `390` / HTTP 400. При смешении с другими причинами, например ошибкой валидации или прав, используется общий fallback `269` / HTTP 422. `accept` отправителем (не адресатом и не admin) → `189`; повторный `accept` → `007`. Сортировка/поиск по: `id, device_type, device_id, email, status, invited_by, added_at, updated_at`. Rate limit: чтение 60 / 60, запись (включая accept/decline) 20 / 20.

---

## 10. Shares

Префикс `/v1/sharings`. Ключи: `sharing`, `sharings`. Share-ссылка = запись + JWT-токен (`type`, `device_type`, `device_id`, `filename`); удаление записи **отзывает** токен.

Объект `share` (`SharingOut`): `{"id": 7, "uid": 1, "type": "stream", "device_type": "cams", "device_id": 1, "filename": null, "updated_at": 1760000000, "added_at": 1760000000}`.

Видимость: admin — все; остальные — только свои (чужие — `215`).

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|
| GET | `/v1/sharings` | access | list-query | `data.sharings[]` + `settings` | query-коды |
| GET | `/v1/sharings/{id}` | access (своё/admin) | — | `data.sharing` | `215` |
| POST | `/v1/sharings/bulk` | access (владелец устройств/admin) | `data.sharings[]` (≤ 100) | Bulk: создание ссылок | `392`, `215`, `189`, `269`, `389`, `132` |
| GET | `/v1/sharings/bulk/{ids}` | access | — | `data.sharings[]` без `settings` (до 100 ids); токены не раскрываются | `215`, `269`, `132` |
| POST | `/v1/sharings` | access (владелец устройства/admin) | `data.sharing = {device_type, device_id, type, filename?, ttl_seconds?}` | `039`, `data.sharing = {"id", "type", "device_type", "device_id", "filename", "token", "expires_at"}` | `392`, `215`, `189`, `269`, `389` |
| DELETE | `/v1/sharings/bulk/{ids}` | access (свои/admin) | необязательный Request body с `options.partial_allowed` или `?partial_allowed` (до 100 ids) | Bulk `009`/`012` | `215`, `189`, `269`, `132` |
| DELETE | `/v1/sharings/{id}` | access (своё/admin) | — | `009`, `data.sharing = {"id": n}` | `215` |

- Допустимые пары: камеры — `type` ∈ `stream|record`; выключатели — только `device_use`; иное → `392`. `type = record` требует `filename` (имя существующего файла записи камеры; иначе `215`/`389`); для остальных типов `filename` недопустим (`269`).
- `ttl_seconds`: по умолчанию минимальный TTL конфигурации; допустимый диапазон задаётся конфигурацией `[SHARE_TOKEN_MIN_TTL_SECONDS, SHARE_TOKEN_MAX_TTL_SECONDS]` (в тестах 60..3600), вне диапазона → `392` (схема сама допускает 1..31536000). `expires_at` — unix-время истечения токена. Токен возвращается **только при создании**.
- Сортировка/поиск по: `id, uid, type, device_type, device_id, added_at, updated_at`. Rate limit: чтение 60 / 60, запись 20 / 20.

Пример ответа создания:

```json
{"code": "039", "code_detail": "Created successfully.", "error": {}, "metadata": {"…": "…"},
 "data": {"sharing": {"id": 7, "type": "stream", "device_type": "cams", "device_id": 1,
                    "filename": null, "token": "eyJ…", "expires_at": 1760003600}}}
```

---

## 11. Push settings

Персональные настройки уведомлений пользователя для устройства. Ключ: `push_settings`. Доступ к устройству: admin, владелец или приглашённый с принятым приглашением (иначе `189`; устройство не найдено — `215`). Запись настроек создаётся автоматически с дефолтами при первом `GET`/`PATCH` (в том числе `GET` имеет побочный эффект создания).

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|
| GET | `/v1/cams/{cam_id}/push_settings` | access | — | `data.push_settings` | `189`, `215` |
| PATCH | `/v1/cams/{cam_id}/push_settings` | access | `data.push_settings = {…}` | `002`/`007`, `data.push_settings` | `189`, `215`, `269` |
| GET | `/v1/switches/{switch_id}/push_settings` | access | — | `data.push_settings` | `189`, `215` |
| PATCH | `/v1/switches/{switch_id}/push_settings` | access | `data.push_settings = {…}` | `002`/`007`, `data.push_settings` | `189`, `215`, `269` |

Объект (значения по умолчанию в скобках; в патче все поля необязательны):

```json
{"id": 1, "user_id": 1, "device_type": "cams", "device_id": 1,
 "enabled": 1, "motion_detection_enabled": 0, "motion_min_confidence": 0.6, "motion_min_object_size": 0.02,
 "motion_detect_person": 1, "motion_detect_dog": 1, "motion_detect_cat": 1,
 "motion_detect_car": 1, "motion_license_plate_ocr": 1,
 "notify_offline": 1, "notify_online": 1, "notify_state_change": 1,
 "created_at": 1760000000, "updated_at": 1760000000}
```

Ограничения: флаги 0/1; `motion_min_confidence`, `motion_min_object_size` — 0.0..1.0. Неизвестные поля возвращают `269`. Rate limit: чтение 60 / 60 (`push_settings_read`), запись 20 / 20 (`push_settings_write`).

---

## 12. Motion

Детекция движения камеры. Ключи: `motion_event`, `motion_events`, `motion`. Доступ к камере (чтение): admin, владелец или приглашённый с принятым приглашением (иначе `189`; камера/событие не найдены — `215`). Управление и удаление — владелец/admin (иначе `189`).

Объект `motion_event`: `{"id": 10, "cam_id": 1, "detected_at": 1760000000, "object_type": "person", "confidence": 0.87, "object_size": 0.12, "license_plate": null, "photo_filename": "…jpg", "bbox_x": 10, "bbox_y": 20, "bbox_width": 100, "bbox_height": 200, "notified_user_ids": "1,2"}`.

| Метод | Путь | Права | Тело | Ответ | Ошибки |
|---|---|---|---|---|---|
| GET | `/v1/cams/{cam_id}/motion_events` | access (чтение камеры) | list-query | `data.motion_events[]` + `settings` | `189`, `215`, query-коды |
| GET | `/v1/motion_events/{event_id}` | access (чтение камеры) | — | `data.motion_event` | `189`, `215` |
| GET | `/v1/motion_events/{event_id}/photo` | access (чтение камеры) | — | **custom**: `image/jpeg` | `189`, `215` (нет события или файла) |
| DELETE | `/v1/motion_events/{event_id}` | access (владелец/admin) | — | `009`, `data.motion_event = {"id": n}`; фото удаляется до DB-записи | `189`, `215`, `336` |
| GET | `/v1/cams/{cam_id}/motion/status` | access (чтение камеры) | — | `data.motion = {"cam_id", "is_active"}` | `189`, `215` |
| POST | `/v1/cams/{cam_id}/motion/start` | access (владелец/admin) | — | `000`, `data.motion = {"cam_id", "started", "is_active"}` | `189`, `215` |
| POST | `/v1/cams/{cam_id}/motion/stop` | access (владелец/admin) | — | `000`, `data.motion = {"cam_id", "stopped", "is_active"}` | `189`, `215` |

- Список событий: по умолчанию **limit 50**, максимум **200**; без `sort_by` — новые первыми (`detected_at` по убыванию; в `settings.order` при этом будет `desc`, `sort_by` — `null`). Сортировка/поиск по: `id, detected_at, object_type, confidence, object_size, license_plate`.
- Общий параметр `MOTION_COOLDOWN_SECONDS` задаёт паузу после сохранения события на каждой камере. Значение по умолчанию — `0`. Событие сохраняется и при выключенном push. Для получения push должны совпасть персональный тип объекта, порог уверенности и размер.
- `start`: у владельца камеры должен быть `motion_detection_allowed = 1` (иначе `189`; проверяется и для admin).
- В кластере `started` и `stopped` подтверждают запись команды в общую БД. Владельцу аренды может потребоваться следующий цикл сверки. Поле `is_active` отражает состояние, которое сообщил владелец при последнем продлении действующей аренды.
- Удаление события идемпотентно относительно отсутствующего фото. Если удаление существующего фото из локального или S3-хранилища завершается ошибкой, API возвращает `336` и сохраняет DB-событие; повторите запрос после устранения ошибки.
- Каталог фото событий задаётся настройкой `MOTION_FILES_DIR` (по умолчанию `motion_files`, относительный путь — от корня проекта). Rate limit: чтение 60 / 60 (`motion_read`), фото 100 / 60 (`motion_photo`), удаление 30 / 30 (`motion_write`), start/stop 10 / 10 (`motion_control`).

---

## 13. Stats

Префикс `/v1/stats`. Только для admin: bearer сессии без роли admin → `186`. Rate limit 20 / 20 (`stats`). Ошибки: `186`, `167`–`177`, `139`, `321`.

| Метод | Путь | Query | Ответ |
|---|---|---|---|
| GET | `/v1/stats` | `period` (часы, 1..168, по умолч. 24; иначе `066`) | `data = {system, streams, cameras, recordings, motion, users, errors, performance}` — все объекты ниже сразу |
| GET | `/v1/stats/system` | — | `data.system = {cpu_percent, memory: {…}, disk: {…}, network: {…}, uptime_seconds}` |
| GET | `/v1/stats/streams` | — | `data.streams = {active_streams: {hls, webrtc, legacy, total}, total_clients}`. `hls` считает текущие HTTP-ответы HLS, `webrtc` — открытые сеансы WebRTC, `legacy` — открытые потоки fMP4 |
| GET | `/v1/stats/cameras` | — | `data.cameras = {total, enabled, disabled, onvif_enabled, ptz_enabled, recording_enabled, ingest}`. `ingest` — `null`, если `INGEST_ENABLED=false` или ingest не запущен; иначе объект `{<cam_id>: {running, state, last_error, restarts, seconds_since_data, uptime_seconds, consumers, has_init, has_gop}}` по камерам в ingest: `running` — воркер жив; `state` — `connecting`/`online`/`offline`; `last_error` — последняя ошибка (URL с логином/паролем маскируется, сам RTSP-URL не отдаётся) или `null`; `restarts` — число перезапусков ffmpeg с запуска сервиса; `seconds_since_data` — секунд с последних данных (`null`, если данных не было); `uptime_seconds` — аптайм текущего процесса ffmpeg (`null`, если не запущен); `consumers` — число подписчиков хаба; `has_init`/`has_gop` — есть ли init-сегмент / буфер GOP. Остальные поля не изменились |
| GET | `/v1/stats/recordings` | — | `data.recordings = {total_recordings, total_size_gb, total_size_bytes}` |
| GET | `/v1/stats/motion` | `period` (1..168, по умолч. 24) | `data.motion = {period_hours, total_events, events_by_object: {…}, avg_confidence, license_plates_detected, top_cameras: [{…}]}` |
| GET | `/v1/stats/users` | — | `data.users = {total_users, active_sessions, active_shares}` |
| GET | `/v1/stats/errors` | — | `data.errors = {errors_by_type: {…}, http_4xx, http_5xx, rtsp_failures, onvif_failures}` |
| GET | `/v1/stats/performance` | — | `data.performance = {endpoints: {…}, snapshots: {…}}` |

---

## 13a. Cluster

Кластерные данные доступны только admin bearer-сессии. Текущие endpoints статуса и назначений доступны только для чтения.

| Метод | Путь | Ответ |
|---|---|---|
| GET | `/v1/cluster` | `data.cluster = {node_id, cluster_enabled, nodes, assignments, unassigned}` |
| GET | `/v1/assignments` | Список назначений с общими list-query параметрами |
| GET | `/v1/assignments/{function}/{resource_id}` | Одно назначение |

При `CLUSTER_ENABLED=false` `/v1/cluster` возвращает `cluster_enabled=false` и пустые `nodes`, `assignments`, `unassigned`. Иначе:

- `nodes[]`: `{node_id, address, heartbeat_age_seconds, alive, capabilities, version}`; `alive` вычисляется по возрасту heartbeat.
- `assignments[]`: `{function, resource_id, owner_node_id, generation, expires_in_seconds, expired}`. Для `ingest` и `motion` `resource_id` — id камеры; для глобальных задач — `0`.
- `unassigned[]`: `{function, resource_id, reason}`. Возможные причины — `unowned`, `no_capable_node` и `capacity_exhausted`, когда все подходящие ноды исчерпали лимит для `ingest` или `motion`.

`/v1/assignments` предоставляет read-only представление с `expires_at` и `updated_at`; менять lease через API нельзя. Секреты и данные доступа к камерам не раскрываются.

Ошибки роли, отсутствующего объекта и rate limit используют коды v1.2; объект назначения не найден — `215`.

## 13b. Избранное и раскладка

Все маршруты требуют bearer-сессию и работают только с настройками текущего аккаунта. Избранное и раскладка не дают дополнительных прав доступа. Временно недоступные устройства не возвращаются; при окончательном удалении устройства его записи очищаются.

| Метод | Путь | Поле запроса | Поле ответа |
|---|---|---|---|
| GET | `/v1/favorites` | — | `data.favorites[]` |
| POST | `/v1/favorites` | `data.favorite = {device_type, device_id}` | `data.favorite`; `039` при добавлении, `000` если уже есть |
| PUT | `/v1/favorites/order` | `data.favorite_order = {ids}` | `data.favorites[]` |
| DELETE | `/v1/favorites/{id}` | — | `data.favorite = {id}` |
| GET | `/v1/tile-layout` | — | `data.tile_layout = {home, cams, switches, connections}` |
| PUT | `/v1/tile-layout/{area}` | `data.tile_layout = {tiles}` | `data.tile_layout = {area, tiles}` |

В избранном `device_type` — `cams` или `switches`; запись содержит `id`, `device_type`, `device_id`, `position`, `added_at` (Unix-секунды). В `ids` и в DELETE указывается ID записи избранного, не устройства. PUT переносит переданные записи в начало, сохраняя относительный порядок остальных.

Ключи `home`: `cams`, `switches`, `connections`. В остальных областях ключи: `cam:<id>`, `switch:<id>`, `connection:<id>` соответственно. PUT сохраняет порядок переданных видимых плиток, оставляет позиции временно недоступных плиток и сбрасывает сохранённый порядок остальных видимых плиток. `tiles: []` сбрасывает всю область. Фронтенд добавляет доступные плитки, для которых порядок не сохранён, в конец. Лимит одного запроса записи порядка — 1000 ключей или ID; на чтение он не распространяется.

## 14. Известные границы реализации cursedapi v1.2

- Описания HTTP-операций генерируются cursedapi из контрактов; существующие обработчики сохраняют логику и права. WebSocket не входит в операции OpenAPI: схема его сообщений добавлена в расширение `x-websocket` документа `/v1/openapi.json` и в раздел WebSocket `/v1/cursedapi.md`.
- Расширенный `filter` доступен в `GET /v1/users/{user_id}/sessions` и `GET /v1/connections`.
- Спецификация описывает `cursed-request-type` и `cursed-response-type`, но текущий OPTIONS middleware их пока не формирует.
- Числовые коды изменились относительно v1.1; используйте актуальный справочник и константы `app/core/codes.py`.
