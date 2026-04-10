import sqlite3

DB_NAME = "attendance.db"

def get_connection():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn

def create_tables():
    conn = get_connection()
    cursor = conn.cursor()

    # Author/Admin table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS author_details (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name TEXT NOT NULL,
        role TEXT NOT NULL,
        email TEXT,
        phone TEXT,
        college_name TEXT,
        department TEXT,
        project_title TEXT,
        guide_name TEXT
    )
    """)

    # Students table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS students (
        student_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        department TEXT NOT NULL,
        year TEXT,
        section TEXT,
        email TEXT,
        phone TEXT,
        photo_path TEXT
    )
    """)

    # Attendance table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS attendance (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id TEXT NOT NULL,
        date TEXT NOT NULL,
        time TEXT NOT NULL,
        status TEXT NOT NULL,
        FOREIGN KEY (student_id) REFERENCES students(student_id)
    )
    """)

    conn.commit()
    conn.close()

def insert_default_author():
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM author_details")
    existing = cursor.fetchone()

    if not existing:
        cursor.execute("""
        INSERT INTO author_details
        (full_name, role, email, phone, college_name, department, project_title, guide_name)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            "Sudheer",
            "Project Author",
            "yourmail@gmail.com",
            "9876543210",
            "Your College Name",
            "CSE",
            "AI Face Recognition Attendance System",
            "Guide Name"
        ))

    conn.commit()
    conn.close()

if __name__ == "__main__":
    create_tables()
    insert_default_author()
    print("Database created successfully.")