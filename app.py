from __future__ import annotations

import html
import uuid
from datetime import date, datetime, time
from pathlib import Path

import pandas as pd
import streamlit as st

from backend import (
    assign_invigilators,
    create_attendance_report_pdf,
    create_attendance_excel_report,
    create_examination_pdf,
    create_excel_report,
    create_hall_tickets_pdf,
    create_invigilator_pdf,
    create_seating_pdf,
    create_student_directory_pdf,
    detect_exam_clashes,
    generate_seating,
    normalize_students,
    read_json_records,
    write_csv_frame,
    write_json_records,
)


st.set_page_config(page_title="Smart Exam Hall", page_icon="🎓", layout="wide")

ROOT = Path(__file__).parent
DATA_DIR = ROOT / "data"
STORE_PATHS = {
    "exams": DATA_DIR / "exams.json",
    "attendance_records": DATA_DIR / "attendance.json",
    "invigilators": DATA_DIR / "invigilators.json",
    "announcements": DATA_DIR / "announcements.json",
    "settings": DATA_DIR / "settings.json",
}
ROSTER_PATH = DATA_DIR / "student_roster.csv"
DEFAULT_SETTINGS = {
    "application_name": "Smart Exam Hall",
    "college_name": "IBMR · Pune",
    "theme": "Blue + violet",
    "default_hall": "Main Hall A",
    "hall_rows": 5,
    "benches_per_row": 6,
    "require_division_column": False,
}


def load_records(key: str) -> list[dict]:
    try:
        return read_json_records(STORE_PATHS[key])
    except (OSError, ValueError) as error:
        st.error(f"Saved {key.replace('_', ' ')} could not be loaded: {error}")
        return []


def save_records(key: str) -> bool:
    try:
        records = [st.session_state[key]] if key == "settings" else st.session_state[key]
        write_json_records(STORE_PATHS[key], records)
        return True
    except (OSError, ValueError) as error:
        st.error(f"Could not save {key.replace('_', ' ')}: {error}")
        return False


def record_activity(message: str) -> None:
    history = st.session_state.setdefault("activity", [])
    history.insert(0, {"time": datetime.now().strftime("%d %b %Y · %H:%M"), "message": message})
    del history[20:]


def save_roster(frame: pd.DataFrame) -> bool:
    try:
        write_csv_frame(ROSTER_PATH, frame)
    except OSError as error:
        st.error(f"Could not save the roster: {error}")
        return False
    st.session_state.students = frame
    return True


def invalidate_seating() -> None:
    st.session_state.seating = None
    st.info("The roster changed. Generate a fresh seating plan to update assignments.")


def current_exam_record(exam_id: str | None) -> dict | None:
    return next((exam for exam in st.session_state.exams if exam["id"] == exam_id), None)


def next_invigilator_id(records: list[dict]) -> str:
    existing_numbers = [
        int(str(record.get("id", ""))[3:])
        for record in records
        if str(record.get("id", "")).startswith("INV")
        and str(record.get("id", ""))[3:].isdigit()
    ]
    return f"INV{max(existing_numbers, default=0) + 1:03d}"


def examination_status(exam: dict, today: date | None = None, now: time | None = None) -> str:
    today = today or date.today()
    now = now or datetime.now().time()
    try:
        exam_date = date.fromisoformat(str(exam.get("date", "")))
        start_time = time.fromisoformat(str(exam.get("start_time", "00:00")))
        end_time = time.fromisoformat(str(exam.get("end_time", "23:59")))
    except ValueError:
        return "Upcoming"
    if exam_date < today:
        return "Completed"
    if exam_date > today or now < start_time:
        return "Upcoming"
    return "Ongoing" if now < end_time else "Completed"


def attendance_status(exam_id: str, roll_no: str) -> str:
    record = next(
        (item for item in st.session_state.attendance_records
         if item.get("exam_id") == exam_id and item.get("roll_no") == roll_no),
        None,
    )
    return record.get("status", "Absent") if record else "Absent"


def set_attendance_status(exam_id: str, roll_no: str, status: str) -> None:
    marked_at = datetime.now().isoformat(timespec="minutes")
    existing = next(
        (item for item in st.session_state.attendance_records
         if item.get("exam_id") == exam_id and item.get("roll_no") == roll_no),
        None,
    )
    if existing:
        existing.update({"status": status, "marked_at": marked_at})
    else:
        st.session_state.attendance_records.append({
            "exam_id": exam_id, "roll_no": roll_no, "status": status, "marked_at": marked_at,
        })
    save_records("attendance_records")
    student = st.session_state.students.loc[
        st.session_state.students.roll_no == roll_no, "name"
    ]
    label = student.iloc[0] if not student.empty else roll_no
    record_activity(f"{label} marked {status.lower()}.")


def clear_attendance_status(exam_id: str, roll_no: str) -> None:
    st.session_state.attendance_records = [
        record for record in st.session_state.attendance_records
        if not (record.get("exam_id") == exam_id and record.get("roll_no") == roll_no)
    ]
    save_records("attendance_records")
    record_activity(f"Check-in for roll number {roll_no} was undone.")


@st.dialog("Confirm examination deletion")
def confirm_exam_deletion(exam_id: str) -> None:
    exam = current_exam_record(exam_id)
    if exam is None:
        st.info("This examination is no longer available.")
        return
    st.warning(f"Delete **{exam['name']}**? This only removes this examination record.")
    confirm_col, cancel_col = st.columns(2)
    if confirm_col.button("Delete examination", type="primary", key=f"confirm_delete_{exam_id}"):
        previous_records = st.session_state.exams
        st.session_state.exams = [item for item in previous_records if item["id"] != exam_id]
        if save_records("exams"):
            if st.session_state.get("active_exam_id") == exam_id:
                st.session_state.active_exam_id = "__manual__"
            st.session_state.pop("pending_exam_delete_id", None)
            st.session_state.pop("view_exam_id", None)
            st.session_state.pop("exam_editor_id", None)
            record_activity(f"{exam['name']} examination deleted.")
            st.success("Examination deleted.")
            st.rerun()
        st.session_state.exams = previous_records
    if cancel_col.button("Cancel", key=f"cancel_delete_{exam_id}"):
        st.session_state.pop("pending_exam_delete_id", None)
        st.rerun()


@st.dialog("Confirm invigilator deletion")
def confirm_invigilator_deletion(invigilator_id: str) -> None:
    invigilator = next(
        (item for item in st.session_state.invigilators if item.get("id") == invigilator_id),
        None,
    )
    if invigilator is None:
        st.info("This invigilator is no longer available.")
        return
    st.warning(f"Delete **{invigilator['name']} ({invigilator_id})**? This removes only this invigilator record.")
    confirm_col, cancel_col = st.columns(2)
    if confirm_col.button("Delete invigilator", type="primary", key=f"confirm_invigilator_delete_{invigilator_id}"):
        previous_records = st.session_state.invigilators
        st.session_state.invigilators = [
            item for item in previous_records if item.get("id") != invigilator_id
        ]
        if save_records("invigilators"):
            st.session_state.pop("pending_invigilator_delete_id", None)
            st.session_state.pop("view_invigilator_id", None)
            st.session_state.pop("edit_invigilator_id", None)
            record_activity(f"{invigilator['name']} removed from invigilator duties.")
            st.success("Invigilator deleted.")
            st.rerun()
        st.session_state.invigilators = previous_records
    if cancel_col.button("Cancel", key=f"cancel_invigilator_delete_{invigilator_id}"):
        st.session_state.pop("pending_invigilator_delete_id", None)
        st.rerun()


def dataframe_excel(frame: pd.DataFrame, sheet_name: str = "Records") -> bytes:
    import io

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        frame.to_excel(writer, sheet_name=sheet_name[:31], index=False)
    return output.getvalue()


def seating_notifications(seating: pd.DataFrame, exam: dict) -> pd.DataFrame:
    notices = []
    for record in seating.to_dict("records"):
        for seat_number in (1, 2):
            roll_no = record[f"Seat_{seat_number}_Roll"]
            if roll_no:
                notices.append({
                    "Roll_No": roll_no,
                    "Name": record[f"Seat_{seat_number}_Name"],
                    "Division": record[f"Seat_{seat_number}_Division"],
                    "Exam": exam["name"],
                    "Date": exam["date"].strftime("%d %b %Y"),
                    "Session": exam.get("session", ""),
                    "Hall": record["Hall"],
                    "Row": record["Row"],
                    "Bench": record["Bench"],
                    "Seat": seat_number,
                    "Message": (
                        f"{exam['name']} is scheduled for {exam['date'].strftime('%d %b %Y')} "
                        f"({exam.get('session', 'session')}). Report to {record['Hall']}, "
                        f"row {record['Row']}, bench {record['Bench']}, seat {seat_number}."
                    ),
                })
    return pd.DataFrame(notices)


def style_page(theme: str) -> None:
    accent = "#3158d5" if theme == "Blue + violet" else "#087f75"
    accent_end = "#7854d8" if theme == "Blue + violet" else "#3a9a72"
    st.markdown(
        f"""
        <style>
        @import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Manrope:wght@500;600;700;800&display=swap');
        :root {{ --accent:{accent}; --accent-end:{accent_end}; --ink:#19233b; --muted:#69748c; --line:#e4e8f1; --paper:#f6f7fb; }}
        html, body, [class*="css"] {{ font-family:'DM Sans',sans-serif; color:var(--ink); }}
        .stApp {{ background:var(--paper); }}
        [data-testid="stSidebar"] {{ background:linear-gradient(165deg,#172448 0%,#263569 56%,#42377d 100%); }}
        [data-testid="stSidebar"] * {{ color:#f6f7ff; }}
        [data-testid="stSidebar"] [data-testid="stCaptionContainer"] {{ color:#bbc5e8; }}
        [data-testid="stSidebar"] hr {{ border-color:#53608a; }}
        .block-container {{ max-width:1500px; padding-top:1.55rem; padding-bottom:3rem; }}
        h1,h2,h3 {{ font-family:'Manrope',sans-serif; letter-spacing:0 !important; color:var(--ink); }}
        h1 {{ font-size:2rem !important; }}
        .hero {{ background:linear-gradient(112deg,#2448b7 0%,#4b48bd 54%,#7652ca 100%); color:#fff; padding:24px 28px; border-radius:12px; margin-bottom:22px; box-shadow:0 12px 28px #3447a51c; }}
        .hero h1 {{ color:#fff; margin:4px 0 5px; font-size:29px !important; }}
        .hero p {{ color:#e4e9ff; margin:0; font-size:14px; }}
        .eyebrow {{ color:#53658d; text-transform:uppercase; font-weight:700; font-size:10px; letter-spacing:1.2px; }}
        .hero .eyebrow {{ color:#d5ddff; }}
        .metric-card {{ background:#fff; border:1px solid var(--line); border-radius:10px; padding:15px 17px; min-height:104px; box-shadow:0 3px 12px #24345b08; }}
        .metric-label {{ color:var(--muted); font-size:11px; font-weight:700; text-transform:uppercase; letter-spacing:.5px; }}
        .metric-value {{ font:800 27px 'Manrope',sans-serif; margin-top:7px; color:var(--ink); }}
        .metric-note {{ color:var(--muted); font-size:11px; margin-top:3px; }}
        .panel {{ background:#fff; border:1px solid var(--line); border-radius:10px; padding:17px 18px; }}
        .seat-card {{ background:#fff; border:1px solid #dfe4ef; border-radius:9px; padding:10px; min-height:94px; margin:5px 0; }}
        .seat-card.allocated {{ background:#edf2ff; border-color:#8a9ee4; }}
        .seat-card.present {{ background:#e9f8f2; border-color:#48a985; }}
        .seat-card.absent {{ background:#fff1f0; border-color:#dc817b; }}
        .seat-card.empty {{ background:#f0f2f6; border-style:dashed; color:#98a0b0; }}
        .seat-label {{ color:#71809a; font-size:10px; text-transform:uppercase; font-weight:700; }}
        .seat-roll {{ font:700 12px 'Manrope',sans-serif; overflow-wrap:anywhere; margin-top:5px; }}
        .seat-name {{ font-size:11px; overflow-wrap:anywhere; color:#59667f; }}
        .section-note {{ color:var(--muted); font-size:13px; }}
        .exam-table-shell {{ width:100%; overflow-x:auto; border:1px solid var(--line); border-radius:10px; background:#fff; box-shadow:0 4px 16px #24345b0a; }}
        .exam-table {{ width:100%; min-width:1250px; border-collapse:separate; border-spacing:0; font-size:12px; }}
        .exam-table th {{ background:#f3f5fb; color:#64708a; font-size:10px; font-weight:700; text-transform:uppercase; white-space:nowrap; padding:13px 12px; border-bottom:1px solid var(--line); text-align:left; }}
        .exam-table td {{ padding:13px 12px; border-bottom:1px solid #edf0f6; color:#2e3952; vertical-align:middle; white-space:nowrap; }}
        .exam-table tbody tr:last-child td {{ border-bottom:0; }}
        .exam-table tbody tr:hover {{ background:#f7f8ff; }}
        .exam-name {{ font-weight:700; color:#202b45; }}
        .exam-status {{ display:inline-flex; align-items:center; border-radius:999px; padding:4px 9px; font-size:10px; font-weight:700; }}
        .exam-status.upcoming {{ color:#2357b7; background:#e9f1ff; }}
        .exam-status.ongoing {{ color:#14744f; background:#e3f7ed; }}
        .exam-status.completed {{ color:#626c7e; background:#eef0f4; }}
        .exam-actions {{ color:#4d56bd; font-weight:700; }}
        .exam-empty {{ padding:32px 18px; border:1px dashed #cbd3e5; border-radius:10px; background:#fff; text-align:center; color:#69748c; }}
        div[data-testid="stButton"] button {{ border-radius:8px; border:1px solid #cad4ed; transition:transform .15s ease, box-shadow .15s ease; }}
        div[data-testid="stButton"] button:hover {{ transform:translateY(-1px); box-shadow:0 5px 14px #253d8619; border-color:var(--accent); }}
        div[data-testid="stButton"] button[kind="primary"] {{ background:linear-gradient(105deg,var(--accent),var(--accent-end)); border:0; color:#fff; }}
        div[data-testid="stDownloadButton"] button {{ border-radius:8px; background:#eaf7f0; border:1px solid #a8d7ba; color:#17633b; }}
        div[data-testid="stDownloadButton"] button:hover {{ background:#d9f0e2; border-color:#68b686; }}
        div[data-testid="stTextInput"] input, div[data-testid="stNumberInput"] input, div[data-testid="stDateInput"] input {{ border-radius:7px; }}
        [data-testid="stDataFrame"] {{ border:1px solid var(--line); border-radius:9px; overflow:hidden; }}
        @media (max-width: 720px) {{ .block-container {{ padding:1rem .75rem 2rem; }} .hero {{ padding:19px; }} .hero h1 {{ font-size:23px !important; }} }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def metric_card(label: str, value: str, note: str = "") -> None:
    st.markdown(
        f'<div class="metric-card"><div class="metric-label">{label}</div>'
        f'<div class="metric-value">{value}</div><div class="metric-note">{note}</div></div>',
        unsafe_allow_html=True,
    )


def initialize_state() -> None:
    if "students" not in st.session_state:
        source = ROSTER_PATH if ROSTER_PATH.exists() else ROOT / "students.csv"
        try:
            st.session_state.students = normalize_students(pd.read_csv(source))
        except (OSError, ValueError, pd.errors.ParserError) as error:
            st.session_state.students = pd.DataFrame(columns=["roll_no", "name", "division"])
            st.session_state.roster_error = str(error)
    for key in ("exams", "attendance_records", "invigilators", "announcements"):
        if key not in st.session_state:
            st.session_state[key] = load_records(key)
    if "settings" not in st.session_state:
        loaded_settings = load_records("settings")
        st.session_state.settings = {**DEFAULT_SETTINGS, **(loaded_settings[0] if loaded_settings else {})}
    st.session_state.setdefault("seating", None)
    st.session_state.setdefault("seating_meta", None)
    st.session_state.setdefault("activity", [])


initialize_state()
settings = st.session_state.settings
style_page(settings.get("theme", DEFAULT_SETTINGS["theme"]))

NAV_ITEMS = {
    "Overview": "◈",
    "Exam Management": "▣",
    "Hall Map": "⌂",
    "Students": "♙",
    "Attendance": "✓",
    "Invigilators": "♟",
    "Clashes & Reports": "▤",
    "Analytics": "▥",
    "Notifications": "✉",
    "Settings": "⚙",
}

st.sidebar.markdown(
    f"<div style='padding:8px 4px 3px'><div class='eyebrow' style='color:#bec9f3'>{html.escape(settings['college_name'])}</div>"
    f"<h2 style='color:white;margin:3px 0 0;font-size:21px'>{html.escape(settings['application_name'])}</h2></div>",
    unsafe_allow_html=True,
)
st.sidebar.caption("EXAMINATION OPERATIONS")
page = st.sidebar.radio(
    "Navigation", list(NAV_ITEMS), format_func=lambda label: f"{NAV_ITEMS[label]}  {label}",
    label_visibility="collapsed",
)
st.sidebar.markdown("---")

exam_labels = {exam["id"]: f"{exam['name']} · {exam['date']}" for exam in st.session_state.exams}
exam_choices = ["__manual__", *exam_labels.keys()]
previous_exam = st.session_state.get("active_exam_id", "__manual__")
exam_index = exam_choices.index(previous_exam) if previous_exam in exam_choices else 0
selected_exam_id = st.sidebar.selectbox(
    "Active examination", exam_choices, index=exam_index,
    format_func=lambda value: "Manual / one-off exam" if value == "__manual__" else exam_labels[value],
)
st.session_state.active_exam_id = selected_exam_id
selected_exam = current_exam_record(selected_exam_id) if selected_exam_id != "__manual__" else None
if selected_exam:
    active_exam = {
        **selected_exam,
        "date": date.fromisoformat(selected_exam["date"]),
    }
else:
    active_exam = {
        "id": "__manual__",
        "name": st.sidebar.text_input("Exam / paper", "Examination session"),
        "date": st.sidebar.date_input("Exam date", date.today()),
        "session": "Session not specified",
        "subject": "",
        "start_time": "",
        "end_time": "",
    }

hall_name = st.sidebar.text_input("Hall", settings["default_hall"])
hall_rows = st.sidebar.number_input("Hall rows", min_value=1, max_value=30, value=int(settings["hall_rows"]))
benches_per_row = st.sidebar.number_input("Benches per row", min_value=1, max_value=20,
                                          value=int(settings["benches_per_row"]))
if st.sidebar.button("✦  Generate smart seating", type="primary", width="stretch"):
    try:
        plan = generate_seating(
            st.session_state.students, hall_name, int(hall_rows), int(benches_per_row),
            seed=len(st.session_state.students) + int(active_exam["date"].strftime("%j")),
        )
        st.session_state.seating = plan
        st.session_state.seating_meta = {**active_exam, "hall": hall_name,
                                         "benches_per_row": int(benches_per_row)}
        record_activity(f"Seating plan generated for {active_exam['name']}.")
        st.sidebar.success("Seating plan generated.")
    except ValueError as error:
        st.sidebar.error(str(error))

seating = st.session_state.seating
seating_meta = st.session_state.seating_meta or {}
active_exam_key = active_exam["id"]
if seating is not None and seating_meta.get("id") != active_exam_key:
    seating = None
    st.sidebar.caption("Generate a plan for the selected exam to update the hall map.")

students = st.session_state.students
allocated_rolls = []
if seating is not None:
    allocated_rolls = [
        str(roll) for roll in seating[["Seat_1_Roll", "Seat_2_Roll"]].to_numpy().ravel() if str(roll)
    ]
allocated_count = len(allocated_rolls)
capacity = len(seating) * 2 if seating is not None else int(hall_rows) * int(benches_per_row) * 2
display_hall = seating_meta.get("hall", hall_name) if seating is not None else hall_name
present_count = sum(
    attendance_status(active_exam_key, str(roll)) == "Present"
    for roll in students.roll_no
)
absent_count = max(0, len(students) - present_count)
dashboard_halls = sorted({
    str(item.get("hall") or settings["default_hall"])
    for item in st.session_state.exams
} | {
    str(item.get("hall") or settings["default_hall"])
    for item in st.session_state.invigilators
} | {str(display_hall or settings["default_hall"])})
dashboard_invigilator_assigned = sum(
    item.get("status", "Available") == "Assigned" for item in st.session_state.invigilators
)
dashboard_invigilator_available = sum(
    item.get("status", "Available") == "Available" for item in st.session_state.invigilators
)
dashboard_assigned_duties = sum(
    max(1, len(item.get("assigned_rows", [])))
    for item in st.session_state.invigilators if item.get("status") == "Assigned"
)
dashboard_hall_capacity = int(hall_rows) * int(benches_per_row) * 2
dashboard_total_seats = len(dashboard_halls) * dashboard_hall_capacity
dashboard_available_seats = max(0, dashboard_total_seats - allocated_count)
dashboard_exam_statuses = {
    exam["id"]: examination_status(exam) for exam in st.session_state.exams
}
dashboard_upcoming = sum(status == "Upcoming" for status in dashboard_exam_statuses.values())
dashboard_completed = sum(status == "Completed" for status in dashboard_exam_statuses.values())
st.markdown(
    f"<div class='hero'><div class='eyebrow' style='color:#bec9f3'>EXAM DAY CONTROL ROOM</div>"
    f"<h1>{html.escape(active_exam['name'])}</h1><p>{active_exam['date'].strftime('%A, %d %B %Y')} · "
    f"{html.escape(display_hall)} · {len(students)} students loaded</p></div>",
    unsafe_allow_html=True,
)
if st.session_state.get("roster_error"):
    st.error(f"Student roster could not be loaded: {st.session_state.roster_error}")


if page == "Overview":
    overview_metrics = [
        ("Total students", len(students), "Current validated roster"),
        ("Total examinations", len(st.session_state.exams), "Saved schedule records"),
        ("Examination halls", len(dashboard_halls), "Distinct scheduled halls"),
        ("Total seats", dashboard_total_seats, "Configured hall capacity"),
        ("Allocated seats", allocated_count, "Active seating plan"),
        ("Available seats", dashboard_available_seats, "Across configured halls"),
        ("Present students", present_count, "Selected examination"),
        ("Absent students", absent_count, "Not marked present"),
        ("Total invigilators", len(st.session_state.invigilators), "Saved duty roster"),
        ("Assigned invigilators", dashboard_invigilator_assigned, "Current duty status"),
        ("Available invigilators", dashboard_invigilator_available, "Ready for allocation"),
        ("Total assigned duties", dashboard_assigned_duties, "Rows covered"),
        ("Unassigned duties", dashboard_invigilator_available, "Available staff without duty"),
        ("Upcoming examinations", dashboard_upcoming, "Date and time based"),
        ("Completed examinations", dashboard_completed, "Date and time based"),
    ]
    for offset in range(0, len(overview_metrics), 4):
        metric_columns = st.columns(4)
        for column, (label, value, note) in zip(metric_columns, overview_metrics[offset:offset + 4]):
            with column:
                metric_card(label, str(value), note)

    st.markdown("### Operations overview")
    left, right = st.columns(2)
    with left:
        st.markdown("**Roster by division**")
        if students.empty:
            st.info("Import a student roster to see division statistics.")
        else:
            division_counts = students.division.value_counts().rename_axis("Division").to_frame("Students")
            st.bar_chart(division_counts, height=230, color="#5261ce")
    with right:
        st.markdown("**Attendance status**")
        if len(students):
            attendance_chart = pd.DataFrame({"Status": ["Present", "Absent"],
                                             "Students": [present_count, absent_count]})
            st.vega_lite_chart(attendance_chart, {
                "mark": {"type": "arc", "innerRadius": 62, "stroke": "white"},
                "encoding": {
                    "theta": {"field": "Students", "type": "quantitative"},
                    "color": {"field": "Status", "type": "nominal",
                              "scale": {"domain": ["Present", "Absent"], "range": ["#32a17a", "#e2a04b"]}},
                    "tooltip": [{"field": "Status"}, {"field": "Students"}],
                },
            }, height=230, width="stretch")
            st.caption(f"{present_count / len(students):.1%} attendance · {present_count} of {len(students)} students")
        else:
            st.info("Import a student roster to see attendance statistics.")
    chart_columns = st.columns(2)
    with chart_columns[0]:
        st.markdown("**Examination schedule**")
        if st.session_state.exams:
            schedule_chart = pd.DataFrame([
                {"Exam Date": date.fromisoformat(str(exam["date"])).strftime("%d-%m-%Y"),
                 "Examinations": 1, "Status": dashboard_exam_statuses[exam["id"]]}
                for exam in st.session_state.exams
            ])
            st.bar_chart(schedule_chart, x="Exam Date", y="Examinations", color="Status", height=260)
        else:
            st.info("Add examinations to see the schedule chart.")
    with chart_columns[1]:
        st.markdown("**Hall seat utilization**")
        hall_chart = pd.DataFrame([
            {
                "Hall": hall,
                "Allocated": allocated_count if seating is not None and hall == display_hall else 0,
                "Available": max(0, dashboard_hall_capacity - (allocated_count if seating is not None and hall == display_hall else 0)),
            }
            for hall in dashboard_halls
        ])
        if not hall_chart.empty:
            st.bar_chart(hall_chart, x="Hall", y=["Allocated", "Available"], height=260)
        else:
            st.info("Add examination halls to see seat utilization.")
    st.markdown("### Recent activity")
    if st.session_state.activity:
        st.dataframe(pd.DataFrame(st.session_state.activity), width="stretch", hide_index=True)
    else:
        st.caption("No activity has been recorded in this session.")


elif page == "Exam Management":
    st.markdown("### Examination management")
    exam_records = st.session_state.exams
    pending_delete_id = st.session_state.get("pending_exam_delete_id")
    if pending_delete_id and current_exam_record(pending_delete_id):
        confirm_exam_deletion(pending_delete_id)
    title_col, pdf_col, add_col = st.columns([3, 1.4, 1])
    with title_col:
        st.caption(f"{len(exam_records)} examination record{'s' if len(exam_records) != 1 else ''}")
    with pdf_col:
        st.download_button(
            "Download All PDF",
            create_examination_pdf(exam_records, settings["default_hall"], len(students)),
            "smart_exam_hall_schedule.pdf",
            "application/pdf",
            key="download_all_exams_pdf",
            width="stretch",
        )
    with add_col:
        if st.button("＋ Add New Examination", type="primary", width="stretch", key="add_exam"):
            st.session_state.exam_editor_id = "__new__"
            st.session_state.pop("view_exam_id", None)
            st.rerun()

    filter_cols = st.columns([2, 1.15, 1.15, 1.15, 1.15])
    search_exam = filter_cols[0].text_input("Search examinations", placeholder="Name or subject", key="exam_search")
    available_dates = sorted({str(item.get("date", "")) for item in exam_records if item.get("date")})
    date_filter_values = ["All dates", *available_dates]
    date_filter = filter_cols[1].selectbox("Exam date", date_filter_values, key="exam_date_filter")
    session_filter = filter_cols[2].selectbox(
        "Session", ["All sessions", "Morning", "Afternoon", "Evening"], key="exam_session_filter")
    available_halls = sorted({str(item.get("hall") or settings["default_hall"]) for item in exam_records})
    hall_filter = filter_cols[3].selectbox("Hall", ["All halls", *available_halls], key="exam_hall_filter")
    status_filter = filter_cols[4].selectbox(
        "Status", ["All statuses", "Upcoming", "Ongoing", "Completed"], key="exam_status_filter")

    filtered_exams = sorted(
        exam_records,
        key=lambda item: (str(item.get("date", "")), str(item.get("start_time", "")), str(item.get("name", "")).casefold()),
    )
    if search_exam.strip():
        term = search_exam.strip().casefold()
        filtered_exams = [item for item in filtered_exams
                          if term in str(item.get("name", "")).casefold()
                          or term in str(item.get("subject", "")).casefold()]
    if date_filter != "All dates":
        filtered_exams = [item for item in filtered_exams if str(item.get("date", "")) == date_filter]
    if session_filter != "All sessions":
        filtered_exams = [item for item in filtered_exams if item.get("session", "Morning") == session_filter]
    if hall_filter != "All halls":
        filtered_exams = [item for item in filtered_exams
                          if str(item.get("hall") or settings["default_hall"]) == hall_filter]
    if status_filter != "All statuses":
        filtered_exams = [item for item in filtered_exams if examination_status(item) == status_filter]

    page_size = 8
    page_count = max(1, (len(filtered_exams) + page_size - 1) // page_size)
    st.session_state.exam_page = min(st.session_state.get("exam_page", 0), page_count - 1)
    current_page = st.session_state.exam_page
    page_exams = filtered_exams[current_page * page_size:(current_page + 1) * page_size]
    if page_exams:
        table_rows = []
        for index, exam in enumerate(page_exams, start=current_page * page_size + 1):
            status = examination_status(exam)
            status_class = status.casefold()
            exam_date = str(exam.get("date", ""))
            try:
                exam_date = date.fromisoformat(exam_date).strftime("%d-%m-%Y")
            except ValueError:
                pass
            cells = [
                str(index),
                f"<span class='exam-name'>{html.escape(str(exam.get('name', '')))}</span>",
                html.escape(str(exam.get("subject", ""))),
                html.escape(exam_date),
                html.escape(str(exam.get("session", "Morning"))),
                html.escape(str(exam.get("start_time", "09:00"))),
                html.escape(str(exam.get("end_time", "12:00"))),
                html.escape(str(exam.get("hall") or settings["default_hall"])),
                str(exam.get("total_students", len(students))),
                f"<span class='exam-status {status_class}'>{status}</span>",
                "<span class='exam-actions'>Actions below</span>",
            ]
            table_rows.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
        headings = ("Sr. No.", "Examination Name", "Subject", "Exam Date", "Exam Session",
                "Start Time", "End Time", "Examination Hall", "Total Students", "Status", "Actions")
        table_head = "".join(f"<th>{html.escape(label)}</th>" for label in headings)
        st.markdown(
            "<div class='exam-table-shell'><table class='exam-table'><thead><tr>" + table_head
            + "</tr></thead><tbody>" + "".join(table_rows) + "</tbody></table></div>",
            unsafe_allow_html=True,
        )
        page_cols = st.columns([1, 2, 1])
        with page_cols[0]:
            if st.button("‹ Previous", disabled=current_page == 0, key="exam_page_previous"):
                st.session_state.exam_page -= 1
                st.rerun()
        with page_cols[1]:
            st.markdown(f"<div style='text-align:center;padding:8px;color:#69748c'>Page {current_page + 1} of {page_count} · {len(filtered_exams)} results</div>",
                        unsafe_allow_html=True)
        with page_cols[2]:
            if st.button("Next ›", disabled=current_page >= page_count - 1, key="exam_page_next"):
                st.session_state.exam_page += 1
                st.rerun()
        for exam in page_exams:
            exam_id = exam["id"]
            with st.expander(f"Actions · {exam.get('name', 'Examination')}"):
                action_cols = st.columns(4)
                with action_cols[0]:
                    if st.button("View Details", icon=":material/visibility:", key=f"view_exam_{exam_id}"):
                        st.session_state.view_exam_id = exam_id
                        st.session_state.pop("exam_editor_id", None)
                        st.rerun()
                with action_cols[1]:
                    if st.button("Edit Examination", icon=":material/edit:", key=f"edit_exam_{exam_id}"):
                        st.session_state.exam_editor_id = exam_id
                        st.session_state.pop("view_exam_id", None)
                        st.rerun()
                with action_cols[2]:
                    if st.button("Delete Examination", icon=":material/delete:", key=f"delete_exam_{exam_id}"):
                        st.session_state.pending_exam_delete_id = exam_id
                        st.rerun()
                with action_cols[3]:
                    st.download_button(
                        "Download PDF",
                        create_examination_pdf([exam], settings["default_hall"], len(students)),
                        f"examination_{exam_id}.pdf",
                        "application/pdf",
                        key=f"download_exam_pdf_{exam_id}",
                        width="stretch",
                    )
    elif exam_records:
        st.markdown("<div class='exam-empty'><strong>No examinations match these filters.</strong><br>Adjust the search or filters to see saved records.</div>",
                    unsafe_allow_html=True)
    else:
        st.markdown("<div class='exam-empty'><strong>No examinations available.</strong><br>Add an examination to begin building your schedule.</div>",
                    unsafe_allow_html=True)

    viewed_exam = current_exam_record(st.session_state.get("view_exam_id"))
    if viewed_exam:
        st.markdown("#### Examination details")
        viewed_id = viewed_exam["id"]
        viewed_seating = st.session_state.seating if seating_meta.get("id") == viewed_id else None
        viewed_allocated = sum(
            bool(roll)
            for roll in viewed_seating[["Seat_1_Roll", "Seat_2_Roll"]].to_numpy().ravel()
        ) if viewed_seating is not None else 0
        viewed_hall = viewed_exam.get("hall") or settings["default_hall"]
        viewed_capacity = len(viewed_seating) * 2 if viewed_seating is not None else int(hall_rows) * int(benches_per_row) * 2
        viewed_rows = int(viewed_seating.Row.nunique()) if viewed_seating is not None else int(hall_rows)
        viewed_benches = int((st.session_state.seating_meta or {}).get("benches_per_row", benches_per_row))
        assigned_invigilators = [
            item for item in st.session_state.invigilators
            if item.get("hall", settings["default_hall"]) == viewed_hall
        ]
        invigilator_details = "; ".join(
            f"{item['name']} · rows {', '.join(map(str, item.get('assigned_rows', []))) or 'relief'}"
            for item in assigned_invigilators
        ) or "No invigilators assigned"
        detail_items = [
            ("Examination Name", viewed_exam.get("name", "")),
            ("Subject", viewed_exam.get("subject", "")),
            ("Examination Date", viewed_exam.get("date", "")),
            ("Session", viewed_exam.get("session", "Morning")),
            ("Start Time", viewed_exam.get("start_time", "")),
            ("End Time", viewed_exam.get("end_time", "")),
            ("Examination Hall", viewed_hall),
            ("Total Registered Students", viewed_exam.get("total_students", len(students))),
            ("Total Allocated Students", viewed_allocated),
            ("Available Seats", max(0, viewed_capacity - viewed_allocated)),
            ("Hall Capacity", viewed_capacity),
            ("Number of Rows", viewed_rows),
            ("Benches Per Row", viewed_benches),
            ("Invigilator Details", invigilator_details),
            ("Examination Status", examination_status(viewed_exam)),
        ]
        with st.container(border=True):
            for offset in range(0, len(detail_items), 3):
                detail_cols = st.columns(3)
                for column, (label, value) in zip(detail_cols, detail_items[offset:offset + 3]):
                    column.markdown(f"**{label}**\n\n{value}")
        if st.button("Close details", key="close_exam_details"):
            st.session_state.pop("view_exam_id", None)
            st.rerun()

    editing_id = st.session_state.get("exam_editor_id")
    editing_exam = current_exam_record(editing_id) if editing_id and editing_id != "__new__" else None
    if editing_id:
        st.markdown("#### " + ("Edit examination" if editing_exam else "Add new examination"))
        try:
            starting_date = date.fromisoformat(editing_exam.get("date", "")) if editing_exam else date.today()
            starting_time = time.fromisoformat(editing_exam.get("start_time", "09:00")) if editing_exam else time(9, 0)
            ending_time = time.fromisoformat(editing_exam.get("end_time", "12:00")) if editing_exam else time(12, 0)
        except ValueError:
            starting_date, starting_time, ending_time = date.today(), time(9, 0), time(12, 0)
        current_session = editing_exam.get("session", "Morning") if editing_exam else "Morning"
        session_options = ["Morning", "Afternoon"]
        if current_session not in session_options:
            session_options.append(current_session)
        with st.form(f"exam_editor_{editing_id}"):
            exam_name_input = st.text_input("Examination name", value=editing_exam.get("name", "") if editing_exam else "")
            subject_input = st.text_input("Subject", value=editing_exam.get("subject", "") if editing_exam else "")
            edit_cols = st.columns(3)
            exam_date_input = edit_cols[0].date_input("Exam date", value=starting_date)
            session_input = edit_cols[1].selectbox("Exam session", session_options, index=session_options.index(current_session))
            total_students_input = edit_cols[2].number_input(
                "Total students", min_value=0, step=1,
                value=int(editing_exam.get("total_students", len(students))) if editing_exam else len(students),
            )
            time_cols = st.columns(2)
            start_input = time_cols[0].time_input("Start time", value=starting_time)
            end_input = time_cols[1].time_input("End time", value=ending_time)
            hall_input = st.text_input("Examination hall", value=(editing_exam.get("hall") or settings["default_hall"]) if editing_exam else settings["default_hall"])
            save_col, cancel_col = st.columns(2)
            exam_submitted = save_col.form_submit_button("Save examination", type="primary", width="stretch")
            cancel_editor = cancel_col.form_submit_button("Cancel", width="stretch")
        if cancel_editor:
            st.session_state.pop("exam_editor_id", None)
            st.rerun()
        if exam_submitted:
            if not exam_name_input.strip() or not subject_input.strip() or not hall_input.strip():
                st.error("Examination name, subject, and hall are required.")
            elif end_input <= start_input:
                st.error("End time must be later than start time.")
            else:
                exam_data = {
                    **(editing_exam or {}),
                    "id": editing_exam["id"] if editing_exam else str(uuid.uuid4()),
                    "name": exam_name_input.strip(), "subject": subject_input.strip(),
                    "date": exam_date_input.isoformat(), "session": session_input,
                    "start_time": start_input.strftime("%H:%M"), "end_time": end_input.strftime("%H:%M"),
                    "hall": hall_input.strip(), "total_students": int(total_students_input),
                }
                if editing_exam:
                    st.session_state.exams = [exam_data if item["id"] == editing_exam["id"] else item
                                              for item in st.session_state.exams]
                    event = f"{exam_data['name']} examination details updated."
                else:
                    st.session_state.exams.append(exam_data)
                    st.session_state.active_exam_id = exam_data["id"]
                    event = f"{exam_data['name']} examination created."
                if save_records("exams"):
                    record_activity(event)
                    st.session_state.pop("exam_editor_id", None)
                    st.session_state.exam_page = 0
                    st.success("Examination saved.")
                    st.rerun()


elif page == "Hall Map":
    st.markdown("### Hall map")
    if seating is None:
        st.info("No seating plan is active for this examination. Generate one from the sidebar.")
    else:
        st.markdown(
            f"<div class='panel'><strong>{seating_meta.get('hall', hall_name)}</strong> · "
            f"Capacity {capacity} · Allocated {allocated_count} · Available {max(0, capacity - allocated_count)}</div>",
            unsafe_allow_html=True,
        )
        st.caption("Seat status · Blue: allocated · Green: present · Red: absent · Gray: available")
        st.markdown("<div style='text-align:center;background:#e8ebf4;padding:9px;border-radius:8px;font-weight:700;font-size:11px;margin:16px 0'>FRONT · INVIGILATOR DESK</div>",
                    unsafe_allow_html=True)
        for row_number in sorted(seating.Row.unique()):
            row_plan = seating[seating.Row == row_number].sort_values("Column")
            st.caption(f"ROW {row_number:02d}")
            bench_columns = st.columns(int(seating_meta.get("benches_per_row", benches_per_row)), gap="small")
            for column_index, (_, bench) in enumerate(row_plan.iterrows()):
                with bench_columns[column_index]:
                    st.markdown(f"<div class='seat-label'>BENCH {bench.Bench:02d}</div>", unsafe_allow_html=True)
                    for seat_number in (1, 2):
                        roll_no = str(bench[f"Seat_{seat_number}_Roll"])
                        if roll_no:
                            name = bench[f"Seat_{seat_number}_Name"]
                            division = bench[f"Seat_{seat_number}_Division"]
                            saved_attendance = next(
                                (record for record in st.session_state.attendance_records
                                 if record.get("exam_id") == active_exam_key and record.get("roll_no") == roll_no),
                                None,
                            )
                            status = saved_attendance.get("status", "Allocated") if saved_attendance else "Allocated"
                            card_class = {"Present": "present", "Absent": "absent", "Allocated": "allocated"}[status]
                            st.markdown(
                                f"<div class='seat-card {card_class}'><div class='seat-label'>SEAT {seat_number} · {html.escape(str(division))} · {status.upper()}</div>"
                                f"<div class='seat-roll'>{html.escape(roll_no)}</div><div class='seat-name'>{html.escape(str(name))}</div></div>",
                                unsafe_allow_html=True,
                            )
                            with st.expander(f"Details · {roll_no}"):
                                st.write(f"**{name}** · {division}")
                                st.write(f"Row {bench.Row} · Bench {bench.Bench} · Seat {seat_number}")
                                button_label = "Undo check-in" if status == "Present" else "Mark present"
                                if st.button(button_label, key=f"hall_att_{active_exam_key}_{roll_no}", width="stretch"):
                                    if status == "Present":
                                        clear_attendance_status(active_exam_key, roll_no)
                                    else:
                                        set_attendance_status(active_exam_key, roll_no, "Present")
                                    st.rerun()
                        else:
                            st.markdown(f"<div class='seat-card empty'><div class='seat-label'>SEAT {seat_number} · AVAILABLE</div><div class='seat-name'>Unassigned</div></div>",
                                        unsafe_allow_html=True)


elif page == "Students":
    st.markdown("### Student directory")
    uploaded_roster = st.file_uploader("Upload roster CSV", type=["csv"], key="roster_upload")
    if uploaded_roster and st.button("Validate and import roster", type="primary"):
        try:
            uploaded_frame = pd.read_csv(uploaded_roster)
            if settings.get("require_division_column") and not any(
                str(column).strip().lower() in ("division", "branch", "program", "class", "course")
                for column in uploaded_frame.columns
            ):
                raise ValueError("Settings require a Division or Branch column.")
            validated = normalize_students(uploaded_frame)
            if save_roster(validated):
                invalidate_seating()
                record_activity(f"Roster imported with {len(validated)} students.")
                st.success(f"Imported {len(validated)} validated student records.")
                st.rerun()
        except (ValueError, pd.errors.ParserError, OSError) as error:
            st.error(f"Roster import failed: {error}")

    students = st.session_state.students
    editing_roll = st.selectbox(
        "Student record", ["__new__", *students.roll_no.astype(str).tolist()],
        format_func=lambda roll: "＋ Add student" if roll == "__new__" else
        f"{roll} · {students.loc[students.roll_no == roll, 'name'].iloc[0]}",
    )
    current_student = students.loc[students.roll_no == editing_roll] if editing_roll != "__new__" else pd.DataFrame()
    current_student = current_student.iloc[0].to_dict() if not current_student.empty else {}
    with st.form("student_editor"):
        student_cols = st.columns(3)
        roll_input = student_cols[0].text_input("Roll number", value=current_student.get("roll_no", ""),
                                               disabled=editing_roll != "__new__")
        name_input = student_cols[1].text_input("Student name", value=current_student.get("name", ""))
        division_input = student_cols[2].text_input("Division", value=current_student.get("division", "General"))
        student_submitted = st.form_submit_button("Save student", type="primary")
    if student_submitted:
        cleaned_roll = str(roll_input).strip()
        if not cleaned_roll or not name_input.strip():
            st.error("Roll number and student name are required.")
        elif editing_roll == "__new__" and cleaned_roll in set(students.roll_no):
            st.error(f"Roll number {cleaned_roll} already exists.")
        else:
            changed_students = students.copy()
            if editing_roll == "__new__":
                changed_students.loc[len(changed_students)] = [cleaned_roll, name_input.strip(),
                                                               division_input.strip() or "General"]
                event = f"Student {name_input.strip()} added."
            else:
                changed_students.loc[changed_students.roll_no == editing_roll, "name"] = name_input.strip()
                changed_students.loc[changed_students.roll_no == editing_roll, "division"] = division_input.strip() or "General"
                event = f"Student {name_input.strip()} updated."
            if save_roster(changed_students):
                invalidate_seating()
                record_activity(event)
                st.success("Student record saved.")
                st.rerun()
    if editing_roll != "__new__":
        delete_confirmed = st.checkbox("Confirm deletion of the selected student", key=f"confirm_student_{editing_roll}")
        if st.button("🗑 Delete student", disabled=not delete_confirmed):
            changed_students = students[students.roll_no != editing_roll].reset_index(drop=True)
            if save_roster(changed_students):
                st.session_state.attendance_records = [
                    record for record in st.session_state.attendance_records
                    if record.get("roll_no") != editing_roll
                ]
                save_records("attendance_records")
                invalidate_seating()
                record_activity(f"Student {editing_roll} deleted.")
                st.rerun()

    st.markdown("### Roster records")
    search_text = st.text_input("Search by name or roll number")
    divisions = ["All divisions", *sorted(students.division.dropna().unique().tolist())]
    division_filter = st.selectbox("Division filter", divisions)
    roster_view = students.rename(columns={"roll_no": "Roll_No", "name": "Name", "division": "Division"}).copy()
    seat_lookup = {}
    if seating is not None:
        for record in seating.to_dict("records"):
            for seat_number in (1, 2):
                roll_no = str(record[f"Seat_{seat_number}_Roll"])
                if roll_no:
                    seat_lookup[roll_no] = (
                        f"Seat {seat_number}",
                        str(record["Hall"]),
                    )
    roster_view["Examination Name"] = active_exam["name"]
    roster_view["Seat Number"] = roster_view.Roll_No.map(
        lambda roll: seat_lookup.get(str(roll), ("Not allocated", "Not assigned"))[0]
    )
    roster_view["Hall Name"] = roster_view.Roll_No.map(
        lambda roll: seat_lookup.get(
            str(roll),
            ("Not allocated", str(active_exam.get("hall") or settings["default_hall"])),
        )[1]
    )
    roster_view["Attendance Status"] = roster_view.Roll_No.map(
        lambda roll: attendance_status(active_exam_key, str(roll))
    )
    if search_text.strip():
        mask = roster_view.Roll_No.str.contains(search_text.strip(), case=False, na=False) | roster_view.Name.str.contains(search_text.strip(), case=False, na=False)
        roster_view = roster_view[mask]
    if division_filter != "All divisions":
        roster_view = roster_view[roster_view.Division == division_filter]
    st.dataframe(roster_view, width="stretch", hide_index=True)
    download_cols = st.columns(3)
    with download_cols[0]:
        st.download_button("⬇ Download CSV", roster_view.to_csv(index=False).encode("utf-8"),
                           "student_roster.csv", "text/csv", width="stretch")
    with download_cols[1]:
        st.download_button("⬇ Download Excel", dataframe_excel(roster_view, "Students"),
                           "student_roster.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           width="stretch")
    with download_cols[2]:
        st.download_button(
            "⬇ Download PDF",
            create_student_directory_pdf(roster_view, active_exam["name"]),
            "student_directory.pdf",
            "application/pdf",
            width="stretch",
        )


elif page == "Attendance":
    st.markdown("### Attendance register")
    if students.empty:
        st.info("Import student records before taking attendance.")
    else:
        attendance_view = students.rename(columns={"roll_no": "Roll_No", "name": "Name", "division": "Division"}).copy()
        attendance_view["Status"] = attendance_view.Roll_No.map(lambda roll: attendance_status(active_exam_key, roll))
        attendance_view["Marked at"] = attendance_view.Roll_No.map(
            lambda roll: next((record.get("marked_at", "") for record in st.session_state.attendance_records
                               if record.get("exam_id") == active_exam_key and record.get("roll_no") == roll), "")
        )
        total_present = int((attendance_view.Status == "Present").sum())
        attendance_cols = st.columns(3)
        with attendance_cols[0]: metric_card("Present", str(total_present), "Selected exam")
        with attendance_cols[1]: metric_card("Absent", str(len(attendance_view) - total_present), "Not checked in")
        with attendance_cols[2]: metric_card("Attendance", f"{total_present / len(attendance_view):.1%}", "Roster percentage")
        search_roll = st.text_input("Search by roll number")
        divisions = ["All divisions", *sorted(attendance_view.Division.unique().tolist())]
        attendance_division = st.selectbox("Filter division", divisions, key="attendance_division")
        attendance_filter = st.selectbox("Filter status", ["All statuses", "Present", "Absent"])
        filtered_attendance = attendance_view
        if search_roll.strip():
            filtered_attendance = filtered_attendance[filtered_attendance.Roll_No.str.contains(search_roll.strip(), case=False, na=False)]
        if attendance_division != "All divisions":
            filtered_attendance = filtered_attendance[filtered_attendance.Division == attendance_division]
        if attendance_filter != "All statuses":
            filtered_attendance = filtered_attendance[filtered_attendance.Status == attendance_filter]
        st.dataframe(filtered_attendance, width="stretch", hide_index=True)
        st.markdown("#### Update a student's status")
        target_roll = st.selectbox("Student", attendance_view.Roll_No.tolist(),
                                   format_func=lambda roll: f"{roll} · {attendance_view.loc[attendance_view.Roll_No == roll, 'Name'].iloc[0]}")
        target_status = st.selectbox("Attendance", ["Present", "Absent"])
        if st.button("Save attendance", type="primary"):
            set_attendance_status(active_exam_key, target_roll, target_status)
            st.success(f"{target_roll} marked {target_status.lower()}.")
            st.rerun()
        report_rows = attendance_view.rename(columns={"Roll_No": "Roll_No"})
        st.markdown("#### Daily report")
        report_columns = st.columns(2)
        with report_columns[0]:
            st.download_button("⬇ Attendance Excel", create_attendance_excel_report(
                report_rows, active_exam["name"], active_exam["date"]), "attendance_report.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch")
        with report_columns[1]:
            st.download_button("⬇ Attendance PDF", create_attendance_report_pdf(
                report_rows, active_exam["name"], active_exam["date"]), "attendance_report.pdf",
                "application/pdf", width="stretch")


elif page == "Invigilators":
    st.markdown("### Invigilator management")
    invigilator_records = st.session_state.invigilators
    allocation_warning = st.session_state.pop("invigilator_allocation_warning", None)
    allocation_success = st.session_state.pop("invigilator_allocation_success", None)
    if allocation_warning:
        st.warning(allocation_warning)
    if allocation_success:
        st.success(allocation_success)
    pending_invigilator_id = st.session_state.get("pending_invigilator_delete_id")
    if pending_invigilator_id and any(item.get("id") == pending_invigilator_id for item in invigilator_records):
        confirm_invigilator_deletion(pending_invigilator_id)

    assigned_count = dashboard_invigilator_assigned
    available_count = dashboard_invigilator_available
    hall_names = sorted({str(item.get("hall") or settings["default_hall"]) for item in invigilator_records})
    hall_names = sorted(set(hall_names) | {settings["default_hall"]})
    assigned_duty_count = dashboard_assigned_duties
    unassigned_duty_count = available_count
    st.caption(f"{len(invigilator_records)} invigilator records · {len(hall_names)} halls")
    stat_rows = [
        ("Total Invigilators", len(invigilator_records)),
        ("Assigned Invigilators", assigned_count),
        ("Available Invigilators", available_count),
        ("Total Halls", len(hall_names)),
        ("Total Assigned Duties", assigned_duty_count),
        ("Unassigned Duties", unassigned_duty_count),
    ]
    for offset in range(0, len(stat_rows), 3):
        stat_columns = st.columns(3)
        for column, (label, value) in zip(stat_columns, stat_rows[offset:offset + 3]):
            with column:
                metric_card(label, str(value))

    exam_by_id = {exam["id"]: exam for exam in st.session_state.exams}
    exam_options = ["__unassigned__", *exam_by_id]
    exam_label = lambda value: "No examination assigned" if value == "__unassigned__" else exam_by_id[value]["name"]
    roster_view = pd.DataFrame([
        {
            "Sr. No.": index,
            "Invigilator ID": item.get("id", ""),
            "Invigilator Name": item.get("name", ""),
            "Examination Name": exam_by_id.get(item.get("exam_id"), {}).get("name", "Not assigned"),
            "Exam Date": (
                date.fromisoformat(str(item["exam_date"])).strftime("%d-%m-%Y")
                if item.get("exam_date") else "Not assigned"
            ),
            "Session": item.get("session", "Morning"),
            "Hall": item.get("hall", settings["default_hall"]),
            "Assigned Rows": ", ".join(map(str, item.get("assigned_rows", []))) or "Not assigned",
            "Duty Status": item.get("status", "Available"),
            "Actions": "View · Edit · Delete",
        }
        for index, item in enumerate(invigilator_records, start=1)
    ], columns=[
        "Sr. No.", "Invigilator ID", "Invigilator Name", "Examination Name", "Exam Date",
        "Session", "Hall", "Assigned Rows", "Duty Status", "Actions",
    ])

    search_col, hall_col, session_col, exam_col = st.columns([2, 1, 1, 1.5])
    search_invigilator = search_col.text_input("Search by name or ID", key="invigilator_search")
    hall_filter = hall_col.selectbox("Hall", ["All halls", *hall_names], key="invigilator_hall_filter")
    session_filter = session_col.selectbox(
        "Session", ["All sessions", "Morning", "Afternoon"], key="invigilator_session_filter")
    exam_filter = exam_col.selectbox(
        "Examination", ["__all__", *exam_options],
        format_func=lambda value: "All examinations" if value == "__all__" else exam_label(value),
        key="invigilator_exam_filter",
    )

    visible_invigilators = list(invigilator_records)
    if search_invigilator.strip():
        term = search_invigilator.strip().casefold()
        visible_invigilators = [item for item in visible_invigilators
                                if term in str(item.get("name", "")).casefold()
                                or term in str(item.get("id", "")).casefold()]
    if hall_filter != "All halls":
        visible_invigilators = [item for item in visible_invigilators
                                if item.get("hall", settings["default_hall"]) == hall_filter]
    if session_filter != "All sessions":
        visible_invigilators = [item for item in visible_invigilators
                                if item.get("session", "Morning") == session_filter]
    if exam_filter == "__unassigned__":
        visible_invigilators = [item for item in visible_invigilators if not item.get("exam_id")]
    elif exam_filter != "__all__":
        visible_invigilators = [item for item in visible_invigilators if item.get("exam_id") == exam_filter]

    visible_ids = {item.get("id") for item in visible_invigilators}
    table_view = roster_view[roster_view["Invigilator ID"].isin(visible_ids)].reset_index(drop=True)
    if not table_view.empty:
        table_view["Sr. No."] = range(1, len(table_view) + 1)
    st.dataframe(table_view, width="stretch", hide_index=True)

    detail_cols = st.columns(4)
    detail_view = table_view.drop(columns=["Sr. No.", "Actions"], errors="ignore")
    with detail_cols[0]:
        st.download_button(
            "Download Invigilator Details PDF",
            create_invigilator_pdf(detail_view, "Invigilator details"),
            "invigilator_details.pdf", "application/pdf", width="stretch",
        )
    duty_view = detail_view[detail_view["Duty Status"] == "Assigned"]
    with detail_cols[1]:
        st.download_button(
            "Download Duty Allocation PDF",
            create_invigilator_pdf(duty_view, "Duty allocation"),
            "invigilator_duty_allocation.pdf", "application/pdf", width="stretch",
        )
    with detail_cols[2]:
        st.download_button(
            "Download Excel",
            dataframe_excel(detail_view, "Invigilators"),
            "invigilator_report.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            width="stretch",
        )
    with detail_cols[3]:
        st.download_button(
            "Download CSV", detail_view.to_csv(index=False).encode("utf-8"),
            "invigilator_report.csv", "text/csv", width="stretch",
        )

    for invigilator in visible_invigilators:
        invigilator_id = str(invigilator.get("id", ""))
        with st.expander(f"Actions · {invigilator_id} · {invigilator.get('name', '')}"):
            action_columns = st.columns(3)
            with action_columns[0]:
                if st.button("View Details", key=f"view_invigilator_{invigilator_id}"):
                    st.session_state.view_invigilator_id = invigilator_id
                    st.session_state.edit_invigilator_id = ""
                    st.rerun()
            with action_columns[1]:
                if st.button("Edit Duty", key=f"edit_invigilator_{invigilator_id}"):
                    st.session_state.edit_invigilator_id = invigilator_id
                    st.session_state.pop("view_invigilator_id", None)
                    st.rerun()
            with action_columns[2]:
                if st.button("Delete", key=f"delete_invigilator_{invigilator_id}"):
                    st.session_state.pending_invigilator_delete_id = invigilator_id
                    st.rerun()

    viewed_invigilator = next(
        (item for item in invigilator_records
         if item.get("id") == st.session_state.get("view_invigilator_id")),
        None,
    )
    if viewed_invigilator:
        linked_exam = exam_by_id.get(viewed_invigilator.get("exam_id"), {})
        with st.container(border=True):
            st.markdown(f"#### {viewed_invigilator.get('name', '')} · {viewed_invigilator.get('id', '')}")
            st.write(f"Examination: {linked_exam.get('name', 'Not assigned')}")
            st.write(f"Date: {viewed_invigilator.get('exam_date') or 'Not assigned'} · Session: {viewed_invigilator.get('session', 'Morning')}")
            st.write(f"Hall: {viewed_invigilator.get('hall', settings['default_hall'])} · Rows: {', '.join(map(str, viewed_invigilator.get('assigned_rows', []))) or 'Not assigned'}")
            st.write(f"Duty status: {viewed_invigilator.get('status', 'Available')}")
        if st.button("Close details", key="close_invigilator_details"):
            st.session_state.pop("view_invigilator_id", None)
            st.rerun()

    editing_id = st.session_state.get("edit_invigilator_id", "__new__") or "__new__"
    selected_invigilator = next(
        (item for item in invigilator_records if item.get("id") == editing_id),
        None,
    )
    st.markdown("#### " + ("Edit invigilator duty" if selected_invigilator else "Add invigilator duty"))
    new_id = next_invigilator_id(invigilator_records) if selected_invigilator is None else selected_invigilator["id"]
    existing_session = selected_invigilator.get("session", "Morning") if selected_invigilator else "Morning"
    session_options = ["Morning", "Afternoon"]
    if existing_session not in session_options:
        session_options.append(existing_session)
    saved_exam_id = selected_invigilator.get("exam_id") or "__unassigned__" if selected_invigilator else "__unassigned__"
    if saved_exam_id not in exam_options:
        saved_exam_id = "__unassigned__"
    with st.form(f"invigilator_editor_{new_id}"):
        st.text_input("Invigilator ID", value=new_id, disabled=True)
        name_input = st.text_input("Invigilator Name", value=selected_invigilator.get("name", "") if selected_invigilator else "")
        exam_input = st.selectbox(
            "Examination Name", exam_options,
            index=exam_options.index(saved_exam_id), format_func=exam_label,
        )
        linked_exam = exam_by_id.get(exam_input, {})
        displayed_date = linked_exam.get("date", "")
        if displayed_date:
            try:
                displayed_date = date.fromisoformat(str(displayed_date)).strftime("%d-%m-%Y")
            except ValueError:
                pass
        st.text_input("Examination Date", value=displayed_date or "Not assigned", disabled=True)
        form_columns = st.columns(3)
        session_input = form_columns[0].selectbox(
            "Examination Session", session_options,
            index=session_options.index(existing_session) if existing_session in session_options else 0,
        )
        available_halls = sorted(set(hall_names) | {str(selected_invigilator.get("hall"))} if selected_invigilator else set(hall_names))
        saved_hall = selected_invigilator.get("hall", settings["default_hall"]) if selected_invigilator else settings["default_hall"]
        if saved_hall not in available_halls:
            available_halls.append(saved_hall)
        hall_input = form_columns[1].selectbox(
            "Examination Hall", available_halls, index=available_halls.index(saved_hall),
        )
        status_options = ["Assigned", "Available"]
        saved_status = selected_invigilator.get("status", "Available") if selected_invigilator else "Available"
        status_input = form_columns[2].selectbox(
            "Duty Status", status_options, index=status_options.index(saved_status) if saved_status in status_options else 1,
        )
        row_options = list(range(1, int(hall_rows) + 1))
        saved_rows = [int(value) for value in selected_invigilator.get("assigned_rows", [])
                      if str(value).isdigit() and 1 <= int(value) <= int(hall_rows)] if selected_invigilator else []
        rows_input = st.multiselect("Assigned Hall Rows", row_options, default=saved_rows)
        save_col, cancel_col = st.columns(2)
        save_duty = save_col.form_submit_button("Save Duty", type="primary", width="stretch")
        cancel_duty = cancel_col.form_submit_button("Cancel", width="stretch")
    if cancel_duty:
        st.session_state.pop("edit_invigilator_id", None)
        st.rerun()
    if save_duty:
        try:
            clean_name = name_input.strip()
            if not clean_name:
                raise ValueError("Enter an invigilator name.")
            for other in invigilator_records:
                if other.get("id") != (selected_invigilator or {}).get("id") and str(other.get("name", "")).casefold() == clean_name.casefold():
                    raise ValueError("An invigilator with this name already exists.")
            exam_date = str(linked_exam.get("date", "")) if exam_input != "__unassigned__" else ""
            row_values = sorted(set(int(value) for value in rows_input))
            if exam_input != "__unassigned__" and exam_date and status_input == "Assigned" and not row_values:
                raise ValueError("Assign at least one hall row for an examination duty.")
            for other in invigilator_records:
                if other.get("id") == (selected_invigilator or {}).get("id"):
                    continue
                if status_input != "Assigned" or not exam_date:
                    continue
                if other.get("status") != "Assigned":
                    continue
                if other.get("id") == new_id and other.get("exam_date") == exam_date and other.get("session") == session_input:
                    raise ValueError("This invigilator already has a duty during this date and session.")
                same_slot = (
                    other.get("exam_date") == exam_date
                    and other.get("session") == session_input
                    and other.get("hall") == hall_input
                )
                overlap = set(row_values).intersection(int(value) for value in other.get("assigned_rows", []))
                if same_slot and overlap:
                    raise ValueError(f"Hall rows already assigned: {', '.join(map(str, sorted(overlap)))}.")
            record = {
                **(selected_invigilator or {}),
                "id": new_id,
                "name": clean_name,
                "exam_id": exam_input if exam_input != "__unassigned__" else "",
                "exam_name": linked_exam.get("name", "") if exam_input != "__unassigned__" else "",
                "exam_date": exam_date,
                "session": session_input,
                "hall": hall_input,
                "assigned_rows": row_values if status_input == "Assigned" else [],
                "status": status_input,
            }
            if status_input == "Available":
                record.update({"exam_id": "", "exam_name": "", "exam_date": "", "assigned_rows": []})
            if selected_invigilator:
                st.session_state.invigilators = [
                    record if item.get("id") == new_id else item for item in invigilator_records
                ]
            else:
                st.session_state.invigilators.append(record)
            if save_records("invigilators"):
                record_activity(f"Duty record saved for {clean_name} ({new_id}).")
                st.session_state.pop("edit_invigilator_id", None)
                st.success("Invigilator duty saved.")
                st.rerun()
            st.session_state.invigilators = invigilator_records
        except ValueError as error:
            st.error(str(error))

    st.markdown("### Assign duties across hall rows")
    auto_cols = st.columns([2, 1.3, 1])
    if exam_by_id:
        auto_exam_id = auto_cols[0].selectbox(
            "Examination for allocation", list(exam_by_id),
            format_func=lambda value: f"{exam_by_id[value]['name']} · {exam_by_id[value]['date']}",
            key="auto_invigilator_exam",
        )
        auto_exam = exam_by_id[auto_exam_id]
        auto_hall = auto_cols[1].selectbox("Allocation hall", hall_names, key="auto_invigilator_hall")
        if auto_cols[2].button("Assign Duties Across Hall Rows", type="primary", key="auto_assign_invigilators"):
            exam_date = str(auto_exam.get("date", ""))
            exam_session = str(auto_exam.get("session", "Morning"))
            occupied_rows = {
                int(row)
                for item in invigilator_records
                if item.get("status") == "Assigned"
                and item.get("exam_id") == auto_exam_id
                and item.get("hall") == auto_hall
                for row in item.get("assigned_rows", [])
            }
            unassigned_rows = [row for row in range(1, int(hall_rows) + 1) if row not in occupied_rows]
            eligible = [
                item for item in invigilator_records
                if item.get("status") == "Available"
                and item.get("session", "Morning") == exam_session
                and item.get("hall", settings["default_hall"]) == auto_hall
                and not any(
                    other.get("id") == item.get("id")
                    and other.get("status") == "Assigned"
                    and other.get("exam_date") == exam_date
                    and other.get("session") == exam_session
                    for other in invigilator_records
                )
            ]
            allocated = min(len(eligible), len(unassigned_rows))
            if allocated == 0:
                st.warning("No eligible available invigilators or unassigned hall rows were found for this examination.")
            else:
                previous_records = [dict(item) for item in invigilator_records]
                allocation = assign_invigilators(
                    [item["name"] for item in eligible[:allocated]], allocated, auto_hall,
                )
                eligible_by_name = {item["name"].casefold(): item for item in eligible}
                for duty in allocation.itertuples():
                    target = eligible_by_name[duty.Invigilator.casefold()]
                    assigned_row_index = int(duty.Assigned_Rows.split(",")[0].strip()) - 1
                    target_row = unassigned_rows[assigned_row_index]
                    target.update({
                        "exam_id": auto_exam_id,
                        "exam_name": auto_exam.get("name", ""),
                        "exam_date": exam_date,
                        "session": exam_session,
                        "hall": auto_hall,
                        "assigned_rows": [target_row],
                        "status": "Assigned",
                    })
                if save_records("invigilators"):
                    record_activity(f"Invigilator duties assigned for {auto_exam.get('name', 'examination')} in {auto_hall}.")
                    if allocated < len(unassigned_rows):
                        st.session_state.invigilator_allocation_warning = (
                            f"Assigned {allocated} invigilator(s). Insufficient availability: "
                            f"{len(unassigned_rows) - allocated} hall row(s) remain unassigned."
                        )
                    else:
                        st.session_state.invigilator_allocation_success = (
                            f"Assigned {allocated} invigilator(s) across hall rows "
                            f"{', '.join(map(str, unassigned_rows[:allocated]))}."
                        )
                    st.rerun()
                st.session_state.invigilators = previous_records
    else:
        st.info("Add an examination before automatically assigning duties.")


elif page == "Clashes & Reports":
    st.markdown("### Exam clash detection")
    st.caption("Upload registrations with Roll_No, Exam, Date, and Session. Conflicts are the same student registered for multiple exams in one session.")
    clash_file = st.file_uploader("Exam registrations CSV", type=["csv"], key="clash_upload")
    clashes = st.session_state.get("clashes", pd.DataFrame(columns=["Roll_No", "Date", "Session", "Conflicting_Exams"]))
    if clash_file and st.button("Check for clashes", type="primary"):
        try:
            clashes = detect_exam_clashes(pd.read_csv(clash_file))
            names_by_roll = students.set_index("roll_no").name.to_dict() if not students.empty else {}
            if not clashes.empty:
                clashes.insert(1, "Name", clashes.Roll_No.map(names_by_roll).fillna("Not in roster"))
            st.session_state.clashes = clashes
            if clashes.empty:
                st.success("No exam clashes found in the uploaded registrations.")
            else:
                st.error(f"{len(clashes)} student clash(es) require review.")
        except (ValueError, pd.errors.ParserError) as error:
            st.error(str(error))
    if not clashes.empty:
        st.dataframe(clashes, width="stretch", hide_index=True)
        st.download_button("⬇ Download clash report", clashes.to_csv(index=False).encode("utf-8"),
                           "exam_clashes.csv", "text/csv")

    st.markdown("### Report center")
    if seating is None:
        st.info("Generate seating for the selected examination to create seating plans and QR hall tickets.")
    else:
        st.markdown("**Seating preview**")
        st.dataframe(seating, width="stretch", hide_index=True)
        report_cols = st.columns(3)
        with report_cols[0]:
            st.download_button("⬇ Seating plan PDF", create_seating_pdf(seating, active_exam["name"], active_exam["date"]),
                               "exam_seating_plan.pdf", "application/pdf", width="stretch")
        with report_cols[1]:
            st.download_button("⬇ QR hall tickets PDF", create_hall_tickets_pdf(seating, active_exam["name"], active_exam["date"]),
                               "exam_hall_tickets.pdf", "application/pdf", width="stretch")
        with report_cols[2]:
            st.download_button("⬇ Operations Excel", create_excel_report(
                students, seating, pd.DataFrame(st.session_state.invigilators), clashes,
                active_exam["name"], active_exam["date"]), "exam_operations.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch")
        st.markdown("#### Attendance report preview")
        report_attendance = students.rename(columns={"roll_no": "Roll_No", "name": "Name", "division": "Division"}).copy()
        report_attendance["Status"] = report_attendance.Roll_No.map(lambda roll: attendance_status(active_exam_key, roll))
        st.dataframe(report_attendance, width="stretch", hide_index=True)
        report_cols = st.columns(2)
        with report_cols[0]:
            st.download_button("⬇ Attendance PDF", create_attendance_report_pdf(
                report_attendance, active_exam["name"], active_exam["date"]),
                "attendance_report.pdf", "application/pdf", width="stretch")
        with report_cols[1]:
            st.download_button("⬇ Attendance Excel", create_attendance_excel_report(
                report_attendance, active_exam["name"], active_exam["date"]),
                "attendance_report.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch")


elif page == "Analytics":
    st.markdown("### Analytics & statistics")
    allocation_percent = allocated_count / capacity if capacity else 0
    attendance_percent = present_count / allocated_count if allocated_count else 0
    metric_cols = st.columns(4)
    with metric_cols[0]: metric_card("Students", str(len(students)), "Validated roster")
    with metric_cols[1]: metric_card("Allocated seats", str(allocated_count), f"{allocation_percent:.1%} hall utilization")
    with metric_cols[2]: metric_card("Attendance", f"{attendance_percent:.1%}", "Current examination")
    with metric_cols[3]: metric_card("Exam records", str(len(st.session_state.exams)), "Saved schedule")
    left, right = st.columns(2)
    with left:
        st.markdown("**Division distribution**")
        if students.empty:
            st.info("No roster data to analyze.")
        else:
            st.bar_chart(students.division.value_counts().rename_axis("Division").to_frame("Students"), height=250, color="#5a62cf")
    with right:
        st.markdown("**Present / absent**")
        if students.empty:
            st.info("No roster data to analyze.")
        else:
            counts = pd.DataFrame({"Status": ["Present", "Absent"],
                                   "Students": [present_count, max(0, len(students) - present_count)]})
            counts = counts[counts.Students > 0]
            st.vega_lite_chart(counts, {
                "mark": {"type": "arc", "innerRadius": 55},
                "encoding": {"theta": {"field": "Students", "type": "quantitative"},
                             "color": {"field": "Status", "type": "nominal"},
                             "tooltip": [{"field": "Status"}, {"field": "Students"}]},
            }, height=250, width="stretch")
    st.markdown("**Invigilator workload**")
    if st.session_state.invigilators:
        workload = pd.DataFrame([{"Invigilator": item["name"], "Rows": len(item.get("assigned_rows", []))}
                                 for item in st.session_state.invigilators])
        st.bar_chart(workload.set_index("Invigilator"), height=220, color="#398d76")
    else:
        st.info("Add invigilators and assign duties to see workload statistics.")
    st.markdown("**Exam-wise student statistics**")
    if st.session_state.exams:
        exam_stats = pd.DataFrame([
            {"Examination": exam["name"], "Date": exam["date"], "Registered students": len(students),
             "Present": sum(attendance_status(exam["id"], roll) == "Present" for roll in students.roll_no)}
            for exam in st.session_state.exams
        ])
        st.dataframe(exam_stats, width="stretch", hide_index=True)
    else:
        st.info("Add examinations to compare exam-wise statistics.")


elif page == "Notifications":
    st.markdown("### Notifications & announcements")
    with st.form("announcement_form"):
        announcement_title = st.text_input("Announcement title")
        announcement_body = st.text_area("Announcement")
        announcement_exam_options = ["__none__", *[item["id"] for item in st.session_state.exams]]
        announcement_exam = st.selectbox(
            "Related examination", announcement_exam_options,
            format_func=lambda value: "No linked exam" if value == "__none__" else
            next(item["name"] for item in st.session_state.exams if item["id"] == value),
        )
        announcement_submitted = st.form_submit_button("Publish announcement", type="primary")
    if announcement_submitted:
        if not announcement_title.strip() or not announcement_body.strip():
            st.error("Enter both a title and announcement message.")
        else:
            linked_exam = current_exam_record(announcement_exam) if announcement_exam != "__none__" else None
            announcement = {"id": str(uuid.uuid4()), "title": announcement_title.strip(),
                            "body": announcement_body.strip(), "created_at": datetime.now().isoformat(timespec="minutes"),
                            "exam_id": announcement_exam,
                            "exam_name": linked_exam["name"] if linked_exam else ""}
            st.session_state.announcements.insert(0, announcement)
            save_records("announcements")
            record_activity(f"Announcement published: {announcement['title']}.")
            st.success("Announcement published to the local dashboard.")
            st.rerun()
    if st.session_state.announcements:
        st.markdown("#### Published announcements")
        for announcement in st.session_state.announcements:
            with st.container(border=True):
                st.markdown(f"**{announcement['title']}** · {announcement.get('created_at', '')}")
                st.write(announcement["body"])
                if announcement.get("exam_name"):
                    st.caption(f"Exam: {announcement['exam_name']}")
                if st.button("🗑 Delete announcement", key=f"delete_announcement_{announcement['id']}"):
                    st.session_state.announcements = [item for item in st.session_state.announcements
                                                      if item["id"] != announcement["id"]]
                    save_records("announcements")
                    st.rerun()
    st.markdown("### Student seating notifications")
    st.caption("Messages are prepared for review and export only. This application does not send SMS or email.")
    if seating is None:
        st.info("Generate a seating plan to prepare student-specific hall notifications.")
    else:
        notices = seating_notifications(seating, active_exam)
        st.dataframe(notices, width="stretch", hide_index=True)
        if not notices.empty:
            selected_roll = st.selectbox("Preview notification for roll number", notices.Roll_No.tolist())
            preview = notices.loc[notices.Roll_No == selected_roll].iloc[0]
            st.markdown("**Message preview**")
            st.info(preview.Message)
            st.download_button("⬇ Download notification CSV", notices.to_csv(index=False).encode("utf-8"),
                               "student_seating_notifications.csv", "text/csv")


elif page == "Settings":
    st.markdown("### Application settings")
    with st.form("settings_form"):
        application_name = st.text_input("Application name", value=settings["application_name"])
        college_name = st.text_input("College name", value=settings["college_name"])
        theme = st.selectbox("Theme", ["Blue + violet", "Teal"] ,
                             index=0 if settings.get("theme") == "Blue + violet" else 1)
        default_hall = st.text_input("Default hall", value=settings["default_hall"])
        setting_cols = st.columns(2)
        default_rows = setting_cols[0].number_input("Default hall rows", min_value=1, max_value=30,
                                                    value=int(settings["hall_rows"]))
        default_benches = setting_cols[1].number_input("Benches per row", min_value=1, max_value=20,
                                                       value=int(settings["benches_per_row"]))
        require_division = st.checkbox("Require a Division or Branch column on CSV import",
                                       value=bool(settings.get("require_division_column", False)))
        settings_submitted = st.form_submit_button("Save settings", type="primary")
    if settings_submitted:
        if not application_name.strip() or not college_name.strip() or not default_hall.strip():
            st.error("Application, college, and default hall names cannot be empty.")
        else:
            st.session_state.settings = {
                "application_name": application_name.strip(), "college_name": college_name.strip(),
                "theme": theme, "default_hall": default_hall.strip(), "hall_rows": int(default_rows),
                "benches_per_row": int(default_benches), "require_division_column": require_division,
            }
            save_records("settings")
            st.success("Settings saved.")
            st.rerun()
    st.markdown("### Session data")
    st.caption("Reset clears the active seating plan and this session's activity history. Saved roster, examinations, attendance, duties, and announcements remain on this Mac.")
    confirm_reset = st.checkbox("I understand this only clears current session data")
    if st.button("Reset current session", disabled=not confirm_reset):
        st.session_state.seating = None
        st.session_state.seating_meta = None
        st.session_state.activity = []
        st.success("Current session data reset. Saved records were not changed.")
        st.rerun()
