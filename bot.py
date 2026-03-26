import logging
import asyncio
import re
from datetime import datetime, timedelta
from collections import defaultdict
from telegram import (
    Update, ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, ChatMemberHandler,
    CallbackQueryHandler, filters, ContextTypes
)
from telegram.constants import ChatMemberStatus
from config import BOT_TOKEN, OWNER_ID

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────
# ПАТТЕРНЫ ДЛЯ ОБНАРУЖЕНИЯ ССЫЛОК
# ─────────────────────────────────────────────

LINK_PATTERNS = [
    re.compile(r'https?://\S+', re.IGNORECASE),
    re.compile(r'@[\w]{3,}'),                          # @username упоминания групп
    re.compile(r't\.me/\S+', re.IGNORECASE),           # t.me/...
    re.compile(r'telegram\.me/\S+', re.IGNORECASE),    # telegram.me/...
    re.compile(r'telegram\.dog/\S+', re.IGNORECASE),   # telegram.dog/...
    re.compile(r'tg://\S+', re.IGNORECASE),            # tg:// deep links
]

def contains_link(text: str) -> bool:
    if not text:
        return False
    for pattern in LINK_PATTERNS:
        if pattern.search(text):
            return True
    return False

# ─────────────────────────────────────────────
# STORAGE
# ─────────────────────────────────────────────

chat_settings = defaultdict(lambda: {
    "enabled": True,
    "raid_mode": False,
    "raid_threshold": 10,           # вступлений за окно → рейд
    "raid_window": 60,              # секунд окна
    "spam_limit": 5,                # гиф/стикеров за минуту → мут
    "mute_duration": 300,           # секунд мута за спам
    "autokick_raid": True,          # кикать накрученных во время рейда вместо мута
    "antilink": False,              # удалять ссылки от новичков
    "antilink_all": False,          # удалять ссылки от ВСЕХ (включая старых)
    "antilink_kick": False,         # кикать за ссылку (иначе просто удалять)
    "join_log": [],                 # (user_id, timestamp)
    "newcomers": {},                # user_id: joined_timestamp
    "media_log": defaultdict(list), # user_id: [timestamps]
    "link_warn": defaultdict(int),  # user_id: кол-во предупреждений за ссылки
    "whitelisted": set(),           # старые участники
    "admin_ids": set(),
    "log_chat": None,
})

# ─────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────

async def is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    if user_id == OWNER_ID:
        return True
    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
        return member.status in [ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER]
    except Exception:
        return False

async def is_admin_by_id(context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
        return member.status in [ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER]
    except Exception:
        return False

def fmt_time(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} сек"
    elif seconds < 3600:
        return f"{seconds // 60} мин"
    else:
        return f"{seconds // 3600} ч"

async def mute_user(context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int, duration: int, reason: str):
    until = datetime.now() + timedelta(seconds=duration)
    try:
        await context.bot.restrict_chat_member(
            chat_id, user_id,
            permissions=ChatPermissions(
                can_send_messages=False,
                can_send_media_messages=False,
                can_send_other_messages=False,
            ),
            until_date=until
        )
        logger.info(f"Muted {user_id} in {chat_id} for {duration}s — {reason}")
        return True
    except Exception as e:
        logger.warning(f"Cannot mute {user_id}: {e}")
        return False

async def kick_user(context: ContextTypes.DEFAULT_TYPE, chat_id: int, user_id: int):
    try:
        await context.bot.ban_chat_member(chat_id, user_id)
        await asyncio.sleep(0.3)
        await context.bot.unban_chat_member(chat_id, user_id)
        return True
    except Exception as e:
        logger.warning(f"Cannot kick {user_id}: {e}")
        return False

# ─────────────────────────────────────────────
# ТЕКСТЫ
# ─────────────────────────────────────────────

START_TEXT = """
🛡️ <b>RAID KILLER — Защита группы от рейдов</b>

Привет! Я специализированный бот-защитник для Telegram-групп.
Моя единственная задача — уничтожать рейды и спам. Без пощады.

<b>🤖 Автоматическая защита:</b>
• 🚨 Обнаружение рейда → режим карантина + автокик
• 🔇 Автомут за спам гифками/стикерами (5+ за минуту)
• 🔗 Удаление ссылок от новичков (настраивается)
• 👢 Автокик накрученных во время рейда

<b>🔧 Ручные команды (для админов):</b>
• /raidon — включить режим рейда вручную
• /raidoff — отключить режим рейда
• /clean <минуты> — удалить вступивших за N минут (5–60)
• /antilink on/off — включить/выключить антиссылку
• /antilinkall on/off — фильтр ссылок для ВСЕХ
• /antilinkmode kick/delete — кик или удаление за ссылку
• /settings — все настройки
• /status — статус защиты

<b>⚙️ Настройка:</b>
• /setthreshold <N> — порог рейда
• /setmute <секунды> — длительность мута
• /setspam <N> — лимит гиф/стикеров
• /autokick on/off — кик вместо мута при рейде

<b>📋 Добавь меня как администратора</b> с правами:
- Удалять участников
- Ограничивать участников
- Удалять сообщения

/help — полный список команд
"""

HELP_TEXT = """
📋 <b>RAID KILLER — Все команды</b>

━━━━━━━━━━━━━━━━━━━━━━
🛡️ <b>УПРАВЛЕНИЕ РЕЙДОМ</b>
━━━━━━━━━━━━━━━━━━━━━━
/raidon — 🚨 Включить режим рейда вручную
/raidoff — ✅ Выключить режим рейда
/status — 📊 Текущий статус защиты
/autokick on/off — Кик вместо мута при рейде

━━━━━━━━━━━━━━━━━━━━━━
🧹 <b>ЧИСТКА УЧАСТНИКОВ</b>
━━━━━━━━━━━━━━━━━━━━━━
/clean <минуты> — Кикнуть вступивших за N минут
  Пример: /clean 15 → все кто вошёл за 15 мин
  Диапазон: 5–60 минут
  ⚠️ Не трогает старых участников и админов

━━━━━━━━━━━━━━━━━━━━━━
🔗 <b>АНТИССЫЛКА</b>
━━━━━━━━━━━━━━━━━━━━━━
/antilink on — Удалять ссылки от новых участников
/antilink off — Выключить фильтр ссылок
/antilinkall on — Удалять ссылки от ВСЕХ участников
/antilinkall off — Только для новичков
/antilinkmode kick — Кикать за ссылку
/antilinkmode delete — Только удалять сообщение

━━━━━━━━━━━━━━━━━━━━━━
⚙️ <b>НАСТРОЙКИ</b>
━━━━━━━━━━━━━━━━━━━━━━
/settings — Все текущие настройки
/setthreshold <N> — Порог рейда (вступлений за окно)
  Пример: /setthreshold 10
/setmute <секунды> — Мут за спам гиф/стикеров
  Пример: /setmute 300
/setspam <N> — Лимит гиф/стикеров за минуту
  Пример: /setspam 5
/setwindow <секунды> — Окно обнаружения рейда
  Пример: /setwindow 60

━━━━━━━━━━━━━━━━━━━━━━
📌 <b>РАЗНОЕ</b>
━━━━━━━━━━━━━━━━━━━━━━
/whitelist — Список старых участников (в безопасности)
/help — Этот список
/start — Главное меню (в личке)

━━━━━━━━━━━━━━━━━━━━━━
🤖 <b>АВТОМАТИКА</b>
━━━━━━━━━━━━━━━━━━━━━━
• Рейд → карантин + автокик/мут новичков
• 5+ гиф/стикеров за минуту → автомут
• Ссылки от новичков → удаление/кик (если включено)
• Накрученные участники → автокик во время рейда
"""

# ─────────────────────────────────────────────
# КОМАНДЫ
# ─────────────────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type == "private":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📋 Все команды", callback_data="help")],
            [InlineKeyboardButton("ℹ️ О боте", callback_data="about")],
        ])
        await update.message.reply_text(START_TEXT, parse_mode="HTML", reply_markup=kb)
    else:
        await update.message.reply_text(
            "🛡️ <b>Raid Killer активен!</b>\n"
            "Напиши /help для списка команд или /status для статуса.",
            parse_mode="HTML"
        )

async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP_TEXT, parse_mode="HTML")

async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    s = chat_settings[chat_id]
    now = datetime.now().timestamp()
    recent_joins = [j for j in s["join_log"] if now - j[1] < 3600]
    raid_emoji = "🚨 АКТИВЕН" if s["raid_mode"] else "✅ Спокойно"
    link_mode = "кик" if s["antilink_kick"] else "удаление"
    link_scope = "все" if s["antilink_all"] else "новички"

    text = (
        f"📊 <b>Статус защиты чата</b>\n\n"
        f"🛡️ Защита: {'включена' if s['enabled'] else 'выключена'}\n"
        f"🚨 Режим рейда: {raid_emoji}\n"
        f"👢 Автокик при рейде: {'✅' if s['autokick_raid'] else '❌'}\n\n"
        f"🔗 Антиссылка: {'✅ вкл' if s['antilink'] else '❌ выкл'}\n"
        f"   └ Режим: {link_mode} | Кто: {link_scope}\n\n"
        f"📈 Вступили за час: {len(recent_joins)}\n"
        f"👥 Новичков на контроле: {len(s['newcomers'])}\n\n"
        f"⚙️ <b>Настройки:</b>\n"
        f"  • Порог рейда: {s['raid_threshold']} вступ./{fmt_time(s['raid_window'])}\n"
        f"  • Спам-мут: {s['spam_limit']} гиф/стик → {fmt_time(s['mute_duration'])}\n"
    )
    await update.message.reply_text(text, parse_mode="HTML")

async def cmd_raidon(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    chat_settings[chat_id]["raid_mode"] = True
    await update.message.reply_text(
        "🚨 <b>РЕЖИМ РЕЙДА АКТИВИРОВАН</b>\n\n"
        "Новые участники будут автоматически кикаться/мутиться.\n"
        "Используй /raidoff чтобы отключить или /clean N для чистки.",
        parse_mode="HTML"
    )

async def cmd_raidoff(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    chat_settings[chat_id]["raid_mode"] = False
    await update.message.reply_text(
        "✅ <b>Режим рейда отключён</b>\n\nЧат возвращается в нормальный режим.",
        parse_mode="HTML"
    )

async def cmd_autokick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    args = context.args
    if not args or args[0].lower() not in ("on", "off"):
        await update.message.reply_text("❌ Пример: /autokick on  или  /autokick off")
        return
    val = args[0].lower() == "on"
    chat_settings[chat_id]["autokick_raid"] = val
    action = "Накрученные участники будут автоматически кикаться." if val else "Накрученные участники будут получать мут."
    await update.message.reply_text(
        f"{'✅' if val else '❌'} Автокик при рейде: {'включён' if val else 'выключен'}\n{action}"
    )

async def cmd_antilink(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    args = context.args
    if not args or args[0].lower() not in ("on", "off"):
        await update.message.reply_text("❌ Пример: /antilink on  или  /antilink off")
        return
    val = args[0].lower() == "on"
    chat_settings[chat_id]["antilink"] = val
    await update.message.reply_text(
        f"🔗 Антиссылка: {'✅ включена' if val else '❌ выключена'}\n"
        f"{'Ссылки от новых участников будут удаляться.' if val else 'Ссылки больше не фильтруются.'}"
    )

async def cmd_antilinkall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    args = context.args
    if not args or args[0].lower() not in ("on", "off"):
        await update.message.reply_text("❌ Пример: /antilinkall on  или  /antilinkall off")
        return
    val = args[0].lower() == "on"
    chat_settings[chat_id]["antilink_all"] = val
    # Включаем антиссылку автоматически если включаем для всех
    if val:
        chat_settings[chat_id]["antilink"] = True
    await update.message.reply_text(
        f"🔗 Фильтр ссылок для всех: {'✅ включён' if val else '❌ выключен'}\n"
        f"{'Ссылки удаляются у ВСЕХ участников.' if val else 'Фильтр только для новичков.'}"
    )

async def cmd_antilinkmode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    args = context.args
    if not args or args[0].lower() not in ("kick", "delete"):
        await update.message.reply_text("❌ Пример: /antilinkmode kick  или  /antilinkmode delete")
        return
    kick = args[0].lower() == "kick"
    chat_settings[chat_id]["antilink_kick"] = kick
    await update.message.reply_text(
        f"🔗 Режим антиссылки: {'👢 КИК за ссылку' if kick else '🗑️ только удаление сообщения'}"
    )

async def cmd_clean(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    s = chat_settings[chat_id]
    args = context.args
    if not args or not args[0].isdigit():
        await update.message.reply_text(
            "❌ Укажи период в минутах.\nПример: /clean 15\nДиапазон: 5–60 минут"
        )
        return
    minutes = int(args[0])
    if not (5 <= minutes <= 60):
        await update.message.reply_text("❌ Диапазон: от 5 до 60 минут.")
        return

    cutoff = datetime.now().timestamp() - (minutes * 60)
    to_kick = [
        uid for uid, ts in s["newcomers"].items()
        if ts >= cutoff and uid not in s["whitelisted"]
    ]

    if not to_kick:
        await update.message.reply_text(
            f"✅ Нет новых участников за последние {minutes} минут."
        )
        return

    msg = await update.message.reply_text(
        f"🧹 Начинаю чистку... Найдено {len(to_kick)} участников за {minutes} мин."
    )

    kicked = 0
    failed = 0
    for uid in to_kick:
        # Пропускаем админов
        if await is_admin_by_id(context, chat_id, uid):
            failed += 1
            continue
        success = await kick_user(context, chat_id, uid)
        if success:
            kicked += 1
            s["newcomers"].pop(uid, None)
        else:
            failed += 1
        await asyncio.sleep(0.5)

    await msg.edit_text(
        f"🧹 <b>Чистка завершена</b>\n\n"
        f"✅ Удалено: {kicked}\n"
        f"❌ Ошибок/пропущено: {failed}\n"
        f"⏱️ Период: последние {minutes} минут",
        parse_mode="HTML"
    )

async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    s = chat_settings[chat_id]
    link_mode = "👢 кик" if s["antilink_kick"] else "🗑️ удаление"
    link_scope = "все участники" if s["antilink_all"] else "только новички"
    text = (
        f"⚙️ <b>Настройки Raid Killer</b>\n\n"
        f"<b>Рейд-защита:</b>\n"
        f"  Порог: {s['raid_threshold']} вступлений за {fmt_time(s['raid_window'])}\n"
        f"  Автокик при рейде: {'✅' if s['autokick_raid'] else '❌'}\n\n"
        f"<b>Спам-фильтр:</b>\n"
        f"  Лимит: {s['spam_limit']} гиф/стикеров за 60 сек\n"
        f"  Мут: {fmt_time(s['mute_duration'])}\n\n"
        f"<b>Антиссылка:</b>\n"
        f"  Статус: {'✅ вкл' if s['antilink'] else '❌ выкл'}\n"
        f"  Режим: {link_mode}\n"
        f"  Кто: {link_scope}\n\n"
        f"<b>Изменить:</b>\n"
        f"  /setthreshold, /setmute, /setspam, /setwindow\n"
        f"  /autokick on|off\n"
        f"  /antilink on|off\n"
        f"  /antilinkall on|off\n"
        f"  /antilinkmode kick|delete"
    )
    await update.message.reply_text(text, parse_mode="HTML")

async def cmd_set_threshold(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    args = context.args
    if not args or not args[0].isdigit():
        await update.message.reply_text("❌ Пример: /setthreshold 10")
        return
    val = int(args[0])
    chat_settings[chat_id]["raid_threshold"] = val
    await update.message.reply_text(f"✅ Порог рейда: {val} вступлений за окно.")

async def cmd_set_mute(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    args = context.args
    if not args or not args[0].isdigit():
        await update.message.reply_text("❌ Пример: /setmute 300")
        return
    val = int(args[0])
    chat_settings[chat_id]["mute_duration"] = val
    await update.message.reply_text(f"✅ Мут за спам: {fmt_time(val)}")

async def cmd_set_spam(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    args = context.args
    if not args or not args[0].isdigit():
        await update.message.reply_text("❌ Пример: /setspam 5")
        return
    val = int(args[0])
    chat_settings[chat_id]["spam_limit"] = val
    await update.message.reply_text(f"✅ Лимит гиф/стикеров: {val} за минуту.")

async def cmd_set_window(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    args = context.args
    if not args or not args[0].isdigit():
        await update.message.reply_text("❌ Пример: /setwindow 60")
        return
    val = int(args[0])
    chat_settings[chat_id]["raid_window"] = val
    await update.message.reply_text(f"✅ Окно обнаружения рейда: {fmt_time(val)}")

async def cmd_whitelist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update, context):
        return
    chat_id = update.effective_chat.id
    wl = chat_settings[chat_id]["whitelisted"]
    if not wl:
        await update.message.reply_text(
            "📋 Белый список пуст.\n"
            "Сюда автоматически попадают участники, которые были в чате до включения защиты."
        )
    else:
        ids = "\n".join(f"• <code>{uid}</code>" for uid in list(wl)[:50])
        await update.message.reply_text(
            f"📋 <b>Белый список</b> ({len(wl)} уч.):\n{ids}",
            parse_mode="HTML"
        )

# ─────────────────────────────────────────────
# ОБРАБОТЧИК ВСТУПЛЕНИЯ В ЧАТ
# ─────────────────────────────────────────────

async def handle_new_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    s = chat_settings[chat_id]
    if not s["enabled"]:
        return

    member = update.chat_member
    if member.new_chat_member.status not in [ChatMemberStatus.MEMBER, ChatMemberStatus.RESTRICTED]:
        return

    user = member.new_chat_member.user
    user_id = user.id
    now = datetime.now().timestamp()

    # Пропускаем ботов и уже залогированных
    if user.is_bot:
        return

    # Логируем вступление
    s["join_log"].append((user_id, now))
    s["newcomers"][user_id] = now

    # Чистим старые записи (> 24ч)
    s["join_log"] = [(u, t) for u, t in s["join_log"] if now - t < 86400]

    # Если уже в режиме рейда — сразу кик или мут
    if s["raid_mode"]:
        if s["autokick_raid"]:
            success = await kick_user(context, chat_id, user_id)
            if success:
                s["newcomers"].pop(user_id, None)
        else:
            await mute_user(context, chat_id, user_id, s["mute_duration"], "raid mode")
        return

    # Проверяем порог рейда
    window_start = now - s["raid_window"]
    recent = [t for _, t in s["join_log"] if t >= window_start]

    if len(recent) >= s["raid_threshold"]:
        s["raid_mode"] = True

        # Считаем сколько новичков попало под рейд (за окно)
        raid_users = [uid for uid, ts in s["newcomers"].items() if ts >= window_start]

        await context.bot.send_message(
            chat_id,
            f"🚨 <b>РЕЙД ОБНАРУЖЕН!</b>\n\n"
            f"За последние {fmt_time(s['raid_window'])} вступило {len(recent)} участников.\n"
            f"Режим: {'👢 автокик' if s['autokick_raid'] else '🔇 автомут'}\n\n"
            f"Используй /raidoff для отключения или /clean N для чистки.",
            parse_mode="HTML"
        )

        # Кикаем/мутим всех кто вступил за это окно
        if s["autokick_raid"]:
            for uid in raid_users:
                if uid in s["whitelisted"]:
                    continue
                if await is_admin_by_id(context, chat_id, uid):
                    continue
                success = await kick_user(context, chat_id, uid)
                if success:
                    s["newcomers"].pop(uid, None)
                await asyncio.sleep(0.4)
        else:
            await mute_user(context, chat_id, user_id, s["mute_duration"], "auto-raid detected")

# ─────────────────────────────────────────────
# ОБРАБОТЧИК СООБЩЕНИЙ (гифки, стикеры, ссылки)
# ─────────────────────────────────────────────

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return
    chat_id = update.effective_chat.id
    s = chat_settings[chat_id]
    if not s["enabled"]:
        return

    user = msg.from_user
    if not user or user.is_bot:
        return
    user_id = user.id

    # Проверяем права — админов не трогаем
    if await is_admin_by_id(context, chat_id, user_id):
        return

    is_newcomer = user_id not in s["whitelisted"]
    now = datetime.now().timestamp()

    # ── АНТИССЫЛКА ──────────────────────────────
    if s["antilink"] and s["enabled"]:
        text = msg.text or msg.caption or ""
        # Определяем кого проверять: всех или только новичков
        should_check_link = s["antilink_all"] or is_newcomer

        if should_check_link and contains_link(text):
            try:
                await msg.delete()
            except Exception:
                pass

            if s["antilink_kick"]:
                # Кик за ссылку
                await kick_user(context, chat_id, user_id)
                s["newcomers"].pop(user_id, None)
                await context.bot.send_message(
                    chat_id,
                    f"👢 <b>{user.full_name}</b> кикнут за отправку ссылки.",
                    parse_mode="HTML"
                )
            else:
                # Предупреждение + удаление
                s["link_warn"][user_id] += 1
                warns = s["link_warn"][user_id]
                if warns >= 3:
                    # 3 предупреждения → мут
                    s["link_warn"][user_id] = 0
                    await mute_user(context, chat_id, user_id, s["mute_duration"], "link spam")
                    await context.bot.send_message(
                        chat_id,
                        f"🔇 <b>{user.full_name}</b> получил мут за повторную отправку ссылок.",
                        parse_mode="HTML"
                    )
                else:
                    await context.bot.send_message(
                        chat_id,
                        f"🔗 <b>{user.full_name}</b>, ссылки запрещены! "
                        f"Предупреждение {warns}/3",
                        parse_mode="HTML"
                    )
            return  # больше не проверяем

    # ── АНТИСПАМ ГИФ/СТИКЕРЫ ────────────────────
    is_media = msg.sticker is not None or msg.animation is not None
    if not is_media:
        return

    # Только для новичков (не в вайтлисте)
    if not is_newcomer:
        return

    media_log = s["media_log"]
    media_log[user_id].append(now)
    media_log[user_id] = [t for t in media_log[user_id] if now - t <= 60]

    count = len(media_log[user_id])
    if count >= s["spam_limit"]:
        media_log[user_id] = []
        muted = await mute_user(
            context, chat_id, user_id, s["mute_duration"],
            f"spam: {count} gif/stickers in 60s"
        )
        if muted:
            try:
                await msg.delete()
            except Exception:
                pass
            await context.bot.send_message(
                chat_id,
                f"🔇 <b>{user.full_name}</b> получил мут на {fmt_time(s['mute_duration'])}\n"
                f"Причина: спам гифками/стикерами ({count} за минуту)",
                parse_mode="HTML"
            )

# ─────────────────────────────────────────────
# CALLBACK КНОПКИ
# ─────────────────────────────────────────────

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data == "help":
        await query.message.reply_text(HELP_TEXT, parse_mode="HTML")
    elif query.data == "about":
        about = (
            "🛡️ <b>Raid Killer</b>\n\n"
            "Специализированный бот защиты Telegram-групп от рейдов.\n\n"
            "<b>Возможности:</b>\n"
            "• Автодетект рейда по частоте вступлений\n"
            "• Автокик накрученных участников во время рейда\n"
            "• Карантин (мут) для новичков\n"
            "• Удаление ссылок от новичков или всех\n"
            "• Автомут спамеров гиф и стикерами\n"
            "• Ручная чистка новых участников\n"
            "• Гибкие настройки всех порогов\n\n"
            "Добавь меня как <b>администратора</b> и я защищу чат от рейдов."
        )
        await query.message.reply_text(about, parse_mode="HTML")

# ─────────────────────────────────────────────
# ЗАПУСК
# ─────────────────────────────────────────────

async def post_init(application: Application):
    await application.bot.set_my_commands([
        BotCommand("start", "Главное меню"),
        BotCommand("help", "Все команды"),
        BotCommand("status", "Статус защиты"),
        BotCommand("raidon", "Включить режим рейда"),
        BotCommand("raidoff", "Выключить режим рейда"),
        BotCommand("clean", "Кикнуть новичков /clean <мин>"),
        BotCommand("autokick", "Автокик при рейде on/off"),
        BotCommand("antilink", "Фильтр ссылок on/off"),
        BotCommand("antilinkall", "Фильтр ссылок для всех on/off"),
        BotCommand("antilinkmode", "Режим: kick или delete"),
        BotCommand("settings", "Все настройки"),
        BotCommand("setthreshold", "Порог рейда"),
        BotCommand("setmute", "Длительность мута"),
        BotCommand("setspam", "Лимит гиф/стикеров"),
        BotCommand("setwindow", "Окно обнаружения рейда"),
        BotCommand("whitelist", "Белый список"),
    ])

def main():
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    # Команды
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("raidon", cmd_raidon))
    app.add_handler(CommandHandler("raidoff", cmd_raidoff))
    app.add_handler(CommandHandler("autokick", cmd_autokick))
    app.add_handler(CommandHandler("antilink", cmd_antilink))
    app.add_handler(CommandHandler("antilinkall", cmd_antilinkall))
    app.add_handler(CommandHandler("antilinkmode", cmd_antilinkmode))
    app.add_handler(CommandHandler("clean", cmd_clean))
    app.add_handler(CommandHandler("settings", cmd_settings))
    app.add_handler(CommandHandler("setthreshold", cmd_set_threshold))
    app.add_handler(CommandHandler("setmute", cmd_set_mute))
    app.add_handler(CommandHandler("setspam", cmd_set_spam))
    app.add_handler(CommandHandler("setwindow", cmd_set_window))
    app.add_handler(CommandHandler("whitelist", cmd_whitelist))

    # Вступление в группу
    app.add_handler(ChatMemberHandler(handle_new_member, ChatMemberHandler.CHAT_MEMBER))

    # Все сообщения (текст + медиа для ссылок и стикеров)
    app.add_handler(MessageHandler(
        filters.TEXT | filters.CAPTION | filters.Sticker.ALL | filters.ANIMATION,
        handle_message
    ))

    # Callback кнопки
    app.add_handler(CallbackQueryHandler(callback_handler))

    logger.info("🛡️ Raid Killer запущен!")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
