# MCP Telegram Publisher

MCP-сервер для публикации контента в Telegram-каналы прямо из Claude. Поддерживает текст, медиа всех типов, альбомы, инлайн-кнопки и динамическое управление каналами.

## Возможности

- **Текст** — полное HTML-форматирование: жирный, курсив, подчёркнутый, зачёркнутый, код, блок кода, ссылки, спойлер
- **Медиа** — фото, видео, документы, аудио, анимации (GIF), голосовые сообщения
- **Альбомы** — группировка до 10 медиафайлов в одно сообщение
- **Инлайн-кнопки** — произвольные ряды кнопок с URL
- **Спойлер** — скрытие медиа под спойлером
- **Управление каналами** — добавление/удаление каналов без перезапуска сервера
- **Персистентность** — каналы сохраняются в `channels.json` и переживают перезапуски

## Архитектура

```
Claude Desktop (любое кол-во окон)
       ↓ stdio
   mcp-remote (npx, лёгкий прокси)
       ↓ SSE HTTP
  Docker-контейнер :8000 (один, постоянный)
       ↓
  Telegram Bot API
```

Сервер работает на **SSE-транспорте** (FastMCP). Один Docker-контейнер обслуживает любое количество клиентских подключений.

## Быстрый старт

### 1. Создать бота

1. Открыть [@BotFather](https://t.me/BotFather) → `/newbot`
2. Скопировать токен

### 2. Настроить окружение

```bash
cp .env.example .env
```

Заполнить `.env`:

```env
BOT_TOKEN=1234567890:AABBCCDDEEFFaabbccddeeff
```

Каналы добавляются динамически через MCP-команду `add_channel` — прописывать их в `.env` не нужно.

### 3. Добавить бота в каналы

В каждом канале: **Управление каналом → Администраторы → Добавить администратора** → найти бота → выдать право **Публикация сообщений**.

### 4. Запустить контейнер

```bash
# Создать файл для хранения каналов
echo "{}" > channels.json

# Собрать образ
docker build -t mcp-telegram-bot .

# Запустить
docker run -d \
  --name mcp-telegram-bot \
  --env-file .env \
  -v "$(pwd)/channels.json:/app/channels.json" \
  -p 8000:8000 \
  --restart unless-stopped \
  mcp-telegram-bot
```

### 5. Подключить Claude Desktop

Добавить в `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) или `%APPDATA%\Claude\claude_desktop_config.json` (Windows):

```json
{
  "mcpServers": {
    "telegram-publisher": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://localhost:8000/sse"]
    }
  }
}
```

Перезапустить Claude Desktop.

## MCP-инструменты

### `list_channels`
Возвращает список настроенных каналов и их chat_id.

---

### `add_channel`
Добавляет канал без перезапуска сервера. Сохраняется в `channels.json`.

| Параметр | Тип | Обязательный | Описание |
|----------|-----|:---:|---------|
| `chat_id` | string | ✅ | ID канала вида `-100XXXXXXXXXX` |
| `alias` | string | | Короткое имя (напр. `news`). Если не указан — берётся из названия канала |

Узнать chat_id: переслать любое сообщение из канала боту [@userinfobot](https://t.me/userinfobot).

---

### `remove_channel`
Удаляет динамически добавленный канал.

| Параметр | Тип | Обязательный | Описание |
|----------|-----|:---:|---------|
| `alias` | string | ✅ | Алиас канала |

---

### `post_content`
Публикует контент в канал.

| Параметр | Тип | Обязательный | Описание |
|----------|-----|:---:|---------|
| `alias` | string | ✅ | Алиас канала |
| `text` | string | | Текст поста (HTML или Markdown) |
| `media_path` | string | | Путь к файлу или URL |
| `media_type` | string | | `photo` / `video` / `document` / `audio` / `animation` / `voice` |
| `format` | string | | `html` (по умолчанию) или `markdown` |
| `disable_preview` | bool | | Отключить превью ссылок |
| `spoiler` | bool | | Скрыть медиа под спойлером (photo, video) |
| `buttons` | array | | Инлайн-кнопки (см. ниже) |

**HTML-теги:**
```html
<b>жирный</b>
<i>курсив</i>
<u>подчёркнутый</u>
<s>зачёркнутый</s>
<code>инлайн-код</code>
<pre language="python">блок кода</pre>
<a href="https://...">ссылка</a>
<tg-spoiler>скрытый текст</tg-spoiler>
```

**Инлайн-кнопки:**
```json
[
  {"text": "Открыть сайт", "url": "https://example.com", "row": 0},
  {"text": "Канал", "url": "https://t.me/channel", "row": 0},
  {"text": "Кнопка снизу", "url": "https://example.com"}
]
```
Кнопки с одинаковым `row` располагаются в одну строку.

---

### `send_album`
Отправляет группу медиафайлов одним сообщением (до 10 файлов).

| Параметр | Тип | Обязательный | Описание |
|----------|-----|:---:|---------|
| `alias` | string | ✅ | Алиас канала |
| `media_items` | array | ✅ | Список медиафайлов |
| `caption` | string | | Подпись к первому файлу |
| `format` | string | | `html` или `markdown` |

**Структура `media_items`:**
```json
[
  {"path": "https://example.com/photo.jpg", "type": "photo"},
  {"path": "/local/path/video.mp4", "type": "video", "caption": "Подпись"},
  {"path": "https://example.com/doc.pdf", "type": "document"}
]
```

Поддерживаемые типы в альбоме: `photo`, `video`, `document`, `audio`.

---

### `get_last_post_link`
Возвращает ссылку на последнее опубликованное сообщение в канале (в рамках текущей сессии).

| Параметр | Тип | Обязательный | Описание |
|----------|-----|:---:|---------|
| `alias` | string | ✅ | Алиас канала |

---

### `delete_post`
Удаляет сообщение из канала.

| Параметр | Тип | Обязательный | Описание |
|----------|-----|:---:|---------|
| `alias` | string | ✅ | Алиас канала |
| `message_id` | int | ✅ | ID сообщения |

---

### `get_bot_info`
Проверяет токен и возвращает информацию о боте (username, имя, ID).

## Структура проекта

```
.
├── server.py              # MCP-сервер (FastMCP + aiogram)
├── channels.json          # Динамически добавленные каналы (монтируется в контейнер)
├── .env                   # Секреты (BOT_TOKEN)
├── .env.example           # Шаблон
├── requirements.txt       # Python-зависимости
└── Dockerfile             # Docker-образ (python:3.11-slim)
```

## Зависимости

| Пакет | Назначение |
|-------|-----------|
| `fastmcp` | MCP-сервер (SSE транспорт) |
| `aiogram` | Telegram Bot API |
| `aiohttp` | Скачивание медиа по URL |
| `aiofiles` | Асинхронная работа с файлами |
| `python-dotenv` | Загрузка `.env` |
| `certifi` | SSL-сертификаты (фикс для macOS/Docker) |

## Переменные окружения

| Переменная | Обязательная | Описание |
|-----------|:---:|---------|
| `BOT_TOKEN` | ✅ | Токен бота от @BotFather |
| `CHANNEL_*` | | Каналы через env (напр. `CHANNEL_MAIN=-100123`). Альтернатива `add_channel` |
