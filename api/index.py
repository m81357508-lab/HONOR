import os
import random
import string
import secrets
from datetime import datetime

import psycopg2
from psycopg2.extras import RealDictCursor
from flask import (
    Flask, render_template, request, redirect,
    url_for, make_response, flash
)
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "../templates"),
    static_folder=os.path.join(BASE_DIR, "../static"),
    static_url_path="/static"
)
app.secret_key = os.getenv("SECRET_KEY", "dev-secret-key-change-in-production")

DATABASE_URL = os.getenv("DATABASE_URL")


def get_db_connection():
    if not DATABASE_URL:
        raise RuntimeError("Не задана переменная окружения DATABASE_URL")
    return psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)


def init_db():
    """Создает и обновляет таблицы в PostgreSQL."""
    conn = get_db_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS polls (
                        id SERIAL PRIMARY KEY,
                        code VARCHAR(6) UNIQUE NOT NULL,
                        admin_key VARCHAR(64) UNIQUE NOT NULL,
                        question TEXT NOT NULL,
                        author_name VARCHAR(100),
                        is_closed BOOLEAN DEFAULT FALSE,
                        allow_multiple BOOLEAN DEFAULT FALSE,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                """)
                cur.execute("""
                    ALTER TABLE polls ADD COLUMN IF NOT EXISTS allow_multiple BOOLEAN DEFAULT FALSE;
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS options (
                        id SERIAL PRIMARY KEY,
                        poll_id INTEGER NOT NULL REFERENCES polls(id) ON DELETE CASCADE,
                        option_text TEXT NOT NULL,
                        position INTEGER NOT NULL
                    );
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS votes (
                        id SERIAL PRIMARY KEY,
                        poll_id INTEGER NOT NULL REFERENCES polls(id) ON DELETE CASCADE,
                        option_id INTEGER NOT NULL REFERENCES options(id) ON DELETE CASCADE,
                        voter_token VARCHAR(64) NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                """)
                cur.execute("""
                    DO $$ 
                    BEGIN
                        BEGIN
                            ALTER TABLE votes DROP CONSTRAINT IF EXISTS votes_poll_id_voter_token_key;
                        EXCEPTION WHEN undefined_object THEN
                        END;
                        BEGIN
                            ALTER TABLE votes ADD CONSTRAINT votes_poll_id_voter_token_option_key UNIQUE (poll_id, voter_token, option_id);
                        EXCEPTION WHEN duplicate_table OR duplicate_object THEN
                        END;
                    END $$;
                """)
    finally:
        conn.close()


_db_initialized = False


@app.before_request
def ensure_db_initialized():
    global _db_initialized
    if not _db_initialized:
        init_db()
        _db_initialized = True


def generate_unique_code(cur, length=6):
    alphabet = string.ascii_uppercase + string.digits
    while True:
        code = ''.join(random.choices(alphabet, k=length))
        cur.execute("SELECT 1 FROM polls WHERE code = %s;", (code,))
        if not cur.fetchone():
            return code


def get_poll_data(cur, code):
    cur.execute("SELECT * FROM polls WHERE code = %s;", (code.upper(),))
    poll = cur.fetchone()
    if not poll:
        return None, [], 0

    cur.execute("""
        SELECT o.id, o.option_text, o.position, COUNT(v.id) AS vote_count
        FROM options o
        LEFT JOIN votes v ON v.option_id = o.id
        WHERE o.poll_id = %s
        GROUP BY o.id
        ORDER BY o.position ASC, o.id ASC;
    """, (poll["id"],))
    options = cur.fetchall()

    total_votes = sum(opt["vote_count"] for opt in options)
    for opt in options:
        opt["percentage"] = round((opt["vote_count"] / total_votes) * 100, 1) if total_votes > 0 else 0.0

    return poll, options, total_votes


@app.route("/", methods=["GET", "POST"])
def index():
    if request.method == "POST":
        code = request.form.get("code", "").strip().upper()
        if len(code) != 6:
            flash("Код опроса должен состоять ровно из 6 символов.", "error")
            return redirect(url_for("index"))
        return redirect(url_for("vote_page", code=code))

    raw_created = request.cookies.get("created_polls", "")
    created_codes = [c for c in raw_created.split(",") if len(c) == 6]

    voted_codes = [
        key.replace("voted_", "")
        for key in request.cookies.keys()
        if key.startswith("voted_") and len(key) == 6
    ]

    created_polls = []
    voted_polls = []

    if created_codes or voted_codes:
        conn = get_db_connection()
        try:
            with conn.cursor() as cur:
                if created_codes:
                    cur.execute(
                        "SELECT code, question, admin_key, is_closed FROM polls WHERE code = ANY(%s) ORDER BY created_at DESC;",
                        (created_codes,)
                    )
                    created_polls = cur.fetchall()

                if voted_codes:
                    cur.execute(
                        "SELECT code, question, is_closed FROM polls WHERE code = ANY(%s) ORDER BY created_at DESC;",
                        (voted_codes,)
                    )
                    voted_polls = cur.fetchall()
        finally:
            conn.close()

    return render_template("index.html", created_polls=created_polls, voted_polls=voted_polls)


@app.route("/create", methods=["GET", "POST"])
def create_poll():
    if request.method == "POST":
        question = request.form.get("question", "").strip()
        author_name = request.form.get("author_name", "").strip() or "Аноним"
        allow_multiple = True if request.form.get("allow_multiple") else False
        raw_options = request.form.getlist("options[]")
        options = [opt.strip() for opt in raw_options if opt.strip()]

        if not question:
            flash("Введите текст вопроса.", "error")
            return render_template("create.html", question=question, author_name=author_name, options=raw_options)

        if len(options) < 2 or len(options) > 10:
            flash("Укажите от 2 до 10 непустых вариантов ответа.", "error")
            return render_template("create.html", question=question, author_name=author_name, options=raw_options)

        conn = get_db_connection()
        try:
            with conn:
                with conn.cursor() as cur:
                    code = generate_unique_code(cur)
                    admin_key = secrets.token_urlsafe(24)

                    cur.execute("""
                        INSERT INTO polls (code, admin_key, question, author_name, allow_multiple)
                        VALUES (%s, %s, %s, %s, %s)
                        RETURNING id;
                    """, (code, admin_key, question, author_name, allow_multiple))
                    poll_id = cur.fetchone()["id"]

                    for idx, opt_text in enumerate(options, start=1):
                        cur.execute("""
                            INSERT INTO options (poll_id, option_text, position)
                            VALUES (%s, %s, %s);
                        """, (poll_id, opt_text, idx))
        finally:
            conn.close()

        raw_created = request.cookies.get("created_polls", "")
        created_list = [c for c in raw_created.split(",") if c]
        if code not in created_list:
            created_list.append(code)

        resp = make_response(redirect(url_for("poll_created", code=code, key=admin_key)))
        resp.set_cookie("created_polls", ",".join(created_list), max_age=60 * 60 * 24 * 365, httponly=True, samesite="Lax")
        return resp

    return render_template("create.html", question="", author_name="", options=["", ""])


@app.route("/created/<code>")
def poll_created(code):
    admin_key = request.args.get("key", "")
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM polls WHERE code = %s AND admin_key = %s;", (code.upper(), admin_key))
            poll = cur.fetchone()
    finally:
        conn.close()

    if not poll:
        return render_template("error.html", message="Опрос не найден или неверный ключ доступа."), 404

    vote_url = url_for("vote_page", code=poll["code"], _external=True)
    manage_url = url_for("manage_poll", code=poll["code"], key=poll["admin_key"], _external=True)
    
    return render_template("created.html", poll=poll, vote_url=vote_url, manage_url=manage_url, supports_share=True)


@app.route("/p/<code>", methods=["GET", "POST"])
def vote_page(code):
    code = code.upper()
    cookie_name = f"voted_{code}"
    voter_token = request.cookies.get(cookie_name)

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            poll, options, total_votes = get_poll_data(cur, code)
            if not poll:
                return render_template("error.html", message=f"Опрос с кодом «{code}» не найден."), 404

            already_voted = False
            if voter_token:
                cur.execute("SELECT 1 FROM votes WHERE poll_id = %s AND voter_token = %s LIMIT 1;", (poll["id"], voter_token))
                if cur.fetchone():
                    already_voted = True

            if poll["is_closed"] or already_voted:
                return redirect(url_for("results_page", code=code))

            if request.method == "POST":
                if poll["allow_multiple"]:
                    option_ids = request.form.getlist("option_ids")
                    if not option_ids:
                        flash("Пожалуйста, выберите хотя бы один вариант ответа.", "error")
                        return render_template("vote.html", poll=poll, options=options)
                    selected_ids = option_ids
                else:
                    option_id = request.form.get("option_id")
                    if not option_id:
                        flash("Пожалуйста, выберите вариант ответа.", "error")
                        return render_template("vote.html", poll=poll, options=options)
                    selected_ids = [option_id]

                valid_ids = {str(opt["id"]) for opt in options}
                for oid in selected_ids:
                    if oid not in valid_ids:
                        flash("Выбран некорректный вариант ответа.", "error")
                        return render_template("vote.html", poll=poll, options=options)

                new_token = secrets.token_hex(16)
                with conn:
                    with conn.cursor() as write_cur:
                        for oid in selected_ids:
                            write_cur.execute("""
                                INSERT INTO votes (poll_id, option_id, voter_token)
                                VALUES (%s, %s, %s);
                            """, (poll["id"], int(oid), new_token))

                resp = make_response(redirect(url_for("results_page", code=code)))
                resp.set_cookie(cookie_name, new_token, max_age=60 * 60 * 24 * 365, httponly=True, samesite="Lax")
                flash("Ваш голос успешно учтён!", "success")
                return resp

        return render_template("vote.html", poll=poll, options=options)
    finally:
        conn.close()


@app.route("/p/<code>/results")
def results_page(code):
    code = code.upper()
    cookie_name = f"voted_{code}"
    voter_token = request.cookies.get(cookie_name)

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            poll, options, total_votes = get_poll_data(cur, code)
            if not poll:
                return render_template("error.html", message=f"Опрос с кодом «{code}» не найден."), 404

            has_voted = False
            if voter_token:
                cur.execute("SELECT 1 FROM votes WHERE poll_id = %s AND voter_token = %s LIMIT 1;", (poll["id"], voter_token))
                has_voted = bool(cur.fetchone())

        return render_template(
            "results.html",
            poll=poll,
            options=options,
            total_votes=total_votes,
            has_voted=has_voted
        )
    finally:
        conn.close()


@app.route("/manage/<code>", methods=["GET", "POST"])
def manage_poll(code):
    code = code.upper()
    admin_key = request.args.get("key") or request.form.get("key", "")

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            poll, options, total_votes = get_poll_data(cur, code)
            if not poll or poll["admin_key"] != admin_key:
                return render_template("error.html", message="Доступ запрещён: неверный код опроса или секретный ключ."), 403

            if request.method == "POST":
                action = request.form.get("action")

                if action == "toggle_close":
                    new_status = not poll["is_closed"]
                    with conn:
                        with conn.cursor() as w_cur:
                            w_cur.execute("UPDATE polls SET is_closed = %s WHERE id = %s;", (new_status, poll["id"]))
                    flash("Голосование закрыто." if new_status else "Голосование снова открыто.", "success")
                    return redirect(url_for("manage_poll", code=code, key=admin_key))

                elif action == "delete":
                    with conn:
                        with conn.cursor() as w_cur:
                            w_cur.execute("DELETE FROM polls WHERE id = %s;", (poll["id"],))
                    flash("Опрос полностью удалён.", "success")
                    return redirect(url_for("index"))

        vote_url = url_for("vote_page", code=poll["code"], _external=True)
        results_url = url_for("results_page", code=poll["code"], _external=True)
        return render_template(
            "manage.html",
            poll=poll,
            options=options,
            total_votes=total_votes,
            vote_url=vote_url,
            results_url=results_url
        )
    finally:
        conn.close()


if __name__ == "__main__":
    app.run(debug=True, port=5000)
    