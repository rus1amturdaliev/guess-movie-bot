import os
import json
import random
import re
import time
import threading
import functools
import requests
import telebot
from urllib.parse import quote
from telebot import types
from dotenv import load_dotenv

load_dotenv()
bot = telebot.TeleBot(os.getenv("BOT_TOKEN"))
TMDB_KEY = os.getenv("TMDB_API_KEY")
IMG = "https://image.tmdb.org/t/p/w780"
POSTER = "https://image.tmdb.org/t/p/w500"
POSTER_SMALL = "https://image.tmdb.org/t/p/w185"

games = {}
cache = {}

# ---------- Хранилище (избранное и история) ----------

DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
lock = threading.Lock()


def load_data():
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


data = load_data()


def save_data():
    with lock:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)


def user(uid):
    return data.setdefault(str(uid), {"fav": {}, "hist": []})


# ---------- Помощники ----------

def tmdb(path, **params):
    params.setdefault("language", "ru-RU")
    params["api_key"] = TMDB_KEY
    r = requests.get("https://api.themoviedb.org/3" + path, params=params, timeout=10)
    r.raise_for_status()
    return r.json()


def safe_cb(fn):
    @functools.wraps(fn)
    def wrapper(call):
        try:
            fn(call)
        except Exception as e:
            print("Ошибка:", e)
            try:
                bot.answer_callback_query(call.id, "Не получилось, попробуй ещё раз.")
            except Exception:
                pass
    return wrapper


def safe_msg(fn):
    @functools.wraps(fn)
    def wrapper(message):
        try:
            fn(message)
        except Exception as e:
            print("Ошибка:", e)
            try:
                bot.send_message(message.chat.id, "Не получилось, попробуй позже.")
            except Exception:
                pass
    return wrapper


def main_menu():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    kb.add(
        "🔍 Поиск", "🕘 История",
        "⭐ Избранное", "📂 Подборки",
        "🎛 Фильтр", "🎮 Играть",
    )
    kb.add("💡 Инструкция")
    return kb


def list_markup(movies, limit=10):
    markup = types.InlineKeyboardMarkup(row_width=1)
    for m in movies[:limit]:
        year = (m.get("release_date") or "")[:4]
        title = m.get("title") or "Без названия"
        label = f"{title} ({year})" if year else title
        markup.add(types.InlineKeyboardButton(label[:60], callback_data=f"m:{m['id']}"))
    return markup


def show_list(chat_id, title, movies):
    if not movies:
        bot.send_message(chat_id, "Ничего не нашёл 😕")
        return
    bot.send_message(chat_id, title, reply_markup=list_markup(movies))


# ---------- Карточка фильма ----------

def get_movie(mid):
    return tmdb(f"/movie/{mid}", append_to_response="videos", include_video_language="ru,en,null")


def trailer_url(d):
    for v in d.get("videos", {}).get("results", []):
        if v.get("site") == "YouTube" and v.get("type") == "Trailer":
            return "https://www.youtube.com/watch?v=" + v["key"]
    return "https://www.youtube.com/results?search_query=" + quote((d.get("title") or "") + " трейлер")


def movie_markup(uid, d):
    mid = d["id"]
    is_fav = str(mid) in user(uid)["fav"]
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(
        "❌ Убрать из избранного" if is_fav else "⭐ В избранное",
        callback_data=f"f:{mid}",
    ))
    markup.row(
        types.InlineKeyboardButton("🎬 Трейлер", url=trailer_url(d)),
        types.InlineKeyboardButton("📺 Где посмотреть", callback_data=f"w:{mid}"),
    )
    markup.add(types.InlineKeyboardButton("🎞 Похожие", callback_data=f"s:{mid}"))
    return markup


def card_text(d):
    year = (d.get("release_date") or "")[:4] or "—"
    rating = d.get("vote_average") or 0
    genres = ", ".join(g["name"] for g in d.get("genres", [])) or "—"
    runtime = d.get("runtime")
    rt = f"{runtime} мин" if runtime else "—"
    overview = d.get("overview") or "Описания пока нет."
    text = (
        f"🎬 {d['title']} ({year})\n"
        f"⭐ {rating:.1f}/10 | ⏱ {rt}\n"
        f"🎭 {genres}\n\n{overview}"
    )
    if len(text) > 1000:
        text = text[:1000] + "…"
    return text


def send_movie(chat_id, uid, mid):
    d = get_movie(mid)
    text = card_text(d)
    markup = movie_markup(uid, d)
    if d.get("poster_path"):
        bot.send_photo(chat_id, POSTER + d["poster_path"], caption=text, reply_markup=markup)
    else:
        bot.send_message(chat_id, text, reply_markup=markup)


# ---------- Викторина ----------

def get_question():
    page = random.randint(1, 20)
    r = requests.get(
        "https://api.themoviedb.org/3/movie/popular",
        params={"api_key": TMDB_KEY, "language": "ru-RU", "page": page},
        timeout=10,
    )
    r.raise_for_status()
    movies = [
        m for m in r.json()["results"]
        if m.get("overview") and m.get("title") and m.get("backdrop_path")
    ]
    correct = random.choice(movies)
    others = random.sample([m for m in movies if m["id"] != correct["id"]], 3)
    options = [correct["title"]] + [m["title"] for m in others]
    random.shuffle(options)
    overview = re.sub(re.escape(correct["title"]), "«…»", correct["overview"], flags=re.IGNORECASE)
    if len(overview) > 700:
        overview = overview[:700].rsplit(" ", 1)[0] + "…"
    return overview, options, correct["title"], IMG + correct["backdrop_path"]


def send_question(chat_id):
    try:
        overview, options, answer, photo = get_question()
        markup = types.InlineKeyboardMarkup(row_width=1)
        for i, title in enumerate(options):
            markup.add(types.InlineKeyboardButton(title, callback_data=f"ans:{i}"))
        sent = bot.send_photo(
            chat_id,
            photo,
            caption="🎬 Угадай фильм по кадру и описанию:\n\n" + overview,
            reply_markup=markup,
        )
    except Exception as e:
        bot.send_message(chat_id, "Не получилось загрузить вопрос, попробуй ещё раз: /play")
        print("Ошибка:", e)
        return
    games[(sent.chat.id, sent.message_id)] = {"options": options, "answer": answer}


# ---------- Новинки ----------

def get_new_list(kind):
    saved = cache.get(kind)
    if saved and time.time() - saved[0] < 3600:
        return saved[1]
    path = "now_playing" if kind == "now" else "upcoming"
    movies = []
    for page in (1, 2):
        r = requests.get(
            "https://api.themoviedb.org/3/movie/" + path,
            params={"api_key": TMDB_KEY, "language": "ru-RU", "page": page},
            timeout=10,
        )
        r.raise_for_status()
        movies += [m for m in r.json()["results"] if m.get("poster_path") and m.get("title")]
    if kind == "soon":
        today = time.strftime("%Y-%m-%d")
        movies = [m for m in movies if m.get("release_date", "") >= today]
        movies.sort(key=lambda m: m.get("release_date", ""))
    cache[kind] = (time.time(), movies)
    return movies


def fmt_date(d):
    try:
        y, m, dd = d.split("-")
        return dd + "." + m + "." + y
    except Exception:
        return "—"


def build_card(kind, i):
    movies = get_new_list(kind)
    if not movies:
        return None
    i = i % len(movies)
    m = movies[i]
    rating = m.get("vote_average") or 0
    rating_text = str(round(rating, 1)) if rating else "—"
    overview = m.get("overview") or "Описание пока не добавлено."
    if len(overview) > 500:
        overview = overview[:500].rsplit(" ", 1)[0] + "…"
    header = "Сейчас в кино" if kind == "now" else "Скоро выйдут"
    caption = (
        "🍿 " + header + "\n\n"
        "🎬 " + m["title"] + "\n"
        "📅 " + fmt_date(m.get("release_date", "")) + "\n"
        "⭐ Рейтинг: " + rating_text + "\n\n" + overview
    )
    other = "soon" if kind == "now" else "now"
    other_text = "🗓 Скоро выйдут" if kind == "now" else "🎞 Сейчас в кино"
    markup = types.InlineKeyboardMarkup()
    markup.row(
        types.InlineKeyboardButton("◀️", callback_data=f"new:{kind}:{i - 1}"),
        types.InlineKeyboardButton(f"{i + 1}/{len(movies)}", callback_data="noop"),
        types.InlineKeyboardButton("▶️", callback_data=f"new:{kind}:{i + 1}"),
    )
    markup.add(types.InlineKeyboardButton(
        "🎬 Трейлер",
        url="https://www.youtube.com/results?search_query=" + quote(m["title"] + " трейлер"),
    ))
    markup.add(types.InlineKeyboardButton(other_text, callback_data=f"new:{other}:0"))
    return POSTER + m["poster_path"], caption, markup


def send_new(chat_id, kind="now"):
    try:
        card = build_card(kind, 0)
    except Exception as e:
        bot.send_message(chat_id, "Не получилось загрузить новинки, попробуй позже: /new")
        print("Ошибка:", e)
        return
    if not card:
        bot.send_message(chat_id, "Пока список пуст, попробуй позже.")
        return
    photo, caption, markup = card
    bot.send_photo(chat_id, photo, caption=caption, reply_markup=markup)


# ---------- Поиск ----------

def sort_by_prefix(results, query):
    q = query.strip().lower()

    def key(m):
        titles = [(m.get("title") or "").lower(), (m.get("original_title") or "").lower()]
        starts = any(t.startswith(q) for t in titles)
        return (0 if starts else 1, -(m.get("popularity") or 0))

    return sorted(results, key=key)


def do_search(chat_id, uid, query):
    query = query.strip()
    if not query:
        bot.send_message(chat_id, "Напиши название фильма, например: Интерстеллар")
        return
    hist = user(uid)["hist"]
    if query in hist:
        hist.remove(query)
    hist.insert(0, query)
    del hist[10:]
    save_data()
    results = sort_by_prefix(tmdb("/search/movie", query=query)["results"], query)
    show_list(chat_id, f"🔍 Результаты по запросу «{query}»:", results)


# ---------- Команды и меню ----------

INSTRUCTION = (
    "💡 Как пользоваться ботом\n\n"
    "🔍 Поиск: нажми кнопку и напиши название, либо просто отправь название сообщением.\n"
    "🕘 История: твои последние запросы.\n"
    "⭐ Избранное: фильмы, которые ты сохранил.\n"
    "📂 Подборки: популярные, топ рейтинга, сейчас в кино, скоро выйдут.\n"
    "🎛 Фильтр: подбор по жанру и десятилетию.\n"
    "🎮 Играть: угадай фильм по кадру и описанию.\n\n"
    "В карточке фильма есть трейлер, список легальных сервисов, где его можно посмотреть, и похожие фильмы.\n\n"
    "Поиск в любом чате: напиши @имя_бота и название фильма."
)


@bot.message_handler(commands=["start"])
@safe_msg
def start(message):
    bot.send_message(
        message.chat.id,
        "Привет! Я бот про кино 🎬\n\nВыбери действие в меню внизу или просто напиши название фильма.",
        reply_markup=main_menu(),
    )


@bot.message_handler(commands=["play"])
@safe_msg
def play(message):
    send_question(message.chat.id)


@bot.message_handler(commands=["new"])
@safe_msg
def new_command(message):
    send_new(message.chat.id)


@bot.message_handler(commands=["search"])
@safe_msg
def search_command(message):
    query = message.text.replace("/search", "", 1).strip()
    if not query:
        bot.reply_to(message, "Напиши название после команды, например: /search Интерстеллар")
        return
    do_search(message.chat.id, message.from_user.id, query)


@bot.message_handler(func=lambda m: m.text == "🔍 Поиск")
@safe_msg
def menu_search(message):
    bot.send_message(message.chat.id, "Напиши название фильма 👇")


@bot.message_handler(func=lambda m: m.text == "🕘 История")
@safe_msg
def menu_history(message):
    hist = user(message.from_user.id)["hist"]
    if not hist:
        bot.send_message(message.chat.id, "История пока пуста.")
        return
    markup = types.InlineKeyboardMarkup(row_width=1)
    for i, q in enumerate(hist):
        markup.add(types.InlineKeyboardButton("🔍 " + q[:50], callback_data=f"h:{i}"))
    bot.send_message(message.chat.id, "🕘 Твои последние запросы:", reply_markup=markup)


@bot.message_handler(func=lambda m: m.text == "⭐ Избранное")
@safe_msg
def menu_fav(message):
    fav = user(message.from_user.id)["fav"]
    if not fav:
        bot.send_message(message.chat.id, "В избранном пока пусто. Открой карточку фильма и нажми «⭐ В избранное».")
        return
    markup = types.InlineKeyboardMarkup(row_width=1)
    for mid, title in list(fav.items())[:30]:
        markup.add(types.InlineKeyboardButton(title[:60], callback_data=f"m:{mid}"))
    bot.send_message(message.chat.id, "⭐ Твоё избранное:", reply_markup=markup)


COLLECTIONS = {
    "popular": "🔥 Популярные",
    "top_rated": "🏆 Топ рейтинга",
    "now_playing": "🎞 Сейчас в кино",
    "upcoming": "🗓 Скоро выйдут",
}


@bot.message_handler(func=lambda m: m.text == "📂 Подборки")
@safe_msg
def menu_collections(message):
    markup = types.InlineKeyboardMarkup(row_width=1)
    for key, label in COLLECTIONS.items():
        markup.add(types.InlineKeyboardButton(label, callback_data=f"c:{key}"))
    bot.send_message(message.chat.id, "📂 Выбери подборку:", reply_markup=markup)


GENRES = {
    "Боевик": 28, "Комедия": 35, "Драма": 18, "Ужасы": 27,
    "Фантастика": 878, "Мультфильм": 16, "Триллер": 53, "Мелодрама": 10749,
}
DECADES = [("Любой год", 0), ("2020-е", 2020), ("2010-е", 2010), ("2000-е", 2000), ("90-е", 1990)]


@bot.message_handler(func=lambda m: m.text == "🎛 Фильтр")
@safe_msg
def menu_filter(message):
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(*[
        types.InlineKeyboardButton(name, callback_data=f"g:{gid}")
        for name, gid in GENRES.items()
    ])
    bot.send_message(message.chat.id, "🎛 Выбери жанр:", reply_markup=markup)


@bot.message_handler(func=lambda m: m.text == "🎮 Играть")
@safe_msg
def menu_play(message):
    send_question(message.chat.id)


@bot.message_handler(func=lambda m: m.text == "💡 Инструкция")
@safe_msg
def menu_help(message):
    bot.send_message(message.chat.id, INSTRUCTION)


# ---------- Кнопки ----------

@bot.callback_query_handler(func=lambda call: call.data == "play")
@safe_cb
def play_button(call):
    bot.answer_callback_query(call.id)
    send_question(call.message.chat.id)


@bot.callback_query_handler(func=lambda call: call.data == "shownew")
@safe_cb
def shownew_button(call):
    bot.answer_callback_query(call.id)
    send_new(call.message.chat.id)


@bot.callback_query_handler(func=lambda call: call.data == "noop")
@safe_cb
def noop(call):
    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda call: call.data.startswith("new:"))
@safe_cb
def new_page(call):
    _, kind, idx = call.data.split(":")
    card = build_card(kind, int(idx))
    if not card:
        bot.answer_callback_query(call.id, "Список пуст.")
        return
    photo, caption, markup = card
    bot.edit_message_media(
        types.InputMediaPhoto(photo, caption=caption),
        call.message.chat.id,
        call.message.message_id,
        reply_markup=markup,
    )
    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda call: call.data.startswith("ans:"))
@safe_cb
def check_answer(call):
    key = (call.message.chat.id, call.message.message_id)
    game = games.pop(key, None)
    if not game:
        bot.answer_callback_query(call.id, "Этот вопрос уже закрыт.")
        return
    chosen = game["options"][int(call.data.split(":")[1])]
    if chosen == game["answer"]:
        text = "✅ Верно! Это «" + game["answer"] + "»."
    else:
        text = "❌ Неверно. Правильный ответ: «" + game["answer"] + "»."
    bot.answer_callback_query(call.id)
    bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton("▶️ Ещё вопрос", callback_data="play"))
    bot.send_message(call.message.chat.id, text, reply_markup=markup)


@bot.callback_query_handler(func=lambda call: call.data.startswith("m:"))
@safe_cb
def open_movie(call):
    bot.answer_callback_query(call.id)
    send_movie(call.message.chat.id, call.from_user.id, call.data[2:])


@bot.callback_query_handler(func=lambda call: call.data.startswith("f:"))
@safe_cb
def toggle_fav(call):
    mid = call.data[2:]
    uid = call.from_user.id
    d = get_movie(mid)
    fav = user(uid)["fav"]
    if mid in fav:
        del fav[mid]
        note = "Убрано из избранного"
    else:
        fav[mid] = d["title"]
        note = "Добавлено в избранное ⭐"
    save_data()
    bot.answer_callback_query(call.id, note)
    bot.edit_message_reply_markup(
        call.message.chat.id, call.message.message_id,
        reply_markup=movie_markup(uid, d),
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("w:"))
@safe_cb
def where_to_watch(call):
    mid = call.data[2:]
    bot.answer_callback_query(call.id)
    res = tmdb(f"/movie/{mid}/watch/providers")["results"]
    info = None
    region = None
    for code in ("UZ", "RU", "US"):
        if res.get(code):
            info = res[code]
            region = code
            break
    if not info:
        bot.send_message(call.message.chat.id, "Пока нет данных, где легально посмотреть этот фильм 😕")
        return
    lines = [f"📺 Где посмотреть (данные для региона {region}):\n"]
    for key, label in (("flatrate", "По подписке"), ("rent", "Аренда"), ("buy", "Покупка")):
        names = ", ".join(p["provider_name"] for p in info.get(key, []))
        if names:
            lines.append(f"{label}: {names}")
    lines.append("\nДанные могут быть неполными.")
    markup = None
    if info.get("link"):
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton("Открыть подробности", url=info["link"]))
    bot.send_message(call.message.chat.id, "\n".join(lines), reply_markup=markup)


@bot.callback_query_handler(func=lambda call: call.data.startswith("s:"))
@safe_cb
def similar(call):
    mid = call.data[2:]
    bot.answer_callback_query(call.id)
    results = tmdb(f"/movie/{mid}/similar")["results"]
    show_list(call.message.chat.id, "🎞 Похожие фильмы:", results)


@bot.callback_query_handler(func=lambda call: call.data.startswith("h:"))
@safe_cb
def history_item(call):
    bot.answer_callback_query(call.id)
    hist = user(call.from_user.id)["hist"]
    idx = int(call.data[2:])
    if idx >= len(hist):
        return
    do_search(call.message.chat.id, call.from_user.id, hist[idx])


@bot.callback_query_handler(func=lambda call: call.data.startswith("c:"))
@safe_cb
def collection(call):
    kind = call.data[2:]
    if kind not in COLLECTIONS:
        return
    bot.answer_callback_query(call.id)
    results = tmdb(f"/movie/{kind}")["results"]
    show_list(call.message.chat.id, COLLECTIONS[kind] + ":", results)


@bot.callback_query_handler(func=lambda call: call.data.startswith("g:"))
@safe_cb
def filter_genre(call):
    gid = call.data[2:]
    bot.answer_callback_query(call.id)
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(*[
        types.InlineKeyboardButton(name, callback_data=f"d:{gid}:{dec}")
        for name, dec in DECADES
    ])
    bot.edit_message_text(
        "📅 Теперь выбери период:",
        call.message.chat.id,
        call.message.message_id,
        reply_markup=markup,
    )


@bot.callback_query_handler(func=lambda call: call.data.startswith("d:"))
@safe_cb
def filter_decade(call):
    _, gid, dec = call.data.split(":")
    dec = int(dec)
    bot.answer_callback_query(call.id)
    params = {"with_genres": gid, "sort_by": "popularity.desc", "vote_count.gte": 100}
    if dec:
        params["primary_release_date.gte"] = f"{dec}-01-01"
        params["primary_release_date.lte"] = f"{dec + 9}-12-31"
    results = tmdb("/discover/movie", **params)["results"]
    show_list(call.message.chat.id, "🎛 Вот что нашлось:", results)


# ---------- Поиск из любого чата (@бот название) ----------

def make_article(m):
    year = (m.get("release_date") or "")[:4] or "—"
    rating = m.get("vote_average") or 0
    overview = (m.get("overview") or "Описания нет.")[:500]
    text = (
        f"🎬 {m['title']} ({year})\n⭐ {rating:.1f}/10\n\n{overview}\n\n"
        f"https://www.themoviedb.org/movie/{m['id']}"
    )
    kwargs = dict(
        id=str(m["id"]),
        title=f"{m['title']} ({year})",
        description=f"⭐ {rating:.1f} | {overview[:80]}",
        input_message_content=types.InputTextMessageContent(text),
    )
    if m.get("poster_path"):
        thumb = POSTER_SMALL + m["poster_path"]
        try:
            return types.InlineQueryResultArticle(thumbnail_url=thumb, **kwargs)
        except TypeError:
            return types.InlineQueryResultArticle(thumb_url=thumb, **kwargs)
    return types.InlineQueryResultArticle(**kwargs)


@bot.inline_handler(func=lambda q: True)
def inline_search(q):
    query = q.query.strip()
    if not query:
        bot.answer_inline_query(q.id, [], cache_time=1)
        return
    try:
        results = sort_by_prefix(tmdb("/search/movie", query=query)["results"], query)[:20]
        articles = [make_article(m) for m in results if m.get("title")]
        bot.answer_inline_query(q.id, articles, cache_time=5)
    except Exception as e:
        print("Ошибка inline:", e)


# ---------- Любой текст = поиск (регистрируется последним) ----------

@bot.message_handler(func=lambda m: m.text and not m.text.startswith("/"))
@safe_msg
def text_search(message):
    do_search(message.chat.id, message.from_user.id, message.text)


bot.set_my_commands([
    types.BotCommand("start", "Меню"),
    types.BotCommand("play", "🎮 Угадай фильм"),
    types.BotCommand("new", "🍿 Новинки кино"),
])

print("Бот запущен")
bot.infinity_polling()
