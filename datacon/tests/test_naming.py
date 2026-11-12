# Copyright (c) 2026, Invento Software Limited and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.model.naming import NamingSeries
from frappe.tests import IntegrationTestCase

from datacon.naming import BulkNamer, reserve_series_numbers


class TestBulkNamer(IntegrationTestCase):
	def test_checkins_get_the_doctype_series(self):
		"""Bulk-imported punches must be named like the form names them, not with random hashes."""
		namer = BulkNamer("Employee Checkin")
		self.assertEqual(namer.mode, "series")

		series = NamingSeries(frappe.get_meta("Employee Checkin").autoname)
		prefix = series.get_prefix()
		before = series.get_current_value()

		names = namer.get_names([{"employee": "X"}] * 3)

		self.assertEqual(names, [f"{prefix}{str(before + i).zfill(6)}" for i in (1, 2, 3)])
		# The next checkin saved from the form carries on after the imported ones
		self.assertEqual(series.get_current_value(), before + 3)

	def test_series_number_comes_back_on_rollback(self):
		"""A failed batch must not leave a gap in the series."""
		prefix = "DATACON-TEST-ROLLBACK-"
		frappe.db.savepoint("before_batch")
		self.assertEqual(reserve_series_numbers(prefix, 5000), 1)
		frappe.db.rollback(save_point="before_batch")
		self.assertIsNone(frappe.db.get_value("Series", prefix, "current", order_by="name"))

	def test_series_continues_from_existing_counter(self):
		prefix = "DATACON-TEST-CONTINUE-"
		frappe.db.sql("DELETE FROM `tabSeries` WHERE `name`=%s", (prefix,))
		frappe.db.sql("INSERT INTO `tabSeries` (`name`, `current`) VALUES (%s, 41)", (prefix,))
		self.assertEqual(reserve_series_numbers(prefix, 10), 42)
		self.assertEqual(frappe.db.get_value("Series", prefix, "current", order_by="name"), 51)

	def test_naming_rules_are_left_to_frappe(self):
		with patch("datacon.naming.frappe.db.exists", return_value=True):
			namer = BulkNamer("Employee Checkin")
		self.assertEqual(namer.mode, "frappe")
		with patch("datacon.naming.set_new_name", side_effect=lambda doc: setattr(doc, "name", "BY-FRAPPE")):
			self.assertEqual(namer.get_names([{"employee": "X"}]), ["BY-FRAPPE"])

	def test_hash_naming_is_kept(self):
		namer = BulkNamer("Employee Checkin")
		namer.mode = "hash"
		self.assertEqual(len(set(namer.get_names([{}] * 3))), 3)
