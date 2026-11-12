# Copyright (c) 2026, Invento Software Limited and contributors
# For license information, please see license.txt

import base64
import csv
import os
import shutil
import tempfile
import unittest
from datetime import datetime
from unittest.mock import patch
import openpyxl
import pymupdf
import frappe
from frappe.tests import IntegrationTestCase
from datacon.exporter import (
	CheckinExporter,
	NotImportedPunchWriter,
	write_missing_employees_file,
	write_missing_master_file,
)
from datacon.importer import BulkCheckinImporter
from datacon.parser import (
	JobCardParser,
	find_pdf_files,
	format_date_system,
	format_datetime_system,
	format_time_system,
	normalize_date,
	normalize_datetime,
)
from datacon.datacon.doctype.data_converter.data_converter import (
	browse_server_directory,
	download_output_files_zip,
	get_free_name,
	prepare_folder_upload,
	save_uploaded_folder_file,
)


CONVERTER_MODULE = "datacon.datacon.doctype.data_converter.data_converter"


def create_sample_job_card_pdf(file_path: str, pages_count: int = 1):
	"""Generates a synthetic multi-page Farseeing Knit Composite Job Card PDF."""
	doc = pymupdf.open()
	for p in range(pages_count):
		emp_id = f"FKCOFF{p + 38:05d}"
		page = doc.new_page(width=595, height=842)

		# Header
		page.insert_text((50, 40), "SHANGU GROUP   Farseeing Knit Composite Ltd.", fontsize=11)
		page.insert_text((50, 55), "Faridpur, Telihati, Sreepur, Gazipur, Dhaka.", fontsize=8)
		page.insert_text((50, 75), "Job Card Details", fontsize=11)
		page.insert_text((420, 75), "Report Date: Sep, 26", fontsize=8)
		page.insert_text((420, 90), "Print Date:  15/10/26", fontsize=8)

		# Employee Box
		page.insert_text((60, 115), f"Employee ID : {emp_id}          Name : MD SIRAZUL ISLAM", fontsize=9)
		page.insert_text((60, 130), "Business Unit : ACCOUNTS                 Jobtitle : OFFICER", fontsize=9)
		page.insert_text((60, 145), "Line : Line-01                           Join Date : 01-NOV-15", fontsize=9)

		# Table Header
		y = 175
		page.insert_text((50, y), "SL NO   DATE       IN-TIME              OUT TIME             STATUS", fontsize=8)
		y += 14

		# 30 day rows matching sample layout
		for d in range(1, 31):
			date_str = f"{d:02d}/09/26"
			if d in (11, 18, 25):
				row_str = f"{d:2d}      {date_str}                                            Off Day"
			elif d == 12:
				row_str = f"{d:2d}      {date_str}                                            Holiday"
			elif d in (13, 14, 15):
				row_str = f"{d:2d}      {date_str}                                            Leave: SL (8)"
			elif d == 17:
				# IN punch only (missed out punch)
				row_str = f"{d:2d}      {date_str}   {date_str} 08:00:54                        Present"
			else:
				# Full IN and OUT punches with Lunch Out and Lunch IN
				row_str = f"{d:2d}      {date_str}   {date_str} 07:56:13  {date_str} 18:44:11   13:00   13:53   Present"
			page.insert_text((50, y), row_str, fontsize=7)
			y += 13

	doc.save(file_path)
	doc.close()


class TestDataConParser(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.temp_dir = tempfile.mkdtemp()
		self.sample_pdf = os.path.join(self.temp_dir, "sample_job_card.pdf")
		create_sample_job_card_pdf(self.sample_pdf, pages_count=2)

	def tearDown(self):
		super().tearDown()
		# Clean up temp files
		if os.path.exists(self.temp_dir):
			for root, dirs, files in os.walk(self.temp_dir, topdown=False):
				for name in files:
					os.remove(os.path.join(root, name))
				for name in dirs:
					os.rmdir(os.path.join(root, name))
			os.rmdir(self.temp_dir)

		# Clean up any test employee checkins created
		frappe.db.delete("Employee Checkin", {"device_id": "Test-JobCard-Parser"})
		frappe.db.commit()

	def test_datetime_normalization(self):
		self.assertEqual(normalize_datetime("01/09/26 07:56:13"), "2026-09-01 07:56:13")
		self.assertEqual(normalize_datetime("01/09/26 18:44:11"), "2026-09-01 18:44:11")
		self.assertEqual(normalize_datetime("15/10/2026 08:00"), "2026-10-15 08:00:00")
		self.assertEqual(normalize_date("01/09/26"), "2026-09-01")
		self.assertIsNone(normalize_datetime("invalid-date"))
		self.assertIsNone(normalize_datetime(""))

	def test_stream_pdf_checkins(self):
		parser = JobCardParser(default_device_id="Test-JobCard-Parser")
		records = list(parser.stream_pdf_checkins(self.sample_pdf))

		self.assertTrue(len(records) > 0)
		# 2 pages: each page has 22 working days with 4 punches (IN, OUT, Lunch IN, Lunch Out)
		# plus day 17 with 1 punch (missed punches) = 22 * 4 + 1 = 89 punches per page -> 178 punches total
		self.assertEqual(len(records), 178)

		# Check first employee records (4 rows for day 1: IN, OUT, Lunch IN, Lunch Out)
		p1_in = records[0]
		self.assertEqual(p1_in["employee"], "FKCOFF00038")
		self.assertEqual(p1_in["log_type"], "IN")
		self.assertEqual(p1_in["remarks"], "")
		self.assertEqual(p1_in["time"], "2026-09-01 07:56:13")
		self.assertEqual(p1_in["device_id"], "Test-JobCard-Parser")
		self.assertEqual(p1_in["employee_name"], "MD SIRAZUL ISLAM")
		self.assertEqual(p1_in["business_unit"], "ACCOUNTS")

		p1_out = records[1]
		self.assertEqual(p1_out["employee"], "FKCOFF00038")
		self.assertEqual(p1_out["log_type"], "OUT")
		self.assertEqual(p1_out["remarks"], "")
		self.assertEqual(p1_out["time"], "2026-09-01 18:44:11")

		p1_lunch_in = records[2]
		self.assertEqual(p1_lunch_in["employee"], "FKCOFF00038")
		self.assertEqual(p1_lunch_in["log_type"], "")
		self.assertEqual(p1_lunch_in["remarks"], "Lunch IN")
		self.assertEqual(p1_lunch_in["time"], "2026-09-01 13:53:00")

		p1_lunch_out = records[3]
		self.assertEqual(p1_lunch_out["employee"], "FKCOFF00038")
		self.assertEqual(p1_lunch_out["log_type"], "")
		self.assertEqual(p1_lunch_out["remarks"], "Lunch Out")
		self.assertEqual(p1_lunch_out["time"], "2026-09-01 13:00:00")

		# Check second employee records
		emp2_records = [r for r in records if r["employee"] == "FKCOFF00039"]
		self.assertEqual(len(emp2_records), 89)

	def test_daily_rows_survive_merged_text_blocks(self):
		class MergedBlocksPage:
			"""Reproduces real pages where PyMuPDF returns neighbouring columns as a single text block."""

			def get_text(self, option="text"):
				if option == "blocks":
					return [
						(58.4, 186.1, 95.0, 195.9, "09/04/26\n", 0, 0),
						(103.0, 186.1, 252.0, 209.3, "09/04/26 06:55:37\n09/04/26 19:59:21\n", 1, 0),
						(477.2, 186.1, 540.0, 209.3, "04:00\nPresent\n", 2, 0),
					]
				if option == "words":
					return [
						(25.6, 186.1, 30.0, 195.9, "9", 0, 0, 0),
						(58.4, 186.1, 95.0, 195.9, "09/04/26", 0, 0, 1),
						(103.0, 186.1, 137.0, 195.9, "09/04/26", 1, 0, 0),
						(138.3, 186.1, 172.0, 195.9, "06:55:37", 1, 0, 1),
						(184.0, 186.1, 218.0, 195.9, "09/04/26", 1, 1, 0),
						(219.3, 186.1, 252.0, 195.9, "19:59:21", 1, 1, 1),
						(477.2, 186.1, 500.0, 195.9, "04:00", 2, 0, 0),
						(506.3, 186.1, 540.0, 195.9, "Present", 2, 1, 0),
						(30.0, 600.0, 60.0, 610.0, "DAYS", 3, 0, 0),
					]
				return "Employee ID : FKC1\nName : TEST\n"

		_, rows = JobCardParser().parse_page_daily_rows(MergedBlocksPage())

		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["in_time"], "09/04/26 06:55:37")
		self.assertEqual(rows[0]["out_time"], "09/04/26 19:59:21")
		self.assertEqual(rows[0]["ot_hr"], "04:00")
		self.assertEqual(rows[0]["status"], "Present")

	def test_continuation_page_header_and_first_row(self):
		class ContinuationPage:
			"""A card's second page: colon-less labels, no column heading, first row at y=171."""

			def get_text(self, option="text"):
				if option == "words":
					box = [
						(99, ["Employee", "ID", "10084", "Name", "Monirul", "Islam"]),
						(117, ["Business", "Unit", "ADMINISTRATION", "Jobtitle", "PEON"]),
						(135, ["Line", "Join", "Date", "03-NOV-18"]),
					]
					words = [(30.0 + i * 40, y, 60.0 + i * 40, y + 10, t, 0, 0, i) for y, ts in box for i, t in enumerate(ts)]
					return words + [
						(25.6, 171.0, 30.0, 181.0, "47", 1, 0, 0),
						(58.4, 171.0, 95.0, 181.0, "24/04/19", 1, 0, 1),
						(506.3, 171.0, 540.0, 181.0, "Present", 1, 0, 2),
					]
				return "Employee ID\n47\nName\nMonirul Islam\nLine\n03-NOV-18\nJoin Date\n"

		metadata, rows = JobCardParser().parse_page_daily_rows(ContinuationPage())

		self.assertEqual(metadata["employee_id"], "10084")
		self.assertEqual(metadata["employee_name"], "Monirul Islam")
		self.assertIsNone(metadata["line"])
		self.assertEqual(metadata["join_date"], "03-NOV-18")
		self.assertEqual([r["status"] for r in rows], ["Present"])

	def test_excel_export_and_splitting(self):
		parser = JobCardParser(default_device_id="Test-JobCard-Parser")
		records = list(parser.stream_pdf_checkins(self.sample_pdf))

		exporter = CheckinExporter(mode="standard")
		xlsx_base = os.path.join(self.temp_dir, "export.xlsx")

		# Test splitting with batch_size = 100 (178 records -> 2 files)
		files, count = exporter.export_to_excel(records, xlsx_base, batch_size=100)
		self.assertEqual(count, 178)
		self.assertEqual(len(files), 2)
		self.assertTrue(os.path.exists(files[0]))
		self.assertTrue(os.path.exists(files[1]))

		# Inspect first Excel file
		wb = openpyxl.load_workbook(files[0])
		self.assertIn("Employee Checkin", wb.sheetnames)
		ws = wb["Employee Checkin"]
		headers = [cell.value for cell in ws[1]]
		self.assertEqual(headers, ["Employee", "Log Type", "Time", "Location / Device ID", "Remarks"])
		row2 = [cell.value or "" for cell in ws[2]]
		self.assertEqual(row2[:5], ["FKCOFF00038", "IN", format_datetime_system("2026-09-01 07:56:13"), "Test-JobCard-Parser", ""])
		row3 = [cell.value or "" for cell in ws[3]]
		self.assertEqual(row3[:5], ["FKCOFF00038", "OUT", format_datetime_system("2026-09-01 18:44:11"), "Test-JobCard-Parser", ""])
		row4 = [cell.value or "" for cell in ws[4]]
		self.assertEqual(row4[:5], ["FKCOFF00038", "", format_datetime_system("2026-09-01 13:53:00"), "Test-JobCard-Parser", "Lunch IN"])
		row5 = [cell.value or "" for cell in ws[5]]
		self.assertEqual(row5[:5], ["FKCOFF00038", "", format_datetime_system("2026-09-01 13:00:00"), "Test-JobCard-Parser", "Lunch Out"])
		wb.close()

	def test_csv_export(self):
		parser = JobCardParser(default_device_id="Test-JobCard-Parser")
		records = list(parser.stream_pdf_checkins(self.sample_pdf))

		exporter = CheckinExporter(mode="standard")
		csv_path = os.path.join(self.temp_dir, "export.csv")
		files, count = exporter.export_to_csv(records, csv_path)

		self.assertEqual(count, 178)
		self.assertEqual(len(files), 1)
		self.assertTrue(os.path.exists(files[0]))

		with open(files[0], "r", encoding="utf-8") as f:
			reader = list(csv.reader(f))
			self.assertEqual(reader[0], ["Employee", "Log Type", "Time", "Location / Device ID", "Remarks"])
			self.assertEqual(reader[1][:5], ["FKCOFF00038", "IN", format_datetime_system("2026-09-01 07:56:13"), "Test-JobCard-Parser", ""])
			self.assertEqual(reader[2][:5], ["FKCOFF00038", "OUT", format_datetime_system("2026-09-01 18:44:11"), "Test-JobCard-Parser", ""])
			self.assertEqual(reader[3][:5], ["FKCOFF00038", "", format_datetime_system("2026-09-01 13:53:00"), "Test-JobCard-Parser", "Lunch IN"])
			self.assertEqual(reader[4][:5], ["FKCOFF00038", "", format_datetime_system("2026-09-01 13:00:00"), "Test-JobCard-Parser", "Lunch Out"])
			self.assertEqual(len(reader), 179)  # 1 header + 178 rows

	def test_bulk_db_import_and_deduplication(self):
		parser = JobCardParser(default_device_id="Test-JobCard-Parser")
		records = list(parser.stream_pdf_checkins(self.sample_pdf))

		patcher = patch.object(
			BulkCheckinImporter,
			"get_known_employees",
			side_effect=lambda ids: {i: "MD SIRAZUL ISLAM" for i in ids},
		)
		patcher.start()
		self.addCleanup(patcher.stop)

		importer = BulkCheckinImporter(
			chunk_size=1000,
			user="Administrator",
			skip_duplicates=True,
		)

		# First run: should insert all 178 checkins
		res1 = importer.bulk_import(records)
		self.assertEqual(res1["total_processed"], 178)
		self.assertEqual(res1["inserted"], 178)
		self.assertEqual(res1["skipped_duplicates"], 0)

		# Verify records in database
		db_count = frappe.db.count("Employee Checkin", {"device_id": "Test-JobCard-Parser"})
		self.assertEqual(db_count, 178)

		# Second run (idempotency test): should skip all 178 duplicates
		res2 = importer.bulk_import(records)
		self.assertEqual(res2["total_processed"], 178)
		self.assertEqual(res2["inserted"], 0)
		self.assertEqual(res2["skipped_duplicates"], 178)

		# Total in DB should still be exactly 178
		db_count_after = frappe.db.count("Employee Checkin", {"device_id": "Test-JobCard-Parser"})
		self.assertEqual(db_count_after, 178)

	def test_bulk_db_import_skips_employees_not_in_system(self):
		parser = JobCardParser(default_device_id="Test-JobCard-Parser")
		records = list(parser.stream_pdf_checkins(self.sample_pdf))

		with patch.object(BulkCheckinImporter, "get_known_employees", return_value={}):
			res = BulkCheckinImporter(chunk_size=1000).bulk_import(records)

		self.assertEqual(res["inserted"], 0)
		self.assertEqual(res["skipped_unknown_employee"], 178)
		self.assertEqual(res["unknown_employees"], ["FKCOFF00038", "FKCOFF00039"])
		self.assertEqual(frappe.db.count("Employee Checkin", {"device_id": "Test-JobCard-Parser"}), 0)

	def test_bulk_db_import_counts_errors_and_keeps_totals(self):
		importer = BulkCheckinImporter(chunk_size=2, skip_duplicates=False)
		records = [
			{"employee": "EMP-OK", "log_type": "IN", "time": "2026-09-01 08:00:00"},
			{"employee": "EMP-OK", "log_type": "OUT", "time": "2026-09-01 18:00:00"},
			{"employee": "EMP-BAD-SHIFT", "log_type": "IN", "time": "2026-09-02 08:00:00"},
			{"employee": "EMP-UNKNOWN", "log_type": "IN", "time": "2026-09-02 08:00:00"},
			{"employee": "", "log_type": "IN", "time": "2026-09-03 08:00:00"},
		]

		def shift_values(employee, time):
			if employee == "EMP-BAD-SHIFT":
				raise ValueError("no shift")
			return (None, None, None, None, None, None, 1)

		with (
			patch.object(importer, "get_known_employees", return_value={"EMP-OK": "A", "EMP-BAD-SHIFT": "B"}),
			patch.object(importer, "get_shift_values", side_effect=shift_values),
			patch("frappe.db.bulk_insert", side_effect=Exception("insert failed")),
			patch("frappe.db.rollback"),
			patch("frappe.log_error"),
		):
			result = importer.bulk_import(records)

		self.assertEqual(result["total_processed"], 5)
		self.assertEqual(result["inserted"], 0)
		self.assertEqual(result["skipped_unknown_employee"], 1)
		self.assertEqual(result["failed"], 4)  # batch of 2 + bad shift + punch without employee
		self.assertEqual(importer.stats, {k: v for k, v in result.items() if k != "unknown_employees"})
		self.assertEqual(len(importer.error_messages), 3)

	def test_bulk_db_import_reports_every_punch_not_inserted(self):
		writer = NotImportedPunchWriter(os.path.join(self.temp_dir, "not_imported.xlsx"))
		importer = BulkCheckinImporter(chunk_size=10, on_not_imported=writer.add)
		records = [
			{"employee": "EMP-OK", "employee_name": "A", "log_type": "IN", "time": "2026-09-01 08:00:00"},
			{"employee": "EMP-OK", "employee_name": "A", "log_type": "OUT", "time": "2026-09-01 08:00:00"},
			{"employee": "EMP-UNKNOWN", "employee_name": "From PDF", "log_type": "IN", "time": "2026-09-02 08:00:00"},
			{"employee": "", "log_type": "IN", "time": "2026-09-03 08:00:00"},
		]

		with (
			patch.object(importer, "get_known_employees", return_value={"EMP-OK": "A"}),
			patch.object(importer, "get_existing_checkins", return_value=set()),
			patch.object(importer, "get_shift_values", return_value=(None, None, None, None, None, None, 1)),
			patch("frappe.db.bulk_insert"),
			patch("frappe.db.commit"),
		):
			result = importer.bulk_import(records)

		self.assertEqual(result["inserted"], 1)
		files = writer.close()
		self.assertEqual(files, [os.path.join(self.temp_dir, "not_imported.xlsx")])
		rows = list(openpyxl.load_workbook(files[0]).active.iter_rows(values_only=True))
		self.assertEqual(rows[0][0], "Employee ID")
		self.assertEqual(
			[(r[0], r[1], r[2], r[6]) for r in rows[1:]],
			[
				("EMP-UNKNOWN", "From PDF", "IN", "Employee Not Found"),
				(None, None, "IN", "Missing Employee ID or Time"),
			],
		)
		self.assertEqual(rows[1][3], format_datetime_system("2026-09-02 08:00:00"))

	def test_bulk_db_import_reports_failed_batch_rows(self):
		reported = []
		importer = BulkCheckinImporter(chunk_size=10, skip_duplicates=False, on_not_imported=lambda r, why: reported.append((r["employee"], why)))
		records = [{"employee": "EMP-OK", "log_type": "IN", "time": "2026-09-01 08:00:00"}]

		with (
			patch.object(importer, "get_known_employees", return_value={"EMP-OK": "A"}),
			patch.object(importer, "get_shift_values", return_value=(None, None, None, None, None, None, 1)),
			patch("frappe.db.bulk_insert", side_effect=Exception("insert failed")),
			patch("frappe.db.rollback"),
			patch("frappe.log_error"),
		):
			importer.bulk_import(records)

		self.assertEqual(reported, [("EMP-OK", "Error: batch insert failed: insert failed")])

	def test_not_imported_writer_splits_and_writes_nothing_when_empty(self):
		empty = NotImportedPunchWriter(os.path.join(self.temp_dir, "none.xlsx"))
		self.assertEqual(empty.close(), [])

		writer = NotImportedPunchWriter(os.path.join(self.temp_dir, "split.xlsx"), batch_size=2)
		for i in range(5):
			writer.add({"employee": f"E{i}", "time": "2026-09-01 08:00:00"}, "Employee Not Found")
		files = writer.close()
		self.assertEqual([os.path.basename(f) for f in files], ["split_part1.xlsx", "split_part2.xlsx", "split_part3.xlsx"])
		self.assertEqual(writer.file_row_counts, [2, 2, 1])

	def test_direct_import_attaches_not_imported_file(self):
		converter = frappe.get_doc({
			"doctype": "Data Converter",
			"title": "Test Direct Import Not Imported",
			"server_file_path": self.sample_pdf,
			"data_format": "Employee Checkin",
			"export_format": "Direct Import to Database",
			"device_id": "Test-JobCard-Parser",
		}).insert()

		try:
			missing_masters = {
				"Department": [{"value": "ACCOUNTS", "employees": ["FKCOFF00038", "FKCOFF00039"]}],
				"Designation": [],
			}
			# The converter reloads datacon modules, which would replace the patched class
			with (
				patch(f"{CONVERTER_MODULE}.reload_datacon_modules"),
				patch("datacon.importer.BulkCheckinImporter.get_known_employees", return_value={}),
				patch("datacon.importer.BulkCheckinImporter.get_missing_masters", return_value=missing_masters),
			):
				converter.run_conversion_process()
			converter.reload()

			self.assertEqual(converter.status, "Completed")
			self.assertEqual(converter.punches_skipped_employee, 178)
			# Failed punches, missing employees, missing departments. No designation is missing.
			self.assertEqual(len(converter.output_files), 3)
			self.assertEqual(converter.output_files[0].records_count, 178)
			self.assertTrue(converter.output_files[0].file_name.startswith("failed_punches_"))
			self.assertEqual(converter.primary_output_file, converter.output_files[0].file)
			self.assertIn("Failed Punches File: 178 rows", converter.log_summary)

			self.assertIn(
				"Missing Data Files (in Output Files): 2 Employees, 1 Departments", converter.log_summary
			)
			employee_file, department_file = converter.output_files[1], converter.output_files[2]
			self.assertTrue(employee_file.file_name.startswith("missing_employees_"))
			self.assertEqual(employee_file.records_count, 2)
			wb = openpyxl.load_workbook(frappe.get_site_path(employee_file.file.lstrip("/")))
			employees = list(wb.active.iter_rows(values_only=True))
			self.assertEqual(
				[r[:5] + r[6:7] for r in employees[1:]],
				[
					("FKCOFF00038", "MD SIRAZUL ISLAM", "ACCOUNTS", "OFFICER", "Line-01", 89),
					("FKCOFF00039", "MD SIRAZUL ISLAM", "ACCOUNTS", "OFFICER", "Line-01", 89),
				],
			)

			self.assertTrue(department_file.file_name.startswith("missing_departments_"))
			wb = openpyxl.load_workbook(frappe.get_site_path(department_file.file.lstrip("/")))
			self.assertEqual(
				list(wb.active.iter_rows(values_only=True)),
				[("Department", "Employees Using It"), ("ACCOUNTS", 2)],
			)
		finally:
			converter.delete()
			frappe.db.commit()

	def test_missing_masters_lists_only_values_not_on_site(self):
		importer = BulkCheckinImporter()
		for emp, dept, desig in [
			("EMP-A", "All Departments", "DATACON-TEST-DESIG-X"),
			("EMP-B", "DATACON-TEST-DEPT-X", "DATACON-TEST-DESIG-X"),
			("EMP-C", "DATACON-TEST-DEPT-X", ""),
		]:
			importer.note_unknown_employee(
				{"employee": emp, "time": "2026-09-01 08:00:00", "business_unit": dept, "jobtitle": desig}
			)
		importer.note_unknown_employee({"employee": "EMP-A", "time": "2026-09-02 08:00:00"})

		self.assertEqual(importer.unknown_employee_details["EMP-A"]["punches"], 2)
		self.assertEqual(importer.unknown_employee_details["EMP-A"]["last_punch"], "2026-09-02 08:00:00")

		missing = importer.get_missing_masters()
		self.assertEqual(missing["Department"], [{"value": "DATACON-TEST-DEPT-X", "employees": ["EMP-B", "EMP-C"]}])
		self.assertEqual(missing["Designation"], [{"value": "DATACON-TEST-DESIG-X", "employees": ["EMP-A", "EMP-B"]}])

		path = os.path.join(self.temp_dir, "missing_departments.xlsx")
		self.assertEqual(write_missing_master_file(path, "Department", missing["Department"]), 1)
		self.assertEqual(
			list(openpyxl.load_workbook(path).active.iter_rows(values_only=True)),
			[("Department", "Employees Using It"), ("DATACON-TEST-DEPT-X", 2)],
		)

	def test_bulk_db_import_fills_shift_details(self):
		record = {
			"employee": "FKCOFF00038",
			"log_type": "IN",
			"time": "2026-09-01 07:56:13",
			"device_id": "Test-JobCard-Parser",
		}
		timing = frappe._dict(
			shift_type=frappe._dict(name="Test Day Shift"),
			start_datetime=datetime(2026, 9, 1, 8, 0),
			end_datetime=datetime(2026, 9, 1, 17, 0),
			actual_start=datetime(2026, 9, 1, 7, 0),
			actual_end=datetime(2026, 9, 1, 23, 0),
			overtime_type=None,
		)

		with (
			patch.object(BulkCheckinImporter, "get_known_employees", return_value={"FKCOFF00038": "From Employee"}),
			patch(
				"hrms.hr.doctype.shift_assignment.shift_assignment.get_actual_start_end_datetime_of_shift",
				return_value=timing,
			),
		):
			res = BulkCheckinImporter(chunk_size=1000).bulk_import([record])

		self.assertEqual(res["inserted"], 1)
		row = frappe.db.get_value(
			"Employee Checkin",
			{"device_id": "Test-JobCard-Parser"},
			["employee_name", "shift", "shift_start", "shift_actual_end", "offshift"],
			as_dict=True,
		)
		self.assertEqual(row.employee_name, "From Employee")
		self.assertEqual(row.shift, "Test Day Shift")
		self.assertEqual(row.shift_start, timing.start_datetime)
		self.assertEqual(row.shift_actual_end, timing.actual_end)
		self.assertEqual(row.offshift, 0)

	def test_job_card_all_columns_export_omits_sl_no(self):
		parser = JobCardParser(default_device_id="Test-JobCard-Parser")
		daily_rows = list(parser.stream_pdf_daily_rows(self.sample_pdf))

		# 2 pages * 30 days = 60 daily rows
		self.assertEqual(len(daily_rows), 60)

		exporter = CheckinExporter(mode="job_card")
		xlsx_base = os.path.join(self.temp_dir, "export_full_job_card.xlsx")
		files, count = exporter.export_to_excel(daily_rows, xlsx_base)

		self.assertEqual(count, 60)
		self.assertEqual(len(files), 1)

		wb = openpyxl.load_workbook(files[0])
		self.assertIn("Job Card Details", wb.sheetnames)
		ws = wb["Job Card Details"]
		headers = [cell.value for cell in ws[1]]

		# Assert all 15 columns are present
		expected_headers = [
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
		self.assertEqual(headers, expected_headers)

		# Explicitly assert SL NO is not present
		self.assertNotIn("SL NO", headers)
		self.assertNotIn("SL", headers)
		self.assertNotIn("Sl No", headers)

		# Verify sample data row
		row2 = [cell.value for cell in ws[2]]
		self.assertEqual(row2[0], "FKCOFF00038")
		self.assertEqual(row2[1], "MD SIRAZUL ISLAM")
		self.assertEqual(row2[2], "ACCOUNTS")
		self.assertEqual(row2[3], "OFFICER")
		self.assertEqual(row2[6], format_date_system("01/09/26"))
		self.assertEqual(row2[14], "Present")
		wb.close()

	def test_exporter_custom_selected_columns(self):
		parser = JobCardParser(default_device_id="Test-JobCard-Parser")
		daily_rows = list(parser.stream_pdf_daily_rows(self.sample_pdf))

		# Custom selection of only 4 columns
		selected = [
			{"key": "employee_id", "label": "ID"},
			{"key": "employee_name", "label": "Name"},
			{"key": "date", "label": "Punch Date"},
			{"key": "status", "label": "Attendance Status"},
		]
		exporter = CheckinExporter(mode="job_card", selected_columns=selected)
		xlsx_base = os.path.join(self.temp_dir, "export_selected.xlsx")
		files, count = exporter.export_to_excel(daily_rows, xlsx_base)

		self.assertEqual(count, 60)
		wb = openpyxl.load_workbook(files[0])
		ws = wb["Job Card Details"]
		headers = [cell.value for cell in ws[1]]
		self.assertEqual(headers, ["ID", "Name", "Punch Date", "Attendance Status"])
		self.assertEqual(len(headers), 4)

		row2 = [cell.value for cell in ws[2]]
		self.assertEqual(row2, ["FKCOFF00038", "MD SIRAZUL ISLAM", format_date_system("01/09/26"), "Present"])
		wb.close()

	def test_data_converter_doctype(self):
		converter = frappe.get_doc({
			"doctype": "Data Converter",
			"title": "Test Farseeing Job Card",
			"server_file_path": self.sample_pdf,
			"data_format": "As in PDF",
			"export_format": "Excel (.xlsx)",
			"device_id": "Test-JobCard-Parser",
			"batch_size": 500000,
		}).insert()

		try:
			# Test preview API before conversion
			preview = converter.get_preview_data()
			self.assertTrue(preview.get("success"))
			self.assertEqual(preview.get("total_pages"), 2)
			self.assertEqual(preview.get("metadata", {}).get("employee_id"), "FKCOFF00038")
			self.assertTrue(len(preview.get("rows", [])) > 0)
			self.assertTrue(len(preview.get("all_columns", [])) >= 15)

			converter.run_conversion_process()
			converter.reload()

			self.assertEqual(converter.status, "Completed")
			# In full job card mode, 2 pages * 30 days = 60 daily rows
			self.assertEqual(converter.total_records, 60)
			self.assertEqual(converter.unique_employees, 2)
			self.assertTrue(bool(converter.primary_output_file))
			self.assertEqual(len(converter.output_files), 1)
			self.assertIn(".xlsx", converter.output_files[0].file)
		finally:
			converter.delete()
			frappe.db.commit()

	def test_data_converter_employee_checkin_mode(self):
		converter = frappe.get_doc({
			"doctype": "Data Converter",
			"title": "Test Checkin Conversion",
			"server_file_path": self.sample_pdf,
			"data_format": "Employee Checkin",
			"export_format": "Excel (.xlsx)",
			"device_id": "Test-JobCard-Parser",
			"batch_size": 500000,
		}).insert()

		try:
			preview = converter.get_preview_data()
			self.assertTrue(preview.get("success"))
			self.assertEqual(preview.get("total_pages"), 2)
			# 89 checkin rows on Page 1 (22 days * 4 punches + 1 day with 1 punch)
			self.assertEqual(len(preview.get("rows", [])), 89)
			# Assert 4 rows for day 1
			row_in = preview["rows"][0]
			row_out = preview["rows"][1]
			row_lunch_in = preview["rows"][2]
			row_lunch_out = preview["rows"][3]
			self.assertEqual(row_in["log_type"], "IN")
			self.assertEqual(row_in["remarks"], "")
			self.assertEqual(row_out["log_type"], "OUT")
			self.assertEqual(row_out["remarks"], "")
			self.assertEqual(row_lunch_in["log_type"], "")
			self.assertEqual(row_lunch_in["remarks"], "Lunch IN")
			self.assertEqual(row_lunch_out["log_type"], "")
			self.assertEqual(row_lunch_out["remarks"], "Lunch Out")

			converter.run_conversion_process()
			converter.reload()

			self.assertEqual(converter.status, "Completed")
			# 2 pages * 89 punches = 178 checkin records
			self.assertEqual(converter.total_records, 178)
			self.assertEqual(converter.unique_employees, 2)
			self.assertTrue(bool(converter.primary_output_file))
		finally:
			converter.delete()
			frappe.db.commit()

	def test_system_date_and_time_formatting(self):
		# Verify format_date_system and format_datetime_system match Frappe system settings
		self.assertEqual(format_date_system("01/09/26"), frappe.utils.format_date("2026-09-01"))
		self.assertEqual(format_date_system("2026-09-01"), frappe.utils.format_date("2026-09-01"))
		self.assertEqual(format_date_system("01-NOV-15"), frappe.utils.format_date("2015-11-01"))
		self.assertEqual(
			format_datetime_system("01/09/26 07:56:13"),
			frappe.utils.format_datetime("2026-09-01 07:56:13")
		)
		self.assertEqual(
			format_datetime_system("2026-09-01 07:56:13"),
			frappe.utils.format_datetime("2026-09-01 07:56:13")
		)

	def test_folder_browsing_and_upload(self):
		# Test server folder browsing API
		res = browse_server_directory(self.temp_dir)
		self.assertEqual(res["current_path"], os.path.abspath(self.temp_dir))
		self.assertGreaterEqual(res["pdf_count_current"], 1)

		# Test folder upload preparation and save
		prep = prepare_folder_upload("test_batch_folder")
		self.addCleanup(shutil.rmtree, prep["folder_path"], True)
		self.assertTrue(os.path.exists(prep["folder_path"]))

		saved = save_uploaded_folder_file(
			target_folder=prep["folder_path"],
			file_name="uploaded_sample.pdf",
			content_base64="JVBERi0xLjQKJcTl8uXrCg==",  # minimal PDF header base64
		)
		self.assertTrue(os.path.exists(saved["file_path"]))
		self.assertGreater(saved["size"], 0)

	def test_folder_upload_keeps_subfolders_and_joins_chunks(self):
		folder = prepare_folder_upload("test_batch_folder")["folder_path"]
		self.addCleanup(shutil.rmtree, folder, True)

		for year, content in (("2025", b"a"), ("2026", b"b")):
			save_uploaded_folder_file(
				folder,
				"May.pdf",
				base64.b64encode(content).decode(),
				relative_path=f"Picked/{year}/May.pdf",
			)

		save_uploaded_folder_file(
			folder, "x.pdf", base64.b64encode(b"12").decode(), relative_path="Picked/x.pdf", total_chunks=2
		)
		self.assertFalse(os.path.exists(os.path.join(folder, "x.pdf")))
		save_uploaded_folder_file(
			folder,
			"x.pdf",
			base64.b64encode(b"34").decode(),
			relative_path="Picked/x.pdf",
			chunk_index=1,
			total_chunks=2,
		)

		with open(os.path.join(folder, "2025", "May.pdf"), "rb") as f:
			self.assertEqual(f.read(), b"a")
		with open(os.path.join(folder, "2026", "May.pdf"), "rb") as f:
			self.assertEqual(f.read(), b"b")
		with open(os.path.join(folder, "x.pdf"), "rb") as f:
			self.assertEqual(f.read(), b"1234")

	def test_folder_upload_stays_inside_upload_folder(self):
		folder = prepare_folder_upload("test_batch_folder")["folder_path"]
		self.addCleanup(shutil.rmtree, folder, True)

		with self.assertRaises(frappe.PermissionError):
			save_uploaded_folder_file(self.temp_dir, "a.pdf", "eA==")

		for relative_path in ("Picked/../../evil.pdf", "Picked/notes.txt"):
			with self.assertRaises(frappe.ValidationError):
				save_uploaded_folder_file(folder, "a.pdf", "eA==", relative_path=relative_path)

	def test_uppercase_pdf_extension_is_found(self):
		shutil.copy(self.sample_pdf, os.path.join(self.temp_dir, "UPPER.PDF"))
		self.assertEqual(len(find_pdf_files(self.temp_dir)), 2)

	def test_checkin_times_do_not_depend_on_system_date_format(self):
		for date_format in ("mm-dd-yyyy", "dd.mm.yyyy", "yyyy-mm-dd"):
			with patch.object(frappe.local, "user_date_format", date_format, create=True):
				records = list(JobCardParser().stream_pdf_checkins(self.sample_pdf))
			self.assertEqual(records[0]["time"], "2026-09-01 07:56:13", date_format)

	def run_converter(self, **values):
		converter = frappe.get_doc({"doctype": "Data Converter", "server_file_path": self.sample_pdf, **values}).insert()
		self.addCleanup(converter.delete)
		converter.run_conversion_process()
		converter.reload()
		return converter

	def test_outputs_are_private_and_replaced_on_rerun(self):
		converter = self.run_converter(data_format="As in PDF", export_format="CSV (.csv)")
		self.assertTrue(converter.output_files[0].file.startswith("/private/files/"))

		converter.run_conversion_process()
		converter.reload()
		self.assertEqual(frappe.db.count("File", {"attached_to_name": converter.name}), 1)
		self.assertTrue(os.path.exists(frappe.get_site_path(converter.output_files[0].file.lstrip("/"))))

		converter.export_format = "Direct Import to Database"
		converter.save()
		# The sample employees are not on the site, so the CSV is replaced by the failed punches
		# and missing employees files
		with (
			patch(f"{CONVERTER_MODULE}.reload_datacon_modules"),
			patch("datacon.importer.BulkCheckinImporter.get_known_employees", return_value={}),
			patch("datacon.importer.BulkCheckinImporter.get_missing_masters", return_value={}),
		):
			converter.run_conversion_process()
		converter.reload()
		self.assertEqual(
			[f.file_name.split("_")[1] for f in converter.output_files], ["punches", "employees"]
		)
		self.assertEqual(converter.primary_output_file, converter.output_files[0].file)
		self.assertEqual(frappe.db.count("File", {"attached_to_name": converter.name}), 2)

	def test_file_name_prefix_is_added_to_every_output_and_the_zip(self):
		converter = self.run_converter(
			title="Prefix Test",
			data_format="As in PDF",
			export_format="CSV (.csv)",
			batch_size=25,
			file_name_prefix=" FKC Nov/26 ",
		)
		self.assertEqual(len(converter.output_files), 3)
		for f in converter.output_files:
			self.assertTrue(f.file_name.startswith("FKC_Nov_26_"), f.file_name)
			self.assertIn("FKC_Nov_26_", f.file)

		download_output_files_zip(converter.name)
		# A single PDF: the ZIP is named after its converted file, whose parts are at the top
		self.assertEqual(frappe.response["filename"], "FKC_Nov_26_sample_job_card.zip")
		import io
		import zipfile

		names = zipfile.ZipFile(io.BytesIO(frappe.response["filecontent"])).namelist()
		self.assertTrue(all(n.startswith("FKC_Nov_26_") for n in names), names)

		converter.export_format = "Direct Import to Database"
		converter.batch_size = 1000000
		converter.save()
		with (
			patch(f"{CONVERTER_MODULE}.reload_datacon_modules"),
			patch("datacon.importer.BulkCheckinImporter.get_known_employees", return_value={}),
			patch("datacon.importer.BulkCheckinImporter.get_missing_masters", return_value={}),
		):
			converter.run_conversion_process()
		converter.reload()
		self.assertEqual(
			[f.file_name.split("_")[3:5] for f in converter.output_files],
			[["failed", "punches"], ["missing", "employees"]],
		)

	def test_no_file_name_prefix_keeps_names_unchanged(self):
		converter = self.run_converter(title="No Prefix", data_format="As in PDF", export_format="CSV (.csv)")
		# The plain name, or "-1"... when files of earlier test runs are still on disk
		self.assertRegex(converter.output_files[0].file_name, r"^sample_job_card(-\d+)?\.csv$")
		download_output_files_zip(converter.name)
		self.assertEqual(frappe.response["filename"], "sample_job_card.zip")

	def test_data_format_defaults_to_employee_checkin(self):
		converter = frappe.get_doc({"doctype": "Data Converter", "server_file_path": self.sample_pdf}).insert()
		self.addCleanup(converter.delete)
		self.assertEqual(converter.data_format, "Employee Checkin")
		self.assertEqual(converter.columns[0].column_key, "employee")

	def test_every_generated_excel_sizes_columns_to_their_data(self):
		def widths(path):
			ws = openpyxl.load_workbook(path).active
			header = [c.value for c in ws[1]]
			return {h: ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width for i, h in enumerate(header, 1)}

		long_name = "MD ABDUL KARIM CHOWDHURY BHUIYAN"
		records = [
			{"employee": "FKCCU10289", "employee_name": long_name, "log_type": "IN", "time": "2026-09-01 08:00:00"}
		]

		exporter = CheckinExporter(mode="extended")
		files, _ = exporter.export_to_excel(iter(records * 3), os.path.join(self.temp_dir, "split.xlsx"), batch_size=2)
		self.assertEqual(len(files), 2)
		for f in files:  # every part, including the last
			w = widths(f)
			self.assertEqual(w["Employee Name"], len(long_name) + 2)
			self.assertEqual(w["Log Type"], len("Log Type") + 2)  # header longer than "IN"

		writer = NotImportedPunchWriter(os.path.join(self.temp_dir, "failed.xlsx"))
		writer.add(records[0], "Employee Not Found")
		self.assertEqual(widths(writer.close()[0])["Employee Name (PDF)"], len(long_name) + 2)

		path = os.path.join(self.temp_dir, "employees.xlsx")
		write_missing_employees_file(path, {"E": {
			"employee": "E", "employee_name": long_name, "department": "", "designation": "", "line": "",
			"join_date": "", "punches": 1, "first_punch": "2026-09-01 08:00:00", "last_punch": "2026-09-01 08:00:00",
		}})
		self.assertEqual(widths(path)["Employee Name (PDF)"], len(long_name) + 2)

		path = os.path.join(self.temp_dir, "departments.xlsx")
		write_missing_master_file(path, "Department", [{"value": "X" * 200, "employees": ["E"]}])
		self.assertEqual(widths(path)["Department"], 60)  # capped

	def test_free_name_keeps_the_name_or_counts_up(self):
		self.assertEqual(get_free_name(self.temp_dir, "report.xlsx"), "report.xlsx")
		open(os.path.join(self.temp_dir, "report.xlsx"), "w").close()
		self.assertEqual(get_free_name(self.temp_dir, "report.xlsx"), "report-1.xlsx")
		open(os.path.join(self.temp_dir, "report-1.xlsx"), "w").close()
		self.assertEqual(get_free_name(self.temp_dir, "report.xlsx"), "report-2.xlsx")
		self.assertEqual(get_free_name(self.temp_dir, "report.xlsx", is_taken=lambda n: n == "report-2.xlsx"), "report-3.xlsx")
		os.makedirs(os.path.join(self.temp_dir, "May"))
		self.assertEqual(get_free_name(self.temp_dir, "May"), "May-1")

	def test_output_names_have_no_random_suffix_and_rerun_keeps_them(self):
		files_dir = frappe.get_site_path("private", "files")
		expected = get_free_name(files_dir, "checkin_sample_job_card.csv")
		first = self.run_converter(title="Naming A", data_format="Employee Checkin", export_format="CSV (.csv)")
		self.assertEqual(first.output_files[0].file_name, expected)
		self.assertEqual(first.output_files[0].file, f"/private/files/{expected}")

		# Same name from another document, with the same content: this one counts up
		expected = get_free_name(files_dir, "checkin_sample_job_card.csv")
		second = self.run_converter(title="Naming B", data_format="Employee Checkin", export_format="CSV (.csv)")
		self.assertEqual(second.output_files[0].file_name, expected)
		self.assertEqual(second.output_files[0].file, f"/private/files/{expected}")
		self.assertRegex(expected, r"^checkin_sample_job_card-\d+\.csv$")

		# A re-run replaces its own file, so it keeps its name
		second.run_conversion_process()
		second.reload()
		self.assertEqual(second.output_files[0].file_name, expected)
		self.assertEqual(frappe.db.count("File", {"attached_to_name": second.name}), 1)

	def test_folder_upload_name_counts_up_instead_of_timestamp(self):
		first = prepare_folder_upload("Naming Batch")["folder_path"]
		self.addCleanup(shutil.rmtree, first, True)
		second = prepare_folder_upload("Naming Batch")["folder_path"]
		self.addCleanup(shutil.rmtree, second, True)
		self.assertEqual(os.path.basename(first), "Naming Batch")
		self.assertEqual(os.path.basename(second), "Naming Batch-1")

	def test_zip_keeps_the_subfolders_of_the_chosen_folder(self):
		folder = os.path.join(self.temp_dir, "Picked")
		for sub in ("Unit A", "Unit A/Line 2", "Unit B"):
			os.makedirs(os.path.join(folder, sub), exist_ok=True)
		shutil.copy(self.sample_pdf, os.path.join(folder, "Unit A", "May.pdf"))
		shutil.copy(self.sample_pdf, os.path.join(folder, "Unit A", "Line 2", "May.pdf"))
		shutil.copy(self.sample_pdf, os.path.join(folder, "Unit B", "May.pdf"))
		shutil.copy(self.sample_pdf, os.path.join(folder, "Top.pdf"))

		converter = self.run_converter(
			title="Zip Folders", server_file_path=folder, data_format="Employee Checkin", export_format="CSV (.csv)"
		)
		self.assertEqual(
			[f.relative_path for f in converter.output_files],
			[
				"checkin_Top.csv",
				"Unit A/Line 2/checkin_May.csv",
				"Unit A/checkin_May.csv",
				"Unit B/checkin_May.csv",
			],
		)
		# Same PDF name in three folders: each gets its own attachment; the ZIP keeps them apart by folder
		self.assertEqual(len({f.file for f in converter.output_files}), 4)

		download_output_files_zip(converter.name)
		import io
		import zipfile

		names = zipfile.ZipFile(io.BytesIO(frappe.response["filecontent"])).namelist()
		# A folder: the ZIP and its main folder are named after the chosen folder
		self.assertEqual(frappe.response["filename"], "Picked.zip")
		self.assertEqual(names, [f"Picked/{f.relative_path}" for f in converter.output_files])

	def test_uploaded_folder_keeps_its_name_in_title_and_zip(self):
		first = prepare_folder_upload("Attendance Record")["folder_path"]
		self.addCleanup(shutil.rmtree, first, True)
		second = prepare_folder_upload("Attendance Record")["folder_path"]
		self.addCleanup(shutil.rmtree, second, True)
		self.assertEqual(os.path.basename(second), "Attendance Record-1")
		os.makedirs(os.path.join(second, "2021"))
		shutil.copy(self.sample_pdf, os.path.join(second, "2021", "MAY-21.pdf"))

		converter = self.run_converter(
			server_file_path=second,
			data_format="Employee Checkin",
			export_format="CSV (.csv)",
			file_name_prefix="Corporate",
		)
		# The uploaded name, not "Attendance Record-1", after the company's first name
		from datacon.datacon.doctype.data_converter.data_converter import get_company_first_name

		expected_title = " ".join(filter(None, [get_company_first_name(converter.company), "Attendance Record"]))
		self.assertEqual(converter.title, expected_title)
		download_output_files_zip(converter.name)
		self.assertEqual(frappe.response["filename"], "Corporate_Attendance Record.zip")
		import io
		import zipfile

		names = zipfile.ZipFile(io.BytesIO(frappe.response["filecontent"])).namelist()
		self.assertEqual(names, ["Corporate_Attendance Record/2021/Corporate_checkin_MAY-21.csv"])

	def test_records_count_is_per_split_file(self):
		converter = self.run_converter(data_format="As in PDF", export_format="CSV (.csv)", batch_size=25)
		self.assertEqual([f.records_count for f in converter.output_files], [25, 25, 10])

	def test_corrupt_pdf_is_skipped_and_reported(self):
		with open(os.path.join(self.temp_dir, "bad.pdf"), "wb") as f:
			f.write(b"not a pdf")

		converter = self.run_converter(
			server_file_path=self.temp_dir, data_format="As in PDF", export_format="CSV (.csv)"
		)
		self.assertEqual(converter.status, "Completed")
		self.assertEqual(converter.files_skipped, 1)
		self.assertIn("bad.pdf", converter.log_summary)

	def test_no_export_columns_is_rejected(self):
		converter = frappe.get_doc({
			"doctype": "Data Converter",
			"server_file_path": self.sample_pdf,
			"data_format": "As in PDF",
			"export_format": "CSV (.csv)",
		}).insert()
		self.addCleanup(converter.delete)
		for column in converter.columns:
			column.include = 0

		with self.assertRaises(frappe.ValidationError):
			converter.validate_export_columns()

	def test_download_all_files_zip(self):
		converter = frappe.get_doc({
			"doctype": "Data Converter",
			"title": "Test Zip Download Flow",
			"server_file_path": self.sample_pdf,
			"data_format": "As in PDF",
			"export_format": "Excel (.xlsx)",
			"device_id": "Test-JobCard-Parser",
			"batch_size": 500000,
		}).insert()

		try:
			converter.run_conversion_process()
			converter.reload()

			self.assertEqual(converter.status, "Completed")
			self.assertGreater(len(converter.output_files), 0)

			download_output_files_zip(converter.name)

			self.assertEqual(frappe.response.get("type"), "download")
			self.assertTrue(frappe.response.get("filename").endswith(".zip"))
			self.assertEqual(frappe.response.get("filename"), "sample_job_card.zip")
			self.assertGreater(len(frappe.response.get("filecontent", b"")), 0)

			import io
			import zipfile
			zf = zipfile.ZipFile(io.BytesIO(frappe.response["filecontent"]))
			names = zf.namelist()
			self.assertGreater(len(names), 0)
			self.assertTrue(names[0].endswith(".xlsx"))
		finally:
			converter.delete()
			frappe.db.commit()


