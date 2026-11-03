// Copyright (c) 2026, Invento Software Limited and contributors
// For license information, please see license.txt

frappe.listview_settings["Data Converter"] = {
	add_fields: ["status", "progress_percent", "total_records", "time_taken"],
	get_indicator(doc) {
		if (doc.status === "Completed") {
			return [__("Completed (100%)"), "green", "status,=,Completed"];
		} else if (doc.status === "Processing") {
			const pct = flt(doc.progress_percent, 1);
			return [__("Processing ({0}%)", [pct]), "orange", "status,=,Processing"];
		} else if (doc.status === "Queued") {
			return [__("Queued"), "yellow", "status,=,Queued"];
		} else if (doc.status === "Failed") {
			return [__("Failed"), "red", "status,=,Failed"];
		} else {
			return [__("Draft"), "grey", "status,=,Draft"];
		}
	},
	onload(listview) {
		// Auto refresh list when real-time progress events are fired
		frappe.realtime.on("data_converter_progress", () => {
			listview.refresh();
		});
		frappe.realtime.on("data_converter_completed", () => {
			listview.refresh();
		});
	}
};
