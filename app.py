from flask import Flask, render_template, request, redirect, session, url_for, send_file
import cv2
import os
import csv
import mediapipe as mp
import face_recognition
import pickle
import smtplib
from email.mime.text import MIMEText
from datetime import datetime
from io import BytesIO, StringIO
from functools import wraps
from openpyxl import Workbook
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas as pdf_canvas
import psycopg2
from psycopg2.extras import RealDictCursor
from psycopg2 import IntegrityError
from supabase import create_client, Client
import base64
import numpy as np
from flask import jsonify

SUPABASE_URL = "https://hegohwrmezrtoyujkdov.supabase.co"
SUPABASE_KEY = "YOUR_SUPABASE_ANON_KEY"

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

# -----------------------------
# CONFIG
# -----------------------------
import os

DATABASE_URL = os.environ.get("DATABASE_URL")
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret")

FACES_DIR = "static/faces"
UNKNOWN_DIR = "unknown_faces"
ENCODINGS_FILE = "encodings.pkl"

SENDER_EMAIL = "your_email@gmail.com"
SENDER_PASSWORD = "your_app_password"

UNKNOWN_ENCODINGS = []
LAST_UNKNOWN_SAVE_TIME = {}
UNKNOWN_COOLDOWN = 30
KNOWN_FACE_TOLERANCE = 0.45
UNKNOWN_FACE_TOLERANCE = 0.43

os.makedirs(FACES_DIR, exist_ok=True)
os.makedirs(UNKNOWN_DIR, exist_ok=True)

# -----------------------------
# DATABASE CONNECTION
# -----------------------------
def get_db_connection():
    return psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)

# -----------------------------
# MEDIAPIPE
# -----------------------------
mp_face_detection = mp.solutions.face_detection
face_detector = mp_face_detection.FaceDetection(
    model_selection=0,
    min_detection_confidence=0.6
)

# -----------------------------
# DATABASE SETUP
# -----------------------------
def create_database():
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS students (
        student_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        department TEXT NOT NULL,
        password TEXT NOT NULL,
        parent_name TEXT,
        parent_phone TEXT,
        parent_email TEXT,
        photo TEXT
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS attendance (
        id SERIAL PRIMARY KEY,
        student_id TEXT NOT NULL,
        name TEXT NOT NULL,
        department TEXT NOT NULL,
        date TEXT NOT NULL,
        time TEXT NOT NULL,
        status TEXT DEFAULT 'Present',
        UNIQUE(student_id, date)
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS admins (
        username TEXT PRIMARY KEY,
        password TEXT NOT NULL
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS absence_alerts (
        id SERIAL PRIMARY KEY,
        student_id TEXT NOT NULL,
        alert_date TEXT NOT NULL,
        UNIQUE(student_id, alert_date)
    )
    """)

    cursor.execute("SELECT * FROM admins WHERE username = %s", ("admin",))
    admin = cursor.fetchone()

    if not admin:
        cursor.execute(
            "INSERT INTO admins (username, password) VALUES (%s, %s)",
            ("admin", "1234")
        )

    conn.commit()
    cursor.close()
    conn.close()

create_database()

# -----------------------------
# LOGIN REQUIRED DECORATORS
# -----------------------------
def admin_login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "admin" not in session:
            return redirect(url_for("admin_login"))
        return f(*args, **kwargs)
    return wrapper

def student_login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        sid = kwargs.get("sid")
        if "student_id" not in session:
            return redirect(url_for("student_login"))
        if sid and session.get("student_id") != sid:
            return "Unauthorized access"
        return f(*args, **kwargs)
    return wrapper

# -----------------------------
# CAMERA HELPER
# -----------------------------
def open_camera(camera_index=0):
    cap = cv2.VideoCapture(camera_index, cv2.CAP_DSHOW)

    if not cap.isOpened():
        cap.release()
        cap = cv2.VideoCapture(camera_index)

    if not cap.isOpened():
        return None

    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

    try:
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    except Exception:
        pass

    return cap

# -----------------------------
# EMAIL FUNCTION
# -----------------------------
def send_absent_email(parent_email, student_name):
    if not parent_email:
        return

    subject = "Student Absence Alert"
    message = f"""Dear Parent,

Your child {student_name} has been absent for two consecutive attendance days.

Please contact the college if needed.

Regards,
VisionDB Attendance System
"""

    msg = MIMEText(message)
    msg["Subject"] = subject
    msg["From"] = SENDER_EMAIL
    msg["To"] = parent_email

    try:
        server = smtplib.SMTP("smtp.gmail.com", 587)
        server.starttls()
        server.login(SENDER_EMAIL, SENDER_PASSWORD)
        server.sendmail(SENDER_EMAIL, parent_email, msg.as_string())
        server.quit()
        print("Email sent successfully to", parent_email)
    except Exception as e:
        print("Email error:", e)

# -----------------------------
# ABSENCE CHECK
# -----------------------------
def check_absent_students():
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT student_id, name, parent_email FROM students")
    students = cursor.fetchall()

    cursor.execute("SELECT DISTINCT date FROM attendance ORDER BY date")
    all_dates = [row["date"] for row in cursor.fetchall()]

    if len(all_dates) < 2:
        cursor.close()
        conn.close()
        return

    last_two_dates = all_dates[-2:]
    today = datetime.now().strftime("%Y-%m-%d")

    for student in students:
        student_id = student["student_id"]
        name = student["name"]
        parent_email = student["parent_email"]

        absent_count = 0

        for attendance_date in last_two_dates:
            cursor.execute(
                "SELECT 1 FROM attendance WHERE student_id = %s AND date = %s",
                (student_id, attendance_date)
            )
            record = cursor.fetchone()
            if not record:
                absent_count += 1

        if absent_count == 2:
            cursor.execute(
                "SELECT 1 FROM absence_alerts WHERE student_id = %s AND alert_date = %s",
                (student_id, today)
            )
            already_sent = cursor.fetchone()

            if not already_sent:
                send_absent_email(parent_email, name)
                try:
                    cursor.execute(
                        "INSERT INTO absence_alerts (student_id, alert_date) VALUES (%s, %s)",
                        (student_id, today)
                    )
                    conn.commit()
                except IntegrityError:
                    conn.rollback()

    cursor.close()
    conn.close()

# -----------------------------
# HELPER FUNCTIONS
# -----------------------------
def get_today_date():
    return datetime.now().strftime("%Y-%m-%d")

def student_id_exists(student_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM students WHERE student_id = %s", (student_id,))
    result = cursor.fetchone()
    cursor.close()
    conn.close()
    return result is not None

def get_student_doc(student_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM students WHERE student_id = %s", (student_id,))
    row = cursor.fetchone()
    cursor.close()
    conn.close()
    return dict(row) if row else None

def get_student_details(student_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT name, department FROM students WHERE student_id = %s", (student_id,))
    row = cursor.fetchone()
    cursor.close()
    conn.close()
    if row:
        return row["name"], row["department"]
    return None

def load_known_faces():
    known_encodings = []
    known_ids = []

    if not os.path.exists(FACES_DIR):
        return known_encodings, known_ids

    for file in os.listdir(FACES_DIR):
        path = os.path.join(FACES_DIR, file)

        if not os.path.isfile(path):
            continue

        try:
            image = face_recognition.load_image_file(path)
            encodings = face_recognition.face_encodings(image)

            if len(encodings) == 1:
                known_encodings.append(encodings[0])
                known_ids.append(os.path.splitext(file)[0])
        except Exception:
            continue

    return known_encodings, known_ids

def generate_encodings():
    known_encodings, known_ids = load_known_faces()
    data = {"encodings": known_encodings, "ids": known_ids}

    with open(ENCODINGS_FILE, "wb") as f:
        pickle.dump(data, f)

def is_duplicate_face(new_image_path):
    try:
        new_image = face_recognition.load_image_file(new_image_path)
        new_encoding = face_recognition.face_encodings(new_image)

        if len(new_encoding) == 0:
            return False

        new_encoding = new_encoding[0]

        for file in os.listdir(FACES_DIR):
            old_path = os.path.join(FACES_DIR, file)

            if not os.path.isfile(old_path):
                continue

            if os.path.abspath(old_path) == os.path.abspath(new_image_path):
                continue

            old_image = face_recognition.load_image_file(old_path)
            old_encoding = face_recognition.face_encodings(old_image)

            if len(old_encoding) > 0:
                match = face_recognition.compare_faces(
                    [old_encoding[0]], new_encoding, tolerance=0.45
                )
                if True in match:
                    return True

        return False
    except Exception:
        return False

def get_all_attendance_dates():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT date FROM attendance ORDER BY date")
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    return [row["date"] for row in rows]

def get_attendance_summary_for_student(student_id):
    all_dates = get_all_attendance_dates()
    total_days = len(all_dates)

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT date FROM attendance WHERE student_id = %s",
        (student_id,)
    )
    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    present_dates = sorted({row["date"] for row in rows if row["date"]})
    present_dates_set = set(present_dates)
    absent_dates = [date for date in all_dates if date not in present_dates_set]

    present_days = len(present_dates)
    percentage = round((present_days / total_days) * 100, 2) if total_days > 0 else 0

    return {
        "total_days": total_days,
        "present_days": present_days,
        "absent_days": total_days - present_days,
        "percentage": percentage,
        "present_dates": present_dates,
        "absent_dates": absent_dates
    }

def should_save_unknown_face(face_encoding, cooldown=30, tolerance=0.43):
    global UNKNOWN_ENCODINGS, LAST_UNKNOWN_SAVE_TIME

    current_time = datetime.now().timestamp()

    if len(UNKNOWN_ENCODINGS) == 0:
        UNKNOWN_ENCODINGS.append(face_encoding)
        LAST_UNKNOWN_SAVE_TIME[0] = current_time
        return True

    face_distances = face_recognition.face_distance(UNKNOWN_ENCODINGS, face_encoding)

    if len(face_distances) == 0:
        UNKNOWN_ENCODINGS.append(face_encoding)
        new_index = len(UNKNOWN_ENCODINGS) - 1
        LAST_UNKNOWN_SAVE_TIME[new_index] = current_time
        return True

    best_match_index = face_distances.argmin()
    best_distance = face_distances[best_match_index]

    if best_distance < tolerance:
        last_time = LAST_UNKNOWN_SAVE_TIME.get(best_match_index, 0)
        if current_time - last_time >= cooldown:
            LAST_UNKNOWN_SAVE_TIME[best_match_index] = current_time
            return True
        return False

    UNKNOWN_ENCODINGS.append(face_encoding)
    new_index = len(UNKNOWN_ENCODINGS) - 1
    LAST_UNKNOWN_SAVE_TIME[new_index] = current_time
    return True

def save_unknown_face(frame, top, right, bottom, left):
    face_img = frame[max(0, top):max(0, bottom), max(0, left):max(0, right)]

    if face_img.size == 0:
        return

    current_time = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"unknown_{current_time}.jpg"
    local_path = os.path.join(UNKNOWN_DIR, filename)

    cv2.imwrite(local_path, face_img)

    try:
        with open(local_path, "rb") as f:
            supabase.storage.from_("unknown-faces").upload(
                path=filename,
                file=f,
                file_options={"content-type": "image/jpeg"}
            )

        public_url = supabase.storage.from_("unknown-faces").get_public_url(filename)

        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO unknown_faces (image_name, image_url, captured_at)
            VALUES (%s, %s, %s)
        """, (filename, public_url, datetime.now()))
        conn.commit()
        cursor.close()
        conn.close()

        print("Unknown face uploaded successfully:", public_url)

    except Exception as e:
        print("Error uploading unknown face:", e)

def get_today_attendance_data(search_id=""):
    conn = get_db_connection()
    cursor = conn.cursor()

    if search_id:
        cursor.execute("""
            SELECT student_id, name, department, date, time
            FROM attendance
            WHERE date = %s AND student_id = %s
            ORDER BY time ASC
        """, (get_today_date(), search_id))
    else:
        cursor.execute("""
            SELECT student_id, name, department, date, time
            FROM attendance
            WHERE date = %s
            ORDER BY time ASC
        """, (get_today_date(),))

    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    return [
        {
            "id": row["student_id"],
            "name": row["name"],
            "department": row["department"],
            "date": row["date"],
            "time": row["time"]
        }
        for row in rows
    ]

def get_all_attendance_records():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT student_id, name, department, date, time
        FROM attendance
        ORDER BY date ASC, time ASC
    """)
    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    return [
        [row["student_id"], row["name"], row["department"], row["date"], row["time"]]
        for row in rows
    ]

def get_students_for_template():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT student_id, name, department, password, parent_name, parent_phone, parent_email, photo
        FROM students
        ORDER BY student_id ASC
    """)
    rows = cursor.fetchall()
    cursor.close()
    conn.close()

    return [
        (
            row["student_id"],
            row["name"],
            row["department"],
            row["password"],
            row["parent_name"],
            row["parent_phone"],
            row["parent_email"],
            row["photo"]
        )
        for row in rows
    ]

def get_student_tuple(student_id):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT student_id, name, department, password, parent_name, parent_phone, parent_email, photo
        FROM students
        WHERE student_id = %s
    """, (student_id,))
    row = cursor.fetchone()
    cursor.close()
    conn.close()

    if not row:
        return None

    return (
        row["student_id"],
        row["name"],
        row["department"],
        row["password"],
        row["parent_name"],
        row["parent_phone"],
        row["parent_email"],
        row["photo"]
    )

def build_csv_output(records):
    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(["Student ID", "Name", "Department", "Date", "Time"])

    for row in records:
        writer.writerow([
            row["id"],
            row["name"],
            row["department"],
            row["date"],
            row["time"]
        ])

    byte_output = BytesIO()
    byte_output.write(output.getvalue().encode("utf-8"))
    byte_output.seek(0)
    return byte_output

# -----------------------------
# ADMIN LOGIN
# -----------------------------
@app.route("/", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"].strip()

        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM admins WHERE username = %s AND password = %s",
            (username, password)
        )
        admin = cursor.fetchone()
        cursor.close()
        conn.close()

        if admin:
            session.clear()
            session["admin"] = username
            return redirect(url_for("dashboard"))

        return "Invalid admin login"

    return render_template("login.html")

# -----------------------------
# ADMIN LOGOUT
# -----------------------------
@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("admin_login"))

# -----------------------------
# STUDENT LOGIN
# -----------------------------
@app.route("/student_login", methods=["GET", "POST"])
def student_login():
    if request.method == "POST":
        student_id = request.form["student_id"].strip()
        password = request.form["password"].strip()

        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM students WHERE student_id = %s AND password = %s",
            (student_id, password)
        )
        student = cursor.fetchone()
        cursor.close()
        conn.close()

        if student:
            session.clear()
            session["student_id"] = student_id
            return redirect(url_for("student_dashboard", sid=student_id))

        return "Invalid Student Login"

    return render_template("student_login.html")

# -----------------------------
# STUDENT LOGOUT
# -----------------------------
@app.route("/student_logout")
def student_logout():
    session.pop("student_id", None)
    return redirect(url_for("student_login"))

# -----------------------------
# STUDENT DASHBOARD
# -----------------------------
@app.route("/student_dashboard/<sid>")
@student_login_required
def student_dashboard(sid):
    student = get_student_doc(sid)

    if student:
        summary = get_attendance_summary_for_student(sid)

        return render_template(
            "student_dashboard.html",
            student_id=sid,
            name=student.get("name", ""),
            department=student.get("department", ""),
            summary=summary
        )

    return "Student not found"

# -----------------------------
# ADMIN DASHBOARD
# -----------------------------
@app.route("/dashboard")
@admin_login_required
def dashboard():
    today = get_today_date()
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT COUNT(*) AS total FROM students")
    total_students = cursor.fetchone()["total"]

    cursor.execute("SELECT COUNT(DISTINCT student_id) AS total FROM attendance WHERE date = %s", (today,))
    total_present = cursor.fetchone()["total"]

    cursor.close()
    conn.close()

    total_absent = max(total_students - total_present, 0)

    return render_template(
        "dashboard.html",
        students=total_students,
        present=total_present,
        absent=total_absent
    )

# -----------------------------
# VIEW ALL STUDENTS
# -----------------------------
@app.route("/students")
@admin_login_required
def view_students():
    students = get_students_for_template()
    return render_template("students.html", students=students)

# -----------------------------
# VIEW ATTENDANCE
# -----------------------------
@app.route("/attendance_records")
@admin_login_required
def view_attendance():
    records = get_all_attendance_records()
    return render_template("attendance.html", data=records)

# -----------------------------
# STUDENT REPORT
# -----------------------------
@app.route("/student/<student_id>")
@admin_login_required
def student_report(student_id):
    student = get_student_tuple(student_id)

    if not student:
        return "Student not found"

    summary = get_attendance_summary_for_student(student_id)

    records = []
    for date_value in summary["present_dates"]:
        records.append((date_value, "Present"))
    for date_value in summary["absent_dates"]:
        records.append((date_value, "Absent"))

    records.sort(key=lambda x: x[0])

    return render_template(
        "student_report.html",
        student=student,
        parent=(None, None, student[4], student[5], student[6]),
        records=records,
        present=summary["present_days"],
        absent=summary["absent_days"],
        percentage=summary["percentage"]
    )

# -----------------------------
# REGISTER STUDENT
# -----------------------------
@app.route("/register", methods=["GET", "POST"])
@admin_login_required
def register():
    if request.method == "POST":
        name = request.form["name"].strip()
        student_id = request.form["student_id"].strip()
        department = request.form["department"].strip()
        password = request.form["password"].strip()
        parent_name = request.form.get("parent_name", "").strip()
        parent_phone = request.form.get("parent_phone", "").strip()
        parent_email = request.form.get("parent_email", "").strip()

        if not name or not student_id or not department or not password:
            return "All required fields must be filled"

        if student_id_exists(student_id):
            return "Student ID already exists"

        cap = open_camera(0)
        if cap is None:
            return "Unable to open camera"

        file_path = os.path.join(FACES_DIR, f"{student_id}.jpg")
        captured = False

        while True:
            ret, frame = cap.read()

            if not ret or frame is None:
                cap.release()
                cv2.destroyAllWindows()
                return "Camera not working properly"

            frame = cv2.flip(frame, 1)

            cv2.putText(
                frame,
                "Press SPACE to capture | ESC to cancel",
                (20, 30),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 255, 255),
                2
            )

            cv2.imshow("Register Face", frame)
            key = cv2.waitKey(1) & 0xFF

            if key == 32:
                cv2.imwrite(file_path, frame)
                captured = True
                break
            elif key == 27:
                break

        cap.release()
        cv2.destroyAllWindows()

        if not captured:
            return "Face registration cancelled"

        try:
            image = face_recognition.load_image_file(file_path)
            face_locations = face_recognition.face_locations(image)

            if len(face_locations) == 0:
                if os.path.exists(file_path):
                    os.remove(file_path)
                return "No face detected. Please try again."

            if len(face_locations) > 1:
                if os.path.exists(file_path):
                    os.remove(file_path)
                return "Multiple faces detected. Please capture only one face."

            if is_duplicate_face(file_path):
                if os.path.exists(file_path):
                    os.remove(file_path)
                return "Duplicate face detected. Student already exists."

            conn = get_db_connection()
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO students (
                    student_id, name, department, password,
                    parent_name, parent_phone, parent_email, photo
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                student_id,
                name,
                department,
                password,
                parent_name,
                parent_phone,
                parent_email,
                f"{student_id}.jpg"
            ))
            conn.commit()
            cursor.close()
            conn.close()

            generate_encodings()
            return redirect(url_for("dashboard"))

        except IntegrityError:
            if os.path.exists(file_path):
                os.remove(file_path)
            return "Student ID already exists"

        except Exception as e:
            if os.path.exists(file_path):
                os.remove(file_path)
            return f"Error while saving student: {str(e)}"

    return render_template("register.html")

# -----------------------------
# ATTENDANCE SYSTEM
# -----------------------------
@app.route("/attendance")
@admin_login_required
def attendance():
    global UNKNOWN_ENCODINGS, LAST_UNKNOWN_SAVE_TIME
    UNKNOWN_ENCODINGS = []
    LAST_UNKNOWN_SAVE_TIME = {}

    known_encodings, known_ids = load_known_faces()

    if len(known_encodings) == 0:
        return "No registered faces found. Please register students first."

    cap = open_camera(0)
    if cap is None:
        return "Unable to open camera"

    conn = get_db_connection()
    cursor = conn.cursor()

    while True:
        ret, frame = cap.read()

        if not ret or frame is None:
            break

        frame = cv2.flip(frame, 1)

        small_frame = cv2.resize(frame, (0, 0), fx=0.5, fy=0.5)
        rgb_small = cv2.cvtColor(small_frame, cv2.COLOR_BGR2RGB)

        face_locations = []
        face_encodings = []

        results = face_detector.process(rgb_small)

        if results.detections:
            for detection in results.detections:
                bbox = detection.location_data.relative_bounding_box
                h, w, _ = rgb_small.shape

                x1 = max(int(bbox.xmin * w), 0)
                y1 = max(int(bbox.ymin * h), 0)
                x2 = min(int((bbox.xmin + bbox.width) * w), w)
                y2 = min(int((bbox.ymin + bbox.height) * h), h)

                if x2 > x1 and y2 > y1:
                    face_locations.append((y1, x2, y2, x1))

        if face_locations:
            try:
                face_encodings = face_recognition.face_encodings(rgb_small, face_locations)
            except Exception:
                face_encodings = []

        total_faces = len(face_locations)
        recognized_faces = 0
        unknown_faces = 0

        for (top, right, bottom, left), encoding in zip(face_locations, face_encodings):
            top *= 2
            right *= 2
            bottom *= 2
            left *= 2

            name_display = "Unknown"
            box_color = (0, 0, 255)
            matched_student_id = None

            if len(known_encodings) > 0:
                face_distances = face_recognition.face_distance(known_encodings, encoding)

                if len(face_distances) > 0:
                    best_match_index = face_distances.argmin()
                    best_distance = face_distances[best_match_index]

                    if best_distance < KNOWN_FACE_TOLERANCE:
                        matched_student_id = known_ids[best_match_index]

            if matched_student_id:
                recognized_faces += 1
                box_color = (0, 255, 0)

                student_data = get_student_details(matched_student_id)
                if student_data:
                    student_name, department = student_data
                    name_display = f"{student_name} ({matched_student_id})"
                else:
                    student_name = matched_student_id
                    department = "Unknown"
                    name_display = matched_student_id

                date_now = get_today_date()
                time_now = datetime.now().strftime("%H:%M:%S")

                cursor.execute(
                    "SELECT 1 FROM attendance WHERE student_id = %s AND date = %s",
                    (matched_student_id, date_now)
                )
                already_marked = cursor.fetchone()

                if not already_marked:
                    try:
                        cursor.execute("""
                            INSERT INTO attendance (student_id, name, department, date, time, status)
                            VALUES (%s, %s, %s, %s, %s, %s)
                        """, (
                            matched_student_id,
                            student_name,
                            department,
                            date_now,
                            time_now,
                            "Present"
                        ))
                        conn.commit()
                    except IntegrityError:
                        conn.rollback()

            else:
                unknown_faces += 1

                if should_save_unknown_face(
                    encoding,
                    cooldown=UNKNOWN_COOLDOWN,
                    tolerance=UNKNOWN_FACE_TOLERANCE
                ):
                    save_unknown_face(frame, top, right, bottom, left)

            cv2.rectangle(frame, (left, top), (right, bottom), box_color, 2)
            cv2.putText(
                frame,
                name_display,
                (left, max(30, top - 10)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                box_color,
                2
            )

        cv2.putText(frame, f"Faces: {total_faces}", (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 0), 2)
        cv2.putText(frame, f"Recognized: {recognized_faces}", (10, 60),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)
        cv2.putText(frame, f"Unknown: {unknown_faces}", (10, 90),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
        cv2.putText(frame, "Press ESC to Exit", (10, 120),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)

        cv2.imshow("Face Attendance System", frame)

        key = cv2.waitKey(1) & 0xFF
        if key == 27:
            break

    cap.release()
    cv2.destroyAllWindows()
    cursor.close()
    conn.close()

    check_absent_students()
    return redirect(url_for("dashboard"))

# -----------------------------
# REPORT PAGE
# -----------------------------
@app.route("/report", methods=["GET", "POST"])
@admin_login_required
def report():
    search_id = ""

    if request.method == "POST":
        search_id = request.form.get("student_id", "").strip()
    else:
        search_id = request.args.get("student_id", "").strip()

    data = get_today_attendance_data(search_id)
    summary = None

    if search_id and student_id_exists(search_id):
        summary = get_attendance_summary_for_student(search_id)

    return render_template(
        "report.html",
        records=data,
        summary=summary,
        search_id=search_id
    )

# -----------------------------
# EXPORT TO EXCEL
# -----------------------------
@app.route("/export_excel")
@admin_login_required
def export_excel():
    search_id = request.args.get("student_id", "").strip()
    data = get_today_attendance_data(search_id)

    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance Report"

    ws.append(["Student ID", "Name", "Department", "Date", "Time"])

    for row in data:
        ws.append([
            row["id"],
            row["name"],
            row["department"],
            row["date"],
            row["time"]
        ])

    output = BytesIO()
    wb.save(output)
    output.seek(0)

    return send_file(
        output,
        as_attachment=True,
        download_name="attendance_report.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

# -----------------------------
# EXPORT TO PDF
# -----------------------------
@app.route("/export_pdf")
@admin_login_required
def export_pdf():
    search_id = request.args.get("student_id", "").strip()
    data = get_today_attendance_data(search_id)

    output = BytesIO()
    pdf = pdf_canvas.Canvas(output, pagesize=A4)
    width, height = A4

    y = height - 50

    pdf.setFont("Helvetica-Bold", 16)
    pdf.drawString(200, y, "Attendance Report")
    y -= 30

    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(40, y, "Student ID")
    pdf.drawString(120, y, "Name")
    pdf.drawString(230, y, "Department")
    pdf.drawString(350, y, "Date")
    pdf.drawString(440, y, "Time")
    y -= 20

    pdf.setFont("Helvetica", 10)

    if not data:
        pdf.drawString(40, y, "No attendance records found.")
    else:
        for row in data:
            if y < 50:
                pdf.showPage()
                y = height - 50

                pdf.setFont("Helvetica-Bold", 10)
                pdf.drawString(40, y, "Student ID")
                pdf.drawString(120, y, "Name")
                pdf.drawString(230, y, "Department")
                pdf.drawString(350, y, "Date")
                pdf.drawString(440, y, "Time")
                y -= 20
                pdf.setFont("Helvetica", 10)

            pdf.drawString(40, y, str(row["id"])[:12])
            pdf.drawString(120, y, str(row["name"])[:18])
            pdf.drawString(230, y, str(row["department"])[:18])
            pdf.drawString(350, y, str(row["date"])[:15])
            pdf.drawString(440, y, str(row["time"])[:10])
            y -= 20

    pdf.save()
    output.seek(0)

    return send_file(
        output,
        as_attachment=True,
        download_name="attendance_report.pdf",
        mimetype="application/pdf"
    )


# -----------------------------
# DOWNLOAD TODAY ATTENDANCE CSV
# -----------------------------
@app.route("/download")
@admin_login_required
def download():
    data = get_today_attendance_data()
    if not data:
        return "No attendance records found for today"

    output = build_csv_output(data)

    return send_file(
        output,
        as_attachment=True,
        download_name=f"attendance_{get_today_date()}.csv",
        mimetype="text/csv"
    )

# -----------------------------
# ATTENDANCE PERCENTAGE
# -----------------------------
@app.route("/percentage")
@admin_login_required
def percentage():
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT student_id, name FROM students ORDER BY student_id ASC")
    students = cursor.fetchall()

    all_dates = get_all_attendance_dates()
    total_days = len(all_dates)
    data = []

    for student in students:
        student_id = student["student_id"]
        name = student["name"]

        cursor.execute(
            "SELECT COUNT(*) AS total FROM attendance WHERE student_id = %s",
            (student_id,)
        )
        present_days = cursor.fetchone()["total"]

        percentage_value = round((present_days / total_days) * 100, 2) if total_days > 0 else 0

        data.append({
            "id": student_id,
            "name": name,
            "present_days": present_days,
            "total_days": total_days,
            "percentage": percentage_value
        })

    cursor.close()
    conn.close()
    return render_template("percentage.html", records=data)

# -----------------------------
# CHANGE ADMIN PASSWORD
# -----------------------------
@app.route("/change_admin_password", methods=["GET", "POST"])
@admin_login_required
def change_admin_password():
    if request.method == "POST":
        username = request.form["username"].strip()
        old_password = request.form["old_password"].strip()
        new_password = request.form["new_password"].strip()

        if not new_password:
            return "New password cannot be empty"

        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM admins WHERE username = %s AND password = %s",
            (username, old_password)
        )
        result = cursor.fetchone()

        if result:
            cursor.execute(
                "UPDATE admins SET password = %s WHERE username = %s",
                (new_password, username)
            )
            conn.commit()
            cursor.close()
            conn.close()
            return "Admin Password Changed Successfully"

        cursor.close()
        conn.close()
        return "Old Password Incorrect"

    return render_template("change_admin_password.html")

# -----------------------------
# CHANGE STUDENT PASSWORD
# -----------------------------
@app.route("/change_student_password", methods=["GET", "POST"])
def change_student_password():
    if request.method == "POST":
        student_id = request.form["student_id"].strip()
        old_password = request.form.get("old_password", "").strip()
        new_password = request.form["new_password"].strip()

        if not new_password:
            return "New password cannot be empty"

        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT * FROM students WHERE student_id = %s AND password = %s",
            (student_id, old_password)
        )
        student = cursor.fetchone()

        if student:
            cursor.execute(
                "UPDATE students SET password = %s WHERE student_id = %s",
                (new_password, student_id)
            )
            conn.commit()
            cursor.close()
            conn.close()
            return "Student password changed successfully"

        cursor.close()
        conn.close()
        return "Student ID or old password is incorrect"

    return render_template("change_student_password.html")

# -----------------------------
# EDIT STUDENT
# -----------------------------
@app.route("/edit_student/<student_id>", methods=["GET", "POST"])
@admin_login_required
def edit_student(student_id):
    student = get_student_tuple(student_id)
    if not student:
        return "Student not found"

    if request.method == "POST":
        name = request.form["name"].strip()
        department = request.form["department"].strip()
        password = request.form["password"].strip()
        parent_name = request.form["parent_name"].strip()
        parent_phone = request.form["parent_phone"].strip()
        parent_email = request.form["parent_email"].strip()

        conn = get_db_connection()
        cursor = conn.cursor()

        cursor.execute("""
            UPDATE students
            SET name = %s, department = %s, password = %s, parent_name = %s, parent_phone = %s, parent_email = %s
            WHERE student_id = %s
        """, (
            name, department, password, parent_name, parent_phone, parent_email, student_id
        ))

        cursor.execute("""
            UPDATE attendance
            SET name = %s, department = %s
            WHERE student_id = %s
        """, (
            name, department, student_id
        ))

        conn.commit()
        cursor.close()
        conn.close()

        return redirect(url_for("view_students"))

    return render_template("edit_student.html", student=student)

# -----------------------------
# DELETE STUDENT
# -----------------------------
@app.route("/delete_student/<student_id>")
@admin_login_required
def delete_student(student_id):
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute("DELETE FROM students WHERE student_id = %s", (student_id,))
    cursor.execute("DELETE FROM attendance WHERE student_id = %s", (student_id,))
    cursor.execute("DELETE FROM absence_alerts WHERE student_id = %s", (student_id,))

    conn.commit()
    cursor.close()
    conn.close()

    photo_path = os.path.join(FACES_DIR, f"{student_id}.jpg")
    if os.path.exists(photo_path):
        os.remove(photo_path)

    generate_encodings()
    return redirect(url_for("view_students"))

# -----------------------------
# AUTHOR PAGE
# -----------------------------
@app.route("/author")
@admin_login_required
def author():
    author_data = {
        "full_name": "Your Name",
        "role": "Project Developer",
        "college_name": "Your College Name",
        "department": "Your Department",
        "email": "your_email@gmail.com",
        "phone": "Your Phone Number",
        "project_title": "VisionDB - Smart Attendance System using Face Recognition",
        "guide_name": "Your Guide Name"
    }
    return render_template("author.html", author=author_data)
@app.route("/camera")
@admin_login_required
def camera_page():
    return render_template("camera.html")

@app.route("/process_attendance", methods=["POST"])
@admin_login_required
def process_attendance():
    data = request.get_json()

    if not data or "image" not in data:
        return jsonify({"message": "No image received"})

    image_data = data["image"]

    try:
        header, encoded = image_data.split(",", 1)
        image_bytes = base64.b64decode(encoded)
        np_arr = np.frombuffer(image_bytes, np.uint8)
        frame = cv2.imdecode(np_arr, cv2.IMREAD_COLOR)

        if frame is None:
            return jsonify({"message": "Image decode failed"})

        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

        known_encodings, known_ids = load_known_faces()

        if len(known_encodings) == 0:
            return jsonify({"message": "No registered faces found"})

        face_locations = face_recognition.face_locations(rgb_frame)
        face_encodings = face_recognition.face_encodings(rgb_frame, face_locations)

        if not face_encodings:
            return jsonify({"message": "No face detected"})

        conn = get_db_connection()
        cursor = conn.cursor()

        messages = []

        for encoding in face_encodings:
            matched_student_id = None

            face_distances = face_recognition.face_distance(known_encodings, encoding)
            if len(face_distances) > 0:
                best_match_index = face_distances.argmin()
                best_distance = face_distances[best_match_index]

                if best_distance < KNOWN_FACE_TOLERANCE:
                    matched_student_id = known_ids[best_match_index]

            if matched_student_id:
                student_data = get_student_details(matched_student_id)

                if student_data:
                    student_name, department = student_data
                else:
                    student_name = matched_student_id
                    department = "Unknown"

                date_now = get_today_date()
                time_now = datetime.now().strftime("%H:%M:%S")

                cursor.execute(
                    "SELECT 1 FROM attendance WHERE student_id = %s AND date = %s",
                    (matched_student_id, date_now)
                )
                already_marked = cursor.fetchone()

                if not already_marked:
                    cursor.execute("""
                        INSERT INTO attendance (student_id, name, department, date, time, status)
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (
                        matched_student_id,
                        student_name,
                        department,
                        date_now,
                        time_now,
                        "Present"
                    ))
                    conn.commit()
                    messages.append(f"Attendance marked for {student_name} ({matched_student_id})")
                else:
                    messages.append(f"Attendance already marked for {student_name} ({matched_student_id})")
            else:
                messages.append("Unknown face detected")

        cursor.close()
        conn.close()

        return jsonify({"message": " | ".join(messages)})

    except Exception as e:
        return jsonify({"message": f"Error: {str(e)}"})

# -----------------------------
# RUN SERVER
# -----------------------------
if __name__ == "__main__":
    app.run(debug=True)