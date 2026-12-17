# -*- coding: utf-8 -*-
"""
بوت تيليجرام تعليمي: تمارين أساسيات Java (بدون OOP)
- python-telegram-bot v21 + SQLite + Anthropic (مخرجات JSON منظمة)
- الطلاب: قائمة مسموحة (Whitelist) أو رمز انضمام.  المشرف: ADMIN_USER_ID.
"""
import os, json, re, html, secrets, sqlite3, logging
from functools import wraps
from dotenv import load_dotenv
from anthropic import AsyncAnthropic
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup as Kb
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler,
                          MessageHandler, ContextTypes, filters)

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("javabot")

# ───────────────────────── الإعدادات (من .env) ─────────────────────────
BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ["ADMIN_USER_ID"])
DB_PATH = os.getenv("DB_PATH", "bot.db")
LLM_MODEL = os.getenv("LLM_MODEL", "claude-sonnet-5-5")   # قابل للتعديل
llm = AsyncAnthropic()  # يقرأ ANTHROPIC_API_KEY تلقائياً

# ───────────────────────── الثوابت التعليمية ─────────────────────────
TOPICS = {
    "t1": "بنية البرنامج والمتغيرات وأنواع البيانات",
    "t2": "المعاملات (Operators)",
    "t3": "الإدخال والإخراج (Scanner/printf)",
    "t4": "الجمل الشرطية (if/switch)",
    "t5": "الحلقات التكرارية",
    "t6": "المصفوفات 1D و 2D",
    "t7": "الدوال الثابتة (static methods)",
    "t8": "النصوص (String) الأساسية",
}
TOPIC_HINTS = {
    "t1": "program structure (main method), variables, primitive data types, casting, constants",
    "t2": "arithmetic/logical/relational/assignment operators and operator precedence, integer division, %",
    "t3": "Scanner input (nextInt, nextLine pitfalls) and System.out.print/println/printf formatting",
    "t4": "if / else if / else and switch (with break and fall-through)",
    "t5": "for, while, do-while, break, continue, nested loops",
    "t6": "1D and 2D arrays: traversal, sum/max/min, search, simple sorting, row/column operations",
    "t7": "static methods in the same class: parameters, return values, overloading is NOT allowed, recursion is allowed only simple",
    "t8": "String basics: length, charAt, substring, equals, indexOf, toUpperCase, split, concatenation",
}
DIFFS = {"easy": "سهل", "medium": "متوسط", "applied": "تطبيقي"}
QTYPES = {"mcq": "اختيار من متعدد", "trace": "تتبع المخرجات",
          "bug": "اكتشاف الخطأ", "code": "كتابة كود"}
LETTERS = "ABCDE"

# ───────────────────────── قاعدة البيانات ─────────────────────────
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row

SCHEMA = """
CREATE TABLE IF NOT EXISTS students(
  user_id INTEGER PRIMARY KEY, name TEXT, username TEXT,
  active INTEGER DEFAULT 1, joined_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS questions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  topic TEXT, difficulty TEXT, qtype TEXT,
  text TEXT, code TEXT DEFAULT '', options TEXT DEFAULT '[]',
  answer TEXT, explanation TEXT,
  status TEXT DEFAULT 'draft',      -- draft | approved
  source TEXT DEFAULT 'ai',         -- ai | manual
  created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS attempts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, question_id INTEGER,
  answer TEXT, is_correct INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
"""

def q(sql, args=()):
    return db.execute(sql, args).fetchall()

def ex(sql, args=()):
    cur = db.execute(sql, args); db.commit(); return cur.lastrowid

def get_setting(k, default=None):
    r = q("SELECT value FROM settings WHERE key=?", (k,))
    return r[0]["value"] if r else default

def set_setting(k, v):
    ex("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))

def init_db():
    db.executescript(SCHEMA)
    if get_setting("join_code") is None:
        set_setting("join_code", os.getenv("JOIN_CODE") or secrets.token_hex(3).upper())
    if get_setting("approval") is None:
        set_setting("approval", "on")          # وضع الاعتماد مفعّل افتراضياً
    if get_setting("topics") is None:
        set_setting("topics", json.dumps(list(TOPICS)))

def enabled_topics():
    return [t for t in json.loads(get_setting("topics")) if t in TOPICS]

def get_q(qid):
    r = q("SELECT * FROM questions WHERE id=?", (qid,))
    return r[0] if r else None

# ───────────────────────── الصلاحيات ─────────────────────────
def is_admin(uid): return uid == ADMIN_ID

def is_student(uid):
    if is_admin(uid): return True
    return bool(q("SELECT 1 FROM students WHERE user_id=? AND active=1", (uid,)))

async def deny(update: Update):
    await show(update, "عذراً 🙏 هذا البوت مخصص لطلاب الدورة فقط.\n"
                       "إن كان لديك رمز انضمام أرسل: <code>/join الرمز</code>")

def student_only(fn):
    @wraps(fn)
    async def w(update, ctx):
        if not is_student(update.effective_user.id):
            return await deny(update)
        return await fn(update, ctx)
    return w

def admin_only(fn):
    @wraps(fn)
    async def w(update, ctx):
        if not is_admin(update.effective_user.id):
            return await show(update, "⛔ هذا الأمر للمشرف فقط.")
        return await fn(update, ctx)
    return w

# ───────────────────────── أدوات العرض ─────────────────────────
esc = lambda s: html.escape(str(s or ""))
def B(text, data): return InlineKeyboardButton(text, callback_data=data)

async def show(update: Update, text, kb=None):
    """يعدّل رسالة الأزرار إن وُجدت، وإلا يرسل رسالة جديدة."""
    cq = update.callback_query
    if cq:
        try:
            return await cq.edit_message_text(text=text, reply_markup=kb, parse_mode=ParseMode.HTML)
        except BadRequest as e:
            if "not modified" in str(e).lower(): return
        return await cq.message.chat.send_message(text=text, reply_markup=kb, parse_mode=ParseMode.HTML)
    return await update.effective_message.reply_text(text=text, reply_markup=kb, parse_mode=ParseMode.HTML)

def render_q(r, with_answer=False):
    t = (f"<b>[{esc(TOPICS.get(r['topic'], r['topic']))} · {DIFFS[r['difficulty']]} · "
         f"{QTYPES[r['qtype']]}]</b>\n\n{esc(r['text'])}")
    if r["code"]:
        t += f"\n\n<pre>{esc(r['code'])}</pre>"
    for i, o in enumerate(json.loads(r["options"] or "[]")):
        t += f"\n{LETTERS[i]}) {esc(o)}"
    if with_answer:
        if r["qtype"] in ("trace", "code"):
            t += f"\n\n✅ <b>الإجابة:</b>\n<pre>{esc(r['answer'])}</pre>"
        else:
            t += f"\n\n✅ <b>الإجابة:</b> {esc(r['answer'])}"
        t += f"\n💡 <b>الشرح:</b> {esc(r['explanation'])}"
    return t

# ───────────────────────── توليد الأسئلة (LLM) ─────────────────────────
SYSTEM_PROMPT = """You are an expert Java instructor creating exercises for absolute beginners.
STRICT RULES:
- Cover ONLY the requested basics topic. NEVER use OOP concepts: no custom classes besides the single
  wrapper `public class Main`, no objects of custom classes, constructors, inheritance, interfaces,
  abstract classes, polymorphism, encapsulation, this/super, enums, records. Only static methods.
- Allowed `new`: Scanner, arrays, String.
- Student-facing text (text, options meaning, explanation) must be in simple, encouraging Arabic.
  Java code, identifiers and program output stay in English.
- The question must have exactly ONE unambiguous correct answer; verify any computed output carefully.
- Respond with ONE JSON object only. No markdown fences, no extra text."""

TYPE_SPEC = {
    "mcq": 'qtype mcq: "text" = question in Arabic; "code" = optional snippet (or ""); "options" = exactly 4 strings; "answer" = one letter A-D.',
    "trace": 'qtype trace: "text" asks what the program prints; "code" = full runnable snippet; "options" = []; "answer" = EXACT program output (use \\n for new lines).',
    "bug": 'qtype bug: "code" contains exactly one bug (compile error or logic error); "text" asks to find it; "options" = exactly 4 strings describing candidate bugs; "answer" = one letter A-D.',
    "code": 'qtype code: "text" = small task with clear input/output; "code" = ""; "options" = []; "answer" = a correct reference Java solution (short).',
}
OOP_RE = re.compile(
    r"\b(extends|implements|interface|abstract|super|this|private|protected|instanceof|enum|record)\b"
    r"|\bnew\s+(?!(?:Scanner|String|int|double|long|char|boolean|float|byte|short)\b)\w+")

def parse_json(t):
    t = t.strip(); s, e = t.find("{"), t.rfind("}")
    return json.loads(t[s:e + 1])

def validate(d, qtype):
    """يتحقق من صحة بنية السؤال ويمنع مفاهيم OOP. يرمي ValueError عند الفشل."""
    for k in ("text", "explanation", "answer"):
        if not isinstance(d.get(k), str) or not d[k].strip():
            raise ValueError(f"حقل ناقص: {k}")
    d["code"] = (d.get("code") or "").strip("\n")
    d["options"] = d.get("options") or []
    d["answer"] = d["answer"].strip()
    if qtype in ("mcq", "bug"):
        if len(d["options"]) != 4: raise ValueError("يجب 4 خيارات")
        d["answer"] = d["answer"].upper()
        if d["answer"] not in "ABCD" or len(d["answer"]) != 1: raise ValueError("الإجابة يجب أن تكون A-D")
    else:
        d["options"] = []
    if qtype in ("bug", "trace") and not d["code"]: raise ValueError("الكود مطلوب")
    blob = " ".join([d["text"], d["code"], d["answer"], d["explanation"], *map(str, d["options"])])
    if OOP_RE.search(blob) or len(re.findall(r"\bclass\b", d["code"] + " " + d["answer"])) > 1:
        raise ValueError("تم رصد مفهوم OOP")
    return d

async def generate_question(topic, diff, qtype):
    prompt = (f"Topic: {TOPIC_HINTS[topic]}\nDifficulty: {diff} "
              f"(easy=single concept, medium=combine 2 concepts, applied=small real-life problem)\n"
              f"{TYPE_SPEC[qtype]}\nJSON keys: text, code, options, answer, explanation.")
    for attempt in range(3):
        try:
            r = await llm.messages.create(model=LLM_MODEL, max_tokens=1500, system=SYSTEM_PROMPT,
                                          messages=[{"role": "user", "content": prompt}])
            return validate(parse_json(r.content[0].text), qtype)
        except Exception as e:
            log.warning("فشل توليد (محاولة %s): %s", attempt + 1, e)
    return None

async def generate_and_store(topic, diff, qtype, status="draft"):
    d = await generate_question(topic, diff, qtype)
    if not d: return None
    return ex("INSERT INTO questions(topic,difficulty,qtype,text,code,options,answer,explanation,status) "
              "VALUES(?,?,?,?,?,?,?,?,?)",
              (topic, diff, qtype, d["text"], d["code"], json.dumps(d["options"], ensure_ascii=False),
               d["answer"], d["explanation"], status))

async def grade_code(r, student_code):
    """تصحيح سؤال كتابة الكود عبر LLM مقارنةً بالحل المرجعي."""
    prompt = (f"Question:\n{r['text']}\n\nReference solution:\n{r['answer']}\n\nStudent answer:\n{student_code}\n\n"
              'Judge whether the student code is functionally correct for beginners (style differences are fine). '
              'Reply JSON only: {"correct": true|false, "feedback": "short, kind Arabic feedback"}')
    try:
        resp = await llm.messages.create(model=LLM_MODEL, max_tokens=500,
                                         system="You are a fair beginner Java grader. JSON only.",
                                         messages=[{"role": "user", "content": prompt}])
        j = parse_json(resp.content[0].text)
        return bool(j["correct"]), str(j.get("feedback", ""))
    except Exception as e:
        log.warning("فشل التصحيح: %s", e)
        return False, "تعذّر التصحيح الآلي الآن، قارن إجابتك بالحل النموذجي أدناه."

# ───────────────────────── أوامر عامة وأوامر الطالب ─────────────────────────
async def cmd_start(update, ctx):
    uid = update.effective_user.id
    if not is_student(uid): return await deny(update)
    name = esc(update.effective_user.first_name)
    txt = (f"أهلاً {name} 👋\nمرحباً بك في بوت تمارين <b>أساسيات Java</b>!\n"
           "اختر موضوعاً وابدأ التدريب، وكل إجابة تتعلّم منها 💪\n\n"
           "/practice – ابدأ تمريناً\n/progress – تقدّمي\n/help – المساعدة")
    if is_admin(uid): txt += "\n\n🛠 أنت المشرف: /admin"
    await show(update, txt)

async def cmd_help(update, ctx):
    await cmd_start(update, ctx)

async def cmd_join(update, ctx):
    u = update.effective_user
    if is_student(u.id): return await show(update, "أنت مسجّل بالفعل ✅ استخدم /practice")
    code = (ctx.args[0] if ctx.args else "").strip().upper()
    if code and code == (get_setting("join_code") or "").upper():
        ex("INSERT INTO students(user_id,name,username,active) VALUES(?,?,?,1) "
           "ON CONFLICT(user_id) DO UPDATE SET active=1,name=excluded.name,username=excluded.username",
           (u.id, u.full_name, u.username))
        return await show(update, "تم تسجيلك بنجاح 🎉 ابدأ بـ /practice")
    await show(update, "الرمز غير صحيح. تأكد منه مع مدرّسك.")

@student_only
async def cmd_practice(update, ctx):
    ctx.user_data.pop("awaiting", None)
    await practice_menu(update)

async def practice_menu(update):
    topics = enabled_topics()
    if not topics: return await show(update, "لا توجد مواضيع مفعّلة حالياً.")
    kb = Kb([[B(TOPICS[t], f"p:t:{t}")] for t in topics])
    await show(update, "📚 اختر الموضوع:", kb)

@student_only
async def cmd_progress(update, ctx):
    uid = update.effective_user.id
    rows = q("""SELECT qu.topic t, COUNT(*) n, SUM(a.is_correct) c FROM attempts a
                JOIN questions qu ON qu.id=a.question_id WHERE a.user_id=? GROUP BY qu.topic""", (uid,))
    if not rows: return await show(update, "لم تحلّ أي تمرين بعد. ابدأ بـ /practice 🚀")
    out = ["📊 <b>تقدّمك:</b>\n"]
    for r in rows:
        pct = round(100 * (r["c"] or 0) / r["n"])
        out.append(f"{esc(TOPICS.get(r['t'], r['t']))}\n{'█' * (pct // 10)}{'░' * (10 - pct // 10)} {pct}% ({r['c'] or 0}/{r['n']})\n")
    await show(update, "\n".join(out))

async def serve_question(ctx, chat_id, uid, topic, diff, qtype):
    """يختار سؤالاً معتمداً لم يحلّه الطالب، أو يولّد واحداً حسب وضع الاعتماد."""
    base = "SELECT * FROM questions WHERE status='approved' AND topic=? AND difficulty=? AND qtype=?"
    rows = q(base + " AND id NOT IN (SELECT question_id FROM attempts WHERE user_id=?) ORDER BY RANDOM() LIMIT 1",
             (topic, diff, qtype, uid)) or q(base + " ORDER BY RANDOM() LIMIT 1", (topic, diff, qtype))
    if not rows:
        if get_setting("approval") == "on":
            if not q("SELECT 1 FROM questions WHERE status='draft' AND topic=? AND difficulty=? AND qtype=?",
                     (topic, diff, qtype)):
                qid = await generate_and_store(topic, diff, qtype, "draft")
                if qid: await notify_admin(ctx, qid)
            return await ctx.bot.send_message(chat_id, "لا توجد أسئلة معتمدة لهذا الاختيار بعد 🙏\n"
                                              "أبلغنا المدرّس وسيوفّرها قريباً. جرّب اختياراً آخر /practice")
        await ctx.bot.send_message(chat_id, "⏳ لحظة، أجهّز لك سؤالاً جديداً...")
        qid = await generate_and_store(topic, diff, qtype, "approved")
        if not qid: return await ctx.bot.send_message(chat_id, "تعذّر توليد سؤال الآن، حاول بعد قليل 🙏")
        rows = [get_q(qid)]
    r = rows[0]
    if r["qtype"] in ("mcq", "bug"):
        n = len(json.loads(r["options"]))
        kb = Kb([[B(LETTERS[i], f"ans:{r['id']}:{i}") for i in range(n)]])
        await ctx.bot.send_message(chat_id, render_q(r), reply_markup=kb, parse_mode=ParseMode.HTML)
    else:
        ctx.application.user_data[uid]["awaiting"] = r["id"]
        hint = ("اكتب المخرجات كما ستظهر تماماً 👇" if r["qtype"] == "trace" else "اكتب الكود في رسالة واحدة 👇")
        await ctx.bot.send_message(chat_id, render_q(r) + f"\n\n✍️ {hint}", parse_mode=ParseMode.HTML)

async def send_feedback(ctx, chat_id, r, correct, extra=""):
    head = "✅ <b>أحسنت! إجابة صحيحة 🎉</b>" if correct else "❌ <b>ليست صحيحة، لا بأس — الخطأ جزء من التعلّم 💪</b>"
    body = f"{head}\n{esc(extra)}\n\n"
    if r["qtype"] in ("trace", "code"):
        body += f"<b>الإجابة النموذجية:</b>\n<pre>{esc(r['answer'])}</pre>\n"
    else:
        body += f"<b>الإجابة الصحيحة:</b> {esc(r['answer'])}\n"
    body += f"💡 {esc(r['explanation'])}"
    kb = Kb([[B("➡️ سؤال آخر", f"p:y:{r['topic']}:{r['difficulty']}:{r['qtype']}")],
             [B("📚 المواضيع", "p:menu")]])
    await ctx.bot.send_message(chat_id, body, reply_markup=kb, parse_mode=ParseMode.HTML)

def squash(s): return re.sub(r"\s+", " ", s or "").strip()

# ───────────────────────── أوامر المشرف ─────────────────────────
def admin_menu_kb():
    pend = q("SELECT COUNT(*) n FROM questions WHERE status='draft'")[0]["n"]
    ap = "مفعّل ✅" if get_setting("approval") == "on" else "متوقف ⛔"
    return Kb([[B("➕ توليد سؤال", "a:gen"), B("✍️ إضافة يدوية", "a:addq")],
               [B(f"📝 بانتظار الاعتماد ({pend})", "a:pending"), B("🏦 بنك الأسئلة", "a:bank")],
               [B(f"وضع الاعتماد: {ap}", "a:approval"), B("📚 المواضيع", "a:topics")],
               [B("👥 الطلاب", "a:students"), B("🔑 رمز الانضمام", "a:code")]])

@admin_only
async def cmd_admin(update, ctx):
    await show(update, "🛠 <b>لوحة المشرف</b>", admin_menu_kb())

@admin_only
async def cmd_addstudent(update, ctx):
    if not ctx.args or not ctx.args[0].isdigit():
        return await show(update, "الاستخدام: <code>/addstudent 123456789 اسم الطالب</code>")
    uid, name = int(ctx.args[0]), " ".join(ctx.args[1:]) or None
    ex("INSERT INTO students(user_id,name,active) VALUES(?,?,1) ON CONFLICT(user_id) DO UPDATE SET active=1", (uid, name))
    await show(update, f"✅ أُضيف الطالب <code>{uid}</code>")

@admin_only
async def cmd_removestudent(update, ctx):
    if not ctx.args or not ctx.args[0].isdigit():
        return await show(update, "الاستخدام: <code>/removestudent 123456789</code>")
    ex("UPDATE students SET active=0 WHERE user_id=?", (int(ctx.args[0]),))
    await show(update, "🗑 تمت إزالة الطالب.")

@admin_only
async def cmd_setcode(update, ctx):
    code = (ctx.args[0].upper() if ctx.args else secrets.token_hex(3).upper())
    set_setting("join_code", code)
    await show(update, f"🔑 رمز الانضمام الجديد: <code>{esc(code)}</code>")

@admin_only
async def cmd_cancel(update, ctx):
    for k in ("edit", "addq", "awaiting"): ctx.user_data.pop(k, None)
    await show(update, "تم الإلغاء.")

async def notify_admin(ctx, qid):
    await ctx.bot.send_message(ADMIN_ID, f"🆕 سؤال #{qid} بانتظار مراجعتك",
                               reply_markup=Kb([[B("👁 مراجعة", f"q:{qid}")]]))

def admin_q_kb(r):
    i = r["id"]
    rows = [[B("✏️ النص", f"qe:{i}:text"), B("💻 الكود", f"qe:{i}:code")],
            [B("🔢 الخيارات", f"qe:{i}:options"), B("✔️ الإجابة", f"qe:{i}:answer")],
            [B("💡 الشرح", f"qe:{i}:explanation")],
            [B(("● " if r["difficulty"] == k else "") + v, f"qd:{i}:{k}") for k, v in DIFFS.items()],
            [B("🔄 إعادة توليد", f"qr:{i}")]]
    rows.append([B("⏸ إلغاء الاعتماد", f"qu:{i}")] if r["status"] == "approved" else [B("✅ اعتماد", f"qa:{i}")])
    rows.append([B("🗑 حذف", f"qx:{i}"), B("🔙 اللوحة", "a:menu")])
    return Kb(rows)

async def show_admin_q(update, ctx, qid, chat_id=None):
    r = get_q(qid)
    if not r: return await show(update, "السؤال غير موجود.")
    st = "✅ معتمد" if r["status"] == "approved" else "📝 مسودة"
    txt = f"<b>#{qid}</b> — {st} ({r['source']})\n\n{render_q(r, True)}"
    if chat_id: return await ctx.bot.send_message(chat_id, txt, reply_markup=admin_q_kb(r), parse_mode=ParseMode.HTML)
    await show(update, txt, admin_q_kb(r))

def q_list_kb(rows):
    kb = [[B(f"#{r['id']} · {TOPICS[r['topic']][:24]} · {DIFFS[r['difficulty']]}", f"q:{r['id']}")] for r in rows]
    kb.append([B("🔙 رجوع", "a:menu")])
    return Kb(kb)

EDIT_PROMPTS = {
    "text": "أرسل نص السؤال الجديد:",
    "code": "أرسل الكود الجديد (أو أرسل - لحذفه):",
    "options": "أرسل الخيارات، كل خيار في سطر (من 2 إلى 5):",
    "answer": "أرسل الإجابة الصحيحة (حرف A/B/C/D للاختيارات، أو النص الكامل للتتبع/الكود):",
    "explanation": "أرسل الشرح الجديد:",
}
ADDQ_TEMPLATE = ('{\n "topic": "t4",\n "difficulty": "easy",\n "qtype": "mcq",\n "text": "نص السؤال",\n'
                 ' "code": "",\n "options": ["أ","ب","ج","د"],\n "answer": "A",\n "explanation": "الشرح"\n}')

# ───────────────────────── معالج الأزرار ─────────────────────────
ADMIN_PREFIXES = {"a", "g", "q", "qe", "qd", "qa", "qu", "qx", "qxx", "qr", "tt"}

async def on_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    cq = update.callback_query
    uid = cq.from_user.id
    d = cq.data.split(":")
    k = d[0]
    if not is_student(uid):
        await cq.answer(); return await deny(update)
    if k in ADMIN_PREFIXES and not is_admin(uid):
        return await cq.answer("للمشرف فقط ⛔", show_alert=True)
    await cq.answer()
    chat_id = cq.message.chat.id

    # ── الطالب ──
    if k == "p":
        if d[1] == "menu": return await practice_menu(update)
        if d[1] == "t":
            kb = Kb([[B(v, f"p:d:{d[2]}:{x}")] for x, v in DIFFS.items()] + [[B("🔙", "p:menu")]])
            return await show(update, f"<b>{esc(TOPICS[d[2]])}</b>\nاختر المستوى:", kb)
        if d[1] == "d":
            kb = Kb([[B(v, f"p:y:{d[2]}:{d[3]}:{x}")] for x, v in QTYPES.items()] + [[B("🔙", f"p:t:{d[2]}")]])
            return await show(update, "اختر نوع التمرين:", kb)
        if d[1] == "y":
            ctx.user_data.pop("awaiting", None)
            return await serve_question(ctx, chat_id, uid, d[2], d[3], d[4])

    if k == "ans":
        r = get_q(int(d[1])); idx = int(d[2])
        try: await cq.edit_message_reply_markup(None)
        except BadRequest: pass
        correct = LETTERS[idx] == r["answer"]
        ex("INSERT INTO attempts(user_id,question_id,answer,is_correct) VALUES(?,?,?,?)",
           (uid, r["id"], LETTERS[idx], int(correct)))
        return await send_feedback(ctx, chat_id, r, correct, f"اخترت: {LETTERS[idx]}")

    # ── المشرف: اللوحة ──
    if k == "a":
        act = d[1]
        if act == "menu": return await show(update, "🛠 <b>لوحة المشرف</b>", admin_menu_kb())
        if act == "gen":
            return await show(update, "اختر موضوع التوليد:",
                              Kb([[B(v, f"g:t:{t}")] for t, v in TOPICS.items()] + [[B("🔙", "a:menu")]]))
        if act == "pending":
            rows = q("SELECT * FROM questions WHERE status='draft' ORDER BY id DESC LIMIT 15")
            return await show(update, "📝 المسودات:" if rows else "لا توجد مسودات 👌", q_list_kb(rows))
        if act == "bank":
            rows = q("SELECT * FROM questions WHERE status='approved' ORDER BY id DESC LIMIT 15")
            return await show(update, "🏦 آخر الأسئلة المعتمدة:" if rows else "البنك فارغ.", q_list_kb(rows))
        if act == "addq":
            ctx.user_data["addq"] = True
            return await show(update, "أرسل السؤال بصيغة JSON (انسخ القالب وعدّله):\n"
                                      f"<pre>{esc(ADDQ_TEMPLATE)}</pre>\nالمواضيع: t1..t8 | الصعوبة: easy/medium/applied | "
                                      "النوع: mcq/trace/bug/code\n/cancel للإلغاء")
        if act == "approval":
            set_setting("approval", "off" if get_setting("approval") == "on" else "on")
            return await show(update, "🛠 <b>لوحة المشرف</b>", admin_menu_kb())
        if act == "code":
            return await show(update, f"🔑 رمز الانضمام الحالي: <code>{esc(get_setting('join_code'))}</code>\n"
                                      "لتغييره: <code>/setcode CODE</code>", Kb([[B("🔙", "a:menu")]]))
        if act == "topics":
            on = enabled_topics()
            kb = Kb([[B(("✅ " if t in on else "⬜ ") + v, f"tt:{t}")] for t, v in TOPICS.items()] + [[B("🔙", "a:menu")]])
            return await show(update, "📚 تفعيل/إيقاف المواضيع:", kb)
        if act == "students":
            rows = q("""SELECT s.user_id,s.name,COUNT(a.id) n,COALESCE(SUM(a.is_correct),0) c FROM students s
                        LEFT JOIN attempts a ON a.user_id=s.user_id WHERE s.active=1 GROUP BY s.user_id""")
            txt = "👥 <b>الطلاب:</b>\n" + ("\n".join(
                f"• {esc(r['name'] or '-')} <code>{r['user_id']}</code> — {r['c']}/{r['n']} صحيحة" for r in rows) or "لا يوجد بعد")
            txt += "\n\n/addstudent ID الاسم\n/removestudent ID\n/setcode CODE"
            return await show(update, txt, Kb([[B("🔙", "a:menu")]]))

    if k == "tt":
        on = enabled_topics()
        on = [t for t in on if t != d[1]] if d[1] in on else on + [d[1]]
        set_setting("topics", json.dumps(on))
        kb = Kb([[B(("✅ " if t in on else "⬜ ") + v, f"tt:{t}")] for t, v in TOPICS.items()] + [[B("🔙", "a:menu")]])
        return await show(update, "📚 تفعيل/إيقاف المواضيع:", kb)

    # ── المشرف: توليد ──
    if k == "g":
        if d[1] == "t":
            kb = Kb([[B(v, f"g:d:{d[2]}:{x}")] for x, v in DIFFS.items()] + [[B("🔙", "a:gen")]])
            return await show(update, "اختر المستوى:", kb)
        if d[1] == "d":
            kb = Kb([[B(v, f"g:y:{d[2]}:{d[3]}:{x}")] for x, v in QTYPES.items()] + [[B("🔙", "a:gen")]])
            return await show(update, "اختر النوع:", kb)
        if d[1] == "y":
            await show(update, "⏳ جاري التوليد...")
            qid = await generate_and_store(d[2], d[3], d[4], "draft")
            if not qid: return await ctx.bot.send_message(chat_id, "تعذّر التوليد، أعد المحاولة.")
            return await show_admin_q(update, ctx, qid, chat_id)

    # ── المشرف: إدارة سؤال ──
    if k == "q": return await show_admin_q(update, ctx, int(d[1]))
    if k == "qe":
        ctx.user_data["edit"] = (int(d[1]), d[2])
        return await ctx.bot.send_message(chat_id, f"{EDIT_PROMPTS[d[2]]}\n(/cancel للإلغاء)")
    if k == "qd":
        ex("UPDATE questions SET difficulty=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (d[2], int(d[1])))
        return await show_admin_q(update, ctx, int(d[1]))
    if k in ("qa", "qu"):
        ex("UPDATE questions SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
           ("approved" if k == "qa" else "draft", int(d[1])))
        return await show_admin_q(update, ctx, int(d[1]))
    if k == "qx":
        kb = Kb([[B("⚠️ نعم، احذف", f"qxx:{d[1]}"), B("إلغاء", f"q:{d[1]}")]])
        return await show(update, f"هل تريد حذف السؤال #{d[1]} نهائياً؟", kb)
    if k == "qxx":
        ex("DELETE FROM attempts WHERE question_id=?", (int(d[1]),))
        ex("DELETE FROM questions WHERE id=?", (int(d[1]),))
        return await show(update, "🗑 تم الحذف.", Kb([[B("🔙 اللوحة", "a:menu")]]))
    if k == "qr":
        r = get_q(int(d[1]))
        await show(update, "⏳ جاري إعادة التوليد...")
        nd = await generate_question(r["topic"], r["difficulty"], r["qtype"])
        if not nd: return await ctx.bot.send_message(chat_id, "تعذّرت إعادة التوليد.")
        ex("UPDATE questions SET text=?,code=?,options=?,answer=?,explanation=?,status='draft',"
           "updated_at=CURRENT_TIMESTAMP WHERE id=?",
           (nd["text"], nd["code"], json.dumps(nd["options"], ensure_ascii=False), nd["answer"], nd["explanation"], r["id"]))
        return await show_admin_q(update, ctx, r["id"], chat_id)

# ───────────────────────── معالج الرسائل النصية ─────────────────────────
async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_student(uid): return await deny(update)
    text = update.effective_message.text
    ud = ctx.user_data

    # 1) المشرف يعدّل حقلاً
    if is_admin(uid) and "edit" in ud:
        qid, field = ud.pop("edit")
        r = get_q(qid)
        if not r: return await show(update, "السؤال غير موجود.")
        val = text.strip()
        if field == "code" and val == "-": val = ""
        if field == "options":
            opts = [l.strip() for l in text.splitlines() if l.strip()]
            if not 2 <= len(opts) <= 5:
                ud["edit"] = (qid, field)
                return await show(update, "يجب أن يكون عدد الخيارات بين 2 و 5. أعد الإرسال:")
            val = json.dumps(opts, ensure_ascii=False)
        if field == "answer" and r["qtype"] in ("mcq", "bug"):
            val = val.upper()
            n = len(json.loads(r["options"]))
            if len(val) != 1 or val not in LETTERS[:n]:
                ud["edit"] = (qid, field)
                return await show(update, f"أرسل حرفاً من {', '.join(LETTERS[:n])}:")
        ex(f"UPDATE questions SET {field}=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (val, qid))
        await show(update, "💾 تم الحفظ.")
        return await show_admin_q(update, ctx, qid, update.effective_chat.id)

    # 2) المشرف يضيف سؤالاً يدوياً
    if is_admin(uid) and ud.get("addq"):
        try:
            d = json.loads(text.strip().strip("`"))
            assert d["topic"] in TOPICS and d["difficulty"] in DIFFS and d["qtype"] in QTYPES
            v = validate(d, d["qtype"])
        except Exception as e:
            return await show(update, f"❌ صيغة غير صحيحة: {esc(e)}\nأعد الإرسال أو /cancel")
        ud.pop("addq")
        qid = ex("INSERT INTO questions(topic,difficulty,qtype,text,code,options,answer,explanation,status,source) "
                 "VALUES(?,?,?,?,?,?,?,?,'approved','manual')",
                 (d["topic"], d["difficulty"], d["qtype"], v["text"], v["code"],
                  json.dumps(v["options"], ensure_ascii=False), v["answer"], v["explanation"]))
        return await show_admin_q(update, ctx, qid, update.effective_chat.id)

    # 3) الطالب يجيب على سؤال نصي (تتبع/كود)
    if "awaiting" in ud:
        r = get_q(ud.pop("awaiting"))
        if not r: return
        chat_id = update.effective_chat.id
        if r["qtype"] == "trace":
            correct, extra = squash(text) == squash(r["answer"]), ""
        else:
            await ctx.bot.send_chat_action(chat_id, "typing")
            correct, extra = await grade_code(r, text)
        ex("INSERT INTO attempts(user_id,question_id,answer,is_correct) VALUES(?,?,?,?)",
           (uid, r["id"], text[:2000], int(correct)))
        return await send_feedback(ctx, chat_id, r, correct, extra)

    await show(update, "لبدء تمرين أرسل /practice 🚀")

# ───────────────────────── التشغيل ─────────────────────────
def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    for name, fn in [("start", cmd_start), ("help", cmd_help), ("join", cmd_join),
                     ("practice", cmd_practice), ("progress", cmd_progress),
                     ("admin", cmd_admin), ("addstudent", cmd_addstudent),
                     ("removestudent", cmd_removestudent), ("setcode", cmd_setcode),
                     ("cancel", cmd_cancel)]:
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(on_cb))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    log.info("البوت يعمل...")
    app.run_polling()

if __name__ == "__main__":
    main()
