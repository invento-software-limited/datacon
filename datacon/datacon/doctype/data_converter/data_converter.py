# Copyright (c) 2026, Invento Software Limited and contributors
# For license information, please see license.txt

import importlib
import os
import re
import shutil
import sys
import tempfile
import time
import pymupdf
import frappe
from frappe import _
from frappe.core.doctype.file.utils import get_content_hash
from frappe.model.document import Document
from frappe.utils import now_datetime
from frappe.utils.background_jobs import is_job_enqueued


def reload_datacon_modules():
	"""Ensures fresh code is loaded even in long-running background workers."""
	for mod_name in ["datacon.parser", "datacon.exporter", "datacon.importer"]:
		if mod_name in sys.modules:
			try:
				importlib.reload(sys.modules[mod_name])
			except Exception:
				pass
		else:
			try:
				__import__(mod_name)
			except Exception:
				pass


DEFAULT_PDF_COLUMNS = [
	{"column_key": "employee_id", "column_label": "Employee ID", "include": 1},
	{"column_key": "employee_name", "column_label": "Employee Name", "include": 1},
	{"column_key": "business_unit", "column_label": "Department", "include": 1},
	{"column_key": "jobtitle", "column_label": "Designation", "include": 1},
	{"column_key": "line", "column_label": "Line", "include": 1},
	{"column_key": "join_date", "column_label": "Join Date", "include": 1},
	{"column_key": "date", "column_label": "Date", "include": 1},
	{"column_key": "in_time", "column_label": "IN TIME", "include": 1},
	{"column_key": "out_time", "column_label": "OUT TIME", "include": 1},
	{"column_key": "late_min", "column_label": "Late (Min)", "include": 1},
	{"column_key": "exit_early_min", "column_label": "Exit Early (Min)", "include": 1},
	{"column_key": "lunch_out", "column_label": "Lunch Out", "include": 1},
	{"column_key": "lunch_in", "column_label": "Lunch IN", "include": 1},
	{"column_key": "ot_hr", "column_label": "OT HR", "include": 1},
	{"column_key": "status", "column_label": "Status", "include": 1},
]

DEFAULT_CHECKIN_COLUMNS = [
	{"column_key": "employee", "column_label": "Employee", "include": 1},
	{"column_key": "log_type", "column_label": "Log Type", "include": 1},
	{"column_key": "time", "column_label": "Time", "include": 1},
	{"column_key": "device_id", "column_label": "Location / Device ID", "include": 1},
	{"column_key": "remarks", "column_label": "Remarks", "include": 1},
	{"column_key": "employee_name", "column_label": "Employee Name", "include": 1},
	{"column_key": "business_unit", "column_label": "Department", "include": 1},
	{"column_key": "jobtitle", "column_label": "Designation", "include": 1},
	{"column_key": "status", "column_label": "Status", "include": 1},
]


# Hidden file in an uploaded folder holding the name the folder had on the user's computer. The
# server folder can be "<name>-1" when that name was taken, but downloads use the original name.
UPLOAD_NAME_MARKER = ".datacon_folder_name"


# A job card page is one employee's month: about 31 daily rows, or about 100 punches as checkins (measured on Shangu job cards)
ESTIMATED_ROWS_PER_PAGE = {"As in PDF": 31, "Employee Checkin": 100}
# Seconds per row used until finished runs give a measured rate
DEFAULT_SECONDS_PER_ROW = {"import": 0.01, "file": 0.005}
TIMEOUT_SAFETY_FACTOR = 3
# Time for worker start, page counting, attaching outputs and the ZIP
TIMEOUT_FIXED_SECONDS = 300
MIN_TIMEOUT_SECONDS = 600
MAX_TIMEOUT_SECONDS = 24 * 60 * 60


def count_pdf_pages(pdf_paths: list[str]) -> int:
	"""Counts pages without reading them. PDFs that cannot be opened count as none; the job reports them."""
	total = 0
	for path in pdf_paths:
		try:
			with pymupdf.open(path) as pdf:
				total += len(pdf)
		except Exception:
			continue
	return total


def get_seconds_per_row(export_format: str | None) -> float:
	"""Slowest of the default rate and the rate measured on recent finished runs of the same kind."""
	is_import = export_format == "Direct Import to Database"
	default = DEFAULT_SECONDS_PER_ROW["import" if is_import else "file"]
	runs = frappe.get_all(
		"Data Converter",
		filters={
			"status": "Completed",
			"total_records": (">", 0),
			"time_taken": (">", 0),
			"export_format": ("=" if is_import else "!=", "Direct Import to Database"),
		},
		fields=["time_taken", "total_records"],
		order_by="modified desc",
		limit=20,
	)
	measured = [r.time_taken / r.total_records for r in runs]
	return max([default, *measured])


def get_conversion_timeout(estimated_rows: int, export_format: str | None) -> int:
	"""Job timeout in seconds, sized to the rows the PDFs are expected to hold."""
	seconds = estimated_rows * get_seconds_per_row(export_format) * TIMEOUT_SAFETY_FACTOR + TIMEOUT_FIXED_SECONDS
	return int(min(MAX_TIMEOUT_SECONDS, max(MIN_TIMEOUT_SECONDS, seconds)))


def get_company_first_name(company: str | None) -> str:
	"""First word of the company name, e.g. "Shangu" for "Shangu Garments Ltd."."""
	if not company:
		return ""
	company_name = frappe.get_cached_value("Company", company, "company_name") or company
	words = company_name.split()
	return words[0].strip(".,;:") if words else ""


def get_source_name(pdf_file: str | None, server_file_path: str | None) -> str:
	"""The uploaded file's name, or the server file or folder name as the user knows it, without ".pdf"."""
	path = (server_file_path or "").strip()
	if path:
		if os.path.isdir(path):
			return get_folder_display_name(path)
		return os.path.splitext(os.path.basename(path.rstrip("/\\")))[0]
	if pdf_file:
		# The uploaded name, without the suffix Frappe adds when a file name is taken
		file_name = frappe.db.get_value("File", {"file_url": pdf_file}, "file_name") or os.path.basename(pdf_file)
		return os.path.splitext(file_name)[0]
	return ""


def build_title(company, pdf_file, server_file_path, with_source_only: bool = False) -> str:
	"""Company first name + file or folder name. Empty without a file or folder when `with_source_only`."""
	source = get_source_name(pdf_file, server_file_path)
	if with_source_only and not source:
		return ""
	return " ".join(part for part in (get_company_first_name(company), source) if part)


def get_folder_display_name(folder_path: str) -> str:
	"""The name of a folder as the user knows it: the uploaded name if recorded, else its own."""
	marker = os.path.join(folder_path, UPLOAD_NAME_MARKER)
	if os.path.isfile(marker):
		with open(marker, encoding="utf-8") as f:
			name = f.read().strip()
		if name:
			return name
	return os.path.basename(os.path.normpath(folder_path))


def get_free_name(directory: str, name: str, is_taken=None) -> str:
	"""`name` if nothing in `directory` has it, else "name-1", "name-2" ... (before the extension).

	`is_taken` can mark more names as used, such as file records whose file is not on disk.
	"""
	base, ext = os.path.splitext(name)
	candidate, counter = name, 0
	while os.path.exists(os.path.join(directory, candidate)) or (is_taken and is_taken(candidate)):
		counter += 1
		candidate = f"{base}-{counter}{ext}"
	return candidate


def is_within(path: str, root: str) -> bool:
	path, root = os.path.realpath(path), os.path.realpath(root)
	return path == root or path.startswith(root + os.sep)


def can_access_server_path(path: str) -> bool:
	"""Only System Managers may reach files outside this site's private files."""
	return "System Manager" in frappe.get_roles() or is_within(path, frappe.get_site_path("private", "files"))


def check_server_path_access(path: str):
	if not can_access_server_path(path):
		frappe.throw(
			_("Only a System Manager can use server paths outside this site's private files."),
			frappe.PermissionError,
		)


def check_converter_access():
	frappe.has_permission("Data Converter", "write", throw=True)


def get_folder_upload_root() -> str:
	return frappe.get_site_path("private", "files", "datacon_folders")


class DataConverter(Document):
	def validate(self):
		# A new record has not been converted yet, even when it was copied from one that was
		if self.is_new() and self.status in ("Queued", "Processing"):
			self.status = "Draft"
			self.progress_percent = 0
			self.current_page = 0

		self.set_title()

		if not self.data_format:
			self.data_format = "Employee Checkin"

		# Keep mode synchronized for backwards compatibility
		if self.data_format == "As in PDF":
			self.mode = "Full Job Card (All Columns except SL NO)"
		else:
			self.mode = "Standard Checkin (Frappe Import Format)"

		# Populate default columns child table if empty
		if not self.columns:
			self.populate_default_columns()

	def set_title(self):
		"""Company first name + file or folder name. A title the user typed is kept; one that was
		made from the old company, file or folder follows the new ones."""
		auto_title = build_title(self.company, self.pdf_file, self.server_file_path, with_source_only=True)
		before = self.get_doc_before_save()
		earlier_auto_titles = set()
		if before:
			earlier_auto_titles = {
				build_title(before.company, before.pdf_file, before.server_file_path, with_source_only=True),
				# Titles from before the company was added to them
				build_title(None, before.pdf_file, before.server_file_path, with_source_only=True),
			}
		if not self.title or self.title in earlier_auto_titles:
			self.title = auto_title or f"Data Conversion {now_datetime().strftime('%Y-%m-%d %H:%M')}"

	@frappe.whitelist()
	def populate_default_columns(self):
		"""Populates child table with default columns matching the chosen data_format."""
		self.set("columns", [])
		defs = DEFAULT_PDF_COLUMNS if (self.data_format or "Employee Checkin") == "As in PDF" else DEFAULT_CHECKIN_COLUMNS
		for col in defs:
			self.append("columns", {
				"column_key": col["column_key"],
				"column_label": col["column_label"],
				"include": col["include"],
			})

	@frappe.whitelist()
	def get_preview_data(self):
		"""Extracts and returns metadata and page 1 rows for interactive form preview."""
		input_path = self.get_resolved_input_path()
		if not input_path or not os.path.exists(input_path):
			return {"error": _("Please attach a Job Card PDF or specify a valid server file path.")}

		is_dir = os.path.isdir(input_path)
		target_pdf = None
		if is_dir:
			pdfs = self.get_target_pdf_list(input_path)
			if pdfs:
				target_pdf = pdfs[0]
		else:
			target_pdf = input_path

		if not target_pdf or not os.path.exists(target_pdf):
			return {"error": _("No valid PDF file found for preview.")}

		reload_datacon_modules()
		import datacon.parser

		parser = datacon.parser.JobCardParser(default_device_id=self.device_id or "")
		data_fmt = self.data_format or "Employee Checkin"

		try:
			doc = pymupdf.open(target_pdf)
			total_pages = len(doc)
			page = doc[0]

			if data_fmt == "As in PDF":
				meta, rows = parser.parse_page_daily_rows(page, page_number=1)
				rows = [datacon.parser.format_daily_row(r) for r in rows]
				all_cols = DEFAULT_PDF_COLUMNS
				preview_limit = 31
			else:
				meta, rows = parser.parse_page(page, page_number=1)
				rows = [{**r, "time": datacon.parser.format_datetime_system(r["time"])} for r in rows]
				all_cols = DEFAULT_CHECKIN_COLUMNS
				preview_limit = 124

			doc.close()

			# Collect included keys from child table if already configured
			included_keys = []
			if self.columns:
				for c in self.columns:
					if c.include:
						included_keys.append(c.column_key)
			else:
				included_keys = [c["column_key"] for c in all_cols]

			return {
				"success": True,
				"file_name": os.path.basename(target_pdf),
				"total_pages": total_pages,
				"data_format": data_fmt,
				"metadata": meta,
				"all_columns": all_cols,
				"included_keys": included_keys,
				"rows": rows[:preview_limit],
			}
		except Exception as e:
			frappe.log_error("Data Converter Preview Error", frappe.get_traceback())
			return {"error": str(e)}

	@frappe.whitelist()
	def download_all_files_zip(self):
		"""Whitelisted controller method to download all output files as a ZIP archive."""
		return generate_output_files_zip_response(self)

	@frappe.whitelist()
	def start_conversion(self):
		"""Queues the conversion in a background worker. Every size runs there, so a web request never times out."""
		# A job that was stopped without updating the status must not block a new run
		if self.status in ("Queued", "Processing") and is_job_enqueued(self.get_job_id()):
			frappe.throw(_("This conversion is already {0}. Wait for it to finish.").format(_(self.status)))

		# Background jobs reload the document, so unsaved column choices must be stored first
		self.save()
		self.validate_export_columns()

		input_path = self.get_resolved_input_path()
		if not input_path or not os.path.exists(input_path):
			frappe.throw(_("Please provide a valid uploaded PDF or server file/folder path."))

		total_pages = count_pdf_pages(self.get_target_pdf_list(input_path))
		estimated_rows = total_pages * ESTIMATED_ROWS_PER_PAGE.get(self.data_format, 100)
		timeout = get_conversion_timeout(estimated_rows, self.export_format)

		self.db_set(
			{
				"status": "Queued",
				"progress_percent": 0,
				"current_page": 0,
				"total_pages": total_pages,
				"log_summary": (
					f"Queued for the background worker.\n"
					f"Pages: {total_pages:,}\n"
					f"Estimated Rows: {estimated_rows:,}\n"
					f"Job Timeout: {timeout:,} seconds"
				),
			}
		)
		frappe.enqueue(
			"datacon.datacon.doctype.data_converter.data_converter.execute_conversion_task",
			queue="long",
			timeout=timeout,
			job_id=self.get_job_id(),
			deduplicate=True,
			enqueue_after_commit=True,
			data_converter_doc=self.name,
		)
		return {"total_pages": total_pages, "estimated_rows": estimated_rows, "timeout": timeout}

	def get_job_id(self) -> str:
		return f"data_converter::{self.name}"

	def get_resolved_input_path(self) -> str | None:
		if self.server_file_path and os.path.exists(self.server_file_path.strip()):
			check_server_path_access(self.server_file_path.strip())
			return self.server_file_path.strip()

		if self.pdf_file:
			# Look up File doc in Frappe
			file_doc = frappe.get_all(
				"File",
				filters={"file_url": self.pdf_file},
				fields=["file_name", "is_private"],
				limit=1,
			)
			if file_doc:
				fname = file_doc[0]["file_name"]
				is_priv = file_doc[0]["is_private"]
				site_path = frappe.get_site_path("private" if is_priv else "public", "files", fname)
				if os.path.exists(site_path):
					return site_path

			rel_path = self.pdf_file.lstrip("/")
			direct_path = frappe.get_site_path(rel_path)
			if os.path.exists(direct_path):
				return direct_path

		return None

	def get_target_pdf_list(self, input_path: str) -> list[str]:
		if os.path.isfile(input_path):
			return [input_path] if input_path.lower().endswith(".pdf") else []
		elif os.path.isdir(input_path):
			from datacon.parser import find_pdf_files

			return find_pdf_files(input_path)
		return []

	def validate_export_columns(self):
		if self.export_format == "Direct Import to Database" or not self.columns:
			return

		if not any(c.include for c in self.columns):
			frappe.throw(_("Select at least one column to export."))

	def get_output_file_records(self) -> list[str]:
		"""File records produced by earlier runs. The uploaded source PDF is not one of them."""
		filters = {"attached_to_doctype": "Data Converter", "attached_to_name": self.name}
		if self.pdf_file:
			filters["file_url"] = ["!=", self.pdf_file]
		return frappe.get_all("File", filters=filters, pluck="name")

	def remove_output_files(self, file_records: list[str]):
		"""Deletes the File records and their files on disk, unless another record uses that file.

		Frappe keeps a file on disk while another record has the same content, so an output that
		matches another document's output would stay behind and its name would stay taken.
		"""
		for file_record in file_records:
			file_url = frappe.db.get_value("File", file_record, "file_url")
			frappe.delete_doc("File", file_record, force=True, ignore_permissions=True)
			if (
				file_url
				and file_url.startswith("/private/files/")
				and not frappe.db.exists("File", {"file_url": file_url})
			):
				disk_path = frappe.get_site_path("private", "files", os.path.basename(file_url))
				if os.path.isfile(disk_path):
					os.remove(disk_path)

	def save_import_results(self, importer):
		stats = importer.stats
		self.db_set(
			{
				"punches_processed": stats["total_processed"],
				"punches_inserted": stats["inserted"],
				"punches_skipped_duplicate": stats["skipped_duplicates"],
				"punches_skipped_employee": stats["skipped_unknown_employee"],
				"punches_failed": stats["failed"],
			}
		)

	def get_import_summary(self, importer) -> str:
		stats = importer.stats
		lines = [
			f"Total Records Processed: {stats['total_processed']:,}",
			f"Inserted: {stats['inserted']:,}",
			f"Skipped Duplicates: {stats['skipped_duplicates']:,}",
			f"Skipped Employee Not Found: {stats['skipped_unknown_employee']:,} punches, "
			f"{len(importer.unknown_employees):,} Employee IDs",
			f"Errors: {stats['failed']:,}",
		]
		if importer.unknown_employees:
			listed = sorted(importer.unknown_employees)[:50]
			more = len(importer.unknown_employees) - len(listed)
			lines.append(f"Employee IDs not found: {', '.join(listed)}" + (f" and {more:,} more" if more else ""))
		if importer.error_messages:
			lines.append("Error details:")
			lines.extend(importer.error_messages)
		return "\n".join(lines)

	def get_output_stem(self, pdf_path: str) -> str:
		"""The name a PDF's converted file is given, before the prefix and any "_partN"."""
		pdf_basename = os.path.splitext(os.path.basename(pdf_path))[0]
		clean_basename = re.sub(r"^jobcard[_\-\s]*", "", pdf_basename, flags=re.IGNORECASE).strip("_")
		clean_basename = clean_basename or "converted"
		if (self.data_format or "Employee Checkin") == "As in PDF":
			return clean_basename
		return f"checkin_{clean_basename}"

	def get_download_name(self) -> tuple[str, bool]:
		"""The ZIP download's name without ".zip", and whether its files go in a main folder.

		A folder of PDFs is named after the folder (the name it was uploaded with) and its files
		go in a main folder of that name. A single PDF is named after its converted file, whose
		parts are then at the top of the ZIP.
		"""
		try:
			input_path = self.get_resolved_input_path()
		except Exception:
			input_path = None

		if input_path and os.path.isdir(input_path):
			name = re.sub(r'[\\/:*?"<>|]', "_", get_folder_display_name(input_path)).strip(" ._")
			return self.prefix_file_name(name or "output_files"), True

		if input_path or self.pdf_file:
			pdf_name = os.path.basename(input_path or self.pdf_file)
			if self.pdf_file and not self.server_file_path:
				# The uploaded name, without the suffix Frappe adds when a file name is taken
				pdf_name = frappe.db.get_value("File", {"file_url": self.pdf_file}, "file_name") or pdf_name
			return self.prefix_file_name(self.get_output_stem(pdf_name)), False

		clean_title = re.sub(r"^jobcard[_\-\s]*", "", self.title or self.name, flags=re.IGNORECASE).strip("_")
		clean_title = re.sub(r"[^a-zA-Z0-9_\-]", "_", clean_title).strip("_") or "output_files"
		return self.prefix_file_name(f"{clean_title}_files"), False

	def get_file_name_prefix(self) -> str:
		"""The File Name Prefix, made safe for a file name. Empty when none is set."""
		return re.sub(r"[^a-zA-Z0-9_\-]", "_", (self.file_name_prefix or "").strip()).strip("_")

	def prefix_file_name(self, file_name: str) -> str:
		"""Puts the File Name Prefix in front of a generated file or ZIP name."""
		prefix = self.get_file_name_prefix()
		return f"{prefix}_{file_name}" if prefix else file_name

	def attach_output_file(
		self, file_path: str, records_count: int, is_primary: bool = False, folder: str = ""
	) -> dict:
		"""Saves a generated file as a private attachment and returns its Output Files row.

		The file keeps its own name, or gets "-1", "-2" ... when that name is taken (see
		get_free_name). It is written to the private files folder here, not through Frappe's
		save_file, which would add a random suffix or reuse another file with the same content.

		The primary file is attached to the Primary Output File field, so saving the document does
		not make Frappe attach a second copy of it.

		`folder` is the subfolder of the source PDF inside the chosen folder. The ZIP download puts
		the file there, under the name it was generated with.
		"""
		files_dir = frappe.get_site_path("private", "files")
		file_name = get_free_name(
			files_dir,
			os.path.basename(file_path),
			is_taken=lambda name: frappe.db.exists("File", {"file_url": f"/private/files/{name}"}),
		)
		disk_path = os.path.join(files_dir, file_name)
		shutil.copyfile(file_path, disk_path)
		frappe.db.after_rollback.add(lambda: os.path.exists(disk_path) and os.remove(disk_path))

		fsize = os.path.getsize(file_path)
		with open(file_path, "rb") as fh:
			content_hash = get_content_hash(fh.read())
		saved_file = frappe.get_doc({
			"doctype": "File",
			"file_name": file_name,
			"file_url": f"/private/files/{file_name}",
			"file_size": fsize,
			"content_hash": content_hash,
			"is_private": 1,
			"attached_to_doctype": "Data Converter",
			"attached_to_name": self.name,
			"attached_to_field": "primary_output_file" if is_primary else None,
		})
		# The file is already on disk under its name: without this flag Frappe would point the
		# record at another file with the same content, under that file's name
		saved_file.flags.copy_from_existing_file = True
		saved_file.insert(ignore_permissions=True)

		fsize_str = f"{fsize / 1024:.1f} KB" if fsize < 1024 * 1024 else f"{fsize / (1024 * 1024):.2f} MB"
		return {
			"file_name": file_name,
			"relative_path": "/".join(p for p in (folder, os.path.basename(file_path)) if p),
			"file": saved_file.file_url,
			"records_count": records_count,
			"file_size": fsize_str,
		}

	def attach_output_files(self, generated: list[tuple], previous_outputs: list[str]) -> list[dict]:
		"""Replaces the outputs of the earlier run with the files just generated.

		The earlier outputs are removed first, so a re-run gets the same file names back instead of
		"-1" ones. This runs only after every file is generated, so a failed run keeps them.
		Each entry is (path, records) or (path, records, folder).
		"""
		self.remove_output_files(previous_outputs)
		return [
			self.attach_output_file(entry[0], entry[1], is_primary=idx == 0, folder=entry[2] if len(entry) > 2 else "")
			for idx, entry in enumerate(generated)
		]

	def run_conversion_process(self):
		start_time = time.time()
		importer = None
		output_temp_dir = None
		self.db_set("status", "Processing")
		self.db_set("progress_percent", 0)
		self.db_set("current_page", 0)
		frappe.db.commit()

		try:
			input_path = self.get_resolved_input_path()
			if not input_path or not os.path.exists(input_path):
				raise FileNotFoundError(f"Input path not found: {input_path}")

			self.validate_export_columns()
			previous_outputs = self.get_output_file_records()

			candidate_pdfs = self.get_target_pdf_list(input_path)
			if not candidate_pdfs:
				raise FileNotFoundError("No valid .pdf files found in specified path.")

			# Count pages for accurate progress, and set aside PDFs that cannot be opened
			total_pages_all = 0
			pdf_list = []
			unreadable_pdfs = []
			for p in candidate_pdfs:
				try:
					doc = pymupdf.open(p)
					page_count = len(doc)
					password_protected = doc.needs_pass
					doc.close()
					if password_protected:
						raise ValueError("password protected")
				except Exception as e:
					unreadable_pdfs.append(f"{os.path.basename(p)}: {e}")
					continue
				total_pages_all += page_count
				pdf_list.append(p)

			if not pdf_list:
				raise ValueError(f"None of the PDF files could be read. {'; '.join(unreadable_pdfs[:20])}")

			unreadable_note = ""
			if unreadable_pdfs:
				unreadable_note = f"\nSkipped Unreadable PDFs: {len(unreadable_pdfs):,}\n" + "\n".join(unreadable_pdfs[:50])

			self.db_set("files_skipped", len(unreadable_pdfs))
			self.db_set("total_pages", total_pages_all)
			reload_datacon_modules()
			from datacon.parser import JobCardParser
			from datacon.exporter import CheckinExporter
			from datacon.importer import BulkCheckinImporter

			parser = JobCardParser(default_device_id=self.device_id or "")
			fmt = self.data_format or "Employee Checkin"

			# Determine included columns
			active_columns = []
			if self.columns:
				for c in self.columns:
					if c.include:
						active_columns.append({"key": c.column_key, "label": c.column_label})

			if not active_columns:
				defaults = DEFAULT_PDF_COLUMNS if fmt == "As in PDF" else DEFAULT_CHECKIN_COLUMNS
				active_columns = [{"key": c["column_key"], "label": c["column_label"]} for c in defaults]

			exporter_mode = "job_card" if fmt == "As in PDF" else "standard"
			exporter = CheckinExporter(mode=exporter_mode, selected_columns=active_columns)

			global_page_count = 0
			total_records_count = 0
			unique_employees = set()
			created_output_files = []
			last_publish_time = 0
			last_db_save_time = 0

			def make_progress_callback(pdf_filename):
				def _cb(page_idx, file_pages, metadata):
					nonlocal global_page_count, total_records_count, last_publish_time, last_db_save_time
					global_page_count += 1
					now = time.time()
					pct = round((global_page_count / max(1, total_pages_all)) * 100, 1)

					# Publish websocket realtime event (throttled to 250ms)
					if now - last_publish_time > 0.25 or global_page_count == total_pages_all:
						last_publish_time = now
						frappe.publish_realtime(
							"data_converter_progress",
							{
								"docname": self.name,
								"current_page": global_page_count,
								"total_pages": total_pages_all,
								"percent": pct,
								"records": total_records_count,
								"current_file": pdf_filename,
								"employee": metadata.get("employee_id") or "",
								"status": "Processing",
							},
							doctype=self.doctype,
							docname=self.name,
						)

					# Periodic database update (every 3 seconds) for persistence across reloads
					if now - last_db_save_time > 3.0:
						last_db_save_time = now
						# Rows too, or a reloaded form shows 0 rows until the job ends
						self.db_set(
							{
								"current_page": global_page_count,
								"progress_percent": pct,
								"total_records": total_records_count,
								"unique_employees": len(unique_employees),
							},
							update_modified=False,
						)
						frappe.db.commit()

				return _cb

			primary_url = None

			if self.export_format == "Direct Import to Database":
				from datacon.exporter import (
					NotImportedPunchWriter,
					write_missing_employees_file,
					write_missing_master_file,
				)

				output_temp_dir = tempfile.mkdtemp(prefix="datacon_")
				clean_title = re.sub(r"[^a-zA-Z0-9_\-]", "_", self.title or self.name).strip("_") or "import"
				not_imported_writer = NotImportedPunchWriter(
					os.path.join(
						output_temp_dir,
						self.prefix_file_name(f"failed_punches_{clean_title}.xlsx"),
					),
					batch_size=self.batch_size or 1000000,
				)
				importer = BulkCheckinImporter(
					chunk_size=5000,
					user=frappe.session.user or "Administrator",
					skip_duplicates=bool(self.skip_duplicates),
					on_not_imported=not_imported_writer.add,
				)

				for pdf_idx, pdf_path in enumerate(pdf_list, 1):
					cb = make_progress_callback(os.path.basename(pdf_path))
					records_gen = parser.stream_pdf_checkins(pdf_path, progress_callback=cb)

					def sample_and_stream():
						nonlocal total_records_count
						for r in records_gen:
							unique_employees.add(r["employee"])
							total_records_count += 1
							yield r

					importer.bulk_import(sample_and_stream())

				not_imported_paths = not_imported_writer.close()
				generated = list(zip(not_imported_paths, not_imported_writer.file_row_counts))
				not_imported_note = (
					f"\nFailed Punches File: {not_imported_writer.total_rows:,} rows in Output Files"
					if not_imported_writer.total_rows
					else ""
				)

				if importer.unknown_employee_details:
					# One file per kind of data not found: employees, then each master they need
					missing_files = [("Employee", None)] + [
						(doctype, rows) for doctype, rows in importer.get_missing_masters().items() if rows
					]
					missing_counts = []
					for doctype, rows in missing_files:
						file_key = doctype.lower().replace(" ", "_")
						missing_path = os.path.join(
							output_temp_dir,
							self.prefix_file_name(
								f"missing_{file_key}s_{clean_title}.xlsx"
							),
						)
						if rows is None:
							count = write_missing_employees_file(missing_path, importer.unknown_employee_details)
						else:
							count = write_missing_master_file(missing_path, doctype, rows)
						generated.append((missing_path, count))
						missing_counts.append(f"{count:,} {doctype}s")
					not_imported_note += "\nMissing Data Files (in Output Files): " + ", ".join(missing_counts)

				created_output_files = self.attach_output_files(generated, previous_outputs)
				primary_url = created_output_files[0]["file"] if created_output_files else None

				elapsed = time.time() - start_time
				summary = (
					f"Direct Bulk Import Finished in {elapsed:.2f}s.\n"
					f"{self.get_import_summary(importer)}\n"
					f"Unique Employees: {len(unique_employees):,}"
					f"{not_imported_note}"
					f"{unreadable_note}"
				)
				self.save_import_results(importer)

				self.db_set("status", "Completed")
				self.db_set("progress_percent", 100.0)
				self.db_set("current_page", total_pages_all)
				self.db_set("total_records", importer.stats["inserted"])
				self.db_set("unique_employees", len(unique_employees))
				self.db_set("time_taken", round(elapsed, 2))
				self.db_set("log_summary", summary)
				self.db_set("primary_output_file", primary_url)
				self.set("output_files", [])
				for cof in created_output_files:
					self.append("output_files", cof)
				self.save()
				frappe.db.commit()

			else:
				# Excel or CSV export
				temp_dir = output_temp_dir = tempfile.mkdtemp(prefix="datacon_")

				# Clear existing child table
				self.set("output_files", [])
				generated = []

				for pdf_idx, pdf_path in enumerate(pdf_list, 1):
					file_stem = self.get_output_stem(pdf_path)
					# A folder per PDF, so two PDFs with the same name in different subfolders do not
					# overwrite each other here. Their attachments are told apart by "-1".
					pdf_out_dir = os.path.join(temp_dir, str(pdf_idx))
					os.makedirs(pdf_out_dir)
					out_base = os.path.join(pdf_out_dir, self.prefix_file_name(file_stem))
					cb = make_progress_callback(os.path.basename(pdf_path))

					if exporter_mode == "job_card":
						def tracked_daily_generator():
							nonlocal total_records_count
							for r in parser.stream_pdf_daily_rows(pdf_path, progress_callback=cb):
								unique_employees.add(r["employee"])
								total_records_count += 1
								yield r

						stream_to_export = tracked_daily_generator()
					else:
						def tracked_checkin_generator():
							nonlocal total_records_count
							for chk in parser.stream_pdf_checkins(pdf_path, progress_callback=cb):
								unique_employees.add(chk["employee"])
								total_records_count += 1
								yield chk

						stream_to_export = tracked_checkin_generator()

					if "Excel" in (self.export_format or "Excel"):
						file_paths, _count = exporter.export_to_excel(
							stream_to_export,
							f"{out_base}.xlsx",
							batch_size=self.batch_size or 1000000,
						)
					else:
						file_paths, _count = exporter.export_to_csv(
							stream_to_export,
							f"{out_base}.csv",
							batch_size=self.batch_size or 1000000,
						)

					# The PDF's subfolder in the chosen folder, so the ZIP keeps the same folder tree
					pdf_folder = ""
					if os.path.isdir(input_path):
						pdf_folder = os.path.relpath(os.path.dirname(pdf_path), input_path).replace(os.sep, "/")
						pdf_folder = "" if pdf_folder == "." else pdf_folder
					generated.extend((fp, rows, pdf_folder) for fp, rows in zip(file_paths, exporter.file_row_counts))

				created_output_files = self.attach_output_files(generated, previous_outputs)

				# Populate child table
				for cof in created_output_files:
					self.append("output_files", cof)

				primary_url = created_output_files[0]["file"] if created_output_files else None

				elapsed = time.time() - start_time
				rec_label = "Job Card Daily Records" if exporter_mode == "job_card" else "Checkin Records"
				included_col_names = ", ".join([c["label"] for c in active_columns])
				summary = (
					f"Conversion Finished Successfully in {elapsed:.2f} seconds.\n"
					f"Total {rec_label}: {total_records_count:,}\n"
					f"Unique Employees: {len(unique_employees):,}\n"
					f"Included Columns ({len(active_columns)}): {included_col_names}\n"
					f"Generated Files: {len(created_output_files)}"
					f"{unreadable_note}"
				)

				self.db_set("status", "Completed")
				self.db_set("progress_percent", 100.0)
				self.db_set("current_page", total_pages_all)
				self.db_set("total_records", total_records_count)
				self.db_set("unique_employees", len(unique_employees))
				self.db_set("time_taken", round(elapsed, 2))
				self.db_set("primary_output_file", primary_url)
				self.db_set("log_summary", summary)
				self.save()
				frappe.db.commit()

			# Publish completion event
			frappe.publish_realtime(
				"data_converter_completed",
				{"docname": self.name, "total_records": total_records_count, "primary_file": primary_url},
				doctype=self.doctype,
				docname=self.name,
			)

		except Exception as e:
			frappe.log_error(title="Data Converter Processing Failed", message=frappe.get_traceback())
			self.db_set("status", "Failed")
			progress = ""
			if importer:
				self.save_import_results(importer)
				progress = f"Totals before the import stopped:\n{self.get_import_summary(importer)}\n\n"
			self.db_set("log_summary", f"Error: {str(e)}\n\n{progress}{frappe.get_traceback()}")
			frappe.db.commit()
			raise e

		finally:
			if output_temp_dir:
				shutil.rmtree(output_temp_dir, ignore_errors=True)


def execute_conversion_task(data_converter_doc: str):
	"""Background worker task."""
	reload_datacon_modules()
	doc = frappe.get_doc("Data Converter", data_converter_doc)
	doc.run_conversion_process()
	frappe.db.commit()


@frappe.whitelist()
def browse_server_directory(target_path: str = ""):
	"""
	Interactive server directory navigator for folder selection.
	Returns subdirectories, parent directory, and PDF counts.
	"""
	from datacon.parser import find_pdf_files

	check_converter_access()

	if not target_path or not os.path.exists(target_path):
		target_path = frappe.get_site_path("private", "files")
		if not os.path.exists(target_path):
			target_path = frappe.get_site_path()

	if os.path.isfile(target_path):
		target_path = os.path.dirname(target_path)

	check_server_path_access(target_path)
	target_path = os.path.abspath(target_path)
	parent_path = None
	if target_path != "/" and can_access_server_path(os.path.dirname(target_path)):
		parent_path = os.path.dirname(target_path)

	subdirs = []

	try:
		pdf_count_here = len(find_pdf_files(target_path, recursive=False))
		entries = sorted(os.scandir(target_path), key=lambda e: e.name.lower())
		for e in entries:
			try:
				if e.is_dir(follow_symlinks=False) and not e.name.startswith("."):
					sub_pdfs = len(find_pdf_files(e.path, recursive=False))
					subdirs.append({
						"name": e.name,
						"path": e.path,
						"pdf_count": sub_pdfs,
					})
			except (PermissionError, OSError):
				continue
	except (PermissionError, OSError) as err:
		return {"error": str(err), "current_path": target_path}

	return {
		"current_path": target_path,
		"parent_path": parent_path,
		"pdf_count_current": pdf_count_here,
		"directories": subdirs,
	}


@frappe.whitelist(methods=["POST"])
def prepare_folder_upload(folder_name: str = ""):
	"""Creates a dedicated target directory on the server for receiving folder PDF uploads."""
	check_converter_access()
	clean_name = "".join(c for c in (folder_name or "uploaded_folder") if c.isalnum() or c in ("-", "_", " ")).strip()
	root = get_folder_upload_root()
	os.makedirs(root, exist_ok=True)
	# Taken names are skipped; makedirs fails if another upload took the name in the meantime
	while True:
		folder_path = os.path.join(root, get_free_name(root, clean_name or "uploaded_folder"))
		try:
			os.makedirs(folder_path)
			break
		except FileExistsError:
			continue
	with open(os.path.join(folder_path, UPLOAD_NAME_MARKER), "w", encoding="utf-8") as f:
		f.write(clean_name or "uploaded_folder")
	return {"folder_path": folder_path}


@frappe.whitelist(methods=["POST"])
def save_uploaded_folder_file(
	target_folder: str,
	file_name: str,
	content_base64: str,
	relative_path: str = "",
	chunk_index: int = 0,
	total_chunks: int = 1,
):
	"""
	Saves one chunk of a file from the browser folder picker. relative_path is the browser's
	webkitRelativePath: its first segment is the picked folder, the rest keeps subfolders apart.
	"""
	import base64

	check_converter_access()

	root = get_folder_upload_root()
	if not is_within(target_folder, root) or os.path.realpath(target_folder) == os.path.realpath(root):
		frappe.throw(_("Invalid upload folder."), frappe.PermissionError)

	segments = relative_path.replace("\\", "/").split("/")[1:] if relative_path else [os.path.basename(file_name)]
	segments = [s for s in segments if s not in ("", ".")]
	if not segments or ".." in segments or not segments[-1].lower().endswith(".pdf"):
		frappe.throw(_("Only PDF files inside the selected folder can be uploaded."))

	file_path = os.path.join(target_folder, *segments)
	if not is_within(file_path, target_folder):
		frappe.throw(_("Invalid upload path."), frappe.PermissionError)

	os.makedirs(os.path.dirname(file_path), exist_ok=True)

	# A .part file is never picked up for conversion, so a failed upload leaves no half-written PDF
	chunk_index, total_chunks = int(chunk_index), int(total_chunks)
	part_path = f"{file_path}.part"
	with open(part_path, "wb" if chunk_index == 0 else "ab") as f:
		f.write(base64.b64decode(content_base64))

	size = os.path.getsize(part_path)
	if chunk_index + 1 >= total_chunks:
		os.replace(part_path, file_path)

	return {"file_path": file_path, "size": size}


@frappe.whitelist()
def download_output_files_zip(name: str):
	"""
	Packages all output files of a Data Converter document into a single ZIP archive
	and streams it as a direct browser download.
	"""
	if not name:
		frappe.throw(_("Document name is required."))

	doc = frappe.get_doc("Data Converter", name)
	return generate_output_files_zip_response(doc)


def generate_output_files_zip_response(doc: "DataConverter"):
	doc.check_permission("read")

	if not doc.output_files:
		frappe.throw(_("No generated output files available to download for this conversion."))

	import io
	import re
	import zipfile

	zip_buffer = io.BytesIO()
	files_added = 0

	download_name, in_main_folder = doc.get_download_name()

	with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
		used_names = set()
		for out_file in doc.output_files:
			file_url = out_file.file
			file_name = out_file.file_name or os.path.basename(file_url or "")
			# Files from a folder of PDFs go into the same subfolders as their PDFs
			relative_path = (out_file.get("relative_path") or "").strip("/")
			if relative_path and ".." not in relative_path.split("/"):
				file_name = relative_path
			if not file_url:
				continue

			# Resolve physical path on disk
			disk_path = None
			if file_url.startswith("/private/files/"):
				fname = file_url.replace("/private/files/", "")
				p = frappe.get_site_path("private", "files", fname)
				if os.path.exists(p):
					disk_path = p
			elif file_url.startswith("/files/"):
				fname = file_url.replace("/files/", "")
				p = frappe.get_site_path("public", "files", fname)
				if os.path.exists(p):
					disk_path = p

			if not disk_path:
				direct_p = frappe.get_site_path(file_url.lstrip("/"))
				if os.path.exists(direct_p):
					disk_path = direct_p

			if disk_path and os.path.exists(disk_path):
				# Files are named with their prefix already, so a prefix starting with "jobcard" is kept
				arc_dir, arc_name = os.path.split(file_name)
				if not doc.get_file_name_prefix():
					arc_name = re.sub(r"^jobcard[_\-\s]*", "", arc_name, flags=re.IGNORECASE).strip("_") or arc_name
				arc_name = f"{arc_dir}/{arc_name}" if arc_dir else arc_name
				if in_main_folder:
					arc_name = f"{download_name}/{arc_name}"
				counter = 1
				base, ext = os.path.splitext(arc_name)
				while arc_name in used_names:
					arc_name = f"{base}-{counter}{ext}"
					counter += 1
				used_names.add(arc_name)

				zf.write(disk_path, arcname=arc_name)
				files_added += 1

	if files_added == 0:
		frappe.throw(_("None of the output files could be located on the server."))

	zip_buffer.seek(0)
	zip_filename = f"{download_name}.zip"

	frappe.response["type"] = "download"
	frappe.response["filename"] = zip_filename
	frappe.response["filecontent"] = zip_buffer.getvalue()
	frappe.response["content_type"] = "application/zip"
