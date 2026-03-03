import os
import asyncio
import datetime as dt
import json
import uuid
import base64

from dotenv import load_dotenv
from pathlib import Path
from aiogram import Bot, Dispatcher, F
from aiogram.types import Message
from aiogram.filters import CommandStart

# ====== CONFIG ======
# Всегда читаем .env, который лежит рядом с bot.py (а не "где-то" в рабочей папке)
dotenv_path = Path(__file__).with_name(".env")
load_dotenv(dotenv_path=dotenv_path, override=True)

print("📌 DOTENV PATH:", dotenv_path)
print("📌 DOTENV EXISTS:", dotenv_path.exists())

# На всякий случай: если python-dotenv по какой-то причине не подхватил значения,
# читаем .env вручную и используем его как источник истины для ENABLE_*.
def _read_env_file(path: Path) -> dict:
    data: dict = {}
    if not path.exists():
        return data
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip().strip("\"").strip("'")
    return data

env_file = _read_env_file(dotenv_path)
print("📌 ENV FILE ENABLE_SHEETS =", env_file.get("ENABLE_SHEETS"))
print("📌 ENV FILE ENABLE_OPENAI =", env_file.get("ENABLE_OPENAI"))

TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or env_file.get("TELEGRAM_BOT_TOKEN") or "").strip()

raw_enable_sheets = (os.getenv("ENABLE_SHEETS") or env_file.get("ENABLE_SHEETS") or "0").strip()
raw_enable_openai = (os.getenv("ENABLE_OPENAI") or env_file.get("ENABLE_OPENAI") or "0").strip()

# Флажки, чтобы включать функции постепенно (0/1)
ENABLE_SHEETS = raw_enable_sheets == "1"
ENABLE_OPENAI = raw_enable_openai == "1"

print("📌 ENV raw ENABLE_SHEETS =", raw_enable_sheets)
print("📌 ENV raw ENABLE_OPENAI =", raw_enable_openai)

OPENAI_API_KEY = (os.getenv('OPENAI_API_KEY') or '').strip()
GOOGLE_SHEET_ID = (os.getenv('GOOGLE_SHEET_ID') or '').strip()
GOOGLE_CREDS_FILE = (os.getenv('GOOGLE_CREDS_FILE', 'credentials_google.json') or 'credentials_google.json').strip()
SHEET_NAME = (os.getenv('SHEET_NAME', 'Lines') or 'Lines').strip()
SUMMARY_SHEET_NAME = (os.getenv('SUMMARY_SHEET_NAME', 'Summary') or 'Summary').strip()

if not TOKEN:
    raise RuntimeError("❌ Нет TELEGRAM_BOT_TOKEN в .env")

print("🔥 bot.py loaded")
print("ENABLE_SHEETS =", ENABLE_SHEETS)
print("ENABLE_OPENAI =", ENABLE_OPENAI)
print("ENV ENABLE_SHEETS raw =", os.getenv('ENABLE_SHEETS'))
print("ENV ENABLE_OPENAI raw =", os.getenv('ENABLE_OPENAI'))

# ====== OPTIONAL: GOOGLE SHEETS ======
ws_lines = None
ws_summary = None
if ENABLE_SHEETS:
    import gspread
    from google.oauth2.service_account import Credentials
    from gspread.exceptions import WorksheetNotFound

    SCOPES = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]

    if not GOOGLE_SHEET_ID:
        raise RuntimeError("❌ ENABLE_SHEETS=1, но нет GOOGLE_SHEET_ID в .env")
    if not GOOGLE_CREDS_FILE:
        raise RuntimeError("❌ ENABLE_SHEETS=1, но нет GOOGLE_CREDS_FILE в .env")
    if not os.path.exists(GOOGLE_CREDS_FILE):
        raise RuntimeError(f"❌ Файл {GOOGLE_CREDS_FILE} не найден рядом с bot.py")

    print("📗 Подключаем Google Sheets...")
    creds = Credentials.from_service_account_file(GOOGLE_CREDS_FILE, scopes=SCOPES)
    gs = gspread.authorize(creds)
    sheet = gs.open_by_key(GOOGLE_SHEET_ID)

    try:
        ws_lines = sheet.worksheet(SHEET_NAME)
        print(f"✅ Лист {SHEET_NAME} найден")
    except WorksheetNotFound:
        print(f"⚠️ Листа {SHEET_NAME} нет — создаю...")
        ws_lines = sheet.add_worksheet(title=SHEET_NAME, rows=2000, cols=20)
        headers = [
            "id_чека",
            "номер_позиции",
            "дата_покупки",
            "магазин",
            "название_товара",
            "категория",
            "подкатегория",
            "количество",
            "единица",
            "цена_за_ед",
            "сумма_позиции",
            "валюта",
            "дата_записи",
        ]
        ws_lines.append_row(headers, value_input_option="USER_ENTERED")
        print("✅ Лист создан + заголовки добавлены")

    # --- Ensure Lines headers are up-to-date (extend if old sheet) ---
    def ensure_lines_headers(ws):
        desired = [
            "id_чека",
            "номер_позиции",
            "дата_покупки",
            "магазин",
            "название_товара",
            "категория",
            "подкатегория",
            "количество",
            "единица",
            "цена_за_ед",
            "сумма_позиции",
            "валюта",
            "дата_записи",
        ]
        current = ws.row_values(1)
        # if empty header row, set it
        if not current:
            ws.update("A1", [desired])
            return desired
        # if missing some desired columns, append them
        missing = [h for h in desired if h not in current]
        if missing:
            new_header = current + missing
            ws.update("A1", [new_header])
            print("🧩 Обновил заголовки Lines, добавил:", missing)
            return new_header
        return current

    lines_headers = ensure_lines_headers(ws_lines)

    # --- Ensure Summary sheet exists ---
    try:
        ws_summary = sheet.worksheet(SUMMARY_SHEET_NAME)
        print(f"✅ Лист {SUMMARY_SHEET_NAME} найден")
    except WorksheetNotFound:
        ws_summary = sheet.add_worksheet(title=SUMMARY_SHEET_NAME, rows=2000, cols=20)
        print(f"✅ Лист {SUMMARY_SHEET_NAME} создан")

# ====== OPTIONAL: OPENAI ======
client = None
if ENABLE_OPENAI:
    from openai import OpenAI
    if not OPENAI_API_KEY:
        raise RuntimeError("❌ ENABLE_OPENAI=1, но нет OPENAI_API_KEY в .env")
    client = OpenAI(api_key=OPENAI_API_KEY)
    print("🧠 OpenAI client готов")

# ====== BOT INIT ======
bot = Bot(token=TOKEN)
dp = Dispatcher()

def _b64_image_from_bytes(data: bytes) -> str:
    return base64.b64encode(data).decode("utf-8")

def parse_receipt_with_openai(image_bytes: bytes) -> dict:
    if not client:
        raise RuntimeError("OpenAI выключен (ENABLE_OPENAI=0)")

    img_b64 = _b64_image_from_bytes(image_bytes)

    system = (
        "Ты парсер кассовых чеков. Верни строго JSON без текста вокруг. "
        "Если данных нет — null. Числа — числа. "
        "Также проставь категорию и подкатегорию для каждой позиции."
    )

    user = (
        "Распознай чек. Верни JSON:\n"
        "{\n"
        '  "merchant": string|null,\n'
        '  "purchase_date": "YYYY-MM-DD"|null,\n'
        '  "currency": string|null,\n'
        '  "items": [\n'
        '    {"name": string, "category": string|null, "subcategory": string|null, "qty": number|null, "unit": string|null, "unit_price": number|null, "total": number|null}\n'
        "  ]\n"
        "}\n"
        "Категории используй из списка (пиши точно, как ниже):\n"
        "- продукты\n- кафе_и_рестораны\n- транспорт\n- жилье\n- связь_и_интернет\n- подписки\n- здоровье\n- одежда\n- бытовое\n- развлечения\n- образование\n- подарки\n- другое\n"
        "Подкатегория — коротко (например: кофе, вода, фастфуд, такси, метро, лекарства, косметика и т.д.).\n"
        "В items только реальные позиции. Итоги/НДС/скидки не добавляй в items."
    )

    resp = client.chat.completions.create(
        model="gpt-4.1-mini",
        messages=[
            {"role": "system", "content": system},
            {"role": "user",
             "content": [
                 {"type": "text", "text": user},
                 {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"}},
             ]},
        ],
        temperature=0,
    )

    content = resp.choices[0].message.content.strip()
    if content.startswith("```"):
        content = content.strip("`")
        content = content.replace("json", "", 1).strip()
    return json.loads(content)

async def write_test_row(message: Message):
    """Пишем тестовую строку в Sheets (если включено)"""
    if not ws_lines:
        await message.answer("Sheets выключен (ENABLE_SHEETS=0). Я просто живой ✅")
        return

    now = dt.datetime.now().isoformat(timespec="seconds")
    ws_lines.append_row([
        "TEST",
        1,
        now,
        "Test Store",
        message.text or "(no text)",
        "другое",
        None,
        1,
        "шт",
        100,
        100,
        "EUR",
        now,
    ], value_input_option="USER_ENTERED")
    await message.answer("✅ Записал TEST строку в таблицу")
    await recompute_summary()

async def write_parsed_receipt(parsed: dict, message: Message):
    if not ws_lines:
        await message.answer("Я распознал бы чек, но Sheets выключен (ENABLE_SHEETS=0).")
        return

    receipt_id = uuid.uuid4().hex[:10]
    now = dt.datetime.now().isoformat(timespec="seconds")

    merchant = parsed.get("merchant")
    purchase_date = parsed.get("purchase_date")
    currency = parsed.get("currency")
    items = parsed.get("items") or []

    if not items:
        await message.answer("Не вижу позиций в чеке 😕 Скинь фото покрупнее.")
        return

    rows = []
    for idx, it in enumerate(items, start=1):
        name = (it.get("name") or "").strip()
        if not name:
            continue
        rows.append([
            receipt_id,
            idx,
            purchase_date,
            merchant,
            name,
            it.get("category"),
            it.get("subcategory"),
            it.get("qty"),
            it.get("unit"),
            it.get("unit_price"),
            it.get("total"),
            currency,
            now,
        ])

    if not rows:
        await message.answer("Позиции пустые. Попробуй другое фото.")
        return

    ws_lines.append_rows(rows, value_input_option="USER_ENTERED")
    await message.answer(f"✅ Готово: позиций {len(rows)}, id_чека {receipt_id}")
    await recompute_summary()

# ====== SUMMARY (computed in Python to avoid locale/formula issues) ======
async def recompute_summary():
    if not ENABLE_SHEETS:
        return
    # ws_summary is created in the sheets init block when ENABLE_SHEETS
    global ws_summary
    if ws_lines is None or ws_summary is None:
        return

    # Pull all rows as records using current headers
    records = ws_lines.get_all_records()
    if not records:
        ws_summary.clear()
        ws_summary.update("A1", [["Пока нет данных"]])
        return

    today = dt.date.today()
    ym_today = (today.year, today.month)

    def to_float(x):
        if x is None:
            return 0.0
        if isinstance(x, (int, float)):
            return float(x)
        s = str(x).strip()
        if not s:
            return 0.0
        # handle comma decimals
        s = s.replace(" ", "").replace(",", ".")
        try:
            return float(s)
        except Exception:
            return 0.0

    def to_date(x):
        if not x:
            return None
        try:
            return dt.date.fromisoformat(str(x)[:10])
        except Exception:
            return None

    total_today = 0.0
    total_month = 0.0
    by_merchant: dict = {}
    by_category: dict = {}

    for r in records:
        amount = to_float(r.get("сумма_позиции"))
        d = to_date(r.get("дата_покупки"))
        merchant = (r.get("магазин") or "неизвестно").strip()
        category = (r.get("категория") or "другое").strip()

        if d == today:
            total_today += amount
        if d and (d.year, d.month) == ym_today:
            total_month += amount

        by_merchant[merchant] = by_merchant.get(merchant, 0.0) + amount
        by_category[category] = by_category.get(category, 0.0) + amount

    # Sort breakdowns
    merch_rows = sorted(by_merchant.items(), key=lambda x: x[1], reverse=True)
    cat_rows = sorted(by_category.items(), key=lambda x: x[1], reverse=True)

    # Build output grid
    grid = []
    grid.append(["Сводка", "Значение"])
    grid.append(["Расходы за сегодня", round(total_today, 2)])
    grid.append(["Расходы за месяц", round(total_month, 2)])
    grid.append(["", ""])

    grid.append(["По магазинам", "Сумма"])
    for name, val in merch_rows[:50]:
        grid.append([name, round(val, 2)])

    grid.append(["", ""])
    grid.append(["По категориям", "Сумма"])
    for name, val in cat_rows[:50]:
        grid.append([name, round(val, 2)])

    ws_summary.clear()
    ws_summary.update("A1", grid, value_input_option="USER_ENTERED")

# ====== HANDLERS ======
@dp.message(CommandStart())
async def start_handler(message: Message):
    await message.answer(
        "Я на связи ✅\n"
        f"Sheets: {'ON' if ENABLE_SHEETS else 'OFF'}\n"
        f"OpenAI: {'ON' if ENABLE_OPENAI else 'OFF'}\n\n"
        "Отправь текст (тест) или фото чека."
    )

@dp.message(F.photo)
async def photo_handler(message: Message):
    print("📸 PHOTO handler:", len(message.photo))
    await message.answer("Фото получил ✅")

    if not ENABLE_OPENAI:
        await message.answer("OpenAI выключен (ENABLE_OPENAI=0). Включим позже.")
        return

    photo = message.photo[-1]
    file = await bot.get_file(photo.file_id)
    stream = await bot.download_file(file.file_path)
    data = stream.read()

    try:
        parsed = parse_receipt_with_openai(data)
    except Exception as e:
        print("❌ OpenAI parse error:", e)
        await message.answer("Не смог распознать чек ❌ Попробуй фото чётче.")
        return

    await write_parsed_receipt(parsed, message)

@dp.message(F.document)
async def doc_handler(message: Message):
    print("📎 DOCUMENT handler:", message.document.file_name if message.document else None)
    await message.answer("Файл получил ✅ (пока обрабатываю так же, как фото)")

    if not ENABLE_OPENAI:
        await message.answer("OpenAI выключен (ENABLE_OPENAI=0). Включим позже.")
        return

    doc = message.document
    file = await bot.get_file(doc.file_id)
    stream = await bot.download_file(file.file_path)
    data = stream.read()

    try:
        parsed = parse_receipt_with_openai(data)
    except Exception as e:
        print("❌ OpenAI parse error:", e)
        await message.answer("Не смог распознать чек ❌ Попробуй другой файл.")
        return

    await write_parsed_receipt(parsed, message)

@dp.message()
async def any_handler(message: Message):
    # Это твой главный дебаг: мы видим, что реально прилетает
    print("🧪 content_type:", message.content_type, "| text:", message.text)
    if message.text:
        await write_test_row(message)
    else:
        await message.answer(f"Пришло {message.content_type}. Отправь текст или фото.")

# ====== MAIN ======
async def main():
    print("🚀 polling started")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
