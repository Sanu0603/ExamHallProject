from __future__ import annotations

import io
import json
import os
import random
import tempfile
from collections import defaultdict, deque
from datetime import date, datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import pandas as pd


def normalize_students(frame: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame):
        raise ValueError("Student records must be provided as a CSV-style table.")
    if frame.empty and len(frame.columns) == 0:
        raise ValueError("The uploaded CSV is empty.")
    aliases = {
        "roll_no": ("roll_no", "roll no", "rollno", "roll", "student_id", "id"),
        "name": ("name", "student_name", "student name", "full_name"),
        "division": ("division", "branch", "program", "class", "course"),
    }
    source_columns = {str(column).strip().lower(): column for column in frame.columns}
    selected = {}
    for target, candidates in aliases.items():
        source = next((source_columns[name] for name in candidates if name in source_columns), None)
        if source is not None:
            selected[target] = frame[source]
    if not {"roll_no", "name"}.issubset(selected):
        raise ValueError("CSV must include Roll_No and Name columns.")

    students = pd.DataFrame(selected)
    if "division" not in students:
        students["division"] = "General"
    students = students.fillna("").astype(str)
    for column in students.columns:
        students[column] = students[column].str.strip()
    students = students[(students.roll_no != "") & (students.name != "")].reset_index(drop=True)
    if students.empty:
        raise ValueError("No valid students were found in the CSV.")
    if students.roll_no.duplicated().any():
        duplicates = students.loc[students.roll_no.duplicated(), "roll_no"].tolist()
        raise ValueError(f"Duplicate roll numbers found: {', '.join(duplicates[:5])}.")
    students["division"] = students.division.replace("", "General")
    return students


def generate_seating(
    students: pd.DataFrame,
    hall: str,
    rows: int,
    benches_per_row: int,
    seed: int = 7,
) -> pd.DataFrame:
    if rows < 1 or benches_per_row < 1:
        raise ValueError("Hall rows and benches per row must both be at least one.")
    if not hall.strip():
        raise ValueError("Enter a hall name before generating seating.")
    students = normalize_students(students)
    capacity = rows * benches_per_row * 2
    if len(students) > capacity:
        raise ValueError(f"Hall capacity is {capacity} seats, but {len(students)} students are uploaded.")

    rng = random.Random(seed)
    groups = defaultdict(list)
    for student in students.to_dict("records"):
        groups[student["division"]].append(student)
    for group in groups.values():
        rng.shuffle(group)
    queues = {division: deque(group) for division, group in groups.items()}

    def take_student(excluded: str | None = None):
        available = [division for division, queue in queues.items() if queue and division != excluded]
        if not available:
            return None
        largest_groups = max(len(queues[division]) for division in available)
        candidates = [division for division in available if len(queues[division]) == largest_groups]
        chosen_division = rng.choice(candidates)
        return queues[chosen_division].popleft()

    assignments = []
    for bench_number in range(1, rows * benches_per_row + 1):
        first = take_student()
        second = take_student(first["division"] if first else None)
        row_number = (bench_number - 1) // benches_per_row + 1
        column_number = (bench_number - 1) % benches_per_row + 1
        assignments.append({
            "Hall": hall,
            "Row": row_number,
            "Column": column_number,
            "Bench": bench_number,
            "Seat_1_Roll": first["roll_no"] if first else "",
            "Seat_1_Name": first["name"] if first else "",
            "Seat_1_Division": first["division"] if first else "",
            "Seat_2_Roll": second["roll_no"] if second else "",
            "Seat_2_Name": second["name"] if second else "",
            "Seat_2_Division": second["division"] if second else "",
        })
    return pd.DataFrame(assignments)


def detect_exam_clashes(frame: pd.DataFrame) -> pd.DataFrame:
    aliases = {str(column).strip().lower(): column for column in frame.columns}
    required = {"roll_no": ("roll_no", "roll no", "rollno", "student_id"),
                "exam": ("exam", "subject", "course"),
                "date": ("date", "exam_date"),
                "session": ("session", "time", "slot")}
    selected = {}
    for target, candidates in required.items():
        source = next((aliases[name] for name in candidates if name in aliases), None)
        if source is None:
            raise ValueError("Exam CSV needs Roll_No, Exam, Date, and Session columns.")
        selected[target] = source
    exams = frame[[selected[key] for key in required]].copy()
    exams.columns = list(required)
    exams = exams.fillna("").astype(str).apply(lambda column: column.str.strip())
    clashes = []
    for (roll_no, exam_date, session), records in exams.groupby(["roll_no", "date", "session"]):
        names = sorted(set(records.exam))
        if roll_no and exam_date and session and len(names) > 1:
            clashes.append({"Roll_No": roll_no, "Date": exam_date, "Session": session,
                            "Conflicting_Exams": " / ".join(names)})
    return pd.DataFrame(clashes, columns=["Roll_No", "Date", "Session", "Conflicting_Exams"])


def assign_invigilators(names: list[str], rows: int, hall: str) -> pd.DataFrame:
    if rows < 1:
        raise ValueError("Hall rows must be at least one.")
    if not hall.strip():
        raise ValueError("Enter a hall name before assigning invigilators.")
    unique_names = {}
    for name in names:
        cleaned_name = str(name).strip()
        if cleaned_name:
            unique_names.setdefault(cleaned_name.casefold(), cleaned_name)
    names = list(unique_names.values())
    if not names:
        return pd.DataFrame(columns=["Invigilator", "Hall", "Assigned_Rows"])
    assignments = []
    for index, name in enumerate(names):
        covered = list(range(index + 1, rows + 1, len(names)))
        assignments.append({"Invigilator": name, "Hall": hall,
                            "Assigned_Rows": ", ".join(map(str, covered)) or "Relief"})
    return pd.DataFrame(assignments)


def create_seating_pdf(seating: pd.DataFrame, exam_name: str, exam_date: date) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    if seating.empty:
        raise ValueError("Generate a seating plan before creating the PDF.")
    output = io.BytesIO()
    document = SimpleDocTemplate(output, pagesize=landscape(A4), rightMargin=12 * mm,
                                 leftMargin=12 * mm, topMargin=12 * mm, bottomMargin=12 * mm)
    styles = getSampleStyleSheet()
    data = [["Row", "Bench", "Seat 1", "Division", "Seat 2", "Division"]]
    for record in seating.to_dict("records"):
        data.append([record["Row"], record["Bench"],
                     f'{record["Seat_1_Roll"]}  {record["Seat_1_Name"]}', record["Seat_1_Division"],
                     f'{record["Seat_2_Roll"]}  {record["Seat_2_Name"]}', record["Seat_2_Division"]])
    table = Table(data, repeatRows=1, colWidths=[18 * mm, 18 * mm, 70 * mm, 30 * mm, 70 * mm, 30 * mm])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#173c36")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d6dfda")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f5f2")]),
        ("PADDING", (0, 0), (-1, -1), 7),
    ]))
    document.build([Paragraph("Exam Hall Seating Plan", styles["Title"]),
                    Paragraph(f"{exam_name}  |  {exam_date.strftime('%d %b %Y')}  |  {seating.iloc[0]['Hall']}", styles["Normal"]),
                    Spacer(1, 8 * mm), table])
    return output.getvalue()


def create_hall_tickets_pdf(seating: pd.DataFrame, exam_name: str, exam_date: date) -> bytes:
    import qrcode
    from reportlab.lib.pagesizes import A5
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=A5)
    width, height = A5
    for record in seating.to_dict("records"):
        for seat_number in (1, 2):
            roll = record[f"Seat_{seat_number}_Roll"]
            if not roll:
                continue
            details = {
                "roll_no": roll,
                "name": record[f"Seat_{seat_number}_Name"],
                "exam": exam_name,
                "date": exam_date.isoformat(),
                "hall": record["Hall"],
                "row": int(record["Row"]),
                "bench": int(record["Bench"]),
                "seat": seat_number,
            }
            qr_image = qrcode.make(json.dumps(details, separators=(",", ":")))
            qr_buffer = io.BytesIO()
            qr_image.save(qr_buffer, format="PNG")
            qr_buffer.seek(0)
            pdf.setFillColorRGB(0.09, 0.24, 0.21)
            pdf.rect(0, height - 108, width, 108, fill=True, stroke=False)
            pdf.setFillColorRGB(1, 1, 1)
            pdf.setFont("Helvetica-Bold", 18)
            pdf.drawString(34, height - 48, "EXAM HALL TICKET")
            pdf.setFont("Helvetica", 11)
            pdf.drawString(34, height - 73, exam_name)
            pdf.drawString(34, height - 92, exam_date.strftime("%d %B %Y"))
            pdf.setFillColorRGB(0.12, 0.17, 0.15)
            pdf.setFont("Helvetica-Bold", 15)
            pdf.drawString(34, height - 153, details["name"])
            pdf.setFont("Helvetica", 12)
            pdf.drawString(34, height - 181, f"Roll number: {roll}")
            pdf.drawString(34, height - 207, f"Hall: {record['Hall']}")
            pdf.drawString(34, height - 233, f"Row {record['Row']}  |  Bench {record['Bench']}  |  Seat {seat_number}")
            pdf.drawImage(ImageReader(qr_buffer), width - 146, 54, width=108, height=108)
            pdf.setFont("Helvetica", 8)
            pdf.drawString(34, 42, "Present this ticket at the hall entrance for seat verification.")
            pdf.showPage()
    pdf.save()
    return output.getvalue()


def create_excel_report(
    students: pd.DataFrame,
    seating: pd.DataFrame,
    invigilators: pd.DataFrame,
    clashes: pd.DataFrame,
    exam_name: str,
    exam_date: date,
) -> bytes:
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        hall = seating.iloc[0]["Hall"] if not seating.empty else "Not assigned"
        pd.DataFrame([{"Exam": exam_name, "Date": exam_date.isoformat(),
                       "Students": len(students), "Hall": hall,
                       "Benches": len(seating)}]).to_excel(writer, sheet_name="Overview", index=False)
        students.to_excel(writer, sheet_name="Students", index=False)
        seating.to_excel(writer, sheet_name="Seating", index=False)
        invigilators.to_excel(writer, sheet_name="Invigilators", index=False)
        clashes.to_excel(writer, sheet_name="Clashes", index=False)
    return output.getvalue()


def create_examination_pdf(
    exams: list[dict[str, Any]],
    default_hall: str,
    default_students: int,
) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ordered_exams = sorted(exams, key=lambda exam: (str(exam.get("date", "")), str(exam.get("start_time", ""))))
    rows = [
        [
            exam.get("name", ""),
            _format_exam_date(exam.get("date", "")),
            exam.get("session", "Morning"),
            exam.get("start_time", ""),
            exam.get("end_time", ""),
            exam.get("hall") or default_hall,
            exam.get("total_students", default_students),
        ]
        for exam in ordered_exams
    ]
    return _create_admin_table_pdf(
        "Smart Exam Hall",
        "Examination schedule",
        ["Examination Name", "Date", "Session", "Start Time", "End Time", "Examination Hall", "Students"],
        rows,
        [76, 28, 24, 27, 27, 65, 24],
    )


def _format_exam_date(value: Any) -> str:
    try:
        return date.fromisoformat(str(value)).strftime("%d-%m-%Y")
    except ValueError:
        return str(value)


def create_student_directory_pdf(records: pd.DataFrame, exam_name: str) -> bytes:
    columns = [
        ("Roll_No", "Roll Number"),
        ("Name", "Student Name"),
        ("Division", "Division"),
        ("Examination Name", "Examination"),
        ("Seat Number", "Seat Number"),
        ("Hall Name", "Hall"),
        ("Attendance Status", "Attendance"),
    ]
    available = [(source, label) for source, label in columns if source in records.columns]
    rows = records[[source for source, _ in available]].fillna("").astype(str).values.tolist()
    return _create_admin_table_pdf(
        "Smart Exam Hall",
        f"Student directory · {exam_name}",
        [label for _, label in available],
        rows,
        [24, 43, 24, 48, 47, 42, 43],
    )


def create_invigilator_pdf(records: pd.DataFrame, report_title: str) -> bytes:
    frame = records.fillna("").astype(str)
    column_count = max(1, len(frame.columns))
    widths = [271 // column_count] * column_count
    widths[-1] += 271 - sum(widths)
    return _create_admin_table_pdf(
        "Smart Exam Hall",
        report_title,
        [str(column) for column in frame.columns],
        frame.values.tolist(),
        widths,
    )


def _create_admin_table_pdf(
    title: str,
    subtitle: str,
    headers: list[str],
    rows: list[list[Any]],
    widths_mm: list[int],
) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    output = io.BytesIO()
    page_width, _ = landscape(A4)
    generated_at = datetime.now().strftime("%d-%m-%Y %H:%M")
    document = SimpleDocTemplate(
        output,
        pagesize=landscape(A4),
        rightMargin=12 * mm,
        leftMargin=12 * mm,
        topMargin=15 * mm,
        bottomMargin=20 * mm,
        title=title,
        author="Smart Exam Hall",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ExamHallTitle", parent=styles["Title"], fontName="Helvetica-Bold",
        fontSize=20, leading=24, alignment=0, textColor=colors.HexColor("#263b9b"),
        spaceAfter=4,
    )
    subtitle_style = ParagraphStyle(
        "ExamHallSubtitle", parent=styles["Normal"], fontSize=9,
        textColor=colors.HexColor("#66708a"), spaceAfter=3,
    )
    header_style = ParagraphStyle(
        "ExamHallHeader", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=7.5, leading=9, textColor=colors.white,
    )
    cell_style = ParagraphStyle(
        "ExamHallCell", parent=styles["Normal"], fontSize=7.5,
        leading=9, textColor=colors.HexColor("#27324a"),
    )

    table_data = [[Paragraph(escape(str(value)), header_style) for value in headers]]
    table_data.extend([
        [Paragraph(escape(str(value)), cell_style) for value in row]
        for row in rows
    ])
    table = Table(
        table_data,
        colWidths=[width * mm for width in widths_mm],
        repeatRows=1,
        hAlign="LEFT",
    )
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#3348b8")),
        ("LINEBELOW", (0, 0), (-1, 0), 2, colors.HexColor("#7652ca")),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#dce1ef")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f6fc")]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))

    def draw_footer(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#dce1ef"))
        canvas.line(12 * mm, 15 * mm, page_width - 12 * mm, 15 * mm)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#66708a"))
        canvas.drawString(12 * mm, 9 * mm, f"Generated {generated_at}")
        canvas.drawRightString(page_width - 12 * mm, 9 * mm, f"Page {doc.page}")
        canvas.restoreState()

    document.build([
        Paragraph(escape(title), title_style),
        Paragraph(escape(subtitle), subtitle_style),
        Paragraph(f"Generated {generated_at}", subtitle_style),
        Spacer(1, 5 * mm),
        table,
    ], onFirstPage=draw_footer, onLaterPages=draw_footer)
    return output.getvalue()


def read_json_records(path: str | Path) -> list[dict[str, Any]]:
    """Read a JSON list without silently discarding malformed persistent data."""
    file_path = Path(path)
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except json.JSONDecodeError as error:
        raise ValueError(f"Could not read {file_path.name}: invalid JSON.") from error
    if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
        raise ValueError(f"{file_path.name} must contain a JSON list of records.")
    return data


def write_json_records(path: str | Path, records: list[dict[str, Any]]) -> None:
    """Write records atomically so an interrupted update cannot truncate the data file."""
    if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
        raise ValueError("Persistent records must be a list of objects.")
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=file_path.parent,
            prefix=f".{file_path.name}.", suffix=".tmp", delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(records, temporary_file, ensure_ascii=False, indent=2)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        temporary_path.replace(file_path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def write_csv_frame(path: str | Path, frame: pd.DataFrame) -> None:
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=file_path.parent,
            prefix=f".{file_path.name}.", suffix=".tmp", delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            frame.to_csv(temporary_file, index=False)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        temporary_path.replace(file_path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def create_attendance_excel_report(records: pd.DataFrame, exam_name: str, exam_date: date) -> bytes:
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        pd.DataFrame([{"Exam": exam_name, "Date": exam_date.isoformat(),
                       "Students": len(records),
                       "Present": int((records.get("Status", pd.Series(dtype=str)) == "Present").sum()),
                       "Absent": int((records.get("Status", pd.Series(dtype=str)) == "Absent").sum())}]
                     ).to_excel(writer, sheet_name="Summary", index=False)
        records.to_excel(writer, sheet_name="Attendance", index=False)
    return output.getvalue()


def create_attendance_report_pdf(records: pd.DataFrame, exam_name: str, exam_date: date) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet

    output = io.BytesIO()
    document = SimpleDocTemplate(output, pagesize=landscape(A4), rightMargin=12 * mm,
                                 leftMargin=12 * mm, topMargin=12 * mm, bottomMargin=12 * mm)
    columns = [column for column in ("Roll_No", "Name", "Division", "Status") if column in records]
    data = [columns] + records[columns].fillna("").astype(str).values.tolist()
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#3348b8")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d8dced")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f6fb")]),
        ("PADDING", (0, 0), (-1, -1), 7),
    ]))
    document.build([
        Paragraph("Exam Attendance Report", getSampleStyleSheet()["Title"]),
        Paragraph(f"{exam_name} | {exam_date.strftime('%d %b %Y')} | {len(records)} students",
                  getSampleStyleSheet()["Normal"]),
        Spacer(1, 7 * mm), table,
    ])
    return output.getvalue()