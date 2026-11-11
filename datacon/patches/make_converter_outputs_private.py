import hashlib
import os

import frappe


def execute():
	"""Moves Data Converter files out of the public folder and removes the temporary copies left beside them."""
	files = frappe.get_all(
		"File",
		filters={"attached_to_doctype": "Data Converter", "is_private": 0, "is_folder": 0},
		fields=["file_url", "content_hash"],
		distinct=True,
	)

	for file in files:
		url = file.file_url or ""
		if not url.startswith("/files/"):
			continue

		if frappe.db.exists("File", {"file_url": url, "attached_to_doctype": ["!=", "Data Converter"]}):
			continue

		name = url.removeprefix("/files/")
		public_path = frappe.get_site_path("public", "files", name)
		if os.path.exists(public_path):
			os.replace(public_path, frappe.get_site_path("private", "files", name))

		private_url = f"/private/files/{name}"
		frappe.db.set_value(
			"File",
			{"file_url": url, "attached_to_doctype": "Data Converter"},
			{"file_url": private_url, "is_private": 1},
		)
		frappe.db.set_value("Data Converter File", {"file": url}, "file", private_url)
		frappe.db.set_value("Data Converter", {"primary_output_file": url}, "primary_output_file", private_url)
		frappe.db.set_value("Data Converter", {"pdf_file": url}, "pdf_file", private_url)

		remove_identical_temp_copies(name, file.content_hash)


def remove_identical_temp_copies(name, content_hash):
	"""Saving an output appended the hash suffix to the name, leaving each earlier name on disk."""
	if not content_hash:
		return

	suffix = content_hash[-6:]
	base, extension = os.path.splitext(name)
	while base.endswith(suffix):
		base = base[: -len(suffix)]
		copy_path = frappe.get_site_path("public", "files", f"{base}{extension}")
		if os.path.exists(copy_path) and file_md5(copy_path) == content_hash:
			os.remove(copy_path)


def file_md5(path):
	digest = hashlib.md5()
	with open(path, "rb") as f:
		for block in iter(lambda: f.read(1 << 20), b""):
			digest.update(block)
	return digest.hexdigest()
