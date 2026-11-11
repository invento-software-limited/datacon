# Copyright (c) 2026, Invento Software Limited and contributors
# For license information, please see license.txt

import os
import re
from datetime import datetime
from typing import Any, Callable, Dict, Generator, Iterable, List, Optional, Tuple
import pymupdf


# Regex patterns for Job Card Details header and employee card
RE_COMPANY = re.compile(r"Farseeing\s+Knit\s+Composite\s+Ltd\.", re.IGNORECASE)
RE_REPORT_DATE = re.compile(r"Report\s*Date\s*[:：]?\s*([A-Za-z]{3,}\s*,\s*\d{2,4})", re.IGNORECASE)
RE_PRINT_DATE = re.compile(r"Print\s*Date\s*[:：]?\s*(\d{1,2}/\d{1,2}/\d{2,4})", re.IGNORECASE)

# Timestamp pattern: matches both "01/09/26 07:56:13", "01/09/2607:56:13", "2026-09-01 07:56:13"
RE_NORM_DATETIME = re.compile(
	r"^(\d{1,2}[/-]\d{1,2}[/-](?:[12]\d{3}|\d{2})|(?:\d{4})[/-]\d{1,2}[/-]\d{1,2})\s*(\d{1,2}:\d{2}(?::\d{2})?)"
)

# Row starting with SL (1-31) and Date (DD/MM/YY or YYYY-MM-DD)
RE_ROW_START = re.compile(r"^\s*(\d{1,2})\s+(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}[/-]\d{1,2}[/-]\d{1,2})(.*)$")

# Known non-punch attendance statuses
NON_PUNCH_STATUSES = {
	"off day",
	"holiday",
	"absent",
	"leave",
	"leave: sl",
	"leave: cl",
	"leave: el",
	"leave: ml",
}

# Daily table columns as (key, left edge, right edge), matched against each word's left x position
TABLE_COLUMNS = (
	("sl", 0, 50),
	("date", 50, 95),
	("in_time", 95, 175),
	("out_time", 175, 245),
	("late_min", 245, 310),
	("exit_early_min", 310, 375),
	("lunch_out", 375, 425),
	("lunch_in", 425, 465),
	("ot_hr", 465, 500),
	("status", 500, float("inf")),
)
# Continuation pages have no column heading, so their first row starts at y=171
TABLE_TOP_Y = 160
TABLE_ROW_Y_TOLERANCE = 4
TABLE_END_LABELS = {"DAYS", "NUMBER", "TOTAL"}
RE_TABLE_DATE = re.compile(r"^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}$")
EMPLOYEE_BOX_ROW_Y_TOLERANCE = 5
EMPLOYEE_BOX_ROWS = (
	(("Employee", "ID"), "employee_id", ("Name",), "employee_name"),
	(("Business", "Unit"), "business_unit", ("Jobtitle",), "jobtitle"),
	(("Line",), "line", ("Join", "Date"), "join_date"),
)


def find_pdf_files(directory: str, recursive: bool = True) -> List[str]:
	"""Sorted .pdf paths in a directory, matching the extension in any letter case."""
	if not recursive:
		return sorted(e.path for e in os.scandir(directory) if e.is_file() and e.name.lower().endswith(".pdf"))

	return sorted(
		os.path.join(root, name)
		for root, _, names in os.walk(directory)
		for name in names
		if name.lower().endswith(".pdf")
	)


def group_words_into_rows(words: Iterable[Tuple], tolerance: float) -> List[List[Tuple]]:
	"""Groups PyMuPDF word tuples into visual rows by their top y position."""
	rows = []
	for word in sorted(words, key=lambda w: w[1]):
		if rows and word[1] - rows[-1][0][1] <= tolerance:
			rows[-1].append(word)
		else:
			rows.append([word])
	return rows


def normalize_datetime(dt_str: str) -> Optional[str]:
	"""
	Normalizes a DD/MM/YY HH:MM:SS, DD/MM/YYYY, or YYYY-MM-DD HH:MM:SS string
	into standard ISO 'YYYY-MM-DD HH:MM:SS' format.
	Handles timestamps both with and without space (e.g. '01/09/26 07:56:13' or '01/09/2607:56:13').
	"""
	if not dt_str or not dt_str.strip():
		return None

	s = dt_str.strip()
	m = RE_NORM_DATETIME.match(s)
	if not m:
		return None

	date_part, time_part = m.group(1), m.group(2)

	# Normalize date
	date_delimiters = ["/", "-"]
	d_parts = None
	for delim in date_delimiters:
		if delim in date_part:
			d_parts = date_part.split(delim)
			break

	if not d_parts or len(d_parts) != 3:
		return None

	try:
		if len(d_parts[0]) == 4:
			# YYYY-MM-DD
			year = int(d_parts[0])
			month = int(d_parts[1])
			day = int(d_parts[2])
		else:
			# DD-MM-YY or DD-MM-YYYY
			day = int(d_parts[0])
			month = int(d_parts[1])
			year = int(d_parts[2])
	except ValueError:
		return None

	# Handle 2-digit years
	if year < 100:
		year = 2000 + year

	# Normalize time
	t_parts = time_part.split(":")
	try:
		hour = int(t_parts[0])
		minute = int(t_parts[1])
		second = int(t_parts[2]) if len(t_parts) > 2 else 0
	except (ValueError, IndexError):
		return None

	return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{second:02d}"


def normalize_date(d_str: str) -> Optional[str]:
	"""
	Normalizes a DD/MM/YY, DD/MM/YYYY, or YYYY-MM-DD string into 'YYYY-MM-DD'.
	"""
	if not d_str or not d_str.strip():
		return None
	s = d_str.strip()
	delims = ["/", "-"]
	d_parts = None
	for d in delims:
		if d in s:
			d_parts = s.split(d)
			break
	if not d_parts or len(d_parts) != 3:
		return None
	try:
		if len(d_parts[0]) == 4:
			year = int(d_parts[0])
			month = int(d_parts[1])
			day = int(d_parts[2])
		else:
			day = int(d_parts[0])
			month = int(d_parts[1])
			year = int(d_parts[2])
	except ValueError:
		return None
	if year < 100:
		year = 2000 + year
	return f"{year:04d}-{month:02d}-{day:02d}"


def format_date_system(d_str: Any) -> str:
	"""
	Formats a date into Frappe's current system date format (e.g. dd-mm-yyyy).
	Falls back cleanly if Frappe site context is absent.
	"""
	if not d_str:
		return ""
	s = str(d_str).strip()
	norm = normalize_date(s)
	if not norm:
		# Try textual month e.g. 01-Nov-15
		try:
			import frappe
			from frappe.utils import getdate, format_date
			gd = getdate(s)
			if gd:
				return format_date(gd)
		except Exception:
			pass
		return s

	try:
		import frappe
		from frappe.utils import format_date
		return format_date(norm)
	except Exception:
		# Fallback to DD-MM-YYYY
		parts = norm.split("-")
		return f"{parts[2]}-{parts[1]}-{parts[0]}"


def format_datetime_system(dt_str: Any) -> str:
	"""
	Formats a datetime into Frappe's current system date and time format (e.g. dd-mm-yyyy HH:mm:ss).
	Falls back cleanly if Frappe site context is absent.
	"""
	if not dt_str:
		return ""
	s = str(dt_str).strip()
	# If string is only a time (no date separator), use format_time_system
	if "/" not in s and "-" not in s:
		return format_time_system(s)

	norm = normalize_datetime(s)
	if not norm:
		return s

	try:
		import frappe
		from frappe.utils import format_datetime
		return format_datetime(norm)
	except Exception:
		parts = norm.split(" ")
		d_parts = parts[0].split("-")
		return f"{d_parts[2]}-{d_parts[1]}-{d_parts[0]} {parts[1]}"


def format_time_system(t_str: Any) -> str:
	"""
	Formats a time string (e.g. '07:56:13' or '07:56') into Frappe's current system time format.
	"""
	if not t_str:
		return ""
	s = str(t_str).strip()
	if "/" in s or "-" in s:
		return format_datetime_system(s)

	try:
		import frappe
		from frappe.utils import format_time
		return format_time(s)
	except Exception:
		return s


def format_daily_row(row: Dict[str, Any]) -> Dict[str, Any]:
	"""Returns a daily row with its PDF date and time values in the system display format."""
	formatted = dict(row)
	for formatter, keys in (
		(format_date_system, ("join_date", "date")),
		(format_datetime_system, ("in_time", "out_time")),
		(format_time_system, ("lunch_out", "lunch_in")),
	):
		for key in keys:
			formatted[key] = formatter(row.get(key, ""))
	return formatted


class JobCardParser:
	"""
	High-performance streaming parser for Farseeing Knit Composite Ltd.
	(Shangu Group) Job Card attendance PDFs.
	Extracts metadata and daily punch timestamps into Frappe Employee Checkin records.
	"""

	def __init__(self, default_device_id: str = ""):
		self.default_device_id = default_device_id

	def parse_metadata_from_text(self, text: str) -> Dict[str, Any]:
		"""Extracts header metadata (Employee ID, Name, Business Unit, Jobtitle, etc.) from page text."""
		metadata = {
			"employee_id": None,
			"employee_name": None,
			"business_unit": None,
			"jobtitle": None,
			"line": None,
			"join_date": None,
			"report_date": None,
			"print_date": None,
		}

		# Employee ID (supports both standard and inverted layouts)
		m = re.search(r"Employee\s*ID\s*[:：]?\s*([A-Za-z0-9_-]+)", text, re.IGNORECASE)
		if m and m.group(1).upper() not in ("SL", "NO", "NAME", "LINE", "BUSINESS", "JOBTITLE"):
			metadata["employee_id"] = m.group(1).strip()
		else:
			m2 = re.search(r"([A-Za-z0-9_-]+)\s*(?:\n|\s)*Employee\s*ID", text, re.IGNORECASE)
			if m2 and m2.group(1).upper() not in ("SL", "NO", "NAME", "LINE", "BUSINESS", "JOBTITLE"):
				metadata["employee_id"] = m2.group(1).strip()

		# Name (supports both standard and inverted layouts)
		m = re.search(r"Name\s*[:：]\s*([^\n\r]+?)(?=\s+(?:Business\s*Unit|Jobtitle|Line|Join\s*Date)|$)", text, re.IGNORECASE) or re.search(
			r"([^\n\r]+?)\s*(?:\n|\s)*Name\s*[:：]?", text, re.IGNORECASE
		)
		if m:
			metadata["employee_name"] = m.group(1).strip()

		# Business Unit
		m = re.search(r"Business\s*Unit\s*[:：]\s*([^\n\r]+?)(?=\s+(?:Jobtitle|Line|Join\s*Date|Name)|$)", text, re.IGNORECASE) or re.search(
			r"([^\n\r]+?)\s*(?:\n|\s)*Business\s*Unit", text, re.IGNORECASE
		)
		if m:
			metadata["business_unit"] = m.group(1).strip()

		# Jobtitle
		m = re.search(r"Jobtitle\s*[:：]\s*([^\n\r]+?)(?=\s+(?:Line|Join\s*Date|Business\s*Unit)|$)", text, re.IGNORECASE) or re.search(
			r"([^\n\r]+?)\s*(?:\n|\s)*Jobtitle", text, re.IGNORECASE
		)
		if m:
			metadata["jobtitle"] = m.group(1).strip()

		# Line
		m = re.search(r"Line\s*[:：]\s*([^\n\r]*?)(?=\s+(?:Join\s*Date|Jobtitle)|$)", text, re.IGNORECASE) or re.search(
			# Case-sensitive: job titles such as "LINE IRON MAN" must not match the "Line" label
			r"([^\n\r]*?)\s*(?:\n|\s)*\bLine\b\s*[:：]?", text
		)
		if m:
			val = m.group(1).strip()
			metadata["line"] = "" if val in (":", "：") else val.lstrip(":：").strip()

		# Join Date
		m = re.search(r"Join\s*Date\s*[:：]?\s*([0-9]{1,2}-[A-Za-z]{3}-[0-9]{2,4})", text, re.IGNORECASE) or re.search(
			r"([0-9]{1,2}-[A-Za-z]{3}-[0-9]{2,4})\s*(?:\n|\s)*Join\s*Date", text, re.IGNORECASE
		)
		if m:
			metadata["join_date"] = m.group(1).strip()

		m = RE_REPORT_DATE.search(text)
		if m:
			metadata["report_date"] = m.group(1).strip()

		m = RE_PRINT_DATE.search(text)
		if m:
			metadata["print_date"] = m.group(1).strip()

		return metadata

	def parse_page_text_lines(self, text: str) -> List[Dict[str, Any]]:
		"""
		Parses horizontal text lines where SL NO and Date start each row.
		"""
		rows_data = []
		lines = text.split("\n")

		for line in lines:
			line_s = line.strip()
			if not line_s:
				continue

			m = RE_ROW_START.match(line_s)
			if not m:
				continue

			sl = m.group(1)
			date_val = m.group(2)
			remainder = m.group(3).strip()

			status = None
			for nps in NON_PUNCH_STATUSES:
				if nps in remainder.lower():
					status = nps.title()
					break

			timestamps = re.findall(r"(\d{1,2}/\d{1,2}/\d{2,4}\s+\d{1,2}:\d{2}(?::\d{2})?)", remainder)

			in_time = timestamps[0] if len(timestamps) > 0 else None
			out_time = timestamps[1] if len(timestamps) > 1 else None

			# Extract lunch_out and lunch_in if standalone times exist in remainder
			rem_without_ts = remainder
			for ts in timestamps:
				rem_without_ts = rem_without_ts.replace(ts, "")
			times = re.findall(r"\b(\d{1,2}:\d{2}(?::\d{2})?)\b", rem_without_ts)
			lunch_out = times[0] if len(times) > 0 else None
			lunch_in = times[1] if len(times) > 1 else None

			if not status and "present" in remainder.lower():
				status = "Present"

			rows_data.append({
				"sl": sl,
				"date": date_val,
				"in_time": in_time,
				"out_time": out_time,
				"lunch_out": lunch_out,
				"lunch_in": lunch_in,
				"status": status,
			})

		return rows_data

	def parse_page_table(self, page) -> List[Dict[str, Any]]:
		"""
		Fallback table extractor using PyMuPDF's table detection.
		"""
		try:
			tabs = page.find_tables()
		except Exception:
			return []

		if not tabs or len(tabs.tables) == 0:
			return []

		rows_data = []
		for tab in tabs.tables:
			extracted = tab.extract()
			if not extracted or len(extracted) < 2:
				continue

			# Identify columns from header row
			header = [str(c or "").strip().upper() for c in extracted[0]]
			col_map = {}
			for idx, col_name in enumerate(header):
				clean_col = re.sub(r"[^A-Z]", "", col_name)
				if "SL" in clean_col:
					col_map["sl"] = idx
				elif "DATE" in clean_col and "IN" not in clean_col and "OUT" not in clean_col:
					col_map["date"] = idx
				elif "INTIME" in clean_col or clean_col == "IN":
					col_map["in_time"] = idx
				elif "OUTTIME" in clean_col or clean_col == "OUT":
					col_map["out_time"] = idx
				elif "STATUS" in clean_col:
					col_map["status"] = idx

			if "date" not in col_map and ("in_time" not in col_map and "out_time" not in col_map):
				continue

			for r in extracted[1:]:
				if not r:
					continue
				sl = r[col_map["sl"]].strip() if "sl" in col_map and col_map["sl"] < len(r) and r[col_map["sl"]] else None
				date_val = r[col_map["date"]].strip() if "date" in col_map and col_map["date"] < len(r) and r[col_map["date"]] else None
				in_time = r[col_map["in_time"]].strip() if "in_time" in col_map and col_map["in_time"] < len(r) and r[col_map["in_time"]] else None
				out_time = r[col_map["out_time"]].strip() if "out_time" in col_map and col_map["out_time"] < len(r) and r[col_map["out_time"]] else None
				status = r[col_map["status"]].strip() if "status" in col_map and col_map["status"] < len(r) and r[col_map["status"]] else None

				if date_val:
					rows_data.append({
						"sl": sl,
						"date": date_val,
						"in_time": in_time,
						"out_time": out_time,
						"status": status,
					})

		return rows_data

	def parse_page(self, page, page_number: int = 1) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
		"""
		Parses a single PyMuPDF page.
		Returns (metadata_dict, checkin_records_list).
		Each checkin record contains employee, log_type, time, lunch_out, lunch_in, device_id, etc.
		"""
		metadata, daily_rows = self.parse_page_daily_rows(page, page_number=page_number)
		emp_id = metadata.get("employee_id")
		if not emp_id:
			return metadata, []

		checkins = []
		for r in daily_rows:
			raw_in = r.get("in_time")
			raw_out = r.get("out_time")
			raw_lunch_in = r.get("lunch_in")
			raw_lunch_out = r.get("lunch_out")
			status = r.get("status") or ""
			raw_date = r.get("date") or ""
			norm_date = normalize_date(raw_date)
			if not norm_date and raw_in:
				norm_in_temp = normalize_datetime(raw_in)
				if norm_in_temp:
					norm_date = norm_in_temp.split()[0]

			# 1. Parse IN punch
			if raw_in:
				norm_in = normalize_datetime(raw_in)
				if norm_in:
					checkins.append({
						"employee": emp_id,
						"employee_id": emp_id,
						"log_type": "IN",
						"time": norm_in,
						"device_id": self.default_device_id,
						"remarks": "",
						"employee_name": metadata.get("employee_name"),
						"business_unit": metadata.get("business_unit"),
						"jobtitle": metadata.get("jobtitle"),
						"line": metadata.get("line"),
						"join_date": metadata.get("join_date"),
						"status": status,
						"raw_date": raw_date,
					})

			# 2. Parse OUT punch
			if raw_out:
				norm_out = normalize_datetime(raw_out)
				if norm_out:
					checkins.append({
						"employee": emp_id,
						"employee_id": emp_id,
						"log_type": "OUT",
						"time": norm_out,
						"device_id": self.default_device_id,
						"remarks": "",
						"employee_name": metadata.get("employee_name"),
						"business_unit": metadata.get("business_unit"),
						"jobtitle": metadata.get("jobtitle"),
						"line": metadata.get("line"),
						"join_date": metadata.get("join_date"),
						"status": status,
						"raw_date": raw_date,
					})

			# 3. Parse Lunch IN punch
			if raw_lunch_in:
				norm_lunch_in = normalize_datetime(raw_lunch_in)
				if not norm_lunch_in and norm_date:
					norm_lunch_in = normalize_datetime(f"{norm_date} {raw_lunch_in}")
				if norm_lunch_in:
					checkins.append({
						"employee": emp_id,
						"employee_id": emp_id,
						"log_type": "",
						"time": norm_lunch_in,
						"device_id": self.default_device_id,
						"remarks": "Lunch IN",
						"employee_name": metadata.get("employee_name"),
						"business_unit": metadata.get("business_unit"),
						"jobtitle": metadata.get("jobtitle"),
						"line": metadata.get("line"),
						"join_date": metadata.get("join_date"),
						"status": status,
						"raw_date": raw_date,
					})

			# 4. Parse Lunch Out punch
			if raw_lunch_out:
				norm_lunch_out = normalize_datetime(raw_lunch_out)
				if not norm_lunch_out and norm_date:
					norm_lunch_out = normalize_datetime(f"{norm_date} {raw_lunch_out}")
				if norm_lunch_out:
					checkins.append({
						"employee": emp_id,
						"employee_id": emp_id,
						"log_type": "",
						"time": norm_lunch_out,
						"device_id": self.default_device_id,
						"remarks": "Lunch Out",
						"employee_name": metadata.get("employee_name"),
						"business_unit": metadata.get("business_unit"),
						"jobtitle": metadata.get("jobtitle"),
						"line": metadata.get("line"),
						"join_date": metadata.get("join_date"),
						"status": status,
						"raw_date": raw_date,
					})

		return metadata, checkins

	def stream_pdf_checkins(
		self,
		pdf_path: str,
		progress_callback: Optional[Callable[[int, int, Dict[str, Any]], None]] = None,
	) -> Generator[Dict[str, Any], None, None]:
		"""
		High-scale generator yielding checkin dicts page-by-page.
		Pages are closed and garbage collected immediately, keeping RAM near zero.
		"""
		doc = pymupdf.open(pdf_path)
		total_pages = len(doc)

		for page_idx in range(total_pages):
			page = doc.load_page(page_idx)
			metadata, checkins = self.parse_page(page, page_number=page_idx + 1)
			del page  # Free C memory immediately

			if progress_callback:
				progress_callback(page_idx + 1, total_pages, metadata)

			for chk in checkins:
				yield chk

		doc.close()

	def read_employee_box(self, words: List[Tuple]) -> Dict[str, Optional[str]]:
		"""
		Reads the employee box from word positions. Continuation pages print its labels without
		colons and follow them in text order with the first row's SL NO, which text matching would pick up.
		"""
		fields = {}
		for row in group_words_into_rows((w for w in words if w[1] < TABLE_TOP_Y), EMPLOYEE_BOX_ROW_Y_TOLERANCE):
			tokens = [w[4] for w in sorted(row, key=lambda w: w[0])]
			labels = [t.rstrip(":：") for t in tokens]

			for first, first_key, second, second_key in EMPLOYEE_BOX_ROWS:
				if tuple(labels[: len(first)]) != first:
					continue

				split_at = next(
					(i for i in range(len(first), len(labels)) if tuple(labels[i : i + len(second)]) == second),
					None,
				)
				if split_at is None:
					continue

				for key, part in (
					(first_key, tokens[len(first) : split_at]),
					(second_key, tokens[split_at + len(second) :]),
				):
					fields[key] = " ".join(t for t in part if t not in (":", "：")) or None

		return fields

	def extract_table_rows(self, words: List[Tuple]) -> List[Dict[str, str]]:
		"""
		Reads the daily table from individual word positions.
		Text blocks cannot be used here: PyMuPDF sometimes merges neighbouring columns into one block.
		"""
		summary_y = min(
			(w[1] for w in words if w[4].upper() in TABLE_END_LABELS and w[1] >= TABLE_TOP_Y),
			default=float("inf"),
		)

		rows = []
		for line in group_words_into_rows(
			(w for w in words if TABLE_TOP_Y <= w[1] < summary_y - 2), TABLE_ROW_Y_TOLERANCE
		):
			cells = {}
			for word in sorted(line, key=lambda w: w[0]):
				for key, left, right in TABLE_COLUMNS:
					if left <= word[0] < right:
						cells[key] = f"{cells[key]} {word[4]}" if key in cells else word[4]
						break

			if RE_TABLE_DATE.match(cells.get("date", "")):
				rows.append(cells)

		return rows

	def parse_page_daily_rows(self, page, page_number: int = 1) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
		"""
		Extracts all Job Card daily rows from a page with all columns except SL NO:
		Employee ID, Name, Business Unit, Jobtitle, Line, Join Date, Date, IN TIME,
		OUT TIME, Late (Min), Exit Early (Min), Lunch Out, Lunch IN, OT HR, Status.
		Date and time values stay as printed in the PDF: their day-first order is known,
		and a system-formatted value cannot be read back reliably. Use format_daily_row to display them.
		"""
		text = page.get_text()
		words = page.get_text("words")
		metadata = self.parse_metadata_from_text(text)
		metadata.update(self.read_employee_box(words))
		metadata["page_number"] = page_number

		emp_id = metadata.get("employee_id") or ""
		emp_name = metadata.get("employee_name") or ""
		b_unit = metadata.get("business_unit") or ""
		jobtitle = metadata.get("jobtitle") or ""
		line = metadata.get("line") or ""
		join_date = metadata.get("join_date") or ""

		# 1. Word-position table reader
		table_rows = self.extract_table_rows(words)

		daily_rows = []
		if table_rows:
			for d in table_rows:
				daily_rows.append({
					"employee": emp_id,
					"employee_name": emp_name,
					"business_unit": b_unit,
					"jobtitle": jobtitle,
					"line": line,
					"join_date": join_date,
					"date": d.get("date", ""),
					"in_time": d.get("in_time", ""),
					"out_time": d.get("out_time", ""),
					"late_min": d.get("late_min", ""),
					"exit_early_min": d.get("exit_early_min", ""),
					"lunch_out": d.get("lunch_out", ""),
					"lunch_in": d.get("lunch_in", ""),
					"ot_hr": d.get("ot_hr", ""),
					"status": d.get("status", ""),
				})
			return metadata, daily_rows

		# 2. Fallback to horizontal text lines or table detection
		rows = self.parse_page_text_lines(text)
		if not rows or len(rows) < 5:
			tab_rows = self.parse_page_table(page)
			if len(tab_rows) > len(rows):
				rows = tab_rows

		for r in rows:
			if r.get("date"):
				daily_rows.append({
					"employee": emp_id,
					"employee_name": emp_name,
					"business_unit": b_unit,
					"jobtitle": jobtitle,
					"line": line,
					"join_date": join_date,
					"date": r.get("date", ""),
					"in_time": r.get("in_time", "") or "",
					"out_time": r.get("out_time", "") or "",
					"late_min": r.get("late", "") or r.get("late_min", "") or "",
					"exit_early_min": r.get("exit_early", "") or r.get("exit_early_min", "") or "",
					"lunch_out": r.get("lunch_out", "") or "",
					"lunch_in": r.get("lunch_in", "") or "",
					"ot_hr": r.get("ot", "") or r.get("ot_hr", "") or "",
					"status": r.get("status", "") or "",
				})

		return metadata, daily_rows

	def stream_pdf_daily_rows(
		self,
		pdf_path: str,
		progress_callback: Optional[Callable[[int, int, Dict[str, Any]], None]] = None,
	) -> Generator[Dict[str, Any], None, None]:
		"""
		High-scale generator yielding daily Job Card row dicts page-by-page.
		Each row contains all 15 Job Card columns (omits SL NO).
		"""
		doc = pymupdf.open(pdf_path)
		total_pages = len(doc)

		for page_idx in range(total_pages):
			page = doc.load_page(page_idx)
			metadata, daily_rows = self.parse_page_daily_rows(page, page_number=page_idx + 1)
			del page

			if progress_callback:
				progress_callback(page_idx + 1, total_pages, metadata)

			for row in daily_rows:
				yield row

		doc.close()
