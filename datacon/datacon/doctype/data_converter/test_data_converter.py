# Copyright (c) 2026, Invento Software Limited and Contributors
# See license.txt

import os
import tempfile
from unittest.mock import patch

import frappe
import pymupdf
from frappe.tests import IntegrationTestCase

from datacon.datacon.doctype.data_converter import data_converter as dc

# On IntegrationTestCase, the doctype test records and all
# link-field test record dependencies are recursively loaded
# Use these module variables to add/remove to/from that list
EXTRA_TEST_RECORD_DEPENDENCIES = []  # eg. ["User"]
IGNORE_TEST_RECORD_DEPENDENCIES = []  # eg. ["User"]

MODULE = "datacon.datacon.doctype.data_converter.data_converter"


def make_pdf(pages: int) -> str:
	path = os.path.join(tempfile.mkdtemp(prefix="datacon_test_"), "job_card.pdf")
	pdf = pymupdf.open()
	for _ in range(pages):
		pdf.new_page()
	pdf.save(path)
	pdf.close()
	return path


class IntegrationTestDataConverter(IntegrationTestCase):
	def test_copy_does_not_carry_job_state(self):
		"""Duplicating a running record must give a Draft, or the new form polls a record that does not exist."""
		source = frappe.new_doc("Data Converter")
		source.update(
			{"status": "Queued", "progress_percent": 40, "current_page": 7, "total_records": 9, "log_summary": "x"}
		)
		# The form's Duplicate leaves out No Copy fields, so copy the same way
		copy = frappe.copy_doc(source, ignore_no_copy=False)
		self.assertNotIn(copy.status, ("Queued", "Processing"))
		self.assertFalse(copy.progress_percent)
		self.assertFalse(copy.current_page)
		self.assertFalse(copy.total_records)
		self.assertFalse(copy.log_summary)

	def test_new_record_cannot_be_saved_as_running(self):
		doc = frappe.new_doc("Data Converter")
		doc.update({"status": "Processing", "progress_percent": 50, "current_page": 3})
		doc.validate()
		self.assertEqual((doc.status, doc.progress_percent, doc.current_page), ("Draft", 0, 0))

	def test_timeout_follows_row_count(self):
		with patch(f"{MODULE}.get_seconds_per_row", return_value=0.01):
			# 62,000 rows x 0.01 s x 3 + 300 = 2,160 s
			self.assertEqual(dc.get_conversion_timeout(62_000, "Direct Import to Database"), 2160)
			# Small files still get the floor of 10 minutes
			self.assertEqual(dc.get_conversion_timeout(62, "Excel (.xlsx)"), dc.MIN_TIMEOUT_SECONDS)
			# Huge folders are capped at 24 hours
			self.assertEqual(dc.get_conversion_timeout(10**9, "Excel (.xlsx)"), dc.MAX_TIMEOUT_SECONDS)

	def test_seconds_per_row_uses_slowest_measured_run(self):
		with patch(f"{MODULE}.frappe.get_all", return_value=[frappe._dict(time_taken=50, total_records=1000)]):
			self.assertEqual(dc.get_seconds_per_row("Excel (.xlsx)"), 0.05)
		with patch(f"{MODULE}.frappe.get_all", return_value=[]):
			self.assertEqual(dc.get_seconds_per_row("Direct Import to Database"), dc.DEFAULT_SECONDS_PER_ROW["import"])

	def test_count_pdf_pages_skips_unreadable_files(self):
		good = make_pdf(4)
		bad = os.path.join(os.path.dirname(good), "broken.pdf")
		with open(bad, "w") as f:
			f.write("not a pdf")
		self.assertEqual(dc.count_pdf_pages([good, bad]), 4)

	def test_small_file_is_queued_with_sized_timeout(self):
		"""A one-page PDF used to run inside the web request. It must go to the long queue like any other."""
		doc = frappe.get_doc(
			{"doctype": "Data Converter", "server_file_path": make_pdf(3), "data_format": "Employee Checkin"}
		).insert()

		with (
			patch(f"{MODULE}.frappe.enqueue") as enqueue,
			patch(f"{MODULE}.get_seconds_per_row", return_value=0.01),
			patch(f"{MODULE}.check_server_path_access"),
			patch.object(dc.DataConverter, "run_conversion_process") as run_inline,
		):
			result = doc.start_conversion()

		run_inline.assert_not_called()
		kwargs = enqueue.call_args.kwargs
		self.assertEqual(kwargs["queue"], "long")
		self.assertEqual(kwargs["job_id"], f"data_converter::{doc.name}")
		self.assertEqual(kwargs["timeout"], dc.MIN_TIMEOUT_SECONDS)
		self.assertEqual(result, {"total_pages": 3, "estimated_rows": 300, "timeout": dc.MIN_TIMEOUT_SECONDS})
		doc.reload()
		self.assertEqual((doc.status, doc.total_pages), ("Queued", 3))

	def test_running_job_blocks_second_start(self):
		doc = frappe.get_doc({"doctype": "Data Converter", "server_file_path": make_pdf(1)}).insert()
		doc.db_set("status", "Processing")
		with patch(f"{MODULE}.is_job_enqueued", return_value=True), self.assertRaises(frappe.ValidationError):
			doc.start_conversion()


class IntegrationTestDataConverterNaming(IntegrationTestCase):
	def setUp(self):
		self.company = frappe.get_all("Company", pluck="name", limit=1)[0]
		self.first_name = frappe.db.get_value("Company", self.company, "company_name").split()[0].strip(".,;:")

	def make(self, **values):
		return frappe.get_doc({"doctype": "Data Converter", "company": self.company, **values}).insert()

	def test_title_and_name_are_company_first_name_and_file_name(self):
		pdf = make_pdf(1)  # .../job_card.pdf
		doc = self.make(server_file_path=pdf)
		self.assertEqual(doc.title, f"{self.first_name} job_card")
		# Only the title changes; the record keeps its series name
		self.assertTrue(doc.name.startswith("DCON-"))

	def test_folder_name_is_used_for_a_folder(self):
		folder = os.path.dirname(make_pdf(1))
		doc = self.make(server_file_path=folder)
		self.assertEqual(doc.title, f"{self.first_name} {os.path.basename(folder)}")

	def test_no_file_yet_gets_a_dated_title(self):
		doc = self.make()
		self.assertTrue(doc.title.startswith("Data Conversion "))

	def test_typed_title_is_kept_and_auto_title_follows_the_file(self):
		doc = self.make(server_file_path=make_pdf(1), title="March payroll punches")
		self.assertEqual(doc.title, "March payroll punches")

		auto = self.make(server_file_path=make_pdf(1))
		new_pdf = os.path.join(os.path.dirname(make_pdf(1)), "FEBRUARY-25.pdf")
		os.rename(os.path.join(os.path.dirname(new_pdf), "job_card.pdf"), new_pdf)
		auto.server_file_path = new_pdf
		auto.save()
		self.assertEqual(auto.title, f"{self.first_name} FEBRUARY-25")
