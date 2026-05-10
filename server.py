"""
MCP Telegram Publishing Server
Управление многоканальной публикацией в Telegram с workflow Test→Main.
Поддержка: текст, фото, видео, документы, аудио, анимации, альбомы, кнопки.
"""

import asyncio
import json
import os
import ssl
from pathlib import Path

import aiohttp
import certifi
from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramUnauthorizedError,
    TelegramNotFound,
)
from aiogram.types import (
    FSInputFile,
    URLInputFile,
    BufferedInputFile,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    InputMediaPhoto,
    InputMediaVideo,
    InputMediaDocument,
    InputMediaAudio,
)
from dotenv import load_dotenv
from fastmcp import FastMCP

# Фикс SSL для macOS/venv: Python в venv не видит системные сертификаты.
# SSL-контекст с certifi — фикс для macOS/venv (aiohttp требует явной передачи).
_SSL_CTX = ssl.create_default_context(cafile=certifi.where())

load_dotenv()

# ---------------------------------------------------------------------------
# Конфигурация каналов
# ---------------------------------------------------------------------------

_CHANNELS_FILE = Path(__file__).parent / "channels.json"


def _load_channels() -> dict[str, str]:
    """
    Загружает каналы из двух источников (merge):
    1. Переменные окружения CHANNEL_* (базовые)
    2. channels.json (динамически добавленные — имеют приоритет)
    """
    channels: dict[str, str] = {}
    for key, val in os.environ.items():
        if key.startswith("CHANNEL_") and val.strip():
            alias = key[len("CHANNEL_"):].lower()
            channels[alias] = val.strip()
    if _CHANNELS_FILE.exists():
        try:
            data = json.loads(_CHANNELS_FILE.read_text(encoding="utf-8"))
            channels.update({k.lower(): str(v) for k, v in data.items()})
        except Exception:
            pass
    return channels


def _save_channels_file(channels: dict[str, str]) -> None:
    """Сохраняет только динамические каналы (не из env) в channels.json."""
    env_channels = {
        key[len("CHANNEL_"):].lower()
        for key in os.environ
        if key.startswith("CHANNEL_")
    }
    dynamic = {k: v for k, v in channels.items() if k not in env_channels}
    _CHANNELS_FILE.write_text(
        json.dumps(dynamic, ensure_ascii=False, indent=2), encoding="utf-8"
    )


CHANNELS: dict[str, str] = _load_channels()
BOT_TOKEN: str = os.environ.get("BOT_TOKEN", "")
_last_message_ids: dict[str, int] = {}

# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def _get_bot() -> Bot:
    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN не задан в .env файле")
    return Bot(token=BOT_TOKEN)


def _resolve_channel(alias: str) -> str:
    chat_id = CHANNELS.get(alias.lower())
    if not chat_id:
        available = ", ".join(CHANNELS.keys()) or "нет настроенных каналов"
        raise KeyError(f"Алиас '{alias}' не найден. Доступные: {available}")
    return chat_id


def _is_url(path: str) -> bool:
    return path.startswith("http://") or path.startswith("https://")


def _resolve_parse_mode(fmt: str) -> ParseMode:
    return ParseMode.MARKDOWN_V2 if fmt.lower() in ("md", "markdown", "markdownv2") else ParseMode.HTML


async def _build_input_file(path: str, media_type: str):
    """
    Возвращает InputFile для отправки в Telegram.

    Стратегия:
    - photo + URL → передаём строку: Telegram скачает сам (быстро, без трафика).
    - остальные типы + URL → качаем сами через aiohttp и шлём как BufferedInputFile.
      Причина: Telegram не может достучаться до многих хостов (блокировки, редиректы).
    - Локальный файл → FSInputFile.
    """
    if _is_url(path):
        if media_type == "photo":
            return path  # Telegram справляется с фото по URL
        # Для всех остальных — качаем сами с certifi SSL
        headers = {"User-Agent": "Mozilla/5.0 (compatible; TelegramBot/1.0)"}
        connector = aiohttp.TCPConnector(ssl=_SSL_CTX)
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.get(path, headers=headers, allow_redirects=True) as resp:
                resp.raise_for_status()
                data = await resp.read()
                filename = path.split("/")[-1].split("?")[0] or f"file.bin"
                return BufferedInputFile(data, filename=filename)
    local = Path(path)
    if not local.exists():
        raise FileNotFoundError(f"Файл не найден: {path}")
    return FSInputFile(str(local))


def _build_keyboard(buttons: list[dict] | None) -> InlineKeyboardMarkup | None:
    """
    Строит инлайн-клавиатуру из списка кнопок.
    Каждая кнопка: {"text": "...", "url": "..."} или {"text": "...", "url": "...", "row": N}
    Кнопки с одинаковым row оказываются в одной строке.
    """
    if not buttons:
        return None
    rows: dict[int, list] = {}
    for i, btn in enumerate(buttons):
        row = btn.get("row", i)
        rows.setdefault(row, []).append(
            InlineKeyboardButton(text=btn["text"], url=btn["url"])
        )
    keyboard = [rows[r] for r in sorted(rows)]
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def _wrap_error(exc: Exception) -> str:
    if isinstance(exc, TelegramUnauthorizedError):
        return "Ошибка: неверный BOT_TOKEN или бот деактивирован."
    if isinstance(exc, TelegramForbiddenError):
        return "Ошибка: бот не является администратором канала или заблокирован."
    if isinstance(exc, TelegramNotFound):
        return "Ошибка: канал не найден. Проверьте chat_id."
    if isinstance(exc, TelegramBadRequest):
        return f"Ошибка Telegram API: {exc.message}"
    return f"Неизвестная ошибка: {exc}"


def _make_result(alias: str, chat_id: str, msg) -> dict:
    """Формирует стандартный ответ после публикации."""
    _last_message_ids[alias.lower()] = msg.message_id
    link = None
    if msg.chat.username:
        link = f"https://t.me/{msg.chat.username}/{msg.message_id}"
    return {
        "status": "ok",
        "alias": alias,
        "message_id": msg.message_id,
        "chat_id": str(chat_id),
        "link": link,
        "hint": (
            f"Опубликовано в '{alias}'. "
            + (f"Ссылка: {link}" if link else "Канал приватный — ссылка недоступна.")
        ),
    }


# ---------------------------------------------------------------------------
# MCP сервер
# ---------------------------------------------------------------------------

mcp = FastMCP(
    name="telegram-publisher",
    instructions=(
        "Сервер публикации в Telegram. "
        "Workflow: сначала публикуй в 'test', проверяй ссылку, затем — в 'main'. "
        "HTML по умолчанию: <b>жирный</b>, <i>курсив</i>, <u>подчёркнутый</u>, "
        "<s>зачёркнутый</s>, <code>код</code>, <pre>блок кода</pre>, "
        "<a href='URL'>ссылка</a>, <tg-spoiler>спойлер</tg-spoiler>. "
        "Типы медиа: photo, video, document, audio, animation, voice."
    ),
)


@mcp.tool()
async def list_channels() -> dict:
    """Возвращает список доступных алиасов каналов с их chat_id."""
    if not CHANNELS:
        return {"status": "error", "message": "Каналы не настроены."}
    return {
        "status": "ok",
        "channels": {alias: cid for alias, cid in CHANNELS.items()},
        "required_present": {
            "test": "test" in CHANNELS,
            "main": "main" in CHANNELS,
        },
    }


@mcp.tool()
async def post_content(
    alias: str,
    text: str = "",
    media_path: str = "",
    media_type: str = "photo",
    format: str = "html",
    disable_preview: bool = False,
    spoiler: bool = False,
    buttons: list[dict] | None = None,
) -> dict:
    """
    Публикует любой контент в Telegram-канал.

    Args:
        alias: Алиас канала ('test', 'main' или любой из list_channels).

        text: Текст сообщения.
            HTML-теги (format='html', по умолчанию):
              <b>жирный</b>  <i>курсив</i>  <u>подчёркнутый</u>
              <s>зачёркнутый</s>  <code>код</code>
              <pre language="python">блок кода</pre>
              <a href="https://...">ссылка</a>
              <tg-spoiler>спойлер</tg-spoiler>
            Для Markdown передай format='markdown'.

        media_path: Локальный путь к файлу ИЛИ URL. Примеры:
            '/Users/mac/photo.jpg'
            'https://example.com/image.png'

        media_type: Тип медиа:
            'photo'     — изображение (jpg, png, webp)
            'video'     — видео (mp4)
            'document'  — любой файл как документ (pdf, zip, docx...)
            'audio'     — аудио (mp3, m4a) с тегами исполнитель/название
            'animation' — GIF или MP4-анимация без звука
            'voice'     — голосовое сообщение (ogg)

        format: Формат разметки текста: 'html' (по умолчанию) или 'markdown'.

        disable_preview: Отключить предпросмотр ссылок (только для текстовых постов).

        spoiler: Скрыть медиа под спойлером (только для photo и video).

        buttons: Инлайн-кнопки под постом. Список объектов:
            [
              {"text": "Открыть сайт", "url": "https://example.com"},
              {"text": "Читать далее", "url": "https://t.me/channel/123"}
            ]
            Кнопки в одну строку: добавь одинаковый "row": 0.

    Returns:
        status, message_id, link, hint.
    """
    if not text and not media_path:
        return {"status": "error", "message": "Нужно указать text или media_path"}

    try:
        chat_id = _resolve_channel(alias)
    except KeyError as exc:
        return {"status": "error", "message": str(exc)}

    parse_mode = _resolve_parse_mode(format)
    keyboard = _build_keyboard(buttons)

    bot = _get_bot()
    try:
        async with bot:
            msg = None
            kw = dict(
                chat_id=chat_id,
                caption=text or None,
                parse_mode=parse_mode,
                reply_markup=keyboard,
            )

            if media_path:
                file = await _build_input_file(media_path, media_type)
                if media_type == "photo":
                    msg = await bot.send_photo(photo=file, has_spoiler=spoiler, **kw)
                elif media_type == "video":
                    msg = await bot.send_video(video=file, has_spoiler=spoiler, **kw)
                elif media_type == "document":
                    msg = await bot.send_document(document=file, **kw)
                elif media_type == "audio":
                    msg = await bot.send_audio(audio=file, **kw)
                elif media_type == "animation":
                    msg = await bot.send_animation(animation=file, has_spoiler=spoiler, **kw)
                elif media_type == "voice":
                    msg = await bot.send_voice(voice=file, **kw)
                else:
                    return {"status": "error", "message": f"Неизвестный media_type: '{media_type}'. Доступные: photo, video, document, audio, animation, voice"}
            else:
                msg = await bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    parse_mode=parse_mode,
                    disable_web_page_preview=disable_preview,
                    reply_markup=keyboard,
                )

            return _make_result(alias, chat_id, msg)

    except (FileNotFoundError, ValueError, KeyError) as exc:
        return {"status": "error", "message": str(exc)}
    except Exception as exc:
        return {"status": "error", "message": _wrap_error(exc)}


@mcp.tool()
async def send_album(
    alias: str,
    media_items: list[dict],
    caption: str = "",
    format: str = "html",
) -> dict:
    """
    Отправляет альбом (группу медиафайлов) одним сообщением.

    Args:
        alias: Алиас канала.

        media_items: Список медиафайлов. Каждый элемент:
            {
              "path": "/path/to/file.jpg" или "https://...",
              "type": "photo" | "video" | "document" | "audio",
              "caption": "Подпись к этому файлу (опционально)"
            }
            Подпись caption основного вызова применяется к первому файлу.
            Максимум 10 файлов в альбоме.

        caption: Общая подпись (применяется к первому файлу альбома).
        format: 'html' или 'markdown'.

    Returns:
        status, message_ids, количество файлов.
    """
    if not media_items:
        return {"status": "error", "message": "media_items не может быть пустым"}
    if len(media_items) > 10:
        return {"status": "error", "message": "Максимум 10 файлов в альбоме"}

    try:
        chat_id = _resolve_channel(alias)
    except KeyError as exc:
        return {"status": "error", "message": str(exc)}

    parse_mode = _resolve_parse_mode(format)

    bot = _get_bot()
    try:
        async with bot:
            media_group = []
            for i, item in enumerate(media_items):
                path = item.get("path", "")
                mtype = item.get("type", "photo")
                item_caption = item.get("caption") or (caption if i == 0 else None)

                file = await _build_input_file(path, mtype)
                cap_kw = dict(caption=item_caption, parse_mode=parse_mode if item_caption else None)

                if mtype == "photo":
                    media_group.append(InputMediaPhoto(media=file, **cap_kw))
                elif mtype == "video":
                    media_group.append(InputMediaVideo(media=file, **cap_kw))
                elif mtype == "document":
                    media_group.append(InputMediaDocument(media=file, **cap_kw))
                elif mtype == "audio":
                    media_group.append(InputMediaAudio(media=file, **cap_kw))
                else:
                    return {"status": "error", "message": f"Тип '{mtype}' не поддерживается в альбоме. Используй: photo, video, document, audio"}

            messages = await bot.send_media_group(chat_id=chat_id, media=media_group)
            first = messages[0]
            _last_message_ids[alias.lower()] = first.message_id

            link = None
            if first.chat.username:
                link = f"https://t.me/{first.chat.username}/{first.message_id}"

            return {
                "status": "ok",
                "alias": alias,
                "count": len(messages),
                "message_ids": [m.message_id for m in messages],
                "link": link,
                "hint": f"Альбом из {len(messages)} файлов опубликован в '{alias}'." + (f" Ссылка: {link}" if link else ""),
            }

    except (FileNotFoundError, ValueError) as exc:
        return {"status": "error", "message": str(exc)}
    except Exception as exc:
        return {"status": "error", "message": _wrap_error(exc)}


@mcp.tool()
async def get_last_post_link(alias: str) -> dict:
    """
    Возвращает ссылку на последнее опубликованное сообщение в канале.
    Полезно для быстрой проверки после публикации в 'test'.
    """
    alias = alias.lower()
    msg_id = _last_message_ids.get(alias)
    if msg_id is None:
        return {"status": "error", "message": f"В текущей сессии ещё не было публикаций в '{alias}'."}

    try:
        chat_id = _resolve_channel(alias)
    except KeyError as exc:
        return {"status": "error", "message": str(exc)}

    bot = _get_bot()
    try:
        async with bot:
            chat = await bot.get_chat(chat_id)
            if chat.username:
                link = f"https://t.me/{chat.username}/{msg_id}"
                return {"status": "ok", "alias": alias, "message_id": msg_id, "link": link}
            return {"status": "ok", "alias": alias, "message_id": msg_id, "link": None,
                    "note": "Канал приватный, публичная ссылка недоступна."}
    except Exception as exc:
        return {"status": "error", "message": _wrap_error(exc)}


@mcp.tool()
async def delete_post(alias: str, message_id: int) -> dict:
    """
    Удаляет сообщение из канала.

    Args:
        alias: Алиас канала.
        message_id: ID сообщения для удаления.
    """
    try:
        chat_id = _resolve_channel(alias)
    except KeyError as exc:
        return {"status": "error", "message": str(exc)}

    bot = _get_bot()
    try:
        async with bot:
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
            return {"status": "ok", "deleted_message_id": message_id, "alias": alias}
    except Exception as exc:
        return {"status": "error", "message": _wrap_error(exc)}


def _title_to_alias(title: str) -> str:
    """Превращает название канала в валидный алиас: 'My News Channel' → 'my_news_channel'."""
    import re
    alias = title.lower().strip()
    alias = re.sub(r"[^\w\s]", "", alias)       # убираем спецсимволы
    alias = re.sub(r"\s+", "_", alias)           # пробелы → _
    alias = re.sub(r"[^\x00-\x7f]", "", alias)  # убираем не-ASCII (кириллица и т.д.)
    alias = re.sub(r"_+", "_", alias).strip("_") # убираем лишние _
    return alias or "channel"


@mcp.tool()
async def add_channel(chat_id: str, alias: str = "") -> dict:
    """
    Добавляет новый канал без перезапуска сервера.
    Сохраняется в channels.json и доступен сразу.

    Args:
        chat_id: ID канала в формате -100XXXXXXXXXX.
                 Узнать: переслать любое сообщение из канала боту @userinfobot.
        alias:   Короткое имя канала (например 'news', 'ads').
                 Если не указать — берётся автоматически из названия канала.
                 Только латиница, цифры и _.
    """
    chat_id = chat_id.strip()

    if not chat_id.lstrip("-").isdigit():
        return {"status": "error", "message": "chat_id должен быть числом: -1001234567890"}

    # Подключаемся и получаем название канала
    bot = _get_bot()
    try:
        async with bot:
            chat = await bot.get_chat(chat_id)
            title = chat.title or chat_id
    except Exception as exc:
        return {"status": "error", "message": f"Нет доступа к каналу: {_wrap_error(exc)}. Добавьте бота как администратора."}

    # Определяем алиас
    if alias:
        alias = alias.lower().strip()
        if not alias.isidentifier():
            return {"status": "error", "message": "Алиас: только буквы, цифры и '_'"}
    else:
        alias = _title_to_alias(title)
        # Если алиас уже занят — добавляем суффикс
        base, i = alias, 2
        while alias in CHANNELS and CHANNELS[alias] != chat_id:
            alias = f"{base}_{i}"
            i += 1

    CHANNELS[alias] = chat_id
    _save_channels_file(CHANNELS)

    return {
        "status": "ok",
        "added": {"alias": alias, "chat_id": chat_id, "title": title},
        "channels": list(CHANNELS.keys()),
        "hint": f"Канал '{title}' добавлен как '{alias}'. Публикуй через: post_content('{alias}', ...)",
    }


@mcp.tool()
async def remove_channel(alias: str) -> dict:
    """
    Удаляет динамически добавленный канал из списка.
    Каналы из переменных окружения (CHANNEL_*) удалить нельзя.

    Args:
        alias: Алиас канала для удаления.
    """
    alias = alias.lower().strip()

    if alias not in CHANNELS:
        return {"status": "error", "message": f"'{alias}' не найден. Доступные: {', '.join(CHANNELS.keys())}"}

    env_key = f"CHANNEL_{alias.upper()}"
    if env_key in os.environ:
        return {"status": "error", "message": f"Канал '{alias}' задан через {env_key} и не может быть удалён здесь. Удалите переменную из .env."}

    del CHANNELS[alias]
    _save_channels_file(CHANNELS)
    return {"status": "ok", "removed": alias, "channels": list(CHANNELS.keys())}


@mcp.tool()
async def get_bot_info() -> dict:
    """Проверяет токен и возвращает информацию о боте."""
    bot = _get_bot()
    try:
        async with bot:
            me = await bot.get_me()
            return {
                "status": "ok",
                "bot_username": f"@{me.username}",
                "bot_name": me.full_name,
                "bot_id": me.id,
            }
    except Exception as exc:
        return {"status": "error", "message": _wrap_error(exc)}


# ---------------------------------------------------------------------------
# Точка входа
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run(transport="sse", host="0.0.0.0", port=8000)
