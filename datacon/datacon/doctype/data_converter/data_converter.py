# Copyright (c) 2026, Invento Software Limited and contributors
# For license information, please see license.txt

import glob
import importlib
import os
import re
import sys
import time
import pymupdf
import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime
from frappe.utils.file_manager import save_file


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


class DataConverter(Document):
	def validate(self):
		if not self.title:
			if self.pdf_file:
				self.title = os.path.splitext(os.path.basename(self.pdf_file))[0]
			elif self.server_file_path:
				self.title = os.path.basename(self.server_file_path.rstrip("/\\"))
			else:
				self.title = f"Data Conversion {now_datetime().strftime('%Y-%m-%d %H:%M')}"

		if not self.data_format:
			self.data_format = "As in PDF"

		# Keep mode synchronized for backwards compatibility
		if self.data_format == "As in PDF":
			self.mode = "Full Job Card (All Columns except SL NO)"
		else:
			self.mode = "Standard Checkin (Frappe Import Format)"

		# Populate default columns child table if empty
		if not self.columns:
			self.populate_default_columns()

	@frappe.whitelist()
	def populate_default_columns(self):
		"""Populates child table with default columns matching the chosen data_format."""
		self.set("columns", [])
		defs = DEFAULT_PDF_COLUMNS if (self.data_format or "As in PDF") == "As in PDF" else DEFAULT_CHECKIN_COLUMNS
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
		data_fmt = self.data_format or "As in PDF"

		try:
			doc = pymupdf.open(target_pdf)
			total_pages = len(doc)
			page = doc[0]

			if data_fmt == "As in PDF":
				meta, rows = parser.parse_page_daily_rows(page, page_number=1)
				all_cols = DEFAULT_PDF_COLUMNS
				preview_limit = 31
			else:
				meta, rows = parser.parse_page(page, page_number=1)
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
		"""Whitelisted controller method invoked by Form primary action button."""
		input_path = self.get_resolved_input_path()
		if not input_path or not os.path.exists(input_path):
			frappe.throw(_("Please provide a valid uploaded PDF or server file/folder path."))

		is_dir = os.path.isdir(input_path)
		file_size_mb = os.path.getsize(input_path) / (1024 * 1024) if not is_dir else 100

		# Queue in background worker if file > 5MB or if directory
		if file_size_mb > 5 or is_dir:
			self.db_set("status", "Queued")
			self.db_set("progress_percent", 0)
			self.db_set("current_page", 0)
			frappe.enqueue(
				"datacon.datacon.doctype.data_converter.data_converter.execute_conversion_task",
				queue="long",
				timeout=7200,
				data_converter_doc=self.name,
			)
			frappe.msgprint(_("Job queued in background worker. Live progress will be displayed."))
		else:
			self.run_conversion_process()
			frappe.msgprint(_("Conversion completed successfully!"))

	def get_resolved_input_path(self) -> str | None:
		if self.server_file_path and os.path.exists(self.server_file_path.strip()):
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
			pdfs = sorted(glob.glob(os.path.join(input_path, "**", "*.pdf"), recursive=True))
			if not pdfs:
				pdfs = sorted(glob.glob(os.path.join(input_path, "*.pdf")))
			return pdfs
		return []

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

	def run_conversion_process(self):
		start_time = time.time()
		importer = None
		self.db_set("status", "Processing")
		self.db_set("progress_percent", 0)
		self.db_set("current_page", 0)
		frappe.db.commit()

		try:
			input_path = self.get_resolved_input_path()
			if not input_path or not os.path.exists(input_path):
				raise FileNotFoundError(f"Input path not found: {input_path}")

			pdf_list = self.get_target_pdf_list(input_path)
			if not pdf_list:
				raise FileNotFoundError("No valid .pdf files found in specified path.")

			# Pre-calculate total pages across all files for accurate progress
			total_pages_all = 0
			for p in pdf_list:
				try:
					doc = pymupdf.open(p)
					total_pages_all += len(doc)
					doc.close()
				except Exception:
					total_pages_all += 1

			self.db_set("total_pages", total_pages_all)
			reload_datacon_modules()
			from datacon.parser import JobCardParser
			from datacon.exporter import CheckinExporter
			from datacon.importer import BulkCheckinImporter

			parser = JobCardParser(default_device_id=self.device_id or "")
			fmt = self.data_format or "As in PDF"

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
			user_to_notify = self.owner or frappe.session.user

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
							user=user_to_notify,
						)

					# Periodic database update (every 3 seconds) for persistence across reloads
					if now - last_db_save_time > 3.0:
						last_db_save_time = now
						self.db_set("current_page", global_page_count, update_modified=False)
						self.db_set("progress_percent", pct, update_modified=False)
						frappe.db.commit()

				return _cb

			primary_url = None

			if self.export_format == "Direct Import to Database":
				importer = BulkCheckinImporter(
					chunk_size=5000,
					user=frappe.session.user or "Administrator",
					skip_duplicates=bool(self.skip_duplicates),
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

				elapsed = time.time() - start_time
				summary = (
					f"Direct Bulk Import Finished in {elapsed:.2f}s.\n"
					f"{self.get_import_summary(importer)}\n"
					f"Unique Employees: {len(unique_employees):,}"
				)
				self.save_import_results(importer)

				self.db_set("status", "Completed")
				self.db_set("progress_percent", 100.0)
				self.db_set("current_page", total_pages_all)
				self.db_set("total_records", importer.stats["inserted"])
				self.db_set("unique_employees", len(unique_employees))
				self.db_set("time_taken", round(elapsed, 2))
				self.db_set("log_summary", summary)
				frappe.db.commit()

			else:
				# Excel or CSV export
				temp_dir = frappe.get_site_path("public", "files")
				os.makedirs(temp_dir, exist_ok=True)

				# Clear existing child table
				self.set("output_files", [])

				for pdf_idx, pdf_path in enumerate(pdf_list, 1):
					pdf_basename = os.path.splitext(os.path.basename(pdf_path))[0]
					clean_basename = re.sub(r"^jobcard[_\-\s]*", "", pdf_basename, flags=re.IGNORECASE).strip("_")
					clean_basename = clean_basename or "converted"

					if exporter_mode == "job_card":
						file_stem = f"{clean_basename}_{frappe.generate_hash(length=5)}"
					else:
						file_stem = f"checkin_{clean_basename}_{frappe.generate_hash(length=5)}"
					out_base = os.path.join(temp_dir, file_stem)
					cb = make_progress_callback(os.path.basename(pdf_path))

					if exporter_mode == "job_card":
						def tracked_daily_generator():
							for r in parser.stream_pdf_daily_rows(pdf_path, progress_callback=cb):
								unique_employees.add(r["employee"])
								yield r

						stream_to_export = tracked_daily_generator()
					else:
						def tracked_checkin_generator():
							for chk in parser.stream_pdf_checkins(pdf_path, progress_callback=cb):
								unique_employees.add(chk["employee"])
								yield chk

						stream_to_export = tracked_checkin_generator()

					if "Excel" in (self.export_format or "Excel"):
						file_paths, count = exporter.export_to_excel(
							stream_to_export,
							f"{out_base}.xlsx",
							batch_size=self.batch_size or 1000000,
						)
					else:
						file_paths, count = exporter.export_to_csv(
							stream_to_export,
							f"{out_base}.csv",
							batch_size=self.batch_size or 1000000,
						)

					total_records_count += count

					for fp in file_paths:
						fsize = os.path.getsize(fp)
						fsize_str = (
							f"{fsize / 1024:.1f} KB"
							if fsize < 1024 * 1024
							else f"{fsize / (1024 * 1024):.2f} MB"
						)

						with open(fp, "rb") as fh:
							saved_file = save_file(
								fname=os.path.basename(fp),
								content=fh.read(),
								dt="Data Converter",
								dn=self.name,
								is_private=0,
							)

						created_output_files.append({
							"file_name": os.path.basename(fp),
							"file": saved_file.file_url,
							"records_count": count,
							"file_size": fsize_str,
						})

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
				user=user_to_notify,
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
	if not target_path or not os.path.exists(target_path):
		target_path = frappe.get_site_path("private", "files")
		if not os.path.exists(target_path):
			target_path = frappe.get_site_path()

	target_path = os.path.abspath(target_path)
	parent_path = os.path.dirname(target_path) if target_path not in ("/", "") else None

	subdirs = []
	pdf_count_here = len(glob.glob(os.path.join(target_path, "*.pdf")))

	try:
		entries = sorted(os.scandir(target_path), key=lambda e: e.name.lower())
		for e in entries:
			try:
				if e.is_dir(follow_symlinks=False) and not e.name.startswith("."):
					sub_pdfs = len(glob.glob(os.path.join(e.path, "*.pdf")))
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


@frappe.whitelist()
def prepare_folder_upload(folder_name: str = ""):
	"""Creates a dedicated target directory on the server for receiving folder PDF uploads."""
	clean_name = "".join(c for c in (folder_name or "uploaded_folder") if c.isalnum() or c in ("-", "_", " ")).strip()
	ts = int(time.time())
	folder_path = frappe.get_site_path("private", "files", "datacon_folders", f"{clean_name}_{ts}")
	os.makedirs(folder_path, exist_ok=True)
	return {"folder_path": folder_path}


@frappe.whitelist()
def save_uploaded_folder_file(target_folder: str, file_name: str, content_base64: str):
	"""Saves a single file from the browser folder picker into the target directory."""
	import base64
	if not os.path.exists(target_folder):
		os.makedirs(target_folder, exist_ok=True)
	file_path = os.path.join(target_folder, os.path.basename(file_name))
	file_bytes = base64.b64decode(content_base64)
	with open(file_path, "wb") as f:
		f.write(file_bytes)
	return {"file_path": file_path, "size": len(file_bytes)}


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

	with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
		used_names = set()
		for out_file in doc.output_files:
			file_url = out_file.file
			file_name = out_file.file_name or os.path.basename(file_url or "")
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
				arc_name = re.sub(r"^jobcard[_\-\s]*", "", file_name, flags=re.IGNORECASE).strip("_") or file_name
				counter = 1
				base, ext = os.path.splitext(arc_name)
				while arc_name in used_names:
					arc_name = f"{base}_{counter}{ext}"
					counter += 1
				used_names.add(arc_name)

				zf.write(disk_path, arcname=arc_name)
				files_added += 1

	if files_added == 0:
		frappe.throw(_("None of the output files could be located on the server."))

	zip_buffer.seek(0)
	clean_title = re.sub(r"^jobcard[_\-\s]*", "", doc.title or doc.name, flags=re.IGNORECASE).strip("_")
	clean_title = re.sub(r"[^a-zA-Z0-9_\-]", "_", clean_title).strip("_") or "output_files"
	zip_filename = f"{clean_title}_files.zip"

	frappe.response["type"] = "download"
	frappe.response["filename"] = zip_filename
	frappe.response["filecontent"] = zip_buffer.getvalue()
	frappe.response["content_type"] = "application/zip"
