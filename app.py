import sqlite3
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = "koi-bhi-lamba-secret-yahan-likh-dein-12345"
DB_FILE = "school.db"

# ---------- Levels aur boards ki settings ----------
BOARDS = ["Sindh Board", "Aga Khan Board", "O Level", "A Level"]

# "groups" = us level ke groups (jaise Biology). Khali list ka matlab group nahi hota.
LEVEL_DEFS = [
    {"name": "Elementary", "boards": False, "groups": [],
     "classes": ["Class 1", "Class 2", "Class 3", "Class 4", "Class 5"]},
    {"name": "Middle", "boards": False, "groups": [],
     "classes": ["Class 6", "Class 7", "Class 8"]},
    {"name": "Secondary", "boards": True,
     "board_list": ["Sindh Board", "Aga Khan Board", "O Level"],
     "groups": ["Computer Science", "Biology"],
     "classes": ["Class 9", "Class 10"],
     "board_classes": {"O Level": ["O1", "O2"]}},
    {"name": "High School", "boards": True,
     "board_list": ["Sindh Board", "Aga Khan Board", "O Level", "A Level"],
     "groups": ["Pre-Computer Science", "Pre-Medical", "Pre-Engineering"],
     "classes": ["Class 11", "Class 12"]},
]
LEVEL_NAMES = [d["name"] for d in LEVEL_DEFS]


def classes_for(d, board):
    """Kisi board ki apni classes ho (jaise O Level ki O1, O2) to wo, warna level ki aam classes."""
    return d.get("board_classes", {}).get(board, d["classes"])


def slug(text):
    """'High School' ko 'high-school' bana deta hai (web address ke liye)."""
    return text.lower().replace(" ", "-")


def class_label(c):
    """Class ka poora naam: 'Class 9 - Biology' (group ho to), warna sirf 'Class 3'."""
    if c["group_name"]:
        return c["name"] + " - " + c["group_name"]
    return c["name"]


@app.template_filter("fmt")
def fmt(value):
    """Marks ko saaf dikhana: 80.0 ki jagah 80, 72.5 jaisa hai waisa."""
    if value is None:
        return ""
    value = float(value)
    return int(value) if value.is_integer() else round(value, 2)


@app.context_processor
def common_for_templates():
    """Yeh cheezein har HTML page mein khud mil jati hain."""
    return {"LEVELS": LEVEL_NAMES, "slug": slug, "label": class_label}


def get_db():
    db = sqlite3.connect(DB_FILE)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_db():
    db = get_db()
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        full_name TEXT NOT NULL,
        role TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS classes(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        board TEXT NOT NULL,
        level TEXT NOT NULL,
        group_name TEXT NOT NULL DEFAULT '',
        working_days INTEGER NOT NULL DEFAULT 0,
        UNIQUE(level, board, name, group_name)
    );
    CREATE TABLE IF NOT EXISTS students(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
        roll_no TEXT NOT NULL,
        name TEXT NOT NULL,
        UNIQUE(class_id, roll_no)
    );
    CREATE TABLE IF NOT EXISTS subjects(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        total_marks INTEGER NOT NULL DEFAULT 100,
        teacher_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
        submitted INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS marks(
        student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
        subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
        obtained REAL NOT NULL,
        PRIMARY KEY(student_id, subject_id)
    );
    CREATE TABLE IF NOT EXISTS attendance(
        student_id INTEGER PRIMARY KEY REFERENCES students(id) ON DELETE CASCADE,
        days_present INTEGER NOT NULL
    );
    """)
    # Agar koi admin nahi hai to pehla admin bana do
    if not db.execute("SELECT 1 FROM users WHERE role = 'admin'").fetchone():
        db.execute(
            "INSERT INTO users(username, password_hash, full_name, role) VALUES(?, ?, ?, ?)",
            ("admin", generate_password_hash("admin123"), "Administrator", "admin"),
        )
    # Jin levels mein board nahi (Elementary, Middle), un ki classes khud ban jayen
    for d in LEVEL_DEFS:
        if not d["boards"]:
            for class_name in d["classes"]:
                db.execute(
                    "INSERT OR IGNORE INTO classes(name, board, level, group_name) VALUES(?, ?, ?, ?)",
                    (class_name, "", d["name"], ""),
                )
    db.commit()
    db.close()


def login_required(role):
    """Chowkidar: login aur sahi role (admin/teacher) check karta hai."""
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if "user_id" not in session:
                return redirect(url_for("login"))
            if session["role"] != role:
                return "Aap ko is page ki ijazat nahi hai.", 403
            return f(*args, **kwargs)
        return wrapper
    return decorator


# ---------- Login ----------
@app.route("/", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        db.close()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["role"] = user["role"]
            session["name"] = user["full_name"]
            if user["role"] == "admin":
                return redirect(url_for("admin_home"))
            return redirect(url_for("teacher_home"))
        flash("Username ya password ghalat hai.", "err")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- Admin ----------
# Dashboard aur Results ke liye: har subject ka status
STATUS_SQL = """
    SELECT s.id, s.name, s.submitted, s.class_id, u.full_name AS teacher_name,
           c.name AS class_name, c.group_name, c.board, c.level,
           (SELECT COUNT(*) FROM students st WHERE st.class_id = s.class_id) AS n_students,
           (SELECT COUNT(*) FROM marks m WHERE m.subject_id = s.id) AS n_entered
    FROM subjects s JOIN classes c ON c.id = s.class_id
    LEFT JOIN users u ON u.id = s.teacher_id
    ORDER BY c.level, c.board, LENGTH(c.name), c.name, c.group_name, s.name
"""


@app.route("/admin")
@login_required("admin")
def admin_home():
    db = get_db()
    subjects = db.execute(STATUS_SQL).fetchall()
    counts = {
        "Classes": db.execute("SELECT COUNT(*) FROM classes").fetchone()[0],
        "Students": db.execute("SELECT COUNT(*) FROM students").fetchone()[0],
        "Teachers": db.execute("SELECT COUNT(*) FROM users WHERE role = 'teacher'").fetchone()[0],
        "Subjects ke marks baqi": sum(1 for s in subjects if not s["submitted"]),
    }
    db.close()
    return render_template("admin_home.html", counts=counts, subjects=subjects)


@app.route("/admin/subject/<int:subject_id>/reopen", methods=["POST"])
@login_required("admin")
def admin_subject_reopen(subject_id):
    """Submit hue marks dobara kholna, taake teacher tabdeeli kar sake."""
    db = get_db()
    s = db.execute("SELECT * FROM subjects WHERE id = ?", (subject_id,)).fetchone()
    if s is None:
        abort(404)
    db.execute("UPDATE subjects SET submitted = 0 WHERE id = ?", (subject_id,))
    db.commit()
    db.close()
    flash(s["name"] + " ke marks dobara khol diye gaye.", "ok")
    if request.form.get("from") == "home":
        return redirect(url_for("admin_home"))
    return redirect(url_for("admin_class", class_id=s["class_id"]))


# ---------- Admin: Results ----------
PASS_PERCENT = 33


def grade(p):
    for limit, g in ((90, "A+"), (80, "A"), (70, "B"), (60, "C"), (50, "D"), (PASS_PERCENT, "E")):
        if p >= limit:
            return g
    return "F"


def class_result(db, class_id):
    """Ek class ke sab bachon ka total, percentage, grade, pass/fail aur position."""
    subjects = db.execute(
        """SELECT s.*, u.full_name AS teacher_name FROM subjects s
           LEFT JOIN users u ON u.id = s.teacher_id
           WHERE s.class_id = ? ORDER BY s.name""", (class_id,)).fetchall()
    students = db.execute(
        "SELECT * FROM students WHERE class_id = ? ORDER BY CAST(roll_no AS INTEGER), roll_no",
        (class_id,)).fetchall()
    marks = {(r["student_id"], r["subject_id"]): r["obtained"] for r in db.execute(
        """SELECT m.* FROM marks m JOIN subjects s ON s.id = m.subject_id
           WHERE s.class_id = ?""", (class_id,))}
    maximum = sum(s["total_marks"] for s in subjects)
    rows = []
    for st in students:
        cells = []
        total = 0
        passed = bool(subjects)
        for s in subjects:
            v = marks.get((st["id"], s["id"]))
            failed = v is None or v * 100 < PASS_PERCENT * s["total_marks"]
            total += v or 0
            passed = passed and not failed
            cells.append({"subject": s, "value": v, "failed": failed})
        percent = round(total * 100 / maximum, 2) if maximum else 0
        rows.append({"student": st, "cells": cells, "total": total, "percent": percent,
                     "passed": passed, "grade": grade(percent) if passed else "F", "position": "-"})
    # Position sirf pass bachon ki; barabar total ho to barabar position
    previous = None
    ranked = sorted((r for r in rows if r["passed"]), key=lambda r: r["total"], reverse=True)
    for i, r in enumerate(ranked):
        if previous is None or round(r["total"], 2) != previous:
            position = i + 1
            previous = round(r["total"], 2)
        r["position"] = position
    return subjects, rows, maximum


@app.route("/admin/results")
@login_required("admin")
def admin_results():
    db = get_db()
    classes = db.execute(
        """SELECT c.*,
             (SELECT COUNT(*) FROM students WHERE class_id = c.id) AS n_students,
             (SELECT COUNT(*) FROM subjects WHERE class_id = c.id) AS n_subjects,
             (SELECT COUNT(*) FROM subjects WHERE class_id = c.id AND submitted = 0) AS n_pending
           FROM classes c ORDER BY c.board, LENGTH(c.name), c.name, c.group_name""").fetchall()
    db.close()
    return render_template("results.html", classes=classes)


@app.route("/admin/results/<int:class_id>")
@login_required("admin")
def admin_result(class_id):
    db = get_db()
    c = get_class_or_404(db, class_id)
    subjects, rows, maximum = class_result(db, class_id)
    db.close()
    pending = [s for s in subjects if not s["submitted"]]
    return render_template("result.html", c=c, subjects=subjects, rows=rows, pending=pending)


@app.route("/admin/results/<int:class_id>/student/<int:student_id>")
@login_required("admin")
def admin_marksheet(class_id, student_id):
    db = get_db()
    c = get_class_or_404(db, class_id)
    subjects, rows, maximum = class_result(db, class_id)
    db.close()
    for r in rows:
        if r["student"]["id"] == student_id:
            pending = any(not s["submitted"] for s in subjects)
            return render_template("marksheet.html", c=c, r=r, maximum=maximum, pending=pending)
    abort(404)


def find_level(level_slug):
    """Web address se level dhoondna. Na mile to 404 (page nahi mila)."""
    for d in LEVEL_DEFS:
        if slug(d["name"]) == level_slug:
            return d
    abort(404)


def find_board(board_slug):
    for b in BOARDS:
        if slug(b) == board_slug:
            return b
    abort(404)


CLASS_LIST_SQL = """
    SELECT c.*,
      (SELECT COUNT(*) FROM students WHERE class_id = c.id) AS n_students,
      (SELECT COUNT(*) FROM subjects WHERE class_id = c.id) AS n_subjects
    FROM classes c
    WHERE c.level = ? AND c.board = ?
    ORDER BY LENGTH(c.name), c.name, c.group_name
"""


@app.route("/admin/level/<level>")
@login_required("admin")
def admin_level(level):
    d = find_level(level)
    db = get_db()
    if not d["boards"]:
        # Elementary / Middle: board nahi, seedhi classes dikhao
        classes = db.execute(CLASS_LIST_SQL, (d["name"], "")).fetchall()
        db.close()
        return render_template("admin_board.html", d=d, bd=None, classes=classes)
    # Secondary / High School: pehle board ke card dikhao
    info = {}
    for b in d["board_list"]:
        n = db.execute("SELECT COUNT(*) FROM classes WHERE level = ? AND board = ?",
                       (d["name"], b)).fetchone()[0]
        info[b] = n
    db.close()
    return render_template("admin_level.html", d=d, boards=d["board_list"], info=info)


@app.route("/admin/level/<level>/<board>", methods=["GET", "POST"])
@login_required("admin")
def admin_board(level, board):
    d = find_level(level)
    if not d["boards"]:
        abort(404)
    bd = find_board(board)
    if bd not in d["board_list"]:
        abort(404)
    db = get_db()
    if request.method == "POST":
        name = request.form.get("name", "")
        group = request.form.get("group", "")
        if name not in classes_for(d, bd) or group not in d["groups"]:
            abort(400)
        try:
            db.execute("INSERT INTO classes(name, board, level, group_name) VALUES(?, ?, ?, ?)",
                       (name, bd, d["name"], group))
            db.commit()
            flash(name + " - " + group + " add ho gayi.", "ok")
        except sqlite3.IntegrityError:
            flash("Yeh class pehle se maujood hai.", "err")
        db.close()
        return redirect(url_for("admin_board", level=level, board=board))
    classes = db.execute(CLASS_LIST_SQL, (d["name"], bd)).fetchall()
    db.close()
    return render_template("admin_board.html", d=d, bd=bd, classes=classes,
                           class_options=classes_for(d, bd))


@app.route("/admin/class/<int:class_id>/delete", methods=["POST"])
@login_required("admin")
def admin_class_delete(class_id):
    db = get_db()
    c = db.execute("SELECT * FROM classes WHERE id = ?", (class_id,)).fetchone()
    if c is None:
        abort(404)
    db.execute("DELETE FROM classes WHERE id = ?", (class_id,))
    db.commit()
    db.close()
    flash(class_label(c) + " delete ho gayi.", "ok")
    return redirect(url_for("admin_board", level=slug(c["level"]), board=slug(c["board"])))


# ---------- Admin: Teachers ----------
@app.route("/admin/teachers", methods=["GET", "POST"])
@login_required("admin")
def admin_teachers():
    db = get_db()
    if request.method == "POST":
        full_name = request.form["full_name"].strip()
        username = request.form["username"].strip()
        password = request.form["password"]
        if len(password) < 6:
            flash("Password kam az kam 6 characters ka ho.", "err")
        else:
            try:
                db.execute(
                    "INSERT INTO users(username, password_hash, full_name, role) VALUES(?, ?, ?, 'teacher')",
                    (username, generate_password_hash(password), full_name),
                )
                db.commit()
                flash(full_name + " ka login ban gaya.", "ok")
            except sqlite3.IntegrityError:
                flash("Yeh username pehle se maujood hai. Koi doosra username chunein.", "err")
        db.close()
        return redirect(url_for("admin_teachers"))
    teachers = db.execute("SELECT * FROM users WHERE role = 'teacher' ORDER BY full_name").fetchall()
    db.close()
    return render_template("admin_teachers.html", teachers=teachers)


@app.route("/admin/teacher/<int:user_id>/password", methods=["POST"])
@login_required("admin")
def admin_teacher_password(user_id):
    password = request.form["password"]
    if len(password) < 6:
        flash("Password kam az kam 6 characters ka ho.", "err")
    else:
        db = get_db()
        db.execute("UPDATE users SET password_hash = ? WHERE id = ? AND role = 'teacher'",
                   (generate_password_hash(password), user_id))
        db.commit()
        db.close()
        flash("Naya password save ho gaya.", "ok")
    return redirect(url_for("admin_teachers"))


@app.route("/admin/teacher/<int:user_id>/delete", methods=["POST"])
@login_required("admin")
def admin_teacher_delete(user_id):
    db = get_db()
    db.execute("DELETE FROM users WHERE id = ? AND role = 'teacher'", (user_id,))
    db.commit()
    db.close()
    flash("Teacher delete ho gaya.", "ok")
    return redirect(url_for("admin_teachers"))


# ---------- Admin: Class ka page (subjects aur students) ----------
def get_class_or_404(db, class_id):
    c = db.execute("SELECT * FROM classes WHERE id = ?", (class_id,)).fetchone()
    if c is None:
        abort(404)
    return c


@app.route("/admin/class/<int:class_id>")
@login_required("admin")
def admin_class(class_id):
    db = get_db()
    c = get_class_or_404(db, class_id)
    students = db.execute(
        "SELECT * FROM students WHERE class_id = ? ORDER BY CAST(roll_no AS INTEGER), roll_no",
        (class_id,)).fetchall()
    subjects = db.execute(
        """SELECT s.*, u.full_name AS teacher_name
           FROM subjects s LEFT JOIN users u ON u.id = s.teacher_id
           WHERE s.class_id = ? ORDER BY s.name""", (class_id,)).fetchall()
    teachers = db.execute("SELECT * FROM users WHERE role = 'teacher' ORDER BY full_name").fetchall()
    db.close()
    if c["board"]:
        back_url = url_for("admin_board", level=slug(c["level"]), board=slug(c["board"]))
        back_text = c["level"] + " > " + c["board"]
    else:
        back_url = url_for("admin_level", level=slug(c["level"]))
        back_text = c["level"]
    return render_template("admin_class.html", c=c, students=students, subjects=subjects,
                           teachers=teachers, back_url=back_url, back_text=back_text)


@app.route("/admin/class/<int:class_id>/subject", methods=["POST"])
@login_required("admin")
def admin_subject_add(class_id):
    db = get_db()
    get_class_or_404(db, class_id)
    name = request.form["name"].strip()
    teacher_id = request.form.get("teacher_id") or None
    try:
        total_marks = int(request.form.get("total_marks") or 100)
        if total_marks <= 0:
            raise ValueError
    except ValueError:
        flash("Total marks 0 se zyada ek number hona chahiye.", "err")
        db.close()
        return redirect(url_for("admin_class", class_id=class_id))
    db.execute("INSERT INTO subjects(class_id, name, total_marks, teacher_id) VALUES(?, ?, ?, ?)",
               (class_id, name, total_marks, teacher_id))
    db.commit()
    db.close()
    flash(name + " subject add ho gaya.", "ok")
    return redirect(url_for("admin_class", class_id=class_id))


@app.route("/admin/subject/<int:subject_id>/teacher", methods=["POST"])
@login_required("admin")
def admin_subject_teacher(subject_id):
    db = get_db()
    s = db.execute("SELECT * FROM subjects WHERE id = ?", (subject_id,)).fetchone()
    if s is None:
        abort(404)
    db.execute("UPDATE subjects SET teacher_id = ? WHERE id = ?",
               (request.form.get("teacher_id") or None, subject_id))
    db.commit()
    db.close()
    flash("Teacher badal diya gaya.", "ok")
    return redirect(url_for("admin_class", class_id=s["class_id"]))


@app.route("/admin/subject/<int:subject_id>/delete", methods=["POST"])
@login_required("admin")
def admin_subject_delete(subject_id):
    db = get_db()
    s = db.execute("SELECT * FROM subjects WHERE id = ?", (subject_id,)).fetchone()
    if s is None:
        abort(404)
    db.execute("DELETE FROM subjects WHERE id = ?", (subject_id,))
    db.commit()
    db.close()
    flash("Subject delete ho gaya.", "ok")
    return redirect(url_for("admin_class", class_id=s["class_id"]))


@app.route("/admin/class/<int:class_id>/students", methods=["POST"])
@login_required("admin")
def admin_students_add(class_id):
    db = get_db()
    get_class_or_404(db, class_id)
    lines = []
    if request.form.get("bulk", "").strip():
        lines = request.form["bulk"].splitlines()          # bohat se bache ek saath
    elif request.form.get("roll_no", "").strip():
        lines = [request.form["roll_no"] + "," + request.form.get("name", "")]   # ek bacha
    added = 0
    skipped = 0
    for line in lines:
        if "," not in line:
            skipped += 1
            continue
        roll_no, name = [x.strip() for x in line.split(",", 1)]
        if not roll_no or not name:
            skipped += 1
            continue
        try:
            db.execute("INSERT INTO students(class_id, roll_no, name) VALUES(?, ?, ?)",
                       (class_id, roll_no, name))
            added += 1
        except sqlite3.IntegrityError:
            skipped += 1                                   # roll number pehle se maujood
    db.commit()
    db.close()
    flash(str(added) + " students add hue, " + str(skipped) + " skip hue (galat line ya roll number pehle se maujood).", "ok")
    return redirect(url_for("admin_class", class_id=class_id))


@app.route("/admin/student/<int:student_id>/delete", methods=["POST"])
@login_required("admin")
def admin_student_delete(student_id):
    db = get_db()
    st = db.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    if st is None:
        abort(404)
    db.execute("DELETE FROM students WHERE id = ?", (student_id,))
    db.commit()
    db.close()
    flash("Student delete ho gaya.", "ok")
    return redirect(url_for("admin_class", class_id=st["class_id"]))


# ---------- Teacher ----------
@app.route("/teacher")
@login_required("teacher")
def teacher_home():
    """Teacher ko sirf wohi subjects dikhte hain jo admin ne us ko diye hain."""
    db = get_db()
    rows = db.execute(
        """SELECT s.id, s.name, s.total_marks, s.submitted,
                  c.name AS class_name, c.group_name, c.board, c.level,
                  (SELECT COUNT(*) FROM students st WHERE st.class_id = s.class_id) AS n_students,
                  (SELECT COUNT(*) FROM marks m WHERE m.subject_id = s.id) AS n_entered
           FROM subjects s JOIN classes c ON c.id = s.class_id
           WHERE s.teacher_id = ?
           ORDER BY c.level, c.board, c.name, c.group_name, s.name""",
        (session["user_id"],)).fetchall()
    db.close()
    return render_template("teacher_home.html", rows=rows)


@app.route("/teacher/subject/<int:subject_id>", methods=["GET", "POST"])
@login_required("teacher")
def teacher_marks(subject_id):
    db = get_db()
    # Subject tabhi milega jab wo isi teacher ka ho (dusre ka subject 404)
    s = db.execute(
        """SELECT s.*, c.name AS class_name, c.group_name, c.board, c.level
           FROM subjects s JOIN classes c ON c.id = s.class_id
           WHERE s.id = ? AND s.teacher_id = ?""",
        (subject_id, session["user_id"])).fetchone()
    if s is None:
        abort(404)
    students = db.execute(
        "SELECT * FROM students WHERE class_id = ? ORDER BY CAST(roll_no AS INTEGER), roll_no",
        (s["class_id"],)).fetchall()

    if request.method == "POST":
        if s["submitted"]:
            flash("Marks submit ho chuke hain. Tabdeeli ke liye admin se kahein.", "err")
            db.close()
            return redirect(url_for("teacher_marks", subject_id=subject_id))
        values = {}
        errors = []
        for st in students:
            raw = request.form.get("m_" + str(st["id"]), "").strip()
            if raw == "":
                continue                                   # abhi likha nahi
            try:
                v = float(raw)
                if not (0 <= v <= s["total_marks"]):
                    raise ValueError
                values[st["id"]] = v
            except ValueError:
                errors.append("Roll " + st["roll_no"] + ": marks 0 se " + str(s["total_marks"]) + " ke darmiyan hon.")
        if errors:
            flash(" ".join(errors), "err")
            db.close()
            return redirect(url_for("teacher_marks", subject_id=subject_id))
        # Purane marks mita kar naye save karo
        db.execute("DELETE FROM marks WHERE subject_id = ?", (subject_id,))
        for student_id, v in values.items():
            db.execute("INSERT INTO marks(student_id, subject_id, obtained) VALUES(?, ?, ?)",
                       (student_id, subject_id, v))
        if request.form.get("action") == "submit":
            if len(values) < len(students):
                db.commit()
                db.close()
                flash("Submit ke liye sab bachon ke marks zaroori hain. Draft save ho gaya.", "err")
                return redirect(url_for("teacher_marks", subject_id=subject_id))
            db.execute("UPDATE subjects SET submitted = 1 WHERE id = ?", (subject_id,))
            flash("Marks submit ho gaye. Shukriya!", "ok")
        else:
            flash("Draft save ho gaya.", "ok")
        db.commit()
        db.close()
        return redirect(url_for("teacher_marks", subject_id=subject_id))

    marks = {r["student_id"]: r["obtained"] for r in
             db.execute("SELECT * FROM marks WHERE subject_id = ?", (subject_id,))}
    db.close()
    return render_template("teacher_marks.html", s=s, students=students, marks=marks)


init_db()

if __name__ == "__main__":
    app.run(debug=True)
