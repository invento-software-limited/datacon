# Copyright (c) 2026, Invento Software Limited and contributors
# For license information, please see license.txt

import glob
import os
import sys
import time
import click
from datacon.exporter import CheckinExporter
from datacon.parser import JobCardParser


def get_pdf_files(input_path: str) -> list[str]:
	"""Returns sorted list of PDF files from input_path (file or directory)."""
	if os.path.isfile(input_path):
		if input_path.lower().endswith(".pdf"):
			return [input_path]
		else:
			click.secho(f"Error: '{input_path}' is not a PDF file.", fg="red")
			return []
	elif os.path.isdir(input_path):
		pdfs = sorted(glob.glob(os.path.join(input_path, "**", "*.pdf"), recursive=True))
		if not pdfs:
			# Also check top-level
			pdfs = sorted(glob.glob(os.path.join(input_path, "*.pdf")))
		return pdfs
	else:
		click.secho(f"Error: Path '{input_path}' does not exist.", fg="red")
		return []


@click.command("datacon-convert")
@click.argument("input_path")
@click.option("--out", "-o", default=None, help="Output directory (defaults to current dir or next to PDF)")
@click.option(
	"--format",
	"-f",
	"file_format",
	type=click.Choice(["xlsx", "csv", "both"], case_sensitive=False),
	default="xlsx",
	help="Output format: xlsx, csv, or both (default: xlsx)",
)
@click.option("--batch-size", "-b", type=int, default=1000000, help="Max rows per file (default: 1,000,000)")
@click.option(
	"--mode",
	"-m",
	type=click.Choice(["full", "standard", "extended"], case_sensitive=False),
	default="full",
	help="full (all Job Card columns except SL NO, default), standard (Frappe Data Import), or extended (checkin + metadata)",
)
@click.option("--device-id", "-d", default="", help="Location / Device ID string (blank by default)")
def datacon_convert(input_path, out, file_format, batch_size, mode, device_id):
	"""
	Convert Farseeing / Shangu Group Job Card PDF(s) to Frappe-importable Excel / CSV.

	Examples:
	  bench datacon-convert /path/to/JobCard_Sep2026.pdf
	  bench datacon-convert /path/to/6_years_pdfs/ --out /path/to/output --format xlsx
	"""
	start_time = time.time()
	pdf_files = get_pdf_files(input_path)

	if not pdf_files:
		click.secho("No PDF files found to process.", fg="yellow")
		return

	out_dir = out or (os.path.dirname(input_path) if os.path.isfile(input_path) else input_path)
	os.makedirs(out_dir, exist_ok=True)

	mode_lower = mode.lower() if mode else "full"
	exporter_mode = "job_card" if mode_lower == "full" else mode_lower

	click.secho(f"\n=======================================================", fg="cyan")
	click.secho(f"  DataCon: Shangu Job Card PDF -> Employee Checkin", fg="cyan", bold=True)
	click.secho(f"=======================================================", fg="cyan")
	click.secho(f"Found {len(pdf_files)} PDF file(s) to process.")
	click.secho(f"Output directory : {out_dir}")
	click.secho(f"Format           : {file_format.upper()}")
	click.secho(f"Columns Mode     : {mode_lower} ({'All columns except SL NO' if exporter_mode == 'job_card' else mode_lower})")
	click.secho(f"Batch Row Limit  : {batch_size:,} rows/file\n")

	parser = JobCardParser(default_device_id=device_id)
	exporter = CheckinExporter(mode=exporter_mode)

	total_all_records = 0
	total_all_files = []

	import pymupdf

	for idx, pdf_path in enumerate(pdf_files, 1):
		pdf_name = os.path.splitext(os.path.basename(pdf_path))[0]
		total_pages = 1
		try:
			doc = pymupdf.open(pdf_path)
			total_pages = len(doc)
			doc.close()
		except Exception:
			pass

		with click.progressbar(length=total_pages, label=f"[{idx}/{len(pdf_files)}] {os.path.basename(pdf_path)}") as bar:
			def on_cli_progress(cur, tot, meta):
				bar.update(1)

			def get_stream(p):
				if exporter_mode == "job_card":
					return parser.stream_pdf_daily_rows(p, progress_callback=on_cli_progress)
				return parser.stream_pdf_checkins(p, progress_callback=on_cli_progress)

			records_gen = get_stream(pdf_path)

			created_for_pdf = []
			count_for_pdf = 0

			if file_format in ("xlsx", "both"):
				xlsx_base = os.path.join(out_dir, f"checkin_{pdf_name}.xlsx")
				xlsx_files, xlsx_count = exporter.export_to_excel(
					records_gen, xlsx_base, batch_size=batch_size
				)
				created_for_pdf.extend(xlsx_files)
				count_for_pdf = xlsx_count

			if file_format == "csv":
				csv_base = os.path.join(out_dir, f"checkin_{pdf_name}.csv")
				csv_files, csv_count = exporter.export_to_csv(
					records_gen, csv_base, batch_size=batch_size
				)
				created_for_pdf.extend(csv_files)
				count_for_pdf = csv_count

			elif file_format == "both":
				records_gen2 = parser.stream_pdf_daily_rows(pdf_path) if exporter_mode == "job_card" else parser.stream_pdf_checkins(pdf_path)
				csv_base = os.path.join(out_dir, f"checkin_{pdf_name}.csv")
				csv_files, _ = exporter.export_to_csv(
					records_gen2, csv_base, batch_size=batch_size
				)
				created_for_pdf.extend(csv_files)

		total_all_records += count_for_pdf
		total_all_files.extend(created_for_pdf)

		click.secho(
			f"     -> Extracted {count_for_pdf:,} checkin punches into {len(created_for_pdf)} file(s).",
			fg="green",
		)

	elapsed = time.time() - start_time
	click.secho(f"\n=======================================================", fg="cyan")
	click.secho(f"  Conversion Completed in {elapsed:.2f} seconds!", fg="green", bold=True)
	click.secho(f"  Total Checkins Exported : {total_all_records:,}", fg="green")
	click.secho(f"  Total Output Files      : {len(total_all_files)}", fg="green")
	click.secho(f"=======================================================\n", fg="cyan")


from frappe.commands import get_site, pass_context


@click.command("datacon-import-checkins")
@click.argument("input_path")
@click.option("--chunk-size", "-c", type=int, default=5000, help="DB bulk insert chunk size (default: 5000)")
@click.option(
	"--skip-duplicates/--allow-duplicates",
	default=True,
	help="Skip duplicate (employee, time) checkins (default: True)",
)
@click.option("--device-id", "-d", default="", help="Location / Device ID string (blank by default)")
@pass_context
def datacon_import_checkins(context, input_path, chunk_size, skip_duplicates, device_id):
	"""
	Directly parse and bulk-insert PDF Job Card checkins into `tabEmployee Checkin`.
	Bypasses CSV/Excel files and performs high-speed set-based database inserts.

	Examples:
	  bench --site test_site datacon-import-checkins /path/to/JobCard_Sep2026.pdf
	  bench --site test_site datacon-import-checkins /path/to/6_years_pdfs/
	"""
	import frappe
	from datacon.importer import BulkCheckinImporter

	site = get_site(context)
	frappe.init(site)
	frappe.connect()

	start_time = time.time()
	pdf_files = get_pdf_files(input_path)

	if not pdf_files:
		click.secho("No PDF files found to import.", fg="yellow")
		return

	click.secho(f"\n=======================================================", fg="cyan")
	click.secho(f"  DataCon: Direct Database Bulk Import to Employee Checkin", fg="cyan", bold=True)
	click.secho(f"=======================================================", fg="cyan")
	click.secho(f"Target Site       : {frappe.local.site}")
	click.secho(f"Found PDF Files   : {len(pdf_files)}")
	click.secho(f"Chunk Size        : {chunk_size}")
	click.secho(f"Skip Duplicates   : {skip_duplicates}\n")

	parser = JobCardParser(default_device_id=device_id)
	importer = BulkCheckinImporter(
		chunk_size=chunk_size,
		user=frappe.session.user if frappe.session and frappe.session.user else "Administrator",
		skip_duplicates=skip_duplicates,
	)

	grand_total_processed = 0
	grand_total_inserted = 0
	grand_total_skipped = 0
	grand_total_unknown = 0
	grand_total_failed = 0

	for idx, pdf_path in enumerate(pdf_files, 1):
		pdf_name = os.path.basename(pdf_path)
		total_pages = 1
		try:
			import pymupdf
			doc = pymupdf.open(pdf_path)
			total_pages = len(doc)
			doc.close()
		except Exception:
			pass

		with click.progressbar(length=total_pages, label=f"[{idx}/{len(pdf_files)}] {pdf_name}") as bar:
			def on_import_progress(cur, tot, meta):
				bar.update(1)

			records_gen = parser.stream_pdf_checkins(pdf_path, progress_callback=on_import_progress)
			res = importer.bulk_import(records_gen)

		grand_total_processed += res["total_processed"]
		grand_total_inserted += res["inserted"]
		grand_total_skipped += res["skipped_duplicates"]
		grand_total_unknown += res["skipped_unknown_employee"]
		grand_total_failed += res["failed"]

		click.secho(
			f"     -> Processed: {res['total_processed']:,} | Inserted: {res['inserted']:,} | Skipped Dups: {res['skipped_duplicates']:,}",
			fg="green",
		)

	elapsed = time.time() - start_time
	click.secho(f"\n=======================================================", fg="cyan")
	click.secho(f"  Import Completed in {elapsed:.2f} seconds!", fg="green", bold=True)
	click.secho(f"  Total Processed : {grand_total_processed:,}", fg="green")
	click.secho(f"  Total Inserted  : {grand_total_inserted:,}", fg="green")
	click.secho(f"  Total Skipped   : {grand_total_skipped:,}", fg="yellow")
	click.secho(f"  Employee Not Found : {grand_total_unknown:,} punches skipped", fg="yellow")
	click.secho(f"  Errors          : {grand_total_failed:,}", fg="red" if grand_total_failed else "green")
	click.secho(f"=======================================================\n", fg="cyan")


commands = [datacon_convert, datacon_import_checkins]
