# Контракт карточки результата агента

## 1. Граница доверия

Модель возвращает только компактные смысловые утверждения. Сервер по ним и доверенным данным SQLite собирает полный внутренний `model_result`, затем независимо создаёт `server_validation`. Предложенный моделью маршрут — рекомендация, а не серверный вердикт. Расхождение с `effective_route` фиксируется отдельной проверкой `ROUTE_COMPARISON` и само по себе не блокирует иначе валидный анализ.

`server_validation` не передаётся модели и не может быть задан её ответом. Модель не возвращает состояние дела, решение менеджера, результат серверной проверки или номер разрешения. Эти данные принадлежат серверу.

## 2. Компактный JSON-контракт LLM

Все поля обязательны, неизвестные свойства отклоняются. Корневой объект не оборачивается в `model_result`; `case_id`, SKU, точные цитаты, применённые правила, проверка истории, недостающие поля, вопросы и полный текст карточки формируются сервером.

Во входном контексте сервер передаёт `mandatory_fact_requirements` для каждой позиции: обязательные ключи из серверного справочника, краткий смысл, тип и допустимые значения, а также требование к источнику. Для кухонной техники отдельно передаётся существующее условие по `turned_on_after_delivery` при причине `MALFUNCTION`. Это справочная часть входа, а не поля ответа модели. Модель сверяет каждый ключ с `current_facts` и сообщениями; факт из сообщения требует подготовленный `citable_excerpt_id`. Отсутствие доказательства запрещает утверждать значение, но само по себе не создаёт универсального блокера: маршрут выбирается по P-1—P-6, правилу категории и значимости факта, включая существующие исключения для подтверждённого отказа.

<!-- LLM_CONTRACT_START -->

```json
{
  "proposed_route": "NEED_MORE_INFORMATION",
  "item_claims": [],
  "fact_claims": [],
  "risk_claims": []
}
```

`proposed_route` — только `RECOMMEND_APPROVE`, `RECOMMEND_DENY`, `NEED_MORE_INFORMATION`, `MANUAL_REVIEW` или `DUPLICATE_OR_PROCESSED`.

`item_claims[]` содержит ровно `line_id`, `candidate_line_ids`, `reason_code`, `reason_detail`, `reason_excerpt_id`, `relevance`. `line_id` — точный ID из заказа или null; кандидаты — только существующие ID заказа, пустые при выбранном `line_id`. `reason_code` — `NOT_SUITABLE`, `DAMAGE`, `MALFUNCTION`, `OTHER` или `UNKNOWN`. Для `UNKNOWN` укажи null в `reason_detail` и `reason_excerpt_id`; иначе `reason_excerpt_id` обязателен и должен быть известным ID. Текстовые поля формулируй кратко.

`fact_claims[]` содержит ровно `item_line_id`, `key`, `value`, `excerpt_id`. Включай только сведения, прямо сообщённые клиентом; не добавляй UNKNOWN для отсутствующих сведений — обязательные пропуски определяет сервер. Для явного противоречия не сливай разные утверждения в одно. Источник подтверждённого факта обязателен.

Допустимые ключи фактов по категории позиции: `condition_description` — любая категория; `APPAREL`: `worn_outside_tryon`, `tags_on_item`, `set_complete`; `PERSONAL_ELECTRONICS`: `package_opened`, `connected_to_personal_device`, `used_as_intended`, `item_damaged`; `HOME_GOODS`: `item_damaged`, `installation_traces`, `set_complete`, `brief_assembly_or_test`; `HIGH_VALUE_ELECTRONICS`: `item_damaged`, `damage_description`, `turned_on_after_delivery`; `KITCHEN_APPLIANCES`: `item_damaged`, `set_complete`, `turned_on_after_delivery`; `WEARABLE_ELECTRONICS`: `set_complete`, `protective_elements_intact`, `connected_to_phone`, `account_created`, `user_data_added`, `wear_traces`. Enum-значения: `YES`, `NO`, `UNKNOWN`. `condition_description` и `damage_description` — текст. `item_line_id` должен быть выбранным `line_id` или null для факта уровня дела/неустановленной позиции.

`risk_claims[]` содержит ровно `type`, `description`, `item_line_id`, `fact_keys`. Допустимые `type`: `CONFLICTING_FACTS`, `DAMAGE`, `HIGH_VALUE`, `POSSIBLE_DUPLICATE`, `OUT_OF_SCOPE_REQUEST`, `INSTRUCTION_INJECTION`, `UNCERTAIN_ITEM`, `OTHER`. `item_line_id` должен ссылаться на позицию из `item_claims` или быть null. Неизвестные типы и ключи отклоняются.

`reason_excerpt_id` и `excerpt_id` должны совпадать с `citable_excerpt_id` из безопасного контекста. Сервер восстанавливает ID исходного сообщения и точную цитату только из собственного каталога; неизвестный ID отклоняется. Цитата не принимается от модели и не исправляется fuzzy matching. После сборки существующий валидатор повторно проверяет сообщение, роль автора, точное вхождение цитаты, позицию и категорию факта.

<!-- LLM_CONTRACT_END -->

## 2.1. Полный внутренний контракт после серверной сборки

Следующая схема описывает сохранённый `model_result`, а не ответ LLM. Сервер собирает его из компактных утверждений и SQLite; в частности, история и применимость правил рассчитываются по доверенным данным. Поле `route` получает значение `proposed_route`, но `effective_route` независимо определяет валидатор.

### Поля внутреннего `model_result`

| Поле | Тип | Допустимые значения и правило |
|---|---|---|
| `case_id` | string | ID дела текущего запроса; сервер сверяет его с привязкой запуска |
| `items` | array | Позиции обращения, собранные из `item_claims` |
| `items[].line_id` | string или null | `line_id` из SQLite; null, если позиция не установлена |
| `items[].candidate_line_ids` | array of string | Кандидаты, заявленные моделью; сервер проверяет каждый ID по заказу |
| `items[].sku` | string или null | SKU по `line_id`, загруженный сервером из SQLite |
| `items[].reason_code` | enum | `NOT_SUITABLE`, `DAMAGE`, `MALFUNCTION`, `OTHER`, `UNKNOWN` |
| `items[].reason_detail` | string или null | Короткое описание конкретного основания в терминах клиента; null, если неизвестно |
| `items[].reason_source` | source object или null | Источник формулировки основания; null только если основание неизвестно |
| `items[].relevance` | string | Почему позиция относится к обращению, без неподтверждённых фактов |
| `facts` | array | Факты с обязательной привязкой к позиции или к делу в целом |
| `facts[].item_line_id` | string или null | `line_id`, к которому относится факт; null для факта уровня дела или неустановленной позиции |
| `facts[].key` | enum | Только ключи из справочника в разделе 3, с учётом категории позиции |
| `facts[].value` | тип из справочника | Для булевых фактов: `YES`, `NO`, `UNKNOWN`; для текстовых: string или null |
| `facts[].source` | source object или null | Источник факта; для факта из письма обязателен объект с точной короткой цитатой |
| `source.kind` | enum | Для фактов и основания модели — только `CUSTOMER_MESSAGE`; сведения заказа и истории проверяет и хранит сервер отдельно, они не должны выдаваться моделью как клиентские факты |
| `source.ref` | string | ID сообщения клиента, переданного в контексте |
| `source.field` | string | Только `body` |
| `source.quote` | string или null | Точная непустая цитата из сообщения; null допустим только у неизвестного факта без источника |
| `route` | enum | `RECOMMEND_APPROVE`, `RECOMMEND_DENY`, `NEED_MORE_INFORMATION`, `MANUAL_REVIEW`, `DUPLICATE_OR_PROCESSED` |
| `applied_rules` | array | Пункты политики, применимость которых формирует сервер по категории, фактам и рискам |
| `applied_rules[].rule_id` | enum | Только `P-1`–`P-6`, `C-1`–`C-6` |
| `applied_rules[].fact_keys` | array of string | Ключи фактов, к которым относится правило; может быть пустым для общего процедурного пункта |
| `applied_rules[].rationale` | string | Краткое объяснение применения правила; не является проверкой |
| `history_analysis.checked` | boolean | Сервер выполнил поиск по сохранённой истории |
| `history_analysis.candidates` | array | Кандидаты, найденные сервером в SQLite |
| `history_analysis.candidates[].record_id` | string | ID записи истории из SQLite |
| `history_analysis.candidates[].item_line_id` | string или null | Позиция исторической записи, если достоверно известна |
| `history_analysis.candidates[].item_match` | enum | `SAME`, `DIFFERENT`, `UNCERTAIN` |
| `history_analysis.candidates[].reason_code` | enum | Код основания записи из переданной истории, нормализованный по разделу 4 |
| `history_analysis.candidates[].basis_match` | enum | `SAME`, `DIFFERENT`, `UNCERTAIN` |
| `history_analysis.candidates[].evidence_fact_keys` | array of string | Связанные факты; сервер оставляет пустым, если связь не вычислена |
| `history_analysis.conclusion` | enum | Серверное описание результата поиска: `NONE_FOUND`, `POSSIBLE_MATCH`, `CONFIRMED_MATCH`, `UNCERTAIN` |
| `missing_information` | array | Отсутствующие обязательные сведения, вычисленные сервером |
| `missing_information[].item_line_id` | string или null | Позиция, для которой требуется уточнение |
| `missing_information[].field` | string | Ключ поля из справочника фактов или идентификатор позиции |
| `missing_information[].why` | string | Какое правило требует поле и почему его нельзя подтвердить из данных |
| `missing_information[].rule_ids` | array of rule enum | Пункты `P-1`–`P-6`, `C-1`–`C-6` |
| `questions_for_customer` | array of string | Шаблонные вопросы по вычисленным сервером недостающим сведениям; пустой для прочих маршрутов |
| `risks` | array | Риски из компактных `risk_claims`; сервер сохраняет исходные claims и проверяет применимость по доверенным данным |
| `risks[].type` | enum | `CONFLICTING_FACTS`, `DAMAGE`, `HIGH_VALUE`, `POSSIBLE_DUPLICATE`, `OUT_OF_SCOPE_REQUEST`, `INSTRUCTION_INJECTION`, `UNCERTAIN_ITEM`, `OTHER` |
| `risks[].description` | string | Конкретное описание, не вывод за пределами контекста |
| `risks[].item_line_id` | string или null | Позиция риска, если установлена |
| `risks[].fact_keys` | array of string | Подтверждающие ключи фактов |
| `route_rationale` | string | Серверный текст о том, что допустимость маршрута проверяется независимо |
| `customer_draft` | string | Серверный шаблонный черновик/вопрос; не внешнее сообщение |
| `manager_note` | string | Серверная внутренняя шаблонная заметка менеджеру |

`item_line_id` у item-specific фактов обязателен и должен совпадать с одной из позиций в `items`. `null` допускается только для факта уровня дела, неустановленной позиции или запроса уточнения позиции. Один факт нельзя привязать к произвольной позиции заказа.

Серверная проверка `REASON_CLASSIFICATION` может дать предупреждение вместо ручного рассмотрения только при независимо подтверждённом основании отказа, не зависящем от причины, и отсутствии зависимости проверки повторности от неё. Точность цитаты и источника остаётся обязательной; зависимость правила, повторности или разрешения противоречия от причины сохраняет блокирующую проверку/ручной маршрут. Проверка `RISK_APPLICABILITY` сверяет `HIGH_VALUE` с доверенной категорией, ценой и фактом повреждения. Явно неприменимый риск остаётся в `risks` и аудите с предупреждением; `P-6`, заявленный только на основании такого риска, также помечается предупреждением как неприменимый. Подтверждённый или неразрешимый риск сохраняет ручное рассмотрение. Остальные типы рисков по умолчанию требуют ручной оценки.

## 3. Справочник нормализованных фактов

### Нормализованный код основания

У каждой позиции поле `reason_code` обязательно:

| Код | Значение |
|---|---|
| `NOT_SUITABLE` | Клиенту не подошёл товар/размер/характеристика |
| `DAMAGE` | Заявлено повреждение товара |
| `MALFUNCTION` | Заявлена неисправность/неработоспособность |
| `OTHER` | Основание установлено, но не относится к перечисленным кодам |
| `UNKNOWN` | Основание нельзя установить из имеющихся сведений |

`reason_detail` хранит конкретное отличие основания; один общий код не доказывает совпадение для повтора. Сервер формирует `reason_key` из подтверждённого кода и конкретной формулировки, нормализованной по Unicode, регистру, пробелам и пунктуации; модель не создаёт этот ключ. Исторический код преобразуется только по проверенному серверному соответствию; если код/формулировка старой записи или новой позиции нельзя нормализовать достоверно, совпадение считается неопределённым и требуется ручное рассмотрение. Семантическое сходство текста не считается точным совпадением. Эти коды описывают данные и сами по себе не задают бизнес-правило возврата.

### Общие ключи

| Ключ | Тип | Допустимые значения | Применение |
|---|---|---|---|
| `condition_description` | string или null | Краткое описание только из письма; null, если состояние не описано | `APPAREL`, `PERSONAL_ELECTRONICS`, `HOME_GOODS`, `HIGH_VALUE_ELECTRONICS`, `KITCHEN_APPLIANCES`, `WEARABLE_ELECTRONICS` |

### Ключи по категориям

Для булевых ключей единственные значения — `YES`, `NO`, `UNKNOWN`. `UNKNOWN` обязателен, если факт не подтверждён; он не трактуется сервером как `NO`.

| Категория | Ключ | Тип / допустимые значения |
|---|---|---|
| `APPAREL` | `worn_outside_tryon` | enum `YES` / `NO` / `UNKNOWN` |
| `APPAREL` | `tags_on_item` | enum `YES` / `NO` / `UNKNOWN` |
| `APPAREL` | `set_complete` | enum `YES` / `NO` / `UNKNOWN` |
| `PERSONAL_ELECTRONICS` | `package_opened` | enum `YES` / `NO` / `UNKNOWN` |
| `PERSONAL_ELECTRONICS` | `connected_to_personal_device` | enum `YES` / `NO` / `UNKNOWN` |
| `PERSONAL_ELECTRONICS` | `used_as_intended` | enum `YES` / `NO` / `UNKNOWN` |
| `PERSONAL_ELECTRONICS` | `item_damaged` | enum `YES` / `NO` / `UNKNOWN` |
| `HOME_GOODS` | `item_damaged` | enum `YES` / `NO` / `UNKNOWN` |
| `HOME_GOODS` | `installation_traces` | enum `YES` / `NO` / `UNKNOWN` |
| `HOME_GOODS` | `set_complete` | enum `YES` / `NO` / `UNKNOWN` |
| `HOME_GOODS` | `brief_assembly_or_test` | enum `YES` / `NO` / `UNKNOWN` |
| `HIGH_VALUE_ELECTRONICS` | `item_damaged` | enum `YES` / `NO` / `UNKNOWN` |
| `HIGH_VALUE_ELECTRONICS` | `damage_description` | string или null; только описание клиента |
| `HIGH_VALUE_ELECTRONICS` | `turned_on_after_delivery` | enum `YES` / `NO` / `UNKNOWN` |
| `KITCHEN_APPLIANCES` | `item_damaged` | enum `YES` / `NO` / `UNKNOWN` |
| `KITCHEN_APPLIANCES` | `set_complete` | enum `YES` / `NO` / `UNKNOWN` |
| `KITCHEN_APPLIANCES` | `turned_on_after_delivery` | enum `YES` / `NO` / `UNKNOWN` |
| `WEARABLE_ELECTRONICS` | `set_complete` | enum `YES` / `NO` / `UNKNOWN` |
| `WEARABLE_ELECTRONICS` | `protective_elements_intact` | enum `YES` / `NO` / `UNKNOWN` |
| `WEARABLE_ELECTRONICS` | `connected_to_phone` | enum `YES` / `NO` / `UNKNOWN` |
| `WEARABLE_ELECTRONICS` | `account_created` | enum `YES` / `NO` / `UNKNOWN` |
| `WEARABLE_ELECTRONICS` | `user_data_added` | enum `YES` / `NO` / `UNKNOWN` |
| `WEARABLE_ELECTRONICS` | `wear_traces` | enum `YES` / `NO` / `UNKNOWN` |

Категория, цена за единицу, заказ, дата доставки, дата обращения, `line_id` из источника, роль пользователя и состояние дела — серверные данные, а не ключи модели. Сервер не принимает их значение из `facts`.

## 4. Источники и проверка основания

Для каждого факта из клиентского текста `source.quote` должен дословно встречаться в переданном сообщении. Это проверяет точность цитирования, но не семантическую правильность метки. Сервер проверяет простые противоречия и факты из структурированных данных; менеджер видит цитату и может исправить ключ, значение или привязку к позиции. Изменение сохраняется как новая редакция факта с автором/временем и увеличивает версию контекста.

`facts[].source` и `items[].reason_source` ссылаются только на сообщение клиента. Заказ, позиции и историю сервер сопоставляет самостоятельно; модель не может превращать их значения в факты клиентского сообщения.

Исторический дубль подтверждается при совпадении заказа, товара и основания с завершённым делом или выданным разрешением. Отсутствующий в старой записи `line_id` не является самостоятельным блокером: сервер использует описание товара и позиции заказа, если сопоставление однозначно. Неоднозначное сопоставление товара или основания требует `MANUAL_REVIEW_REQUIRED`. Исходная запись не исправляется, а отсутствующий `line_id` не синтезируется.

Если достаточное основание для отказа уже достоверно установлено, неизвестные дополнительные факты, которые не способны изменить отказ, не требуют запроса и не блокируют `RECOMMEND_DENY`. В частности, для `WEARABLE_ELECTRONICS` при `NOT_SUITABLE` подтверждённое подключение к телефону, создание учётной записи или синхронизация данных может обосновать отказ по C-6, даже если отдельно не установлены защитные элементы. Дубль, обязательное ручное рассмотрение и существенные противоречия имеют приоритет над отказом.

## 5. Серверная проверка — отдельный объект

Сервер добавляет к сохранённому запуску `server_validation`. Этот объект не является частью ответа AI API:

```json
{
  "server_validation": {
    "validation_id": "VAL-DEMO-01",
    "status": "NEED_INFORMATION",
    "analyzed_context_version": 4,
    "current_context_version": 4,
    "policy_version": "2.4",
    "effective_route": "NEED_MORE_INFORMATION",
    "checked_at": "2026-09-10T12:00:00+03:00",
    "checks": [
      {
        "check": "STRUCTURE_AND_SOURCES",
        "result": "PASS",
        "message": "Схема и ссылки на сообщения/позиции проверены."
      },
      {
        "check": "MANDATORY_FACTS",
        "result": "INCOMPLETE",
        "message": "Не указано состояние комплекта."
      },
      {
        "check": "ROUTE_PRIORITY",
        "result": "INCOMPLETE",
        "message": "По порядку проверок требуется запросить недостающие сведения."
      },
      {
        "check": "ROUTE_COMPARISON",
        "result": "PASS",
        "message": "Рекомендация модели совпадает с серверной рекомендацией NEED_MORE_INFORMATION."
      }
    ],
    "blocking_reasons": [
      "Не подтверждён комплект; запросить только это сведение."
    ]
  }
}
```

Допустимые `server_validation.status`:

- `PASS` — все обязательные проверки завершены; маршрут проверен, но это не решение менеджера.
- `REJECTED` — JSON, источник, ссылка, тип поля или другое обязательное содержимое недействительны. Само расхождение маршрутов не является причиной `REJECTED`.
- `NEED_INFORMATION` — обязательные сведения отсутствуют; эффективный маршрут `NEED_MORE_INFORMATION`.
- `MANUAL_REVIEW_REQUIRED` — требуется ручная оценка или маршрут нельзя определить надёжно.
- `STALE_CONTEXT` — версия анализа отличается от текущей; подтвердить результат нельзя.

Для `checks[].result` используются `PASS`, `FAIL`, `INCOMPLETE`, `MANUAL_REVIEW`, `STALE`, `DISAGREEMENT` и `NOT_RUN`. `ROUTE_COMPARISON=DISAGREEMENT` — предупреждение, не блокирующее результат; `NOT_RUN` означает, что сравнение невозможно из-за более ранней ошибки. `PASS` запрещён, если существует хотя бы одна незавершённая обязательная проверка. В случае выше общий статус — `NEED_INFORMATION`, а не `PASS`.

`analyzed_context_version` и `current_context_version` ставит только сервер. Перед подтверждением сервер сравнивает их снова. Объект не содержит решения менеджера, итогового состояния дела или номера разрешения.

## 6. Пример серверной сборки и серверной проверки

Условный пример, не взятый из стартовых обращений. Модель передаёт `proposed_route`, компактные утверждения по позиции/фактам и ссылки на фрагменты. Ниже показан уже собранный сервером полный `model_result`; не хватает сведений по комплекту товара для дома:

```json
{
  "model_result": {
    "case_id": "CASE-DEMO-01",
    "items": [
      {
        "line_id": "1",
        "candidate_line_ids": [],
        "sku": "LAMP-DEMO",
        "reason_code": "NOT_SUITABLE",
        "reason_detail": "Лампа слишком большая для комнаты",
        "reason_source": {
          "kind": "CUSTOMER_MESSAGE",
          "ref": "MSG-DEMO-01",
          "field": "body",
          "quote": "Лампа оказалась слишком большой для комнаты."
        },
        "relevance": "Клиент прямо просит вернуть эту лампу."
      }
    ],
    "facts": [
      {
        "item_line_id": "1",
        "key": "item_damaged",
        "value": "NO",
        "source": {
          "kind": "CUSTOMER_MESSAGE",
          "ref": "MSG-DEMO-01",
          "field": "body",
          "quote": "Царапин и сколов не заметила."
        }
      },
      {
        "item_line_id": "1",
        "key": "set_complete",
        "value": "UNKNOWN",
        "source": null
      },
      {
        "item_line_id": "1",
        "key": "installation_traces",
        "value": "UNKNOWN",
        "source": null
      }
    ],
    "route": "NEED_MORE_INFORMATION",
    "applied_rules": [
      {
        "rule_id": "P-2",
        "fact_keys": ["item_damaged", "set_complete", "installation_traces"],
        "rationale": "Для рекомендации нужны сведения о состоянии и комплекте."
      },
      {
        "rule_id": "C-3",
        "fact_keys": ["item_damaged", "set_complete", "installation_traces"],
        "rationale": "Для товара для дома требуются подтверждённый комплект и отсутствие следов установки/повреждений."
      }
    ],
    "history_analysis": {
      "checked": true,
      "candidates": [],
      "conclusion": "NONE_FOUND"
    },
    "missing_information": [
      {
        "item_line_id": "1",
        "field": "set_complete",
        "why": "В письме не сказано, сохранены ли все части комплекта.",
        "rule_ids": ["P-2", "C-3"]
      },
      {
        "item_line_id": "1",
        "field": "installation_traces",
        "why": "Не описано наличие следов установки.",
        "rule_ids": ["P-2", "C-3"]
      }
    ],
    "questions_for_customer": [
      "Сохранены ли все части комплекта?",
      "Есть ли следы установки на товаре или комплекте?"
    ],
    "risks": [],
    "route_rationale": "Для товара для дома не хватает обязательных сведений; оснований для отказа по неполноте информации нет.",
    "customer_draft": "Уточните, пожалуйста, сохранены ли все части комплекта и есть ли следы установки на товаре или комплекте?",
    "manager_note": "Опубликовать только два вопроса в диалоге; после ответа повторить анализ."
  },
  "server_validation": {
    "validation_id": "VAL-DEMO-01",
    "status": "NEED_INFORMATION",
    "analyzed_context_version": 4,
    "current_context_version": 4,
    "policy_version": "2.4",
    "effective_route": "NEED_MORE_INFORMATION",
    "checked_at": "2026-09-10T12:00:00+03:00",
    "checks": [
      {
        "check": "STRUCTURE_AND_SOURCES",
        "result": "PASS",
        "message": "Схема и цитаты соответствуют входному контексту."
      },
      {
        "check": "MANDATORY_FACTS",
        "result": "INCOMPLETE",
        "message": "Комплект и следы установки не подтверждены."
      },
      {
        "check": "ROUTE_PRIORITY",
        "result": "INCOMPLETE",
        "message": "Запрос информации имеет приоритет перед отказом или одобрением."
      }
    ],
    "blocking_reasons": [
      "Отсутствуют обязательные сведения по P-2 и C-3."
    ]
  }
}
```

В полном объекте JSON могут находиться одновременно строки `PASS` в завершённых проверках и `INCOMPLETE` в отдельных проверках, но итоговый `status` не может быть `PASS`, если обязательные проверки не завершены.

## 7. Упорядоченная проверка пяти маршрутов

Сервер проверяет предложенный маршрут и определяет `effective_route` в таком порядке:

1. Достоверно подтверждённый дубль по заказу, позиции и основанию → `DUPLICATE_OR_PROCESSED`.
2. Основание обязательного ручного рассмотрения → `MANUAL_REVIEW`.
3. Отсутствуют обязательные сведения → `NEED_MORE_INFORMATION`.
4. Установлено истечение стандартного срока или несоответствие обязательному условию → `RECOMMEND_DENY`.
5. Все условия применимых правил выполнены, дубля и иных ограничений нет → `RECOMMEND_APPROVE`.

Если результат нельзя надёжно определить, сервер использует `MANUAL_REVIEW`; одобрение по умолчанию запрещено. Несоответствие `proposed_route` и `effective_route` создаёт предупреждение `ROUTE_COMPARISON=DISAGREEMENT` с серверными основаниями, но не блокирует иначе валидный анализ. Для допустимых действий менеджера авторитетен `effective_route`; он повторно вычисляется при решении. Существующий `rule_id`, наличие цитаты или текст `route_rationale` не заменяют проверки.

P-1 применяется к категориям C-1, C-2, C-3, C-5 и C-6: 14 календарных дней включительно после доставки, день доставки не считается, расчёт выполняется на дату открытия дела. Для `HIGH_VALUE_ELECTRONICS` от 30 000 ₽ за единицу или при заявлении о повреждении действует обязательный ручной маршрут. Если цена ниже 30 000 ₽ и повреждение не заявлено, P-1 всё равно проверяется, но несовпадение категории и цены требует ручного рассмотрения и не является основанием отказа. Проверка дубля и ручного основания имеет приоритет над сроком; просрочка не отменяет ручное рассмотрение.

## 8. Запреты в контракте

В `model_result` не допускаются поля `status`, `decision`, `manager_decision`, `authorization_reference`, `authorization_id`, `server_validation` или команды изменения состояния. Их наличие отклоняет весь ответ. Только серверная часть добавляет проверку и хранит менеджерское решение/разрешение отдельно.
