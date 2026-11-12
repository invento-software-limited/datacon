// Copyright (c) 2026, Invento Software Limited and contributors
// For license information, please see license.txt

function render_conversion_progress(frm, pct, current_file, current_page, total_pages, records) {
	let safe_pct = flt(pct, 1);

	// Enforce strict monotonicity: progress NEVER goes backwards
	if (frm.doc.status === "Processing" || frm.doc.status === "Queued") {
		frm._max_progress_pct = Math.max(frm._max_progress_pct || 0, safe_pct);
		safe_pct = frm._max_progress_pct;
	}

	frm._max_current_page = Math.max(frm._max_current_page || 0, current_page || 0);
	frm._max_records = Math.max(frm._max_records || 0, records || 0);

	const progress_title = __("Converting Job Cards");
	const records_str = (frm._max_records || 0).toLocaleString();
	const display_page = frm._max_current_page || current_page || 0;

	const desc = `${safe_pct}% ` + __("Completed") + " — " + (current_file
		? `[${current_file}] ` + __("Page {0} of {1} ({2} rows extracted)", [display_page, total_pages, records_str])
		: __("Page {0} of {1} ({2} rows extracted)", [display_page, total_pages, records_str]));

	// Inline dashboard progress bar only — no modal popup
	frm.dashboard.show_progress(progress_title, safe_pct, desc);

	// Enhance progress bar with clear percentage text inside the bar and in the title
	const chart = frm.dashboard._progress_map && frm.dashboard._progress_map[progress_title];
	if (chart) {
		chart.find(".progress-title").html(
			`<b>${progress_title}: <span style="color: var(--primary, #097C52); font-size: 1.15em; font-weight: 700;">${safe_pct}%</span></b>`
		);
		chart.find(".progress-bar")
			.text(`${safe_pct}%`)
			.css({
				"font-weight": "bold",
				"font-size": "11px",
				"line-height": "16px",
				"text-align": "center",
				"color": "#ffffff",
				"display": "flex",
				"align-items": "center",
				"justify-content": "center",
				"min-width": "2.5em"
			});
	}

	// Update the page header indicator pill with percentage
	frm.page.set_indicator(__("Processing: {0}%", [safe_pct]), "orange");

	// Live update form fields without dirtying the form
	if (frm.doc.progress_percent !== safe_pct) {
		frm.doc.progress_percent = safe_pct;
		frm.refresh_field("progress_percent");
	}
	if (display_page && frm.doc.current_page !== display_page) {
		frm.doc.current_page = display_page;
		frm.refresh_field("current_page");
	}
	if (frm._max_records && frm.doc.total_records !== frm._max_records) {
		frm.doc.total_records = frm._max_records;
		frm.refresh_field("total_records");
	}
}

function hide_conversion_progress(frm) {
	// frm.dashboard.hide_progress throws if the bar was never shown or is already removed
	const title = __("Converting Job Cards");
	if (frm.dashboard._progress_map?.[title]) {
		frm.dashboard.hide_progress(title);
	}
}

function show_import_results_headline(frm, intro, color) {
	const count = (value) => (value || 0).toLocaleString();
	const { punches_inserted: inserted, punches_skipped_employee: not_found, punches_failed: failed } = frm.doc;
	const results = __("<b>{0}</b> of {1} punches inserted, <b>{2}</b> skipped as duplicates, <b>{3}</b> skipped because the employee was not found, <b>{4}</b> errors.", [
		count(inserted),
		count(frm.doc.punches_processed),
		count(frm.doc.punches_skipped_duplicate),
		count(not_found),
		count(failed)
	]);
	const headline_color = color || (!inserted || failed ? "red" : not_found || frm.doc.files_skipped ? "orange" : "green");
	frm.dashboard.set_headline_alert(`<span>${intro} ${results}${unreadable_pdfs_note(frm)}</span>`, headline_color);
}

function unreadable_pdfs_note(frm) {
	return frm.doc.files_skipped
		? " " + __("{0} unreadable PDF(s) skipped, see Execution Summary.", [frm.doc.files_skipped])
		: "";
}

function render_data_preview(frm) {
	const wrapper = frm.fields_dict.preview_html && frm.fields_dict.preview_html.$wrapper;
	if (!wrapper) return;

	if (!frm.doc.pdf_file && !frm.doc.server_file_path) {
		wrapper.html(`
			<div style="padding: 24px; text-align: center; background: var(--bg-light-gray, #f8fafc); border: 1.5px dashed var(--border-color, #d1d5db); border-radius: 8px; margin: 10px 0;">
				<i class="fa fa-file-pdf-o" style="font-size: 32px; color: var(--text-muted, #94a3b8); margin-bottom: 8px;"></i>
				<h5 style="color: var(--text-color, #334155); margin: 6px 0;">${__("No PDF Selected for Preview")}</h5>
				<p style="color: var(--text-muted, #64748b); font-size: 13px; margin: 0;">${__("Upload a Job Card PDF or enter a server file path above to preview extracted data and toggle columns.")}</p>
			</div>
		`);
		return;
	}

	wrapper.html(`
		<div style="padding: 24px; text-align: center; background: var(--bg-light-gray, #f8fafc); border: 1px solid var(--border-color, #e2e8f0); border-radius: 8px; margin: 10px 0;">
			<i class="fa fa-spinner fa-spin" style="font-size: 24px; color: var(--primary, #097C52); margin-bottom: 8px;"></i>
			<div style="font-size: 13px; color: var(--text-muted, #64748b);">${__("Extracting sample records from PDF...")}</div>
		</div>
	`);

	frm.call("get_preview_data").then((r) => {
		const res = r.message;
		if (!res || res.error) {
			wrapper.html(`
				<div style="padding: 16px; background: #fef2f2; border: 1px solid #fecaca; border-radius: 8px; color: #991b1b; font-size: 13px; margin: 10px 0;">
					<i class="fa fa-exclamation-circle"></i> <b>${__("Preview Error")}:</b> ${frappe.utils.escape_html(res ? res.error : "Failed to load preview")}
				</div>
			`);
			return;
		}

		frm._preview_cache = res;
		render_preview_dom(frm, res);
	});
}

function render_preview_dom(frm, res) {
	const wrapper = frm.fields_dict.preview_html && frm.fields_dict.preview_html.$wrapper;
	if (!wrapper) return;

	const meta = res.metadata || {};
	const all_cols = res.all_columns || [];
	const rows = res.rows || [];
	const fmt = res.data_format || "Employee Checkin";

	// Synchronize child table if empty
	if (!frm.doc.columns || frm.doc.columns.length === 0) {
		frm.doc.columns = [];
		all_cols.forEach((c) => {
			frm.add_child("columns", {
				column_key: c.column_key,
				column_label: c.column_label,
				include: 1
			});
		});
		frm.refresh_field("columns");
	}

	// Build map of included columns
	const included_keys = new Set();
	const label_map = {};
	(frm.doc.columns || []).forEach((c) => {
		if (c.include) included_keys.add(c.column_key);
		label_map[c.column_key] = c.column_label;
	});

	// Column selection pill badges HTML
	let pills_html = "";
	all_cols.forEach((col) => {
		const is_inc = included_keys.has(col.column_key);
		const bg = is_inc ? "#097C52" : "#e2e8f0";
		const text_color = is_inc ? "#ffffff" : "#64748b";
		const icon = is_inc ? "fa fa-check" : "fa fa-times";
		const border = is_inc ? "1px solid #075f3e" : "1px solid #cbd5e1";

		pills_html += `
			<button type="button" class="btn btn-xs col-toggle-pill" data-col="${col.column_key}"
				style="background: ${bg}; color: ${text_color}; border: ${border}; border-radius: 16px; padding: 4px 10px; margin: 3px; font-size: 11px; font-weight: 600; cursor: pointer; transition: all 0.15s ease;">
				<i class="${icon}" style="margin-right: 4px;"></i>${frappe.utils.escape_html(col.column_label)}
			</button>
		`;
	});

	// Build table headers
	const active_cols = all_cols.filter(c => included_keys.has(c.column_key));
	let thead_html = `<tr><th style="width: 40px; text-align: center; background: #f1f5f9; color: #475569; font-size: 11px; border: 1px solid #e2e8f0;">#</th>`;
	active_cols.forEach(col => {
		const disp_label = label_map[col.column_key] || col.column_label;
		thead_html += `<th style="background: #f1f5f9; color: #334155; font-size: 11px; font-weight: 700; white-space: nowrap; border: 1px solid #e2e8f0; padding: 8px 10px;">${frappe.utils.escape_html(disp_label)}</th>`;
	});
	thead_html += `</tr>`;

	// Build table body rows
	let tbody_html = "";
	if (rows.length === 0) {
		tbody_html = `<tr><td colspan="${active_cols.length + 1}" style="text-align: center; padding: 20px; color: #94a3b8;">${__("No records found on Page 1")}</td></tr>`;
	} else {
		rows.forEach((r, idx) => {
			tbody_html += `<tr style="${idx % 2 === 1 ? 'background: #f8fafc;' : ''}">`;
			tbody_html += `<td style="text-align: center; font-size: 11px; color: #94a3b8; border: 1px solid #e2e8f0; font-family: monospace;">${idx + 1}</td>`;
			active_cols.forEach(col => {
				let val = r[col.column_key];
				if (col.column_key === "employee" || col.column_key === "employee_id") {
					val = r.employee || r.employee_id || "";
				}
				const val_str = val === null || val === undefined ? "" : String(val);
				const is_status = col.column_key === "status";
				let cell_content = frappe.utils.escape_html(val_str);

				if (is_status && val_str) {
					const badge_color = val_str.toLowerCase().includes("present") ? "background: #dcfce7; color: #166534;" :
						val_str.toLowerCase().includes("absent") ? "background: #fee2e2; color: #991b1b;" :
						"background: #fef3c7; color: #92400e;";
					cell_content = `<span style="display: inline-block; padding: 2px 7px; border-radius: 10px; font-size: 10px; font-weight: 600; ${badge_color}">${cell_content}</span>`;
				} else if (col.column_key === "log_type" && val_str) {
					const lt = val_str.toLowerCase();
					const badge_style = lt === "in" ? "background: #dcfce7; color: #166534;" :
						lt === "out" ? "background: #fee2e2; color: #991b1b;" :
						"background: #f1f5f9; color: #334155;";
					cell_content = `<span style="display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 10px; font-weight: 700; ${badge_style}">${cell_content}</span>`;
				} else if (col.column_key === "remarks" && val_str) {
					const rmk = val_str.toLowerCase();
					const badge_style = rmk.includes("lunch in") ? "background: #ede9fe; color: #5b21b6;" :
						rmk.includes("lunch out") ? "background: #ffedd5; color: #9a3412;" :
						"background: #f1f5f9; color: #334155;";
					cell_content = `<span style="display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 10px; font-weight: 700; ${badge_style}">${cell_content}</span>`;
				}

				tbody_html += `<td style="font-size: 11px; color: #1e293b; border: 1px solid #e2e8f0; padding: 6px 10px; white-space: nowrap;">${cell_content}</td>`;
			});
			tbody_html += `</tr>`;
		});
	}

	const container_html = `
		<div class="datacon-preview-card" style="border: 1px solid var(--border-color, #e2e8f0); border-radius: 8px; background: #ffffff; box-shadow: 0 1px 3px rgba(0,0,0,0.05); margin: 10px 0; overflow: hidden;">
			<!-- Header Banner -->
			<div style="background: linear-gradient(135deg, #097C52 0%, #0d9488 100%); color: #ffffff; padding: 12px 16px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;">
				<div style="display: flex; align-items: center; gap: 10px;">
					<i class="fa fa-eye" style="font-size: 16px;"></i>
					<span style="font-weight: 700; font-size: 13px;">${__("Job Card Data Preview")}</span>
					<span style="background: rgba(255,255,255,0.25); border-radius: 12px; padding: 2px 8px; font-size: 11px;">${frappe.utils.escape_html(res.file_name || "")} (${(res.total_pages || 0).toLocaleString()} pages)</span>
					<span style="background: rgba(255,255,255,0.2); border-radius: 12px; padding: 2px 8px; font-size: 11px;">Format: <b>${frappe.utils.escape_html(fmt)}</b></span>
				</div>
				<div>
					<button type="button" class="btn btn-xs btn-default btn-refresh-preview" style="color: #ffffff; background: rgba(255,255,255,0.2); border: 1px solid rgba(255,255,255,0.3); font-weight: 600;">
						<i class="fa fa-refresh"></i> ${__("Refresh")}
					</button>
				</div>
			</div>

			<!-- Metadata Bar -->
			<div style="padding: 10px 16px; background: #f8fafc; border-bottom: 1px solid #e2e8f0; font-size: 12px; display: flex; flex-wrap: wrap; gap: 16px; color: #475569;">
				<div><b>${__("Employee ID")}:</b> <span style="color: #097C52; font-weight: 700;">${frappe.utils.escape_html(meta.employee_id || "")}</span></div>
				<div><b>${__("Name")}:</b> <span style="font-weight: 600;">${frappe.utils.escape_html(meta.employee_name || "")}</span></div>
				<div><b>${__("Department")}:</b> ${frappe.utils.escape_html(meta.business_unit || "")}</div>
				<div><b>${__("Designation")}:</b> ${frappe.utils.escape_html(meta.jobtitle || "")}</div>
				<div><b>${__("Line")}:</b> ${frappe.utils.escape_html(meta.line || "")}</div>
				<div><b>${__("Join Date")}:</b> ${frappe.utils.escape_html(meta.join_date || "")}</div>
			</div>

			<!-- Column Toggle Bar -->
			<div style="padding: 12px 16px; border-bottom: 1px solid #e2e8f0; background: #ffffff;">
				<div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; flex-wrap: wrap; gap: 8px;">
					<div style="font-size: 12px; font-weight: 700; color: #334155;">
						<i class="fa fa-columns" style="color: #097C52;"></i> ${__("Export Columns (Click pill to include/exclude)")}:
						<span style="font-weight: 400; color: #64748b; font-size: 11px;">(${active_cols.length} of ${all_cols.length} included)</span>
					</div>
					<div style="display: flex; gap: 6px;">
						<button type="button" class="btn btn-xs btn-default btn-select-all-cols" style="font-size: 11px; padding: 2px 8px;">
							<i class="fa fa-check-square-o"></i> ${__("Select All")}
						</button>
						<button type="button" class="btn btn-xs btn-default btn-deselect-all-cols" style="font-size: 11px; padding: 2px 8px;">
							<i class="fa fa-square-o"></i> ${__("Deselect All")}
						</button>
						<button type="button" class="btn btn-xs btn-default btn-reset-default-cols" style="font-size: 11px; padding: 2px 8px;">
							<i class="fa fa-undo"></i> ${__("Reset Defaults")}
						</button>
					</div>
				</div>
				<div style="display: flex; flex-wrap: wrap; align-items: center;">
					${pills_html}
				</div>
			</div>

			<!-- Table Content -->
			<div style="max-height: 380px; overflow-x: auto; overflow-y: auto;">
				<table class="table table-bordered table-sm" style="margin: 0; border-collapse: collapse; width: 100%;">
					<thead>${thead_html}</thead>
					<tbody>${tbody_html}</tbody>
				</table>
			</div>

			<!-- Footer -->
			<div style="padding: 8px 16px; background: #f8fafc; border-top: 1px solid #e2e8f0; font-size: 11px; color: #64748b; display: flex; justify-content: space-between; align-items: center;">
				<span><i class="fa fa-info-circle"></i> ${__("Showing sample rows from Page 1. Only included columns ({0}) will be written to the output file.", [active_cols.length])}</span>
				<span>${__("Total Pages: {0}", [(res.total_pages || 0).toLocaleString()])}</span>
			</div>
		</div>
	`;

	wrapper.html(container_html);

	// Bind interactive events
	wrapper.find(".btn-refresh-preview").on("click", () => {
		render_data_preview(frm);
	});

	wrapper.find(".btn-select-all-cols").on("click", () => {
		(frm.doc.columns || []).forEach(c => { c.include = 1; });
		frm.refresh_field("columns");
		frm.dirty();
		render_preview_dom(frm, res);
	});

	wrapper.find(".btn-deselect-all-cols").on("click", () => {
		(frm.doc.columns || []).forEach(c => { c.include = 0; });
		frm.refresh_field("columns");
		frm.dirty();
		render_preview_dom(frm, res);
	});

	wrapper.find(".btn-reset-default-cols").on("click", () => {
		frm.call("populate_default_columns").then(() => {
			frm.refresh_field("columns");
			frm.dirty();
			render_data_preview(frm);
		});
	});

	wrapper.find(".col-toggle-pill").on("click", function () {
		const col_key = $(this).attr("data-col");
		let target_row = (frm.doc.columns || []).find(c => c.column_key === col_key);
		if (target_row) {
			target_row.include = target_row.include ? 0 : 1;
		} else {
			frm.add_child("columns", {
				column_key: col_key,
				column_label: label_map[col_key] || col_key,
				include: 1
			});
		}
		frm.refresh_field("columns");
		frm.dirty();
		render_preview_dom(frm, res);
	});
}

frappe.ui.form.on("Data Converter", {
	onload(frm) {
		// Listen for real-time progress events from background worker or server
		frappe.realtime.on("data_converter_progress", (data) => {
			if (data.docname === frm.doc.name) {
				frm._last_realtime_ts = Date.now();
				render_conversion_progress(
					frm,
					data.percent,
					data.current_file,
					data.current_page,
					data.total_pages,
					data.records || 0
				);
			}
		});

		frappe.realtime.on("data_converter_completed", (data) => {
			if (data.docname === frm.doc.name) {
				frm._max_progress_pct = 100;
				hide_conversion_progress(frm);
				frappe.show_alert({
					message: frm.doc.export_format === "Direct Import to Database"
						? __("Import finished. See the results on this page.")
						: __("Conversion 100% completed! {0} records extracted.", [(data.total_records || 0).toLocaleString()]),
					indicator: "green"
				}, 7);
				frm.reload_doc();
			}
		});
	},

	download_all_zip(frm) {
		download_all_files_zip(frm);
	},

	pdf_file(frm) {
		if (frm.doc.pdf_file) {
			render_data_preview(frm);
		}
	},

	server_file_path(frm) {
		if (frm.doc.server_file_path) {
			render_data_preview(frm);
		}
	},

	data_format(frm) {
		// When format changes, populate default columns and refresh preview
		frm.call("populate_default_columns").then(() => {
			frm.refresh_field("columns");
			render_data_preview(frm);
		});
	},

	refresh(frm) {
		// A timer started for another record must not reload this one
		clearTimeout(frm._poll_timer);

		// An unsaved record has no job yet, so it cannot be reloaded from the server
		if (frm.is_new() && ["Queued", "Processing"].includes(frm.doc.status)) {
			frm.doc.status = "Draft";
		}

		// Render initial data preview if file is present and not currently converting
		if (frm.doc.status !== "Processing") {
			render_data_preview(frm);
		}

		// Handle progress tracking safely without jumping backwards
		if (frm.doc.status === "Processing") {
			const db_pct = flt(frm.doc.progress_percent, 1);
			if (!frm._max_progress_pct || db_pct > frm._max_progress_pct) {
				frm._max_progress_pct = db_pct;
			}
			const cur = frm.doc.current_page || 0;
			const tot = frm.doc.total_pages || 0;
			const rec = frm.doc.total_records || 0;
			render_conversion_progress(frm, frm._max_progress_pct, null, cur, tot, rec);

			// Fallback when websocket events stop: reload after 8 silent seconds, and keep checking until the job ends
			schedule_status_poll(frm, 6000);
		} else if (frm.doc.status === "Queued") {
			frm.dashboard.set_headline_alert(
				__("Job is queued in background worker. Waiting for worker to start..."),
				"yellow"
			);
			schedule_status_poll(frm, 3000);
		} else if (frm.doc.status === "Completed") {
			hide_conversion_progress(frm);

			if (frm.doc.punches_processed) {
				show_import_results_headline(frm, __("Import finished in {0}s.", [frm.doc.time_taken || 0]));
			} else frm.dashboard.set_headline_alert(
				`<span>${__("Conversion 100% Completed! Extracted <b>{0}</b> records across <b>{1}</b> distinct employees in {2}s.", [
					(frm.doc.total_records || 0).toLocaleString(),
					(frm.doc.unique_employees || 0).toLocaleString(),
					frm.doc.time_taken || 0
				])}${unreadable_pdfs_note(frm)}</span>`,
				frm.doc.files_skipped ? "orange" : "green"
			);
		} else if (frm.doc.status === "Failed") {
			hide_conversion_progress(frm);
			if (frm.doc.punches_processed) {
				show_import_results_headline(frm, __("Import stopped early. Totals so far:"), "red");
			} else {
				frm.dashboard.set_headline_alert(
					__("Conversion Failed. Check execution summary and logs below."),
					"red"
				);
			}
		}

		// Configure action buttons
		if (frm.doc.status === "Completed" && frm.doc.primary_output_file) {
			frm.page.clear_primary_action();

			frm.add_custom_button(__("Re-run Conversion"), () => {
				frappe.confirm(__("Re-run conversion for this document?"), () => start_conversion_job(frm));
			});
		} else if (!frm.is_new() && frm.doc.status !== "Processing" && frm.doc.status !== "Queued") {
			frm.page.set_primary_action(__("Start Conversion"), () => {
				if (!frm.doc.pdf_file && !frm.doc.server_file_path) {
					frappe.msgprint(__("Please upload a PDF file or enter a server file/folder path."));
					return;
				}

				frappe.confirm(
					__("Start conversion for <b>{0}</b> with format <b>{1}</b>?", [
						frm.doc.title || frm.doc.name,
						frm.doc.data_format || "Employee Checkin"
					]),
					() => start_conversion_job(frm)
				);
			});
		}

		// The worker may have been stopped before it could mark the record; the server refuses while the job is alive
		if (!frm.is_new() && ["Queued", "Processing"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Start Again"), () => {
				frappe.confirm(__("Start this conversion again? Use this only when the job has stopped."), () => start_conversion_job(frm));
			});
		}

		frm.add_custom_button(__("Refresh Preview"), () => {
			render_data_preview(frm);
		});

		if (!frm.is_new()) {
			frm.add_custom_button(__("Refresh Status"), () => {
				frm.reload_doc();
			});
		}

		// Folder selection options
		frm.add_custom_button(__("Browse Server Folder"), () => {
			show_folder_browser(frm);
		}, __("Select Folder"));

		frm.add_custom_button(__("Upload Local Folder"), () => {
			trigger_local_folder_picker(frm);
		}, __("Select Folder"));

		// Inject quick action buttons under server_file_path input
		setup_folder_quick_buttons(frm);

		// Style native Frappe "Download All Files as ZIP" button on Generated Output Files section
		const has_output_files = frm.doc.status === "Completed" && frm.doc.output_files && frm.doc.output_files.length > 0;
		frm.toggle_display("download_all_zip", has_output_files);
		if (has_output_files) {
			const count = frm.doc.output_files.length;
			const zip_btn = frm.get_field("download_all_zip");
			if (zip_btn && zip_btn.$input) {
				zip_btn.$input.addClass("btn-primary").css({
					"background": "#097C52",
					"border-color": "#075f3e",
					"color": "#ffffff",
					"font-weight": "700",
					"font-size": "13px",
					"padding": "7px 22px",
					"border-radius": "6px",
					"box-shadow": "0 1px 3px rgba(0,0,0,0.12)",
					"margin-bottom": "10px"
				});
				zip_btn.$input.html(`<i class="fa fa-download" style="margin-right: 6px;"></i> ${__("Download All Files as ZIP")} (${count} ${count === 1 ? __("file") : __("files")})`);
			}
		}
	}
});

function start_conversion_job(frm) {
	frm._max_progress_pct = 0;
	frm._max_current_page = 0;
	frm._max_records = 0;
	frm._last_realtime_ts = Date.now();
	frm.dashboard.clear_headline();
	render_conversion_progress(frm, 0, null, 0, frm.doc.total_pages || 100, 0);
	frappe.call({
		method: "start_conversion",
		doc: frm.doc,
		freeze: false,
		callback: function (r) {
			const job = r.message || {};
			frappe.show_alert({
				message: __("Queued in the background: {0} pages, about {1} rows. Time limit {2} minutes.", [
					(job.total_pages || 0).toLocaleString(),
					(job.estimated_rows || 0).toLocaleString(),
					Math.ceil((job.timeout || 0) / 60)
				]),
				indicator: "blue"
			}, 7);
			frm.reload_doc();
		},
		error: function () {
			hide_conversion_progress(frm);
			frm.reload_doc();
		}
	});
}

// Reloads a queued or running record until the job ends. Live websocket events skip the reload.
function schedule_status_poll(frm, delay) {
	clearTimeout(frm._poll_timer);
	const polled_name = frm.doc.name;
	frm._poll_timer = setTimeout(() => {
		// Stop when the user has left this record; opening it again starts a new poll
		const route = frappe.get_route() || [];
		const still_here = frm.doc.name === polled_name && !frm.is_new()
			&& route[0] === "Form" && route[2] === polled_name;
		if (!still_here || !["Queued", "Processing"].includes(frm.doc.status)) return;
		const silent = !frm._last_realtime_ts || Date.now() - frm._last_realtime_ts > 8000;
		if (frm.doc.status === "Queued" || silent) {
			frm.reload_doc();
		} else {
			schedule_status_poll(frm, delay);
		}
	}, delay);
}

function download_all_files_zip(frm) {
	if (!frm.doc || !frm.doc.name) {
		frappe.msgprint(__("Please save the document before downloading output files."));
		return;
	}
	const url = frappe.urllib.get_full_url(
		"/api/method/datacon.datacon.doctype.data_converter.data_converter.download_output_files_zip?name=" + encodeURIComponent(frm.doc.name)
	);
	window.open(url, "_blank");
}

function setup_folder_quick_buttons(frm) {
	const field = frm.fields_dict.server_file_path;
	if (!field || !field.$wrapper) return;

	field.$wrapper.find(".datacon-folder-btns").remove();
	const btn_bar = $(`
		<div class="datacon-folder-btns" style="margin-top: 6px; display: flex; gap: 8px; flex-wrap: wrap;">
			<button type="button" class="btn btn-xs btn-default btn-browse-folder" style="font-size: 11px; font-weight: 600;">
				<i class="fa fa-folder-open text-warning" style="margin-right: 4px;"></i> ${__("Browse Server Folder")}
			</button>
			<button type="button" class="btn btn-xs btn-default btn-upload-folder" style="font-size: 11px; font-weight: 600;">
				<i class="fa fa-upload text-primary" style="margin-right: 4px;"></i> ${__("Select Local Folder (All PDFs)")}
			</button>
		</div>
	`);

	btn_bar.find(".btn-browse-folder").on("click", () => show_folder_browser(frm));
	btn_bar.find(".btn-upload-folder").on("click", () => trigger_local_folder_picker(frm));
	field.$wrapper.append(btn_bar);
}

function show_folder_browser(frm, start_path) {
	const d = new frappe.ui.Dialog({
		title: __("Select Server Folder with PDFs"),
		size: "large",
		fields: [
			{
				fieldtype: "HTML",
				fieldname: "browser_html"
			}
		],
		primary_action_label: __("Select Current Folder"),
		primary_action: function() {
			if (d._current_path) {
				frm.set_value("server_file_path", d._current_path);
				d.hide();
				frappe.show_alert({
					message: __("Selected folder: {0} ({1} PDFs found)", [d._current_path, d._pdf_count || 0]),
					indicator: "green"
				});
				render_data_preview(frm);
			}
		}
	});

	function load_path(target_path) {
		const $wrapper = d.get_field("browser_html").$wrapper;
		$wrapper.html(`
			<div style="padding: 24px; text-align: center; color: var(--text-muted, #64748b);">
				<i class="fa fa-spinner fa-spin" style="font-size: 20px; color: var(--primary, #097C52); margin-bottom: 8px;"></i>
				<div>${__("Reading server directory...")}</div>
			</div>
		`);

		frappe.call({
			method: "datacon.datacon.doctype.data_converter.data_converter.browse_server_directory",
			args: { target_path: target_path || "" },
			callback: function(r) {
				const res = r.message || {};
				if (res.error) {
					$wrapper.html(`<div class="alert alert-danger" style="margin: 10px 0;">${frappe.utils.escape_html(res.error)}</div>`);
					return;
				}

				d._current_path = res.current_path;
				d._pdf_count = res.pdf_count_current;

				let breadcrumb = `
					<div style="margin-bottom: 12px; padding: 8px 12px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; font-weight: 600; font-size: 12px; color: #1e293b; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px;">
						<div style="word-break: break-all;">
							<i class="fa fa-folder-open text-warning" style="margin-right: 6px;"></i> ${frappe.utils.escape_html(res.current_path)}
						</div>
						<span class="badge badge-success" style="font-size: 11px;">${res.pdf_count_current} PDFs in this directory</span>
					</div>
				`;

				let nav_btns = `<div style="margin-bottom: 10px; display: flex; gap: 8px;">`;
				if (res.parent_path) {
					nav_btns += `
						<button type="button" class="btn btn-xs btn-default btn-dir-up" data-path="${frappe.utils.escape_html(res.parent_path)}">
							<i class="fa fa-arrow-up"></i> ${__("Up to Parent Folder")}
						</button>
					`;
				}
				nav_btns += `</div>`;

				let list_html = `<div style="max-height: 320px; overflow-y: auto; border: 1px solid var(--border-color, #e2e8f0); border-radius: 6px;">`;
				if (!res.directories || res.directories.length === 0) {
					list_html += `<div style="padding: 20px; color: var(--text-muted, #94a3b8); text-align: center;">${__("No subdirectories found.")}</div>`;
				} else {
					list_html += `<table class="table table-hover table-sm" style="margin: 0;"><tbody>`;
					res.directories.forEach(dir => {
						const pdf_badge = dir.pdf_count > 0
							? `<span class="badge badge-success" style="font-size: 10px; font-weight: 600;">${dir.pdf_count} PDFs</span>`
							: `<span class="badge badge-light" style="font-size: 10px; color: #94a3b8;">0 PDFs</span>`;

						list_html += `
							<tr style="cursor: pointer;" class="dir-row" data-path="${frappe.utils.escape_html(dir.path)}">
								<td style="width: 32px; text-align: center; vertical-align: middle;"><i class="fa fa-folder text-warning" style="font-size: 14px;"></i></td>
								<td style="vertical-align: middle;"><b>${frappe.utils.escape_html(dir.name)}</b></td>
								<td style="width: 100px; text-align: right; vertical-align: middle;">${pdf_badge}</td>
								<td style="width: 75px; text-align: right; vertical-align: middle;">
									<button type="button" class="btn btn-xs btn-primary btn-select-dir" data-path="${frappe.utils.escape_html(dir.path)}" data-count="${dir.pdf_count}" style="font-weight: 600; padding: 2px 8px;">
										${__("Select")}
									</button>
								</td>
							</tr>
						`;
					});
					list_html += `</tbody></table>`;
				}
				list_html += `</div>`;

				$wrapper.html(breadcrumb + nav_btns + list_html);

				$wrapper.find(".btn-dir-up").on("click", function() {
					load_path($(this).data("path"));
				});

				$wrapper.find(".dir-row").on("click", function(e) {
					if ($(e.target).closest(".btn-select-dir").length) return;
					load_path($(this).data("path"));
				});

				$wrapper.find(".btn-select-dir").on("click", function(e) {
					e.stopPropagation();
					const sel_path = $(this).data("path");
					const count = $(this).data("count");
					frm.set_value("server_file_path", sel_path);
					d.hide();
					frappe.show_alert({
						message: __("Selected folder: {0} ({1} PDFs found)", [sel_path, count]),
						indicator: "green"
					});
					render_data_preview(frm);
				});
			}
		});
	}

	d.show();
	load_path(start_path || frm.doc.server_file_path || "");
}

function trigger_local_folder_picker(frm) {
	let $input = $("#datacon_folder_input");
	if (!$input.length) {
		$input = $('<input type="file" id="datacon_folder_input" webkitdirectory directory multiple accept=".pdf" style="display:none;">');
		$("body").append($input);
	}

	$input.off("change").on("change", function(e) {
		const all_files = Array.from(e.target.files);
		const pdf_files = all_files.filter(f => f.name.toLowerCase().endsWith(".pdf"));

		if (pdf_files.length === 0) {
			frappe.msgprint(__("No .pdf files were found in the chosen folder."));
			return;
		}

		const sample_rel = pdf_files[0].webkitRelativePath || "";
		const folder_name = sample_rel.split("/")[0] || "job_card_folder";

		frappe.confirm(
			__("Selected folder: <b>{0}</b><br>Found <b>{1}</b> PDF file(s).<br><br>Upload to server and configure for conversion?", [
				frappe.utils.escape_html(folder_name),
				pdf_files.length
			]),
			() => {
				upload_folder_files_stream(frm, folder_name, pdf_files);
			}
		);
	});

	$input.val("");
	$input.trigger("click");
}

function upload_folder_files_stream(frm, folder_name, files) {
	const progress_dialog = new frappe.ui.Dialog({
		title: __("Uploading PDF Folder to Server"),
		fields: [
			{
				fieldtype: "HTML",
				fieldname: "progress_html"
			}
		]
	});
	progress_dialog.no_cancel();
	progress_dialog.show();

	frappe.call({
		method: "datacon.datacon.doctype.data_converter.data_converter.prepare_folder_upload",
		args: { folder_name: folder_name },
		callback: async function(r) {
			const target_folder = r.message && r.message.folder_path;
			if (!target_folder) {
				progress_dialog.hide();
				frappe.msgprint(__("Failed to create folder on server."));
				return;
			}

			let uploaded_count = 0;
			const total_count = files.length;
			const failed_files = [];

			function update_progress() {
				const pct = Math.round((uploaded_count / total_count) * 100);
				progress_dialog.get_field("progress_html").$wrapper.html(`
					<div style="padding: 10px 0;">
						<div style="margin-bottom: 8px; font-size: 13px; font-weight: 600; color: #334155;">
							${__("Uploading files: {0} of {1} ({2}%)", [uploaded_count, total_count, pct])}
						</div>
						<div class="progress" style="height: 16px; border-radius: 8px;">
							<div class="progress-bar progress-bar-striped progress-bar-animated" style="width: ${pct}%; background: #097C52;">${pct}%</div>
						</div>
					</div>
				`);
			}

			update_progress();

			for (let i = 0; i < files.length; i++) {
				const file = files[i];
				try {
					await upload_file_in_chunks(target_folder, file);
					uploaded_count++;
					update_progress();
				} catch (err) {
					console.error("Upload failed for:", file.name, err);
					failed_files.push(file.webkitRelativePath || file.name);
				}
			}

			progress_dialog.hide();

			if (failed_files.length) {
				frappe.msgprint({
					title: __("Some PDFs were not uploaded"),
					message: __("Uploaded {0} of {1} PDFs. Failed: {2}", [
						uploaded_count,
						total_count,
						failed_files.map(frappe.utils.escape_html).join(", ")
					]),
					indicator: "red"
				});
			} else {
				frappe.show_alert({
					message: __("Successfully uploaded {0} PDFs into folder!", [uploaded_count]),
					indicator: "green"
				}, 7);
			}

			if (uploaded_count) {
				frm.set_value("server_file_path", target_folder);
				render_data_preview(frm);
			}
		}
	});
}

async function upload_file_in_chunks(target_folder, file) {
	// Frappe rejects large form posts, so each file is sent in pieces well under that limit
	const chunk_bytes = 5 * 1024 * 1024;
	const total_chunks = Math.max(1, Math.ceil(file.size / chunk_bytes));

	for (let chunk_index = 0; chunk_index < total_chunks; chunk_index++) {
		const chunk = file.slice(chunk_index * chunk_bytes, (chunk_index + 1) * chunk_bytes);
		await frappe.call({
			method: "datacon.datacon.doctype.data_converter.data_converter.save_uploaded_folder_file",
			args: {
				target_folder: target_folder,
				file_name: file.name,
				relative_path: file.webkitRelativePath || "",
				content_base64: (await read_file_as_base64(chunk)) || "",
				chunk_index: chunk_index,
				total_chunks: total_chunks
			}
		});
	}
}

function read_file_as_base64(file) {
	return new Promise((resolve, reject) => {
		const reader = new FileReader();
		reader.onload = () => {
			const res = reader.result;
			const base64 = res.split(",")[1];
			resolve(base64);
		};
		reader.onerror = error => reject(error);
		reader.readAsDataURL(file);
	});
}
