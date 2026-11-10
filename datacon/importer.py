# Copyright (c) 2026, Invento Software Limited and contributors
# For license information, please see license.txt

import itertools
from datetime import datetime
from typing import Any, Callable, Dict, Generator, Iterable, List, Optional, Set, Tuple
import frappe
from frappe.utils import get_datetime, now_datetime
from datacon.parser import JobCardParser, normalize_datetime


class BulkCheckinImporter:
	"""
	Direct database bulk ingestion engine for Employee Checkin records.
	Performs set-based SQL bulk inserts (frappe.db.bulk_insert) into `tabEmployee Checkin`.
	Guarantees idempotency via (employee, time) deduplication.
	"""

	def __init__(
		self,
		chunk_size: int = 5000,
		user: str = "Administrator",
		skip_duplicates: bool = True,
	):
		self.chunk_size = chunk_size
		self.user = user
		self.skip_duplicates = skip_duplicates

	def get_existing_checkins(
		self,
		min_time: Optional[str] = None,
		max_time: Optional[str] = None,
	) -> Set[Tuple[str, str]]:
		"""
		Fetches existing (employee, time) pairs from `tabEmployee Checkin` for deduplication.
		"""
		conditions = []
		values = []

		if min_time:
			conditions.append("time >= %s")
			values.append(min_time)
		if max_time:
			conditions.append("time <= %s")
			values.append(max_time)

		where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
		query = f"""
			SELECT employee, DATE_FORMAT(time, '%%Y-%%m-%%d %%H:%%i:%%s') as formatted_time
			FROM `tabEmployee Checkin`
			{where_clause}
		"""
		records = frappe.db.sql(query, values, as_dict=True)
		return {(r["employee"], r["formatted_time"]) for r in records}

	def get_known_employees(self, employee_ids: Iterable[str]) -> Dict[str, str]:
		"""Returns {Employee record name: employee_name} for the IDs that exist as Employee records."""
		ids = list(set(employee_ids))
		if not ids:
			return {}

		rows = frappe.get_all(
			"Employee",
			filters={"name": ["in", ids]},
			fields=["name", "employee_name"],
			limit_page_length=0,
		)
		return {r.name: r.employee_name for r in rows}

	def get_shift_values(self, employee: str, time: str) -> Tuple[Any, ...]:
		"""
		Returns the same shift values Employee Checkin.fetch_shift would set, which bulk inserts bypass:
		(shift, shift_start, shift_end, shift_actual_start, shift_actual_end, overtime_type, offshift).
		Auto Attendance only processes checkins that have a shift.
		"""
		from hrms.hr.doctype.shift_assignment.shift_assignment import get_actual_start_end_datetime_of_shift

		timing = get_actual_start_end_datetime_of_shift(employee, get_datetime(time), True)
		if not timing:
			return (None, None, None, None, None, None, 1)

		return (
			timing.shift_type.name,
			timing.start_datetime,
			timing.end_datetime,
			timing.actual_start,
			timing.actual_end,
			timing.overtime_type or None,
			0,
		)

	def bulk_import(
		self,
		records: Iterable[Dict[str, Any]],
		progress_callback: Optional[Callable[[int, int, int], None]] = None,
	) -> Dict[str, Any]:
		"""
		Inserts checkin records directly into `tabEmployee Checkin` in set-based chunks.
		Returns statistics: total_processed, inserted, skipped_duplicates.
		"""
		now_str = now_datetime()
		total_processed = 0
		inserted = 0
		skipped_duplicates = 0
		skipped_unknown_employee = 0
		unknown_employees = set()

		# We can load checkins in memory for the target batch or window
		fields = [
			"name",
			"creation",
			"modified",
			"modified_by",
			"owner",
			"docstatus",
			"idx",
			"employee",
			"employee_name",
			"log_type",
			"time",
			"device_id",
			"skip_auto_attendance",
			"shift",
			"shift_start",
			"shift_end",
			"shift_actual_start",
			"shift_actual_end",
			"overtime_type",
			"offshift",
		]

		chunk = []
		# Buffer for current batch timestamps to fetch existing records efficiently
		record_batch = []

		iterator = iter(records)
		while True:
			batch = list(itertools.islice(iterator, self.chunk_size))
			if not batch:
				break

			total_processed += len(batch)

			# Normalize times to standard ISO for MariaDB and deduplication
			norm_batch = []
			for b in batch:
				rec_copy = dict(b)
				if rec_copy.get("time"):
					norm_t = normalize_datetime(rec_copy["time"])
					if norm_t:
						rec_copy["time"] = norm_t
				norm_batch.append(rec_copy)

			# Get min and max time in this batch for targeted duplicate lookup
			times = [b["time"] for b in norm_batch if b.get("time")]
			existing_pairs = set()
			if self.skip_duplicates and times:
				min_t = min(times)
				max_t = max(times)
				existing_pairs = self.get_existing_checkins(min_t, max_t)

			known_employees = self.get_known_employees(b.get("employee") for b in norm_batch if b.get("employee"))

			rows_to_insert = []
			for rec in norm_batch:
				emp = rec.get("employee")
				t = rec.get("time")
				if not emp or not t:
					continue

				if emp not in known_employees:
					skipped_unknown_employee += 1
					unknown_employees.add(emp)
					continue

				if self.skip_duplicates and (emp, t) in existing_pairs:
					skipped_duplicates += 1
					continue

				existing_pairs.add((emp, t))

				# Generate unique name
				docname = frappe.generate_hash(length=10)
				rows_to_insert.append((
					docname,
					now_str,
					now_str,
					self.user,
					self.user,
					0,  # docstatus
					0,  # idx
					emp,
					known_employees[emp] or "",
					rec.get("log_type") if rec.get("log_type") is not None else "",
					t,
					rec.get("device_id") or "",
					0,  # skip_auto_attendance
					*self.get_shift_values(emp, t),
				))

			if rows_to_insert:
				frappe.db.bulk_insert("Employee Checkin", fields, rows_to_insert)
				frappe.db.commit()
				inserted += len(rows_to_insert)

			if progress_callback:
				progress_callback(total_processed, inserted, skipped_duplicates)

		return {
			"total_processed": total_processed,
			"inserted": inserted,
			"skipped_duplicates": skipped_duplicates,
			"skipped_unknown_employee": skipped_unknown_employee,
			"unknown_employees": sorted(unknown_employees),
		}
