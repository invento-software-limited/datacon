# Copyright (c) 2026, Invento Software Limited and contributors
# For license information, please see license.txt

"""Names for rows written with frappe.db.bulk_insert, the same as the DocType would give them.

A bulk insert skips Document.insert(), so it skips the DocType's naming. Naming each row through
Frappe locks and updates the series counter once per row, which is too slow for millions of
punches. For a plain naming series this reserves a block of numbers per batch from the same
`tabSeries` counter Frappe uses, so the names match what the form would give and the next
record saved from the form carries on from the last imported number.
"""

from collections import Counter
from typing import Any, Dict, List

import frappe
from frappe.model.document import get_controller
from frappe.model.naming import (
	get_default_naming_series,
	is_autoincremented,
	make_autoname,
	parse_naming_series,
	set_new_name,
)

# Naming that does not use a numbered series: keep Frappe's own result
NON_SERIES_PREFIXES = ("field:", "format:", "prompt", "uuid", "hash", "autoincrement")


class BulkNamer:
	def __init__(self, doctype: str):
		self.doctype = doctype
		self.series = None
		self.mode = self.get_mode()

	def get_mode(self) -> str:
		meta = frappe.get_meta(self.doctype)
		autoname = (meta.autoname or "").strip()

		# Rules that only Frappe can apply: leave them to Frappe, one row at a time
		controller = get_controller(self.doctype)
		doc_events = frappe.get_hooks("doc_events") or {}
		naming_hooks = {
			event
			for key in ("*", self.doctype)
			for event in (doc_events.get(key) or {})
			if event in ("autoname", "before_naming")
		}
		if (
			is_autoincremented(self.doctype, meta)
			or naming_hooks
			or hasattr(controller, "autoname")
			or hasattr(controller, "before_naming")
			or frappe.db.exists("Document Naming Rule", {"document_type": self.doctype, "disabled": 0})
		):
			return "frappe"

		if not autoname or autoname.lower() == "hash":
			return "hash"

		if autoname.lower().startswith("naming_series:"):
			self.series = get_default_naming_series(self.doctype)
			return "series" if self.series else "frappe"

		if "#" in autoname and "." in autoname and not autoname.lower().startswith(NON_SERIES_PREFIXES):
			self.series = autoname
			return "series"

		return "frappe"

	def get_names(self, rows: List[Dict[str, Any]]) -> List[str]:
		"""One name per row, in order. Call inside the transaction that inserts the rows, so a
		failed insert rolls the reserved numbers back as well."""
		if not rows:
			return []
		if self.mode == "hash":
			return [make_autoname("hash", self.doctype) for _ in rows]
		if self.mode == "series":
			return self.get_series_names(rows)

		names = []
		for row in rows:
			doc = frappe.new_doc(self.doctype)
			doc.update(row)
			set_new_name(doc)
			names.append(doc.name)
		return names

	def get_series_names(self, rows: List[Dict[str, Any]]) -> List[str]:
		docs = [frappe._dict(row) for row in rows]

		# The counter key of each row, e.g. "EMP-CKIN-11-2026-"; it can differ when the series uses row fields
		def capture_prefix(prefix, digits):
			return f"\0{prefix}\0{digits}"

		keys = [parse_naming_series(self.series, doc=doc, number_generator=capture_prefix) for doc in docs]
		prefix_of = [key.split("\0")[1] for key in keys]
		next_number = {
			prefix: reserve_series_numbers(prefix, count) for prefix, count in Counter(prefix_of).items()
		}

		names = []
		for doc, prefix in zip(docs, prefix_of):
			number = next_number[prefix]
			next_number[prefix] += 1

			def from_block(_prefix, digits, number=number):
				return ("%0" + str(digits) + "d") % number

			names.append(parse_naming_series(self.series, doc=doc, number_generator=from_block))
		return names


def reserve_series_numbers(prefix: str, count: int) -> int:
	"""Moves the series counter on by `count` and returns the first number reserved.
	Locks the counter row the same way frappe.model.naming.getseries does."""
	current = frappe.db.sql("SELECT `current` FROM `tabSeries` WHERE `name`=%s FOR UPDATE", (prefix,))
	if current and current[0][0] is not None:
		frappe.db.sql("UPDATE `tabSeries` SET `current` = `current` + %s WHERE `name`=%s", (count, prefix))
		return int(current[0][0]) + 1

	frappe.db.sql("INSERT INTO `tabSeries` (`name`, `current`) VALUES (%s, %s)", (prefix, count))
	return 1
