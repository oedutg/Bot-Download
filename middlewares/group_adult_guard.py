import logging
import sqlite3
import time
from contextlib import closing
from html import escape
from pathlib import Path
import re
from urllib.parse import urlsplit

DOMAINS = ("xvideos.com", "xvideos.red", "xvideos-cdn.com",
           "pornhub.com", "eporner.com", "xnxx.com", "xhamster.com")
URLS = re.compile(
    r"https?://[^\s<>\"']+|(?<![\w.@/-])(?:[a-z0-9-]+\.)*(?:"
    + "|".join(map(re.escape, DOMAINS))
    + r")(?=$|[\s/:?#),;!<>\"']|\.(?![\w-]))",
    re.I,
)

def adult_host(url):
    try:
        url = url.rstrip(".,;:!?)]}>\"'")
        host = (urlsplit(url if "://" in url else "//" + url).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return any(host == d or host.endswith("." + d) for d in DOMAINS)

def in_group(message):
    return getattr(getattr(message, "chat", None), "type", None) in {"group", "supergroup"}

def should_block(update):
    for name in ("message", "edited_message", "business_message", "edited_business_message"):
        msg = getattr(update, name, None)
        if not in_group(msg):
            continue
        for field in ("text", "caption"):
            if any(adult_host(x.group()) for x in URLS.finditer(getattr(msg, field, None) or "")):
                return True
        for field in ("entities", "caption_entities"):
            if any(adult_host(e.url) for e in (getattr(msg, field, None) or ()) if getattr(e, "url", None)):
                return True
    cb = getattr(update, "callback_query", None)
    return in_group(getattr(cb, "message", None)) and (getattr(cb, "data", None) or "").startswith(("xv:", "ph:", "ep:"))



DB = Path(__file__).resolve().parents[1] / ".adult-group-settings.sqlite3"
_recent = {}
_NOTICE_INTERVAL = 60

def preference(chat_id, value=None):
    with closing(sqlite3.connect(DB, timeout=0.5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS group_adult (chat INTEGER PRIMARY KEY, enabled INTEGER NOT NULL)")
        if value is not None:
            db.execute("INSERT OR REPLACE INTO group_adult VALUES (?, ?)", (chat_id, int(value)))
        row = db.execute("SELECT enabled FROM group_adult WHERE chat = ?", (chat_id,)).fetchone()
        return bool(row and row[0])


NATIVE_EPHEMERAL = True
INFO_URL = "https://t.me/NexoHubDev/28"
_authors = {}
_log = logging.getLogger(__name__)
_STRINGS = {
    "pt": "Downloads adultos|Ativar|Desativar|Ativados|Desativados|Esta opção vale só para este grupo.|Só o dono pode ativar. Dono e admins podem desativar.|Opção disponível apenas em grupos.|Não consegui verificar sua permissão.|Só o dono e os administradores podem abrir este menu.|Só o dono do grupo pode ativar os downloads adultos.|Não consegui carregar ou salvar a configuração.|Configuração salva.|🔞 Downloads de sites adultos estão desativados neste grupo para evitar que conteúdo explícito apareça sem aviso.|Veja aqui por que tomamos essa decisão.|Não consegui apagar a mensagem. Verifiquem a permissão do bot para excluir mensagens.",
    "en": "Adult downloads|Enable|Disable|Enabled|Disabled|This setting applies only to this group.|Only the owner can enable it. The owner and admins can disable it.|This option is only available in groups.|I couldn't verify your permissions.|Only the group owner and admins can open this menu.|Only the group owner can enable adult downloads.|I couldn't load or save the setting.|Setting saved.|🔞 Adult-site downloads are disabled in this group to keep explicit content from appearing without warning.|See why we made this decision.|I couldn't delete the message. Check whether the bot has permission to delete messages.",
    "es": "Descargas para adultos|Activar|Desactivar|Activadas|Desactivadas|Esta opción solo se aplica a este grupo.|Solo el propietario puede activarla. El propietario y los administradores pueden desactivarla.|Esta opción solo está disponible en grupos.|No pude verificar tus permisos.|Solo el propietario y los administradores pueden abrir este menú.|Solo el propietario del grupo puede activar las descargas para adultos.|No pude cargar o guardar la configuración.|Configuración guardada.|🔞 Las descargas de sitios para adultos están desactivadas en este grupo para evitar que aparezca contenido explícito sin aviso.|Consulta por qué tomamos esta decisión.|No pude borrar el mensaje. Comprueben si el bot tiene permiso para borrar mensajes.",
    "de": "Downloads von Erwachseneninhalten|Aktivieren|Deaktivieren|Aktiviert|Deaktiviert|Diese Einstellung gilt nur für diese Gruppe.|Nur der Gruppeninhaber kann sie aktivieren. Der Gruppeninhaber und Admins können sie deaktivieren.|Diese Option gibt es nur in Gruppen.|Ich konnte deine Berechtigungen nicht prüfen.|Nur der Gruppeninhaber und Admins können dieses Menü öffnen.|Nur der Gruppeninhaber kann diese Downloads aktivieren.|Ich konnte die Einstellung nicht laden oder speichern.|Einstellung gespeichert.|🔞 Downloads von Seiten für Erwachsene sind in dieser Gruppe deaktiviert, damit explizite Inhalte nicht unvermittelt erscheinen.|Hier erfährst du, warum wir uns so entschieden haben.|Ich konnte die Nachricht nicht löschen. Prüft, ob der Bot Nachrichten löschen darf.",
    "ar": "تنزيلات محتوى البالغين|تفعيل|تعطيل|مفعّلة|معطّلة|يسري هذا الإعداد على هذه المجموعة فقط.|يمكن للمالك وحده التفعيل، ويمكن للمالك والمشرفين التعطيل.|هذا الخيار متاح في المجموعات فقط.|تعذّر التحقق من صلاحياتك.|لا يمكن فتح هذه القائمة إلا لمالك المجموعة والمشرفين.|يمكن لمالك المجموعة وحده تفعيل تنزيلات محتوى البالغين.|تعذّر تحميل الإعداد أو حفظه.|تم حفظ الإعداد.|🔞 تنزيلات مواقع البالغين معطّلة في هذه المجموعة لتجنّب ظهور محتوى صريح من دون تنبيه.|اطّلع هنا على سبب اتخاذ هذا القرار.|تعذّر حذف الرسالة. تحقّقوا من أن البوت يملك صلاحية حذف الرسائل.",
    "it": "Download per adulti|Attiva|Disattiva|Attivati|Disattivati|Questa impostazione vale solo per questo gruppo.|Solo il proprietario può attivarla. Il proprietario e gli amministratori possono disattivarla.|Questa opzione è disponibile solo nei gruppi.|Non ho potuto verificare i tuoi permessi.|Solo il proprietario e gli amministratori possono aprire questo menu.|Solo il proprietario del gruppo può attivare i download per adulti.|Non ho potuto caricare o salvare l’impostazione.|Impostazione salvata.|🔞 I download da siti per adulti sono disattivati in questo gruppo per evitare che compaiano contenuti espliciti senza preavviso.|Scopri perché abbiamo preso questa decisione.|Non ho potuto eliminare il messaggio. Verificate che il bot abbia il permesso di eliminare i messaggi."
}
_KEYS = "label enable disable enabled disabled scope policy group_only verify admin owner db_error saved notice link delete_error".split()

def strings(locale):
    code = str(locale or "pt").lower().replace("_", "-").split("-", 1)[0]
    seq = _STRINGS.get(code, _STRINGS["en"]).split("|")
    return dict(zip(_KEYS, seq, strict=True))

async def group_locale(chat_id, fallback="pt"):
    try:
        from app_context import db
        row = await db.get_user_info(user_id=chat_id)
        return getattr(row, "language", None) or fallback
    except Exception:
        return fallback

_GROUP_LABEL = dict(pt="Grupo", en="Group", es="Grupo", de="Gruppe", ar="المجموعة", it="Gruppo")

def ephemeral_params(user_id):
    from aiogram.types import EphemeralMessageParameters
    return EphemeralMessageParameters(receiver_user_id=user_id)

def recent(cache, key, window):
    now = time.monotonic()
    if len(cache) > 2048:
        for k, until in list(cache.items()):
            if until <= now:
                cache.pop(k, None)
    if cache.get(key, 0) > now:
        return True
    cache[key] = now + window
    return False

def notice_text(locale, deleted):
    w = strings(locale)
    label = escape(w["label"])
    status = escape(w["disabled"].lower())
    reason = escape(w["notice"].removeprefix("🔞 "))
    body = (f"🔞 <b>{label}: {status}</b>\n\n"
            f"{reason}\n\n{escape(w['policy'])}\n"
            f"<code>/settings</code> → <b>{label}</b>")
    if not deleted:
        body += "\n\n⚠️ " + escape(w["delete_error"])
    return body + f'\n\n📰 <a href="{INFO_URL}">{escape(w["link"])}</a>'

def settings_keyboard(keyboard, chat_type, locale='pt'):
    if chat_type not in {"group", "supergroup"}:
        return keyboard
    from aiogram.types import InlineKeyboardButton
    row = [InlineKeyboardButton(text="🔞 " + strings(locale)["label"], callback_data="gadult:open")]
    return keyboard.model_copy(update={"inline_keyboard": [*keyboard.inline_keyboard, row]})

def panel(enabled, owner, w):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    rows = []
    if enabled or owner:
        rows.append([InlineKeyboardButton(
            text=w["disable"] if enabled else w["enable"],
            callback_data="gadult:off" if enabled else "gadult:on",
        )])
    rows.append([InlineKeyboardButton(text="‹ " + w["back"], callback_data="back_to_settings")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

async def configure(bot, cb):
    fallback = getattr(cb.from_user, "language_code", None) or "pt"
    if not in_group(cb.message) or not bot:
        return await cb.answer(strings(fallback)["group_only"], show_alert=True)
    chat_id = cb.message.chat.id
    locale = await group_locale(chat_id, fallback)
    w = strings(locale)
    code = str(locale).lower().replace("_", "-").split("-", 1)[0]
    labels = {
        "pt": ("Voltar", "Não consegui abrir o painel. Envie /settings de novo."),
        "en": ("Back", "I couldn't open the panel. Send /settings again."),
        "es": ("Volver", "No pude abrir el menú. Envía /settings de nuevo."),
        "de": ("Zurück", "Das Menü konnte nicht geöffnet werden. Sende /settings erneut."),
        "ar": ("رجوع", "تعذّر فتح القائمة. أرسل ‎/settings‎ مرة أخرى."),
        "it": ("Indietro", "Non ho potuto aprire il pannello. Invia di nuovo /settings."),
    }
    w["back"], w["edit_failed"] = labels.get(code, labels["en"])
    try:
        member = await bot.get_chat_member(chat_id, cb.from_user.id)
    except Exception:
        return await cb.answer(w["verify"], show_alert=True)
    if member.status not in {"creator", "administrator"}:
        return await cb.answer(w["admin"], show_alert=True)
    owner = member.status == "creator"
    action = cb.data.split(":", 1)[1]
    if action == "on" and not owner:
        return await cb.answer(w["owner"], show_alert=True)
    if action not in {"open", "on", "off"}:
        return await cb.answer()
    try:
        enabled = preference(chat_id, None if action == "open" else action == "on")
    except sqlite3.Error:
        return await cb.answer(w["db_error"], show_alert=True)
    label = escape(w["label"])
    state = escape(w["enabled" if enabled else "disabled"].lower())
    text = f"🔞 <b>{label}: {state}</b>\n\n{escape(w['scope'])}\n{escape(w['policy'])}"
    try:
        await cb.message.edit_text(text, reply_markup=panel(enabled, owner, w), parse_mode="HTML")
    except Exception as exc:
        if "message is not modified" not in str(exc).lower():
            return await cb.answer(w["saved"] if action != "open" else w["edit_failed"], show_alert=True)
    await cb.answer(w["saved"] if action != "open" else None)

_MODERATION_ADMIN_COPY = {
  "pt": [
    "Alerta de moderação",
    "Você recebeu este alerta porque faz parte da administração do grupo.",
    "Um link de site adulto foi bloqueado. A mensagem original foi apagada.",
    "Um link de site adulto foi bloqueado, mas o bot não conseguiu apagar a mensagem original. Confira a permissão para excluir mensagens."
  ],
  "en": [
    "Moderation alert",
    "You received this alert because you help manage this group.",
    "An adult-site link was blocked. The original message was deleted.",
    "An adult-site link was blocked, but the bot couldn't delete the original message. Check its permission to delete messages."
  ],
  "es": [
    "Alerta de moderación",
    "Recibiste esta alerta porque administras este grupo.",
    "Se bloqueó un enlace a un sitio para adultos. Se eliminó el mensaje original.",
    "Se bloqueó un enlace a un sitio para adultos, pero el bot no pudo eliminar el mensaje original. Revisa su permiso para borrar mensajes."
  ],
  "de": [
    "Moderationshinweis",
    "Du erhältst diesen Hinweis, weil du diese Gruppe verwaltest.",
    "Ein Link zu einer Seite für Erwachsene wurde blockiert. Die ursprüngliche Nachricht wurde gelöscht.",
    "Ein Link zu einer Seite für Erwachsene wurde blockiert, aber der Bot konnte die ursprüngliche Nachricht nicht löschen. Prüfe seine Berechtigung zum Löschen von Nachrichten."
  ],
  "ar": [
    "تنبيه إدارة المجموعة",
    "وصلك هذا التنبيه لأنك من فريق إدارة المجموعة.",
    "تم حظر رابط لموقع للبالغين وحذف الرسالة الأصلية.",
    "تم حظر رابط لموقع للبالغين، لكن تعذّر حذف الرسالة الأصلية. تحقّق من صلاحية البوت لحذف الرسائل."
  ],
  "it": [
    "Avviso di moderazione",
    "Hai ricevuto questo avviso perché fai parte dell’amministrazione del gruppo.",
    "Un link a un sito per adulti è stato bloccato. Il messaggio originale è stato eliminato.",
    "Un link a un sito per adulti è stato bloccato, ma il bot non ha potuto eliminare il messaggio originale. Verifica che possa eliminare messaggi."
  ]
}

def moderation_admin_text(locale, title, deleted):
    code = str(locale or "pt").lower().replace("_", "-").split("-", 1)[0]
    heading, reason, removed, not_removed = _MODERATION_ADMIN_COPY.get(code, _MODERATION_ADMIN_COPY["en"])
    w = strings(locale)
    label = _GROUP_LABEL.get(code, "Group")
    return (
        f"🛡 <b>{escape(heading)}</b>\n"
        f"<b>{escape(label)}:</b> {escape(title)}\n\n"
        f"{escape(removed if deleted else not_removed)}\n\n"
        f"{escape(reason)}\n"
        f"<code>/settings</code> → <b>{escape(w['label'])}</b>\n\n"
        f'📰 <a href="{INFO_URL}">{escape(w["link"])}</a>'
    )


_SENDER_TEXT = {
    "pt": ("Remetente", "Abrir perfil", "Abrir canal", "Telegram não informou o usuário."),
    "en": ("Sender", "Open profile", "Open channel", "Telegram did not disclose the user."),
    "es": ("Remitente", "Abrir perfil", "Abrir canal", "Telegram no indicó quién lo envió."),
    "de": ("Absender", "Profil öffnen", "Kanal öffnen", "Telegram hat den Nutzer nicht angezeigt."),
    "ar": ("المرسل", "فتح الملف الشخصي", "فتح القناة", "لم يكشف تيليجرام هوية المستخدم."),
    "it": ("Mittente", "Apri profilo", "Apri canale", "Telegram non ha indicato l’utente."),
}

def moderation_sender(msg, locale):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    code = str(locale or "pt").lower().replace("_", "-").split("-", 1)[0]
    label, profile, channel, unidentified = _SENDER_TEXT.get(code, _SENDER_TEXT["en"])
    sender_chat = getattr(msg, "sender_chat", None)
    actor = getattr(msg, "from_user", None)
    who = sender_chat or actor
    if not who or (not sender_chat and getattr(who, "is_bot", False)):
        return f"<b>{label}:</b> {escape(unidentified)}", None
    uid = int(who.id)
    username = getattr(who, "username", None) or ""
    if not re.fullmatch(r"[A-Za-z0-9_]{1,32}", username):
        username = ""
    name = getattr(who, "title", None) or getattr(who, "full_name", None) or str(uid)
    suffix = f" (@{username})" if username else ""
    block = f"<b>{label}:</b> {escape(name)}{suffix}\n<b>ID:</b> <code>{uid}</code>"
    url = None
    if sender_chat:
        block += "\n" + escape(unidentified)
        if username and getattr(sender_chat, "type", None) == "channel":
            url = f"https://t.me/{username}"
    else:
        url = f"https://t.me/{username}" if username else f"tg://user?id={uid}"
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=channel if sender_chat else profile, url=url)
    ]]) if url else None
    return block, markup

async def moderate(bot, msg):
    if not bot or getattr(msg, "is_automatic_forward", False):
        return
    chat_id = msg.chat.id
    try:
        deleted = bool(await bot.delete_message(chat_id, msg.message_id))
    except Exception:
        deleted = False

    locale = await group_locale(chat_id, "pt")
    author = getattr(msg, "from_user", None)
    if author and not author.is_bot and not getattr(msg, "sender_chat", None):
        if not recent(_authors, (chat_id, author.id), 10):
            try:
                topic = {"message_thread_id": msg.message_thread_id} if getattr(msg, "is_topic_message", False) else {}
                await bot.send_message(chat_id, notice_text(locale, deleted), parse_mode="HTML",
                                       disable_web_page_preview=True, **topic,
                                       ephemeral_message_parameters=ephemeral_params(author.id))
            except Exception as exc:
                _log.warning("Group moderation ephemeral notice failed: %s", type(exc).__name__)

    if recent(_recent, chat_id, _NOTICE_INTERVAL):
        return
    try:
        members = await bot.get_chat_administrators(chat_id)
    except Exception as exc:
        _log.warning("Group moderation administrator lookup failed: %s", type(exc).__name__)
        return

    title = getattr(msg.chat, "title", None) or str(chat_id)
    seen = set()
    for member in members:
        user = member.user
        if member.status not in {"creator", "administrator"} or user.is_bot or user.id in seen:
            continue
        seen.add(user.id)
        body = moderation_admin_text(locale, title, deleted)
        try:
            actor_info, markup = moderation_sender(msg, locale)
            top, spacer, rest = body.partition("\n\n")
            alert = top + "\n\n" + actor_info + (spacer + rest if spacer else "")
            await bot.send_message(user.id, alert, parse_mode="HTML",
                                   disable_web_page_preview=True, reply_markup=markup)
        except Exception as exc:
            # A private chat may not be open. Never fall back to a public notice.
            _log.info("Group moderation administrator DM unavailable: %s", type(exc).__name__)

class GroupAdultGuard:
    async def __call__(self, handler, event, data):
        cb = getattr(event, "callback_query", None)
        bot = data.get("bot")
        payload = (getattr(cb, "data", None) or "")
        if payload.startswith("gadult:"):
            return await configure(bot, cb)
        fields = ("message", "edited_message", "business_message", "edited_business_message")
        for name in fields:
            msg = getattr(event, name, None)
            if in_group(msg) and should_block(type("Event", (), {"message": msg})()):
                try:
                    allowed = preference(msg.chat.id)
                except sqlite3.Error:
                    allowed = False
                if not allowed:
                    await moderate(bot, msg)
                    return None
        if in_group(getattr(cb, "message", None)) and payload.startswith(("xv:", "ph:", "ep:")):
            try:
                allowed = preference(cb.message.chat.id)
            except sqlite3.Error:
                allowed = False
            if not allowed:
                w = strings(await group_locale(cb.message.chat.id))
                return await cb.answer(w["notice"], show_alert=True)
        return await handler(event, data)
