# Copyright (c) 2026, Invento Software Limited and contributors
# For license information, please see license.txt

import csv
import os
from typing import Any, Dict, Generator, Iterable, List, Optional, Tuple
import openpyxl


from datacon.parser import (
	format_date_system,
	format_datetime_system,
	format_time_system,
)

JOB_CARD_ALL_HEADERS = [
	"Employee ID",
	"Employee Name",
	"Department",
	"Designation",
	"Line",
	"Join Date",
	"Date",
	"IN TIME",
	"OUT TIME",
	"Late (Min)",
	"Exit Early (Min)",
	"Lunch Out",
	"Lunch IN",
	"OT HR",
	"Status",
]

STANDARD_HEADERS = [
	"Employee",
	"Log Type",
	"Time",
	"Location / Device ID",
	"Remarks",
]

EXTENDED_HEADERS = [
	"Employee",
	"Log Type",
	"Time",
	"Location / Device ID",
	"Remarks",
	"Employee Name",
	"Department",
	"Designation",
	"Status",
]


# Rows read before column widths are set. Write-only sheets need the widths before the first
# row is written, so later rows do not change them.
WIDTH_SAMPLE_ROWS = 1000
MIN_COLUMN_WIDTH = 8
MAX_COLUMN_WIDTH = 60


class AutoWidthSheet:
	"""A write-only worksheet whose columns are as wide as their data.

	The first WIDTH_SAMPLE_ROWS rows are held back, each column is sized to its longest value
	among them (header included), then they and every later row are streamed as usual.
	`close()` must be called before the workbook is saved.
	"""

	def __init__(self, worksheet):
		self.ws = worksheet
		self.pending = []
		self.flushed = False

	def append(self, row):
		if self.flushed:
			self.ws.append(row)
			return
		self.pending.append(list(row))
		if len(self.pending) >= WIDTH_SAMPLE_ROWS:
			self.flush()

	def flush(self):
		if self.flushed:
			return
		from openpyxl.utils import get_column_letter

		widths = {}
		for row in self.pending:
			for idx, value in enumerate(row, 1):
				text = "" if value is None else str(value)
				longest = max((len(line) for line in text.splitlines()), default=0)
				widths[idx] = max(widths.get(idx, 0), longest)
		for idx, width in widths.items():
			self.ws.column_dimensions[get_column_letter(idx)].width = min(
				max(width + 2, MIN_COLUMN_WIDTH), MAX_COLUMN_WIDTH
			)

		for row in self.pending:
			self.ws.append(row)
		self.pending = []
		self.flushed = True

	def close(self):
		self.flush()


class CheckinExporter:
	"""
	Streaming exporter for Job Card attendance and Employee Checkins to Excel (.xlsx) and CSV (.csv).
	Designed to handle millions of records using openpyxl's write-only XML streaming mode
	and chunked file splitting to strictly adhere to Excel's 1,048,576 row ceiling.
	"""

	def __init__(self, mode: str = "job_card", selected_columns: Optional[List[Dict[str, str]]] = None):
		"""
		mode: 'job_card' / 'as_in_pdf' (default) or 'employee_checkin' / 'standard' / 'extended'.
		selected_columns: Optional list of dicts [{'key': 'column_key', 'label': 'Header Label'}, ...]
		                 specifying exact included columns in order.
		"""
		self.mode = mode.lower() if mode else "job_card"
		self.selected_columns = selected_columns
		# Rows written to each file by the latest export, in the same order as the returned paths
		self.file_row_counts = []

		if self.selected_columns:
			self.headers = [col.get("label") or col.get("column_label") or col.get("key") for col in self.selected_columns]
			self.sheet_title = "Job Card Details" if "checkin" not in self.mode and "standard" not in self.mode else "Employee Checkin"
		elif "standard" in self.mode:
			self.headers = STANDARD_HEADERS
			self.sheet_title = "Employee Checkin"
		elif "extended" in self.mode:
			self.headers = EXTENDED_HEADERS
			self.sheet_title = "Employee Checkin"
		else:
			self.headers = JOB_CARD_ALL_HEADERS
			self.sheet_title = "Job Card Details"

	def _format_row(self, row: Dict[str, Any]) -> List[Any]:
		if self.selected_columns:
			vals = []
			for col in self.selected_columns:
				k = col.get("key") or col.get("column_key") or ""
				if k in ("employee", "employee_id"):
					v = row.get("employee") or row.get("employee_id", "")
				elif k == "time":
					v = format_datetime_system(row.get("time", ""))
				elif k in ("in_time", "out_time"):
					v = format_datetime_system(row.get(k, ""))
				elif k in ("date", "join_date"):
					v = format_date_system(row.get(k, ""))
				elif k in ("lunch_out", "lunch_in"):
					v = format_time_system(row.get(k, ""))
				elif k == "remarks":
					v = row.get("remarks", "")
				else:
					v = row.get(k, "")
				vals.append("" if v is None else v)
			return vals

		if self.mode == "standard":
			return [
				row.get("employee", ""),
				row.get("log_type", ""),
				format_datetime_system(row.get("time", "")),
				row.get("device_id", ""),
				row.get("remarks", ""),
			]
		elif self.mode == "extended":
			return [
				row.get("employee", ""),
				row.get("log_type", ""),
				format_datetime_system(row.get("time", "")),
				row.get("device_id", ""),
				row.get("remarks", ""),
				row.get("employee_name", ""),
				row.get("business_unit", ""),
				row.get("jobtitle", ""),
				row.get("status", ""),
			]
		else:
			return [
				row.get("employee") or row.get("employee_id", ""),
				row.get("employee_name", ""),
				row.get("business_unit", ""),
				row.get("jobtitle", ""),
				row.get("line", ""),
				format_date_system(row.get("join_date", "")),
				format_date_system(row.get("date", "")),
				format_datetime_system(row.get("in_time", "")),
				format_datetime_system(row.get("out_time", "")),
				row.get("late_min", ""),
				row.get("exit_early_min", ""),
				format_time_system(row.get("lunch_out", "")),
				format_time_system(row.get("lunch_in", "")),
				row.get("ot_hr", ""),
				row.get("status", ""),
			]

	def export_to_excel(
		self,
		records: Iterable[Dict[str, Any]],
		output_base_path: str,
		batch_size: Optional[int] = 1000000,
	) -> Tuple[List[str], int]:
		"""
		Streams records to Excel file(s).
		If batch_size is provided and row count exceeds batch_size,
		the output is cleanly chunked into _part1.xlsx, _part2.xlsx, etc.

		Returns (list_of_created_file_paths, total_records_written).
		"""
		# Ensure max batch_size never exceeds Excel limit of 1,048,570
		max_limit = 1000000
		if batch_size is None or batch_size > max_limit or batch_size <= 0:
			batch_size = max_limit

		base_dir = os.path.dirname(os.path.abspath(output_base_path))
		if base_dir and not os.path.exists(base_dir):
			os.makedirs(base_dir, exist_ok=True)

		root, ext = os.path.splitext(output_base_path)
		if not ext:
			ext = ".xlsx"

		self.file_row_counts = []
		created_files = []
		total_count = 0
		current_part = 1

		def get_part_path(part_num: int, is_single: bool = False) -> str:
			if is_single:
				return f"{root}{ext}"
			return f"{root}_part{part_num}{ext}"

		current_wb = openpyxl.Workbook(write_only=True)
		current_ws = AutoWidthSheet(current_wb.create_sheet(title=self.sheet_title))
		current_ws.append(self.headers)
		current_file_path = get_part_path(current_part)
		rows_in_current_file = 0

		for record in records:
			if rows_in_current_file >= batch_size:
				# Save and close current part
				current_ws.close()
				current_wb.save(current_file_path)
				created_files.append(current_file_path)
				self.file_row_counts.append(rows_in_current_file)
				current_part += 1
				current_file_path = get_part_path(current_part)
				current_wb = openpyxl.Workbook(write_only=True)
				current_ws = AutoWidthSheet(current_wb.create_sheet(title=self.sheet_title))
				current_ws.append(self.headers)
				rows_in_current_file = 0

			current_ws.append(self._format_row(record))
			rows_in_current_file += 1
			total_count += 1

		# Save final part if records were written
		if rows_in_current_file > 0 or total_count == 0:
			current_ws.close()
			if current_part == 1:
				final_path = get_part_path(1, is_single=True)
				current_wb.save(final_path)
				created_files.append(final_path)
			else:
				current_wb.save(current_file_path)
				created_files.append(current_file_path)
			self.file_row_counts.append(rows_in_current_file)

		return created_files, total_count

	def export_to_csv(
		self,
		records: Iterable[Dict[str, Any]],
		output_base_path: str,
		batch_size: Optional[int] = None,
	) -> Tuple[List[str], int]:
		"""
		Streams records to CSV file(s).
		If batch_size is provided, chunks output cleanly into _part1.csv, _part2.csv, etc.

		Returns (list_of_created_file_paths, total_records_written).
		"""
		base_dir = os.path.dirname(os.path.abspath(output_base_path))
		if base_dir and not os.path.exists(base_dir):
			os.makedirs(base_dir, exist_ok=True)

		root, ext = os.path.splitext(output_base_path)
		if not ext:
			ext = ".csv"

		self.file_row_counts = []
		created_files = []
		total_count = 0
		current_part = 1

		def get_part_path(part_num: int, is_single: bool = False) -> str:
			if is_single:
				return f"{root}{ext}"
			return f"{root}_part{part_num}{ext}"

		if batch_size is None or batch_size <= 0:
			# Single unchunked CSV
			target_path = get_part_path(1, is_single=True)
			with open(target_path, "w", newline="", encoding="utf-8") as f:
				writer = csv.writer(f)
				writer.writerow(self.headers)
				for record in records:
					writer.writerow(self._format_row(record))
					total_count += 1
			created_files.append(target_path)
			self.file_row_counts.append(total_count)
			return created_files, total_count

		# Chunked CSV
		current_file_path = get_part_path(current_part)
		f = open(current_file_path, "w", newline="", encoding="utf-8")
		writer = csv.writer(f)
		writer.writerow(self.headers)
		rows_in_current_file = 0

		try:
			for record in records:
				if rows_in_current_file >= batch_size:
					f.close()
					created_files.append(current_file_path)
					self.file_row_counts.append(rows_in_current_file)
					current_part += 1
					current_file_path = get_part_path(current_part)
					f = open(current_file_path, "w", newline="", encoding="utf-8")
					writer = csv.writer(f)
					writer.writerow(self.headers)
					rows_in_current_file = 0

				writer.writerow(self._format_row(record))
				rows_in_current_file += 1
				total_count += 1
		finally:
			f.close()

		if rows_in_current_file > 0 or total_count == 0:
			if current_part == 1:
				single_path = get_part_path(1, is_single=True)
				if current_file_path != single_path:
					os.rename(current_file_path, single_path)
					current_file_path = single_path
			created_files.append(current_file_path)
			self.file_row_counts.append(rows_in_current_file)

		return created_files, total_count


NOT_IMPORTED_HEADERS = [
	"Employee ID",
	"Employee Name (PDF)",
	"Log Type",
	"Time",
	"Location / Device ID",
	"Remarks",
	"Reason",
]


class NotImportedPunchWriter:
	"""Writes the punches a direct import failed to insert to Excel, one row each with the reason.

	Duplicates are not written: those checkins are already in the database.

	Rows are streamed to a write-only workbook as they are rejected, so a large import does not
	hold them in memory. A file is started only once the first punch is rejected, and a new part
	is started every `batch_size` rows to stay under Excel's row limit.
	"""

	def __init__(self, output_base_path: str, batch_size: int = 1000000):
		self.root, ext = os.path.splitext(output_base_path)
		self.ext = ext or ".xlsx"
		self.batch_size = min(batch_size or 1000000, 1000000)
		self.file_paths = []
		self.file_row_counts = []
		self.total_rows = 0
		self._wb = None
		self._ws = None

	def _start_part(self):
		self._wb = openpyxl.Workbook(write_only=True)
		self._ws = AutoWidthSheet(self._wb.create_sheet(title="Not Imported"))
		self._ws.append(NOT_IMPORTED_HEADERS)
		self.file_row_counts.append(0)

	def _save_part(self):
		path = f"{self.root}_part{len(self.file_row_counts)}{self.ext}"
		self._ws.close()
		self._wb.save(path)
		self.file_paths.append(path)
		self._wb = self._ws = None

	def add(self, record: Dict[str, Any], reason: str):
		if self._wb is None:
			self._start_part()
		elif self.file_row_counts[-1] >= self.batch_size:
			self._save_part()
			self._start_part()

		self._ws.append([
			record.get("employee") or record.get("employee_id") or "",
			record.get("employee_name") or "",
			record.get("log_type") or "",
			format_datetime_system(record.get("time") or ""),
			record.get("device_id") or "",
			record.get("remarks") or "",
			reason,
		])
		self.file_row_counts[-1] += 1
		self.total_rows += 1

	def close(self) -> List[str]:
		"""Saves the last part and returns every file written. A single part drops the _part1 suffix."""
		if self._wb is not None:
			self._save_part()
		if len(self.file_paths) == 1:
			single = f"{self.root}{self.ext}"
			os.replace(self.file_paths[0], single)
			self.file_paths[0] = single
		return self.file_paths


MISSING_EMPLOYEE_HEADERS = [
	"Employee ID",
	"Employee Name (PDF)",
	"Department (PDF)",
	"Designation (PDF)",
	"Line (PDF)",
	"Join Date (PDF)",
	"Punches Not Imported",
	"First Punch",
	"Last Punch",
]


def write_missing_employees_file(output_path: str, unknown_employee_details: Dict[str, Dict[str, Any]]) -> int:
	"""Writes the employees a direct import could not find, with what the PDF says about them.

	Returns the number of employees written.
	"""
	wb = openpyxl.Workbook(write_only=True)
	ws = AutoWidthSheet(wb.create_sheet(title="Missing Employees"))
	ws.append(MISSING_EMPLOYEE_HEADERS)
	for d in sorted(unknown_employee_details.values(), key=lambda d: d["employee"]):
		ws.append([
			d["employee"],
			d["employee_name"],
			d["department"],
			d["designation"],
			d["line"],
			format_date_system(d["join_date"]) if d["join_date"] else "",
			d["punches"],
			format_datetime_system(d["first_punch"]),
			format_datetime_system(d["last_punch"]),
		])
	ws.close()
	wb.save(output_path)
	return len(unknown_employee_details)


def write_missing_master_file(output_path: str, doctype: str, rows: List[Dict[str, Any]]) -> int:
	"""Writes the values of one master (Department, Designation ...) named in the PDF that do not
	exist on the site, with how many of the missing employees use each.

	Returns the number of values written.
	"""
	wb = openpyxl.Workbook(write_only=True)
	ws = AutoWidthSheet(wb.create_sheet(title=f"Missing {doctype}s"[:31]))
	ws.append([doctype, "Employees Using It"])
	for row in rows:
		ws.append([row["value"], len(row["employees"])])
	ws.close()
	wb.save(output_path)
	return len(rows)
